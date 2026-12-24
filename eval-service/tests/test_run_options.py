"""Run concurrency, answering model choice and graph workspace binding; all data is synthetic."""
import threading
import time
import pytest

from evaluation.core import Failure, digest
from test_evaluation import consumer_data_source, environment, preparation, rejecting_imports, wait


def eval_set(client, count, name):
    cases = [{'question': f'Synthetic question {i}', 'reference': '2'} for i in range(count)]
    return client.post('/evaluation/api/eval-sets', json={'name': name, 'cases': cases}).json()


def start(client, prep, cases, request_id, **options):
    return client.post('/evaluation/api/runs', json={'request_id': request_id, 'preparation_id': prep['id'],
                                                     'eval_set_id': cases['id'], **options})


def wrap(deps, handler):
    original = deps.json

    def dependency(method, base, path, **kwargs):
        result = handler(method, path, kwargs)
        return original(method, base, path, **kwargs) if result is None else result

    deps.json = dependency
    return original


def test_cases_run_with_the_requested_concurrency(environment):
    client, app, deps, cfg = environment
    prep = preparation(client)
    lock, state = threading.Lock(), {'active': 0, 'peak': 0}
    original = deps.json

    def dependency(method, base, path, **kwargs):
        if path != '/agentic/runs':
            return original(method, base, path, **kwargs)
        with lock:
            state['active'] += 1
            state['peak'] = max(state['peak'], state['active'])
        try:
            time.sleep(0.2)
            return original(method, base, path, **kwargs)
        finally:
            with lock:
                state['active'] -= 1

    deps.json = dependency
    for width, request_id in ((3, 'run_parallel'), (1, 'run_serial')):
        state['peak'] = 0
        response = start(client, prep, eval_set(client, 6, request_id), request_id, concurrency=width)
        assert response.status_code == 202, response.text
        assert response.json()['concurrency'] == width
        result = wait(client, response.json()['id'])
        assert result['status'] == 'completed', result
        assert result['summary']['counts']['pass'] == 6
        assert (2 <= state['peak'] <= 3) if width == 3 else state['peak'] == 1


def test_defaults_and_invalid_run_options(environment):
    client, app, deps, cfg = environment
    prep = preparation(client)
    cases = eval_set(client, 1, 'Synthetic defaults')
    for options in ({'concurrency': 0}, {'concurrency': 17}, {'model_profile_id': 'workspace:private_demo'}):
        assert start(client, prep, cases, 'run_invalid', **options).status_code == 422
    response = start(client, prep, cases, 'run_defaults')
    assert response.json()['concurrency'] == 4 and response.json()['model_profile_id'] == ''
    assert wait(client, response.json()['id'])['status'] == 'completed'
    assert set(deps.submitted_models) == {'global:synthetic'}


def test_selected_global_model_answers_every_case_and_must_stay_enabled(environment):
    client, app, deps, cfg = environment
    prep = preparation(client)
    response = start(client, prep, eval_set(client, 3, 'Synthetic model'), 'run_model',
                     model_profile_id='global:synthetic_alt')
    result = wait(client, response.json()['id'])
    assert result['status'] == 'completed', result
    assert result['summary']['model']['id'] == 'global:synthetic_alt'
    assert set(deps.submitted_models) == {'global:synthetic_alt'}
    deps.profiles = [item for item in deps.profiles if item['id'] != 'global:synthetic_alt']
    response = start(client, prep, eval_set(client, 1, 'Synthetic removed'), 'run_removed_model',
                     model_profile_id='global:synthetic_alt')
    result = wait(client, response.json()['id'])
    assert result['status'] == 'interrupted' and result['error']['code'] == 'model_unavailable'


PERSONAL_MODEL = {'id': 'user:synthetic_personal', 'scope': 'user', 'name': 'Synthetic personal',
                  'model': 'synthetic-personal', 'provider': 'openai', 'enabled': True, 'is_default': False}


def test_snapshot_tracks_only_effective_selected_parameters(environment):
    from evaluation.artifacts import model_details

    client, _app, deps, _cfg = environment
    selected = dict(PERSONAL_MODEL)
    deps.profiles.append(selected)
    prep = preparation(client)
    cases = eval_set(client, 1, 'Synthetic parameters')
    snapshots = []
    for index, (temperature, limit) in enumerate([(0.25, 128), (0.65, 256), (0.25, 128)]):
        selected.update(temperature=temperature, max_tokens=limit)
        deps.profiles[0]['name'] = f'Unrelated {index}'
        response = start(client, prep, cases, f'run_params_{index}', model_profile_id=selected['id'])
        result = wait(client, response.json()['id'])
        assert result['status'] == 'completed', result
        snapshot = result['model']
        assert snapshot == result['summary']['model']
        assert result['summary']['inputs']['fingerprint']['model_profile_digest'] == snapshot['revision']
        assert 'profiles' not in snapshot
        assert snapshot['parameters']['temperature'] == temperature
        assert snapshot['parameters']['max_tokens'] == limit
        assert f'max_tokens={limit}' in model_details(result)[1]
        snapshots.append(snapshot)
        if index == 0:
            original = result['id']
    assert snapshots[0] == snapshots[2]
    assert snapshots[0]['revision'] != snapshots[1]['revision']
    assert client.get(f'/evaluation/api/runs/{original}').json()['model'] == snapshots[0]


@pytest.mark.parametrize('with_profile_digest', [False, True])
@pytest.mark.parametrize('changed', [False, True])
def test_legacy_judge_resume_preserves_original_model_and_answer(
    environment, monkeypatch, changed, with_profile_digest,
):
    client, app, deps, _cfg = environment
    deps.judge_fail = True
    original = {'default_profile_id': 'global:synthetic', 'profiles': deps.profiles}
    legacy = dict(id=original['default_profile_id'], revision=digest(original), profiles=original)
    if with_profile_digest:
        legacy['profile_digest'] = digest(deps.profiles[0])
    with monkeypatch.context() as patch:
        patch.setattr(app.state.engine.consumer, 'profile', lambda *_args: legacy)
        response = start(client, preparation(client), eval_set(client, 1, 'Legacy answer'), 'legacy_answer')
        rid = response.json()['id']
        assert wait(client, rid)['status'] == 'interrupted'
    assert len(deps.submissions) == 1
    deps.judge_fail = False
    if with_profile_digest:
        deps.profiles.append(dict(PERSONAL_MODEL))
    if changed:
        deps.profiles[0]['model'] = 'synthetic-changed'
    assert client.post(f'/evaluation/api/runs/{rid}/resume', json={}).is_success
    result = wait(client, rid)
    if changed:
        assert result['status'] == 'interrupted' and result['error']['code'] == 'configuration_changed'
    else:
        assert result['status'] == 'completed', result
    assert result['model'] == {key: value for key, value in legacy.items() if key != 'profiles'}
    assert len(deps.submissions) == 1


def test_legacy_resume_submits_unanswered_case_without_new_revision(environment, monkeypatch):
    client, app, deps, _cfg = environment
    original = {'default_profile_id': 'global:synthetic', 'profiles': deps.profiles}
    selected = 'global:synthetic_alt'
    legacy = dict(id=selected, revision=digest(original), profiles=original)
    _, restore = rejecting_imports(deps, 'ontology_name_conflict')
    with monkeypatch.context() as patch:
        patch.setattr(app.state.engine.consumer, 'profile', lambda *_args: legacy)
        response = start(client, preparation(client), eval_set(client, 1, 'Legacy submission'),
                         'legacy_submission', model_profile_id=selected)
        rid = response.json()['id']
        assert wait(client, rid)['error']['code'] == 'package_name_conflict'
    assert not deps.submissions
    restore()
    assert client.post(f'/evaluation/api/runs/{rid}/resume', json={}).is_success
    assert wait(client, rid)['status'] == 'completed'
    assert deps.submitted_models == [selected]


def test_selected_personal_model_answers_every_case_and_must_stay_enabled(environment):
    client, app, deps, cfg = environment
    deps.profiles = [*deps.profiles, PERSONAL_MODEL]
    prep = preparation(client)
    response = start(client, prep, eval_set(client, 3, 'Synthetic personal model'), 'run_personal_model',
                     model_profile_id=PERSONAL_MODEL['id'])
    result = wait(client, response.json()['id'])
    assert result['status'] == 'completed', result
    assert result['summary']['model']['id'] == PERSONAL_MODEL['id']
    assert set(deps.submitted_models) == {PERSONAL_MODEL['id']}
    deps.profiles = [item for item in deps.profiles if item['id'] != PERSONAL_MODEL['id']]
    response = start(client, prep, eval_set(client, 1, 'Synthetic personal removed'), 'run_removed_personal_model',
                     model_profile_id=PERSONAL_MODEL['id'])
    result = wait(client, response.json()['id'])
    assert result['status'] == 'interrupted' and result['error']['code'] == 'model_unavailable'


@pytest.mark.parametrize('status', [401, 403, 409])
def test_model_choices_preserve_auth_and_business_errors(environment, status):
    client, app, deps, cfg = environment

    def rejected(method, path, kwargs):
        if path == '/agentic/workspaces':
            raise Failure('dependency_rejected', 'Synthetic rejection', status, 'dependency')

    wrap(deps, rejected)
    response = client.get('/evaluation/api/consumer-models')
    assert response.status_code == status
    assert 'available' not in response.json()


def test_model_choices_list_the_enabled_global_and_personal_pools(environment):
    client, app, deps, cfg = environment
    deps.profiles = [*deps.profiles, PERSONAL_MODEL]
    listed = client.get('/evaluation/api/consumer-models').json()
    assert listed['available'] is True
    # Workspace models stay out: the listing workspace is not the one the run executes in.
    assert [item['id'] for item in listed['items']] == ['global:synthetic', 'global:synthetic_alt', PERSONAL_MODEL['id']]
    assert listed['items'][0] == {'id': 'global:synthetic', 'name': 'Synthetic', 'model': 'synthetic',
                                  'provider': 'openai', 'is_default': True, 'scope': 'global'}
    assert listed['items'][2] == {'id': PERSONAL_MODEL['id'], 'name': 'Synthetic personal', 'model': 'synthetic-personal',
                                  'provider': 'openai', 'is_default': False, 'scope': 'user'}

    def unavailable(method, path, kwargs):
        if path == '/agentic/workspaces':
            raise Failure('dependency_unavailable', 'Synthetic outage', 503, 'dependency')

    wrap(deps, unavailable)
    assert client.get('/evaluation/api/consumer-models').json() == {'available': False, 'items': []}


def graph_run(client, deps, request_id, workspace_value='workspace_demo'):
    connection = {'uri': 'bolt://service.example.net:7687', 'database': 'neo4j', 'username': 'operator_a',
                  'password': 'synthetic-invalid-password', 'workspace_property': 'd2o_workspace_id',
                  'workspace_value': workspace_value, 'ontology_property': 'd2o_ontology_id'}
    saved = client.post('/evaluation/api/data-sources', json={'name': 'graph_' + request_id, 'mode': 'connection',
                                                              'provider': 'neo4j', 'connection': connection,
                                                              'import_data': False})
    if saved.status_code != 200:
        return saved.json()
    source = saved.json()
    response = client.post('/evaluation/api/package-preparations', json={
        'request_id': 'prepare_' + request_id, 'workspace_id': workspace_value, 'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo'},
        'data_source_id': source['id']})
    if response.status_code != 200:
        return response.json()
    return wait(client, start(client, response.json(), eval_set(client, 2, 'Synthetic ' + request_id), request_id).json()['id'])


def test_graph_runs_use_the_workspace_value_as_the_consumer_workspace(environment):
    client, app, deps, cfg = environment
    calls = []

    def consumer(method, path, kwargs):
        calls.append((method, path, kwargs.get('workspace', '')))
        if path.endswith('/data-source'):
            return consumer_data_source(kwargs['json'])
        if path.endswith('/data-source/test'):
            return {'success': True}
        return None

    wrap(deps, consumer)
    created = graph_run(client, deps, 'run_graph_created')
    assert created['code'] == 'mapping_required' and not deps.submissions
    assert not any(path.endswith(('/import-zip', '/data-source')) for _, path, _ in calls)


def test_graph_reads_reject_foreign_scope_and_never_install_into_shared_workspaces(environment):
    client, app, deps, cfg = environment
    calls = []

    def consumer(method, path, kwargs):
        calls.append(path)
        if path.endswith('/data-source'):
            return consumer_data_source(kwargs['json'])
        if path.endswith('/data-source/test'):
            return {'success': True}
        if path == '/agentic/workspaces/workspace_foreign':
            raise Failure('dependency_rejected', 'Forbidden', 403, 'dependency', upstream_status=403)
        return None

    wrap(deps, consumer)
    deps.workspaces['workspace_shared'] = {'id': 'workspace_shared', 'role': 'admin', 'members': ['operator_b']}
    for value in ('workspace_shared', 'workspace_foreign'):
        result = graph_run(client, deps, 'run_' + value, value)
        expected = 'graph_scope_forbidden' if value == 'workspace_foreign' else 'mapping_required'
        assert result['code'] == expected, result
    assert not any(path.endswith('/import-zip') for path in calls)


def test_nl2sql_runs_use_the_evaluation_workspace_id_as_the_consumer_workspace(environment):
    client, app, deps, cfg = environment
    calls, captured = [], []

    def consumer(method, path, kwargs):
        calls.append((method, path, kwargs.get('workspace', '')))
        captured.append((method, path, kwargs))
        if path.endswith('/data-source'):
            return consumer_data_source(kwargs['json'])
        if path.endswith('/data-source/test'):
            return {'success': True}
        return None

    wrap(deps, consumer)
    connection = {'url': 'https://service.example.net', 'scene': 'scene_demo',
                  'evaluation_workspace_id': 'workspace_sql_demo', 'token': 'synthetic-invalid-token'}
    source = client.post('/evaluation/api/data-sources', json={'name': 'sql_demo', 'mode': 'connection', 'provider': 'nl2sql_http',
                                                              'connection': connection}).json()
    prep = client.post('/evaluation/api/package-preparations', json={
        'request_id': 'prepare_sql_demo', 'workspace_id': 'workspace_sql_demo', 'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo'},
        'data_source_id': source['id']}).json()
    assert prep['code'] == 'mapping_required' and not deps.submissions
    assert not any(path.endswith(('/import-zip', '/data-source')) for _, path, _ in calls)
