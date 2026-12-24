# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Candidate patch, scope self-check, snapshot publication, and verification tracking (M-06 & M-07)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .. import eval_client, hub_packages, publish_checks
from ..workspace import WorkspaceError, _git
from . import checks, grants, patterns, snapshots, store

PATCH_DIR = ('.ontology-state', 'flywheel', 'candidates')
CANDIDATE_META_FILE = ('.ontology-state', 'flywheel-candidate.json')
MAX_CANDIDATE_FILES = 3
CANDIDATE_POLL_SECONDS = 120

# Workspace path prefix -> Package archive path prefix (reverse of package_archive.WORKSPACE_ENTITY_DIRS)
WORKSPACE_TO_PACKAGE_PREFIXES = (
    ('ontology/object/', 'objects/'),
    ('ontology/operation/', 'operations/'),
    ('ontology/logic/', 'operations/'),
    ('ontology/rule/', 'rules/'),
    ('ontology/metric/', 'metrics/'),
    ('ontology/scripts/', 'scripts/'),
)

# Appendix A.7: only these index/manifest files are exempt from declared_units scope checks
EXEMPT_PACKAGE_PATHS = frozenset({
    'manifest.yaml',
    'index.md',
    'objects/index.md',
    'operations/index.md',
})

CANDIDATE_TERMINAL = frozenset({
    'rejected_scope', 'blocked_duplicate', 'gate_rejected', 'test_failed',
    'not_adopted', 'adopted', 'released', 'returned', 'withdrawn',
})


def workspace_to_package_path(rel_path: str) -> str:
    """Convert a workspace-relative path (`ontology/object/a.md`) to a package path (`objects/a.md`)."""
    norm = str(rel_path or '').strip().lstrip('./').replace('\\', '/')
    if norm == 'ontology/index.md':
        return 'index.md'
    for ws_prefix, pkg_prefix in WORKSPACE_TO_PACKAGE_PREFIXES:
        if norm.startswith(ws_prefix):
            return pkg_prefix + norm[len(ws_prefix):]
    return norm


def normalize_declared_units(declared_units: list) -> list[dict]:
    """Normalize declared_units entries into Appendix A.7 `[{path, section}]` dicts with package-relative paths."""
    normalized = []
    for item in declared_units or []:
        if isinstance(item, str):
            raw_path, section = item, ''
        elif isinstance(item, dict):
            raw_path = item.get('path') or ''
            section = str(item.get('section') or '').strip()
        else:
            continue
        pkg_path = workspace_to_package_path(raw_path)
        if not pkg_path:
            continue
        entry = {'path': pkg_path}
        if section:
            entry['section'] = section
        normalized.append(entry)
    return normalized


def check_local_scope(changed_workspace_paths: list[str], declared_units: list) -> dict:
    """M-06 local scope self-check before publishing a candidate snapshot.

    Every non-index changed file must match one of `declared_units` exactly (no substring matching),
    and the total count of non-index changed files must be between 1 and MAX_CANDIDATE_FILES (3).
    """
    units = normalize_declared_units(declared_units)
    declared_paths = {unit['path'] for unit in units}
    pkg_paths = sorted({workspace_to_package_path(p) for p in changed_workspace_paths if str(p).strip()})
    non_index = [p for p in pkg_paths if p not in EXEMPT_PACKAGE_PATHS]
    if not non_index:
        return {
            'ok': False,
            'code': 'no_changes',
            'message': '候选未修改任何非索引知识包文档',
            'changed_package_paths': non_index,
            'out_of_scope': [],
            'declared_units': units,
        }
    if len(non_index) > MAX_CANDIDATE_FILES:
        return {
            'ok': False,
            'code': 'rejected_scope',
            'message': f'候选改动了 {len(non_index)} 个文件，超过单候选最多 {MAX_CANDIDATE_FILES} 个文件的限制',
            'changed_package_paths': non_index,
            'out_of_scope': [p for p in non_index if p not in declared_paths],
            'declared_units': units,
        }
    out_of_scope = [p for p in non_index if p not in declared_paths]
    if out_of_scope:
        return {
            'ok': False,
            'code': 'rejected_scope',
            'message': f"候选改动了声明范围以外的文件：{'、'.join(out_of_scope)}",
            'changed_package_paths': non_index,
            'out_of_scope': out_of_scope,
            'declared_units': units,
        }
    return {
        'ok': True,
        'code': '',
        'message': '',
        'changed_package_paths': non_index,
        'out_of_scope': [],
        'declared_units': units,
    }


def read_candidate_meta(root: Path | str) -> dict | None:
    """Read `.ontology-state/flywheel-candidate.json` written by `/ontology-evolution --pattern` (M-08)."""
    path = Path(root).joinpath(*CANDIDATE_META_FILE)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def clear_candidate_meta(root: Path | str) -> None:
    Path(root).joinpath(*CANDIDATE_META_FILE).unlink(missing_ok=True)


def patch_file_path(root: Path | str, candidate_key: str) -> Path:
    return Path(root).joinpath(*PATCH_DIR, f'{candidate_key}.patch')


def save_patch(root: Path | str, candidate_key: str, base_commit: str) -> dict:
    """Export `git diff <base_commit> -- ontology/` into `.ontology-state/flywheel/candidates/<cid>.patch` (M-06)."""
    target_root = Path(root)
    diff_text = _git(target_root, '-c', 'core.quotepath=false', 'diff', '--no-ext-diff', '--binary',
                     base_commit, '--', 'ontology')
    path = patch_file_path(target_root, candidate_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = diff_text.encode('utf-8')
    path.write_bytes(raw)
    return {
        'patch_path': path.relative_to(target_root).as_posix(),
        'patch_sha256': hashlib.sha256(raw).hexdigest(),
        'size': len(raw),
    }


@contextmanager
def temporary_worktree(root: Path | str, base_commit: str):
    """Create a detached `git worktree` at `base_commit` and always clean it up on exit (M-07)."""
    target_root = Path(root)
    with tempfile.TemporaryDirectory(prefix='onto-fw-wt-') as scratch:
        wt_dir = Path(scratch) / 'tree'
        _git(target_root, 'worktree', 'add', '--detach', str(wt_dir), base_commit)
        try:
            yield wt_dir
        finally:
            try:
                _git(target_root, 'worktree', 'remove', '--force', str(wt_dir))
            except WorkspaceError:
                pass


def apply_patch(worktree: Path | str, patch_path: Path | str) -> None:
    """Apply a saved candidate patch into ``worktree``; raises WorkspaceError('patch_conflict') on conflict."""
    patch_file = Path(patch_path)
    if not patch_file.is_file():
        raise WorkspaceError('候选补丁文件缺失', 409, 'patch_missing')
    proc = subprocess.run(  # NOSONAR(S4721) 固定 git apply 参数列表，不经 shell
        ['git', '-c', 'core.quotepath=false', 'apply', '--index', str(patch_file)],
        cwd=Path(worktree),
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    if proc.returncode != 0:
        # Retry without --index for non-staged worktree trees
        proc2 = subprocess.run(  # NOSONAR(S4721) 固定 git apply 参数列表，不经 shell
            ['git', '-c', 'core.quotepath=false', 'apply', str(patch_file)],
            cwd=Path(worktree),
            capture_output=True,
            text=True,
            encoding='utf-8',
        )
        if proc2.returncode != 0:
            detail = (proc2.stderr or proc.stderr or '补丁合并冲突').strip()[:200]
            raise WorkspaceError(f'候选补丁应用失败：{detail}', 409, 'patch_conflict')


def candidate_request_id(pid: str, run_id: str, attempt: int = 1) -> str:
    project = hashlib.sha256(pid.encode()).hexdigest()[:10]
    return f'flywheel-cand-{project}-{run_id.lower()}-{attempt}'


def _parse_candidate_id(resp: dict) -> str:
    return str(resp.get('candidate_id') or resp.get('id') or '')


def publish_and_submit(caller, run_id: str, automatic: bool):
    """After `/ontology-evolution --pattern` finishes: check rules & local scope, publish snapshot,
    save patch, restore workspace to base snapshot, and `POST /candidates` (M-06 / M-07)."""
    manager, pid, subject = caller.manager, caller.pid, caller.subject
    root = manager.project_root(pid)
    state = store.load(pid, subject)
    run = store.find(state, run_id)
    base_commit = (run.get('snapshot') or {}).get('commit')
    if not base_commit:
        raise WorkspaceError('缺少执行前快照，无法生成候选', 409, 'flywheel_blocked')

    # Commit the assistant's edits so checks & diff see everything cleanly
    snapshots.take(manager, pid, f"chore: 数据飞轮候选 {run_id} 修订")
    meta = read_candidate_meta(root)
    changed = checks.changed_paths(root, base_commit)

    # F-category / explicit skip / missing meta -> no_changes & restore workspace
    skipped_by_meta = not meta or meta.get('skip') is True or meta.get('no_candidate') is True
    if skipped_by_meta or not changed:
        reason_text = (meta or {}).get('reason') or '助手未生成候选改动（无修改、F 类问题或未写 candidate 清单）'
        snapshots.restore(manager, pid, base_commit, f'revert: 数据飞轮候选 {run_id} 未生成，恢复工作区')
        clear_candidate_meta(root)
        with store.update(pid, subject) as st:
            cur = store.find(st, run_id)
            cur.update(status='blocked', reason='no_changes', changed=0)
            store.note(cur, '未生成候选', reason_text, 'wait')
            return cur

    # Local scope check (M-06: non-index changed files <= 3 and all in declared_units)
    scope_res = check_local_scope(changed, meta.get('declared_units') or [])
    if not scope_res['ok']:
        snapshots.restore(manager, pid, base_commit, f'revert: 数据飞轮候选 {run_id} 越界退回，恢复工作区')
        clear_candidate_meta(root)
        with store.update(pid, subject) as st:
            cur = store.find(st, run_id)
            store.block(cur, scope_res['code'], '候选本地越界自检未通过', scope_res['message'])
            return cur

    # Rule + generalization checks (M-01 & M-03)
    check_result = checks.evaluate(manager, pid, base_commit, run.get('report'))
    if not check_result['passed']:
        snapshots.restore(manager, pid, base_commit, f'revert: 数据飞轮候选 {run_id} 检查未通过，恢复工作区')
        clear_candidate_meta(root)
        with store.update(pid, subject) as st:
            cur = store.find(st, run_id)
            cur.update(checks=check_result, changed=check_result['changed_count'],
                       check_groups=checks.groups(check_result))
            store.block(cur, 'checks_failed', '候选质量检查未通过',
                        f"未通过：{'、'.join(checks.failing(check_result))}。已恢复工作区。")
            return cur

    # Save patch BEFORE restoring workspace (M-06)
    cand_key = candidate_request_id(pid, run_id, int((run.get('candidate') or {}).get('attempt', 0)) + 1)
    patch_info = save_patch(root, cand_key, base_commit)

    # Publish candidate content as evaluation_snapshot (M-06)
    with store.update(pid, subject) as st:
        cur = store.find(st, run_id)
        cur.update(status='candidate_publishing', step=2, checks=check_result,
                   changed=check_result['changed_count'], check_groups=checks.groups(check_result))
        store.note(cur, '发布候选评测快照', '候选通过本地规则与范围检查，正在发布评测快照。', 'active')

    try:
        receipt = hub_packages.publish_content(
            manager, pid, root, cand_key, caller.hub_token, subject,
            allow_unbound=False, kind='evaluation_snapshot', delegated=caller.hub_delegation,
            author=caller.username, commit=check_result['head'], candidate_key=cand_key,
        )
    except Exception as exc:
        snapshots.restore(manager, pid, base_commit, f'revert: 数据飞轮候选 {run_id} 快照发布失败，恢复工作区')
        clear_candidate_meta(root)
        with store.update(pid, subject) as st:
            cur = store.find(st, run_id)
            code = getattr(exc, 'code', '')
            reason = 'checks_failed' if code == publish_checks.CODE_CHECK_FAILED else 'hub_failed'
            store.block(cur, reason, '候选快照发布失败', str(exc)[:store.TEXT_LIMIT], error=str(exc)[:store.TEXT_LIMIT])
            return cur

    # Always restore workspace back to clean base snapshot so workspace stays formal-release + user edits (M-07)
    snapshots.restore(manager, pid, base_commit, f'revert: 数据飞轮候选 {run_id} 快照已发出，工作区恢复至基础版本')
    clear_candidate_meta(root)

    # Submit candidate to evaluation service (Appendix A.7)
    linked = hub_packages.association(pid) or {}
    static_checks = receipt.get('static_checks') or check_result.get('static_checks') or {
        'critical': 0, 'warning': 0, 'checker_version': publish_checks.checker_version(),
    }
    submit_body = {
        'request_id': cand_key,
        'ontology_id': linked.get('ontology_id') or receipt.get('ontology_id') or '',
        'pattern_id': meta.get('pattern_id') or run.get('pattern_id') or '',
        'item_ids': list(meta.get('item_ids') or []),
        'base_release_id': run.get('base_release_id') or linked.get('release_id') or '',
        'snapshot_release_id': receipt['release_id'],
        'snapshot_digest': receipt.get('package_digest', ''),
        'declared_units': scope_res['declared_units'],
        'summary': str(meta.get('summary') or '')[:500],
        'static_checks': {
            'critical': int(static_checks.get('critical', 0)),
            'warning': int(static_checks.get('warning', 0)),
            'checker_version': str(static_checks.get('checker_version') or publish_checks.checker_version()),
        },
    }
    try:
        refresh = getattr(caller, 'refresh', '')
        submitted = (
            eval_client.submit_candidate(caller.token, submit_body, refresh=refresh)
            if refresh
            else eval_client.submit_candidate(caller.token, submit_body)
        )
    except WorkspaceError as exc:
        with store.update(pid, subject) as st:
            cur = store.find(st, run_id)
            store.block(cur, 'candidate_submit_failed', '提交候选验证失败', str(exc)[:store.TEXT_LIMIT],
                        error=str(exc)[:store.TEXT_LIMIT])
            return cur

    eval_candidate_id = _parse_candidate_id(submitted)
    eval_status = str(submitted.get('status') or 'checking')
    now = time.time()
    try:
        base_ontology_tree = _git(root, 'rev-parse', f'{base_commit}:ontology').strip()
    except WorkspaceError:
        base_ontology_tree = ''

    with store.update(pid, subject) as st:
        cur = store.find(st, run_id)
        cur.update(
            status='candidate_verifying',
            step=3,
            reason='',
            error='',
            candidate={
                'candidate_id': eval_candidate_id,
                'candidate_key': cand_key,
                'pattern_id': submit_body['pattern_id'],
                'base_release_id': submit_body['base_release_id'],
                'base_commit': base_commit,
                'base_ontology_tree': base_ontology_tree,
                'snapshot_release_id': receipt['release_id'],
                'snapshot_digest': receipt.get('package_digest', ''),
                'snapshot_version': receipt.get('version', ''),
                'declared_units': scope_res['declared_units'],
                'changed_paths': scope_res['changed_package_paths'],
                'summary': submit_body['summary'],
                'static_checks': submit_body['static_checks'],
                'eval_status': eval_status,
                'checked_at': now,
                'attempt': int((cur.get('candidate') or {}).get('attempt', 0)) + 1,
                **patch_info,
            },
        )
        store.note(cur, '已提交候选验证',
                   f"候选快照 {receipt.get('version') or receipt['release_id'][:8]} 已提交评测验证，工作区已恢复至基础版本。",
                   'active')
        _apply_remote_status(st, cur, submitted, caller=caller)
        return cur


def due_poll(run: dict) -> bool:
    if run.get('kind') != 'pattern' or run.get('status') != 'candidate_verifying':
        return False
    cand = run.get('candidate') or {}
    if not cand.get('candidate_id'):
        return False
    return time.time() - float(cand.get('checked_at') or 0) >= CANDIDATE_POLL_SECONDS


def _apply_remote_status(state: dict, run: dict, remote: dict, *, caller=None) -> str | None:
    """Update pattern run from `GET /candidates/{id}`. Returns `'auto_adopt'` if delegated auto-adopt should fire."""
    cand = run.get('candidate') or {}
    remote_status = str(remote.get('status') or '')
    cand['eval_status'] = remote_status
    cand['checked_at'] = time.time()
    for field in ('gate', 'test', 'recommendation', 'plan_digest', 'lesson_id', 'decision'):
        if field in remote and remote[field] is not None:
            cand[field] = remote[field]
    run['candidate'] = cand

    if remote_status in ('rejected_scope', 'blocked_duplicate'):
        title = '候选越界被拒' if remote_status == 'rejected_scope' else '候选与拉黑改动重复'
        text = ('评测服务核验到改动超出声明单元，已拒收候选。' if remote_status == 'rejected_scope'
                else '该改动摘要已在失败模式拉黑清单中，不再重复验证。')
        store.block(run, remote_status, title, text)
        return None
    if remote_status in ('gate_rejected', 'test_failed', 'not_adopted'):
        run.update(status='not_adopted', reason=remote_status, human_hold=True)
        store.note(run, '候选未采纳', f'评测验证未通过或未采纳（{remote_status}），经验由评测侧沉淀。', 'wait')
        return None
    if remote_status == 'returned':
        run.update(status='returned', reason='release_gate_culprit', human_hold=True)
        store.note(run, '候选被发布门禁退回', '合并门禁二分定位该候选引入退化，已退回。', 'fail')
        return None
    if remote_status == 'withdrawn':
        run.update(status='ignored', reason='withdrawn', human_hold=True)
        store.note(run, '候选已撤回', '候选验证已撤回。', 'wait')
        return None
    if remote_status == 'released':
        run.update(status='adopted', reason='released', human_hold=True)
        store.note(run, '候选已正式发布', '该候选已随正式版本发布。')
        return None
    if remote_status == 'adopted':
        run.update(status='adopted', reason='', human_hold=False)
        store.note(run, '候选已采纳', '候选已进入待发布队列。')
        return None
    if remote_status == 'waiting_auth':
        if caller and caller.present and caller.token:
            return 'resume'
        store.note(run, '候选测试层待授权',
                   '门槛层已通过，但测试层缺少有效登录凭据，请打开飞轮重新登录恢复或开启后台委托。', 'wait')
        return None
    if remote_status in ('awaiting_decision', 'evaluated', 'need_confirm', 'inconclusive'):
        recommendation = remote.get('recommendation')
        settings = state['settings']
        eval_grant = (state.get('delegation') or {}).get('evaluation') or {}
        can_auto = (
            remote_status != 'inconclusive'
            and settings.get('publish')
            and settings.get('auto_adopt')
            and recommendation == 'adopt'
            and (bool(caller and caller.present) or bool(eval_grant.get('auto_adopt')))
        )
        if can_auto:
            return 'auto_adopt'
        run.update(
            status='awaiting_adoption',
            reason='inconclusive' if remote_status == 'inconclusive' else '',
            human_hold=True,
        )
        note_text = (
            '候选验证结果统计不确定，请人工评估后决定采纳或拒绝。'
            if remote_status == 'inconclusive'
            else f"候选验证完成（评测建议：{recommendation or '待人工评估'}），请决定采纳或拒绝。"
        )
        store.note(run, '等待确认采纳', note_text, 'wait')
        return None
    return None


def poll(caller) -> None:
    """Poll in-flight pattern candidates (every CANDIDATE_POLL_SECONDS)."""
    if not caller.token:
        return
    state = store.load(caller.pid, caller.subject)
    watched = [run for run in state['runs'] if due_poll(run)]
    if not watched:
        return
    fetched = {}
    for run in watched:
        cid = run['candidate']['candidate_id']
        try:
            fetched[run['id']] = eval_client.get_candidate(caller.token, cid)
        except WorkspaceError:
            continue
    to_auto_adopt = []
    to_resume = []
    with store.update(caller.pid, caller.subject) as st:
        for run_id, remote in fetched.items():
            run = store.find(st, run_id)
            if run['status'] != 'candidate_verifying':
                continue
            action = _apply_remote_status(st, run, remote, caller=caller)
            if action == 'auto_adopt':
                to_auto_adopt.append((run_id, run['candidate']['candidate_id']))
            elif action == 'resume':
                to_resume.append((run_id, run['candidate']['candidate_id']))
    for run_id, cid in to_resume:
        try:
            resumed = eval_client.resume_candidate(caller.token, cid, refresh=getattr(caller, 'refresh', ''))
        except WorkspaceError:
            continue
        with store.update(caller.pid, caller.subject) as st:
            run = store.find(st, run_id)
            if run['status'] == 'candidate_verifying':
                _apply_remote_status(st, run, resumed, caller=caller)
    for run_id, cid in to_auto_adopt:
        decide(caller, run_id, 'adopt', reason='自动采纳：候选验证通过且开启了自动采纳授权', automatic=True)


def decide(caller, run_id: str, decision: str, *, reason: str = '', automatic: bool = False) -> dict:
    """Adopt or reject a verified candidate (Appendix A.7)."""
    if decision not in ('adopt', 'reject'):
        raise WorkspaceError('候选裁决只能是 adopt 或 reject', 400, 'invalid_argument')
    state = store.load(caller.pid, caller.subject)
    run = store.find(state, run_id)
    cand = run.get('candidate') or {}
    cid = cand.get('candidate_id')
    if run.get('kind') != 'pattern' or not cid:
        raise WorkspaceError('该运行没有可裁决的候选', 409, 'flywheel_blocked')
    req_id = f"cand-dec-{run_id.lower()}-{decision}"
    credential = caller.token
    if automatic and not caller.present:
        credential = grants.credential(state, 'evaluation') or caller.token
    remote = eval_client.decide_candidate(credential, cid, request_id=req_id, decision=decision, reason=reason)
    with store.update(caller.pid, caller.subject) as st:
        cur = store.find(st, run_id)
        if decision == 'adopt':
            cur.update(status='adopted', reason='', human_hold=False, adopted_at=time.time())
            cur['candidate'] = {**(cur.get('candidate') or {}), 'eval_status': remote.get('status', 'adopted'),
                                'decision': remote.get('decision') or {'decision': 'adopt', 'reason': reason}}
            store.note(cur, '自动采纳候选' if automatic else '人工采纳候选', '候选已进入待发布队列。')
        else:
            cur.update(status='not_adopted', reason='user_rejected', human_hold=True)
            cur['candidate'] = {**(cur.get('candidate') or {}), 'eval_status': remote.get('status', 'not_adopted'),
                                'decision': remote.get('decision') or {'decision': 'reject', 'reason': reason}}
            store.note(cur, '已拒绝候选', reason or '人工拒绝该候选。', 'wait')
        return cur
