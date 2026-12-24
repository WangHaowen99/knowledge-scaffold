"""Failure patterns and pattern case partitioning (E-21 & E-22).

Patterns elevate single-run suggestions into durable knowledge-package work items with lifecycle
``proposed -> active -> escalated | paused | retired``. Each pattern partitions its cases deterministically
2:1:1 into ``training`` / ``gate`` / ``test`` (using ``digest(pattern_id, batch)``); ``GET /patterns/{id}/pack``
exposes ONLY ``training`` details (never ``gate``, ``test``, or ``holdout`` wording).
"""
import time
import uuid
from typing import Literal

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import gate_sets
from .core import Failure, digest
from .store import gate_owner

STATUSES = ('proposed', 'active', 'escalated', 'paused', 'retired')
REPRODUCTION_FAIL_THRESHOLD = 0.50  # >50% failure across 10 trials to enter gate/test
MIN_PATTERN_CASES = 4
GUARD_RANDOM_COUNT = 5


def deterministic_split(pattern_id, batch, case_ids):
    """Split a batch of case_ids deterministically 2:1:1 into training / gate / test (E-22)."""
    ordered = sorted(set(case_ids), key=lambda cid: digest([pattern_id, str(batch), cid]))
    n = len(ordered)
    if n < MIN_PATTERN_CASES:
        # Insufficient sample: all go to training, flagged insufficient_sample
        return {cid: 'training' for cid in ordered}, True
    n_train = max(2, round(n * 0.5))
    rem = n - n_train
    n_gate = max(1, rem // 2)
    assignments = {}
    for idx, cid in enumerate(ordered):
        if idx < n_train:
            assignments[cid] = 'training'
        elif idx < n_train + n_gate:
            assignments[cid] = 'gate'
        else:
            assignments[cid] = 'test'
    return assignments, False


def select_guard_cases(store, ontology_id, pattern_id, scope=''):
    """Select guard cases: other patterns' gate cases + affected regression cases + fixed random subset (E-22)."""
    guards = []
    seen = set()
    # 1. Other active/proposed patterns' gate cases
    for other in store.list_patterns(ontology_id):
        if other['pattern_id'] == pattern_id or other['status'] == 'retired':
            continue
        for pc in store.pattern_cases_of(other['pattern_id']):
            if pc['split'] == 'gate' and pc['case_id'] not in seen:
                seen.add(pc['case_id'])
                guards.append({'case_id': pc['case_id'], 'reason': f"pattern:{other['pattern_id']}"})
    # 2. Regression cases matching scope + fixed deterministic random subset from regression
    gs = gate_sets.get_gate_set(store, ontology_id)
    reg_cases = [c for c in ((gs or {}).get('cases') or []) if c.get('split') == 'regression' and c.get('case_id')]
    scope_low = (scope or '').lower()
    for c in reg_cases:
        cid = c['case_id']
        if cid in seen:
            continue
        tags_text = str(c.get('tags') or '').lower()
        if scope_low and scope_low in tags_text:
            seen.add(cid)
            guards.append({'case_id': cid, 'reason': 'affected_regression'})
    # Fixed deterministic random subset of remaining regression cases
    remaining = [c for c in reg_cases if c['case_id'] not in seen]
    remaining.sort(key=lambda c: digest([pattern_id, 'guard', c['case_id']]))
    for c in remaining[:GUARD_RANDOM_COUNT]:
        seen.add(c['case_id'])
        guards.append({'case_id': c['case_id'], 'reason': 'random_regression'})
    return guards


def _open_candidate_id(store, ontology_id, pattern_id):
    items = store.list(gate_owner(ontology_id), 'candidates', 0, 200)['items']
    terminal = (
        'adopted', 'not_adopted', 'rejected', 'gate_rejected', 'test_failed',
        'rejected_scope', 'blocked_duplicate', 'withdrawn', 'returned', 'released',
    )
    for item in items:
        if item.get('pattern_id') == pattern_id and item.get('status') not in terminal:
            return item['id']
    return None


def _reviewed_lessons_summary(store, pattern_id, limit=5):
    return [
        {
            'lesson_id': l['lesson_id'],
            'outcome': l['outcome'],
            'summary': l['summary'],
            'rule_lesson': l['rule_lesson'],
            'boundary': l['boundary'],
        }
        for l in store.list_lessons(pattern_id=pattern_id)
        if l.get('status') in ('reviewed', 'published')
    ][:limit]


def pattern_summary(store, pattern):
    cases = store.pattern_cases_of(pattern['pattern_id'])
    counts = {s: sum(1 for c in cases if c['split'] == s) for s in ('training', 'gate', 'test')}
    content = pattern.get('content') or {}
    return {
        'pattern_id': pattern['pattern_id'],
        'ontology_id': pattern['ontology_id'],
        'name': pattern['name'],
        'scope': pattern['scope'],
        'category': pattern['category'],
        'for_consumer': pattern['category'] == 'F',
        'status': pattern['status'],
        'guideline': content.get('guideline', ''),
        'counts': counts,
        'lessons': _reviewed_lessons_summary(store, pattern['pattern_id']),
        'insufficient_sample': len(cases) < MIN_PATTERN_CASES,
        'rejected_streak': pattern['rejected_streak'],
        'open_candidate_id': _open_candidate_id(store, pattern['ontology_id'], pattern['pattern_id']),
        'version': pattern['version'],
        'created_by': pattern['created_by'],
        'confirmed_by': pattern['confirmed_by'],
        'updated': pattern['updated'],
    }


def create_pattern(store, ontology_id, owner, *, name, scope='', category='other', content=None, case_ids=None, suggestion_item_ids=None):
    pattern_id = 'pat_' + uuid.uuid4().hex[:14]
    content = dict(content or {})
    if suggestion_item_ids:
        content['suggestion_item_ids'] = list(suggestion_item_ids)
    norm_scope = _normalize_scope(scope) if scope else ''
    pattern = {
        'pattern_id': pattern_id,
        'owner': gate_owner(ontology_id),
        'ontology_id': ontology_id,
        'name': name,
        'scope': norm_scope,
        'category': category,
        'status': 'proposed',
        'rejected_streak': 0,
        'content': content,
        'version': 1,
        'created_by': owner,
        'confirmed_by': None,
        'created': time.time(),
    }
    store.put_pattern(pattern)
    if case_ids:
        add_cases(store, pattern_id, case_ids, batch=1)
    for iid in suggestion_item_ids or ():
        store.update_suggestion_item(iid, pattern_id=pattern_id)
    return pattern_summary(store, store.get_pattern(pattern_id))


def add_cases(store, pattern_id, case_ids, *, batch=None, reproductions=None):
    pattern = store.get_pattern(pattern_id)
    if not pattern:
        raise Failure('pattern_not_found', '失败模式不存在', 404)
    existing = store.pattern_cases_of(pattern_id)
    existing_ids = {c['case_id'] for c in existing}
    holdout_ids = gate_sets.holdout_case_ids(store, pattern['ontology_id'])
    fresh = [cid for cid in case_ids if cid and cid not in existing_ids and cid not in holdout_ids]
    if not fresh:
        return {'pattern_id': pattern_id, 'added': [], 'insufficient_sample': len(existing) < MIN_PATTERN_CASES}
    # If prior cases were all training (insufficient sample, < MIN_PATTERN_CASES and no frozen gate/test yet)
    # and the combined total now reaches MIN_PATTERN_CASES, re-split all cases together so 2:1:1 activates cleanly!
    has_frozen = any(c.get('frozen') or c.get('split') in ('gate', 'test') for c in existing)
    if existing and not has_frozen and (len(existing) + len(fresh)) >= MIN_PATTERN_CASES:
        combined = [c['case_id'] for c in existing] + fresh
        next_batch = max((c['batch'] for c in existing), default=0) + 1
        assignments, _ = deterministic_split(pattern_id, next_batch, combined)
    else:
        next_batch = batch if batch is not None else (max((c['batch'] for c in existing), default=0) + 1)
        assignments, _ = deterministic_split(pattern_id, next_batch, fresh)
    repros = reproductions or {}
    added = []
    for cid, split in assignments.items():
        rep = repros.get(cid)
        # E-22: reproduction check (>50% fail across 10 trials) required for gate/test.
        eff_split = split
        eff_rep = rep
        if split in ('gate', 'test'):
            if isinstance(rep, dict):
                trials = int(rep.get('trials') or 0)
                fails = int(rep.get('fails') or 0)
                if trials > 0 and (fails / trials) <= REPRODUCTION_FAIL_THRESHOLD:
                    eff_split = 'training'
            else:
                eff_rep = {'status': 'pending', 'required_trials': 10}
        store.put_pattern_case(pattern_id, cid, next_batch, eff_split, frozen=(eff_split in ('gate', 'test')), reproduction=eff_rep)
        if cid in fresh:
            added.append({'case_id': cid, 'split': eff_split, 'batch': next_batch,
                          'reproduction_verified': isinstance(rep, dict) and int(rep.get('trials') or 0) >= 10})
    return {'pattern_id': pattern_id, 'added': added, 'insufficient_sample': (len(existing) + len(added)) < MIN_PATTERN_CASES}


def record_reproductions(store, pattern_id, reproductions):
    """Apply 10-trial reproduction results to gate/test pattern cases; demote <=50% fail cases to training (E-22)."""
    pattern = store.get_pattern(pattern_id)
    if not pattern:
        raise Failure('pattern_not_found', '失败模式不存在', 404)
    demoted = []
    verified = []
    for pc in store.pattern_cases_of(pattern_id):
        cid = pc['case_id']
        rep = (reproductions or {}).get(cid)
        if not isinstance(rep, dict):
            continue
        trials = int(rep.get('trials') or 0)
        fails = int(rep.get('fails') or 0)
        eff_split = pc['split']
        if pc['split'] in ('gate', 'test') and trials > 0 and (fails / trials) <= REPRODUCTION_FAIL_THRESHOLD:
            eff_split = 'training'
            demoted.append(cid)
        elif pc['split'] in ('gate', 'test') and trials > 0:
            verified.append(cid)
        store.put_pattern_case(pattern_id, cid, pc['batch'], eff_split, frozen=(eff_split in ('gate', 'test')), reproduction=rep)
    return {'pattern_id': pattern_id, 'verified': verified, 'demoted_to_training': demoted}


NON_PATTERN_CATEGORIES = frozenset({'D', 'E', 'UNKNOWN', 'OTHER'})
INTERNAL_COMPARISON_PURPOSES = frozenset({'pattern', 'gate', 'aa'})


def _normalize_scope(raw_scope):
    """Strip markdown backticks and ``（新建）`` suffixes so equivalent target paths cluster together."""
    text = str(raw_scope or '').strip()
    if text.endswith('（新建）'):
        text = text[:-4].strip()
    elif text.endswith('(新建)'):
        text = text[:-4].strip()
    text = text.strip('`').strip()
    return text or 'general'


def _canonical_scope(targets):
    """Pick a deterministic scope from ``targets`` independent of LLM output order."""
    cleaned = sorted({_normalize_scope(t) for t in (targets or ()) if str(t or '').strip()})
    cleaned = [c for c in cleaned if c != 'general']
    return cleaned[0] if cleaned else 'general'


def _load_item_run(store, item, run_cache):
    run_id = item.get('run_id') or ''
    run_owner = item.get('owner') or ''
    if not run_id:
        return None
    key = (run_owner, run_id)
    if key not in run_cache:
        try:
            run_cache[key] = store.get(run_owner, run_id, 'runs')
        except Failure:
            run_cache[key] = None
    return run_cache[key]


def _is_internal_comparison_run(run):
    if not isinstance(run, dict):
        return False
    return bool((run.get('comparison') or {}).get('id')) or run.get('purpose') in INTERNAL_COMPARISON_PURPOSES


def _resolve_item_case_ids(store, ontology_id, item, fp_to_gate_cid, gate_cids, holdout_cids, run_cache):
    """Map suggestion item case_ids to active non-holdout gate-set case_ids (E-21/E-22).

    - Rejects holdout case_ids (zero leakage).
    - Maps numeric 1-based indices via the source run's question fingerprint against the gate-set.
    - When a gate-set exists for the package, drops stale/deleted case_ids no longer in the gate-set.
    """
    from .feedback.pipeline import fingerprint

    raw_cids = list(item.get('case_ids') or ())
    if not raw_cids:
        return []
    resolved = []
    seen = set()
    has_gate_set = bool(gate_cids or holdout_cids)
    for raw_cid in raw_cids:
        cid = str(raw_cid or '').strip()
        if not cid or cid in holdout_cids:
            continue
        target = None
        if cid in gate_cids:
            target = cid
        elif cid.isdigit():
            run = _load_item_run(store, item, run_cache)
            idx = int(cid) - 1
            cases = (run or {}).get('cases') or []
            if 0 <= idx < len(cases):
                q = str(cases[idx].get('question') or '').strip()
                mapped = fp_to_gate_cid.get(fingerprint(q)) if q else None
                if mapped and mapped not in holdout_cids:
                    target = mapped
        elif has_gate_set:
            # Non-numeric case_id not in current gate_set: try matching by question fingerprint in case
            # the eval-set case was imported into gate_set under a new case_id; otherwise drop stale ID.
            run = _load_item_run(store, item, run_cache)
            for case in (run or {}).get('cases') or ():
                if case.get('case_id') == cid:
                    q = str(case.get('question') or '').strip()
                    mapped = fp_to_gate_cid.get(fingerprint(q)) if q else None
                    if mapped and mapped not in holdout_cids:
                        target = mapped
                    break
        else:
            target = cid
        if target and target not in seen:
            seen.add(target)
            resolved.append(target)
    return resolved


def propose_patterns(store, ontology_id, owner):
    """Auto-cluster unlinked proposed suggestion items into proposed failure patterns (E-21).

    - Skips D (case issues), E (runtime errors), and unknown/other (unclassified/low-evidence).
    - Skips internal comparison sub-runs (pattern/gate/aa/comparison arms).
    - Normalizes & canonicalizes target scope so backticks or target order jitter don't fragment patterns.
    - Resolves case_ids strictly against current non-holdout gate-set cases (preventing holdout leakage & deleted-case ghosts).
    - Merges new items/cases into an existing non-retired pattern of the same (category, scope) instead of duplicating it.
    """
    from .feedback.pipeline import fingerprint

    items = [it for it in store.package_suggestion_items(ontology_id, status='proposed') if not it.get('pattern_id')]
    gs = gate_sets.get_gate_set(store, ontology_id)
    gs_cases = (gs or {}).get('cases') or []
    holdout_cids = {c['case_id'] for c in gs_cases if c.get('case_id') and c.get('split') == 'holdout'}
    gate_cids = {c['case_id'] for c in gs_cases if c.get('case_id') and c.get('split') != 'holdout'}
    fp_to_gate_cid = {}
    for c in gs_cases:
        if c.get('split') == 'holdout' or not c.get('case_id'):
            continue
        q = str(c.get('question') or '').strip()
        if q:
            fp_to_gate_cid.setdefault(fingerprint(q), c['case_id'])
    run_cache = {}

    existing_by_key = {}
    for pat in store.list_patterns(ontology_id):
        if pat.get('status') == 'retired':
            continue
        p_key = (str(pat.get('category') or '').upper(), _normalize_scope(pat.get('scope')))
        # Prefer active over proposed/paused if multiple exist
        prev = existing_by_key.get(p_key)
        if prev is None or (prev.get('status') != 'active' and pat.get('status') == 'active'):
            existing_by_key[p_key] = pat

    clusters = {}
    for it in items:
        cat = str(it.get('category') or 'other').upper()
        if cat in NON_PATTERN_CATEGORIES:
            continue
        run = _load_item_run(store, it, run_cache)
        if _is_internal_comparison_run(run):
            continue
        scope = _canonical_scope(it.get('targets'))
        key = (cat, scope)
        clusters.setdefault(key, []).append(it)

    created = []
    updated = []
    for (cat, scope), group in clusters.items():
        case_ids = []
        seen_c = set()
        for it in group:
            for cid in _resolve_item_case_ids(store, ontology_id, it, fp_to_gate_cid, gate_cids, holdout_cids, run_cache):
                if cid and cid not in seen_c:
                    seen_c.add(cid)
                    case_ids.append(cid)
        if not case_ids:
            continue
        existing = existing_by_key.get((cat, scope))
        if existing:
            pid = existing['pattern_id']
            add_cases(store, pid, case_ids)
            for it in group:
                store.update_suggestion_item(it['item_id'], pattern_id=pid)
            updated.append(pattern_summary(store, store.get_pattern(pid)))
            continue
        if len(group) < 2 and len(case_ids) < 2:
            continue
        name = f'{cat} 类问题（{scope}）'
        pat = create_pattern(
            store, ontology_id, owner,
            name=name[:200], scope=scope[:200], category=cat,
            content={'symptoms': '；'.join(str(it.get('evidence') or '')[:120] for it in group[:3])},
            case_ids=case_ids,
            suggestion_item_ids=[it['item_id'] for it in group],
        )
        created.append(pat)
    return {'ontology_id': ontology_id, 'created': created, 'updated': updated}


def summarize_from_training(store, judge, judge_settings, pattern_id):
    """Summarize pattern symptoms/cause/guideline from ONLY training cases using default judge (E-21/E-22)."""
    pattern = store.get_pattern(pattern_id)
    if not pattern:
        raise Failure('pattern_not_found', '失败模式不存在', 404)
    pack = pattern_pack(store, pattern_id)
    training = pack['training_cases']
    if not training:
        raise Failure('no_training_cases', '该模式暂无训练组用例可供归纳', 422)
    content = dict(pattern.get('content') or {})
    if judge and judge_settings and getattr(judge_settings, 'default_enabled', lambda: False)():
        import json
        current = judge_settings.effective(None)
        profile = judge.profile(current=current)
        schema = {
            'type': 'object',
            'properties': {
                'symptoms': {'type': 'string'},
                'suspected_cause': {'type': 'string'},
                'guideline': {'type': 'string'},
            },
            'required': ['symptoms', 'suspected_cause', 'guideline'],
            'additionalProperties': False,
        }
        payload = {'pattern_name': pattern['name'], 'scope': pattern['scope'], 'training_cases': training[:10]}
        resp = judge.http.json(
            'POST', current['url'], '/chat/completions', token=current['key'], timeout=60,
            json={
                'model': profile['model'], 'temperature': 0,
                'messages': [
                    {'role': 'system', 'content': '仅根据训练组失败样本归纳共性现象、疑似根因与通用修订指引，不得照抄具体问题或标准答案。'},
                    {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
                ],
                'tools': [{'type': 'function', 'function': {'name': 'submit_summary', 'parameters': schema}}],
                'tool_choice': {'type': 'function', 'function': {'name': 'submit_summary'}},
            },
        )
        call = resp['choices'][0]['message']['tool_calls'][0]['function']
        parsed = json.loads(call['arguments'])
        if isinstance(parsed, dict):
            content.update({k: str(parsed.get(k) or '')[:1500] for k in ('symptoms', 'suspected_cause', 'guideline')})
    else:
        content.setdefault('symptoms', f"共 {len(training)} 条训练组失败用例")
        content.setdefault('suspected_cause', f"涉及 {pattern.get('scope') or '知识包规则'} 定义或口径缺口")
        content.setdefault('guideline', '结合训练组共性根因补充普适业务规则，勿照抄个例')
    updated = dict(pattern, content=content, version=pattern['version'] + 1)
    store.put_pattern(updated)
    return pattern_summary(store, store.get_pattern(pattern_id))


def resolve_escalation(store, pattern_id, actor_id, action, *, note='', split_groups=None, new_scope=None, new_content=None):
    """Handle the 5 exit actions for an escalated failure pattern (E-21)."""
    pattern = store.get_pattern(pattern_id)
    if not pattern:
        raise Failure('pattern_not_found', '失败模式不存在', 404)
    if pattern['status'] != 'escalated':
        raise Failure('pattern_not_escalated', '仅 escalated 状态的模式可执行升级处置', 409)
    content = dict(pattern.get('content') or {})
    if note:
        content['escalation_note'] = note[:1000]
    if action == 'reframe':
        if new_content:
            content.update(new_content)
        updated = dict(pattern, status='active', rejected_streak=0, scope=new_scope or pattern['scope'],
                       content=content, version=pattern['version'] + 1)
        store.put_pattern(updated)
        return {'action': action, 'pattern': pattern_summary(store, store.get_pattern(pattern_id))}
    if action == 'fix_eval':
        updated = dict(pattern, status='active', rejected_streak=0, content=content, version=pattern['version'] + 1)
        store.put_pattern(updated)
        return {'action': action, 'pattern': pattern_summary(store, store.get_pattern(pattern_id))}
    if action == 'escalate_consumer':
        updated = dict(pattern, category='F', status='paused', content=content, version=pattern['version'] + 1)
        store.put_pattern(updated)
        return {'action': action, 'pattern': pattern_summary(store, store.get_pattern(pattern_id))}
    if action == 'retire':
        updated = dict(pattern, status='retired', content=content, version=pattern['version'] + 1)
        store.put_pattern(updated)
        return {'action': action, 'pattern': pattern_summary(store, store.get_pattern(pattern_id))}
    if action == 'split':
        groups = split_groups or []
        if len(groups) < 2:
            raise Failure('split_groups_required', '拆分模式至少需要提供 2 个子模式分组', 422)
        children = []
        for idx, grp in enumerate(groups, 1):
            child = create_pattern(
                store, pattern['ontology_id'], actor_id,
                name=str(grp.get('name') or f"{pattern['name']}-子模式{idx}")[:200],
                scope=str(grp.get('scope') or pattern['scope'])[:200],
                category=pattern['category'],
                content={'parent_pattern_id': pattern_id, **(grp.get('content') or {})},
                case_ids=grp.get('case_ids') or [],
            )
            children.append(child)
        store.put_pattern(dict(pattern, status='retired', content=content, version=pattern['version'] + 1))
        return {'action': action, 'pattern': pattern_summary(store, store.get_pattern(pattern_id)), 'children': children}
    raise Failure('invalid_escalation_action', '不支持的升级处置操作', 422)


def transition_pattern(store, pattern_id, actor_id, target_status):
    pattern = store.get_pattern(pattern_id)
    if not pattern:
        raise Failure('pattern_not_found', '失败模式不存在', 404)
    if target_status not in STATUSES:
        raise Failure('invalid_status', '模式状态无效', 422)
    if target_status == 'active' and pattern['category'] == 'F':
        raise Failure('consumer_pattern_cannot_activate', 'F 类模式归属消费侧，不进入建模激活态', 409)
    updated = dict(pattern, status=target_status, version=pattern['version'] + 1)
    if target_status == 'active' and not updated.get('confirmed_by'):
        updated['confirmed_by'] = actor_id
    if target_status == 'active' and pattern['status'] == 'escalated':
        updated['rejected_streak'] = 0
    store.put_pattern(updated)
    return pattern_summary(store, store.get_pattern(pattern_id))


def _latest_training_evidence(store, ontology_id, training_ids):
    """Collect latest failed answer, judge reason, category and tool calls for training case_ids."""
    if not training_ids:
        return {}
    wanted = set(training_ids)
    found = {}
    with store.lock:
        rows = store.db.execute(
            "SELECT owner, id, body FROM records WHERE kind='runs' "
            "AND COALESCE(json_extract(body,'$.base_ref.ontology_id'), json_extract(body,'$.package_ref.ontology_id'))=? "
            "ORDER BY updated DESC LIMIT 30",
            (ontology_id,),
        ).fetchall()
    import json
    for row in rows:
        if len(found) >= len(wanted):
            break
        try:
            run = json.loads(row['body'])
        except ValueError:
            continue
        ev_map = None
        for idx, case in enumerate(run.get('cases') or []):
            cid = case.get('case_id')
            if not cid or cid not in wanted or cid in found:
                continue
            j = case.get('override') or case.get('judgement') or {}
            if ev_map is None:
                ev_map = store.evidence(row['owner'], row['id'])
            calls = (ev_map.get(idx) or {}).get('calls') or []
            found[cid] = {
                'answer': case.get('answer', ''),
                'judge_reason': j.get('reason', '') if isinstance(j, dict) else '',
                'category': case.get('category') or (j.get('verdict') if isinstance(j, dict) else '') or '',
                'tool_calls': calls[:20],
            }
    return found


def pattern_pack(store, pattern_id):
    """Build modeling-facing pattern pack per Appendix A.6: full training failure details; gate/test/holdout sealed!"""
    pattern = store.get_pattern(pattern_id)
    if not pattern:
        raise Failure('pattern_not_found', '失败模式不存在', 404)
    if pattern['category'] == 'F':
        raise Failure('pattern_not_for_modeling', 'F 类模式不面向建模提供优化包', 403)
    cases = store.pattern_cases_of(pattern_id)
    gs = gate_sets.get_gate_set(store, pattern['ontology_id'])
    case_map = {c['case_id']: c for c in ((gs or {}).get('cases') or []) if c.get('case_id')}
    holdout_ids = gate_sets.holdout_case_ids(store, pattern['ontology_id'])

    training_ids = [pc['case_id'] for pc in cases if pc['split'] == 'training' and pc['case_id'] not in holdout_ids]
    latest_ev = _latest_training_evidence(store, pattern['ontology_id'], training_ids)

    training_details = []
    counts = {'training': 0, 'gate': 0, 'test': 0}
    for pc in cases:
        split = pc['split']
        if split in counts:
            counts[split] += 1
        if split == 'training' and pc['case_id'] not in holdout_ids:
            detail = case_map.get(pc['case_id']) or {}
            ev = latest_ev.get(pc['case_id']) or {}
            training_details.append({
                'case_id': pc['case_id'],
                'case_rev': int(detail.get('case_rev') or 1),
                'question': detail.get('question', ''),
                'reference': detail.get('reference', ''),
                'answer': ev.get('answer', ''),
                'judge_reason': ev.get('judge_reason', ''),
                'category': ev.get('category', ''),
                'tool_calls': ev.get('tool_calls', []),
                'tags': detail.get('tags'),
                'batch': pc['batch'],
            })

    all_lessons = store.list_lessons(pattern_id=pattern_id)
    reviewed_lessons = [
        {'lesson_id': l['lesson_id'], 'outcome': l['outcome'], 'summary': l['summary'],
         'rule_lesson': l['rule_lesson'], 'boundary': l['boundary']}
        for l in all_lessons if l.get('status') in ('reviewed', 'published')
    ]
    blocked_list = []
    seen_digests = set()
    for l in all_lessons:
        bd = l.get('blocked_digest')
        if bd and bd not in seen_digests:
            seen_digests.add(bd)
            blocked_list.append({'digest': bd, 'summary': l.get('summary', '')})

    linked_items = []
    seen_items = set()
    for it in store.pattern_suggestion_items(pattern_id):
        if it['item_id'] not in seen_items:
            seen_items.add(it['item_id'])
            linked_items.append({
                'item_id': it['item_id'],
                'suggestion': it.get('suggestion', ''),
                'targets': it.get('targets') or [],
            })
    for iid in (pattern.get('content') or {}).get('suggestion_item_ids') or ():
        if iid not in seen_items:
            it = store.get_suggestion_item(iid)
            if it:
                seen_items.add(iid)
                linked_items.append({
                    'item_id': it['item_id'],
                    'suggestion': it.get('suggestion', ''),
                    'targets': it.get('targets') or [],
                })

    guards = select_guard_cases(store, pattern['ontology_id'], pattern_id, pattern['scope'])
    content = pattern.get('content') or {}
    sealed_counts = {'gate': counts['gate'], 'test': counts['test'], 'holdout': len(holdout_ids), 'guard': len(guards)}
    pack_revision = int(pattern['version']) + len(training_details) + len(reviewed_lessons) + len(blocked_list) + len(linked_items)
    return {
        'pack_revision': pack_revision,
        'pattern': {
            'pattern_id': pattern['pattern_id'],
            'ontology_id': pattern['ontology_id'],
            'name': pattern['name'],
            'scope': pattern['scope'],
            'category': pattern['category'],
            'status': pattern['status'],
            'version': pattern['version'],
            'rejected_streak': pattern['rejected_streak'],
            'symptoms': content.get('symptoms', ''),
            'suspected_cause': content.get('suspected_cause', ''),
            'guideline': content.get('guideline', ''),
            'content': content,
        },
        'training_cases': training_details,
        'sealed_counts': sealed_counts,
        'counts': {**counts, 'holdout': len(holdout_ids), 'guard': len(guards)},
        'lessons': reviewed_lessons,
        'blocked': blocked_list,
        'items': linked_items,
    }


class PatternCreateBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ontology_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=200)
    scope: str = Field(default='', max_length=200)
    category: str = Field(default='other', max_length=32)
    content: dict = Field(default_factory=dict)
    case_ids: list[str] = Field(default_factory=list, max_length=200)
    suggestion_item_ids: list[str] = Field(default_factory=list, max_length=100)


class PatternCasesBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    case_ids: list[str] = Field(min_length=1, max_length=200)
    reproductions: dict = Field(default_factory=dict)


class EscalationResolveBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['reframe', 'split', 'fix_eval', 'escalate_consumer', 'retire']
    note: str = Field(default='', max_length=1000)
    new_scope: str | None = Field(default=None, max_length=200)
    new_content: dict | None = None
    split_groups: list[dict] | None = None


class ReproductionBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reproductions: dict = Field(default_factory=dict)


def register(app, prefix, store, actor, package_access, delegations, *, judge=None, judge_settings=None):
    @app.post(f'{prefix}/patterns/propose')
    def propose(request: Request, ontology_id: str = Query(min_length=1, max_length=128)):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        return propose_patterns(store, ontology_id, owner)

    @app.post(f'{prefix}/patterns/{{pattern_id}}/summarize')
    def summarize_pattern(pattern_id: str, request: Request):
        owner, token = actor(request)
        pattern = store.get_pattern(pattern_id)
        if not pattern:
            raise Failure('pattern_not_found', '失败模式不存在', 404)
        package_access.require(owner, token, pattern['ontology_id'])
        return summarize_from_training(store, judge, judge_settings, pattern_id)

    @app.post(f'{prefix}/patterns/{{pattern_id}}/reproductions')
    def submit_reproductions(pattern_id: str, body: ReproductionBody, request: Request):
        owner, token = actor(request)
        pattern = store.get_pattern(pattern_id)
        if not pattern:
            raise Failure('pattern_not_found', '失败模式不存在', 404)
        package_access.require(owner, token, pattern['ontology_id'])
        return record_reproductions(store, pattern_id, body.reproductions)

    @app.post(f'{prefix}/patterns/{{pattern_id}}/resolve-escalation')
    def resolve_esc(pattern_id: str, body: EscalationResolveBody, request: Request):
        owner, token = actor(request)
        pattern = store.get_pattern(pattern_id)
        if not pattern:
            raise Failure('pattern_not_found', '失败模式不存在', 404)
        package_access.require(owner, token, pattern['ontology_id'])
        return resolve_escalation(store, pattern_id, owner, body.action, note=body.note,
                                  split_groups=body.split_groups, new_scope=body.new_scope,
                                  new_content=body.new_content)

    @app.get(f'{prefix}/patterns')
    def list_patterns(request: Request, ontology_id: str = Query(min_length=1, max_length=128),
                      status: str = Query(default='')):
        grant = delegations.verify(request)
        if grant:
            if grant['ontology_id'] != ontology_id:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
        else:
            owner, token = actor(request)
            package_access.require(owner, token, ontology_id)
        rows = store.list_patterns(ontology_id, status or None)
        if grant:
            # Modeling never sees F-category consumer patterns
            rows = [r for r in rows if r['category'] != 'F']
        return {'ontology_id': ontology_id, 'items': [pattern_summary(store, r) for r in rows]}

    @app.post(f'{prefix}/patterns', status_code=201)
    def create(body: PatternCreateBody, request: Request):
        owner, token = actor(request)
        package_access.require(owner, token, body.ontology_id)
        return create_pattern(store, body.ontology_id, owner, name=body.name, scope=body.scope,
                              category=body.category, content=body.content, case_ids=body.case_ids,
                              suggestion_item_ids=body.suggestion_item_ids)

    @app.get(f'{prefix}/patterns/{{pattern_id}}')
    def get_one(pattern_id: str, request: Request):
        grant = delegations.verify(request)
        pattern = store.get_pattern(pattern_id)
        if not pattern:
            raise Failure('pattern_not_found', '失败模式不存在', 404)
        if grant:
            if grant['ontology_id'] != pattern['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
        else:
            owner, token = actor(request)
            package_access.require(owner, token, pattern['ontology_id'])
        return pattern_summary(store, pattern)

    @app.get(f'{prefix}/patterns/{{pattern_id}}/pack')
    def get_pack(pattern_id: str, request: Request):
        grant = delegations.verify(request)
        pattern = store.get_pattern(pattern_id)
        if not pattern:
            raise Failure('pattern_not_found', '失败模式不存在', 404)
        if grant:
            if grant['ontology_id'] != pattern['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
        else:
            owner, token = actor(request)
            package_access.require(owner, token, pattern['ontology_id'])
        return pattern_pack(store, pattern_id)

    @app.post(f'{prefix}/patterns/{{pattern_id}}/cases')
    def append_cases(pattern_id: str, body: PatternCasesBody, request: Request):
        owner, token = actor(request)
        pattern = store.get_pattern(pattern_id)
        if not pattern:
            raise Failure('pattern_not_found', '失败模式不存在', 404)
        package_access.require(owner, token, pattern['ontology_id'])
        return add_cases(store, pattern_id, body.case_ids, reproductions=body.reproductions)

    for action, target in (('activate', 'active'), ('pause', 'paused'), ('retire', 'retired'), ('confirm', 'active')):
        def _make_handler(t_status):
            def handler(pattern_id: str, request: Request):
                owner, token = actor(request)
                pattern = store.get_pattern(pattern_id)
                if not pattern:
                    raise Failure('pattern_not_found', '失败模式不存在', 404)
                package_access.require(owner, token, pattern['ontology_id'])
                return transition_pattern(store, pattern_id, owner, t_status)
            return handler
        app.add_api_route(f'{prefix}/patterns/{{pattern_id}}/{action}', _make_handler(target), methods=['POST'])
