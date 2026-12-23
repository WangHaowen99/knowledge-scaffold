import json
import math
import threading

import pytest

from evaluation.comparisons import compute
from test_evaluation import preparation
from test_run_artifacts import service, settled, start, until  # noqa: F401 - the fixture is shared

PACKAGE = 'knowledge_package_demo'
QUESTIONS = [('Synthetic steady question', '2'), ('Synthetic fixed question', '2'), ('Synthetic failing question', '2')]


@pytest.fixture
def judged(service):
    """The shared service whose judge answers each question by a plan: one verdict per call, in call order.

    Comparison runs follow one another, so the n-th judgement of a question belongs to a known run."""
    client, app, deps, modeling, verdicts = service
    release = dict(deps.receipt, release_id='release_next')
    deps.releases['release_next'] = (deps.raw, release)
    plans, lock, inner = {}, threading.Lock(), deps.json

    def judge(method, base, path, **kwargs):
        if path == '/chat/completions' and kwargs['json']['tool_choice']['function']['name'] == 'submit_verdict':
            question = json.loads(kwargs['json']['messages'][1]['content'])['question']
            with lock:
                plan = plans.get(question) or ['pass']
                verdict = plan.pop(0) if len(plan) > 1 else plan[0]
            verdicts[question] = verdict
        return inner(method, base, path, **kwargs)

    deps.json = judge
    yield client, app, deps, modeling, plans


def comparison(client, source, request_id='compare_demo', candidate='release_next'):
    return client.post('/evaluation/api/comparisons', json={
        'request_id': request_id, 'source_run_id': source,
        'baseline': {'ontology_id': PACKAGE, 'release_id': 'release_demo'},
        'candidate': {'ontology_id': PACKAGE, 'release_id': candidate}})


def finished(client, cid):
    def done():
        record = client.get(f'/evaluation/api/comparisons/{cid}').json()
        return record if record['status'] in ('ready', 'failed', 'cancelled') else None
    return until(done, 'comparison did not finish')


def test_comparison_asks_disagreements_again_and_tells_modeling_only_about_the_candidate(judged):
    client, app, deps, modeling, plans = judged
    # Source run: the steady case passes, the other two fail.
    plans['Synthetic fixed question'] = ['fail', 'fail', 'fail', 'pass', 'pass', 'pass', 'fail', 'fail']
    plans['Synthetic failing question'] = ['fail']
    source = start(client, preparation(client), QUESTIONS, 'run_source')
    settled(client, source['id'])
    # Baseline fails the fixed case, the candidate passes it, both re-asks repeat their side's verdict.
    plans['Synthetic fixed question'] = ['fail', 'pass', 'pass', 'pass', 'fail', 'fail']
    response = comparison(client, source['id'])
    assert response.status_code == 202, response.text
    record = finished(client, response.json()['id'])
    assert record['status'] == 'ready', (record['error'], record['runs'])
    assert set(record['runs']) == {'baseline', 'candidate', 'candidate_reask', 'baseline_reask'}
    result = record['result']
    assert result['counts'] == {'stable_pass': 1, 'fixed': 1, 'regressed': 0, 'still_failing': 1, 'unstable': 0, 'excluded': 0}
    assert result['fixed_strong'] == 1 and result['regressed_strong'] == 0 and result['flags'] == ['F3']
    assert result['comparable'] == {'ok': True, 'reasons': []} and result['verdict'] is None
    # Both cases that failed in the source run are the target; one of them is fixed.
    assert result['target']['total'] == 2 and result['target']['fixed'] == 1
    fixed = next(row for row in result['cases'] if row['class'] == 'fixed')
    assert fixed['baseline_tally'] == {'pass': 0, 'valid': 3} and fixed['candidate_tally'] == {'pass': 3, 'valid': 3}
    # The candidate runs the baseline's own cases; the re-asks ask only the disagreeing case, twice.
    candidate = client.get(f"/evaluation/api/runs/{record['runs']['candidate']}").json()
    reask = client.get(f"/evaluation/api/runs/{record['runs']['candidate_reask']}/results").json()
    assert candidate['comparison'] == {'id': record['id'], 'arm': 'candidate'}
    assert [item['question'] for item in reask['items']] == ['Synthetic fixed question'] * 2
    # Helper runs are no evaluations of a release; modeling hears of the candidate once, with the comparison.
    listed = client.get('/evaluation/api/package-evaluations', params={'ontology_id': PACKAGE}).json()
    newest = {row['release_id']: row['run_id'] for row in listed['releases']}
    assert newest == {'release_demo': source['id'], 'release_next': record['runs']['candidate']}
    until(lambda: any(body['run_id'] == record['runs']['candidate'] for _, body in modeling.received), 'not notified')
    sent = [body for _, body in modeling.received if body['run_id'] == record['runs']['candidate']]
    assert all(body['comparison']['comparison_id'] == record['id'] for body in sent)
    assert sent[-1]['comparison']['fixed_strong'] == 1 and sent[-1]['comparison']['flags'] == ['F3']
    assert sent[-1]['comparison']['baseline'] == {'release_id': 'release_demo', 'run_id': record['runs']['baseline']}
    helpers = {record['runs'][arm] for arm in ('baseline', 'candidate_reask', 'baseline_reask')}
    assert not any(body['run_id'] in helpers for _, body in modeling.received)
    # The same request finds the same comparison; listing shows it for the package.
    assert comparison(client, source['id']).json()['id'] == record['id']
    listing = client.get('/evaluation/api/comparisons', params={'ontology_id': PACKAGE}).json()
    assert [item['id'] for item in listing['items']] == [record['id']]


def test_comparison_without_disagreements_needs_no_reask(judged):
    client, app, deps, modeling, plans = judged
    source = start(client, preparation(client), QUESTIONS[:1], 'run_source')
    settled(client, source['id'])
    record = finished(client, comparison(client, source['id']).json()['id'])
    assert record['status'] == 'ready' and set(record['runs']) == {'baseline', 'candidate'}
    assert record['result']['counts']['stable_pass'] == 1 and record['result']['sign_test_p'] == 1.0


def test_comparison_refuses_requests_it_cannot_compare(judged):
    client, app, deps, modeling, plans = judged
    source = start(client, preparation(client), QUESTIONS[:1], 'run_source')
    settled(client, source['id'])
    same = comparison(client, source['id'], 'compare_same', candidate='release_demo')
    assert same.status_code == 422 and same.json()['code'] == 'comparison_same_release'
    other = client.post('/evaluation/api/comparisons', json={
        'request_id': 'compare_other', 'source_run_id': source['id'],
        'baseline': {'ontology_id': PACKAGE, 'release_id': 'release_demo'},
        'candidate': {'ontology_id': 'knowledge_package_other', 'release_id': 'release_next'}})
    assert other.status_code == 422 and other.json()['code'] == 'comparison_package_mismatch'
    missing = comparison(client, 'f' * 32, 'compare_missing')
    assert missing.status_code == 404
    client.headers['Authorization'] = 'Bearer synthetic-user-b'
    assert comparison(client, source['id'], 'compare_foreign').status_code == 404


def test_a_run_of_an_active_comparison_cannot_be_deleted(judged):
    client, app, deps, modeling, plans = judged
    source = start(client, preparation(client), QUESTIONS[:1], 'run_source')
    settled(client, source['id'])
    deps.running = True
    record = comparison(client, source['id']).json()
    baseline = until(lambda: client.get(f"/evaluation/api/comparisons/{record['id']}").json()['runs'].get('baseline'),
                     'baseline did not start')
    response = client.delete(f'/evaluation/api/runs/{baseline}')
    assert response.status_code == 409 and response.json()['code'] == 'comparison_active'
    cancelled = client.post(f"/evaluation/api/comparisons/{record['id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()['status'] == 'cancelled'
    deps.running = False


def test_a_comparison_whose_login_was_lost_waits_for_the_user_and_resumes(judged):
    client, app, deps, modeling, plans = judged
    source = start(client, preparation(client), QUESTIONS[:1], 'run_source')
    settled(client, source['id'])
    deps.running = True
    cid = comparison(client, source['id']).json()['id']
    until(lambda: client.get(f'/evaluation/api/comparisons/{cid}').json()['runs'].get('baseline'), 'baseline did not start')
    # A restart keeps no login of the user: the next run cannot start until the user is back.
    app.state.comparisons.credentials.clear()
    deps.running = False
    waiting = until(lambda: (lambda record: record if record['status'] == 'waiting_auth' else None)(
        client.get(f'/evaluation/api/comparisons/{cid}').json()), 'comparison did not wait for the user')
    assert waiting['error']['code'] == 'login_expired' and set(waiting['runs']) == {'baseline'}
    resumed = client.post(f'/evaluation/api/comparisons/{cid}/resume')
    assert resumed.status_code == 200, resumed.text
    assert finished(client, cid)['status'] == 'ready'


def case(verdict, question='Synthetic question'):
    if verdict == 'error':
        return {'question': question, 'status': 'execution_error', 'error': {'message': 'Synthetic failure'}}
    return {'question': question, 'status': 'settled', 'answer': '2', 'judgement': {'verdict': verdict, 'reason': 'Synthetic'}}


def runs(baseline, candidate, baseline_reask=(), candidate_reask=(), **fields):
    def run(cases, **extra):
        return {'cases': cases, 'judge': {'revision': '1'}, 'source': {'id': 'source_demo'}, **extra}
    return {'baseline': run([case(v, f'Q{i}') for i, v in enumerate(baseline)]),
            'candidate': run([case(v, f'Q{i}') for i, v in enumerate(candidate)], **fields),
            'baseline_reask': run([dict(case(v), source_index=i) for i, v in baseline_reask]),
            'candidate_reask': run([dict(case(v), source_index=i) for i, v in candidate_reask])}


def test_compute_classifies_strong_changes_and_keeps_noise_apart():
    result = compute(runs(['pass', 'fail', 'pass', 'error'], ['fail', 'pass', 'fail', 'pass'],
                          baseline_reask=[(0, 'pass'), (0, 'pass'), (1, 'fail'), (1, 'fail'), (2, 'pass'), (2, 'fail')],
                          candidate_reask=[(0, 'fail'), (0, 'fail'), (1, 'pass'), (1, 'pass'), (2, 'fail'), (2, 'fail')]))
    assert [row['class'] for row in result['cases']] == ['regressed', 'fixed', 'unstable', 'excluded']
    assert result['fixed_strong'] == result['regressed_strong'] == 1 and math.isclose(result['sign_test_p'], 1.0)
    # One side errs where the other answers: a quarter of the cases, far above the allowed gap.
    assert result['comparable'] == {'ok': False, 'reasons': ['error_gap']}


def test_compute_reports_what_makes_two_runs_incomparable_and_the_sign_test():
    fixed = ['fail'] * 6
    result = compute(runs(fixed, ['pass'] * 6, baseline_reask=[(i, 'fail') for i in range(6) for _ in range(2)],
                          candidate_reask=[(i, 'pass') for i in range(6) for _ in range(2)],
                          model_profile_id='global:synthetic_alt', judge={'revision': '2'}))
    assert result['counts']['fixed'] == 6 and result['sign_test_p'] == pytest.approx(2 / 64)
    assert result['comparable']['reasons'] == ['model_profile', 'judge']
    source = {'cases': [case('fail', 'Q0'), case('pass', 'Q1')]}
    target = compute(runs(['fail', 'pass'], ['pass', 'pass'], baseline_reask=[(0, 'fail'), (0, 'fail')],
                          candidate_reask=[(0, 'pass'), (0, 'pass')]), source)['target']
    assert target == {'fixed': 1, 'regressed': 0, 'total': 1, 'p': 0.5}
