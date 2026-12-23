"""Candidate verification against failure patterns (E-23 Part 1, Appendix A.7).

Enforces 4 pre-checks (Hub receipt kind/change_type/base_release_id/snapshot_digest, package zip diff scope
<=3 non-index files all strictly in declared_units, lesson blocked_digest blacklist, active pattern with no
other open candidate), pre-registers an append-only verification plan (E-24), runs or evaluates one-sided
Fisher exact tests for gate & test tiers with guard loss limits, enforces delegation auto_adopt policy,
escalates rejected_streak >= 3, and automatically drafts a lesson (E-25) on every outcome.
"""
from datetime import datetime, timezone
import io
import logging
import math
import threading
import time
import zipfile
from typing import Literal

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import lessons, patterns, plans
from .core import Failure, digest
from .store import gate_owner

logger = logging.getLogger(__name__)

MAX_NON_INDEX_FILES = 3
FISHER_ALPHA = 0.05
ESCALATION_STREAK = 3
INDEX_FILES = frozenset(('manifest.yaml', 'index.md', 'objects/index.md', 'operations/index.md'))
OPEN_STATUSES = ('checking', 'gate_running', 'test_running', 'waiting_auth', 'inconclusive', 'awaiting_decision')
DECIDABLE_STATUSES = ('checking', 'gate_running', 'test_running', 'waiting_auth', 'gate_rejected', 'test_failed', 'inconclusive', 'awaiting_decision')
WORKSPACE_PREFIX_MAP = (
    ('ontology/object/', 'objects/'),
    ('ontology/operation/', 'operations/'),
    ('ontology/metric/', 'metrics/'),
    ('ontology/rule/', 'rules/'),
    ('ontology/relation/', 'relations/'),
)


def _iso_now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _strip_sha256(value):
    s = str(value or '').strip().lower()
    return s[7:] if s.startswith('sha256:') else s


def _normalize_unit_path(raw_path):
    p = str(raw_path or '').strip().replace('\\', '/').lstrip('./')
    for ws_prefix, pkg_prefix in WORKSPACE_PREFIX_MAP:
        if p.startswith(ws_prefix):
            return pkg_prefix + p[len(ws_prefix):]
    return p


def extract_unit_paths(declared_units):
    """Extract normalized exact relative package paths from A.7 declared_units [{path, section}]."""
    paths = set()
    for unit in declared_units or ():
        raw = unit.get('path') if isinstance(unit, dict) else unit
        norm = _normalize_unit_path(raw)
        if norm:
            paths.add(norm)
    return paths


def fisher_one_sided(base_pass, base_fail, cand_pass, cand_fail):
    """Exact one-sided Fisher test that candidate pass rate > baseline pass rate (stdlib only)."""
    n_base = base_pass + base_fail
    n_cand = cand_pass + cand_fail
    total_pass = base_pass + cand_pass
    total = n_base + n_cand
    if total == 0 or n_base == 0 or n_cand == 0:
        return 1.0
    denom = math.comb(total, total_pass)
    if denom == 0:
        return 1.0
    max_cand_pass = min(n_cand, total_pass)
    p = 0.0
    for k in range(cand_pass, max_cand_pass + 1):
        other = total_pass - k
        if 0 <= other <= n_base:
            p += math.comb(n_cand, k) * math.comb(n_base, other) / denom
    return min(1.0, round(p, 6))


def _zip_files(raw_bytes):
    """Extract relative package paths (stripping top ontology_id/ prefix) -> bytes."""
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split('/', 1)
            rel = parts[1] if len(parts) == 2 else parts[0]
            files[rel] = zf.read(info.filename)
    return files


def _is_index_file(rel_path):
    """Strictly exempt only the 4 Appendix A.7 index/manifest files."""
    norm = str(rel_path or '').strip().replace('\\', '/').lstrip('./').lower()
    return norm in INDEX_FILES


def diff_package_files(base_raw, cand_raw):
    """Compute changed files, non-index changed files, and deterministic server-side diff digest."""
    base_map = _zip_files(base_raw)
    cand_map = _zip_files(cand_raw)
    all_paths = sorted(set(base_map) | set(cand_map))
    changed = [p for p in all_paths if base_map.get(p) != cand_map.get(p)]
    non_index = [p for p in changed if not _is_index_file(p)]
    digest_parts = [[p, digest(cand_map.get(p, b'').decode('utf-8', 'replace'))] for p in non_index]
    return {
        'changed_files': changed,
        'non_index_files': non_index,
        'diff_digest': 'sha256:' + digest(digest_parts),
    }


def _scope_matches(non_index_files, declared_units):
    """Exact normalized path check: every changed non-index file must be declared (<= 3 files)."""
    if len(non_index_files) > MAX_NON_INDEX_FILES:
        return False, f'改动了 {len(non_index_files)} 个非索引文件，超过上限 {MAX_NON_INDEX_FILES}'
    declared = extract_unit_paths(declared_units)
    if not declared:
        return False, '未声明改动单元（declared_units）'
    for path in non_index_files:
        norm = _normalize_unit_path(path)
        if norm not in declared:
            return False, f'改动文件 {path} 超出声明的单元范围'
    return True, ''


def _public_candidate(record):
    """Render candidate strictly matching Appendix A.7 while retaining internal convenience aliases."""
    out = {k: v for k, v in record.items() if k not in ('delegation', 'decision_requests')}
    out['candidate_id'] = record['id']
    out.setdefault('gate', None)
    out.setdefault('test', None)
    out.setdefault('recommendation', None)
    out.setdefault('plan_digest', '')
    out.setdefault('lesson_id', None)
    out.setdefault('decision', None)
    return out


def _has_open_candidate(store, ontology_id, pattern_id):
    for item in store.list(gate_owner(ontology_id), 'candidates', 0, 200)['items']:
        if item.get('pattern_id') == pattern_id and item.get('status') in OPEN_STATUSES:
            return item['id']
    return None


def _enrich_lesson_async(store, lesson_id, pattern_id, candidate_snapshot, outcome, summary_hint, judge, judge_settings):
    """Best-effort background LLM enrichment for a draft lesson; skips if already reviewed/archived."""
    def _worker():
        try:
            drafted = lessons.draft_with_judge(
                judge, judge_settings,
                pattern=store.get_pattern(pattern_id),
                candidate=candidate_snapshot,
                outcome=outcome,
                summary_hint=summary_hint,
            )
            if not isinstance(drafted, dict):
                return
            current = store.get_lesson(lesson_id)
            if not current or current.get('status') != 'draft':
                return
            updated = dict(
                current,
                summary=(drafted.get('summary') or current.get('summary') or '')[:2000],
                rule_lesson=(drafted.get('rule_lesson') or current.get('rule_lesson') or '')[:2000],
                boundary=(drafted.get('boundary') or current.get('boundary') or '')[:2000],
            )
            store.put_lesson(updated)
        except Exception:
            logger.warning('Async lesson drafting failed for lesson %s', lesson_id, exc_info=True)

    threading.Thread(
        target=_worker,
        name=f'lesson-draft-{lesson_id[-8:]}',
        daemon=True,
    ).start()


def _draft_candidate_lesson(store, record, outcome, *, summary='', rule_lesson='', blocked_digest=None,
                            judge=None, judge_settings=None, async_llm=False):
    """Create a draft lesson for a candidate outcome, optionally enriching it via the default judge model (E-25)."""
    ontology_id = record['ontology_id']
    pattern_id = record['pattern_id']
    eff_summary = summary or record.get('summary') or f'候选验证结果：{outcome}'
    eff_rule = rule_lesson or '；'.join(record.get('changed_files') or [])
    eff_boundary = ''
    can_llm = judge is not None and judge_settings is not None and getattr(judge_settings, 'default_enabled', lambda: False)()
    if can_llm and not async_llm:
        try:
            drafted = lessons.draft_with_judge(
                judge, judge_settings,
                pattern=store.get_pattern(pattern_id),
                candidate=record,
                outcome=outcome,
                summary_hint=eff_summary,
            )
            if isinstance(drafted, dict):
                eff_summary = drafted.get('summary') or eff_summary
                eff_rule = drafted.get('rule_lesson') or eff_rule
                eff_boundary = drafted.get('boundary') or eff_boundary
        except Exception:
            logger.warning('Inline lesson drafting failed for candidate %s', record.get('id'), exc_info=True)
    ls = lessons.draft_lesson(
        store, ontology_id, pattern_id, record['id'], outcome,
        summary=eff_summary, rule_lesson=eff_rule, boundary=eff_boundary,
        blocked_digest=blocked_digest,
    )
    if can_llm and async_llm:
        _enrich_lesson_async(store, ls['lesson_id'], pattern_id, dict(record), outcome, eff_summary, judge, judge_settings)
    return ls['lesson_id']


def submit_candidate(store, packages, owner, token, body, *, grant=None, refresh='', on_submitted=None):
    """Create candidate verification with all 4 pre-checks and pre-registered verification plan (A.7)."""
    pattern = store.get_pattern(body.pattern_id)
    if not pattern:
        raise Failure('pattern_not_found', '失败模式不存在', 404)
    ontology_id = pattern['ontology_id']
    if body.ontology_id != ontology_id:
        raise Failure('package_mismatch', '候选知识包与模式所属知识包不一致', 422)
    if grant and grant['ontology_id'] != ontology_id:
        raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')

    g_owner = gate_owner(ontology_id)
    intent = body.model_dump()
    existing = store.lookup_request(g_owner, 'candidates', body.request_id, intent)
    if existing:
        return _public_candidate(existing)

    # Pre-check 4: pattern active & no open candidate
    if pattern['status'] != 'active':
        raise Failure('pattern_not_active', f"模式当前状态为 {pattern['status']}，仅 active 模式可提交候选", 409)
    open_cid = _has_open_candidate(store, ontology_id, body.pattern_id)
    if open_cid:
        raise Failure('candidate_already_open', f'该模式已有未结束的候选 {open_cid}', 409)

    # Pre-check 1: Hub receipt verification (kind, change_type, base_release_id, snapshot_digest)
    cand_receipt = packages.receipt(ontology_id, body.snapshot_release_id, token)
    if cand_receipt.get('kind') != 'evaluation_snapshot' or cand_receipt.get('change_type') != 'modeling_content':
        raise Failure('candidate_snapshot_invalid', '候选必须是建模发布的 evaluation_snapshot（change_type=modeling_content）', 422)
    if cand_receipt.get('base_release_id') and cand_receipt['base_release_id'] != body.base_release_id:
        raise Failure('base_release_mismatch', '候选快照的 base_release_id 与声明不一致', 409)
    if body.snapshot_digest and _strip_sha256(body.snapshot_digest) != _strip_sha256(cand_receipt.get('package_digest')):
        raise Failure('snapshot_digest_mismatch', '候选快照摘要与 Hub 回执不一致', 409)
    base_receipt = packages.receipt(ontology_id, body.base_release_id, token)

    # Pre-check 2: server-side package zip diff scope check (NEVER accept client diff_digest)
    base_raw, _ = packages.fetch(base_receipt, token)
    cand_raw, _ = packages.fetch(cand_receipt, token)
    diff_info = diff_package_files(base_raw, cand_raw)
    diff_digest = diff_info['diff_digest']
    declared_dump = [u.model_dump() for u in body.declared_units]
    static_dump = body.static_checks.model_dump() if body.static_checks is not None else {'critical': 0, 'warning': 0, 'checker_version': ''}
    snap_ref = {k: cand_receipt[k] for k in ('ontology_id', 'release_id', 'version', 'package_digest', 'kind', 'change_type') if k in cand_receipt}
    snap_digest = 'sha256:' + _strip_sha256(cand_receipt.get('package_digest'))
    scope_ok, scope_reason = _scope_matches(diff_info['non_index_files'], declared_dump)

    if not scope_ok:
        record = store.create(g_owner, 'candidates', {
            'ontology_id': ontology_id, 'pattern_id': body.pattern_id,
            'base_release_id': body.base_release_id,
            'snapshot_release_id': body.snapshot_release_id,
            'snapshot_digest': snap_digest,
            'candidate_ref': snap_ref,
            'declared_units': declared_dump,
            'changed_files': diff_info['non_index_files'],
            'diff_digest': diff_digest,
            'status': 'rejected_scope', 'recommendation': 'reject',
            'gate': None, 'test': None, 'decision': None,
            'rejection_reason': scope_reason, 'creator': owner, 'created_at': time.time(),
            'summary': body.summary, 'item_ids': list(body.item_ids),
            'static_checks': static_dump, 'plan_digest': '', 'lesson_id': None,
        }, body.request_id, identity=intent)
        ls = lessons.draft_lesson(store, ontology_id, body.pattern_id, record['id'], 'rejected_scope',
                                  summary=scope_reason,
                                  rule_lesson='严控单次候选修改范围（不超过 3 个非索引文件且全部在声明单元内）',
                                  blocked_digest=diff_digest)
        record = store.save(g_owner, record['id'], dict(record, lesson_id=ls['lesson_id']))
        return _public_candidate(record)

    # Pre-check 3: blacklist check (always against server-computed diff_digest)
    blocked = store.is_blocked_digest(ontology_id, body.pattern_id, diff_digest)
    if blocked:
        record = store.create(g_owner, 'candidates', {
            'ontology_id': ontology_id, 'pattern_id': body.pattern_id,
            'base_release_id': body.base_release_id,
            'snapshot_release_id': body.snapshot_release_id,
            'snapshot_digest': snap_digest,
            'candidate_ref': snap_ref,
            'declared_units': declared_dump,
            'changed_files': diff_info['non_index_files'],
            'diff_digest': diff_digest,
            'status': 'blocked_duplicate', 'recommendation': 'reject',
            'gate': None, 'test': None, 'decision': None,
            'rejection_reason': f"与已拉黑的失败方案（{blocked['lesson_id']}）改动摘要相同",
            'creator': owner, 'created_at': time.time(),
            'summary': body.summary, 'item_ids': list(body.item_ids),
            'static_checks': static_dump, 'plan_digest': '', 'lesson_id': blocked['lesson_id'],
        }, body.request_id, identity=intent)
        return _public_candidate(record)

    # Pre-register append-only verification plan (E-24)
    pcases = store.pattern_cases_of(body.pattern_id)
    gate_ids = [c['case_id'] for c in pcases if c['split'] == 'gate']
    test_ids = [c['case_id'] for c in pcases if c['split'] == 'test']
    guards = patterns.select_guard_cases(store, ontology_id, body.pattern_id, pattern['scope'])
    plan = plans.create_plan(
        store, g_owner, 'candidate', body.request_id,
        rules={'fisher_alpha': FISHER_ALPHA, 'k_trials': 10, 'guard_max_loss': max(1, math.ceil(len(guards) * 0.05))},
        case_ids=gate_ids + test_ids + [g['case_id'] for g in guards],
        seed=digest([body.pattern_id, diff_digest])[:16],
    )

    record = store.create(g_owner, 'candidates', {
        'ontology_id': ontology_id,
        'pattern_id': body.pattern_id,
        'base_release_id': body.base_release_id,
        'snapshot_release_id': body.snapshot_release_id,
        'snapshot_digest': snap_digest,
        'candidate_ref': snap_ref,
        'declared_units': declared_dump,
        'changed_files': diff_info['non_index_files'],
        'diff_digest': diff_digest,
        'plan_id': plan['plan_id'],
        'plan_digest': 'sha256:' + _strip_sha256(plan['digest']),
        'gate_case_ids': gate_ids,
        'test_case_ids': test_ids,
        'guard_case_ids': [g['case_id'] for g in guards],
        'status': 'checking',
        'gate': None,
        'test': None,
        'recommendation': None,
        'lesson_id': None,
        'decision': None,
        'decision_requests': {},
        'tier_runs': {},
        'creator': owner,
        'delegation': grant['key'] if grant else '',
        'summary': body.summary,
        'item_ids': list(body.item_ids),
        'static_checks': static_dump,
        'created_at': time.time(),
    }, body.request_id, identity=intent)

    for iid in body.item_ids:
        it = store.get_suggestion_item(iid)
        if it and it.get('ontology_id') == ontology_id:
            store.update_suggestion_item(iid, status='in_candidate', candidate_id=record['id'])

    if on_submitted is not None:
        updated = on_submitted(owner, record, token, grant, refresh=refresh)
        if updated is not None:
            record = updated
    return _public_candidate(record)


def evaluate_candidate(store, ontology_id, cid, *, gate_counts, test_counts=None,
                       guard_losses=0, guard_total=0, judge=None, judge_settings=None):
    """Evaluate gate & test tiers with one-sided Fisher exact test and guard loss cap (E-23/A.7)."""
    g_owner = gate_owner(ontology_id)
    record = store.get(g_owner, cid, 'candidates')
    if record['status'] not in OPEN_STATUSES:
        raise Failure('candidate_state', f"候选当前状态为 {record['status']}，无法写入验证结论", 409)

    bp, bf = int(gate_counts['base_pass']), int(gate_counts['base_fail'])
    cp, cf = int(gate_counts['cand_pass']), int(gate_counts['cand_fail'])
    g_p = fisher_one_sided(bp, bf, cp, cf)
    max_guard_loss = max(1, math.ceil(guard_total * 0.05)) if guard_total else 1
    gate_ok = (g_p < FISHER_ALPHA) and (guard_losses <= max_guard_loss)
    gate_verdict = 'accepted' if gate_ok else 'rejected'

    gate_obj = {
        'target': {'base': [bp, bp + bf], 'candidate': [cp, cp + cf], 'p': g_p},
        'guard': {'lost': int(guard_losses), 'allowed': int(max_guard_loss), 'total': int(guard_total)},
        'verdict': gate_verdict,
    }

    test_obj = None
    if not gate_ok:
        status = 'gate_rejected'
        rec = 'reject'
    elif test_counts is not None:
        tbp, tbf = int(test_counts['base_pass']), int(test_counts['base_fail'])
        tcp, tcf = int(test_counts['cand_pass']), int(test_counts['cand_fail'])
        t_p = fisher_one_sided(tbp, tbf, tcp, tcf)
        test_ok = t_p < FISHER_ALPHA
        test_obj = {
            'target': {'base': [tbp, tbp + tbf], 'candidate': [tcp, tcp + tcf], 'p': t_p},
            'verdict': 'passed' if test_ok else 'failed',
        }
        status = 'awaiting_decision' if test_ok else 'test_failed'
        rec = 'adopt' if test_ok else 'reject'
    else:
        status = 'inconclusive'
        rec = 'inconclusive'

    lesson_id = record.get('lesson_id')
    if status in ('gate_rejected', 'test_failed'):
        lesson_id = _draft_candidate_lesson(
            store, record, 'rejected',
            summary=f'候选在 {"门槛组" if status == "gate_rejected" else "测试组"} 验证未通过（p={g_p if status == "gate_rejected" else test_obj["target"]["p"]}）',
            blocked_digest=record.get('diff_digest'),
            judge=judge, judge_settings=judge_settings,
        )
        pattern = store.get_pattern(record['pattern_id'])
        if pattern:
            streak = int(pattern.get('rejected_streak', 0)) + 1
            new_ps = 'escalated' if streak >= ESCALATION_STREAK else pattern['status']
            store.put_pattern(dict(pattern, rejected_streak=streak, status=new_ps))
        for iid in record.get('item_ids') or ():
            store.update_suggestion_item(iid, status='refuted', candidate_id=cid)

    saved = store.save(g_owner, cid, dict(
        record, status=status, recommendation=rec, gate=gate_obj, test=test_obj,
        lesson_id=lesson_id, updated_at=time.time(),
    ))
    return _public_candidate(saved)


def decide_candidate(store, ontology_id, cid, actor_id, decision, *, request_id='', reason='', grant=None,
                     judge=None, judge_settings=None):
    """Apply adopt/reject decision with request_id idempotency, auto_adopt policy & lesson drafting (A.7/A.11)."""
    g_owner = gate_owner(ontology_id)
    record = store.get(g_owner, cid, 'candidates')
    req_map = dict(record.get('decision_requests') or {})
    if request_id and request_id in req_map:
        prev = req_map[request_id]
        if prev.get('decision') != decision or prev.get('reason', '') != reason:
            raise Failure('request_conflict', '同一 request_id 对应不同的候选决定输入', 409)
        return _public_candidate(record)

    if record['status'] not in DECIDABLE_STATUSES:
        raise Failure('candidate_state', f"候选当前状态为 {record['status']}，不可裁决", 409)

    if grant:
        if not grant.get('auto_adopt') or decision != 'adopt' or record.get('recommendation') != 'adopt':
            raise Failure('auto_adopt_forbidden', '委托仅允许在 auto_adopt 开启且系统推荐 adopt 时自动采纳', 403, 'authorization')

    pattern = store.get_pattern(record['pattern_id'])
    lesson_id = record.get('lesson_id')
    if decision == 'adopt':
        status = 'adopted'
        if pattern:
            store.put_pattern(dict(pattern, rejected_streak=0))
        if not lesson_id:
            lesson_id = _draft_candidate_lesson(
                store, record, 'adopted',
                summary=reason or record.get('summary') or '候选通过模式验证并采纳',
                judge=judge, judge_settings=judge_settings, async_llm=True,
            )
    else:
        status = 'not_adopted'
        already_counted = record['status'] in ('gate_rejected', 'test_failed')
        if pattern and not already_counted:
            streak = int(pattern.get('rejected_streak', 0)) + 1
            new_p_status = 'escalated' if streak >= ESCALATION_STREAK else pattern['status']
            store.put_pattern(dict(pattern, rejected_streak=streak, status=new_p_status))
        if not lesson_id:
            lesson_id = _draft_candidate_lesson(
                store, record, 'rejected',
                summary=reason or '候选未通过模式验证或被人工驳回',
                blocked_digest=record.get('diff_digest'),
                judge=judge, judge_settings=judge_settings, async_llm=True,
            )
        for iid in record.get('item_ids') or ():
            store.update_suggestion_item(iid, status='refuted', candidate_id=cid)

    decision_obj = {'decision': decision, 'by': actor_id, 'reason': reason, 'at': _iso_now()}
    if request_id:
        req_map[request_id] = {'decision': decision, 'reason': reason}
    saved = store.save(g_owner, cid, dict(
        record, status=status, decision=decision_obj, decision_requests=req_map,
        lesson_id=lesson_id, decided_by=actor_id, decided_at=time.time(), updated_at=time.time(),
    ))
    return _public_candidate(saved)


def withdraw_candidate(store, ontology_id, cid, actor_id):
    g_owner = gate_owner(ontology_id)
    record = store.get(g_owner, cid, 'candidates')
    if record['status'] not in OPEN_STATUSES:
        raise Failure('candidate_state', f"候选当前状态为 {record['status']}，不可撤回", 409)
    saved = store.save(g_owner, cid, dict(record, status='withdrawn', withdrawn_by=actor_id, updated_at=time.time()))
    return _public_candidate(saved)


def find_candidate_by_id(store, cid):
    with store.lock:
        row = store.db.execute("SELECT owner FROM records WHERE kind='candidates' AND id=?", (cid,)).fetchone()
    if not row:
        raise Failure('candidate_not_found', '候选记录不存在', 404)
    return store.get(row['owner'], cid, 'candidates')


def register(app, prefix, store, packages, actor, package_access, delegations, ref_model, *,
             refresh_of=None, on_submitted=None, on_resume=None, on_cleanup=None,
             judge=None, judge_settings=None):
    class DeclaredUnit(BaseModel):
        model_config = ConfigDict(extra='forbid')
        path: str = Field(min_length=1, max_length=256)
        section: str = Field(default='', max_length=256)

    class StaticChecks(BaseModel):
        model_config = ConfigDict(extra='allow')
        critical: int = Field(default=0, ge=0)
        warning: int = Field(default=0, ge=0)
        checker_version: str = Field(default='', max_length=128)

    class CandidateCreateBody(BaseModel):
        model_config = ConfigDict(extra='forbid')
        request_id: str = Field(min_length=1, max_length=96, pattern=r'^[a-zA-Z0-9_-]+$')
        ontology_id: str = Field(min_length=1, max_length=128)
        pattern_id: str = Field(min_length=1, max_length=128)
        item_ids: list[str] = Field(default_factory=list, max_length=100)
        base_release_id: str = Field(min_length=1, max_length=128)
        snapshot_release_id: str = Field(min_length=1, max_length=128)
        snapshot_digest: str = Field(default='', max_length=128)
        declared_units: list[DeclaredUnit] = Field(min_length=1, max_length=10)
        summary: str = Field(default='', max_length=2000)
        static_checks: StaticChecks | None = None

    class TierCounts(BaseModel):
        model_config = ConfigDict(extra='forbid')
        base_pass: int = Field(ge=0)
        base_fail: int = Field(ge=0)
        cand_pass: int = Field(ge=0)
        cand_fail: int = Field(ge=0)

    class CandidateEvalBody(BaseModel):
        model_config = ConfigDict(extra='forbid')
        gate: TierCounts
        test: TierCounts | None = None
        guard_losses: int = Field(default=0, ge=0)
        guard_total: int = Field(default=0, ge=0)

    class CandidateDecisionBody(BaseModel):
        model_config = ConfigDict(extra='forbid')
        request_id: str = Field(default='', max_length=96, pattern=r'^(|[a-zA-Z0-9_-]+)$')
        decision: Literal['adopt', 'reject']
        reason: str = Field(default='', max_length=2000)

    @app.post(f'{prefix}/candidates', status_code=201)
    def create(body: CandidateCreateBody, request: Request):
        grant = delegations.verify(request)
        if grant:
            owner = grant['owner']
            token, refresh = delegations.login(grant)
        else:
            owner, token = actor(request)
            package_access.require(owner, token, body.ontology_id)
            refresh = refresh_of(request) if refresh_of else ''
        return submit_candidate(store, packages, owner, token, body, grant=grant, refresh=refresh,
                                on_submitted=on_submitted)

    @app.post(f'{prefix}/candidates/{{cid}}/resume')
    def resume(cid: str, request: Request):
        grant = delegations.verify(request)
        record = find_candidate_by_id(store, cid)
        if grant:
            if grant['ontology_id'] != record['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
            owner = grant['owner']
            token, refresh = delegations.login(grant)
        else:
            owner, token = actor(request)
            package_access.require(owner, token, record['ontology_id'])
            refresh = refresh_of(request) if refresh_of else ''
        if record['status'] in ('gate_running', 'test_running'):
            return _public_candidate(record)
        if record['status'] not in ('waiting_auth', 'checking'):
            raise Failure('candidate_state', f"候选当前状态为 {record['status']}，无需恢复验证", 409)
        if on_resume is None:
            raise Failure('candidate_resume_unavailable', '当前服务未启用候选自动恢复', 409)
        updated = on_resume(owner, record, token, refresh, grant)
        return _public_candidate(updated)

    @app.get(f'{prefix}/candidates')
    def listing(request: Request, ontology_id: str = Query(min_length=1, max_length=128),
                pattern_id: str = Query(default=''), status: str = Query(default='')):
        grant = delegations.verify(request)
        if grant:
            if grant['ontology_id'] != ontology_id:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
        else:
            owner, token = actor(request)
            package_access.require(owner, token, ontology_id)
        rows = store.list(gate_owner(ontology_id), 'candidates', 0, 200)['items']
        pat_names = {
            p['pattern_id']: p.get('name', '')
            for p in store.list_patterns(ontology_id)
            if p.get('pattern_id')
        }
        items = []
        for r in rows:
            if pattern_id and r.get('pattern_id') != pattern_id:
                continue
            if status and r.get('status') != status:
                continue
            item = _public_candidate(r)
            if not item.get('pattern_name') and item.get('pattern_id') in pat_names:
                item['pattern_name'] = pat_names[item['pattern_id']]
            items.append(item)
        return {'ontology_id': ontology_id, 'items': items}

    @app.get(f'{prefix}/candidates/{{cid}}')
    def get_one(cid: str, request: Request):
        grant = delegations.verify(request)
        record = find_candidate_by_id(store, cid)
        if grant:
            if grant['ontology_id'] != record['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
        else:
            owner, token = actor(request)
            package_access.require(owner, token, record['ontology_id'])
        return _public_candidate(record)

    @app.post(f'{prefix}/candidates/{{cid}}/evaluate')
    def evaluate(cid: str, body: CandidateEvalBody, request: Request):
        owner, token = actor(request)
        record = find_candidate_by_id(store, cid)
        package_access.require(owner, token, record['ontology_id'])
        return evaluate_candidate(store, record['ontology_id'], cid,
                                  gate_counts=body.gate.model_dump(),
                                  test_counts=body.test.model_dump() if body.test else None,
                                  guard_losses=body.guard_losses, guard_total=body.guard_total,
                                  judge=judge, judge_settings=judge_settings)

    @app.post(f'{prefix}/candidates/{{cid}}/decision')
    def decide(cid: str, body: CandidateDecisionBody, request: Request):
        grant = delegations.verify(request)
        record = find_candidate_by_id(store, cid)
        if grant:
            if grant['ontology_id'] != record['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
            actor_id = grant['owner']
        else:
            actor_id, token = actor(request)
            package_access.require(actor_id, token, record['ontology_id'])
        res = decide_candidate(store, record['ontology_id'], cid, actor_id, body.decision,
                               request_id=body.request_id, reason=body.reason, grant=grant,
                               judge=judge, judge_settings=judge_settings)
        if on_cleanup:
            on_cleanup(cid)
        return res

    @app.post(f'{prefix}/candidates/{{cid}}/withdraw')
    def withdraw(cid: str, request: Request):
        grant = delegations.verify(request)
        record = find_candidate_by_id(store, cid)
        if grant:
            if grant['ontology_id'] != record['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
            actor_id = grant['owner']
        else:
            actor_id, token = actor(request)
            package_access.require(actor_id, token, record['ontology_id'])
        res = withdraw_candidate(store, record['ontology_id'], cid, actor_id)
        if on_cleanup:
            on_cleanup(cid)
        return res
