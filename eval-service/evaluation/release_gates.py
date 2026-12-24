"""Package-level release gates: 1-4 adopted candidates, halving bisection, human approval and formal release (E-23/A.8)."""
from datetime import datetime, timezone
import io
import time
import zipfile
from typing import Literal

import yaml
from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import calibration, candidates as candidate_mod, gate_sets, lessons, plans, quality_evidence
from .core import Failure, digest
from .store import gate_owner

MAX_CANDIDATES_PER_GATE = 4


def _iso_now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _strip_sha256(value):
    s = str(value or '').strip().lower()
    return s[7:] if s.startswith('sha256:') else s


def _zip_entries(raw_bytes):
    out = {}
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split('/', 1)
            rel = parts[1] if len(parts) == 2 else parts[0]
            out[rel] = zf.read(info.filename)
    return out


def verify_snapshot_matches_release(snapshot_raw, release_raw):
    """Verify file-by-file byte equality between candidate snapshot and formal release, except manifest.yaml version."""
    snap_files = _zip_entries(snapshot_raw)
    rel_files = _zip_entries(release_raw)
    if set(snap_files) != set(rel_files):
        extra_s = sorted(set(snap_files) - set(rel_files))
        extra_r = sorted(set(rel_files) - set(snap_files))
        return False, f'文件清单不一致（快照多出 {extra_s}，正式版多出 {extra_r}）'
    for path in sorted(snap_files):
        if path in ('manifest.yaml', 'manifest.yml'):
            sm = yaml.safe_load(snap_files[path]) or {}
            rm = yaml.safe_load(rel_files[path]) or {}
            sm_cmp = {k: v for k, v in sm.items() if k != 'version'}
            rm_cmp = {k: v for k, v in rm.items() if k != 'version'}
            if sm_cmp != rm_cmp:
                return False, 'manifest.yaml 除 version 外的字段不一致'
        elif snap_files[path] != rel_files[path]:
            return False, f'文件内容不一致：{path}'
    return True, ''


def map_gate_decision(comp_result, static_checks=None):
    """Map Stage 1 comparison statistical verdict + flags + L0 critical static checks to pass / need_confirm / reject."""
    if isinstance(static_checks, dict) and int(static_checks.get('critical') or 0) > 0:
        return 'reject'
    if not comp_result:
        return 'need_confirm'
    verdict = comp_result.get('verdict')
    flags = comp_result.get('flags') or []
    if verdict in ('regressed',):
        return 'reject'
    if verdict in ('incomparable', 'invalid', 'inconclusive') or not verdict:
        return 'need_confirm'
    if verdict == 'non_inferior' and not flags:
        return 'pass'
    return 'need_confirm'


def _make_halving_subsets(candidate_ids, prefix='s'):
    mid = max(1, len(candidate_ids) // 2)
    return [
        {'subset_id': f'{prefix}1', 'candidate_ids': list(candidate_ids[:mid]),
         'snapshot_release_id': None, 'snapshot_digest': '', 'comparison_id': '',
         'status': 'pending', 'verdict': None},
        {'subset_id': f'{prefix}2', 'candidate_ids': list(candidate_ids[mid:]),
         'snapshot_release_id': None, 'snapshot_digest': '', 'comparison_id': '',
         'status': 'pending', 'verdict': None},
    ]


def _find_gate(store, gid):
    with store.lock:
        row = store.db.execute("SELECT owner FROM records WHERE kind='release-gates' AND id=?", (gid,)).fetchone()
    if not row:
        raise Failure('release_gate_not_found', '发布门禁记录不存在', 404)
    return store.get(row['owner'], gid, 'release-gates')


def _public_gate(record):
    """Render release gate strictly matching Appendix A.8."""
    comp = record.get('comparison_result') or {}
    subsets = record.get('subsets') or []
    bisect = {'round': int(record.get('bisect_round') or 1), 'subsets': subsets} if subsets else None
    out = {k: v for k, v in record.items() if k not in ('delegation', 'decision_requests', 'release_requests', 'subset_requests')}
    formal_receipt = record.get('formal_release_receipt') or {}
    out.update({
        'release_gate_id': record['id'],
        'statistical': comp.get('verdict') if isinstance(comp, dict) else None,
        'flags': list(comp.get('flags') or []) if isinstance(comp, dict) else [],
        'verdict': record.get('verdict'),
        'located': list(record.get('located') or []),
        'bisect': bisect,
        'decision': record.get('decision'),
        'formal_release_version': record.get('formal_release_version') or formal_receipt.get('version') or None,
    })
    return out


def _find_record_by_id(store, kind, rid):
    if not rid:
        return None
    with store.lock:
        row = store.db.execute("SELECT owner FROM records WHERE kind=? AND id=?", (kind, rid)).fetchone()
    if not row:
        return None
    try:
        return store.get(row['owner'], rid, kind)
    except Failure:
        return None


def _sha256_prefixed(value):
    s = str(value or '').strip().lower()
    if not s:
        return ''
    return s if s.startswith('sha256:') else f'sha256:{s}'


def _extract_evidence_fingerprint(store, comparison_id, gate_record=None):
    """Build EvidenceFingerprint + consumer_runtime dict from the gate's comparison runs (A.10)."""
    existing = dict((gate_record or {}).get('fingerprint') or {})
    comp_rec = _find_record_by_id(store, 'comparisons', comparison_id or (gate_record or {}).get('comparison_id', ''))
    run = None
    if comp_rec:
        runs_map = comp_rec.get('runs') or {}
        for arm in ('candidate', 'baseline'):
            cand = _find_record_by_id(store, 'runs', runs_map.get(arm, ''))
            has_evidence_meta = bool(cand) and any(cand.get(k) for k in ('fingerprint', 'model', 'judge_meta'))
            if has_evidence_meta:
                run = cand
                break
    fp = dict(existing)
    consumer_runtime = None
    if run:
        run_fp = run.get('fingerprint') or {}
        c_rt = run_fp.get('consumer_runtime')
        if isinstance(c_rt, dict):
            consumer_runtime = c_rt
            if c_rt.get('build_revision') and not fp.get('consumer_build'):
                fp['consumer_build'] = str(c_rt['build_revision'])
        # eval_set_revision_digest: prefer immutable eval_set_revisions.digest snapshot
        eval_set_id = run_fp.get('eval_set_id') or run.get('eval_set_id') or ''
        eval_set_rev = run_fp.get('eval_set_revision') if run_fp.get('eval_set_revision') is not None else run.get('case_revision')
        if not fp.get('eval_set_revision_digest') and eval_set_id and eval_set_rev is not None:
            rev_row = store.get_eval_set_revision(eval_set_id, eval_set_rev)
            if rev_row and rev_row.get('digest'):
                fp['eval_set_revision_digest'] = _sha256_prefixed(rev_row['digest'])
            else:
                fp['eval_set_revision_digest'] = _sha256_prefixed(digest({'eval_set_id': eval_set_id, 'revision': eval_set_rev}))
        # answer_profile_digest
        ans_digest = run_fp.get('model_profile_digest') or (run.get('model') or {}).get('profile_digest') or ''
        if ans_digest and not fp.get('answer_profile_digest'):
            fp['answer_profile_digest'] = _sha256_prefixed(ans_digest)
        # judge_rubric_digest
        rubric = run_fp.get('rubric_digest') or (run.get('judge_meta') or {}).get('rubric_digest') or ''
        if rubric and not fp.get('judge_rubric_digest'):
            fp['judge_rubric_digest'] = str(rubric)
        # data_source
        src = run.get('source') or {}
        if not fp.get('data_source') or fp.get('data_source') == 'none':
            src_mode = src.get('mode') or 'none'
            src_id = src.get('id') or ''
            src_rev = src.get('revision') or ''
            if src_mode == 'none':
                fp['data_source'] = 'none'
            else:
                fp['data_source'] = ':'.join(p for p in (src_mode, src_id, str(src_rev) if src_rev else '') if p)[:128]
        # trials
        repeats = run_fp.get('repeat_count') or run.get('repeat_count')
        if repeats and 'trials' not in fp:
            try:
                fp['trials'] = max(1, int(repeats))
            except (TypeError, ValueError):
                pass
    # Fallback eval_set_revision_digest from gate_record.eval_set_summary when comparison has no run record (e.g. direct API test)
    if not fp.get('eval_set_revision_digest') and gate_record:
        summary = gate_record.get('eval_set_summary') or {}
        gs_id = summary.get('gate_set_id') or ''
        gs_rev = summary.get('revision')
        if gs_id and gs_rev is not None:
            rev_row = store.get_eval_set_revision(gs_id, gs_rev)
            if rev_row and rev_row.get('digest'):
                fp['eval_set_revision_digest'] = _sha256_prefixed(rev_row['digest'])
    return fp, consumer_runtime


def apply_comparison_result(store, gid, comp_result, *, comparison_id=''):
    """Apply a finished gate comparison result to a release gate record."""
    record = _find_gate(store, gid)
    g_owner = gate_owner(record['ontology_id'])
    verdict = map_gate_decision(comp_result, record.get('static_checks'))
    subsets = list(record.get('subsets') or [])
    bisect_round = int(record.get('bisect_round') or 0)
    if verdict == 'pass':
        status = 'ready'
    elif verdict == 'need_confirm':
        status = 'ready'
    else:
        if len(record['candidate_ids']) > 1:
            status = 'bisect_needed'
            if not subsets:
                subsets = _make_halving_subsets(record['candidate_ids'])
                bisect_round = 1
        else:
            status = 'failed'
    eff_cid = comparison_id or record.get('comparison_id', '')
    fp, c_runtime = _extract_evidence_fingerprint(store, eff_cid, record)
    saved = store.save(g_owner, gid, dict(
        record,
        comparison_id=eff_cid,
        comparison_result=comp_result,
        fingerprint=fp or record.get('fingerprint') or {},
        consumer_runtime=c_runtime or record.get('consumer_runtime'),
        verdict=verdict,
        final_decision='pass' if verdict == 'pass' else record.get('final_decision'),
        status=status,
        subsets=subsets,
        bisect_round=bisect_round,
        updated_at=time.time(),
    ))
    return _public_gate(saved)


def create_release_gate(store, packages, judge_settings, owner, token, body, *, grant=None, on_created=None):
    ontology_id = body.ontology_id
    if grant and grant['ontology_id'] != ontology_id:
        raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
    g_owner = gate_owner(ontology_id)
    intent = body.model_dump()
    existing = store.lookup_request(g_owner, 'release-gates', body.request_id, intent)
    if existing:
        return _public_gate(existing)

    # Check A/A gate pause (E-15)
    if calibration.latest_aa(store, ontology_id)['gate_paused']:
        raise Failure('gate_paused_by_aa', '连续两次 A/A 标定异常，该知识包发布门禁已暂停', 409)

    # Validate 1-4 adopted candidates sharing base_release_id
    if not (1 <= len(body.candidate_ids) <= MAX_CANDIDATES_PER_GATE):
        raise Failure('candidate_count_invalid', f'发布门禁须包含 1–{MAX_CANDIDATES_PER_GATE} 个已采纳候选', 422)
    cands = []
    allowed_union = set()
    for cid in body.candidate_ids:
        c = store.get(g_owner, cid, 'candidates')
        if c.get('status') != 'adopted':
            raise Failure('candidate_not_adopted', f"候选 {cid} 状态为 {c.get('status')}，仅 adopted 候选可进入发布门禁", 409)
        if c.get('base_release_id') != body.base_release_id:
            raise Failure('base_release_mismatch', f'候选 {cid} 的基线版本与发布门禁不一致', 409)
        allowed_union.update(candidate_mod.extract_unit_paths(c.get('declared_units') or []))
        cands.append(c)

    snap_receipt = packages.receipt(ontology_id, body.snapshot_release_id, token)
    if snap_receipt.get('kind') != 'evaluation_snapshot' or snap_receipt.get('change_type') != 'modeling_content':
        raise Failure('snapshot_invalid', '发布门禁快照必须是建模发布的 evaluation_snapshot（change_type=modeling_content）', 422)
    if body.snapshot_digest and _strip_sha256(body.snapshot_digest) != _strip_sha256(snap_receipt.get('package_digest')):
        raise Failure('snapshot_digest_mismatch', '发布门禁快照摘要与 Hub 回执不一致', 409)

    # Appendix A.8: merged snapshot changed non-index files MUST fall within union of candidate declared_units!
    base_receipt = packages.receipt(ontology_id, body.base_release_id, token)
    base_raw, _ = packages.fetch(base_receipt, token)
    snap_raw, _ = packages.fetch(snap_receipt, token)
    diff_info = candidate_mod.diff_package_files(base_raw, snap_raw)
    if allowed_union:
        for path in diff_info['non_index_files']:
            if candidate_mod._normalize_unit_path(path) not in allowed_union:
                raise Failure('release_scope_exceeded', f'合并快照改动文件 {path} 超出候选声明单元并集', 422)

    gs = gate_sets.get_gate_set(store, ontology_id)
    gs_cases = (gs or {}).get('cases') or []
    plan = plans.create_plan(
        store, g_owner, 'release_gate', body.request_id,
        rules={'delta': body.delta, 'candidate_ids': list(body.candidate_ids)},
        case_ids=[c['case_id'] for c in gs_cases if c.get('case_id')],
        seed=digest([ontology_id, body.snapshot_release_id])[:16],
    )

    comp_result = body.comparison_result
    if comp_result is None and body.comparison_id:
        try:
            comp = store.get(owner, body.comparison_id, 'comparisons')
            comp_result = comp.get('result')
        except Failure:
            comp_result = None
    init_fp, init_runtime = _extract_evidence_fingerprint(store, body.comparison_id or '')

    static_checks = dict(body.static_checks or {'critical': 0, 'warning': 0, 'checker_version': ''})
    verdict = None
    status = 'queued'
    subsets = []
    bisect_round = 0
    if int(static_checks.get('critical') or 0) > 0:
        verdict = 'reject'
        status = 'bisect_needed' if len(body.candidate_ids) > 1 else 'failed'
        if status == 'bisect_needed':
            subsets = _make_halving_subsets(body.candidate_ids)
            bisect_round = 1
    elif comp_result is not None:
        verdict = map_gate_decision(comp_result, static_checks)
        if verdict in ('pass', 'need_confirm'):
            status = 'ready'
        else:
            if len(body.candidate_ids) > 1:
                status = 'bisect_needed'
                subsets = _make_halving_subsets(body.candidate_ids)
                bisect_round = 1
            else:
                status = 'failed'

    snap_ref = {k: snap_receipt[k] for k in ('ontology_id', 'release_id', 'version', 'package_digest', 'kind', 'change_type') if k in snap_receipt}
    snap_digest = 'sha256:' + _strip_sha256(snap_receipt.get('package_digest'))
    record = store.create(g_owner, 'release-gates', {
        'ontology_id': ontology_id,
        'base_release_id': body.base_release_id,
        'snapshot_release_id': body.snapshot_release_id,
        'snapshot_digest': snap_digest,
        'snapshot_ref': snap_ref,
        'snapshot_creator': snap_receipt.get('creator') or owner,
        'candidate_ids': list(body.candidate_ids),
        'static_checks': static_checks,
        'comparison_id': body.comparison_id or '',
        'comparison_result': comp_result,
        'fingerprint': init_fp,
        'consumer_runtime': init_runtime,
        'plan_id': plan['plan_id'],
        'plan_digest': 'sha256:' + _strip_sha256(plan['digest']),
        'eval_set_summary': {'gate_set_id': gs['id'], 'revision': gs['revision'], 'case_count': len(gs_cases)} if gs else {},
        'verdict': verdict,
        'final_decision': 'pass' if verdict == 'pass' else None,
        'status': status,
        'subsets': subsets,
        'bisect_round': bisect_round,
        'located': [],
        'decision': None,
        'approvals': [],
        'decision_requests': {},
        'release_requests': {},
        'subset_requests': {},
        'formal_release_id': None,
        'creator': owner,
        'delegation': grant['key'] if grant else '',
        'created_at': time.time(),
    }, body.request_id, identity=intent)

    # Step 5 hook: automatically kick off package-level gate comparison when queued with no pre-supplied result!
    if status == 'queued' and on_created is not None:
        updated = on_created(owner, record, token, grant)
        if updated is not None:
            record = updated
    return _public_gate(record)


def complete_subset_result(store, gid, subset_id, passed, *, comparison_id='', verdict_label=None):
    """Apply finished subset comparison result; advance bisection, return culprits & mark gate failed (A.8).

    ``passed=None`` marks an execution/config failure (`status='failed', verdict='invalid'`) so a broken
    subset comparison never silently exonerates a culprit or falsely blames an innocent candidate.
    """
    record = _find_gate(store, gid)
    g_owner = gate_owner(record['ontology_id'])
    subsets = [dict(s) for s in (record.get('subsets') or [])]
    target = next((s for s in subsets if s['subset_id'] == subset_id), None)
    if not target:
        raise Failure('subset_not_found', '二分测试子集不存在', 404)
    if passed is None:
        target['status'] = 'failed'
        target['verdict'] = verdict_label or 'invalid'
    else:
        target['status'] = 'completed'
        target['verdict'] = verdict_label or ('pass' if passed else 'reject')
    if comparison_id:
        target['comparison_id'] = comparison_id

    culprits = list(record.get('located') or [])
    status = record['status']
    bisect_round = int(record.get('bisect_round') or 1)

    if passed is False:
        cids = target['candidate_ids']
        if len(cids) == 1:
            cid = cids[0]
            if cid not in culprits:
                culprits.append(cid)
            cand = store.get(g_owner, cid, 'candidates')
            store.save(g_owner, cid, dict(cand, status='returned', updated_at=time.time()))
            pat = store.get_pattern(cand['pattern_id'])
            if pat:
                streak = int(pat.get('rejected_streak', 0)) + 1
                new_ps = 'escalated' if streak >= candidate_mod.ESCALATION_STREAK else pat['status']
                store.put_pattern(dict(pat, rejected_streak=streak, status=new_ps))
            lessons.draft_lesson(store, record['ontology_id'], cand['pattern_id'], cid, 'returned',
                                 summary=f'发布门禁二分定位退回（{gid}）',
                                 blocked_digest=cand.get('diff_digest'))
        else:
            bisect_round += 1
            subsets.extend(_make_halving_subsets(cids, prefix=f'{subset_id}_'))

    pending_left = [s for s in subsets if s['status'] not in ('completed', 'failed')]
    if not pending_left:
        # Appendix A.8: once bisection finishes locating culprits (or all subsets reach terminal state),
        # gate transitions to 'failed'.
        status = 'failed'

    saved = store.save(g_owner, gid, dict(
        record, subsets=subsets, bisect_round=bisect_round,
        located=culprits, status=status, updated_at=time.time(),
    ))
    return _public_gate(saved)


def submit_subset_snapshot(store, packages, gid, subset_id, owner, token, body, *, grant=None, on_subset=None):
    """Register a bisection subset snapshot per Appendix A.8 and run or record its comparison."""
    record = _find_gate(store, gid)
    g_owner = gate_owner(record['ontology_id'])
    req_map = dict(record.get('subset_requests') or {})
    key = f'{subset_id}:{body.request_id}'
    intent = {'snapshot_release_id': body.snapshot_release_id, 'snapshot_digest': body.snapshot_digest, 'passed': body.passed}
    if body.request_id and key in req_map:
        if req_map[key] != intent:
            raise Failure('request_conflict', '同一 request_id 对应不同的子集快照输入', 409)
        return _public_gate(record)

    subsets = [dict(s) for s in (record.get('subsets') or [])]
    target = next((s for s in subsets if s['subset_id'] == subset_id), None)
    if not target:
        raise Failure('subset_not_found', '二分测试子集不存在', 404)

    if body.snapshot_release_id:
        snap_receipt = packages.receipt(record['ontology_id'], body.snapshot_release_id, token)
        if snap_receipt.get('kind') != 'evaluation_snapshot' or snap_receipt.get('change_type') != 'modeling_content':
            raise Failure('snapshot_invalid', '二分子集快照必须是建模发布的 evaluation_snapshot', 422)
        if body.snapshot_digest and _strip_sha256(body.snapshot_digest) != _strip_sha256(snap_receipt.get('package_digest')):
            raise Failure('snapshot_digest_mismatch', '二分子集快照摘要与 Hub 回执不一致', 409)
        target['snapshot_release_id'] = body.snapshot_release_id
        target['snapshot_digest'] = 'sha256:' + _strip_sha256(snap_receipt.get('package_digest'))

    if body.request_id:
        req_map[key] = intent
    record = store.save(g_owner, gid, dict(record, subsets=subsets, subset_requests=req_map, updated_at=time.time()))

    if body.passed is not None:
        return complete_subset_result(store, gid, subset_id, body.passed, comparison_id=body.comparison_id)

    if on_subset is not None and target.get('snapshot_release_id'):
        updated = on_subset(owner, record, subset_id, target['snapshot_release_id'], token, grant)
        if updated is not None:
            return _public_gate(updated)
    return _public_gate(record)


def decide_release_gate(store, http, config, judge_settings, gid, actor_id, token, decision, reason, *, request_id=''):
    """Human decision (approve / reject / override) with verdict gating, separation & idempotency (A.8)."""
    record = _find_gate(store, gid)
    ontology_id = record['ontology_id']
    g_owner = gate_owner(ontology_id)

    req_map = dict(record.get('decision_requests') or {})
    if request_id and request_id in req_map:
        prev = req_map[request_id]
        if prev.get('decision') != decision or prev.get('reason') != reason:
            raise Failure('request_conflict', '同一 request_id 对应不同的门禁决定输入', 409)
        return _public_gate(record)

    verdict = record.get('verdict')
    if record.get('status') != 'released':
        if decision in ('approve', 'reject') and verdict != 'need_confirm':
            raise Failure('invalid_decision_for_verdict', 'approve 和 reject 仅适用于 verdict=need_confirm 的发布门禁', 409)
        if decision == 'override' and verdict != 'reject':
            raise Failure('invalid_decision_for_verdict', 'override（人工放行）仅适用于 verdict=reject 的发布门禁', 409)

    gs = gate_sets.get_gate_set(store, ontology_id)
    stewards = (gs or {}).get('stewards') or []
    if len(stewards) >= 2 and actor_id == record.get('snapshot_creator') and decision in ('approve', 'override'):
        raise Failure('approver_separation_required', '多人维护的知识包不能由候选快照创建者本人批准发布', 403, 'authorization')
    self_approved = len(stewards) <= 1 and decision in ('approve', 'override')

    now_iso = _iso_now()
    decision_obj = {
        'decision': decision, 'by': actor_id, 'reason': reason,
        'at': now_iso, 'self_approved': self_approved,
    }
    approvals = list(record.get('approvals') or []) + [decision_obj]
    mapped = 'approved' if decision == 'approve' else ('rejected' if decision == 'reject' else 'override')
    new_status = record['status']
    if record['status'] != 'released':
        new_status = 'ready' if mapped in ('approved', 'override') else 'failed'
    if request_id:
        req_map[request_id] = {'decision': decision, 'reason': reason}

    saved = store.save(g_owner, gid, dict(
        record, final_decision=mapped, status=new_status, decision=decision_obj,
        approvals=approvals, decision_requests=req_map, updated_at=time.time(),
    ))

    # Post-hoc decision after formal release appends a new evidence revision to Hub (E-26)!
    evidence_delivery = None
    if record.get('status') == 'released' and record.get('formal_release_receipt'):
        cands = [store.get(g_owner, cid, 'candidates') for cid in record['candidate_ids']]
        h_ids = gate_sets.holdout_case_ids(store, ontology_id)
        visibility = 'holdout_sealed' if h_ids else 'eval_set_visible_to_modeling'
        fp, c_runtime = _extract_evidence_fingerprint(store, saved.get('comparison_id', ''), saved)
        ev_payload = quality_evidence.assemble(
            formal_receipt=record['formal_release_receipt'],
            gate_record=saved,
            calibration_health=calibration.judge_health(store, judge_settings),
            candidates=cands,
            visibility=visibility,
            fingerprint=fp or None,
            consumer_runtime=c_runtime or saved.get('consumer_runtime'),
            decision_override=mapped,
            decided_by='user',
            approver=actor_id,
            reason=reason,
        )
        evidence_delivery = quality_evidence.deliver(
            store, http, config, actor_id, token, ontology_id, record['formal_release_id'], ev_payload,
        )
    return {**_public_gate(saved), **({'evidence_delivery': evidence_delivery} if evidence_delivery else {})}


def finalize_release(store, packages, http, config, judge_settings, gid, actor_id, token,
                     release_id, *, request_id='', release_digest=''):
    """Verify byte equality with candidate snapshot, push ks.quality-evidence/v1 to Hub & graduate cases (A.8/A.10)."""
    record = _find_gate(store, gid)
    ontology_id = record['ontology_id']
    g_owner = gate_owner(ontology_id)

    req_map = dict(record.get('release_requests') or {})
    if request_id and request_id in req_map:
        prev = req_map[request_id]
        if prev.get('release_id') != release_id or (release_digest and prev.get('release_digest') != release_digest):
            raise Failure('request_conflict', '同一 request_id 对应不同的正式版本绑定输入', 409)
        return _public_gate(record)

    if record['status'] == 'released' and record.get('formal_release_id') == release_id:
        return _public_gate(record)
    final_dec = record.get('final_decision')
    if final_dec not in ('pass', 'approved', 'override') and record.get('verdict') != 'pass':
        raise Failure('gate_not_passed', '发布门禁尚未通过或获批，不能绑定正式版本', 409)

    formal_receipt = packages.receipt(ontology_id, release_id, token)
    if formal_receipt.get('kind') != 'release':
        raise Failure('not_a_release', '绑定目标必须是正式版本（kind=release）', 422)
    if release_digest and _strip_sha256(release_digest) != _strip_sha256(formal_receipt.get('package_digest')):
        raise Failure('release_digest_mismatch', '正式版本摘要与 Hub 回执不一致', 409)

    snap_receipt = packages.receipt(ontology_id, record['snapshot_release_id'], token)
    snap_raw, _ = packages.fetch(snap_receipt, token)
    formal_raw, _ = packages.fetch(formal_receipt, token)
    ok, mismatch_reason = verify_snapshot_matches_release(snap_raw, formal_raw)
    if not ok:
        raise Failure('release_content_mismatch', f'正式版本与门禁快照内容不一致：{mismatch_reason}', 409)

    cands = [store.get(g_owner, cid, 'candidates') for cid in record['candidate_ids']]
    gs = gate_sets.get_gate_set(store, ontology_id)
    h_ids = gate_sets.holdout_case_ids(store, ontology_id)
    visibility = 'holdout_sealed' if h_ids else 'eval_set_visible_to_modeling'
    dec_info = record.get('decision') or {}
    decided_by = 'user' if dec_info.get('by') else 'rule'
    fp, c_runtime = _extract_evidence_fingerprint(store, record.get('comparison_id', ''), record)

    ev_payload = quality_evidence.assemble(
        formal_receipt=formal_receipt,
        gate_record=record,
        calibration_health=calibration.judge_health(store, judge_settings),
        candidates=cands,
        fingerprint=fp or None,
        consumer_runtime=c_runtime or record.get('consumer_runtime'),
        visibility=visibility,
        decided_by=decided_by,
        approver=dec_info.get('by'),
        reason=dec_info.get('reason'),
    )
    delivery = quality_evidence.deliver(store, http, config, actor_id, token, ontology_id, release_id, ev_payload)

    # E-19: graduate capability cases (2 consecutive passes) and demote failing regression cases (skip on override).
    comp_cases = (record.get('comparison_result') or {}).get('cases') or []
    passed_ids = [c['case_id'] for c in comp_cases if c.get('case_id') and c.get('class') in ('stable_pass', 'fixed')]
    failed_ids = [c['case_id'] for c in comp_cases if c.get('case_id') and c.get('class') in ('regressed', 'still_failing')]
    gate_sets.graduate_cases(store, ontology_id, passed_ids, failed_case_ids=failed_ids,
                             is_override=(final_dec == 'override'))

    # Mark candidates released & linked suggestion items adopted
    for cand in cands:
        store.save(g_owner, cand['id'], dict(cand, status='released', formal_release_id=release_id, updated_at=time.time()))
        for iid in cand.get('item_ids') or ():
            store.update_suggestion_item(iid, status='adopted', candidate_id=cand['id'])

    if request_id:
        req_map[request_id] = {'release_id': release_id, 'release_digest': release_digest}
    saved = store.save(g_owner, gid, dict(
        record, status='released', formal_release_id=release_id,
        formal_release_receipt={k: formal_receipt[k] for k in ('ontology_id', 'release_id', 'version', 'package_digest', 'kind') if k in formal_receipt},
        evidence_delivery=delivery, release_requests=req_map,
        released_at=time.time(), released_by=actor_id, updated_at=time.time(),
    ))
    return _public_gate(saved)


def register(app, prefix, store, packages, http, config, judge_settings, actor, package_access, delegations, ref_model, *,
             on_created=None, on_subset=None):
    class ReleaseGateCreateBody(BaseModel):
        model_config = ConfigDict(extra='forbid')
        request_id: str = Field(min_length=1, max_length=96, pattern=r'^[a-zA-Z0-9_-]+$')
        ontology_id: str = Field(min_length=1, max_length=128)
        base_release_id: str = Field(min_length=1, max_length=128)
        snapshot_release_id: str = Field(min_length=1, max_length=128)
        snapshot_digest: str = Field(default='', max_length=128)
        candidate_ids: list[str] = Field(min_length=1, max_length=MAX_CANDIDATES_PER_GATE)
        static_checks: dict | None = None
        comparison_id: str = Field(default='', max_length=128)
        comparison_result: dict | None = None
        delta: float = Field(default=0.05, gt=0.0, le=0.5)

    class SubsetBody(BaseModel):
        model_config = ConfigDict(extra='forbid')
        request_id: str = Field(default='', max_length=96, pattern=r'^(|[a-zA-Z0-9_-]+)$')
        snapshot_release_id: str = Field(default='', max_length=128)
        snapshot_digest: str = Field(default='', max_length=128)
        passed: bool | None = None
        comparison_id: str = Field(default='', max_length=128)

    class GateDecisionBody(BaseModel):
        model_config = ConfigDict(extra='forbid')
        request_id: str = Field(default='', max_length=96, pattern=r'^(|[a-zA-Z0-9_-]+)$')
        decision: Literal['approve', 'reject', 'override']
        reason: str = Field(min_length=1, max_length=2000)

    class GateReleaseBody(BaseModel):
        model_config = ConfigDict(extra='forbid')
        request_id: str = Field(default='', max_length=96, pattern=r'^(|[a-zA-Z0-9_-]+)$')
        release_id: str = Field(min_length=1, max_length=128)
        release_digest: str = Field(default='', max_length=128)

    @app.post(f'{prefix}/release-gates', status_code=201)
    def create(body: ReleaseGateCreateBody, request: Request):
        grant = delegations.verify(request)
        if grant:
            owner = grant['owner']
            token, _ = delegations.login(grant)
        else:
            owner, token = actor(request)
            package_access.require(owner, token, body.ontology_id)
        return create_release_gate(store, packages, judge_settings, owner, token, body, grant=grant, on_created=on_created)

    @app.get(f'{prefix}/release-gates')
    def listing(request: Request, ontology_id: str = Query(min_length=1, max_length=128)):
        grant = delegations.verify(request)
        if grant:
            if grant['ontology_id'] != ontology_id:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
        else:
            owner, token = actor(request)
            package_access.require(owner, token, ontology_id)
        items = [_public_gate(r) for r in store.list(gate_owner(ontology_id), 'release-gates', 0, 200)['items']]
        return {'ontology_id': ontology_id, 'items': items}

    @app.get(f'{prefix}/release-gates/{{gid}}')
    def get_one(gid: str, request: Request):
        grant = delegations.verify(request)
        record = _find_gate(store, gid)
        if grant:
            if grant['ontology_id'] != record['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
        else:
            owner, token = actor(request)
            package_access.require(owner, token, record['ontology_id'])
        return _public_gate(record)

    @app.post(f'{prefix}/release-gates/{{gid}}/subsets/{{subset_id}}')
    def subset(gid: str, subset_id: str, body: SubsetBody, request: Request):
        grant = delegations.verify(request)
        record = _find_gate(store, gid)
        if grant:
            if grant['ontology_id'] != record['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
            owner = grant['owner']
            token, _ = delegations.login(grant)
        else:
            owner, token = actor(request)
            package_access.require(owner, token, record['ontology_id'])
        return submit_subset_snapshot(store, packages, gid, subset_id, owner, token, body, grant=grant, on_subset=on_subset)

    @app.post(f'{prefix}/release-gates/{{gid}}/decision')
    def decision(gid: str, body: GateDecisionBody, request: Request):
        if delegations.verify(request):
            raise Failure('user_login_required', '发布门禁人工决定必须使用用户本人登录', 403, 'authorization')
        owner, token = actor(request)
        record = _find_gate(store, gid)
        package_access.require(owner, token, record['ontology_id'])
        return decide_release_gate(store, http, config, judge_settings, gid, owner, token,
                                   body.decision, body.reason, request_id=body.request_id)

    @app.post(f'{prefix}/release-gates/{{gid}}/release')
    def release(gid: str, body: GateReleaseBody, request: Request):
        grant = delegations.verify(request)
        record = _find_gate(store, gid)
        if grant:
            if grant['ontology_id'] != record['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
            # Appendix A.8 / A.11: delegated release is allowed when verdict=pass OR human approved/overrode (no auto_adopt required!).
            if record.get('verdict') != 'pass' and record.get('final_decision') not in ('pass', 'approved', 'override'):
                raise Failure('gate_not_passed', '委托仅允许在门禁通过或人工批准/放行后绑定正式发布', 403, 'authorization')
            owner = grant['owner']
            token, _ = delegations.login(grant)
        else:
            owner, token = actor(request)
            package_access.require(owner, token, record['ontology_id'])
        return finalize_release(store, packages, http, config, judge_settings, gid, owner, token,
                                body.release_id, request_id=body.request_id, release_digest=body.release_digest)
