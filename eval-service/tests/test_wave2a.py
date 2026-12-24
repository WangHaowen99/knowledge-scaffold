"""Integration tests for E-08 (case_id/revisions), E-09 (K trials), E-11 (rejudge/default), E-13 (fingerprint/profile_digest)."""
from test_evaluation import environment, preparation, wait


def test_eval_set_case_ids_revisions_and_split_rejected(environment):
    client, app, deps, cfg = environment
    # Reject split on create
    bad = client.post('/evaluation/api/eval-sets', json={
        'name': 'Bad set', 'cases': [{'question': 'q1', 'split': 'holdout'}],
    })
    assert bad.status_code == 422 and bad.json()['code'] == 'split_forbidden'

    created = client.post('/evaluation/api/eval-sets', json={
        'name': 'Set v1',
        'cases': [
            {'question': 'q1', 'reference': '10', 'tags': {'objects': ['order']}, 'critical': True,
             'expect': {'values': [{'label': '营收', 'value': 10}]}},
            {'question': 'q2', 'reference': '20', 'allow_clarification': True},
        ],
    })
    assert created.status_code == 200, created.text
    sid = created.json()['id']
    full = client.get(f'/evaluation/api/eval-sets/{sid}').json()
    c1, c2 = full['cases']
    assert c1['case_id'].startswith('c_') and len(c1['case_id']) == 14
    assert c1['case_rev'] == 1
    assert c1['critical'] is True
    assert c2['allow_clarification'] is True

    # Rename set without editing cases -> content_digest and case_rev unchanged
    upd1 = client.put(f'/evaluation/api/eval-sets/{sid}', json={
        'name': 'Set v1 renamed', 'revision': full['revision'], 'cases': full['cases'],
    })
    assert upd1.status_code == 200
    full2 = client.get(f'/evaluation/api/eval-sets/{sid}').json()
    assert full2['cases'][0]['case_rev'] == 1
    assert full2['cases'][0]['content_digest'] == c1['content_digest']

    # Edit q1 reference -> case_rev bumps to 2, revisions table has 1, 2, 3
    edited = list(full2['cases'])
    edited[0] = dict(edited[0], reference='15')
    upd2 = client.put(f'/evaluation/api/eval-sets/{sid}', json={
        'name': 'Set v1 renamed', 'revision': full2['revision'], 'cases': edited,
    })
    assert upd2.status_code == 200
    full3 = client.get(f'/evaluation/api/eval-sets/{sid}').json()
    assert full3['cases'][0]['case_rev'] == 2
    revs = client.get(f'/evaluation/api/eval-sets/{sid}/revisions').json()['items']
    assert [r['revision'] for r in revs] == [3, 2, 1]


def test_multi_trial_gate_run_and_rejudge_without_consumer(environment):
    client, app, deps, cfg = environment
    es = client.post('/evaluation/api/eval-sets', json={
        'name': 'Gate set',
        'cases': [{'question': 'q1', 'reference': '2'}],
    }).json()
    prep = preparation(client)
    started = client.post('/evaluation/api/runs', json={
        'request_id': 'gate_run_1', 'preparation_id': prep['id'], 'eval_set_id': es['id'],
        'purpose': 'gate', 'concurrency': 2,
    })
    assert started.status_code == 202, started.text
    rid = started.json()['id']
    done = wait(client, rid)
    assert done['status'] == 'completed', done
    assert done['summary']['inputs']['fingerprint']['consumer_runtime']['evaluation_isolation'] == 1

    trials = client.get(f'/evaluation/api/runs/{rid}/trials').json()['items']
    assert len(trials) == 3
    assert [t['trial'] for t in trials] == [0, 1, 2]

    # Rejudge runs without calling consumer /agentic/runs again
    before_submits = len(deps.submissions)
    rejudged = client.post(f'/evaluation/api/runs/{rid}/rejudge', json={'request_id': 'rejudge_1'})
    assert rejudged.status_code == 202, rejudged.text
    rj_done = wait(client, rejudged.json()['id'])
    assert rj_done['status'] == 'completed'
    assert len(deps.submissions) == before_submits


def test_adding_unrelated_model_profile_does_not_interrupt_run(environment):
    client, app, deps, cfg = environment
    es = client.post('/evaluation/api/eval-sets', json={
        'name': 'Model pool set',
        'cases': [{'question': 'q1', 'reference': '2'}, {'question': 'q2', 'reference': '2'}],
    }).json()
    original = deps.json
    added = {'done': False}

    def add_model_mid_run(method, base, path, **kwargs):
        if path == '/agentic/runs' and method == 'POST' and not added['done']:
            added['done'] = True
            deps.profiles.append({'id': 'global:extra', 'name': 'Extra', 'enabled': True, 'scope': 'global', 'available': True})
        return original(method, base, path, **kwargs)

    deps.json = add_model_mid_run
    prep = preparation(client)
    started = client.post('/evaluation/api/runs', json={
        'request_id': 'pool_run_1', 'preparation_id': prep['id'], 'eval_set_id': es['id'], 'concurrency': 1,
    })
    assert started.status_code == 202
    done = wait(client, started.json()['id'])
    assert done['status'] == 'completed', done
