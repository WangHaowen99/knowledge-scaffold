"""Tests for A/A calibration & case_stats (E-15) and Judge calibration & 40-case anchor set (E-16)."""
from evaluation import calibration
from test_evaluation import environment


def test_wilson_lower_and_aa_consecutive_nonzero_pauses_gate(environment):
    client, app, deps, cfg = environment
    store = app.state.store
    assert calibration.wilson_lower(95, 100) < 0.95
    assert calibration.wilson_lower(100, 100) > 0.96

    def mk(rid, pass_count):
        return {
            'id': rid,
            'eval_set_id': 'es1',
            'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo'},
            'model': {'id': 'global:m1', 'profile_digest': 'p1'},
            'judge': {'model': 'j1', 'revision': 'jr1'},
            'judge_meta': {'rubric_digest': 'rub1'},
            'fingerprint': {'consumer_runtime': {'build_revision': 'sha256:aaa'}},
            'cases': [
                {'case_id': f'c_{i:012x}', 'valid_trials': 3, 'pass_count': pass_count, 'judgement': {'verdict': 'pass' if pass_count else 'fail'}}
                for i in range(40)
            ],
        }

    # Record baseline stats
    base = mk('b1', 3)
    assert calibration.record_baseline_stats(store, base) == 40
    stats = store.list_case_stats('knowledge_package_demo', 'es1')
    assert len(stats) == 40 and stats[0]['passes'] == 3 and stats[0]['trials'] == 3

    # First A/A with non-zero CI -> not paused yet
    aa1 = calibration.compute_aa(store, {'id': 'aa_1', 'ontology_id': 'knowledge_package_demo'}, mk('a1', 0), mk('a2', 3))
    assert aa1['ci_excludes_zero'] is True
    assert aa1['gate_paused'] is False

    # Second consecutive A/A with non-zero CI -> pauses gate!
    aa2 = calibration.compute_aa(store, {'id': 'aa_2', 'ontology_id': 'knowledge_package_demo'}, mk('a3', 0), mk('a4', 3))
    assert aa2['ci_excludes_zero'] is True
    assert aa2['gate_paused'] is True
    assert calibration.latest_aa(store, 'knowledge_package_demo')['gate_paused'] is True

    # Normal A/A covering 0 -> clears aa-gate-paused via store.delete_setting and is idempotent by comparison_id!
    aa3 = calibration.compute_aa(store, {'id': 'aa_3', 'ontology_id': 'knowledge_package_demo'}, mk('a5', 3), mk('a6', 3))
    assert aa3['ci_excludes_zero'] is False
    assert aa3['gate_paused'] is False
    assert aa3['ci_low'] == 0.0 and aa3['ci_high'] == 0.0
    assert calibration.latest_aa(store, 'knowledge_package_demo')['gate_paused'] is False
    aa3_dup = calibration.compute_aa(store, {'id': 'aa_3', 'ontology_id': 'knowledge_package_demo'}, mk('a5', 3), mk('a6', 3))
    assert aa3_dup['id'] == aa3['id']


def test_judge_calibration_and_anchor_drift_detection(environment):
    client, app, deps, cfg = environment
    deps.roles['synthetic-user-a'] = 'admin'
    # Save calibration set (admin)
    items = [
        {'case_id': f'c_{i:012x}', 'question': f'q{i}', 'reference': '2', 'answer': '2', 'human_verdict': 'pass', 'split': 'test'}
        for i in range(10)
    ]
    assert client.put('/evaluation/api/judge-calibration/set', json={'name': 'Cal v1', 'items': items}).status_code == 200
    cal = client.post('/evaluation/api/judge-calibration/run?split=test')
    assert cal.status_code == 200, cal.text
    cal_data = cal.json()
    assert cal_data['agreement'] == 1.0
    assert cal_data['tnr'] == 1.0

    # Save anchor set (20 items) and run check -> agreement 1.0, not drifted
    anchor_items = [
        {'case_id': f'a_{i:012x}', 'question': f'aq{i}', 'reference': '2', 'answer': '2', 'human_verdict': 'pass', 'split': 'test'}
        for i in range(20)
    ]
    assert client.put('/evaluation/api/judge-anchor/set', json={'name': 'Anchor 40', 'items': anchor_items}).status_code == 200
    a1 = client.post('/evaluation/api/judge-anchor/check').json()
    assert a1['agreement'] == 1.0 and a1['drifted'] is False

    # Simulate judge model flipping verdicts on all anchor items -> drifted == True!
    orig = deps.json
    def flip_judge(method, base, path, **kwargs):
        if path == '/chat/completions':
            return {'choices': [{'message': {'tool_calls': [{'function': {
                'name': 'submit_verdict',
                'arguments': '{"verdict":"fail","reason":"drifted","answer_admission":{"status":"answer","reason":"ok"}}',
            }}]}}]}
        return orig(method, base, path, **kwargs)
    deps.json = flip_judge
    a2 = client.post('/evaluation/api/judge-anchor/check').json()
    assert a2['drifted'] is True
    assert a2['flips'] == 20
    health = client.get('/evaluation/api/judge-calibration').json()
    assert health['anchor_drifted'] is True
