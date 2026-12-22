"""Isolation scope saved with external connections; all values are synthetic."""
from test_evaluation import environment

API = '/evaluation/api'
GRAPH = {'uri': 'bolt://service.example.net:7687', 'database': 'neo4j', 'username': 'operator_a',
         'password': 'synthetic-invalid-password', 'workspace_property': 'd2o_workspace_id',
         'workspace_value': '', 'ontology_property': 'd2o_ontology_id'}
SQL = {'url': 'https://service.example.net', 'scene': 'workspace_demo', 'evaluation_workspace_id': 'workspace_demo',
       'token': 'synthetic-invalid-token'}
PACKAGE = {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo'}


def graph_source(client, **changes):
    response = client.post(f'{API}/data-sources', json={'name': 'graph_scope_demo', 'mode': 'connection', 'provider': 'neo4j',
                                                       'connection': {**GRAPH, **changes}, 'import_data': False})
    assert response.status_code == 200, response.text
    return response.json()


def prepare(client, source, request_id='prepare_scope_demo'):
    return client.post(f'{API}/package-preparations', json={'request_id': request_id, 'workspace_id': 'workspace_demo', 'package_ref': PACKAGE,
                                                           'data_source_id': source['id']})


def scope(client, source, **values):
    return client.put(f"{API}/data-sources/{source['id']}/scope", json={'revision': source['revision'], **values})


def test_edit_graph_connection_binds_existing_scope_without_reentering_secret(environment):
    client, app, deps, cfg = environment
    source = graph_source(client)
    path = f"{API}/data-sources/{source['id']}"
    body = dict(name=source['name'], mode='connection', provider='neo4j', revision=source['revision'],
                connection={**GRAPH, 'password': '', 'workspace_value': 'workspace_demo', 'ontology_property': ''})
    assert client.put(path, json=body).status_code == 200
    current = client.get(path).json()
    assert current['secret_configured'] and 'password' not in current['connection_view']
    assert current['connection_view']['ontology_property'] == ''
    assert current['connection_view']['workspace_value'] == 'workspace_demo'
    assert client.get(f'{API}/data-sources').json()['items'][0]['workspace_id'] == 'workspace_demo'
    assert client.put(path, json=body).status_code == 409


def test_a_connection_saves_without_its_scope_but_cannot_be_evaluated_until_it_has_one(environment):
    client, app, deps, cfg = environment
    source = graph_source(client)
    response = prepare(client, source)
    assert response.status_code == 422 and response.json()['code'] == 'scope_required'
    updated = scope(client, source, workspace_value='workspace_demo')
    assert updated.status_code == 200, updated.text
    view = updated.json()
    # 只改隔离范围：密码仍保存着，修订号加一，读取结果不含密码
    assert view['connection_view']['workspace_value'] == 'workspace_demo' and view['secret_configured'] is True
    assert view['revision'] == source['revision'] + 1 and 'synthetic-invalid-password' not in updated.text
    listing = client.get(f'{API}/data-sources')
    listed = next(item for item in listing.json()['items'] if item['id'] == source['id'])
    assert listed['workspace_id'] == 'workspace_demo'
    assert 'connection' not in listed and 'connection_view' not in listed
    assert 'synthetic-invalid-password' not in listing.text
    repaired = prepare(client, source, 'prepare_scope_demo_2')
    assert repaired.status_code == 422 and repaired.json()['code'] == 'mapping_required'


def test_the_scope_is_validated_and_bound_to_the_saved_revision(environment):
    client, app, deps, cfg = environment
    source = graph_source(client, workspace_value='workspace_demo')
    assert scope(client, source, workspace_value='Invalid\nValue').status_code == 422
    assert scope(client, source, workspace_value='').json()['code'] == 'scope_required'
    assert scope(client, source, workspace_property='d2o_ontology_id').status_code == 422
    # Neo4j 数据源不接受 NL2SQL 的评测工作空间 ID
    assert scope(client, source, evaluation_workspace_id='workspace_demo').status_code == 422
    assert scope(client, source, workspace_value='workspace_next').status_code == 200
    # 用旧修订号再改：已被别人改过，拒绝
    assert scope(client, source, workspace_value='workspace_other').status_code == 409


def test_query_filters_are_not_consumer_workspace_bindings(environment):
    client, app, deps, cfg = environment
    source = graph_source(client, workspace_value='Region 01', ontology_value='catalog-A')
    item = client.get(f'{API}/data-sources').json()['items'][0]
    assert item['graph_scope'] == {**{key: GRAPH[key] for key in ('workspace_property', 'ontology_property')},
                                   'workspace_value': 'Region 01', 'ontology_value': 'catalog-A'}
    assert 'password' not in str(item) and 'username' not in str(item)
    assert scope(client, source, ontology_property='').status_code == 422
    updated = scope(client, source, workspace_value='External-02', ontology_value='')
    assert updated.status_code == 200 and updated.json()['connection_view']['ontology_value'] == ''


def test_access_is_rechecked_and_unknown_external_values_do_not_create_workspaces(environment):
    client, _, deps, _ = environment
    source = graph_source(client, workspace_value='external_region')
    assert not deps.provisioned_workspaces
    deps.workspaces['external_region'] = dict(id='external_region', purpose='evaluation')
    denied = prepare(client, source)
    assert denied.status_code == 403 and denied.json()['code'] == 'graph_scope_forbidden'
    assert not deps.provisioned_workspaces


def test_graph_filters_match_runtime_and_scheduler():
    from evaluation.run_resources import graph_range
    from evaluation.source_config import ontology_filter
    config = dict(GRAPH, workspace_value='Area 01', ontology_value='fixed')
    assert ontology_filter(config, 'package') == 'fixed'
    assert ontology_filter(config, 'package', True) == 'package'
    assert ontology_filter(dict(config, ontology_value=''), 'package') == 'package'
    assert ontology_filter(dict(config, ontology_property=''), 'package') == ''
    reader = graph_range({'provider': 'neo4j'}, config, 'Area 01', 'package')
    writer = graph_range({'provider': 'neo4j', 'import_data': True}, config, 'Area 01', 'fixed')
    assert reader.conflicts(writer)


def test_solver_read_scope_without_ontology_still_checks_the_workspace(monkeypatch):
    from unittest.mock import MagicMock
    from evaluation.graph_import import GraphImports
    from neo4j import GraphDatabase
    store, driver = MagicMock(), MagicMock()
    monkeypatch.setattr(GraphDatabase, 'driver', driver)
    session = driver.return_value.__enter__.return_value.session.return_value.__enter__.return_value
    query = session.begin_transaction.return_value.__enter__.return_value.run
    query.return_value.single.return_value = {'total': 0}
    store.decrypt.return_value = dict(GRAPH, workspace_value='region', ontology_property='')
    graph = GraphImports(store)
    assert graph.existing_nodes({'connection': 'opaque'}, 'package') == 0
    assert query.call_args.kwargs == {'workspace': 'region'}
    assert 'node.`d2o_workspace_id` = $workspace' in query.call_args.args[0]
    assert '$ontology' not in query.call_args.args[0]
    for explicit in ('', 'fixed'):
        store.decrypt.return_value = dict(GRAPH, workspace_value='region', ontology_value=explicit)
        assert graph.existing_nodes({'connection': 'opaque'}, 'package') == 0
        assert query.call_args.kwargs == {'workspace': 'region', 'ontology': explicit or 'package'}


def test_blank_and_inconsistent_graph_scope_is_never_used_for_a_query(environment):
    client, _, _, _ = environment
    for provider in ('neo4j', 'hugegraph'):
        for change in ({'workspace_property': 'invalid field'}, {'ontology_property': '', 'ontology_value': 'unused'},
                       {'ontology_property': 'd2o_workspace_id'}):
            result = client.post(f'{API}/data-sources', json=dict(name='invalid_scope', mode='connection',
                provider=provider, connection={**GRAPH, 'workspace_value': 'region', **change}))
            assert result.status_code == 422 and result.json()['code'] in ('invalid_identifier', 'connection_invalid')
    source = graph_source(client, workspace_value='   ')
    assert prepare(client, source).json()['code'] == 'scope_required'
    result = client.post(f'{API}/mapping-drafts', json=dict(package_ref=PACKAGE, family_name='missing_scope',
        schema_source=dict(kind='connection', data_source_id=source['id'])))
    assert result.status_code == 422 and result.json()['code'] == 'scope_required'


def test_graph_import_keeps_requiring_an_ontology_scope(environment):
    client, app, deps, cfg = environment
    uploaded = client.post(f'{API}/inputs', files={'file': ('items.csv', b'id,value\nitem_0001,2\n', 'text/csv')}).json()
    response = client.post(f'{API}/data-sources', json={'name': 'graph_import_demo', 'mode': 'connection', 'provider': 'neo4j',
                                                       'connection': GRAPH, 'import_data': True,
                                                       'input_ids': [uploaded['id']]})
    assert response.status_code == 200, response.text
    result = scope(client, response.json(), workspace_value='workspace_demo', ontology_property='')
    assert result.status_code == 422 and result.json()['code'] == 'graph_scope_required'
    assert scope(client, response.json(), workspace_value='workspace_demo', ontology_value='fixed').status_code == 422
    assert scope(client, response.json(), workspace_value='unknown_workspace').status_code == 409


def test_only_external_connections_have_a_scope(environment):
    client, app, deps, cfg = environment
    source = client.post(f'{API}/data-sources', json={'name': 'none_demo', 'mode': 'none'}).json()
    response = client.put(f"{API}/data-sources/{source['id']}/scope", json={'revision': source['revision'], 'workspace_value': 'workspace_demo'})
    assert response.status_code == 422 and response.json()['code'] == 'scope_unsupported'


def test_an_nl2sql_connection_keeps_its_scope_and_secret_when_edited_later(environment):
    client, app, deps, cfg = environment
    connection = {**SQL, 'evaluation_workspace_id': ''}
    payload = {'name': 'sql_scope_demo', 'mode': 'connection', 'provider': 'nl2sql_http', 'connection': connection}
    saved = client.post(f'{API}/data-sources', json=payload)
    assert saved.status_code == 200, saved.text
    source = saved.json()
    updated = scope(client, source, evaluation_workspace_id='workspace_sql_demo')
    assert updated.status_code == 200, updated.text
    # 之后在数据源编辑页保存其他修改：评测工作空间 ID 与已保存的凭据都沿用
    edited = {**payload, 'name': 'sql_scope_renamed', 'revision': updated.json()['revision'],
              'connection': {**{k: v for k, v in connection.items() if k != 'token'}, 'evaluation_workspace_id': 'workspace_sql_demo'}}
    response = client.put(f"{API}/data-sources/{source['id']}", json=edited)
    assert response.status_code == 200, response.text
    view = client.get(f"{API}/data-sources/{source['id']}").json()
    assert view['connection_view']['evaluation_workspace_id'] == 'workspace_sql_demo' and view['secret_configured'] is True
