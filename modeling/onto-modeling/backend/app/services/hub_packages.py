# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""建模项目与知识包 Hub 的对接（ADR-0098）：项目 ↔ Hub 包的固定身份、可恢复的发布请求、从 Hub 导入。

发布按提交（缺省主线最新）导出只读树并冻结到请求目录，版本号由 Hub 分配；Hub 提交成功后在本地
打 release/<版本> 标签、留存一份包（publish 读它显示发布记录、按版本下载）。
"""
import hashlib
import json
import logging
import os
import posixpath
import shutil
import time
import uuid
from pathlib import Path

from . import knowledge_hub as transport
from . import ownership
from .workspace import WorkspaceError
from .onto_mcp import documents
from .onto_mcp.errors import McpError

logger = logging.getLogger(__name__)


def scope(subject):
    return hashlib.sha256(subject.encode()).hexdigest()


def directory(pid, subject):
    return transport.state_dir() / 'packages' / transport.identifier(pid) / scope(subject)


# Fixed protocol namespace; never regenerate per deployment or user.
ONTOLOGY_NAMESPACE = uuid.UUID('787d64cc-2e75-5dab-8e72-56dcfa9029a3')
ASSOCIATION_FIELDS = ('ontology_id', 'release_id', 'package_digest', 'version', 'committed_at')


def ontology_id(pid):
    return str(uuid.uuid5(ONTOLOGY_NAMESPACE, pid))


def association(pid, subject=None):
    return transport.load(transport.state_dir() / 'packages' / transport.identifier(pid) / 'association.json')


LINKED_LOOKUP_PACKAGES = 20
LINKED_PROJECT_NAMES = 5


def linked_projects(manager, subject, username, is_admin, package_ids):
    """Names of the caller's visible projects whose own association points at each Hub package.

    Display-only reverse lookup for the evaluation task list. At most 20 packages with 5 names of
    up to 128 characters each, so the response stays below 20 KiB; ``total`` keeps the full count.
    """
    wanted = list(dict.fromkeys(transport.identifier(value) for value in package_ids))
    if not 1 <= len(wanted) <= LINKED_LOOKUP_PACKAGES:
        raise WorkspaceError(f'每次查询 1 到 {LINKED_LOOKUP_PACKAGES} 个 Hub 包', 422)
    names = {package_id: [] for package_id in wanted}
    for meta in manager._project_metas():
        pid = meta.get('id')
        if not isinstance(pid, str) or not ownership.visible(meta, username, is_admin):
            continue
        try:
            linked = association(pid, subject)
        except (OSError, ValueError, WorkspaceError):
            continue
        if isinstance(linked, dict) and linked.get('ontology_id') in names:
            names[linked['ontology_id']].append(str(meta.get('name') or pid))
    return {'items': [dict(ontology_id=package_id, projects=sorted(found)[:LINKED_PROJECT_NAMES], total=len(found))
                      for package_id, found in names.items()]}


def call(method, path, token, **kwargs):
    if not token:
        raise WorkspaceError('Hub 需要登录用户身份', 401)
    return transport.call(method, path, token, **kwargs)


def delegation_id(token_id):
    return 'mcp-' + transport.identifier(token_id)


def register_delegation(pid, token_id, token, issuer, sub, expires_at=None):
    return call('POST', '/api/package-delegations', token, body={
        'delegation_id': delegation_id(token_id), 'ontology_id': ontology_id(pid),
        'expires_at': expires_at,
    })


def revoke_delegation(token_id, token):
    path = posixpath.join('/api/package-delegations', delegation_id(token_id))
    return call('DELETE', path, token)


def delegated_call(method, path, token_id, ontology, issuer, sub, **kwargs):
    header = transport.delegation_header(method, path, delegation_id(token_id), ontology, issuer, sub)
    headers = {'X-Hub-Delegation': header, **(kwargs.pop('headers', None) or {})}
    return transport.call(method, path, headers=headers, **kwargs)


def check_delegation(token_id, pid, issuer, sub):
    ontology = ontology_id(pid)
    path = posixpath.join('/api/package-delegations', delegation_id(token_id))
    return delegated_call('GET', path, token_id, ontology, issuer, sub)


def reference_path(package_id, release_id=''):
    base = posixpath.join('/api/packages', transport.identifier(package_id), 'releases')
    return posixpath.join(base, transport.identifier(release_id)) if release_id else base


def download(package_id, release_id, token, dest, *, checkpoint=None, timeout=None, deadline=None):
    def remaining_timeout():
        if deadline is None:
            return timeout
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if checkpoint:
                checkpoint()
            raise WorkspaceError('知识包比较处理超时，请缩小知识包后重试', 408, 'compare_timeout')
        return remaining

    def request(path, **kwargs):
        options = dict(kwargs)
        remaining = remaining_timeout()
        if checkpoint is not None:
            options['checkpoint'] = checkpoint
        if remaining is not None:
            options['timeout'] = remaining
        return call('GET', path, token, **options)

    base = reference_path(package_id, release_id)
    receipt = request(base)
    request(f'{base}/package', download=dest)
    if receipt.get('ontology_id') != package_id or receipt.get('release_id') != release_id or (
            transport.file_digest(dest) != receipt.get('package_digest')):
        Path(dest).unlink(missing_ok=True)
        raise WorkspaceError('Hub 包引用或摘要不一致', 502)
    return receipt


def inputs_digest(files):
    """One value for the package sources (the ontology documents): equal values mean the same content."""
    return hashlib.sha256(json.dumps(files, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def workspace_inputs(manager, pid, commit=None):
    """The same value for the package sources at a mainline commit (default the latest), computed over the read-only
    tree publication exports (release_tree), so it equals the inputs_digest a publication of that commit records."""
    from .publish.service import resolve_commit
    from .publish.tree import release_tree

    root = manager.project_root(pid)
    with release_tree(root, resolve_commit(root, commit)) as tree:
        return inputs_digest({p.relative_to(tree).as_posix(): transport.file_digest(p)
                              for p in transport.package_inputs(tree)})


def candidate_receipt_path(pid, candidate_key):
    return transport.state_dir() / 'packages' / transport.identifier(pid) / 'candidates' / f'{transport.identifier(candidate_key)}.json'


def record(manager, pid, subject, receipt, options=None, inputs=None, candidate_key=''):
    """Record a committed Hub publication locally.

    Only formal releases (`kind == 'release'`) update `association.json` and pin evaluation optimization;
    evaluation snapshots (M-06) are stored separately under `candidates/<candidate_key>.json` so they never
    alter the project's base release association.
    """
    manager.project_root(pid)
    if receipt.get('kind', 'release') != 'release':
        key = candidate_key or receipt.get('release_id') or uuid.uuid4().hex
        snapshot_record = {
            **{k: receipt[k] for k in ('ontology_id', 'release_id', 'package_digest', 'version') if k in receipt},
            'kind': receipt.get('kind'),
            'change_type': receipt.get('change_type') or 'modeling_content',
            'base_release_id': receipt.get('base_release_id'),
            'committed_at': receipt.get('committed_at', ''),
            'publisher': scope(subject),
        }
        if inputs:
            snapshot_record['inputs_digest'] = inputs
        transport.save(candidate_receipt_path(pid, key), snapshot_record)
        return
    path = directory(pid, subject).parent / 'association.json'
    previous = transport.load(path, {})
    # A replay of an earlier publication must not rewind a newer base reference.
    if previous.get('committed_at', '') > receipt.get('committed_at', ''):
        return
    value = {k: receipt[k] for k in ('ontology_id', 'release_id', 'package_digest', 'version')}
    value['committed_at'] = receipt.get('committed_at', '')
    # 谁发布了当前版本：评测优化据此判断这个版本是不是优化者本人的处理结果（package_evaluations.pin_release）
    value['publisher'] = scope(subject)
    if inputs:
        value['inputs_digest'] = inputs
    _pin(pid, receipt, value)
    transport.save(path, value)


def _pin(pid, receipt, linked):
    # 先于写下关联：失败时关联不变，定期维护补记时一并重试。正式版本才可能是评测优化的处理结果，评测快照不是
    if receipt.get('kind', 'release') == 'release':
        from . import package_evaluations  # 互相引用，只在记下新版本时用到
        package_evaluations.pin_release(pid, linked)


def freeze(manager, pid, folder, allow_unbound, binding=None, graph=False, commit=None, *,
           expected_input_digest=None):
    # Serialize publication input capture with beginning a dependency update.
    with manager._project_lock(pid):
        if expected_input_digest is not None:
            # 首次确认须仍对应主线内容；冻结后恢复任务则使用持久化快照和回执。
            _, current_digest = transport.source_state(manager, pid, allow_unbound, binding, graph)
            if current_digest != expected_input_digest:
                raise WorkspaceError('建模内容发生变化，请重新预览发布', 409, 'publish_preview_stale')
        return _freeze(manager, pid, folder, allow_unbound, binding, graph, commit)


def _freeze(manager, pid, folder, allow_unbound, binding=None, graph=False, commit=None):
    """按提交导出只读树，冻结到请求目录的 input/：之后的门禁与渲染只读这份副本，工作区再改也不影响本次发布。"""
    from .publish.service import resolve_commit
    from .publish.tree import release_tree
    from .dependencies.integration import require_unpaused, tree_findings

    require_unpaused(manager, pid)

    root = manager.project_root(pid)
    commit = resolve_commit(root, commit)
    base_problems = tree_findings(manager, pid, root, commit)
    if base_problems:
        raise WorkspaceError('继承内容未通过底座保护检查', 409, 'base_protected',
                             {'problems': base_problems[:50], 'total': len(base_problems)})
    target = folder / 'input'
    shutil.rmtree(target, ignore_errors=True)
    with release_tree(root, commit) as tree:
        shutil.copytree(tree, target)
    value, source_digest = transport.tree_state(manager, pid, target, allow_unbound, binding, graph)
    # 脚本运行验证记录不进包、也不算进发布输入摘要，但冻结的源码要带上对应的记录（develop !616）：
    # 之后再改工作区或重跑验证，不影响这次发布的校验
    verification = root / '.ontology-state/script-verifications.json'
    if verification.is_file() and not verification.is_symlink():
        frozen_verification = target / '.ontology-state/script-verifications.json'
        frozen_verification.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(verification, frozen_verification)
    return dict(value, commit=commit), source_digest


def render(manager, pid, tree, task, version, dest, ontology_id):
    """按冻结的树渲染一份包：包根目录与 manifest id 是 Hub 包身份，版本号是 Hub 分配的。"""
    from .publish.ontology_package import ADAPTER, VARIANT_GRAPH, VARIANT_STANDARD
    from .publish.spi import ReleaseSource

    src = ReleaseSource(
        project_id=pid, commit=task.get('commit', ''), tree=Path(tree), meta={'id': pid, 'name': task['name']},
        version=version, state_root=manager.project_root(pid),
        variant=VARIANT_GRAPH if task.get('graph') else VARIANT_STANDARD,
        allow_unbound=task['allow_unbound'], binding=task['binding'], package_id=ontology_id,
        legacy_replay='payload' in task and not task.get('independent_mapping'),
    )
    return ADAPTER.render(src, Path(dest))


def validate_publish_intent(task, expected_input_digest, expected_base):
    """Only replay a durable request when it represents the confirmed publication intent."""
    payload = (task or {}).get('payload', {})
    if expected_input_digest is not None and payload.get('input_digest') != expected_input_digest:
        raise WorkspaceError('发布请求与当前预览不一致，请重新预览并使用新的 request_id',
                             409, 'publish_preview_stale')
    if expected_base is not None and (payload.get('base_release_id'), payload.get('base_digest')) != expected_base:
        raise WorkspaceError('发布基础版本与当前预览不一致，请重新预览并使用新的 request_id',
                             409, 'publish_preview_stale')


def _request_changed(task, allow_unbound, kind, expected_revision, summary_mode=None, summary_text=None):
    """Whether a repeated request_id now asks for a different publication than the one it saved."""
    if task['allow_unbound'] != allow_unbound or task['payload']['kind'] != kind:
        return True
    if task.get('expected_revision') != expected_revision:
        return True
    if task['payload'].get('summary_mode') != summary_mode or task['payload'].get('summary_text') != summary_text:
        return True
    return False


STRUCTURE_MESSAGES = 3
SOLVER_RELEASES = 100


def _solver_releases_path(pid):
    return transport.state_dir() / 'packages' / transport.identifier(pid) / 'release-solver-state.json'


def solver_revisions(pid):
    """release_id → 发布时的求解契约修订，只含启用了求解契约的发布，最多最近 100 个。"""
    value = transport.load(_solver_releases_path(pid), {})
    if not isinstance(value, dict):
        return {}
    return {release_id: entry.get('revision') for release_id, entry in value.items() if isinstance(entry, dict)}


def _record_solver_release(pid, receipt, task):
    """发布成功后记下本版本的求解契约修订与未验证确认人；只用于提示，写入失败不影响发布。"""
    if not task.get('solver_revision'):
        return
    try:
        entries = transport.load(_solver_releases_path(pid), {})
        entries = entries if isinstance(entries, dict) else {}
        entries[receipt['release_id']] = dict(revision=task['solver_revision'], version=receipt.get('version'),
                                              acknowledged_by=task.get('acknowledged_by') or '',
                                              published_at=receipt.get('committed_at') or '')
        newest = sorted(entries.items(), key=lambda item: str(item[1].get('published_at') or ''), reverse=True)
        transport.save(_solver_releases_path(pid), dict(newest[:SOLVER_RELEASES]))
    except (OSError, ValueError, KeyError, WorkspaceError):
        logger.warning('Failed to record the solver revision of a release', exc_info=True)


STRUCTURE_CHECK_VERSION = '0.1.0'


def structure_findings(manager, pid, tree, task, ontology_id):
    """按 consumer 的导入规则检查这棵树导出的包；除占位版本号外，参数与正式导出一致。"""
    import tempfile

    from . import consumer_package_rules

    with tempfile.TemporaryDirectory(prefix='onto-structure-check-') as directory:
        archive = Path(directory) / 'package.zip'
        try:
            render(manager, pid, tree, task, STRUCTURE_CHECK_VERSION, archive, ontology_id)
        except WorkspaceError as exc:
            if exc.code not in ('field_aliases_invalid', 'definition_invalid'):
                raise
            return [dict(code=exc.code, message=str(exc)[:consumer_package_rules.MESSAGE_LIMIT])]
        return consumer_package_rules.check_package_zip(archive)


def package_structure_findings(manager, pid, *, binding, allow_unbound, graph=False, ontology_id=None, tree=None):
    """consumer 导入规则检查（develop 同名接口）：tree 缺省为工作区当前文件，发布检查传提交导出的只读树。"""
    task = {'name': manager.get_project(pid)['name'], 'binding': binding, 'allow_unbound': allow_unbound,
            'graph': graph}
    return structure_findings(manager, pid, tree or manager.project_root(pid), task, ontology_id or pid)


def ensure_importable(manager, pid, folder, value, allow_unbound, graph):
    """consumer 会拒绝导入的冻结快照在 Hub 分配版本号之前拦下。"""
    task = dict(value, allow_unbound=allow_unbound, graph=graph)
    findings = structure_findings(manager, pid, folder / 'input', task, ontology_id(pid))
    if findings:
        detail = '；'.join(item['message'] for item in findings[:STRUCTURE_MESSAGES])
        raise WorkspaceError(f'知识包结构不符合 consumer 导入规则：{detail}', 400, 'package_structure_invalid')


def _record_local_release(manager, pid, receipt, task, archive):
    """Hub 提交后的本地记录：打 release/<版本> 标签（历史页靠它）、留存包、写最近一次发布。

    Hub 是版本权威，本地记录只用于显示与按版本下载；这里失败只记日志，留存缺失时按需从 Hub 再取。
    """
    if task['payload'].get('kind') != 'release' or not task.get('commit'):
        return
    from .publish import service as publish_service

    try:
        publish_service.record_hub_release(manager, pid, receipt, task, archive)
    except (OSError, ValueError, WorkspaceError):
        logger.warning('Failed to record a Hub release locally', exc_info=True)


def content_revision(root):
    """本体文档的 revision：与 MCP 读工具报的同一个值；发布时对提交导出的只读树算。"""
    try:
        return documents.revision(documents.snapshot(root))
    except McpError as exc:
        raise WorkspaceError(str(exc), 409, 'revision_unavailable') from exc


def revision_conflict(expected, actual):
    # details 与 API 契约 2.4 的 revision_conflict 同形（target 恒为整份本体）
    return WorkspaceError('本体内容已变化，请重新读取当前 revision', 409, 'revision_conflict',
                          {'target': 'ontology', 'expected': expected, 'actual': actual})


def _collect_iteration_commits(manager, pid, target_commit, base_release_id=None, max_items=200):
    """采集本次发布提交相对于上一正式版提交之间的主线迭代 Git 提交集合（从新到旧，最多 max_items 条）。"""
    from datetime import datetime, timezone
    from . import mainline
    from .publish import service as publish_service

    if not target_commit:
        return []
    try:
        entries = manager.versions(pid)
    except Exception:
        return []
    if not entries:
        return []
    start_idx = next((idx for idx, item in enumerate(entries) if item.get('commit') == target_commit), None)
    if start_idx is None:
        return []
    prev_commit = None
    if base_release_id:
        try:
            for rel in publish_service.releases(manager, pid):
                if (rel.get('hub') or {}).get('release_id') == base_release_id and rel.get('commit'):
                    prev_commit = rel['commit']
                    break
        except Exception:
            prev_commit = None
    if prev_commit is None:
        try:
            last = manager.get_project(pid).get('last_package_publish') or {}
            if base_release_id and last.get('release_id') == base_release_id and last.get('commit'):
                prev_commit = last['commit']
        except Exception:
            prev_commit = None
    collected = []
    for item in entries[start_idx:]:
        commit_hash = item.get('commit') or ''
        if prev_commit and commit_hash == prev_commit:
            break
        ts = item.get('time')
        committed_at = (
            datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
            if isinstance(ts, (int, float)) else None
        )
        n = item.get('n')
        collected.append({
            'commit': commit_hash,
            'version_label': mainline.label(n) if isinstance(n, int) else None,
            'message': str(item.get('message') or '')[:500],
            'author': str(item.get('author') or '')[:128],
            'source': str(item.get('source') or '')[:32],
            'committed_at': committed_at,
        })
        if len(collected) >= max_items:
            break
    return collected


def _freeze_directory(manager, pid, source_root, folder, allow_unbound, binding=None, graph=False, commit=''):
    """Freeze package sources from an arbitrary directory (workspace or git worktree, M-06)."""
    from .publish.layout import DEPENDENCY_SOURCE_PATHS, PACKAGE_SOURCE_DIRS
    from .publish.tree import is_package_source

    src_root = Path(source_root)
    target = folder / 'input'
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    for rel_dir in PACKAGE_SOURCE_DIRS:
        origin = src_root / rel_dir
        if origin.is_symlink():
            raise WorkspaceError('发布输入不允许符号链接', 400, 'release_tree_unsafe')
        if origin.is_dir():
            shutil.copytree(origin, target / rel_dir, symlinks=False)
    for extra_top in ('resource', *DEPENDENCY_SOURCE_PATHS):
        origin = src_root / extra_top
        if not origin.exists() or origin.is_symlink():
            continue
        if origin.is_file():
            rel = origin.relative_to(src_root).as_posix()
            if is_package_source(rel):
                dest = target / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(origin, dest)
            continue
        for item in sorted(origin.rglob('*')):
            if item.is_symlink() or not item.is_file():
                continue
            rel = item.relative_to(src_root).as_posix()
            if is_package_source(rel):
                dest = target / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(item, dest)
    value, source_digest = transport.tree_state(manager, pid, target, allow_unbound, binding, graph)
    verification = manager.project_root(pid) / '.ontology-state/script-verifications.json'
    if verification.is_file() and not verification.is_symlink():
        frozen_verification = target / '.ontology-state/script-verifications.json'
        frozen_verification.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(verification, frozen_verification)
    return dict(value, commit=commit), source_digest


def publish_content(manager, pid, source_root, request_id, token, subject, allow_unbound=False, *,
                    kind='evaluation_snapshot', binding=None, graph=False, relation_report=None, object_texts=None,
                    delegated=None, expected_input_digest=None, expected_base=None, before_external=None,
                    acknowledged_by='', verified_revision='', commit='', author='', expected_revision=None,
                    progress=None, summary_mode=None, summary_text=None, rule_check_override_reason='',
                    candidate_key='', _use_git_freeze=False):
    """Publish a Hub package or evaluation snapshot from ``source_root`` (or mainline commit when `_use_git_freeze`).

    Used for candidate snapshots, merged release-gate snapshots, bisect subset snapshots, and formal releases (M-06).
    """
    transport.identifier(request_id)
    if not token and not delegated:
        raise WorkspaceError('Hub 需要登录用户身份', 401)
    norm_summary_mode = summary_mode or None
    norm_summary_text = summary_text.strip() if isinstance(summary_text, str) and summary_text.strip() else None
    if norm_summary_mode == 'manual' and not norm_summary_text:
        raise WorkspaceError('手动填写变更摘要时内容不能为空', 400, 'invalid_argument')
    if norm_summary_mode != 'manual':
        norm_summary_text = None
    advance = progress or (lambda step: None)
    with transport.lock(pid):
        from . import hub_members

        hub_members.writable(pid)
        manager.project_root(pid)
        folder = directory(pid, subject) / 'requests' / request_id
        task_file = folder / 'task.json'
        task = transport.load(task_file)
        if task and _request_changed(task, allow_unbound, kind, expected_revision, norm_summary_mode, norm_summary_text):
            raise WorkspaceError('发布请求参数发生变化', 409, 'publish_request_conflict')
        saved_receipt = transport.load(folder / 'receipt.json')
        if saved_receipt:
            validate_publish_intent(task, expected_input_digest, expected_base)
            try:
                record(manager, pid, subject, saved_receipt, inputs=inputs_digest(task['files']) if task else None,
                       candidate_key=candidate_key or request_id)
            except (OSError, WorkspaceError):
                return {**saved_receipt, 'local_record_pending': True}
            _record_local_release(manager, pid, saved_receipt, task, folder / 'package.zip')
            sharing = None
            if kind == 'release':
                sharing = hub_members.after_publish(
                    manager, pid, token, task.get('first_project_publish', False), delegated=delegated,
                )
            shutil.rmtree(folder / 'input', ignore_errors=True)
            (folder / 'package.zip').unlink(missing_ok=True)
            extra = {'static_checks': task['static_checks']} if task and task.get('static_checks') else {}
            if sharing is not None or kind == 'release':
                extra['hub_members'] = sharing
            return {**saved_receipt, **extra}
        if not task:
            from . import publish_checks
            from .publish import stages as publish_stages
            from .solver import service as solver_service

            if expected_revision is not None and _use_git_freeze:
                from .publish.service import resolve_commit
                from .publish.tree import release_tree

                root = manager.project_root(pid)
                with release_tree(root, resolve_commit(root, commit or None)) as tree:
                    actual = content_revision(tree)
                if actual != expected_revision:
                    raise revision_conflict(expected_revision, actual)
            if kind == 'release' and _use_git_freeze and not rule_check_override_reason:
                publish_stages.ensure(manager, pid)
            if _use_git_freeze:
                value, input_digest = freeze(
                    manager, pid, folder, allow_unbound, binding, graph, commit or None,
                    expected_input_digest=expected_input_digest,
                )
            else:
                value, input_digest = _freeze_directory(
                    manager, pid, source_root, folder, allow_unbound, binding, graph, commit=commit,
                )
            try:
                static_checks = publish_checks.ensure_frozen_rules(
                    folder / 'input', override_reason=rule_check_override_reason,
                )
            except WorkspaceError:
                shutil.rmtree(folder / 'input', ignore_errors=True)
                raise
            if expected_revision is not None:
                actual = content_revision(folder / 'input')
                if actual != expected_revision:
                    shutil.rmtree(folder / 'input', ignore_errors=True)
                    raise revision_conflict(expected_revision, actual)
            if expected_input_digest is not None and input_digest != expected_input_digest:
                raise WorkspaceError('建模内容发生变化，请重新预览发布', 409, 'publish_preview_stale')
            if object_texts is not None:
                if transport.package_mapping.read_object_texts(folder / 'input', strict=True) != object_texts:
                    raise WorkspaceError('评测对象在准备快照时发生变化，请重试', 409)
            if kind == 'release':
                solver_service.ensure_publishable(folder / 'input', manager.project_root(pid))
                ensure_importable(manager, pid, folder, value, allow_unbound, graph)
            base = association(pid, subject)
            if expected_base is not None:
                actual = ((base or {}).get('release_id'), (base or {}).get('package_digest'))
                if actual != expected_base:
                    raise WorkspaceError('Hub 基础版本发生变化，请重新预览发布', 409, 'publish_preview_stale')
            wire_id = hashlib.sha256(json.dumps([pid, subject, request_id]).encode()).hexdigest()
            payload = dict(request_id=wire_id, ontology_id=ontology_id(pid),
                           change_type='modeling_content', kind=kind, input_digest=input_digest)
            if base:
                payload.update(base_release_id=base['release_id'],
                               base_digest=base['package_digest'])
            if norm_summary_mode:
                payload['summary_mode'] = norm_summary_mode
            if norm_summary_text:
                payload['summary_text'] = norm_summary_text
            if kind == 'release':
                iteration_commits = _collect_iteration_commits(
                    manager, pid, value.get('commit'), (base or {}).get('release_id'),
                )
                if iteration_commits:
                    payload['iteration_commits'] = iteration_commits
            # 项目第一次正式发布：Hub 提交后初始化共享授权（所有者加共享用户）
            task = dict(first_project_publish=(kind == 'release' and not bool(base)), name=value['name'],
                        independent_mapping=True,
                        allow_unbound=allow_unbound, payload=payload,
                        binding=value['binding'], files=value['files'], graph=graph,
                        commit=value['commit'], author=author, static_checks=static_checks)
            if kind == 'release':
                check = solver_service.solver_check_at(folder / 'input')
                if check.needs_validation:
                    if not acknowledged_by and check.revision != verified_revision:
                        raise WorkspaceError('求解能力尚未经端到端验证：请在发布检查中确认后再发布，'
                                             '发布后在「已发布版本（知识包评测）」中发起求解验证', 409,
                                             'solver_validation_acknowledgement_required')
                    task.update(solver_revision=check.revision, acknowledged_by=acknowledged_by)
            if expected_revision is not None:
                task['expected_revision'] = expected_revision
            transport.save(task_file, task)
        advance('frozen')
        payload = task['payload']
        validate_publish_intent(task, expected_input_digest, expected_base)
        if delegated:
            def hub_call(method, path, **kwargs):
                return delegated_call(method, path, delegated['token_id'], payload['ontology_id'],
                                      delegated['issuer'], delegated['sub'], **kwargs)
        else:
            def hub_call(method, path, **kwargs):
                return call(method, path, token, **kwargs)
        base_path = posixpath.join('/api/package-publish-requests', payload['request_id'])
        if before_external:
            before_external()
        try:
            receipt = hub_call('GET', base_path)
        except WorkspaceError as exc:
            if exc.status != 404:
                raise
            receipt = None
        if receipt and receipt.get('status') == 'committed':
            transport.save(folder / 'receipt.json', receipt)
            try:
                record(manager, pid, subject, receipt, inputs=inputs_digest(task['files']),
                       candidate_key=candidate_key or request_id)
            except (OSError, WorkspaceError):
                return {**receipt, 'local_record_pending': True}
            _record_local_release(manager, pid, receipt, task, folder / 'package.zip')
            if kind == 'release' and task['payload'].get('summary_mode') == 'ai' and not receipt.get('existing'):
                from . import hub_summary
                try:
                    hub_summary.enqueue(
                        receipt['ontology_id'],
                        receipt['release_id'],
                        previous_release_id=receipt.get('previous_release_id'),
                        version=receipt.get('version') or '',
                        mode='ai',
                        owner=task.get('author') or '',
                        project_id=pid,
                    )
                except Exception:
                    logger.warning('Failed to enqueue AI change summary task for %s/%s',
                                   receipt.get('ontology_id'), receipt.get('release_id'), exc_info=True)
            sharing = None
            if kind == 'release':
                sharing = hub_members.after_publish(
                    manager, pid, token, task.get('first_project_publish', False), delegated=delegated,
                )
            shutil.rmtree(folder / 'input', ignore_errors=True)
            (folder / 'package.zip').unlink(missing_ok=True)
            extra = {'static_checks': task['static_checks']} if task.get('static_checks') else {}
            if sharing is not None or kind == 'release':
                extra['hub_members'] = sharing
            return {**receipt, **extra}
        if expected_base is not None:
            base = association(pid, subject)
            if ((base or {}).get('release_id'), (base or {}).get('package_digest')) != expected_base:
                raise WorkspaceError('Hub 基础版本发生变化，请重新预览发布', 409, 'publish_preview_stale')
        if before_external:
            before_external()
        receipt = hub_call('POST', '/api/package-publish-requests', body=payload)
        archive = folder / 'package.zip'
        if receipt['status'] == 'pending':
            advance('uploading')
            if not archive.exists():
                for rel, expected in task['files'].items():
                    source = folder / 'input' / rel
                    if not source.is_file() or transport.file_digest(source) != expected:
                        raise WorkspaceError('发布快照不可用', 503)
                temporary = folder / 'package.tmp'
                render(manager, pid, folder / 'input', task, receipt['version'], temporary, payload['ontology_id'])
                with temporary.open('rb') as handle:
                    os.fsync(handle.fileno())
                os.replace(temporary, archive)
            if before_external:
                before_external()
            hub_call('PUT', posixpath.join(base_path, 'content'), upload=archive,
                     headers={'X-Package-Digest': transport.file_digest(archive)},
                     upload_name=transport.package_filename(payload['ontology_id'], task['name'], receipt['version']))
        advance('committing')
        if receipt['status'] != 'committed':
            if before_external:
                before_external()
            receipt = hub_call('POST', posixpath.join(base_path, 'commit'))
        transport.save(folder / 'receipt.json', receipt)
        try:
            record(manager, pid, subject, receipt, inputs=inputs_digest(task['files']),
                   candidate_key=candidate_key or request_id)
        except (OSError, WorkspaceError):
            return {**receipt, 'local_record_pending': True}
        _record_local_release(manager, pid, receipt, task, archive)
        if kind == 'release':
            _record_solver_release(pid, receipt, task)
        if kind == 'release' and task['payload'].get('summary_mode') == 'ai' and not receipt.get('existing'):
            from . import hub_summary
            try:
                hub_summary.enqueue(
                    receipt['ontology_id'],
                    receipt['release_id'],
                    previous_release_id=receipt.get('previous_release_id'),
                    version=receipt.get('version') or '',
                    mode='ai',
                    owner=task.get('author') or '',
                    project_id=pid,
                )
            except Exception:
                logger.warning('Failed to enqueue AI change summary task for %s/%s',
                               receipt.get('ontology_id'), receipt.get('release_id'), exc_info=True)
        shutil.rmtree(folder / 'input', ignore_errors=True)
        archive.unlink(missing_ok=True)
        sharing = None
        if kind == 'release':
            sharing = hub_members.after_publish(
                manager, pid, token, task.get('first_project_publish', False), delegated=delegated,
            )
        extra = {'static_checks': task['static_checks']} if task.get('static_checks') else {}
        if sharing is not None or kind == 'release':
            extra['hub_members'] = sharing
        return {**receipt, **extra}


def publish(manager, pid, request_id, token, subject, allow_unbound=False, *,
            kind="release", binding=None, graph=False, relation_report=None, object_texts=None,
            delegated=None, expected_input_digest=None, expected_base=None, before_external=None,
            acknowledged_by='', verified_revision='', commit=None, author='', expected_revision=None, progress=None,
            summary_mode=None, summary_text=None, rule_check_override_reason='', candidate_key=''):
    """发布一个 Hub 版本。commit 缺省主线最新；通过 publish_content 统一执行冻结、检查、上传与提交。"""
    return publish_content(
        manager, pid, manager.project_root(pid), request_id, token, subject, allow_unbound,
        kind=kind, binding=binding, graph=graph, relation_report=relation_report, object_texts=object_texts,
        delegated=delegated, expected_input_digest=expected_input_digest, expected_base=expected_base,
        before_external=before_external, acknowledged_by=acknowledged_by, verified_revision=verified_revision,
        commit=commit or '', author=author, expected_revision=expected_revision, progress=progress,
        summary_mode=summary_mode, summary_text=summary_text,
        rule_check_override_reason=rule_check_override_reason, candidate_key=candidate_key, _use_git_freeze=True,
    )


def releases(pid, subject, token, offset=0, limit=20, *, recommendation_catalog=None):
    base = association(pid, subject)
    if not base:
        return {'items': [], 'releases': [], 'total': 0}
    value = call('GET', reference_path(base['ontology_id']) + f'?offset={offset}&limit={limit}', token)
    # 附录 A.10 / M-11：读 Hub 包摘要取 recommended_release_id 与 recommended_override（旧版 Hub 缺此字段时为空）
    summary_extra = {}
    try:
        pkg = call('GET', f"/api/packages/{transport.identifier(base['ontology_id'])}", token)
        if isinstance(pkg, dict) and 'recommended_release_id' in pkg:
            summary_extra['recommended_release_id'] = pkg.get('recommended_release_id')
            summary_extra['recommended_override'] = bool(pkg.get('recommended_override'))
    except Exception:
        logger.debug('Failed to fetch recommended release metadata for %s', base.get('ontology_id'), exc_info=True)
    items = value['items']
    if recommendation_catalog is not None and items:
        try:
            states = recommendation_catalog.release_states(base['ontology_id'], [row['release_id'] for row in items])
        except WorkspaceError as exc:
            if exc.code != 'dependency_state_invalid':
                raise
            # Keep version history and downloads available with recommendation controls disabled.
            return {**value, **summary_extra, 'releases': items}
        enriched = []
        for row in items:
            state = states[row['release_id']]
            enriched.append({**row, 'recommendation': state['status'], 'reason': state.get('reason', '')})
        items = enriched
    return {**value, **summary_extra, 'items': items, 'releases': items}


def import_package(manager, body, token, subject, username):
    """Stage a complete imported project before exposing it; retry the same intent."""
    key = hashlib.sha256(json.dumps([subject, body['request_id']]).encode()).hexdigest()
    folder = transport.state_dir() / 'package-imports' / key
    with transport.lock('package-import-' + key):
        folder.mkdir(parents=True, exist_ok=True)
        task_path = folder / 'task.json'
        task = transport.load(task_path)
        if task and task['input'] != body:
            raise WorkspaceError('导入请求参数发生变化', 409)
        path = reference_path(body['ontology_id'], body['release_id'])
        # Recheck Hub access even when a prior request completed locally.
        receipt = call('GET', path, token)
        if receipt['package_digest'] != body['package_digest']:
            raise WorkspaceError('Hub 包摘要发生变化', 409)
        if task and task.get('project_id'):
            pid = task['project_id']
            staged = folder / 'stage' / 'workspaces' / pid
            target = manager.workspaces_dir / pid
            if not target.exists() and staged.exists():
                os.replace(staged, target)
            meta = manager.get_project(pid)
            shutil.rmtree(folder / 'stage', ignore_errors=True)
            return meta
        transport.save(task_path, {'input': body})
        archive = folder / 'package.zip'
        try:
            download(body['ontology_id'], body['release_id'], token, archive)
            shutil.rmtree(folder / 'stage', ignore_errors=True)
            staging = type(manager)(folder / 'stage', manager.assets_dir)
            with manager.name_claim(body['name'], (username, False), importing=True):
                meta = staging.import_package_zip(body['name'], archive, owner=username)
                # 与 P-03 导入知识包同口径：标为导入；带进来的产物没经本项目确认，已满足完成判定的节点标「需复核」
                # （详设 6.6）。节点状态存在数据目录，要等项目搬到正式位置后再标
                # 对象来源不写，按没选过的旧项目处理（同 P-11）
                staging._update_meta(meta['id'], created_from='import')
                meta = staging.get_project(meta['id'])
                transport.save(task_path, {'input': body, 'project_id': meta['id']})
                os.replace(staging.project_root(meta['id']), manager.workspaces_dir / meta['id'])
                from .flow import state as node_state

                node_state.mark_imported(manager.project_root(meta['id']))
            shutil.rmtree(folder / 'stage', ignore_errors=True)
            return meta
        finally:
            archive.unlink(missing_ok=True)


def maintain(manager):
    """Recover local associations and expire private input caches without tokens."""
    import time
    ttl = int(os.environ.get('ONTO_HUB_PENDING_TTL_SECONDS', 7 * 86400))
    root = transport.state_dir() / 'packages'
    for project in root.glob('*'):
        with transport.lock(project.name):
            try:
                manager.project_root(project.name)
            except WorkspaceError as exc:
                if exc.status == 404:
                    shutil.rmtree(project)
                continue
            for user_scope in project.iterdir():
                if not user_scope.is_dir():
                    continue
                association_path = project / 'association.json'
                current = transport.load(association_path, {})
                for receipt_path in (user_scope / 'requests').glob('*/receipt.json'):
                    receipt = transport.load(receipt_path)
                    # M-06：评测快照绝不改写 association.json
                    if not isinstance(receipt, dict) or receipt.get('kind', 'release') != 'release':
                        continue
                    # 只补记没写下的新版本：重写当前版本会丢掉发布时记下的内容指纹与发布人
                    if (receipt['release_id'] != current.get('release_id')
                            and receipt['committed_at'] >= current.get('committed_at', '')):
                        current = {**{k: receipt[k] for k in ASSOCIATION_FIELDS}, 'publisher': user_scope.name}
                        _pin(project.name, receipt, current)
                        transport.save(association_path, current)
                for task_path in user_scope.glob('*/*/task.json'):
                    if (task_path.parent / 'receipt.json').exists() or time.time() - task_path.stat().st_mtime > ttl:
                        shutil.rmtree(task_path.parent / 'input', ignore_errors=True)
                        for name in ('package.zip', 'source.zip', 'package.tmp'):
                            (task_path.parent / name).unlink(missing_ok=True)
