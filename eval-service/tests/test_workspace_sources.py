from test_evaluation import environment
from test_source_connection import CONNECTION
import time
import pytest


def test_source_limit_preserves_existing_records(environment):
    client, _, _, config = environment
    config.max_data_sources = '1'
    path = '/evaluation/api/data-sources'
    first = client.post(path, json={'name': 'sample', 'mode': 'none'}).json()
    response = client.post(path, json={'name': 'another', 'mode': 'none'})
    assert response.status_code == 409 and response.json()['code'] == 'definition_limit'
    assert client.get(path).json()['items'][0]['id'] == first['id']
    config.max_data_sources = '0'
    assert config.number('max_data_sources', 50) == 50
    assert client.post(path, json={'name': 'another', 'mode': 'none'}).is_success


@pytest.mark.parametrize('shape', ['dict', 'list', 'single'])
def test_migration_requires_an_explicit_complete_key(shape, monkeypatch):
    import json
    from evaluation import mapping_drafts
    from evaluation.core import Failure

    entry = dict(object_key='device', primary_key=['name'], fields={'name': {'required': True}})
    legacy = {'dict': {'objects': {'device': entry}}, 'list': {'objects': [entry]}, 'single': entry}[shape]
    doc = '# 字段\n| 英文名称 | 必填 |\n|---|---|\n| name | 是 |\n| code | 是 |\n'
    files = {'objects/device.md': doc.encode(), 'mappings/object-data-mappings.json': json.dumps(legacy).encode()}
    monkeypatch.setattr(mapping_drafts, 'unpack', lambda raw: (files, {}))
    objects = mapping_drafts.definitions(b'')
    mapping, issues = mapping_drafts.generate(objects, {'equipment': ['name', 'code']}, [])
    assert not mapping['objects'] and issues == [dict(object='device', code='primary_key_required')]
    files['objects/device.md'] = doc.replace('必填', '主键').encode()
    with pytest.raises(Failure, match='主键'):
        mapping_drafts.definitions(b'')
    entry['primary_key'].append('code')
    files['mappings/object-data-mappings.json'] = json.dumps(legacy).encode()
    assert mapping_drafts.definitions(b'')['device']['primary_key'] == ['name', 'code']


def test_dataset_schema_is_authorized_and_does_not_fetch_rows(environment, monkeypatch):
    import pymysql
    from evaluation.nl2sql import scene_token, select_only
    from test_dataset_settings import Database, settings
    client, app, _, config = environment
    storage = app.state.engine.data.settings
    storage.save(settings())
    run_id = 'a' * 32
    storage.bind(run_id)
    queries = []
    monkeypatch.setattr(pymysql, 'connect', lambda **kwargs: Database(queries))
    scene = 'eval_' + run_id
    path = '/evaluation/api/nl2sql/api/v1/schema'
    assert client.post(path, json={'scene': scene}).status_code == 403
    response = client.post(path, json={'scene': scene}, headers={'Authorization': 'Bearer ' + scene_token(config, scene)})
    assert response.json()['tables'] == [dict(name='value', columns=['value'])]
    assert queries == ['SHOW TABLES', 'SHOW COLUMNS FROM `value`']
    assert select_only('SELECT value FROM items LIMIT 1').endswith('LIMIT 1')


@pytest.mark.parametrize('mode', ['connection', 'dataset'])
def test_local_mapping_runs_without_daily_configuration(environment, monkeypatch, mode):
    import pymysql
    from test_dataset_settings import Database, settings
    from test_evaluation import run, wait
    client, app, deps, _ = environment
    original = deps.json
    contexts = []
    def dependency(method, base, path, **kwargs):
        if path == '/api/v1/schema':
            return {'tables': [dict(name='items', columns=['id', 'value'])]}
        if path == '/api/v1/sql':
            return {'success': True, 'data': []}
        if path == '/agentic/evaluation-contexts':
            context = kwargs['json']
            contexts.append(context)
            assert context['local_source']['provider'] == 'nl2sql_http'
            assert context['execution_workspace_id'] == kwargs['workspace'] == context['workspace_ref']['workspace_id']
            return dict(state='ready', snapshot_id='snap_local', target_ref=context['workspace_ref']['target_ref'])
        if '/evaluation-contexts/snap_local/receipts/' in path:
            context = contexts[0]
            return dict(context['workspace_ref'], snapshot_id='snap_local', execution_kind='qa', release_id='release_demo',
                provider_id='nl2sql_http', adapter_revision='nl2sql_http_1', effective_digest=context['effective_digest'], receipt_ref='ev_local',
                mapping_used=True, positive=True, observed_fields=[dict(object='item', resource='items', field='id', source='id')])
        if path.endswith('/evaluation-contexts/snap_local'):
            return {'state': 'released'}
        assert not path.endswith(('/data-source', '/data-mapping', '/api/package-publish-requests'))
        return original(method, base, path, **kwargs)
    deps.json = dependency
    package = dict(ontology_id='knowledge_package_demo', release_id='release_demo')
    if mode == 'dataset':
        monkeypatch.setattr(pymysql, 'connect', lambda **kwargs: Database([]))
        app.state.engine.data.settings.save(settings())
        upload = client.post('/evaluation/api/inputs', files={'file': ('items.csv', b'id,value\nA01,2\n')}).json()
        definition = dict(name='demo', mode=mode, input_ids=[upload['id']])
    else:
        definition = dict(name='demo', mode=mode, provider='nl2sql_http', connection=dict(CONNECTION, evaluation_workspace_id=''))
    source = client.post('/evaluation/api/data-sources', json=definition).json()
    request = dict(request_id='prep_local', package_ref=package, data_source_id=source['id'])
    if mode == 'connection':
        rejected = client.post('/evaluation/api/package-preparations', json=dict(request, request_id='missing'))
        assert rejected.json()['code'] == 'mapping_required'
        drafts = '/evaluation/api/mapping-drafts'
        draft = client.post(drafts, json=dict(package_ref=package, schema_source=dict(kind=mode, data_source_id=source['id']))).json()
        checked = run_check(client, drafts + '/' + draft['id'], draft['revision'])
        request.update(draft_id=checked['id'], draft_revision=checked['revision'])
    prep = client.post('/evaluation/api/package-preparations', json=request)
    assert prep.status_code == 200, prep.text
    result = wait(client, run(client, prep.json())['id'])
    assert result['status'] == 'completed' and len(contexts) == 1 and not deps.requests, result
    assert result['mapping_snapshot']['effective_digest'] == contexts[0]['effective_digest']


def run_check(client, path, revision, **options):
    response = client.post(path + '/checks', json={'revision': revision, **options})
    assert response.status_code == 202, response.text
    assert response.json()['trial']['state'] == 'pending'
    for _ in range(100):
        row = client.get(path).json()
        if row['checks']['trial']['state'] != 'pending':
            return row
        time.sleep(0.01)
    raise AssertionError('check timed out')


def test_graph_import_uses_confirmed_isolated_trial_and_original_source_columns(environment, monkeypatch):
    from test_graph_replacement import preparation
    from evaluation import mapping_drafts
    client, _, _, _ = environment
    query, _ = preparation(client)
    source_id = query['data_source_id']
    url = '/evaluation/api/mapping-drafts'
    draft = client.post(url, json=dict(package_ref=query['package_ref'],
        schema_source=dict(kind='connection', data_source_id=source_id))).json()
    assert draft['graph_import']
    obj = draft['mapping']['objects']['item']
    assert obj['resource'] == 'item' and obj['sources'][0]['resource'] == 'items'
    record = url + '/' + draft['id']
    assert client.post(record + '/checks', json=dict(revision=1)).json()['code'] == 'graph_check_required'
    monkeypatch.delenv('EVAL_MAPPING_TRIAL_NEO4J_URI', raising=False)
    failed = run_check(client, record, 1, confirm_isolated_graph=True)
    assert failed['checks']['trial']['code'] == 'isolated_graph_required'
    calls = []
    monkeypatch.setattr(mapping_drafts, 'isolated_graph_trial', lambda *args: calls.append(args[0]))
    passed = run_check(client, record, failed['revision'], confirm_isolated_graph=True)
    assert calls == [passed['checks']['trial']['check_id']]
    response = client.post('/evaluation/api/package-preparations', json=dict(request_id='graph_draft',
        package_ref=query['package_ref'], data_source_id=source_id, draft_id=draft['id'], draft_revision=passed['revision']))
    assert response.status_code == 200, response.text
    assert not response.json()['changed']


def test_parent_intent_is_not_silently_dropped(environment):
    client, _, deps, _ = environment
    original = deps.json

    def dependency(method, base, path, **kwargs):
        if path.endswith('/mappings/map_demo'):
            return dict(ontology_id='knowledge_package_demo', mapping_id='map_demo', mode='sql', status='tested',
                        edits=[dict(object='item', field='value', op='set_column', table='items', column='old_value')])
        if path == '/api/v1/schema':
            return {'tables': [dict(name='items', columns=['id', 'value'])]}
        return original(method, base, path, **kwargs)

    deps.json = dependency
    source = client.post('/evaluation/api/data-sources', json=dict(
        name='demo', mode='connection', provider='nl2sql_http', connection=CONNECTION)).json()
    url = '/evaluation/api/mapping-drafts'
    draft = client.post(url, json=dict(package_ref=dict(ontology_id='knowledge_package_demo', release_id='release_demo'),
        schema_source=dict(kind='connection', data_source_id=source['id']), parent_mapping_id='map_demo')).json()
    assert not draft['issues']
    assert draft['effective_edits'][0]['column'] == 'old_value'
    record = url + '/' + draft['id']
    result = run_check(client, record, 1)
    assert result['checks']['trial']['problems'] == [dict(object='item', field='value', table='items',
                                                       column='old_value', kind='column_missing')]
    reset = dict(op='reset_field', object='item', field='value')
    assert client.patch(record, json=dict(revision=result['revision'], edits=[reset])).json()['issues'] == []


def test_manual_field_uses_live_schema_without_rebinding_or_reusing_evidence(environment):
    client, app, deps, _ = environment
    original = deps.json
    columns = ['id', 'value']
    queries = []

    def dependency(method, base, path, **kwargs):
        if path == '/api/v1/schema':
            return dict(tables=[dict(name='items', columns=columns)])
        if path == '/api/v1/sql':
            queries.append(kwargs['json']['sql'])
            return dict(success=True, data=[])
        return original(method, base, path, **kwargs)

    deps.json = dependency
    source = client.post('/evaluation/api/data-sources', json=dict(
        name='demo', mode='connection', provider='nl2sql_http', connection=CONNECTION)).json()
    url = '/evaluation/api/mapping-drafts'
    draft = client.post(url, json=dict(package_ref=dict(ontology_id='knowledge_package_demo', release_id='release_demo'),
        schema_source=dict(kind='connection', data_source_id=source['id']), family_name='Items', request_id='create')).json()
    record = url + '/' + draft['id']
    edit = dict(op='set_column', object='item', field='value', table='items', column='renamed')
    for invalid in [dict(column=''), dict(column='not valid'), dict(column='a' * 65), dict(table='unknown')]:
        assert client.patch(record, json=dict(revision=1, edits=[dict(edit, **invalid)])).status_code == 422
    result = client.patch(record, json=dict(revision=1, edits=[edit])).json()
    assert not result['issues'] and result['effective_digest'] != draft['effective_digest']
    obj = result['mapping']['objects']['item']
    assert obj['fields']['value']['source'] == obj['sources'][0]['fields']['value']['source_column'] == 'renamed'
    store = app.state.store
    owner, legacy = store.find(draft['id'], 'mapping-drafts')
    legacy['issues'] = [dict(object='item', fields=['value'], code='unresolved_edit')]
    legacy['mapping']['objects']['item']['fields'].pop('value')
    saved = store.save(owner, draft['id'], legacy, result['revision'])
    resumed = client.get(record).json()
    assert not resumed['issues'] and resumed['mapping'] == result['mapping']
    assert store.get(owner, draft['id']) == saved
    failed = run_check(client, record, resumed['revision'])
    assert failed['checks']['trial']['code'] == 'schema_mismatch' and not queries
    assert failed['checks']['trial']['problems'][0]['column'] == 'renamed'
    assert failed['effective_edits'] == [edit]
    columns[:] = ['id', 'renamed']
    passed = run_check(client, record, failed['revision'])
    assert passed['checks']['trial']['state'] == 'passed'
    assert queries == ['SELECT `id`, `renamed` FROM `items` LIMIT 1']
    assert passed['tables']['items'] == columns and passed['fingerprint'] != draft['fingerprint']
    assert passed['mapping'] == result['mapping']
    columns[:] = ['id', 'value']
    publication = dict(revision=passed['revision'], request_id='publish', effective_digest=passed['effective_digest'],
                       check_id=passed['checks']['trial']['check_id'])
    assert client.post(record + '/publications', json=publication).status_code == 409


def test_uploaded_trial_cleans_isolated_database_after_failure_and_success(environment, monkeypatch):
    import pymysql
    from test_dataset_settings import Database, settings

    client, app, deps, _ = environment
    calls, scenes = [], []
    monkeypatch.setattr(pymysql, 'connect', lambda **kwargs: Database(calls))
    app.state.engine.data.settings.save(settings())
    original = deps.json

    def dependency(method, base, path, **kwargs):
        if path == '/api/v1/sql':
            scenes.append(kwargs['json']['scene'])
            return {'success': len(scenes) > 1, 'data': []}
        return original(method, base, path, **kwargs)

    deps.json = dependency
    upload = client.post('/evaluation/api/inputs', files={'file': ('items.csv', b'id,value\nitem_0001,2\n')}).json()
    source = client.post('/evaluation/api/data-sources', json=dict(name='demo', mode='dataset', input_ids=[upload['id']])).json()
    url = '/evaluation/api/mapping-drafts'
    draft = client.post(url, json=dict(package_ref=dict(ontology_id='knowledge_package_demo', release_id='release_demo'),
        schema_source=dict(kind='upload', data_source_id=source['id']))).json()
    check = url + '/' + draft['id'] + '/checks'
    failed = run_check(client, check.removesuffix('/checks'), 1)
    assert failed['checks']['trial']['state'] == 'failed'
    assert run_check(client, check.removesuffix('/checks'), failed['revision'])['checks']['trial']['state'] == 'passed'
    assert len(set(scenes)) == 2
    for scene in scenes:
        assert 'DROP DATABASE IF EXISTS `' + scene + '`' in str(calls)
        assert app.state.store.setting('dataset-run:' + scene[5:]) is None
    assert not client.get('/evaluation/api/runs').json()['items']


def test_mapping_exclusion_resource_replay_and_relationship_guards():
    from evaluation.core import Failure
    from evaluation.mapping_drafts import Edit, apply_edits
    fields = {key: dict(stored=True, type='string') for key in ('id', 'group_id')}
    obj = dict(primary_key=['id'], source_intent='unspecified', fields=fields)
    draft = dict(definitions={'item': obj, 'extra': obj}, effective_edits=[], protected_fields={'item': ['group_id']},
                 tables={'items': list(fields), 'others': list(fields)})
    exclude = Edit(op='exclude_object', object='extra', field='', reason='不在本次范围内')
    fixed = Edit(op='set_resource', object='item', field='', table='items')
    apply_edits(draft, [fixed, exclude])
    assert not draft['issues'] and list(draft['mapping']['objects']) == ['item']
    for change in (exclude.model_copy(update={'object': 'item'}),
                   Edit(op='exclude_field', object='item', field='group_id', reason='关联字段')):
        with pytest.raises(Failure):
            apply_edits(draft, [change])
    del draft['tables']['items']
    assert apply_edits(draft, [])['issues'][0]['code'] == 'unresolved_edit'
    apply_edits(draft, [Edit(op='reset_field', object='item', field=''), Edit(op='reset_field', object='extra', field='')])
    assert not draft['issues'] and set(draft['mapping']['objects']) == {'item', 'extra'}


def test_named_draft_idempotency_and_isolation(environment):
    client, _, deps, _ = environment
    original = deps.json

    def dependency(method, base, path, **kwargs):
        if path == '/api/v1/schema':
            return {'tables': [{'name': 'items', 'columns': [{'name': key} for key in ['id', 'value']]}]}
        return original(method, base, path, **kwargs)

    deps.json = dependency
    saved = client.post('/evaluation/api/data-sources', json=dict(
        name='demo', mode='connection', provider='nl2sql_http', connection=CONNECTION)).json()
    url = '/evaluation/api/mapping-drafts'
    body = dict(package_ref=dict(ontology_id='knowledge_package_demo', release_id='release_demo'),
                schema_source=dict(kind='connection', data_source_id=saved['id']), family_name=' Items ', request_id='initial')
    first = client.post(url, json=body).json()
    assert first['family_name'] == 'Items'
    assert client.post(url, json=body).json()['id'] == first['id']
    assert client.post(url, json=dict(body, request_id='again', family_name='items')).status_code == 409
    another = dict(body, request_id='second', family_id=first['family_id'])
    assert client.post(url, json=another).status_code == 409
    assert client.get('/evaluation/api/mapping-families').json()['total'] == 1
    assert client.get(url).json()['total'] == 1
    family_url = '/evaluation/api/mapping-families/' + first['family_id']
    details = dict(name='New name', description='Updated', revision=1)
    assert client.patch(family_url, json=details).is_success
    assert client.patch(family_url, json=details).status_code == 409
    assert client.get(url + '/' + first['id']).json()['family_name'] == 'New name'
    assert {draft['description'] for draft in client.get(url).json()['items']} == {'Updated'}
    assert client.delete(family_url).status_code == 409
    assert client.delete(url + '/' + first['id']).is_success
    second = client.post(url, json=another).json()
    assert second['id'] != first['id'] and first['family_id'] == second['family_id']
    assert client.delete(url + '/' + second['id']).is_success
    assert client.delete(family_url).is_success
    assert client.get('/evaluation/api/mapping-families').json()['total'] == 0


@pytest.mark.parametrize('named', [False, True])
def test_independent_draft_edits_and_trial(environment, named):
    client, _, deps, _ = environment
    original = deps.json
    calls = []

    def dependency(method, base, path, **kwargs):
        if path.endswith('/mappings') and method == 'POST':
            payload = kwargs['json']
            assert len(payload['base_digest']) == 64
            assert payload['evidence']['passed'] == 1
            assert 'connection' not in payload and 'example' not in str(payload)
            return dict(mapping_id='map_demo', status='tested')
        if path == '/api/v1/schema':
            return {'tables': [{'name': 'items', 'columns': [{'name': key} for key in ['id','value','new_value']]}]}
        if path == '/api/v1/sql':
            calls.append(kwargs['json']['sql'])
            return {'success': True, 'data': [{'id': 'A01', 'new_value': 'example'}]}
        return original(method, base, path, **kwargs)

    deps.json = dependency
    saved = client.post('/evaluation/api/data-sources', json=dict(
        name='demo', mode='connection', provider='nl2sql_http', connection=CONNECTION)).json()
    url = '/evaluation/api/mapping-drafts'
    ref = dict(ontology_id='knowledge_package_demo', release_id='release_demo')
    creation = dict(package_ref=ref, schema_source=dict(kind='connection', data_source_id=saved['id']))
    if named:
        creation.update(family_name='Items', request_id='create_demo')
    response = client.post(url, json=creation)
    assert response.status_code == 201, response.text
    draft = response.json()
    record = url + '/' + draft['id']
    edit = dict(op='set_column', object='item', field='value', table='items', column='new_value')
    patch = dict(revision=1, edits=[edit])
    assert client.patch(record, json=patch).status_code == 200
    assert client.patch(record, json=patch).status_code == 409
    reopened = client.post(url, json=creation)
    assert reopened.json()['id'] == draft['id'] and reopened.json()['revision'] == 2
    assert reopened.json()['checks']['trial'] == {'state': 'pending'}
    trial = run_check(client, record, 2)
    assert trial['checks']['trial']['state'] == 'passed'
    assert calls == ['SELECT `id`, `new_value` FROM `items` LIMIT 1']
    assert 'example' not in client.get(record).text
    assert client.get(url).json()['items'][0]['id'] == draft['id']
    publication = dict(revision=trial['revision'], request_id='request_demo',
                       check_id=trial['checks']['trial']['check_id'], effective_digest=trial['content_digest'])
    assert client.post(record + '/publications', json=publication).status_code == 201
    if named:
        assert client.get(url).json()['total'] == 0
        assert client.get(record).status_code == 404
        assert client.post(record + '/publications', json=publication).json()['mapping_id'] == 'map_demo'
        another = client.post(url, json=dict(creation, family_id=draft['family_id'], request_id='edit_demo')).json()
        assert another['id'] != draft['id']
        assert client.post(record + '/publications', json=publication).is_success
        assert client.get(url).json()['items'][0]['id'] == another['id']
        return
    assert client.patch(record, json=dict(patch, revision=trial['revision'])).json()['checks']['trial']['state'] == 'stale'
    assert client.post(record + '/publications', json=publication).json()['mapping_id'] == 'map_demo'
    assert client.post(record + '/publications', json=dict(publication, note='other')).status_code == 409
    assert client.post(record + '/publications', json=dict(publication, request_id='fresh')).status_code == 409
    assert client.delete(record + '?revision=1').status_code == 409
    assert client.delete(record).status_code == 200
    assert client.get(record).status_code == 404
    assert client.post(record + '/publications', json=publication).json()['mapping_id'] == 'map_demo'


def test_workspace_source_rechecks_target_and_excludes_connection(environment):
    client, _, deps, _ = environment
    original = deps.json
    target = dict(purpose='search', target_ref='t_demo', source_revision=1,
                  provider_id='postgres', mapping_modes=['sql'], execution_kinds=['mcp'])

    def dependency(method, base, path, **kwargs):
        if path == '/agentic/ontologies/orders/evaluation-targets':
            assert kwargs['workspace'] == 'demo'
            return {'items': [dict(target, config={'unwanted': True})]}
        if path == '/agentic/workspaces':
            return {'workspaces': [dict(id='demo', name='Example', role='admin'),
                                   dict(id='hidden', name='Other', role='member')]}
        if path == '/agentic/ontologies':
            assert kwargs['workspace'] == 'demo'
            return {'ontologies': [dict(id='orders', name='Orders', enabled=True)]}
        return original(method, base, path, **kwargs)

    deps.json = dependency
    ref = dict(workspace_id='demo', ontology_id='orders', purpose='search', target_ref='t_demo', source_revision=1)
    body = dict(name='订单示例', mode='workspace', workspace_ref=ref)
    url = '/evaluation/api/data-sources'
    options = client.get('/evaluation/api/workspace-source-options?workspace_id=demo&ontology_id=orders')
    assert options.json()['items'] == [target]
    catalog = client.get('/evaluation/api/workspace-connections').json()
    assert catalog['items'] == [dict(target, workspace_id='demo', workspace_name='Example',
                                    ontology_id='orders', connection_name='Orders')]
    assert client.post(url, json=dict(body, provider='neo4j')).status_code == 422
    assert client.post(url, json=dict(body, connection={})).status_code == 422
    saved = client.post(url, json=body).json()
    assert saved['workspace_ref'] == ref and saved['provider'] == 'postgres'
    assert 'config' not in saved['target']
    target['source_revision'] = 2
    update = dict(body, revision=saved['revision'])
    record = url + '/' + saved['id']
    assert client.put(record, json=update).status_code == 409
    assert client.get(record).json()['workspace_ref'] == ref
    ref['source_revision'] = 2
    assert client.put(record, json=update).json()['revision'] == saved['revision'] + 1


def test_workspace_projection_requires_matching_trial_receipt(environment):
    client, _, deps, _ = environment
    original = deps.json
    target = dict(purpose='search', target_ref='t_demo', source_revision=4, adapter_revision='postgres_1',
                  provider_id='postgres', mapping_modes=['sql'], execution_kinds=['mcp'])
    ref = dict(workspace_id='demo', ontology_id='knowledge_package_demo', purpose='search',
               target_ref='t_demo', source_revision=4)
    mismatch = True
    contexts = []

    def dependency(method, base, path, **kwargs):
        if path == '/agentic/hub/installs':
            assert kwargs['workspace'] != 'demo' and kwargs['json']['items'][0]['release_id'] == 'release_demo'
            return dict(items=[dict(status='already_installed')])
        if path == '/agentic/hub/bindings':
            return dict(items=[dict(ontology_id=ref['ontology_id'], installed_releases=[dict(deps.receipt, from_hub=True)])])
        if path.endswith('/mappings/map_demo'):
            return dict(status='tested', base_release_id='release_demo', object_digest=checked['object_digest'],
                        content_digest=checked['content_digest'])
        if path.endswith('/mappings/map_demo/status'):
            evidence = kwargs['json']['evidence']
            assert evidence['covered_objects'] == ['item'] and evidence['target_ref'] == 't_demo'
            return dict(status='verified', mapping_id='map_demo')
        if path.endswith('/evaluation-targets'):
            return {'items': [target]}
        if path.endswith('/data-source/schema'):
            return dict(target, tables=[dict(name='items', columns=['id', 'value'])])
        if path.endswith('/data-mapping/test'):
            payload = kwargs['json']
            assert payload['mapping']['objects']['item']['resource'] == 'items'
            assert kwargs['workspace'] == 'demo'
            return dict(target, ok=True, schema_match=True, checks=[dict(object='item', ok=True)],
                        effective_digest='wrong' if mismatch else payload['effective_digest'])
        if path == '/agentic/evaluation-contexts':
            contexts.append(kwargs['json'])
            assert kwargs['workspace'] == 'demo' and kwargs['json']['execution_workspace_id'] != 'demo'
            assert kwargs['headers'].get('X-Evaluation-Service-Token')
            return dict(snapshot_id='snap_demo', state='ready', target_ref=ref['target_ref'])
        if path.endswith('/mcp-calls'):
            assert kwargs['json']['tool'] == 'property_filter'
            receipt = dict(ref, snapshot_id='snap_demo', release_id='release_demo', execution_kind='mcp',
                           package_digest=deps.receipt['package_digest'],
                           provider_id='postgres', mapping_used=True, adapter_revision='postgres_1',
                           observed_fields=[dict(object='item', resource='items', field='id', source='id')], receipt_ref='ev_demo',
                           effective_digest=contexts[0]['effective_digest'])
            return dict(receipt=receipt, result=dict(items=[dict(properties={'id':'A01'})]), is_error=False)
        if path == '/agentic/evaluation-contexts/snap_demo' and method == 'DELETE':
            return {'state':'released'}
        assert not path.endswith('/data-source') and not path.endswith('/data-mapping')
        return original(method, base, path, **kwargs)

    deps.json = dependency
    source = client.post('/evaluation/api/data-sources', json=dict(name='demo', mode='workspace', workspace_ref=ref)).json()
    url = '/evaluation/api/mapping-drafts'
    draft = client.post(url, json=dict(package_ref=dict(ontology_id=ref['ontology_id'], release_id='release_demo'),
        schema_source=dict(kind='workspace', data_source_id=source['id'], workspace_ref=ref))).json()
    check = url + '/' + draft['id'] + '/checks'
    failed = run_check(client, check.removesuffix('/checks'), 1)
    assert failed['checks']['trial']['state'] == 'failed'
    mismatch = False
    checked = run_check(client, check.removesuffix('/checks'), failed['revision'])
    assert checked['checks']['trial']['state'] == 'passed'
    prep = client.post('/evaluation/api/package-preparations', json=dict(request_id='prep_demo',
        package_ref=draft['package_ref'], execution_kind='mcp', data_source_id=source['id'],
        draft_id=draft['id'], draft_revision=checked['revision']))
    assert prep.status_code == 200, prep.text
    question = dict(case_id='first', tool='property_filter', arguments=dict(queries=[dict(element_class='item',
                    return_properties=['id'])]), assertions=dict(rows=[{'id':'A01'}], row_count=1, mapping_used=True))
    cases = client.post('/evaluation/api/eval-sets', json=dict(name='demo', execution_kind='mcp', cases=[question]))
    assert cases.status_code == 200, cases.text
    started = client.post('/evaluation/api/runs', json=dict(request_id='run_demo', preparation_id=prep.json()['id'],
                                                          eval_set_id=cases.json()['id']))
    assert started.status_code == 202, started.text
    from test_evaluation import wait
    result = wait(client, started.json()['id'])
    assert result['status'] == 'completed' and result['summary']['counts']['pass'] == 1, result
    assert not deps.submissions and not deps.judge_calls
    verify = '/evaluation/api/mappings/map_demo/verify'
    assert client.post(verify, json={'run_id':result['id'], 'score':1}).status_code == 422
    assert client.post(verify, json={'run_id':result['id']}).json()['status'] == 'verified'
    target['source_revision'] += 1
    assert client.get(url + '/' + draft['id']).status_code == 409


def test_native_qa_executes_in_private_workspace_without_daily_write(environment):
    from test_evaluation import run, wait
    client, _, deps, _ = environment
    original = deps.json
    ref = dict(workspace_id='workspace_demo', ontology_id='knowledge_package_demo', purpose='business',
               target_ref='t_demo', source_revision=3)
    target = dict(purpose='business', target_ref='t_demo', source_revision=3, adapter_revision='native_1',
                  provider_id='dataagent', mapping_requirement='not_applicable', mapping_modes=[], execution_kinds=['qa'])
    calls = []
    def dependency(method, base, path, **kwargs):
        if path.endswith('/evaluation-targets'):
            return {'items':[target]}
        if path == '/agentic/evaluation-contexts':
            assert kwargs['json']['mapping'] is None and kwargs['json']['execution_kind'] == 'qa'
            calls.append(kwargs['json']['execution_workspace_id'])
            return dict(state='ready', target_ref='t_demo', snapshot_id='snap_qa')
        if path.endswith('/evaluation-contexts/snap_qa'):
            assert method == 'DELETE'
            return {'state':'released'}
        if path == '/agentic/runs':
            assert kwargs['json']['evaluation_context']['snapshot_id'] == 'snap_qa'
            assert kwargs['workspace'] == calls[0] != ref['workspace_id']
        assert not path.endswith(('/data-source', '/data-mapping'))
        return original(method, base, path, **kwargs)
    deps.json = dependency
    source = client.post('/evaluation/api/data-sources', json=dict(name='native', mode='workspace', workspace_ref=ref)).json()
    prep = client.post('/evaluation/api/package-preparations', json=dict(request_id='native_prep',
        package_ref=dict(ontology_id=ref['ontology_id'], release_id='release_demo'), data_source_id=source['id']))
    assert prep.status_code == 200, prep.text
    result = wait(client, run(client, prep.json())['id'])
    assert result['status'] == 'completed' and len(deps.submissions) == 1 and calls, result


def test_cancelled_trial_cannot_overwrite_edit(environment):
    from threading import Event
    client, _, deps, _ = environment
    entered, release = Event(), Event()
    original = deps.json
    def dependency(method, base, path, **kwargs):
        if path == '/api/v1/schema':
            return {'tables':[dict(name='items', columns=['id','value','next_value'])]}
        if path == '/api/v1/sql':
            entered.set()
            release.wait(3)
            return dict(success=True, data=[])
        return original(method, base, path, **kwargs)
    deps.json = dependency
    source = client.post('/evaluation/api/data-sources', json=dict(name='demo', mode='connection',
                         provider='nl2sql_http', connection=CONNECTION)).json()
    url = '/evaluation/api/mapping-drafts'
    draft = client.post(url, json=dict(package_ref=dict(ontology_id='knowledge_package_demo', release_id='release_demo'),
        schema_source=dict(kind='connection', data_source_id=source['id']))).json()
    record = url + '/' + draft['id']
    pending = client.post(record + '/checks', json={'revision':1}).json()
    assert entered.wait(2)
    try:
        cancel = record + '/checks/' + pending['trial']['check_id'] + '/cancel'
        for _ in range(2):
            assert client.post(cancel, json={'revision':1,'request_id':'stop'}).json()['state'] == 'cancelled'
        revision = client.get(record).json()['revision']
        edit = dict(op='set_column', object='item', field='value', table='items', column='next_value')
        assert client.patch(record, json=dict(revision=revision, edits=[edit])).status_code == 200
    finally:
        release.set()
    assert client.get(record).json()['checks']['trial']['state'] == 'stale'


def test_dataset_verification_requires_the_executing_workspace_and_adapter():
    from evaluation import mcp_cases
    from evaluation.core import digest, Failure
    mapping = dict(objects=dict(item=dict(resource='items', fields=dict(amount=dict(source='total')))))
    content = 'sha256:' + digest(mapping)
    source = dict(mode='dataset', id='dataset_demo', revision=1, effective_digest=content, object_digest='definition')
    run = dict(id='run', status='completed', context_workspace='private', source=source, execution_kind='qa',
               snapshot_id='snap', package_ref=dict(ontology_id='pkg', release_id='release'), mapping=mapping)
    version = dict(status='tested', base_release_id='release', object_digest='definition', content_digest=content)
    evidence = dict(mcp_cases.qa_receipt_target(run), mapping_used=True, receipt_ref='receipt', positive=True,
                    observed_fields=[dict(object='item', field='amount', resource='items', source='total')])
    run['cases'] = [dict(status='settled', judgement=dict(verdict='pass'), evidence=evidence)]
    assert mcp_cases.verification(run, version)['adapter_revision'] == 'nl2sql_http_1'
    for key in ('workspace_id', 'ontology_id', 'provider_id'):
        run['cases'][0]['evidence'] = {**evidence, key:'different'}
        with pytest.raises(Failure):
            mcp_cases.verification(run, version)


def test_multiple_pages_are_checked_for_overlap():
    from evaluation import mcp_cases
    from evaluation.core import Failure
    from types import SimpleNamespace
    ref = dict(workspace_id='demo', ontology_id='pkg', purpose='search', target_ref='t1', source_revision=3)
    source = dict(provider='postgres', workspace_ref=ref, target={'adapter_revision':'pg_1'}, effective_digest='digest')
    run = dict(id='run', source=source, snapshot_id='snap', package_ref={'release_id':'release'})
    pages = ['A01','A02']
    truncated = {1}
    def call(method, path, token, workspace, **kwargs):
        step = kwargs['json']['step']
        assert kwargs['json']['arguments']['offset'] == step - 1
        receipt = dict(ref, snapshot_id='snap', execution_kind='mcp', release_id='release', provider_id='postgres',
            effective_digest='digest', adapter_revision='pg_1', receipt_ref=f'ev_{step}', mapping_used=True)
        receipt['observed_fields'] = [dict(object=f'item_{step}')]
        items = [{'properties':{'id':pages[step-1]}}] if pages[step-1] else []
        return dict(result=dict(items=items), receipt=receipt, is_error=False, truncated=step in truncated)
    consumer = SimpleNamespace(call=call, traffic=lambda: {})
    case = dict(case_id='pages', steps=[dict(tool='sorted_search', arguments=dict(offset=offset),
                assertions=dict(row_count=1)) for offset in (0,1)], assertions=dict(row_count=2, unique_by=['id']))
    row = mcp_cases.definition(dict(name='demo',execution_kind='mcp', cases=[case]))['cases'][0]
    assert mcp_cases.execute(consumer, '', run, row)['judgement']['verdict'] == 'pass'
    truncated.add(2)
    assert mcp_cases.execute(consumer, '', run, row)['judgement']['verdict'] == 'fail'
    truncated.remove(2)
    pages[1] = 'A01'
    assert mcp_cases.execute(consumer, '', run, row)['judgement']['verdict'] == 'fail'
    with pytest.raises(Failure):
        mcp_cases.definition(dict(name='demo', cases=[dict(case, assertions=dict(rows=[{'id':'A01'}], unordered_by=['id']))]))
    pages[1] = None
    row['steps'][1]['assertions'] = dict(row_count=0)
    row['assertions'] = dict(row_count=1)
    result = mcp_cases.execute(consumer, '', run, row)
    assert result['judgement']['verdict'] == 'pass'
    assert result['evidence']['observed_fields'] == [dict(object='item_1')]


def test_mcp_business_error_and_unordered_composite_key():
    from types import SimpleNamespace
    from evaluation import mcp_cases
    from evaluation.core import Failure
    rows = [dict(id=1, region='A'), dict(id=1, region='B')]
    checks = dict(rows=rows, unordered_by=['region', 'id'])
    assert mcp_cases.matches(dict(rows=rows[::-1]), checks, 'rows')
    assert not mcp_cases.matches(dict(rows=rows + rows), checks, 'rows')
    assert not mcp_cases.matches(dict(rows=rows[::-1]), dict(rows=rows), 'rows')
    question = dict(case_id='boundary', tool='property_filter', arguments={}, assertions={'error_code':'INVALID_FIELD'})
    case = mcp_cases.definition(dict(name='demo', cases=[question]))['cases'][0]
    with pytest.raises(Failure):
        mcp_cases.definition(dict(name='demo', cases=[dict(question, tool='sorted_search', assertions=checks)]))
    ref = dict(workspace_id='demo', ontology_id='pkg', purpose='search', target_ref='t1', source_revision=3)
    source = dict(provider='postgres', workspace_ref=ref, target={'adapter_revision':'pg_1'}, effective_digest='digest')
    run = dict(id='run', source=source, snapshot_id='snap', package_ref={'release_id':'release'})
    receipt = dict(ref, snapshot_id='snap', execution_kind='mcp', release_id='release', provider_id='postgres',
                   effective_digest='digest', adapter_revision='pg_1', receipt_ref='ev_1', mapping_used=False)
    output = dict(receipt=receipt, is_error=True, error_type='tool_input_error', error_code='INVALID_FIELD')
    consumer = SimpleNamespace(call=lambda *args, **kwargs: output, traffic=lambda: {})
    result = mcp_cases.execute(consumer, '', run, case)
    assert result['judgement']['verdict'] == 'pass' and not result['evidence']['positive']
    output['error_type'] = 'configuration_error'
    assert mcp_cases.execute(consumer, '', run, case)['judgement']['verdict'] == 'fail'
    receipt['release_id'] = 'wrong'
    with pytest.raises(Failure):
        mcp_cases.execute(consumer, '', run, case)
