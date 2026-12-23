# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Release batching, git-worktree merge, release-gate submission, bisection, and formal release (M-07)."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from .. import eval_client, hub_packages, publish_checks
from ..workspace import WorkspaceError, _git
from . import candidates, grants, intake, snapshots, store

GATE_POLL_SECONDS = 120
MAX_CANDIDATES_PER_BATCH = 4


def _req_id(prefix: str, pid: str, run_id: str, suffix: str = '') -> str:
    proj = hashlib.sha256(pid.encode()).hexdigest()[:10]
    tail = f'-{suffix}' if suffix else ''
    return f'flywheel-{prefix}-{proj}-{run_id.lower()}{tail}'


def _gate_id(resp: dict) -> str:
    return str(resp.get('release_gate_id') or resp.get('id') or '')


def _gate_verdict(resp: dict) -> str:
    return str(resp.get('verdict') or resp.get('gate_decision') or '')


def _gate_located(resp: dict) -> list[str]:
    located = resp.get('located')
    if isinstance(located, list):
        return [str(x) for x in located if x]
    culprits = resp.get('located_culprits')
    if isinstance(culprits, list):
        return [str(x) for x in culprits if x]
    return []


def _gate_subsets(resp: dict) -> list[dict]:
    bisect = resp.get('bisect')
    if isinstance(bisect, dict) and isinstance(bisect.get('subsets'), list):
        return [s for s in bisect['subsets'] if isinstance(s, dict)]
    if isinstance(resp.get('subsets'), list):
        return [s for s in resp['subsets'] if isinstance(s, dict)]
    return []


def _declared_paths(cand_run: dict) -> set[str]:
    cand = cand_run.get('candidate') or {}
    units = cand.get('declared_units') or []
    return {u['path'] for u in candidates.normalize_declared_units(units)}


def queued_candidates(state: dict) -> list[dict]:
    """Adopted pattern runs not yet assigned to an active/released release gate, oldest first."""
    items = []
    for run in state['runs']:
        if run.get('kind') != 'pattern' or run.get('status') != 'adopted':
            continue
        if run.get('release_run_id') or not (run.get('candidate') or {}).get('candidate_id'):
            continue
        items.append(run)
    items.sort(key=lambda r: float(r.get('adopted_at') or r.get('received_at') or 0))
    return items


def _ontology_tree(root: Path | str | None, commit: str, cached: str = '') -> str:
    """Resolve the git tree hash of ``ontology/`` at ``commit``.

    Candidate generation restores the workspace via a forward `revert:` commit whose ``ontology/`` tree is
    byte-identical to the prior base commit even though the commit SHA advances (e.g., new report files or
    revert commit metadata). Comparing ``<commit>:ontology`` keeps candidates built on the same package
    content batch-compatible while still rejecting real ontology edits.
    """
    if cached:
        return cached
    if not root or not commit:
        return ''
    try:
        return _git(Path(root), 'rev-parse', f'{commit}:ontology').strip()
    except WorkspaceError:
        return ''


def _same_ontology_base(
    root: Path | str | None,
    first_commit: str,
    first_tree: str,
    second_commit: str,
    second_tree: str,
) -> bool:
    if first_commit == second_commit:
        return True
    t1 = _ontology_tree(root, first_commit, first_tree)
    t2 = _ontology_tree(root, second_commit, second_tree)
    return bool(t1 and t2 and t1 == t2)


def select_batch(
    state: dict,
    current_release_id: str,
    *,
    root: Path | str | None = None,
) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Partition queued adopted candidates into (compatible_batch, to_return_with_reason).

    Enforces M-07 rules:
    - All candidates in one batch must share `base_release_id` (matching current release) and the same
      `ontology/` content tree (allowing intermediate `revert:`/report commits that leave `ontology/` intact);
    - Declared units within a batch must not overlap; later conflicting candidates are returned for regeneration.
    """
    queued = queued_candidates(state)
    if not queued:
        return [], []
    compatible: list[dict] = []
    returned: list[tuple[dict, str]] = []
    used_units: set[str] = set()
    batch_base_commit = ''
    batch_base_tree = ''
    for run in queued:
        cand = run.get('candidate') or {}
        base_rel = cand.get('base_release_id') or run.get('base_release_id') or ''
        base_commit = cand.get('base_commit') or ''
        base_tree = cand.get('base_ontology_tree') or ''
        if current_release_id and base_rel != current_release_id:
            returned.append((run, 'base_changed'))
            continue
        if not base_commit or not cand.get('patch_path'):
            returned.append((run, 'patch_missing'))
            continue
        if batch_base_commit and not _same_ontology_base(root, batch_base_commit, batch_base_tree, base_commit, base_tree):
            returned.append((run, 'base_commit_changed'))
            continue
        units = _declared_paths(run)
        if used_units & units:
            returned.append((run, 'unit_overlap'))
            continue
        if len(compatible) >= MAX_CANDIDATES_PER_BATCH:
            break
        if not batch_base_commit:
            batch_base_commit = base_commit
            batch_base_tree = _ontology_tree(root, base_commit, base_tree)
        used_units |= units
        compatible.append(run)
    return compatible, returned


def batch_ready(state: dict, compatible: list[dict]) -> list[dict]:
    """Apply `release_batch` policy (`each` vs `batch` with size/hours threshold)."""
    if not compatible:
        return []
    settings = state['settings']
    policy = settings.get('release_batch') or 'each'
    if policy == 'each':
        return compatible[:1]
    target_size = max(2, min(MAX_CANDIDATES_PER_BATCH, int(settings.get('release_batch_size') or 2)))
    if len(compatible) >= target_size:
        return compatible[:target_size]
    wait_hours = max(1, int(settings.get('release_batch_hours') or 24))
    oldest_at = float(compatible[0].get('adopted_at') or compatible[0].get('received_at') or 0)
    if oldest_at and (time.time() - oldest_at) >= wait_hours * 3600:
        return compatible[:target_size]
    return []


def has_active_release(state: dict) -> bool:
    return any(
        run.get('kind') == 'release'
        and run.get('status') in ('waiting_release', 'merging', 'release_gating', 'bisecting', 'release_hold', 'releasing')
        for run in state['runs']
    )


def maybe_start_batch(caller, current_release_id: str) -> dict | None:
    """When no release run is active and adopted candidates satisfy batch policy, merge and open a release gate."""
    if not caller.token or not caller.can_publish:
        return None
    state = store.load(caller.pid, caller.subject)
    if has_active_release(state):
        return None
    root = caller.manager.project_root(caller.pid)
    compatible, to_return = select_batch(state, current_release_id, root=root)
    if to_return:
        with store.update(caller.pid, caller.subject) as st:
            for item, why in to_return:
                cur = store.find(st, item['id'])
                if cur.get('status') == 'adopted':
                    cur.update(status='returned', reason=why, human_hold=True)
                    msg = ('基础版本或基线提交已变化，请基于最新版本重新生成候选。' if why != 'unit_overlap'
                           else '与同批其他候选改动单元重叠，已退回等待重新生成。')
                    store.note(cur, '候选退回重做', msg, 'wait')
    picked = batch_ready(state, compatible)
    if not picked:
        return None
    return start_gate(caller, [run['id'] for run in picked], automatic=True)


def start_gate(caller, candidate_run_ids: list[str], *, automatic: bool = True) -> dict:
    """Merge selected adopted candidates in a detached git worktree, publish merged snapshot, and POST /release-gates."""
    manager, pid, subject = caller.manager, caller.pid, caller.subject
    root = manager.project_root(pid)
    linked = hub_packages.association(pid) or {}
    state = store.load(pid, subject)
    cand_runs = [store.find(state, rid) for rid in candidate_run_ids]
    if not cand_runs:
        raise WorkspaceError('没有可合并的已采纳候选', 409, 'flywheel_blocked')
    first_cand = cand_runs[0].get('candidate') or {}
    base_commit = first_cand.get('base_commit') or ''
    base_tree = _ontology_tree(root, base_commit, first_cand.get('base_ontology_tree') or '')
    base_release_id = first_cand.get('base_release_id') or linked.get('release_id') or ''
    for other in cand_runs[1:]:
        oc = other.get('candidate') or {}
        if not _same_ontology_base(root, base_commit, base_tree, oc.get('base_commit') or '', oc.get('base_ontology_tree') or ''):
            raise WorkspaceError('所选候选基于不同的知识包内容基线，无法合并到同一发布批次', 409, 'base_commit_changed')
    base_version = cand_runs[0].get('base_version') or linked.get('version') or ''
    eval_cand_ids = [r['candidate']['candidate_id'] for r in cand_runs]
    patch_paths = [root / r['candidate']['patch_path'] for r in cand_runs]

    with store.update(pid, subject) as st:
        rel_run = store.new_run(
            st,
            kind='release',
            status='merging',
            mode='auto' if automatic else 'manual',
            human_hold=False,
            release_id=base_release_id,
            base_release_id=base_release_id,
            base_version=base_version,
            version=base_version,
            release_gate={
                'candidate_run_ids': list(candidate_run_ids),
                'candidate_ids': eval_cand_ids,
                'base_release_id': base_release_id,
                'base_commit': base_commit,
                'patch_paths': [r['candidate']['patch_path'] for r in cand_runs],
                'submitted_subsets': {},
            },
        )
        for rid in candidate_run_ids:
            store.find(st, rid)['release_run_id'] = rel_run['id']
        store.note(rel_run, '开始合并候选并准备门禁快照',
                   f'合并 {len(candidate_run_ids)} 个已采纳候选到临时工作树并执行规则检查。', 'active')
        rel_run_id = rel_run['id']

    merge_req_id = _req_id('merge', pid, rel_run_id, '1')
    try:
        with candidates.temporary_worktree(root, base_commit) as wt:
            for patch_path in patch_paths:
                candidates.apply_patch(wt, patch_path)
            static_checks = publish_checks.ensure_frozen_rules(wt)
            receipt = hub_packages.publish_content(
                manager, pid, wt, merge_req_id, caller.hub_token, subject,
                allow_unbound=False, kind='evaluation_snapshot', delegated=caller.hub_delegation,
                author=caller.username, commit=base_commit, candidate_key=merge_req_id,
            )
    except Exception as exc:
        with store.update(pid, subject) as st:
            cur = store.find(st, rel_run_id)
            code = getattr(exc, 'code', '')
            reason = 'patch_conflict' if code == 'patch_conflict' else (
                'checks_failed' if code == publish_checks.CODE_CHECK_FAILED else 'merge_failed')
            store.block(cur, reason, '候选合并或快照发布失败', str(exc)[:store.TEXT_LIMIT],
                        error=str(exc)[:store.TEXT_LIMIT])
            for rid in candidate_run_ids:
                store.find(st, rid).pop('release_run_id', None)
            return cur

    gate_body = {
        'request_id': merge_req_id,
        'ontology_id': linked.get('ontology_id') or receipt.get('ontology_id') or '',
        'base_release_id': base_release_id,
        'snapshot_release_id': receipt['release_id'],
        'snapshot_digest': receipt.get('package_digest', ''),
        'candidate_ids': eval_cand_ids,
        'static_checks': {
            'critical': int(static_checks.get('critical', 0)),
            'warning': int(static_checks.get('warning', 0)),
            'checker_version': str(static_checks.get('checker_version') or publish_checks.checker_version()),
        },
    }
    try:
        gate_resp = eval_client.create_release_gate(caller.token, gate_body)
    except WorkspaceError as exc:
        with store.update(pid, subject) as st:
            cur = store.find(st, rel_run_id)
            store.block(cur, 'release_gate_submit_failed', '提交发布门禁失败', str(exc)[:store.TEXT_LIMIT],
                        error=str(exc)[:store.TEXT_LIMIT])
            for rid in candidate_run_ids:
                store.find(st, rid).pop('release_run_id', None)
            return cur

    gid = _gate_id(gate_resp)
    now = time.time()
    with store.update(pid, subject) as st:
        cur = store.find(st, rel_run_id)
        cur['status'] = 'release_gating'
        cur['release_gate'].update(
            release_gate_id=gid,
            snapshot_release_id=receipt['release_id'],
            snapshot_digest=receipt.get('package_digest', ''),
            snapshot_version=receipt.get('version', ''),
            static_checks=gate_body['static_checks'],
            eval_status=str(gate_resp.get('status') or 'queued'),
            checked_at=now,
        )
        store.note(cur, '已提交包层发布门禁',
                   f"合并快照 {receipt.get('version') or receipt['release_id'][:8]} 已进入发布门禁 {gid[:8]}。", 'active')
        follow_up = _apply_gate_status(st, cur, gate_resp)
    if follow_up == 'bisect':
        _backfill_subsets(caller, rel_run_id, gate_resp)
    elif follow_up == 'auto_release':
        finalize_release(caller, rel_run_id, automatic=True)
    return store.find(store.load(pid, subject), rel_run_id)


def _apply_gate_status(state: dict, run: dict, remote: dict) -> str | None:
    """Apply `GET /release-gates/{id}` state to `kind='release'` run. Returns `'bisect' | 'auto_release' | None`."""
    rg = run.get('release_gate') or {}
    remote_status = str(remote.get('status') or '')
    verdict = _gate_verdict(remote)
    rg.update(
        eval_status=remote_status,
        comparison_id=remote.get('comparison_id') or rg.get('comparison_id') or '',
        statistical=remote.get('statistical') or rg.get('statistical') or '',
        flags=list(remote.get('flags') or []),
        verdict=verdict,
        located=_gate_located(remote),
        bisect=remote.get('bisect'),
        decision=remote.get('decision'),
        checked_at=time.time(),
    )
    run['release_gate'] = rg

    if remote_status == 'bisect_needed':
        run['status'] = 'bisecting'
        store.note(run, '合并门禁触发二分定位', '正在按子集生成快照回填评测服务，定位引起退化的候选。', 'active')
        return 'bisect'
    located_ids = set(rg.get('located') or [])
    candidate_ids = list(rg.get('candidate_ids') or [])
    is_single_candidate = len(candidate_ids) <= 1
    decision_obj = remote.get('decision') if isinstance(remote.get('decision'), dict) else {}
    human_decision = decision_obj.get('decision')
    single_unlocated_reject = (
        remote_status == 'failed'
        and verdict == 'reject'
        and is_single_candidate
    )
    if single_unlocated_reject and not located_ids and human_decision != 'reject':
        run.update(status='release_hold', reason='gate_reject', human_hold=True)
        store.note(
            run,
            '发布门禁判定拒绝',
            '单候选发布门禁判定拒绝；请驳回退回重做，或在人工评估风险可控时由本人登录执行人工放行。',
            'wait',
        )
        return None
    if remote_status in ('failed', 'cancelled'):
        bisect_inconclusive = (not is_single_candidate and not located_ids and human_decision != 'reject')
        for rid in rg.get('candidate_run_ids') or []:
            cand_run = next((r for r in state['runs'] if r['id'] == rid), None)
            if not cand_run:
                continue
            cand_id = (cand_run.get('candidate') or {}).get('candidate_id')
            if cand_id and cand_id in located_ids:
                cand_run.update(status='returned', reason='release_gate_culprit', human_hold=True)
                store.note(cand_run, '二分定位为退化候选', '该候选在发布门禁合并定位中被认定引起退化，已退回。', 'fail')
            elif located_ids:
                # 其余无辜候选退回待发布队列，下次重新合并
                cand_run.pop('release_run_id', None)
                if cand_run.get('status') == 'adopted':
                    store.note(cand_run, '退回待发布队列', '排除退化候选后将重新合并并提交发布门禁。', 'wait')
            elif human_decision == 'reject':
                cand_run.update(status='returned', reason='gate_rejected_by_user', human_hold=True)
                store.note(cand_run, '发布门禁已被人工驳回', '该候选关联的发布门禁被人工驳回，已退回重做。', 'fail')
            elif bisect_inconclusive:
                cand_run.update(status='returned', reason='bisect_unlocated', human_hold=True)
                store.note(cand_run, '二分定位未能隔离单一退化候选', '合并门禁二分未定位出单一退化候选（子集异常或交互退化），已退回等待复核。', 'fail')
            else:
                cand_run.update(status='returned', reason='release_gate_failed', human_hold=True)
                store.note(cand_run, '发布门禁未通过', '该候选关联的发布门禁失败或已取消，已退回重做。', 'fail')
        run.update(
            status='failed',
            reason='gate_rejected_by_user' if human_decision == 'reject' else (
                'bisect_unlocated' if bisect_inconclusive else 'release_gate_failed'
            ),
            human_hold=True,
        )
        store.note(run, '发布门禁未通过',
                   f"已定位退化候选 {len(located_ids)} 个并退回，其余候选已回到待发布队列。" if located_ids
                   else ('发布门禁已被人工驳回。' if human_decision == 'reject' else (
                       '合并门禁二分定位未能识别单一退化候选（可能为子集对比执行失败或候选组合交互退化），批次候选已退回待排查。'
                       if bisect_inconclusive else '发布门禁未通过或已取消。'
                   )), 'fail')
        return None
    if remote_status == 'released':
        run.update(status='released', reason='', human_hold=True)
        return None
    if remote_status == 'ready':
        human_approved = human_decision in ('approve', 'override')
        if verdict == 'pass' or human_approved:
            if state['settings'].get('publish'):
                return 'auto_release'
            run.update(status='release_hold', reason='ready_to_release', human_hold=True)
            store.note(run, '发布门禁已通过，等待确认发正式版', '关闭自动发布时需人工确认后发布正式版本。', 'wait')
            return None
        if verdict in ('need_confirm', 'reject'):
            run.update(status='release_hold', reason=f'gate_{verdict}', human_hold=True)
            label = '发布门禁需人工确认' if verdict == 'need_confirm' else '发布门禁判定拒绝'
            hint = ('请由具备审批权限的成员决定批准或驳回。' if verdict == 'need_confirm'
                    else '门禁判定拒绝；仅在人工评估风险可控时可通过本人登录执行人工放行。')
            store.note(run, label, hint, 'wait')
            return None
    return None


def _backfill_subsets(caller, rel_run_id: str, gate_resp: dict) -> None:
    """Build and upload a snapshot for each bisect subset missing `snapshot_release_id` (Appendix A.8 / M-07)."""
    manager, pid, subject = caller.manager, caller.pid, caller.subject
    root = manager.project_root(pid)
    state = store.load(pid, subject)
    run = store.find(state, rel_run_id)
    rg = run.get('release_gate') or {}
    gid = rg.get('release_gate_id')
    if not gid:
        return
    base_commit = rg['base_commit']
    submitted_subsets = dict(rg.get('submitted_subsets') or {})
    # Map eval candidate_id -> saved patch path
    patch_by_cid = {}
    for rid in rg.get('candidate_run_ids') or []:
        cand_run = next((r for r in state['runs'] if r['id'] == rid), None)
        if cand_run and (cand_run.get('candidate') or {}).get('candidate_id'):
            patch_by_cid[cand_run['candidate']['candidate_id']] = root / cand_run['candidate']['patch_path']

    for subset in _gate_subsets(gate_resp):
        subset_id = str(subset.get('subset_id') or subset.get('id') or '')
        if not subset_id or subset.get('snapshot_release_id') or subset_id in submitted_subsets:
            continue
        sub_cids = [str(cid) for cid in (subset.get('candidate_ids') or [])]
        sub_req_id = _req_id('sub', pid, rel_run_id, subset_id)
        try:
            with candidates.temporary_worktree(root, base_commit) as wt:
                for cid in sub_cids:
                    if cid not in patch_by_cid:
                        raise WorkspaceError(f'缺少子集候选 {cid} 的补丁文件', 409, 'patch_missing')
                    candidates.apply_patch(wt, patch_by_cid[cid])
                publish_checks.ensure_frozen_rules(wt)
                receipt = hub_packages.publish_content(
                    manager, pid, wt, sub_req_id, caller.hub_token, subject,
                    allow_unbound=False, kind='evaluation_snapshot', delegated=caller.hub_delegation,
                    author=caller.username, commit=base_commit, candidate_key=sub_req_id,
                )
            eval_client.submit_release_gate_subset(
                caller.token, gid, subset_id,
                request_id=sub_req_id,
                snapshot_release_id=receipt['release_id'],
                snapshot_digest=receipt.get('package_digest', ''),
            )
            submitted_subsets[subset_id] = receipt['release_id']
        except Exception as exc:
            with store.update(pid, subject) as st:
                cur = store.find(st, rel_run_id)
                store.note(cur, f'二分子集 {subset_id} 快照回填失败', str(exc)[:store.TEXT_LIMIT], 'fail')
            return

    if submitted_subsets != dict(rg.get('submitted_subsets') or {}):
        with store.update(pid, subject) as st:
            cur = store.find(st, rel_run_id)
            cur['release_gate']['submitted_subsets'] = submitted_subsets
            store.note(cur, '已回填二分子集快照', f'共回填 {len(submitted_subsets)} 个子集快照，等待评测服务定位。')


def due_poll(run: dict) -> bool:
    if run.get('kind') != 'release' or run.get('status') not in ('release_gating', 'bisecting'):
        return False
    rg = run.get('release_gate') or {}
    if not rg.get('release_gate_id'):
        return False
    return time.time() - float(rg.get('checked_at') or 0) >= GATE_POLL_SECONDS


def poll(caller) -> None:
    if not caller.token:
        return
    state = store.load(caller.pid, caller.subject)
    watched = [run for run in state['runs'] if due_poll(run)]
    if not watched:
        return
    fetched = {}
    for run in watched:
        gid = run['release_gate']['release_gate_id']
        try:
            fetched[run['id']] = eval_client.get_release_gate(caller.token, gid)
        except WorkspaceError:
            continue
    follow_ups = []
    with store.update(caller.pid, caller.subject) as st:
        for run_id, remote in fetched.items():
            run = store.find(st, run_id)
            if run['status'] not in ('release_gating', 'bisecting'):
                continue
            action = _apply_gate_status(st, run, remote)
            if action:
                follow_ups.append((run_id, action, remote))
    for run_id, action, remote in follow_ups:
        if action == 'bisect':
            _backfill_subsets(caller, run_id, remote)
        elif action == 'auto_release':
            finalize_release(caller, run_id, automatic=True)


def decide(caller, run_id: str, decision: str, *, reason: str) -> dict:
    """User-only manual decision (`approve` | `reject` | `override`) on a held release gate (Appendix A.8)."""
    if not caller.present:
        raise WorkspaceError('发布门禁审批只能由用户本人登录执行', 403, 'user_login_required')
    if decision not in ('approve', 'reject', 'override'):
        raise WorkspaceError('门禁审批决定只能是 approve、reject 或 override', 400, 'invalid_argument')
    if not str(reason or '').strip():
        raise WorkspaceError('门禁审批必须填写理由', 400, 'invalid_argument')
    state = store.load(caller.pid, caller.subject)
    run = store.find(state, run_id)
    rg = run.get('release_gate') or {}
    gid = rg.get('release_gate_id')
    if run.get('kind') != 'release' or not gid:
        raise WorkspaceError('该运行没有可审批的发布门禁', 409, 'flywheel_blocked')
    req_id = _req_id('gdec', caller.pid, run_id, decision)
    remote = eval_client.decide_release_gate(
        caller.token, gid, request_id=req_id, decision=decision, reason=str(reason).strip()[:500],
    )
    with store.update(caller.pid, caller.subject) as st:
        cur = store.find(st, run_id)
        cur['release_gate']['decision'] = remote.get('decision') or {
            'decision': decision, 'by': caller.username, 'reason': str(reason).strip(),
        }
        if decision == 'reject':
            cur.update(status='failed', reason='gate_rejected_by_user', human_hold=True)
            for rid in cur['release_gate'].get('candidate_run_ids') or []:
                crun = next((r for r in st['runs'] if r['id'] == rid), None)
                if crun:
                    crun.update(status='returned', reason='gate_rejected_by_user', human_hold=True)
            store.note(cur, '人工驳回发布门禁', str(reason).strip(), 'fail')
            return cur
        store.note(cur, '人工放行发布门禁' if decision == 'override' else '人工批准发布门禁', str(reason).strip())
    return finalize_release(caller, run_id, automatic=False)


def finalize_release(caller, run_id: str, *, automatic: bool) -> dict:
    """Publish the exact gated content as a formal Hub release, bind to release gate, and merge patches into workspace."""
    manager, pid, subject = caller.manager, caller.pid, caller.subject
    root = manager.project_root(pid)
    state = store.load(pid, subject)
    run = store.find(state, run_id)
    rg = run.get('release_gate') or {}
    gid = rg.get('release_gate_id')
    if run.get('kind') != 'release' or not gid:
        raise WorkspaceError('该运行没有可发布的门禁记录', 409, 'flywheel_blocked')
    base_commit = rg['base_commit']
    patch_paths = [root / rel for rel in (rg.get('patch_paths') or [])]
    rel_req_id = _req_id('rel', pid, run_id, '1')

    with store.update(pid, subject) as st:
        cur = store.find(st, run_id)
        cur.update(status='releasing', reason='', error='', publish_mode='auto' if automatic else 'manual')
        store.note(cur, '正在发布正式版本', '使用与门禁快照逐文件一致的合并内容发布正式版本。', 'active')

    try:
        with candidates.temporary_worktree(root, base_commit) as wt:
            for patch_path in patch_paths:
                candidates.apply_patch(wt, patch_path)
            # Update .ontology-state/publish-check.json on workspace after verified merge rules pass
            receipt = hub_packages.publish_content(
                manager, pid, wt, rel_req_id, caller.hub_token, subject,
                allow_unbound=False, kind='release', delegated=caller.hub_delegation,
                author=caller.username, commit=base_commit, rule_check_override_reason='',
            )
    except Exception as exc:
        with store.update(pid, subject) as st:
            cur = store.find(st, run_id)
            store.block(cur, 'hub_failed', '正式版本发布失败', str(exc)[:store.TEXT_LIMIT],
                        error=str(exc)[:store.TEXT_LIMIT])
            return cur

    # Bind formal release to release gate so evaluation service writes Hub quality evidence (Appendix A.8 / A.10)
    credential = caller.token
    if automatic and not caller.present:
        credential = grants.credential(state, 'evaluation') or caller.token
    bind_error = ''
    try:
        eval_client.bind_release_gate_release(
            credential, gid,
            request_id=_req_id('bind', pid, run_id, '1'),
            release_id=receipt['release_id'],
            release_digest=receipt.get('package_digest', ''),
        )
    except WorkspaceError as exc:
        bind_error = str(exc)[:store.TEXT_LIMIT]

    # Merge the batch patches into the workspace to align with the formal release (M-07 step 7.3)
    pre_merge = snapshots.take(manager, pid, f'chore: 正式版本 {receipt["version"]} 合入前工作区快照')
    merge_conflict = ''
    try:
        for patch_path in patch_paths:
            candidates.apply_patch(root, patch_path)
        snapshots.take(manager, pid, f'feat(ontology): 飞轮门禁发布 {receipt["version"]} 合入补丁')
        publish_checks.run_and_record(root)
    except WorkspaceError as exc:
        merge_conflict = str(exc)[:store.TEXT_LIMIT]
        snapshots.restore(manager, pid, pre_merge['commit'],
                          f'revert: 正式版本 {receipt["version"]} 工作区合入冲突，恢复合入前内容')

    with store.update(pid, subject) as st:
        cur = store.find(st, run_id)
        cur.update(
            target_version=receipt['version'],
            published_release_id=receipt['release_id'],
            published_digest=receipt.get('package_digest', ''),
            published_committed_at=receipt.get('committed_at', ''),
            published_at=time.time(),
            snapshot=pre_merge,
        )
        cur['release_gate'].update(
            formal_release_id=receipt['release_id'],
            formal_version=receipt['version'],
            bind_error=bind_error,
        )
        for rid in cur['release_gate'].get('candidate_run_ids') or []:
            crun = next((r for r in st['runs'] if r['id'] == rid), None)
            if crun:
                crun.update(status='released', target_version=receipt['version'],
                            published_release_id=receipt['release_id'])
                store.note(crun, '已随正式版本发布', f"已合入正式版本 {intake.version_label(receipt['version'])}。")
        intake.expire(st, receipt['release_id'], receipt.get('committed_at', ''))
        if merge_conflict:
            store.block(cur, 'workspace_merge_conflict', '正式版本已发布，工作区补丁合入冲突',
                        f"正式版本 {intake.version_label(receipt['version'])} 已发布到 Hub，但合入工作区时冲突（{merge_conflict}），请人工合并对齐。",
                        error=merge_conflict)
        else:
            cur.update(status='released', reason='', human_hold=True)
            note_msg = f"正式版本 {intake.version_label(receipt['version'])} 已发布，工作区已同步合入补丁。"
            if bind_error:
                note_msg += f"（门禁绑定质量证据待重试：{bind_error}）"
            store.note(cur, '正式版本发布完成', note_msg)
        return cur
