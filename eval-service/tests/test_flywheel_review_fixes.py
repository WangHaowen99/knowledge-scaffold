"""Regression tests covering every Eval-Service & Hub review fix from Phase 0 & Phase 1."""
import io
import json
import zipfile
from unittest.mock import MagicMock

import pytest

from evaluation import artifacts, calibration, candidates, carryover, checks, comparisons, execution, gate_sets, lessons, patterns, release_gates, scoring
from evaluation.core import Failure, digest
from evaluation.store import gate_owner
from test_milestone3 import _pkg_zip, _register_pkg_release, environment  # noqa: F401


def test_checks_values_tolerance_list_refusal_question_numbers_and_exact_forbidden_op():
    # 1. check_values supports S0-13 list[{label, value, unit}] and tolerance field
    ok, res = checks.check_values(
        [{'label': '总金额', 'value': 100.0, 'tolerance': 0.5}],
        [{'label': '总金额', 'value': 100.4, 'unit': '万元'}],
        '',
    )
    assert ok is True and res[0]['source'] == 'judge' and res[0]['ok'] is True

    # Relative % tolerance
    ok_pct, _ = checks.check_values(
        [{'label': '增长率', 'value': 200.0, 'tolerance': '1%'}],
        {'增长率': 201.5},
        '',
    )
    assert ok_pct is True

    # 2. check_refusal ignores numbers echoed from question (e.g. year 2025)
    r_status, r_cls = checks.check_refusal(
        True, True, '抱歉，2025年暂无相关数据，无法回答。', question='2025年的销售总额是多少？'
    )
    assert (r_status, r_cls) == ('pass', 'refusal_ok')

    # 3. Normal case without expect.refusal emits refusal_bad when judge reports refused=True
    chk = checks.evaluate(
        {'question': '订单总量是多少？'},
        '抱歉无法回答。',
        tool_names=[],
        judge_output={'refused': True},
    )
    assert chk['status'] == 'fail' and chk['failure_class'] == 'refusal_bad'

    # 4. forbidden_operations uses exact/delimiter-bounded match, NOT raw substring ('sum' != 'summary')
    chk_ok = checks.evaluate(
        {'question': '汇总', 'expect': {'forbidden_operations': ['sum']}},
        'ok',
        tool_names=['generate_summary'],
    )
    assert chk_ok['status'] == 'pass' and chk_ok['forbidden_hit'] == []

    chk_hit = checks.evaluate(
        {'question': '汇总', 'expect': {'forbidden_operations': ['sum']}},
        'ok',
        tool_names=['execute_script:sum'],
    )
    assert chk_hit['status'] == 'fail' and chk_hit['forbidden_hit'] == ['sum']


def test_extract_evidence_docs_reads_package_paths_from_tool_calls():
    calls = [
        {'tool': 'ontology_context', 'input': '{"path": "objects/order.md", "entity": "order"}', 'output': 'see metrics/gmv.md'},
    ]
    docs = execution._extract_evidence_docs(calls)
    assert 'objects/order.md' in docs and 'order' in docs and 'metrics/gmv.md' in docs


def test_compute_p1_f2_trace_tool_calls_f1_tag_cluster_and_a5_fields():
    def _case(i, passed, *, tools=2, tags=None):
        return {
            'case_id': f'c_{i:012x}',
            'question': f'Synthetic Q {i}',
            'status': 'settled',
            'tags': tags or [],
            'trace': {'tool_calls': tools},
            'valid_trials': 3,
            'pass_count': 3 if passed else 0,
            'judgement': {'verdict': 'pass' if passed else 'fail', 'reason': 'ok'},
        }

    base = {'id': 'r_b', 'status': 'completed', 'case_revision': 1, 'cases': [_case(i, True, tools=2, tags=['billing'] if i < 2 else []) for i in range(30)]}
    cand = {'id': 'r_c', 'status': 'completed', 'case_revision': 1, 'cases': [_case(i, i >= 2, tools=4, tags=['billing'] if i < 2 else []) for i in range(30)]}
    res = comparisons.compute_p1({'baseline': base, 'candidate': cand}, comparison_id='cmp_review_f1f2', delta=0.10)
    assert 'F1' in res['flags'] and 'billing' in res['flag_details']['F1']['clustered_tags']
    assert 'F2' in res['flags'] and 'tool_calls_jump' in res['flag_details']['F2']
    assert isinstance(res['ci95'], list) and len(res['ci95']) == 2
    assert res['ci_halfwidth'] is not None
    assert 'target' in res


def test_comparable_checks_source_revision_nl2sql_repeat_count_and_80pct_overlap():
    base = {
        'case_revision': 1, 'model_profile_id': 'm1', 'judge': {'revision': 'j1'},
        'source': {'id': 'ds1', 'revision': 1},
        'fingerprint': {'nl2sql': {'rev': 'a'}, 'repeat_count': 3},
        'cases': [{'case_id': f'c_{i:012x}'} for i in range(10)],
    }
    cand_overlap = {
        **base, 'case_revision': 2,
        'cases': [{'case_id': f'c_{i:012x}'} for i in range(9)] + [{'case_id': 'c_999999999999'}],
    }
    res_overlap = comparisons.comparable(base, cand_overlap)
    assert res_overlap['ok'] is True and 'eval_set_partial_overlap' in res_overlap['f3_reasons']

    cand_diff_src_rev = {**base, 'source': {'id': 'ds1', 'revision': 2}}
    assert 'data_source_revision' in comparisons.comparable(base, cand_diff_src_rev)['reasons']

    cand_diff_nl2sql = {**base, 'fingerprint': {'nl2sql': {'rev': 'b'}, 'repeat_count': 3}}
    assert 'nl2sql' in comparisons.comparable(base, cand_diff_nl2sql)['reasons']

    cand_diff_rep = {**base, 'fingerprint': {'nl2sql': {'rev': 'a'}, 'repeat_count': 1}}
    assert 'repeat_count' in comparisons.comparable(base, cand_diff_rep)['reasons']


def test_holdout_sealing_on_evidence_trials_and_index_preserving_artifacts(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']

    # Create gate set with owner as steward, then switch stewards so owner is non-steward
    cases = [
        {'case_id': 'c_000000000001', 'question': 'Public question one', 'reference': 'ans 1', 'split': 'regression'},
        {'case_id': 'c_000000000002', 'question': 'Secret holdout text', 'reference': 'secret ref', 'split': 'holdout'},
        {'case_id': 'c_000000000003', 'question': 'Public question three', 'reference': 'ans 3', 'split': 'regression'},
    ]
    gate_sets.upsert_gate_set(store, 'knowledge_package_demo', 'other_steward', name='GS', cases=cases, stewards=['other_steward'])

    # Non-steward cannot call add_case_to_split
    with pytest.raises(Failure) as exc_info:
        gate_sets.add_case_to_split(store, 'knowledge_package_demo', owner, {'question': 'x', 'reference': 'y'})
    assert exc_info.value.status == 403

    run = store.create(owner, 'runs', {
        'status': 'completed', 'run_type': 'data', 'origin': 'evaluation',
        'base_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'r1', 'version': '0.1.1'},
        'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'r1', 'version': '0.1.1'},
        'cases': [
            {**cases[0], 'status': 'settled', 'answer': 'ans 1', 'judgement': {'verdict': 'pass', 'reason': 'ok'}},
            {**cases[1], 'status': 'settled', 'answer': 'secret ans', 'judgement': {'verdict': 'fail', 'reason': 'secret fail'}},
            {**cases[2], 'status': 'settled', 'answer': 'wrong 3', 'judgement': {'verdict': 'fail', 'reason': 'bad 3'}},
        ],
    })
    store.put_evidence(owner, run['id'], 1, {'calls': [{'tool': 'secret_tool', 'input': 'secret'}]})
    store.put_evidence(owner, run['id'], 2, {'calls': [{'tool': 'public_tool', 'input': 'pub3'}]})
    store.put_trial(run['id'], 1, 0, {'case_id': 'c_000000000002', 'status': 'settled', 'answer': 'secret ans'})
    store.put_trial(run['id'], 2, 0, {'case_id': 'c_000000000003', 'status': 'settled', 'answer': 'wrong 3'})

    # Exit checks: evidence & trials MUST hide holdout index 1 from non-steward
    assert client.get(f"/evaluation/api/runs/{run['id']}/results/1/evidence").status_code == 404
    assert client.get(f"/evaluation/api/runs/{run['id']}/results/2/evidence").status_code == 200
    assert client.get(f"/evaluation/api/runs/{run['id']}/trials?case_index=1").status_code == 404
    all_trials = client.get(f"/evaluation/api/runs/{run['id']}/trials").json()['items']
    assert [t['case_index'] for t in all_trials] == [2]

    # Index-preserving export redaction: report keeps total=3, omits holdout text, and preserves ### 3. numbering!
    redacted = gate_sets.redact_holdout_for_export(store, run)
    assert len(redacted['cases']) == 3
    rep_md = artifacts.render_report(redacted, 'eval-demo', 1700000000)
    assert 'Secret holdout text' not in rep_md and 'secret ans' not in rep_md and 'secret fail' not in rep_md
    assert '### 1.' in rep_md and '### 2.' not in rep_md and '### 3.' in rep_md
    assert '留出题：1 条' in rep_md and '主分（严格通过率）' in rep_md
    ans_json = json.loads(artifacts.render_answers(redacted))
    assert [a['resultId'] for a in ans_json['answers']] == ['case-1', 'case-3']


def test_release_gate_security_union_scope_static_critical_delegated_release_and_graduation(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    base_raw = _pkg_zip(version='0.1.1', files={'objects/order.md': '# v1', 'objects/extra.md': '# e1'})
    snap_trick = _pkg_zip(version='0.1.1-eval.0', files={'objects/order.md': '# v_trick', 'objects/extra.md': '# e1'})
    snap_ok = _pkg_zip(version='0.1.1-eval.1', files={'objects/order.md': '# v2', 'objects/extra.md': '# e1'})
    snap_out = _pkg_zip(version='0.1.1-eval.2', files={'objects/order.md': '# v2', 'objects/extra.md': '# SNEAKY'})
    formal_ok = _pkg_zip(version='0.1.2', files={'objects/order.md': '# v2', 'objects/extra.md': '# e1'})

    _register_pkg_release(deps, 'rg_b', '0.1.1', base_raw, kind='release')
    _register_pkg_release(deps, 'rg_s_trick', '0.1.1-eval.0', snap_trick, kind='evaluation_snapshot', base_release_id='rg_b')
    _register_pkg_release(deps, 'rg_s_ok', '0.1.1-eval.1', snap_ok, kind='evaluation_snapshot', base_release_id='rg_b')
    _register_pkg_release(deps, 'rg_s_out', '0.1.1-eval.2', snap_out, kind='evaluation_snapshot', base_release_id='rg_b')
    _register_pkg_release(deps, 'rg_f', '0.1.2', formal_ok, kind='release')

    # 1. Exact candidate scope rejects substring tricks like "md", and blacklists its server-side diff_digest
    pat = client.post('/evaluation/api/patterns', json={'ontology_id': 'knowledge_package_demo', 'name': 'Scope test', 'category': 'A'}).json()
    client.post(f"/evaluation/api/patterns/{pat['pattern_id']}/activate")
    sub_trick = client.post('/evaluation/api/candidates', json={
        'request_id': 'cand_trick', 'ontology_id': 'knowledge_package_demo', 'pattern_id': pat['pattern_id'],
        'snapshot_release_id': 'rg_s_trick', 'base_release_id': 'rg_b',
        'declared_units': [{'path': 'md', 'section': ''}],
    }).json()
    assert sub_trick['status'] == 'rejected_scope'
    dup_blocked = client.post('/evaluation/api/candidates', json={
        'request_id': 'cand_trick_dup', 'ontology_id': 'knowledge_package_demo', 'pattern_id': pat['pattern_id'],
        'snapshot_release_id': 'rg_s_trick', 'base_release_id': 'rg_b',
        'declared_units': [{'path': 'objects/order.md', 'section': ''}],
    }).json()
    assert dup_blocked['status'] == 'blocked_duplicate'

    # 2. Valid candidate adopted
    cand = client.post('/evaluation/api/candidates', json={
        'request_id': 'cand_valid', 'ontology_id': 'knowledge_package_demo', 'pattern_id': pat['pattern_id'],
        'snapshot_release_id': 'rg_s_ok', 'base_release_id': 'rg_b',
        'declared_units': [{'path': 'objects/order.md', 'section': ''}],
    }).json()
    client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/decision", json={'request_id': 'd1', 'decision': 'adopt'})

    # 3. Release gate refuses merged snapshot touching file outside candidate declared_units union
    out_resp = client.post('/evaluation/api/release-gates', json={
        'request_id': 'rg_out', 'ontology_id': 'knowledge_package_demo',
        'candidate_ids': [cand['candidate_id']], 'snapshot_release_id': 'rg_s_out', 'base_release_id': 'rg_b',
    })
    assert out_resp.status_code == 422 and out_resp.json()['code'] == 'release_scope_exceeded'

    # 4. static_checks.critical > 0 maps to reject verdict
    crit_rg = client.post('/evaluation/api/release-gates', json={
        'request_id': 'rg_crit', 'ontology_id': 'knowledge_package_demo',
        'candidate_ids': [cand['candidate_id']], 'snapshot_release_id': 'rg_s_ok', 'base_release_id': 'rg_b',
        'static_checks': {'critical': 1, 'warning': 0},
        'comparison_result': {'stage': 'p1', 'verdict': 'non_inferior', 'flags': []},
    }).json()
    assert crit_rg['verdict'] == 'reject' and crit_rg['status'] == 'failed'
    # approve not allowed when verdict=='reject'
    assert client.post(f"/evaluation/api/release-gates/{crit_rg['release_gate_id']}/decision",
                       json={'request_id': 'bad_app', 'decision': 'approve', 'reason': 'x'}).status_code == 409

    # 5. Graduation + demotion + override exclusion (E-19)
    gate_sets.upsert_gate_set(store, 'knowledge_package_demo', 'synthetic-user-a', name='GS', cases=[
        {'case_id': 'c_111111111111', 'question': 'Reg Q', 'reference': 'r', 'split': 'regression'},
        {'case_id': 'c_222222222222', 'question': 'Cap Q', 'reference': 'r', 'split': 'capability'},
    ], stewards=['synthetic-user-a'])
    assert gate_sets.graduate_cases(store, 'knowledge_package_demo', ['c_222222222222'], failed_case_ids=['c_111111111111'], is_override=True) == {'graduated': [], 'demoted': []}
    assert gate_sets.graduate_cases(store, 'knowledge_package_demo', ['c_222222222222'], failed_case_ids=['c_111111111111'])['demoted'] == []
    res2 = gate_sets.graduate_cases(store, 'knowledge_package_demo', ['c_222222222222'], failed_case_ids=['c_111111111111'])
    assert res2 == {'graduated': ['c_222222222222'], 'demoted': ['c_111111111111']}


def test_patterns_propose_escalation_exits_and_carryover_7col_header(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    # Seed 2 unlinked suggestion items -> propose_patterns clusters into 1 proposed pattern
    store.replace_suggestion_items('run_p1', owner, 'knowledge_package_demo', [
        {'item_id': 'it_a1', 'category': 'B', 'case_ids': ['c_000000000001'], 'targets': ['metrics/rev.md'], 'evidence': 'e1', 'suggestion': 's1'},
        {'item_id': 'it_a2', 'category': 'B', 'case_ids': ['c_000000000002'], 'targets': ['metrics/rev.md'], 'evidence': 'e2', 'suggestion': 's2'},
    ])
    proposed = client.post('/evaluation/api/patterns/propose?ontology_id=knowledge_package_demo').json()
    assert len(proposed['created']) == 1
    pid = proposed['created'][0]['pattern_id']

    # Escalate and test exit action
    p = store.get_pattern(pid)
    store.put_pattern(dict(p, status='escalated', rejected_streak=3))
    res = client.post(f'/evaluation/api/patterns/{pid}/resolve-escalation', json={'action': 'reframe', 'note': 'redefined'})
    assert res.status_code == 200 and res.json()['pattern']['status'] == 'active' and res.json()['pattern']['rejected_streak'] == 0

    # Carryover 7-column header matches suggestions.py
    assert carryover.HEADER.count('|') == 8


def test_propose_patterns_skips_de_and_maps_feedback_numeric_indices_to_gate_set(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    # Gate set has 2 capability cases matching feedback questions
    gate_sets.upsert_gate_set(store, oid, owner, name='GS', cases=[
        {'case_id': 'c_fb0000000001', 'question': 'Synthetic Q1 for pattern mapping?', 'reference': 'R1', 'split': 'capability'},
        {'case_id': 'c_fb0000000002', 'question': 'Synthetic Q2 for pattern mapping?', 'reference': 'R2', 'split': 'capability'},
        {'case_id': 'c_fb0000000003', 'question': 'Synthetic Q3 holdout secret?', 'reference': 'R3', 'split': 'holdout'},
    ], stewards=[owner])
    fb_run = store.create('feedback-' + oid, 'runs', {
        'origin': 'consumer_feedback',
        'package_ref': {'ontology_id': oid, 'release_id': 'rel_1', 'version': '0.1.1'},
        'cases': [
            {'question': 'Synthetic Q1 for pattern mapping?', 'reference': 'R1'},
            {'question': 'Synthetic Q2 for pattern mapping?', 'reference': 'R2'},
            {'question': 'Synthetic Q3 holdout secret?', 'reference': 'R3'},
            {'question': 'Synthetic Q4 not in gate set?', 'reference': 'R4'},
        ],
    })
    store.replace_suggestion_items(fb_run['id'], 'feedback-' + oid, oid, [
        {'item_id': 'it_d1', 'category': 'D', 'case_ids': ['1', '2'], 'targets': [], 'evidence': 'case issue', 'suggestion': 'fix case'},
        {'item_id': 'it_e1', 'category': 'E', 'case_ids': ['1', '2'], 'targets': [], 'evidence': 'runtime err', 'suggestion': 'retry'},
        {'item_id': 'it_a1', 'category': 'A', 'case_ids': ['1', '3', '4'], 'targets': ['`ontology/operation/op_demo.md`'], 'evidence': 'missing rule', 'suggestion': 'add rule'},
        {'item_id': 'it_a2', 'category': 'A', 'case_ids': ['2'], 'targets': ['`ontology/operation/op_demo.md`'], 'evidence': 'missing rule 2', 'suggestion': 'add rule 2'},
    ])

    proposed = client.post(f'/evaluation/api/patterns/propose?ontology_id={oid}').json()
    assert len(proposed['created']) == 1
    pat = proposed['created'][0]
    assert pat['category'] == 'A'
    pack = client.get(f"/evaluation/api/patterns/{pat['pattern_id']}/pack").json()
    tc_ids = {tc['case_id'] for tc in pack['training_cases']}
    assert tc_ids == {'c_fb0000000001', 'c_fb0000000002'}
    assert all(tc['question'] and tc['reference'] for tc in pack['training_cases'])


def test_manual_candidate_gate_to_test_uses_cached_cred_and_waiting_auth_resume(environment, monkeypatch):
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    # Setup gate set + pattern (gate + test cases) + default judge + previous none-mode run for config discovery
    gs = gate_sets.upsert_gate_set(store, oid, owner, name='GS', cases=[
        {'case_id': 'c_tr1111111111', 'question': 'Train Q1', 'reference': 'r', 'split': 'capability'},
        {'case_id': 'c_tr2222222222', 'question': 'Train Q2', 'reference': 'r', 'split': 'capability'},
        {'case_id': 'c_gt1111111111', 'question': 'Gate Q1', 'reference': 'r', 'split': 'capability'},
        {'case_id': 'c_ts1111111111', 'question': 'Test Q1', 'reference': 'r', 'split': 'capability'},
    ], stewards=[owner])
    pat = patterns.create_pattern(
        store, oid, owner, name='Pattern Auth Test', scope='objects/order.md', category='A',
        case_ids=['c_tr1111111111', 'c_tr2222222222', 'c_gt1111111111', 'c_ts1111111111'],
    )
    patterns.transition_pattern(store, pat['pattern_id'], owner, 'active')
    # Seed a completed none-mode run so _default_run_config_for_package finds a runnable config
    store.create(owner, 'runs', {
        'status': 'completed', 'package_ref': {'ontology_id': oid, 'release_id': 'rel_b'},
        'source': {'mode': 'none'}, 'workspace': 'ws_demo', 'cases': [], 'created_at': 1.0,
    }, 'seed_none_run')

    base_zip = _pkg_zip(version='0.1.0', files={'objects/order.md': 'v1'})
    cand_zip = _pkg_zip(version='0.1.1-eval.1', files={'objects/order.md': 'v2'})
    _register_pkg_release(deps, 'rel_b', '0.1.0', base_zip, kind='release')
    _register_pkg_release(deps, 'rel_s', '0.1.1-eval.1', cand_zip,
                          kind='evaluation_snapshot', base_release_id='rel_b')

    created_cmps = []

    def fake_cmp_create(cmp_owner, req_body, token, refresh, grant=None, *, meta=None, custom_cases=None, repeat_count=None):
        cid = f"cmp_{len(created_cmps) + 1}"
        rec = {
            'id': cid, 'status': 'running', 'ontology_id': oid, 'meta': dict(meta or {}),
            'runs': {'baseline': f'rb_{cid}', 'candidate': f'rc_{cid}'},
            'token_used': token, 'refresh_used': refresh,
        }
        created_cmps.append(rec)
        return rec

    monkeypatch.setattr(app.state.comparisons, 'create', fake_cmp_create)
    # Seed baseline (0/10 pass) & candidate (10/10 pass) runs for gate comparison so Fisher p < 0.05
    cand_resp = client.post(
        '/evaluation/api/candidates',
        headers={'X-Refresh-Token': 'synthetic-refresh-tok'},
        json={
            'request_id': 'cand_manual_auth', 'ontology_id': oid, 'pattern_id': pat['pattern_id'],
            'base_release_id': 'rel_b', 'snapshot_release_id': 'rel_s',
            'declared_units': [{'path': 'objects/order.md', 'section': ''}],
        },
    )
    assert cand_resp.status_code == 201, cand_resp.text
    cand = cand_resp.json()
    cid = cand['candidate_id']
    assert cand['status'] == 'gate_running'
    assert len(created_cmps) == 1 and created_cmps[0]['meta']['tier'] == 'gate'
    assert created_cmps[0]['refresh_used'] == 'synthetic-refresh-tok'
    assert cid in app.state.candidate_credentials

    # Prepare gate comparison runs (base 0/10, cand 10/10 -> Fisher p << 0.05)
    gate_cid = store.get(gate_sets.gate_owner(oid), cid, 'candidates')['gate_case_ids'][0]
    b_run = store.create(owner, 'runs', {
        'status': 'completed', 'repeat_count': 10,
        'cases': [{'case_id': gate_cid, 'question': 'Gate Q1', 'status': 'completed', 'judgement': {'verdict': 'fail'}}],
    }, 'rb_seed')
    c_run = store.create(owner, 'runs', {
        'status': 'completed', 'repeat_count': 10,
        'cases': [{'case_id': gate_cid, 'question': 'Gate Q1', 'status': 'completed', 'judgement': {'verdict': 'pass'}}],
    }, 'rc_seed')
    for t in range(10):
        store.put_trial(b_run['id'], 0, t, {'status': 'completed', 'verdict': 'fail', 'category': 'fail'})
        store.put_trial(c_run['id'], 0, t, {'status': 'completed', 'verdict': 'pass', 'category': 'pass'})

    # Case A: Cached credential exists -> gate finishes -> test tier launches automatically!
    app.state.comparisons.on_finish(owner, {
        'id': 'cmp_1', 'status': 'ready', 'ontology_id': oid,
        'meta': {'candidate_id': cid, 'ontology_id': oid, 'tier': 'gate'},
        'runs': {'baseline': b_run['id'], 'candidate': c_run['id']},
    })
    assert len(created_cmps) == 2 and created_cmps[1]['meta']['tier'] == 'test'
    assert client.get(f'/evaluation/api/candidates/{cid}').json()['status'] == 'test_running'

    # Case B: Simulated restart (cached credential cleared, no delegation) -> gate finishes -> waiting_auth, NOT stuck test_running
    app.state.candidate_credentials.clear()
    rec_raw = store.get(gate_sets.gate_owner(oid), cid, 'candidates')
    store.save(gate_sets.gate_owner(oid), cid, dict(rec_raw, status='gate_running', gate=None))
    app.state.comparisons.on_finish(owner, {
        'id': 'cmp_1', 'status': 'ready', 'ontology_id': oid,
        'meta': {'candidate_id': cid, 'ontology_id': oid, 'tier': 'gate'},
        'runs': {'baseline': b_run['id'], 'candidate': c_run['id']},
    })
    waiting = client.get(f'/evaluation/api/candidates/{cid}').json()
    assert waiting['status'] == 'waiting_auth'
    assert waiting['gate']['verdict'] == 'accepted'
    assert len(created_cmps) == 2  # no phantom test comparison

    # Resuming via POST /candidates/{cid}/resume with user login launches test tier cleanly
    resumed = client.post(
        f'/evaluation/api/candidates/{cid}/resume',
        headers={'X-Refresh-Token': 'synthetic-refresh-tok-2'},
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()['status'] == 'test_running'
    assert len(created_cmps) == 3 and created_cmps[2]['meta']['tier'] == 'test'


def test_aggregate_trials_prefers_valid_representative_and_detail_counts_handles_settled_without_judgement():
    # Excluded manual trial before valid judged trials must not steal representative and drop judgement.
    case_mixed = {'question': 'Synthetic Q1', 'reference': 'R1', 'status': 'executing'}
    trials_mixed = [
        {'status': 'manual', 'category': 'manual', 'verdict': None, 'judgement': None, 'answer': 'unclear'},
        {'status': 'settled', 'category': 'pass', 'verdict': 'pass', 'judgement': {'verdict': 'pass', 'reason': 'ok'}, 'answer': 'ans1'},
        {'status': 'settled', 'category': 'fail', 'verdict': 'fail', 'judgement': {'verdict': 'fail', 'reason': 'wrong'}, 'answer': 'ans2'},
    ]
    execution._aggregate_trials(case_mixed, trials_mixed, repeat_count=3)
    assert case_mixed.get('status') == 'settled'
    assert (case_mixed.get('judgement') or {}).get('verdict') == 'fail'
    assert case_mixed.get('stability') == 'unstable'

    # All-clarify settled case has valid trials without a judge verdict; detail_counts must bucket it as fail, not pending.
    case_clarify = {'question': 'Synthetic Q2', 'reference': 'R2', 'status': 'executing'}
    trials_clarify = [
        {'status': 'manual', 'category': 'clarify', 'verdict': None, 'judgement': None, 'answer': 'need more info'},
        {'status': 'manual', 'category': 'clarify', 'verdict': None, 'judgement': None, 'answer': 'need more info'},
    ]
    execution._aggregate_trials(case_clarify, trials_clarify, repeat_count=2)
    assert case_clarify.get('status') == 'settled'
    assert 'judgement' not in case_clarify
    assert case_clarify.get('category') == 'clarify'

    counts = scoring.detail_counts({
        'cases': [
            case_mixed,
            case_clarify,
            {'status': 'settled', 'category': 'pass', 'stability': 'stable_pass'},
            {'status': 'settled', 'category': 'exec_env'},
            {'status': 'settled', 'category': 'judge_error'},
            {'status': 'settled', 'category': 'manual'},
        ],
    })
    assert counts['pending'] == 0
    assert counts['fail'] == 2
    assert counts['pass'] == 1
    assert counts['execution_error'] == 1
    assert counts['judge_error'] == 1
    assert counts['manual'] == 1


def test_release_gate_skips_temp_cmp_workspace_and_preserves_sync_failure_status(environment, monkeypatch):
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    gate_sets.upsert_gate_set(store, oid, owner, name='GS', cases=[
        {'case_id': 'c_tr1111111111', 'question': 'Train Q1', 'reference': 'r', 'split': 'capability'},
        {'case_id': 'c_tr2222222222', 'question': 'Train Q2', 'reference': 'r', 'split': 'capability'},
        {'case_id': 'c_gt1111111111', 'question': 'Gate Q1', 'reference': 'r', 'split': 'capability'},
    ], stewards=[owner])
    pat = patterns.create_pattern(
        store, oid, owner, name='Pattern RG Config', scope='objects/order.md', category='A',
        case_ids=['c_tr1111111111', 'c_tr2222222222', 'c_gt1111111111'],
    )
    patterns.transition_pattern(store, pat['pattern_id'], owner, 'active')

    # Older normal run has the persistent workspace; newer comparison candidate arm has an ephemeral -cmp-<hex8> workspace.
    store.create(owner, 'runs', {
        'status': 'completed', 'package_ref': {'ontology_id': oid, 'release_id': 'rel_b'},
        'source': {'mode': 'none'}, 'workspace': 'workspace_demo', 'managed_workspace': False,
        'cases': [], 'created_at': 10.0,
    }, 'seed_normal_ws')
    store.create(owner, 'runs', {
        'status': 'completed', 'package_ref': {'ontology_id': oid, 'release_id': 'rel_s'},
        'source': {'mode': 'none'}, 'workspace': 'workspace_demo-cmp-4b5b157d', 'managed_workspace': False,
        'comparison': {'id': 'cmp_old', 'arm': 'candidate'},
        'cases': [], 'created_at': 20.0,
    }, 'seed_temp_cmp_ws')

    base_zip = _pkg_zip(version='0.1.0', files={'objects/order.md': 'v1'})
    cand_zip = _pkg_zip(version='0.1.1-eval.1', files={'objects/order.md': 'v2'})
    _register_pkg_release(deps, 'rel_b', '0.1.0', base_zip, kind='release')
    _register_pkg_release(deps, 'rel_s', '0.1.1-eval.1', cand_zip,
                          kind='evaluation_snapshot', base_release_id='rel_b')

    # Create an adopted candidate directly
    cand = store.create(gate_owner(oid), 'candidates', {
        'ontology_id': oid, 'pattern_id': pat['pattern_id'],
        'base_release_id': 'rel_b', 'snapshot_release_id': 'rel_s',
        'declared_units': [{'path': 'objects/order.md', 'section': ''}],
        'status': 'adopted', 'creator': owner,
    }, 'cand_adopted_rg')

    seen_workspaces = []

    def fake_sync_fail_create(cmp_owner, req_body, token, refresh, grant=None, *, meta=None, custom_cases=None, repeat_count=None):
        seen_workspaces.append(req_body.config.workspace_id)
        rec = {
            'id': 'cmp_sync_fail', 'status': 'failed', 'ontology_id': oid,
            'meta': dict(meta or {}), 'runs': {},
            'error': {'code': 'workspace_missing', 'message': 'workspace missing'},
        }
        app.state.comparisons.on_finish(cmp_owner, rec)
        return rec

    monkeypatch.setattr(app.state.comparisons, 'create', fake_sync_fail_create)

    resp = client.post('/evaluation/api/release-gates', json={
        'request_id': 'rg_sync_fail_test',
        'ontology_id': oid,
        'base_release_id': 'rel_b',
        'snapshot_release_id': 'rel_s',
        'candidate_ids': [cand['id']],
    })
    assert resp.status_code == 201, resp.text
    body = resp.json()
    # Must pick persistent workspace_demo rather than ephemeral workspace_demo-cmp-4b5b157d
    assert seen_workspaces == ['workspace_demo']
    # Must NOT clobber the post-on_finish terminal state back to status='running'
    assert body['comparison_id'] == 'cmp_sync_fail'
    assert body['status'] == 'ready'
    assert body['verdict'] == 'need_confirm'


def test_judge_score_retries_transient_timeout_with_generous_timeout(tmp_path, monkeypatch):
    """Judge.score uses JUDGE_TIMEOUT_SECONDS (90s) and retries transient timeout/5xx before failing."""
    from evaluation import execution as exec_mod
    from evaluation.core import Config, Failure
    from evaluation.judge_settings import JudgeSettings
    from evaluation.store import Store

    monkeypatch.setattr(exec_mod, 'JUDGE_RETRY_BASE_SECONDS', 0.0)
    monkeypatch.setattr(exec_mod, 'JUDGE_RETRY_MAX_SECONDS', 0.0)

    store = Store(tmp_path)
    cfg = Config(
        data_dir=tmp_path, auth_url='https://example.com', hub_url='https://example.com',
        consumer_url='https://example.com', judge_url='https://judge.example.com/v1',
        judge_key='synthetic-judge-key', judge_model='synthetic-judge', judge_revision='rev1',
    )
    jset = JudgeSettings(cfg, store)

    calls = []

    class FakeHttp:
        def json(self, method, base, path, **kwargs):
            calls.append(kwargs.get('timeout'))
            if len(calls) == 1:
                raise Failure('dependency_timeout', 'timeout', 504, 'dependency')
            return {
                'model': 'synthetic-judge',
                'choices': [{'message': {'tool_calls': [{
                    'function': {
                        'name': 'submit_verdict',
                        'arguments': json.dumps({
                            'verdict': 'pass',
                            'reason': 'ok',
                            'answer_admission': {'status': 'answer', 'reason': 'answered'},
                        }),
                    }
                }]}}],
            }

    judge = exec_mod.Judge(jset, FakeHttp())
    res = judge.score('Q?', 'A', 'A', use_v2=True)
    assert res['verdict'] == 'pass'
    assert calls == [exec_mod.JUDGE_TIMEOUT_SECONDS, exec_mod.JUDGE_TIMEOUT_SECONDS]
    assert exec_mod.JUDGE_TIMEOUT_SECONDS >= 90
    store.db.close()


def test_case_trial_resume_preserves_evidence_and_auto_rejudges_judge_error(tmp_path, monkeypatch):
    """Auto-retry pass recovers residual judge_error trials and restores cached execution evidence + remote_settled."""
    import threading
    from evaluation import execution as exec_mod
    from evaluation.core import Failure
    from evaluation.store import Store

    monkeypatch.setattr(exec_mod, 'AUTO_REJUDGE_DELAY_SECONDS', 0.0)

    store = Store(tmp_path)
    owner = 'owner_demo'
    rid = store.create(owner, 'runs', {
        'status': 'running', 'purpose': 'gate', 'repeat_count': 3,
        'judge': {'model': 'synthetic-judge', 'revision': 'r1', 'rule_version': '3'},
        'judge_meta': {'source': 'default', 'rubric_digest': 'abc'},
        'cases': [{
            'case_id': 'c_demo', 'question': '请查询业务数据并返回结果', 'reference': '42',
            'status': 'executing',
        }],
    }, 'req_auto_rejudge')['id']

    # Pre-populate 3 trials: trials 0, 2 settled; trial 1 has cached answer & stored execution evidence but judge_error.
    for tr, st in ((0, 'settled'), (1, 'judge_error'), (2, 'settled')):
        store.put_trial(rid, 0, tr, {
            'case_id': 'c_demo', 'status': st, 'remote_id': f'rem-{tr}', 'remote_settled': True,
            'category': 'pass' if st == 'settled' else 'judge_error',
            'verdict': 'pass' if st == 'settled' else None,
            'judgement': {'verdict': 'pass', 'reason': 'ok'} if st == 'settled' else None,
            'duration_ms': 1234, 'tool_names': ['business_data_search'],
            'answer_digest': f'dig-{tr}', 'answer': '42',
        })
    ev_payload = {
        'trace_complete': True, 'query_successes': 1, 'query_failures': 0, 'omitted_receipts': 0,
        'receipts': [{'id': 'rcpt-1', 'tool': 'business_data_search', 'action': 'query',
                      'status': 'completed', 'input': '{}', 'output': '{"v":42}',
                      'truncated': False, 'query_confirmed': True}],
    }
    store.put_evidence(owner, rid, 0, {
        'calls': [], 'omitted': 0, 'execution': ev_payload,
        'trials': {'1': {'calls': [], 'omitted': 0, 'execution': ev_payload}},
    })

    seen_evidence = []

    class FakeJudge:
        def score(self, q, ref, ans, **kwargs):
            seen_evidence.append(kwargs.get('evidence'))
            return {
                'verdict': 'pass', 'reason': 'ok', 'source': 'judge',
                'answer_admission': {'status': 'answer', 'reason': 'ok'},
                'execution': {'status': 'supported', 'reason': 'verified', 'receipt_ids': ['rcpt-1']},
            }

    eng = exec_mod.Engine(store, None, None, None, None, FakeJudge())
    halt = threading.Event()
    eng._auto_retry_judge_errors(
        owner, rid, 'ws_demo', (owner, rid), 3, halt,
        lambda item: eng._case_trial(owner, rid, 'ws_demo', item[0], item[1], 3, halt),
        lambda item: False,
    )
    t1 = store.get_trial(rid, 0, 1)
    assert t1['status'] == 'settled'
    assert t1['verdict'] == 'pass'
    assert t1['remote_settled'] is True
    assert t1['duration_ms'] == 1234
    assert seen_evidence and seen_evidence[0]['receipts'][0]['id'] == 'rcpt-1'
    eng.close()
    store.db.close()


def test_pattern_summary_exposes_guideline_and_reviewed_lessons_only(tmp_path):
    """GET /patterns summary includes guideline and reviewed lessons (never draft/archived) for UI card sync."""
    from evaluation import lessons as lessons_mod, patterns as patterns_mod
    from evaluation.store import Store

    store = Store(tmp_path)
    oid = 'knowledge_package_demo'
    pat = patterns_mod.create_pattern(
        store, oid, 'owner_demo',
        name='A 类合成规则模式', scope='ontology/rule/demo.md', category='A',
        content={'guideline': '遵循通用业务规则边界，不针对单题硬编码'},
    )
    pid = pat['pattern_id']

    # Draft lesson must not appear in summary
    draft = lessons_mod.draft_lesson(store, oid, pid, 'cand_draft', 'rejected', summary='草稿经验')
    # Reviewed lesson must appear in summary
    reviewed = lessons_mod.draft_lesson(store, oid, pid, 'cand_rev', 'rejected', summary='已审核失败经验摘要')
    lessons_mod.review_lesson(store, reviewed['lesson_id'], 'owner_demo', action='review',
                              rule_lesson='规则修改须遵循分层原则')
    # Archived lesson must not appear in summary
    archived = lessons_mod.draft_lesson(store, oid, pid, 'cand_arch', 'rejected', summary='归档经验')
    lessons_mod.review_lesson(store, archived['lesson_id'], 'owner_demo', action='archive')

    summary = patterns_mod.pattern_summary(store, store.get_pattern(pid))
    assert summary['guideline'] == '遵循通用业务规则边界，不针对单题硬编码'
    assert [l['lesson_id'] for l in summary['lessons']] == [reviewed['lesson_id']]
    assert summary['lessons'][0]['rule_lesson'] == '规则修改须遵循分层原则'
    assert draft['lesson_id'] not in [l['lesson_id'] for l in summary['lessons']]
    assert archived['lesson_id'] not in [l['lesson_id'] for l in summary['lessons']]
    store.db.close()


def test_judge_score_typed_values_schema_and_malformed_values_recovery(tmp_path):
    """Judge uses typed array schema only when expect.values exists, and repairs malformed empty/DSML values."""
    from evaluation import execution as exec_mod
    from evaluation.core import Config
    from evaluation.judge_settings import JudgeSettings
    from evaluation.store import Store

    store = Store(tmp_path)
    cfg = Config(
        data_dir=tmp_path, auth_url='https://example.com', hub_url='https://example.com',
        consumer_url='https://example.com', judge_url='https://judge.example.com/v1',
        judge_key='synthetic-judge-key', judge_model='synthetic-judge', judge_revision='rev1',
    )
    jset = JudgeSettings(cfg, store)

    seen_schemas = []
    responses = [
        # 1. Case WITH expect.values -> typed array response normalized to dict
        {'choices': [{'message': {'tool_calls': [{'function': {
            'name': 'submit_verdict',
            'arguments': json.dumps({
                'verdict': 'pass', 'reason': 'ok',
                'answer_admission': {'status': 'answer', 'reason': 'answered'},
                'values': [{'label': '总分', 'value': 75}],
                'refused': False, 'unknown': False,
            }),
        }}]}}]},
        # 2. Case WITHOUT expect.values -> broken `"values": ,` repaired cleanly
        {'choices': [{'message': {'tool_calls': [{'function': {
            'name': 'submit_verdict',
            'arguments': '{"answer_admission":{"status":"answer","reason":"ok"},"reason":"ok","refused":false,"values": , "verdict":"pass"}',
        }}]}}]},
        # 3. Leaked DSML markup inside optional `values` -> repaired cleanly
        {'choices': [{'message': {'tool_calls': [{'function': {
            'name': 'submit_verdict',
            'arguments': '{"answer_admission":{"status":"answer","reason":"ok"},"reason":"ok","values": <｜DSML｜parameter name="x">["a"], "verdict":"pass"}',
        }}]}}]},
    ]

    class FakeHttp:
        def json(self, method, base, path, **kwargs):
            seen_schemas.append(kwargs['json']['tools'][0]['function']['parameters'])
            return responses.pop(0)

    judge = exec_mod.Judge(jset, FakeHttp())

    # 1. Typed array schema when expect.values is present
    res1 = judge.score('Q?', '75', '75', use_v2=True, case={'expect': {'values': [{'label': '总分', 'value': 75}]}})
    assert res1['verdict'] == 'pass'
    assert res1['values'] == {'总分': 75}
    assert seen_schemas[0]['properties']['values']['type'] == 'array'

    # 2. `values` omitted from schema when expect.values is absent, and empty `"values": ,` repaired
    res2 = judge.score('Q?', 'A', 'A', use_v2=True, case={'expect': {'refusal': False}})
    assert res2['verdict'] == 'pass'
    assert 'values' not in seen_schemas[1]['properties']

    # 3. DSML leak in `values` repaired without failing with judge_protocol
    res3 = judge.score('Q?', 'A', 'A', use_v2=True, case={})
    assert res3['verdict'] == 'pass'
    store.db.close()


def test_propose_patterns_filters_internal_runs_unknown_deleted_holdout_and_merges_existing(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    gate_sets.upsert_gate_set(store, oid, owner, name='GS', cases=[
        {'case_id': 'c_live00000001', 'question': 'Synthetic live Q1?', 'reference': 'R1', 'split': 'capability'},
        {'case_id': 'c_live00000002', 'question': 'Synthetic live Q2?', 'reference': 'R2', 'split': 'capability'},
        {'case_id': 'c_live00000003', 'question': 'Synthetic live Q3?', 'reference': 'R3', 'split': 'capability'},
        {'case_id': 'c_live00000004', 'question': 'Synthetic live Q4?', 'reference': 'R4', 'split': 'capability'},
        {'case_id': 'c_holdout00001', 'question': 'Synthetic holdout Q?', 'reference': 'RH', 'split': 'holdout'},
    ], stewards=[owner])

    # 1. Internal comparison arm runs (pattern/gate/aa/comparison) must NOT seed patterns
    cmp_run = store.create(owner, 'runs', {
        'purpose': 'gate',
        'comparison': {'id': 'cmp_demo', 'arm': 'candidate'},
        'package_ref': {'ontology_id': oid, 'release_id': 'rel_1', 'version': '0.1.1'},
        'cases': [{'case_id': 'c_live00000001', 'question': 'Synthetic live Q1?', 'reference': 'R1'}],
    })
    # 2. Normal explore run
    norm_run = store.create(owner, 'runs', {
        'purpose': 'explore',
        'package_ref': {'ontology_id': oid, 'release_id': 'rel_1', 'version': '0.1.1'},
        'cases': [
            {'case_id': 'c_live00000001', 'question': 'Synthetic live Q1?', 'reference': 'R1'},
            {'case_id': 'c_live00000002', 'question': 'Synthetic live Q2?', 'reference': 'R2'},
            {'case_id': 'c_live00000003', 'question': 'Synthetic live Q3?', 'reference': 'R3'},
            {'case_id': 'c_live00000004', 'question': 'Synthetic live Q4?', 'reference': 'R4'},
            {'case_id': 'c_holdout00001', 'question': 'Synthetic holdout Q?', 'reference': 'RH'},
        ],
    })

    # Seed noisy items: internal gate arm, unknown category, deleted case_id, holdout case_id,
    # plus valid items whose targets vary in order and backtick/（新建） decoration.
    store.replace_suggestion_items(cmp_run['id'], owner, oid, [
        {'item_id': 'it_cmp_1', 'category': 'A', 'case_ids': ['c_live00000001', 'c_live00000002'],
         'targets': ['`ontology/rule/r_cmp.md`'], 'evidence': 'gate noise', 'suggestion': 'noise'},
    ])
    store.replace_suggestion_items(norm_run['id'], owner, oid, [
        {'item_id': 'it_unk_1', 'category': 'unknown', 'case_ids': ['c_live00000001', 'c_live00000002'],
         'targets': [], 'evidence': 'low evidence', 'suggestion': 'none'},
        {'item_id': 'it_del_1', 'category': 'C', 'case_ids': ['c_deleted_ghost_1', 'c_deleted_ghost_2'],
         'targets': ['`ontology/object/obj_a.md`'], 'evidence': 'stale deleted', 'suggestion': 'stale'},
        {'item_id': 'it_hold_1', 'category': 'A', 'case_ids': ['c_holdout00001'],
         'targets': ['`ontology/rule/r_hold.md`'], 'evidence': 'holdout', 'suggestion': 'never'},
        {'item_id': 'it_valid_1', 'category': 'B', 'case_ids': ['c_live00000001', 'c_holdout00001', 'c_deleted_ghost_1'],
         'targets': ['`ontology/rule/rule_b.md`', '`ontology/rule/rule_a.md`（新建）'], 'evidence': 'ev1', 'suggestion': 's1'},
        {'item_id': 'it_valid_2', 'category': 'B', 'case_ids': ['c_live00000002'],
         'targets': ['ontology/rule/rule_a.md', '`ontology/rule/rule_b.md`'], 'evidence': 'ev2', 'suggestion': 's2'},
    ])

    first = client.post(f'/evaluation/api/patterns/propose?ontology_id={oid}').json()
    assert len(first['created']) == 1
    assert first['updated'] == []
    pat = first['created'][0]
    assert pat['category'] == 'B'
    assert pat['scope'] == 'ontology/rule/rule_a.md'
    assert pat['counts'] == {'training': 2, 'gate': 0, 'test': 0}
    pcs = {pc['case_id'] for pc in store.pattern_cases_of(pat['pattern_id'])}
    assert pcs == {'c_live00000001', 'c_live00000002'}

    # Second wave: 2 more cases for the SAME (B, rule_a.md) -> must merge into existing pattern
    # and re-split the combined 4 cases into 2/1/1 instead of staying stuck at training-only or creating a duplicate!
    norm_run_2 = store.create(owner, 'runs', {
        'purpose': 'explore',
        'package_ref': {'ontology_id': oid, 'release_id': 'rel_1', 'version': '0.1.1'},
        'cases': [],
    })
    store.replace_suggestion_items(norm_run_2['id'], owner, oid, [
        {'item_id': 'it_valid_3', 'category': 'B', 'case_ids': ['c_live00000003', 'c_live00000004'],
         'targets': ['`ontology/rule/rule_a.md`'], 'evidence': 'ev3', 'suggestion': 's3'},
    ])
    second = client.post(f'/evaluation/api/patterns/propose?ontology_id={oid}').json()
    assert second['created'] == []
    assert len(second['updated']) == 1
    merged = second['updated'][0]
    assert merged['pattern_id'] == pat['pattern_id']
    assert merged['counts'] == {'training': 2, 'gate': 1, 'test': 1}
    assert merged['insufficient_sample'] is False


def test_artifact_jobs_skips_suggestions_for_internal_comparison_arms(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    gate_run = store.create(owner, 'runs', {
        'status': 'completed',
        'purpose': 'gate',
        'comparison': {'id': 'cmp_gate_1', 'arm': 'baseline'},
        'package_ref': {'ontology_id': oid, 'release_id': 'rel_1', 'version': '0.1.1'},
        'cases': [{
            'case_id': 'c_000000000001', 'question': 'Q?', 'reference': 'R', 'answer': 'wrong',
            'status': 'settled', 'judgement': {'verdict': 'fail', 'reason': 'wrong'},
        }],
    })
    called = []
    orig_generate = app.state.jobs.suggestions.generate

    def _spy_generate(*a, **kw):
        called.append(True)
        return orig_generate(*a, **kw)

    app.state.jobs.suggestions.generate = _spy_generate
    try:
        app.state.jobs.generate(gate_run['id'], owner, 'tok', force=True, suggestions=True)
    finally:
        app.state.jobs.suggestions.generate = orig_generate

    assert called == []
    assert store.run_suggestion_items(gate_run['id']) == []


def test_bisection_subset_does_not_falsely_blame_need_confirm_innocent_candidate(environment):
    """When bisecting a 2-candidate regressed gate on a small (<30 cases) or F5-flagged gate set,
    only the subset with verdict=='reject' is blamed as culprit; an innocent subset returning
    verdict=='need_confirm' (inconclusive/F5 without regression) must remain unblamed."""
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    gate_sets.upsert_gate_set(store, oid, owner, name='GS', cases=[
        {'case_id': 'c_b10000000001', 'question': 'Synthetic Q1?', 'reference': 'R1', 'split': 'regression', 'critical': True},
    ], stewards=[owner])
    p_good = patterns.create_pattern(store, oid, owner, name='P Good', scope='objects/good.md', category='A')
    p_bad = patterns.create_pattern(store, oid, owner, name='P Bad', scope='objects/bad.md', category='A')
    patterns.transition_pattern(store, p_good['pattern_id'], owner, 'active')
    patterns.transition_pattern(store, p_bad['pattern_id'], owner, 'active')

    base_zip = _pkg_zip(version='0.1.0', files={'objects/good.md': 'g0', 'objects/bad.md': 'b0'})
    good_zip = _pkg_zip(version='0.1.1-eval.1', files={'objects/good.md': 'g1', 'objects/bad.md': 'b0'})
    bad_zip = _pkg_zip(version='0.1.1-eval.2', files={'objects/good.md': 'g0', 'objects/bad.md': 'b1'})
    merged_zip = _pkg_zip(version='0.1.1-eval.3', files={'objects/good.md': 'g1', 'objects/bad.md': 'b1'})
    _register_pkg_release(deps, 'rel_b0', '0.1.0', base_zip, kind='release')
    _register_pkg_release(deps, 'rel_good', '0.1.1-eval.1', good_zip, kind='evaluation_snapshot', base_release_id='rel_b0')
    _register_pkg_release(deps, 'rel_bad', '0.1.1-eval.2', bad_zip, kind='evaluation_snapshot', base_release_id='rel_b0')
    _register_pkg_release(deps, 'rel_merged', '0.1.1-eval.3', merged_zip, kind='evaluation_snapshot', base_release_id='rel_b0')

    c_good = client.post('/evaluation/api/candidates', json={
        'request_id': 'bs_c_good', 'ontology_id': oid, 'pattern_id': p_good['pattern_id'],
        'base_release_id': 'rel_b0', 'snapshot_release_id': 'rel_good',
        'declared_units': [{'path': 'objects/good.md'}],
    }).json()
    c_bad = client.post('/evaluation/api/candidates', json={
        'request_id': 'bs_c_bad', 'ontology_id': oid, 'pattern_id': p_bad['pattern_id'],
        'base_release_id': 'rel_b0', 'snapshot_release_id': 'rel_bad',
        'declared_units': [{'path': 'objects/bad.md'}],
    }).json()
    client.post(f"/evaluation/api/candidates/{c_good['candidate_id']}/decision",
                json={'request_id': 'd_good', 'decision': 'adopt', 'reason': 'ok'})
    client.post(f"/evaluation/api/candidates/{c_bad['candidate_id']}/decision",
                json={'request_id': 'd_bad', 'decision': 'adopt', 'reason': 'ok'})

    rg = client.post('/evaluation/api/release-gates', json={
        'request_id': 'rg_bs_small', 'ontology_id': oid, 'base_release_id': 'rel_b0',
        'snapshot_release_id': 'rel_merged', 'candidate_ids': [c_good['candidate_id'], c_bad['candidate_id']],
        'comparison_result': {'stage': 'p1', 'verdict': 'regressed', 'flags': ['F5']},
    }).json()
    assert rg['status'] == 'bisect_needed'
    s1, s2 = rg['bisect']['subsets'][0]['subset_id'], rg['bisect']['subsets'][1]['subset_id']

    # Simulate _on_comparison_finished for both subsets:
    # - s1 (good candidate) finishes with verdict='inconclusive' + F5 -> map_gate_decision == 'need_confirm' (NOT regressed!)
    # - s2 (bad candidate) finishes with verdict='regressed' -> map_gate_decision == 'reject' (culprit!)
    app.state.comparisons.on_finish(owner, {
        'id': 'cmp_sub_good', 'status': 'ready',
        'meta': {'release_gate_id': rg['release_gate_id'], 'subset_id': s1, 'ontology_id': oid},
        'result': {'stage': 'p1', 'verdict': 'inconclusive', 'flags': ['F5']},
    })
    app.state.comparisons.on_finish(owner, {
        'id': 'cmp_sub_bad', 'status': 'ready',
        'meta': {'release_gate_id': rg['release_gate_id'], 'subset_id': s2, 'ontology_id': oid},
        'result': {'stage': 'p1', 'verdict': 'regressed', 'flags': ['F5']},
    })

    final_rg = client.get(f"/evaluation/api/release-gates/{rg['release_gate_id']}").json()
    assert final_rg['status'] == 'failed'
    assert final_rg['located'] == [c_bad['candidate_id']]
    assert client.get(f"/evaluation/api/candidates/{c_good['candidate_id']}").json()['status'] == 'adopted'
    assert client.get(f"/evaluation/api/candidates/{c_bad['candidate_id']}").json()['status'] == 'returned'


def test_gate_set_holdout_use_and_graduation_preserve_eval_set_revisions_and_subset_failure_is_not_passed(environment):
    """record_holdout_use() & graduate_cases() must snapshot eval_set_revisions so queued bisection
    subsets never fail with revision_conflict; and a failed subset comparison must be recorded as
    status='failed'/verdict='invalid' (never passed=True)."""
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    gs = gate_sets.upsert_gate_set(store, oid, owner, name='GS', cases=[
        {'case_id': 'c_rev000000001', 'question': 'Synthetic R1?', 'reference': 'A1', 'split': 'regression', 'critical': True},
        {'case_id': 'c_rev000000002', 'question': 'Synthetic C1?', 'reference': 'A2', 'split': 'capability'},
        {'case_id': 'c_rev000000003', 'question': 'Synthetic H1?', 'reference': 'A3', 'split': 'holdout'},
    ], stewards=[owner])
    rev1 = gs['revision']
    assert store.get_eval_set_revision(gs['id'], rev1, gate_sets.gate_owner(oid)) is not None

    # record_holdout_use increments revision -> rev2 must also be recorded in eval_set_revisions!
    gate_sets.record_holdout_use(store, oid)
    gs2 = gate_sets.get_gate_set(store, oid)
    rev2 = gs2['revision']
    assert rev2 > rev1
    assert store.get_eval_set_revision(gs['id'], rev2, gate_sets.gate_owner(oid)) is not None

    # graduate_cases increments revision -> rev3 must also be recorded in eval_set_revisions!
    gate_sets.graduate_cases(store, oid, ['c_rev000000002'])
    gs3 = gate_sets.get_gate_set(store, oid)
    rev3 = gs3['revision']
    assert rev3 > rev2
    assert store.get_eval_set_revision(gs['id'], rev3, gate_sets.gate_owner(oid)) is not None

    # Failed subset comparison must record status='failed', verdict='invalid' (NOT completed/need_confirm)
    p1 = patterns.create_pattern(store, oid, owner, name='P1', scope='objects/p1.md', category='A')
    p2 = patterns.create_pattern(store, oid, owner, name='P2', scope='objects/p2.md', category='A')
    patterns.transition_pattern(store, p1['pattern_id'], owner, 'active')
    patterns.transition_pattern(store, p2['pattern_id'], owner, 'active')
    _register_pkg_release(deps, 'rel_rev_b', '0.1.0', _pkg_zip(version='0.1.0', files={'objects/p1.md': '0', 'objects/p2.md': '0'}), kind='release')
    _register_pkg_release(deps, 'rel_rev_1', '0.1.1-eval.1', _pkg_zip(version='0.1.1-eval.1', files={'objects/p1.md': '1', 'objects/p2.md': '0'}), kind='evaluation_snapshot', base_release_id='rel_rev_b')
    _register_pkg_release(deps, 'rel_rev_2', '0.1.1-eval.2', _pkg_zip(version='0.1.1-eval.2', files={'objects/p1.md': '0', 'objects/p2.md': '1'}), kind='evaluation_snapshot', base_release_id='rel_rev_b')
    _register_pkg_release(deps, 'rel_rev_m', '0.1.1-eval.3', _pkg_zip(version='0.1.1-eval.3', files={'objects/p1.md': '1', 'objects/p2.md': '1'}), kind='evaluation_snapshot', base_release_id='rel_rev_b')
    c1 = client.post('/evaluation/api/candidates', json={'request_id': 'rf_c1', 'ontology_id': oid, 'pattern_id': p1['pattern_id'], 'base_release_id': 'rel_rev_b', 'snapshot_release_id': 'rel_rev_1', 'declared_units': [{'path': 'objects/p1.md'}]}).json()
    c2 = client.post('/evaluation/api/candidates', json={'request_id': 'rf_c2', 'ontology_id': oid, 'pattern_id': p2['pattern_id'], 'base_release_id': 'rel_rev_b', 'snapshot_release_id': 'rel_rev_2', 'declared_units': [{'path': 'objects/p2.md'}]}).json()
    client.post(f"/evaluation/api/candidates/{c1['candidate_id']}/decision", json={'request_id': 'rf_d1', 'decision': 'adopt', 'reason': 'ok'})
    client.post(f"/evaluation/api/candidates/{c2['candidate_id']}/decision", json={'request_id': 'rf_d2', 'decision': 'adopt', 'reason': 'ok'})
    rg = client.post('/evaluation/api/release-gates', json={
        'request_id': 'rf_rg', 'ontology_id': oid, 'base_release_id': 'rel_rev_b',
        'snapshot_release_id': 'rel_rev_m', 'candidate_ids': [c1['candidate_id'], c2['candidate_id']],
        'comparison_result': {'stage': 'p1', 'verdict': 'regressed', 'flags': []},
    }).json()
    s1, s2 = rg['bisect']['subsets'][0]['subset_id'], rg['bisect']['subsets'][1]['subset_id']
    app.state.comparisons.on_finish(owner, {
        'id': 'cmp_rf_s1', 'status': 'ready',
        'meta': {'release_gate_id': rg['release_gate_id'], 'subset_id': s1, 'ontology_id': oid},
        'result': {'stage': 'p1', 'verdict': 'inconclusive', 'flags': ['F5']},
    })
    app.state.comparisons.on_finish(owner, {
        'id': 'cmp_rf_s2', 'status': 'failed',
        'meta': {'release_gate_id': rg['release_gate_id'], 'subset_id': s2, 'ontology_id': oid},
        'error': {'code': 'revision_conflict', 'message': 'err'},
    })
    done_rg = client.get(f"/evaluation/api/release-gates/{rg['release_gate_id']}").json()
    by_sub = {s['subset_id']: s for s in done_rg['bisect']['subsets']}
    assert by_sub[s2]['status'] == 'failed'
    assert by_sub[s2]['verdict'] == 'invalid'
    assert done_rg['status'] == 'failed'
    assert done_rg['located'] == []


def test_release_gate_populates_quality_evidence_fingerprint_from_comparison_runs(environment):
    """BUG-03: apply_comparison_result / finalize_release / post-hoc decide_release_gate must populate
    ks.quality-evidence/v1 fingerprint fields (eval_set_revision_digest, answer_profile_digest,
    judge_rubric_digest, consumer_build, data_source, trials) from the gate comparison's runs."""
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    gs = gate_sets.upsert_gate_set(store, oid, owner, name='GS', cases=[
        {'case_id': 'c_fp0000000001', 'question': 'Synthetic FP Q1?', 'reference': 'A1', 'split': 'regression'},
    ], stewards=[owner])
    rev_row = store.get_eval_set_revision(gs['id'], gs['revision'], gate_sets.gate_owner(oid))
    assert rev_row and rev_row['digest']

    base_raw = _pkg_zip(version='0.1.0', files={'objects/order.md': '# v0'})
    snap_raw = _pkg_zip(version='0.1.0-eval.1', files={'objects/order.md': '# v1'})
    formal_raw = _pkg_zip(version='0.1.1', files={'objects/order.md': '# v1'})
    _register_pkg_release(deps, 'rel_fp_b', '0.1.0', base_raw, kind='release')
    _register_pkg_release(deps, 'rel_fp_s', '0.1.0-eval.1', snap_raw, kind='evaluation_snapshot', base_release_id='rel_fp_b')
    _register_pkg_release(deps, 'rel_fp_f', '0.1.1', formal_raw, kind='release')

    posted = []
    orig_json = deps.json
    def capture_qe(method, base, path, **kwargs):
        if path.endswith('/quality-evidence') and method == 'POST':
            posted.append(kwargs['json'])
            return {'evidence_revision': len(posted), 'decision': kwargs['json']['gate']['decision']}
        return orig_json(method, base, path, **kwargs)
    deps.json = capture_qe

    pat = patterns.create_pattern(store, oid, owner, name='FP Pat', scope='objects/order.md', category='A')
    patterns.transition_pattern(store, pat['pattern_id'], owner, 'active')
    cand = client.post('/evaluation/api/candidates', json={
        'request_id': 'fp_c1', 'ontology_id': oid, 'pattern_id': pat['pattern_id'],
        'base_release_id': 'rel_fp_b', 'snapshot_release_id': 'rel_fp_s',
        'declared_units': [{'path': 'objects/order.md'}],
    }).json()
    client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/decision", json={
        'request_id': 'fp_d1', 'decision': 'adopt', 'reason': 'ok',
    })

    # Seed candidate run + comparison carrying full runtime & rubric fingerprints
    cand_run = store.create(owner, 'runs', {
        'status': 'completed', 'purpose': 'gate', 'repeat_count': 3,
        'eval_set_id': gs['id'], 'case_revision': gs['revision'],
        'source': {'mode': 'none'},
        'fingerprint': {
            'eval_set_id': gs['id'],
            'eval_set_revision': gs['revision'],
            'model_profile_digest': 'a' * 64,
            'rubric_digest': '6166eafb9dc0',
            'repeat_count': 3,
            'consumer_runtime': {'build_revision': 'sha256:' + 'b' * 64, 'evaluation_isolation': 1},
        },
        'cases': [],
    }, 'run_fp_cand')
    cmp_rec = store.create(owner, 'comparisons', {
        'status': 'ready', 'purpose': 'gate', 'runs': {'candidate': cand_run['id']},
        'result': {'stage': 'p1', 'verdict': 'non_inferior', 'flags': [], 'delta': 0.05, 'ci95': [0.01, 0.09], 'valid_cases': 35},
    }, 'cmp_fp_1')

    rg = client.post('/evaluation/api/release-gates', json={
        'request_id': 'fp_rg_1', 'ontology_id': oid,
        'base_release_id': 'rel_fp_b', 'snapshot_release_id': 'rel_fp_s',
        'candidate_ids': [cand['candidate_id']],
        'comparison_id': cmp_rec['id'],
    }).json()
    gid = rg['release_gate_id']
    assert rg['verdict'] == 'pass' and rg['status'] == 'ready'

    rel = client.post(f'/evaluation/api/release-gates/{gid}/release', json={
        'request_id': 'fp_rel_1', 'release_id': 'rel_fp_f',
    })
    assert rel.status_code == 200, rel.text
    assert len(posted) == 1
    fp = posted[0]['fingerprint']
    assert fp['eval_set_revision_digest'] == f"sha256:{rev_row['digest']}"
    assert fp['answer_profile_digest'] == 'sha256:' + 'a' * 64
    assert fp['judge_rubric_digest'] == '6166eafb9dc0'
    assert fp['consumer_build'] == 'sha256:' + 'b' * 64
    assert fp['data_source'] == 'none'
    assert fp['trials'] == 3

    # Post-hoc decision must also preserve the full fingerprint on the revised evidence payload
    post_dec = client.post(f'/evaluation/api/release-gates/{gid}/decision', json={
        'request_id': 'fp_post_1', 'decision': 'override', 'reason': 'post-hoc audit',
    })
    assert post_dec.status_code == 200, post_dec.text
    assert len(posted) == 2
    assert posted[1]['fingerprint'] == fp


def test_aggregate_trials_clears_stale_answer_admission_and_comparison_arm_suggestions_copy(environment):
    """BUG-04: _aggregate_trials must clear stale top-level answer_admission when valid trials exist,
    so suggestions.failed_cases() never skips a stable_fail case; and skipped comparison arms must not
    misleadingly report '没有失败用例' in suggestions.md."""
    from evaluation import artifact_jobs, suggestions as sug_mod

    # 1. Stale top-level answer_admission cleared when valid failing trial settles
    case = {
        'question': 'Synthetic Q?', 'reference': 'Expected answer', 'status': 'executing',
        'answer_admission': {'status': 'clarify', 'reason': 'stale admission from earlier trial'},
    }
    trials = [
        {'status': 'settled', 'category': 'fail', 'verdict': 'fail',
         'judgement': {'verdict': 'fail', 'reason': 'wrong conclusion'}, 'answer': 'bad answer'},
        {'status': 'manual', 'category': 'manual', 'verdict': None, 'judgement': None, 'answer': 'manual'},
        {'status': 'manual', 'category': 'clarify', 'verdict': None, 'judgement': None, 'answer': 'clarify'},
    ]
    execution._aggregate_trials(case, trials, repeat_count=3)
    assert case.get('stability') == 'stable_fail'
    assert 'answer_admission' not in case
    found = sug_mod.failed_cases({'cases': [case]})
    assert len(found) == 1 and found[0][0] == 1 and found[0][2] == 'fail'

    # 2. Comparison arm with failing cases writes clear skip explanation instead of "没有失败用例"
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    run = store.create(owner, 'runs', {
        'status': 'completed', 'run_type': 'data', 'origin': 'evaluation', 'purpose': 'gate',
        'comparison': {'id': 'cmp_copy_test', 'arm': 'baseline'},
        'base_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'rel_1', 'version': '0.1.1'},
        'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'rel_1', 'version': '0.1.1'},
        'cases': [
            {'case_id': 'c_1', 'question': 'Q1', 'reference': 'R1', 'answer': 'A1', 'status': 'settled',
             'category': 'pass', 'judgement': {'verdict': 'pass', 'reason': 'ok'}},
            {'case_id': 'c_2', 'question': 'Q2', 'reference': 'R2', 'answer': 'A2', 'status': 'settled',
             'category': 'fail', 'judgement': {'verdict': 'fail', 'reason': 'bad'}},
        ],
    })
    jobs = artifact_jobs.ArtifactJobs(store, suggestions=None, notifier=lambda *a, **kw: None)
    jobs.generate(run['id'], owner, token='tok')
    _, sug_text = store.artifact(owner, run['id'], 'suggestions.md')
    assert sug_text is not None
    assert '没有失败、部分正确或异常的用例' not in sug_text
    assert '失败 1 条' in sug_text
    assert '对比评测/门禁/模式验证或标定子轮次' in sug_text


def test_decide_candidate_does_not_block_on_slow_llm_lesson_drafting(environment, monkeypatch):
    """BUG-05: POST /candidates/{cid}/decision must persist decision + fallback draft lesson immediately
    without blocking on slow LLM lesson drafting, then asynchronously enrich the draft lesson."""
    import threading
    import time as _time
    from evaluation import lessons as lessons_mod

    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    _register_pkg_release(deps, 'rel_async_b', '0.1.0', _pkg_zip(version='0.1.0', files={'objects/order.md': 'v0'}), kind='release')
    _register_pkg_release(deps, 'rel_async_s', '0.1.0-eval.1', _pkg_zip(version='0.1.0-eval.1', files={'objects/order.md': 'v1'}), kind='evaluation_snapshot', base_release_id='rel_async_b')
    pat = patterns.create_pattern(store, oid, owner, name='Async Pat', scope='objects/order.md', category='A')
    patterns.transition_pattern(store, pat['pattern_id'], owner, 'active')
    cand = client.post('/evaluation/api/candidates', json={
        'request_id': 'async_c1', 'ontology_id': oid, 'pattern_id': pat['pattern_id'],
        'base_release_id': 'rel_async_b', 'snapshot_release_id': 'rel_async_s',
        'declared_units': [{'path': 'objects/order.md'}],
    }).json()

    gate_ev = threading.Event()
    done_ev = threading.Event()
    def slow_draft(*args, **kwargs):
        gate_ev.wait(timeout=5.0)
        done_ev.set()
        return {'summary': 'LLM 泛化摘要', 'rule_lesson': 'LLM 规则经验', 'boundary': 'LLM 适用边界'}

    monkeypatch.setattr(lessons_mod, 'draft_with_judge', slow_draft)
    t0 = _time.monotonic()
    resp = client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/decision", json={
        'request_id': 'async_dec_1', 'decision': 'adopt', 'reason': '快速采纳',
    })
    elapsed = _time.monotonic() - t0
    assert resp.status_code == 200, resp.text
    assert elapsed < 2.0, f'decide_candidate blocked for {elapsed:.2f}s waiting on LLM'
    body = resp.json()
    assert body['status'] == 'adopted' and body['lesson_id']
    # Fallback lesson is immediately persisted
    ls_before = store.get_lesson(body['lesson_id'])
    assert ls_before is not None and ls_before['status'] == 'draft' and ls_before['summary'] == '快速采纳'

    # Release the background LLM worker and verify asynchronous enrichment updates the draft lesson
    gate_ev.set()
    assert done_ev.wait(timeout=3.0)
    for _ in range(30):
        ls_after = store.get_lesson(body['lesson_id'])
        if ls_after and ls_after.get('summary') == 'LLM 泛化摘要':
            break
        _time.sleep(0.05)
    assert ls_after['summary'] == 'LLM 泛化摘要'
    assert ls_after['rule_lesson'] == 'LLM 规则经验'
    assert ls_after['boundary'] == 'LLM 适用边界'


def test_public_views_include_package_name_versions_and_pattern_name(environment):
    """Comparisons, candidates and release gates expose human-readable package name, pattern name,
    baseline/candidate versions and formal_release_version for frontend display."""
    client, app, deps, cfg = environment
    store = app.state.store
    owner = client.get('/evaluation/api/session').json()['subject']
    oid = 'knowledge_package_demo'

    # 1. Comparison enriches package_name + baseline/candidate versions from linked runs
    b_run = store.create(owner, 'runs', {
        'status': 'completed',
        'package_ref': {'ontology_id': oid, 'release_id': 'rel_v1', 'name': '演示知识包', 'version': '0.1.1'},
        'cases': [],
    }, 'run_ui_b')
    c_run = store.create(owner, 'runs', {
        'status': 'completed',
        'package_ref': {'ontology_id': oid, 'release_id': 'rel_v2', 'name': '演示知识包', 'version': '0.1.2'},
        'cases': [],
    }, 'run_ui_c')
    cmp_rec = store.create(owner, 'comparisons', {
        'status': 'ready', 'ontology_id': oid, 'purpose': 'gate',
        'baseline': {'ontology_id': oid, 'release_id': 'rel_v1'},
        'candidate': {'ontology_id': oid, 'release_id': 'rel_v2'},
        'runs': {'baseline': b_run['id'], 'candidate': c_run['id']},
        'result': {'stage': 'p1', 'verdict': 'non_inferior', 'flags': [], 'counts': {'stable_pass': 2}},
    }, 'cmp_ui_1')
    detail = client.get(f"/evaluation/api/comparisons/{cmp_rec['id']}").json()
    assert detail['package_name'] == '演示知识包'
    assert detail['baseline']['version'] == '0.1.1'
    assert detail['candidate']['version'] == '0.1.2'
    listed = client.get('/evaluation/api/comparisons').json()['items']
    matched_cmp = next(x for x in listed if x['id'] == cmp_rec['id'])
    assert matched_cmp['package_name'] == '演示知识包'
    assert matched_cmp['baseline']['version'] == '0.1.1'

    # 2. Candidates list exposes pattern_name and release gates expose formal_release_version
    _register_pkg_release(deps, 'rel_ui_b', '0.1.1', _pkg_zip(version='0.1.1', files={'objects/order.md': 'v1'}), kind='release')
    _register_pkg_release(deps, 'rel_ui_s', '0.1.1-eval.1', _pkg_zip(version='0.1.1-eval.1', files={'objects/order.md': 'v2'}), kind='evaluation_snapshot', base_release_id='rel_ui_b')
    _register_pkg_release(deps, 'rel_ui_f', '0.1.2', _pkg_zip(version='0.1.2', files={'objects/order.md': 'v2'}), kind='release')
    orig_json = deps.json

    def _fake_json(method, base, path, **kw):
        if path.endswith('/quality-evidence'):
            return {'evidence_revision': 1}
        return orig_json(method, base, path, **kw)

    deps.json = _fake_json

    pat = patterns.create_pattern(store, oid, owner, name='撤回状态规则缺失', scope='objects/order.md', category='A')
    patterns.transition_pattern(store, pat['pattern_id'], owner, 'active')
    cand = client.post('/evaluation/api/candidates', json={
        'request_id': 'ui_c1', 'ontology_id': oid, 'pattern_id': pat['pattern_id'],
        'base_release_id': 'rel_ui_b', 'snapshot_release_id': 'rel_ui_s',
        'declared_units': [{'path': 'objects/order.md'}],
    }).json()
    cand_items = client.get(f'/evaluation/api/candidates?ontology_id={oid}').json()['items']
    matched_cand = next(x for x in cand_items if x['candidate_id'] == cand['candidate_id'])
    assert matched_cand['pattern_name'] == '撤回状态规则缺失'

    client.post(f"/evaluation/api/candidates/{cand['candidate_id']}/decision", json={
        'request_id': 'ui_d1', 'decision': 'adopt', 'reason': 'ok',
    })
    rg = client.post('/evaluation/api/release-gates', json={
        'request_id': 'ui_rg_1', 'ontology_id': oid,
        'base_release_id': 'rel_ui_b', 'snapshot_release_id': 'rel_ui_s',
        'candidate_ids': [cand['candidate_id']],
        'comparison_result': {'stage': 'p1', 'verdict': 'non_inferior', 'flags': []},
    }).json()
    rel = client.post(f"/evaluation/api/release-gates/{rg['release_gate_id']}/release", json={
        'request_id': 'ui_rel_1', 'release_id': 'rel_ui_f',
    }).json()
    assert rel['formal_release_version'] == '0.1.2'


def test_bug06_k3_clarify_only_valid_trial_scores_fail_and_never_renders_error():
    """BUG-06: When K>1 trials settle as manual + manual + clarify (only valid trial is clarify,
    no LLM judgement), scoring.failure_class() must keep category='clarify' (strict_score=67, not 100),
    artifacts.outcome() must return ('fail', ...) instead of 'error', and suggestions.failed_cases()
    must include the failed case."""
    from evaluation import suggestions as sug_mod

    c_pass1 = {
        'case_id': 'c_1', 'question': '普通申请期限？', 'reference': '4个工作日', 'answer': '4个工作日',
        'status': 'settled', 'category': 'pass', 'stability': 'stable_pass', 'trial_count': 3, 'valid_trials': 3,
        'pass_count': 3, 'judgement': {'verdict': 'pass', 'reason': '一致'},
    }
    c_pass2 = {
        'case_id': 'c_2', 'question': '加急申请期限？', 'reference': '2个工作日', 'answer': '2个工作日',
        'status': 'settled', 'category': 'pass', 'stability': 'stable_pass', 'trial_count': 3, 'valid_trials': 3,
        'pass_count': 3, 'judgement': {'verdict': 'pass', 'reason': '一致'},
    }
    c_clarify = {
        'case_id': 'c_3', 'question': '撤回的申请还需要继续办理吗？', 'reference': '应停止办理',
        'status': 'executing', 'allow_clarification': False,
        'answer_admission': {'status': 'unnecessary_clarification', 'reason': 'stale'},
    }
    trials = [
        {'status': 'manual', 'category': 'manual', 'verdict': None, 'judgement': None, 'answer': 'manual 1'},
        {'status': 'manual', 'category': 'manual', 'verdict': None, 'judgement': None, 'answer': 'manual 2'},
        {'status': 'manual', 'category': 'clarify', 'verdict': None, 'judgement': None, 'answer': '请补充更多信息'},
    ]
    execution._aggregate_trials(c_clarify, trials, repeat_count=3)
    assert c_clarify.get('status') == 'settled'
    assert c_clarify.get('category') == 'clarify'
    assert c_clarify.get('stability') == 'stable_fail'
    assert c_clarify.get('valid_trials') == 1
    assert 'answer_admission' not in c_clarify
    assert 'judgement' not in c_clarify

    # 1. scoring.failure_class() and summarize() keep clarify as a strict failure (67, NOT 100!)
    assert scoring.failure_class(c_clarify) == ('clarify', False)
    run = {'id': 'run_bug06', 'status': 'completed', 'cases': [c_pass1, c_pass2, c_clarify]}
    summary = scoring.summarize(run)
    assert summary['pass'] == 2 and summary['fail'] == 1 and summary['error'] == 0 and summary['manual'] == 0
    assert summary['valid'] == 3
    assert summary['strict_score'] == 67
    assert summary['categories'].get('clarify') == 1
    assert summary['categories'].get('manual', 0) == 0
    assert summary['result_status'] == 'complete'

    # 2. artifacts.outcome() and render_report() report fail (❌), never error (🛑)
    verdict, reason = artifacts.outcome(c_clarify)
    assert verdict == 'fail'
    assert '追问' in reason or '失败' in reason
    report_md = artifacts.render_report(run, 'eval-20261223-140000-bug06a', 1766470000.0)
    assert '### 3. ❌ fail' in report_md
    assert '### 3. 🛑 error' not in report_md
    assert '通过 2 / 部分 0 / 失败 1 / 异常 0' in report_md

    # 3. suggestions.failed_cases() includes the settled clarify failure
    failed = sug_mod.failed_cases(run)
    assert len(failed) == 1 and failed[0][0] == 3 and failed[0][2] == 'fail'

    # 4. When allow_clarification=True, settled clarify counts as pass across scoring, detail_counts, and outcome
    c_allowed = dict(c_clarify, allow_clarification=True)
    assert scoring.failure_class(c_allowed) == ('pass', False)
    assert artifacts.outcome(c_allowed)[0] == 'pass'
    assert scoring.detail_counts({'cases': [c_allowed]})['pass'] == 1









