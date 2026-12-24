"""Package-level gate evaluation sets with 4 splits and strict holdout sealing (E-19).

Stored under ``gate_owner(ontology_id)`` (prefix ``gate-``, never ``feedback-``) so gate sets are never mixed
with feedback runs or personal evaluation sets. Holdout cases are sealed from non-stewards across every read
and export exit.
"""
import secrets
import time
from typing import Literal

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .core import Failure, digest
from .store import gate_owner

SPLITS = ('holdout', 'regression', 'capability', 'candidate')
HOLDOUT_RATIO = 0.25
HOLDOUT_MAX_USES = 10
HOLDOUT_MAX_AGE_SECONDS = 180 * 86400  # 6 months
GRADUATION_STREAK = 2


def _holdout_score(ontology_id, case_id):
    return int(digest([ontology_id, 'holdout', case_id])[:8], 16) / float(0xFFFFFFFF)


def assign_split(ontology_id, case, requested_split=None):
    """Assign a split while enforcing that feedback & metamorphic cases NEVER enter holdout."""
    src = case.get('source')
    src_type = src.get('type') if isinstance(src, dict) else str(src or '')
    is_feedback = src_type in ('feedback', 'consumer_feedback')
    is_meta = bool(case.get('parent_case_id')) or src_type == 'metamorphic'
    if requested_split in SPLITS:
        if requested_split == 'holdout' and (is_feedback or is_meta):
            return 'capability'
        return requested_split
    if is_feedback or is_meta:
        return 'capability'
    return 'holdout' if _holdout_score(ontology_id, case['case_id']) < HOLDOUT_RATIO else 'regression'


def is_steward(gate_set, owner):
    stewards = gate_set.get('stewards') or []
    return bool(owner and owner in stewards)


def get_gate_set(store, ontology_id):
    items = store.list(gate_owner(ontology_id), 'gate-sets', 0, 1)['items']
    return items[0] if items else None


def holdout_case_ids(store, ontology_id):
    gs = get_gate_set(store, ontology_id)
    if not gs:
        return set()
    return {c['case_id'] for c in (gs.get('cases') or []) if c.get('split') == 'holdout' and c.get('case_id')}


def holdout_question_keys(store, ontology_id):
    gs = get_gate_set(store, ontology_id)
    if not gs:
        return set()
    return {' '.join(str(c.get('question') or '').split()) for c in (gs.get('cases') or []) if c.get('split') == 'holdout'}


def is_holdout_case(case, holdout_ids, holdout_questions=None):
    if not isinstance(case, dict):
        return False
    if case.get('split') == 'holdout':
        return True
    if case.get('case_id') and case['case_id'] in holdout_ids:
        return True
    if holdout_questions:
        q = ' '.join(str(case.get('question') or '').split())
        if q and q in holdout_questions:
            return True
    return False


def seal_case_for_result(case, index, *, steward=False, holdout_ids=None):
    """Seal holdout case question/reference/answer from non-stewards (Exit 2)."""
    if steward or not is_holdout_case(case, holdout_ids or set()):
        return case
    return {
        'id': case.get('id', str(index)),
        'case_id': case.get('case_id'),
        'question': f'留出题 #{index + 1}',
        'status': case.get('status'),
        'holdout': True,
        'judgement': {'verdict': (case.get('override') or case.get('judgement') or {}).get('verdict'), 'reason': '留出题详情已封存'}
        if (case.get('override') or case.get('judgement')) else None,
    }


def strip_holdout_cases(cases, holdout_ids, holdout_questions=None):
    """Remove holdout cases completely before exporting reports, answers, suggestions, carryover or delegations."""
    if not holdout_ids and not holdout_questions:
        return list(cases)
    return [c for c in cases if not is_holdout_case(c, holdout_ids, holdout_questions)]


def redact_holdout_for_export(store, run):
    """Return a copy of ``run`` keeping exact array indexes while sealing holdout case details (E-19).

    Holdout cases stay in place as verdict-only stubs so case numbering, evidence indexes, and total/pass
    summaries remain exact while zero holdout text, answers, or judge reasons leak out.
    """
    ontology_id = (run.get('base_ref') or run.get('package_ref') or {}).get('ontology_id') or ''
    if not ontology_id:
        return run
    h_ids = holdout_case_ids(store, ontology_id)
    h_qs = holdout_question_keys(store, ontology_id)
    if not h_ids and not h_qs:
        return run
    redacted = []
    changed = False
    for idx, case in enumerate(run.get('cases') or []):
        if is_holdout_case(case, h_ids, h_qs):
            changed = True
            j = case.get('override') or case.get('judgement')
            stub = {
                'id': case.get('id', str(idx)),
                'case_id': case.get('case_id'),
                'status': case.get('status'),
                'category': case.get('category'),
                'split': 'holdout',
                'holdout': True,
                'question': '',
                'reference': '',
                'answer': '',
            }
            if isinstance(j, dict) and j.get('verdict'):
                stub['judgement'] = {'verdict': j['verdict'], 'reason': ''}
            redacted.append(stub)
        else:
            redacted.append(case)
    return dict(run, cases=redacted) if changed else run


def strip_holdout_from_run(store, run):
    """Return a shallow copy of ``run`` with holdout cases removed for modeling/report/suggestion exports."""
    ontology_id = (run.get('base_ref') or run.get('package_ref') or {}).get('ontology_id') or ''
    if not ontology_id:
        return run
    h_ids = holdout_case_ids(store, ontology_id)
    h_qs = holdout_question_keys(store, ontology_id)
    if not h_ids and not h_qs:
        return run
    filtered = strip_holdout_cases(run.get('cases') or [], h_ids, h_qs)
    if len(filtered) == len(run.get('cases') or []):
        return run
    return dict(run, cases=filtered)


def filter_gate_set_view(gate_set, owner):
    """Exit 1: non-stewards never see holdout case contents, only holdout count."""
    steward = is_steward(gate_set, owner)
    cases = gate_set.get('cases') or []
    counts = {s: sum(1 for c in cases if c.get('split') == s) for s in SPLITS}
    visible = cases if steward else [c for c in cases if c.get('split') != 'holdout']
    return {
        'id': gate_set['id'],
        'ontology_id': gate_set['ontology_id'],
        'name': gate_set.get('name', ''),
        'revision': gate_set.get('revision', 1),
        'stewards': gate_set.get('stewards') or [],
        'is_steward': steward,
        'counts': counts,
        'holdout_uses': gate_set.get('holdout_uses', 0),
        'holdout_rotated_at': gate_set.get('holdout_rotated_at'),
        'pending_delete_review': gate_set.get('pending_delete_review') or [],
        'f4_unconfirmed_delete': bool(gate_set.get('f4_unconfirmed_delete')),
        'cases': visible,
    }


def upsert_gate_set(store, ontology_id, owner, *, name='', cases=None, stewards=None,
                    confirm_delete_by=None, default_stewards=None):
    """Create or update package gate set; checks steward auth, critical cap and 2-person delete review (E-19)."""
    g_owner = gate_owner(ontology_id)
    existing = get_gate_set(store, ontology_id)
    now = time.time()

    if existing:
        if not is_steward(existing, owner):
            raise Failure('steward_required', '只有评测负责人可以修改门禁评测集', 403, 'authorization')
        eff_stewards = list(dict.fromkeys(stewards if stewards is not None else (existing.get('stewards') or [owner])))
    else:
        fallback = list(default_stewards) if default_stewards else [owner]
        eff_stewards = list(dict.fromkeys(stewards if stewards else fallback))

    old_cases = {c['case_id']: c for c in (existing.get('cases') or []) if c.get('case_id')} if existing else {}
    stats_by_cid = {}
    for row in store.list_case_stats(ontology_id):
        prev_s = stats_by_cid.get(row['case_id'])
        if not prev_s or row['trials'] > prev_s['trials']:
            stats_by_cid[row['case_id']] = row
    new_cases = []
    seen = set()
    for idx, raw in enumerate(cases or []):
        c = dict(raw)
        cid = c.get('case_id') or ('c_' + secrets.token_hex(6))
        if cid in seen:
            raise Failure('case_duplicate', '门禁评测集中存在重复的 case_id', 422)
        seen.add(cid)
        prev = old_cases.get(cid)
        cdigest = digest([c.get('question', ''), c.get('reference', '')])
        crev = (int(prev.get('case_rev', 1)) + (1 if prev.get('content_digest') != cdigest else 0)) if prev else 1
        split = prev['split'] if (prev and not c.get('split')) else assign_split(ontology_id, dict(c, case_id=cid), c.get('split'))
        if c.get('critical') and not (prev and prev.get('critical')):
            st = stats_by_cid.get(cid)
            if st and st['trials'] >= 3 and st['passes'] < st['trials']:
                raise Failure('critical_unstable', f'用例 {cid} 历史上不稳定，不能设为关键用例', 422)
        c.update(id=str(idx), case_id=cid, case_rev=crev, content_digest=cdigest, split=split)
        c.setdefault('consecutive_passes', int(prev.get('consecutive_passes', 0)) if prev else 0)
        c.setdefault('consecutive_fails', int(prev.get('consecutive_fails', 0)) if prev else 0)
        new_cases.append(c)

    # E-17: critical cases may not exceed 20% of the regression split.
    reg_cases = [c for c in new_cases if c.get('split') == 'regression']
    crit_cases = [c for c in reg_cases if c.get('critical')]
    if len(reg_cases) >= 5 and len(crit_cases) * 5 > len(reg_cases):
        raise Failure('critical_limit_exceeded', f'关键用例数量（{len(crit_cases)}）不能超过回归集（{len(reg_cases)}）的 20%', 422)

    # 2-person delete check: removing existing non-candidate cases with >1 steward requires confirmation, else F4
    removed = [cid for cid, old_c in old_cases.items() if cid not in seen and old_c.get('split') != 'candidate']
    pending_deletes = list((existing or {}).get('pending_delete_review') or [])
    f4_flag = bool((existing or {}).get('f4_unconfirmed_delete'))
    if removed:
        if len(eff_stewards) >= 2 and (not confirm_delete_by or confirm_delete_by == owner):
            f4_flag = True
            pending_deletes.append({'removed_case_ids': removed, 'deleted_by': owner, 'at': now})
        elif len(eff_stewards) == 1:
            f4_flag = True  # Single-maintainer deletion is flagged F4

    payload = {
        'ontology_id': ontology_id,
        'name': name or (existing.get('name') if existing else f'{ontology_id} 门禁评测集'),
        'stewards': eff_stewards,
        'cases': new_cases,
        'holdout_uses': (existing or {}).get('holdout_uses', 0),
        'holdout_rotated_at': (existing or {}).get('holdout_rotated_at') or now,
        'pending_delete_review': pending_deletes[-20:],
        'f4_unconfirmed_delete': f4_flag,
        'updated_at': now,
    }
    if existing:
        saved = store.save(g_owner, existing['id'], payload)
    else:
        saved = store.create(g_owner, 'gate-sets', payload)
    store.put_eval_set_revision(saved['id'], saved['revision'], g_owner, digest(new_cases),
                                {'name': saved['name'], 'cases': new_cases}, owner)
    return saved


def add_case_to_split(store, ontology_id, owner, case, split='capability'):
    """Append a single approved case (e.g. from E-28 feedback candidate) to a non-holdout split (steward only)."""
    gs = get_gate_set(store, ontology_id)
    if gs is None:
        gs = upsert_gate_set(store, ontology_id, owner, cases=[])
    if not is_steward(gs, owner):
        raise Failure('steward_required', '只有评测负责人可以向门禁评测集添加用例', 403, 'authorization')
    if split == 'holdout':
        raise Failure('holdout_forbidden', '此入口不允许直接写入 holdout 分区', 422)
    cases = list(gs.get('cases') or [])
    new_case = dict(case, split=split)
    cases.append(new_case)
    return upsert_gate_set(store, ontology_id, owner, name=gs['name'], cases=cases)


def graduate_cases(store, ontology_id, passed_case_ids, *, failed_case_ids=None, is_override=False):
    """Promote capability cases after 2 consecutive accepted gates and demote regression cases after 2 stable fails (E-19).

    Override releases are excluded from both graduation and demotion counters.
    """
    if is_override:
        return {'graduated': [], 'demoted': []}
    gs = get_gate_set(store, ontology_id)
    if not gs:
        return {'graduated': [], 'demoted': []}
    passed = set(passed_case_ids or ())
    failed = set(failed_case_ids or ())
    graduated = []
    demoted = []
    cases = []
    for c in gs.get('cases') or []:
        item = dict(c)
        cid = item.get('case_id')
        if item.get('split') == 'capability':
            if cid in passed:
                item['consecutive_passes'] = int(item.get('consecutive_passes', 0)) + 1
                if item['consecutive_passes'] >= GRADUATION_STREAK:
                    item['split'] = 'regression'
                    item['consecutive_fails'] = 0
                    graduated.append(cid)
            else:
                item['consecutive_passes'] = 0
        elif item.get('split') == 'regression':
            if cid in failed:
                item['consecutive_fails'] = int(item.get('consecutive_fails', 0)) + 1
                if item['consecutive_fails'] >= GRADUATION_STREAK:
                    item['split'] = 'capability'
                    item['consecutive_passes'] = 0
                    item['consecutive_fails'] = 0
                    demoted.append(cid)
            elif cid in passed:
                item['consecutive_fails'] = 0
        cases.append(item)
    if any((graduated, demoted, passed, failed)):
        g_owner = gate_owner(ontology_id)
        saved = store.save(g_owner, gs['id'], dict(gs, cases=cases, updated_at=time.time()))
        store.put_eval_set_revision(
            saved['id'], saved['revision'], g_owner, digest(cases),
            {'name': saved['name'], 'cases': cases}, g_owner,
        )
    return {'graduated': graduated, 'demoted': demoted}


def rotate_holdout(store, ontology_id, owner, *, force=False):
    """Rotate 1/3 of holdout cases into regression after 10 uses or 6 months (E-19)."""
    gs = get_gate_set(store, ontology_id)
    if not gs:
        raise Failure('gate_set_not_found', '尚未配置门禁评测集', 404)
    if not is_steward(gs, owner):
        raise Failure('steward_required', '只有评测负责人可以轮换留出题', 403, 'authorization')
    now = time.time()
    uses = int(gs.get('holdout_uses', 0))
    age = now - float(gs.get('holdout_rotated_at') or now)
    if not force and uses < HOLDOUT_MAX_USES and age < HOLDOUT_MAX_AGE_SECONDS:
        return {'rotated': [], 'promoted': [], 'reason': 'not_due'}

    cases = [dict(c) for c in (gs.get('cases') or [])]
    holdouts = [c for c in cases if c.get('split') == 'holdout']
    rotate_n = max(1, len(holdouts) // 3) if holdouts else 0
    rotated_ids = [c['case_id'] for c in sorted(holdouts, key=lambda x: x['case_id'])[:rotate_n]]
    rotated_set = set(rotated_ids)

    # Eligible replacements: non-feedback, non-metamorphic capability/regression cases
    eligible = []
    for c in cases:
        if c.get('split') in ('capability', 'regression') and c['case_id'] not in rotated_set:
            src = c.get('source')
            src_type = src.get('type') if isinstance(src, dict) else str(src or '')
            if src_type not in ('feedback', 'consumer_feedback', 'metamorphic') and not c.get('parent_case_id'):
                eligible.append(c)
    promoted_ids = [c['case_id'] for c in sorted(eligible, key=lambda x: _holdout_score(ontology_id, x['case_id']))[:rotate_n]]
    promoted_set = set(promoted_ids)

    for c in cases:
        if c['case_id'] in rotated_set:
            c['split'] = 'regression'
        elif c['case_id'] in promoted_set:
            c['split'] = 'holdout'

    saved = store.save(gate_owner(ontology_id), gs['id'],
                       dict(gs, cases=cases, holdout_uses=0, holdout_rotated_at=now, updated_at=now))
    store.put_eval_set_revision(saved['id'], saved['revision'], gate_owner(ontology_id),
                                digest(cases), {'name': saved['name'], 'cases': cases}, owner)
    return {'rotated': rotated_ids, 'promoted': promoted_ids, 'revision': saved['revision']}


def record_holdout_use(store, ontology_id):
    gs = get_gate_set(store, ontology_id)
    if not gs:
        return 0
    g_owner = gate_owner(ontology_id)
    uses = int(gs.get('holdout_uses', 0)) + 1
    saved = store.save(g_owner, gs['id'], dict(gs, holdout_uses=uses, updated_at=time.time()))
    cases = saved.get('cases') or []
    store.put_eval_set_revision(
        saved['id'], saved['revision'], g_owner, digest(cases),
        {'name': saved.get('name', ''), 'cases': cases}, g_owner,
    )
    return uses


def run_referenced_by_evidence(store, run_id):
    """Protect runs referenced by any release gate or quality evidence from deletion (E-19)."""
    with store.lock:
        rows = store.db.execute(
            "SELECT body FROM records WHERE kind IN ('release-gates','candidates','evidence-outbox')"
        ).fetchall()
    for row in rows:
        if run_id in row['body']:
            return True
    return False


class GateSetUpsertBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(default='', max_length=120)
    stewards: list[str] | None = None
    cases: list[dict] = Field(default_factory=list, max_length=1000)


class ConfirmDeleteBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirmed: bool = True


def register(app, prefix, store, actor, package_access, delegations, packages=None):
    @app.get(f'{prefix}/packages/{{ontology_id}}/gate-set')
    def get_view(ontology_id: str, request: Request):
        grant = delegations.verify(request)
        if grant:
            if grant['ontology_id'] != ontology_id:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
            owner = ''  # Delegated callers are NEVER stewards; holdout stays sealed!
        else:
            owner, token = actor(request)
            package_access.require(owner, token, ontology_id)
        gs = get_gate_set(store, ontology_id)
        if not gs:
            return {'ontology_id': ontology_id, 'exists': False, 'stewards': [], 'counts': {s: 0 for s in SPLITS}, 'cases': []}
        return dict(filter_gate_set_view(gs, owner), exists=True)

    @app.put(f'{prefix}/packages/{{ontology_id}}/gate-set')
    def save_gate_set(ontology_id: str, body: GateSetUpsertBody, request: Request):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        default_stewards = None
        if get_gate_set(store, ontology_id) is None and not body.stewards and packages is not None:
            creator = packages.earliest_release_creator(ontology_id, token)
            if creator:
                default_stewards = [creator] if creator == owner else [creator, owner]
        saved = upsert_gate_set(store, ontology_id, owner, name=body.name, cases=body.cases,
                                stewards=body.stewards, default_stewards=default_stewards)
        return filter_gate_set_view(saved, owner)

    @app.post(f'{prefix}/packages/{{ontology_id}}/gate-set/confirm-deletes')
    def confirm_deletes(ontology_id: str, body: ConfirmDeleteBody, request: Request):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        gs = get_gate_set(store, ontology_id)
        if not gs or not is_steward(gs, owner):
            raise Failure('steward_required', '只有评测负责人可以复核删除记录', 403, 'authorization')
        pending = gs.get('pending_delete_review') or []
        if pending and any(p.get('deleted_by') == owner for p in pending) and len(gs.get('stewards') or []) >= 2:
            raise Failure('second_steward_required', '删除复核须由另一位评测负责人确认', 409)
        saved = store.save(gate_owner(ontology_id), gs['id'],
                           dict(gs, pending_delete_review=[], f4_unconfirmed_delete=False, updated_at=time.time()))
        return filter_gate_set_view(saved, owner)

    @app.post(f'{prefix}/packages/{{ontology_id}}/gate-set/rotate-holdout')
    def rotate(ontology_id: str, request: Request, force: bool = Query(default=False)):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        return rotate_holdout(store, ontology_id, owner, force=force)
