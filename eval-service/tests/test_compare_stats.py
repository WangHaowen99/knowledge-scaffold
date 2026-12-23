"""Tests for Stage 1 statistical comparison verdicts (E-17), comparability (E-13/E-18), config mode (E-06) and simulator."""
import subprocess
import sys

from evaluation import comparisons
from test_evaluation import environment, preparation, wait


def _mk_case(idx, passed, *, case_id=None, critical=False, category=None, tool_calls=2, duration_ms=1000):
    cid = case_id or f'c_{idx:012x}'
    verdict = 'pass' if passed else 'fail'
    c = {
        'id': str(idx),
        'case_id': cid,
        'question': f'Synthetic question {idx}',
        'reference': '2',
        'status': 'settled',
        'valid_trials': 3,
        'pass_count': 3 if passed else 0,
        'judgement': {'verdict': verdict, 'reason': 'ok'},
        'category': category or verdict,
        'tool_calls': tool_calls,
        'duration_ms': duration_ms,
    }
    if critical:
        c['critical'] = True
    return c


def _mk_run(rid, cases, *, consumer_rev='sha256:aaa', isolation=1, mode='dataset', judge_rev='j1'):
    return {
        'id': rid,
        'status': 'completed',
        'case_revision': 1,
        'eval_set_id': 'es1',
        'model': {'id': 'global:m1', 'profile_digest': 'pd1'},
        'judge': {'model': 'judge-1', 'revision': judge_rev},
        'judge_meta': {'rubric_digest': 'r1', 'source': 'default'},
        'source': {'id': 'ds1', 'mode': mode},
        'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': rid},
        'fingerprint': {
            'consumer_runtime': {
                'build_revision': consumer_rev,
                'evaluation_isolation': isolation,
                'passive_reflection_enabled': False,
            },
        },
        'cases': cases,
    }


def test_p1_non_inferior_with_35_cases_and_fixed_wording():
    base = _mk_run('b1', [_mk_case(i, i < 30) for i in range(35)])
    cand = _mk_run('c1', [_mk_case(i, i < 31) for i in range(35)])
    res = comparisons.compute_p1({'baseline': base, 'candidate': cand}, comparison_id='cmp_non_inf', delta=0.05)
    assert res['stage'] == 'p1'
    assert res['verdict'] == 'non_inferior'
    assert res['ci_low'] >= -0.05
    assert '置信度为 95%' in res['note']
    assert res['flags'] == []


def test_p1_regressed_when_ci_upper_below_zero():
    base = _mk_run('b2', [_mk_case(i, True) for i in range(40)])
    cand = _mk_run('c2', [_mk_case(i, i >= 12) for i in range(40)])
    res = comparisons.compute_p1({'baseline': base, 'candidate': cand}, comparison_id='cmp_reg', delta=0.05)
    assert res['verdict'] == 'regressed'
    assert res['ci_high'] < 0


def test_p1_small_sample_under_30_skips_ci():
    base = _mk_run('b3', [_mk_case(i, True) for i in range(15)])
    cand = _mk_run('c3', [_mk_case(i, True) for i in range(15)])
    res = comparisons.compute_p1({'baseline': base, 'candidate': cand}, comparison_id='cmp_small', delta=0.05)
    assert res['verdict'] == 'inconclusive'
    assert res['ci_low'] is None and res['ci_high'] is None


def test_p1_critical_case_first_phase_flags_f1_and_incomparable_consumer_version():
    # First phase critical failure (<30 historical trials) -> critical_need_confirm + F1 (not hard reject yet)
    base = _mk_run('b4', [_mk_case(i, True, critical=(i == 0)) for i in range(35)])
    cand = _mk_run('c4', [_mk_case(i, i != 0, critical=(i == 0)) for i in range(35)])
    res = comparisons.compute_p1({'baseline': base, 'candidate': cand}, comparison_id='cmp_crit', delta=0.05)
    assert 'F1' in res['flags']
    assert res['critical_need_confirm'] == [f'c_{0:012x}']

    # Different consumer build_revision -> incomparable
    cand_diff_rt = _mk_run('c5', [_mk_case(i, True) for i in range(35)], consumer_rev='sha256:bbb')
    res_inc = comparisons.compute_p1({'baseline': base, 'candidate': cand_diff_rt}, comparison_id='cmp_inc')
    assert res_inc['verdict'] == 'incomparable'
    assert 'consumer_version' in res_inc['comparable']['reasons']

    # Unconfirmed isolation & sequential -> F3
    cand_no_iso = _mk_run('c6', [_mk_case(i, True) for i in range(35)], isolation=0)
    res_f3 = comparisons.compute_p1({'baseline': base, 'candidate': cand_no_iso}, comparison_id='cmp_f3', interleaved=False)
    assert 'F3' in res_f3['flags']
    assert 'sequential_execution' in res_f3['flag_details']['F3']
    assert 'evaluation_isolation_unconfirmed' in res_f3['flag_details']['F3']


def test_case_id_alignment_survives_deleted_case():
    c0, c1, c2 = _mk_case(0, True), _mk_case(1, False), _mk_case(2, True)
    base = _mk_run('ba', [c0, c1, c2])
    # Delete middle case c1 in candidate; c0 and c2 must still align by case_id
    cand = _mk_run('ca', [_mk_case(0, True), _mk_case(2, False)])
    res = comparisons.compute_p1({'baseline': base, 'candidate': cand}, comparison_id='cmp_align')
    assert res['valid_cases'] == 2
    assert res['counts']['stable_pass'] == 1
    assert res['counts']['regressed'] == 1


def test_comparison_config_mode_without_source_run_id(environment):
    client, app, deps, cfg = environment
    es = client.post('/evaluation/api/eval-sets', json={
        'name': 'Config mode set',
        'cases': [{'question': 'q1', 'reference': '2'}],
    }).json()
    prep = preparation(client)
    ws_id = prep['workspace_binding']['id']
    created = client.post('/evaluation/api/comparisons', json={
        'request_id': 'cmp_cfg_1',
        'baseline': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo'},
        'candidate': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_cand'},
        'config': {'eval_set_id': es['id'], 'workspace_id': ws_id, 'concurrency': 2},
    })
    assert created.status_code == 202, created.text
    cid = created.json()['id']
    # Optional ontology_id listing works
    listed = client.get('/evaluation/api/comparisons').json()
    assert any(item['id'] == cid for item in listed['items'])


def test_simulate_gate_script_runs():
    out = subprocess.check_output(  # NOSONAR(S4721) fixed interpreter and repo tool script, no shell
        [sys.executable, 'eval-service/tools/simulate_gate.py', '--cases', '40', '--runs', '40', '--seed', '7'],
        cwd='/data/zrb/knowledge-scaffold',
        text=True,
    )
    import json
    data = json.loads(out)
    assert 0.0 <= data['auto_pass_rate'] <= 1.0
    assert 0.0 <= data['false_reject_rate'] <= 1.0
