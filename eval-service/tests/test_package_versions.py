"""Chosen release and evaluation snapshot versions; packages, identities and data are synthetic."""
from test_evaluation import environment, preparation, run, wait


def dataset(client, content, name):
    uploaded = client.post('/evaluation/api/inputs', files={'file': ('items.csv', content, 'text/csv')}).json()
    return client.post('/evaluation/api/data-sources', json={'name': name, 'mode': 'dataset', 'input_ids': [uploaded['id']]}).json()


def prepare(client, source, request_id):
    response = client.post('/evaluation/api/package-preparations', json={
        'request_id': request_id, 'package_ref': {'ontology_id': 'knowledge_package_demo', 'release_id': 'release_demo'},
        'data_source_id': source['id']})
    assert response.status_code == 200, response.text
    return response.json()


def test_same_mapping_reuses_release_without_writing_snapshots(environment, monkeypatch):
    client, app, deps, cfg = environment
    source = dataset(client, b'id,value\nitem_0001,2\n', 'Synthetic dataset')
    independent = prepare(client, source, 'prepare_independent')
    assert independent['package_ref']['release_id'] == 'release_demo' and not deps.requests
    second = prepare(client, source, 'prepare_second')
    assert second['package_ref'] == independent['package_ref'] and not deps.requests


def test_runs_record_the_chosen_release_next_to_the_snapshot_that_ran(environment, monkeypatch):
    client, app, deps, cfg = environment
    # Synthetic deployment settings pass configuration preflight; the unavailable database stops execution.
    cfg.sql_config = '{"host":"127.0.0.1","port":1,"connect_timeout":1}'
    cfg.nl2sql_url = 'https://service.example.net/evaluation/api/nl2sql'
    import pymysql
    def unavailable(**kwargs):
        raise OSError('Synthetic unavailable database')
    monkeypatch.setattr(pymysql, 'connect', unavailable)
    prep = prepare(client, dataset(client, b'id,value\nitem_0001,2\n', 'Synthetic dataset'), 'prepare_snapshot')
    record = run(client, prep)
    assert record['base_ref']['version'] == '0.1.1' and record['base_ref']['release_id'] == 'release_demo'
    expected = 'release'
    assert record['package_ref']['kind'] == expected
    assert record['package_ref']['version'] == record['base_ref']['version']
    # The stub has no evaluation database, so the dataset import stops the run; versions are recorded regardless.
    result = wait(client, record['id'])
    assert result['base_ref']['version'] == '0.1.1'
    assert result['package_ref']['kind'] == expected
    listed = client.get('/evaluation/api/runs').json()['items'][0]
    assert listed['base_ref']['version'] == '0.1.1' and listed['package_ref']['kind'] == expected


def test_legacy_preparation_is_readable_but_cannot_start_a_new_data_run(environment):
    client, app, deps, _ = environment
    owner = client.get('/evaluation/api/session').json()['subject']
    preparation = app.state.store.create(owner, 'preparations', dict(status='ready', intent={},
        base=deps.receipt, package_ref=deps.receipt, source={'mode': 'connection'}, mapping=None))
    assert client.get(f"/evaluation/api/package-preparations/{preparation['id']}").status_code == 200
    response = client.post('/evaluation/api/runs', json=dict(request_id='fresh', preparation_id=preparation['id'], eval_set_id='set'))
    assert response.status_code == 422 and response.json()['code'] == 'mapping_required'
    assert not deps.submissions and not deps.requests


def test_completed_legacy_publication_returns_same_receipt_without_new_writes(environment):
    from evaluation.core import digest
    client, app, deps, _ = environment
    owner = client.get('/evaluation/api/session').json()['subject']
    base = deps.receipt
    mapping = {'objects': {'item': {'resource': 'items'}}}
    prep = app.state.store.create(owner, 'preparations', dict(status='ready', base=base, mapping=mapping))
    intent = dict(request_id='historical', ontology_id=base['ontology_id'], base_release_id=base['release_id'],
                  base_digest=base['package_digest'], input_digest=digest([base['package_digest'], mapping]),
                  kind='release', change_type='mapping_update')
    receipt = dict(base, release_id='historical_release', version='0.1.2')
    app.state.store.create(owner, 'publications', dict(status='committed', intent=intent, receipt=receipt),
                           'historical', identity=intent)
    args = dict(request_id='historical', preparation_id=prep['id'])
    path = '/evaluation/api/package-publications'
    assert client.post(path, json=args).json() == receipt
    assert client.post(path, json=dict(args, request_id='fresh')).status_code == 410
    app.state.store.save(owner, prep['id'], dict(prep, mapping={'objects': {}}))
    assert client.post(path, json=args).status_code == 409
    assert not deps.requests


def test_runs_without_mapping_change_run_the_chosen_release(environment):
    client, app, deps, cfg = environment
    record = run(client, preparation(client))
    assert record['base_ref']['release_id'] == record['package_ref']['release_id'] == 'release_demo'
    assert record['package_ref']['kind'] == 'release'
    assert deps.requests == {}


def test_runs_recorded_before_base_ref_show_the_release_kept_by_their_preparation(environment, monkeypatch):
    client, app, deps, cfg = environment
    cfg.sql_config = '{"host":"mysql.example.net"}'
    cfg.nl2sql_url = 'https://service.example.net/evaluation/api/nl2sql'
    import pymysql
    def unavailable(**kwargs):
        raise OSError('Synthetic unavailable database')
    monkeypatch.setattr(pymysql, 'connect', unavailable)
    prep = prepare(client, dataset(client, b'id,value\nitem_0001,2\n', 'Synthetic dataset'), 'prepare_legacy')
    record = run(client, prep)
    wait(client, record['id'])
    owner = client.get('/evaluation/api/session').json()['subject']
    store = app.state.store
    legacy = {k: v for k, v in store.get(owner, record['id'], 'runs').items() if k not in ('id', 'revision', 'base_ref')}
    store.save(owner, record['id'], legacy)
    assert client.get('/evaluation/api/runs').json()['items'][0]['base_ref']['version'] == '0.1.1'
    assert client.get(f"/evaluation/api/runs/{record['id']}").json()['base_ref']['version'] == '0.1.1'
    # Display only: the stored run keeps its original shape.
    assert 'base_ref' not in store.get(owner, record['id'], 'runs')
