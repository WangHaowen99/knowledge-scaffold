"""Concurrency tests use only synthetic packages and dependency responses."""
import posixpath
import threading

from fastapi.testclient import TestClient

from evaluation.api import create_app
from evaluation.core import Config, Identity, digest
from evaluation.run_resources import run_resources
from test_evaluation import environment, synthetic_package, wait


def test_same_account_three_running_fourth_queued_and_auto_dispatch(environment):
    client, app, deps, cfg = environment
    original = deps.json
    first_remote = {}
    submitted = []
    finished = threading.Event()

    def hold(method, base, path, **kwargs):
        if path == '/agentic/runs' and method == 'POST':
            submitted.append(kwargs['json']['arguments'])
        if path.startswith('/agentic/runs/') and method == 'GET':
            if path == first_remote.get('path') and finished.is_set():
                return {'status':'completed','result':{'content':'2'}}
            return {'status':'running'}
        return original(method, base, path, **kwargs)

    deps.json = hold
    app.state.engine.task_limit = 3
    app.state.engine.queue_limit = 1
    cases = client.post('/evaluation/api/eval-sets', json={'name':'Synthetic set','cases':[{'question':'Synthetic question'}]}).json()
    requests = []
    for number in range(5):
        package, release = f'package_demo_{number}', f'release_demo_{number}'
        raw = synthetic_package(package=package)
        deps.releases[release] = raw, dict(deps.receipt, ontology_id=package, release_id=release, package_digest=digest(raw))
        deps.workspaces[f'workspace_demo_{number}'] = {'id':f'workspace_demo_{number}','name':'Synthetic','role':'admin','members':[]}
        prepared = client.post('/evaluation/api/package-preparations', json={
            'request_id':f'prep_demo_{number}', 'workspace_id':f'workspace_demo_{number}', 'package_ref':{'ontology_id':package,'release_id':release}})
        assert prepared.status_code == 200, prepared.text
        requests.append(dict(request_id=f'run_demo_{number}', preparation_id=prepared.json()['id'], eval_set_id=cases['id'], concurrency=1))
    runs = [client.post('/evaluation/api/runs', json=value).json() for value in requests[:4]]
    for run in runs[:3]:
        wait(client, run['id'], ('running',))
    queued = runs[3]
    assert queued['status'] == 'queued' and queued['queue']['position'] == 1 and queued['queue']['reason'] == 'capacity'
    assert client.get('/evaluation/api/task-capacity').json() == {
        'running':3,'limit':3,'queued':1,'queue_limit':1,'reconciling':0,'cases':{'in_flight':3,'limit':128,'waiting_tasks':0},'mine':{'running':3,'queued':1}}
    other = {'Authorization':'Bearer synthetic-user-b'}
    assert client.get('/evaluation/api/task-capacity', headers=other).json()['mine'] == {'running':0,'queued':0}
    assert client.get(f"/evaluation/api/runs/{queued['id']}", headers=other).status_code == 404
    assert client.post('/evaluation/api/runs', json=requests[3]).json()['id'] == queued['id']
    assert client.post('/evaluation/api/runs', json=requests[4]).json()['code'] == 'evaluation_queue_full'
    duplicate = dict(requests[0],request_id='run_duplicate')
    assert client.post('/evaluation/api/runs', json=duplicate).json()['code'] == 'package_run_active'
    owner = Identity(cfg,deps).verify('synthetic-user-a')
    for _ in range(200):
        submission = deps.submissions.get(runs[0]['id']+'-0-t0')
        if submission:
            first_remote['path'] = posixpath.join('/agentic/runs', submission['run_id'])
            break
        threading.Event().wait(.01)
    assert first_remote
    assert {item['selected_ontology_id'] for item in submitted} <= {'package_demo_0','package_demo_1','package_demo_2'}
    assert all(item['selected_ontology_version'] == '0.1.1' for item in submitted)
    assert app.state.store.get(owner,queued['id'])['cases'][0]['status'] == 'pending'
    finished.set()
    wait(client, runs[0]['id'], ('completed',))
    wait(client, queued['id'], ('running',))
    fifth = client.post('/evaluation/api/runs', json=requests[4]).json()
    stopped = client.post(f"/evaluation/api/runs/{fifth['id']}/cancel").json()
    assert stopped['status'] == 'cancelled'
    assert fifth['id']+'-0' not in deps.submissions


def test_graph_writer_blocks_potential_read_overlap_across_accounts(environment):
    _, app, _, _ = environment
    store = app.state.store

    def resources(owner, package, workspace, prop, writes):
        connection = store.encrypt({'uri':'bolt://graph.example.net', 'workspace_property':prop,
                                    'workspace_value':workspace,'ontology_property':'ontology_scope'})
        return run_resources(store,owner,{'package_ref':{'ontology_id':package},
            'source':{'mode':'connection','provider':'neo4j','connection':connection,'import_data':writes}})

    writer = resources('owner_a','package_a','workspace_a','write_scope',True)
    reader = resources('owner_b','package_a','workspace_b','read_scope',False)
    independent = resources('owner_b','package_b','workspace_b','read_scope',False)
    same_workspace = resources('owner_b','package_b','workspace_a','read_scope',False)
    assert writer.conflict(reader) == 'graph'
    assert writer.conflict(independent) == ''
    assert writer.conflict(same_workspace) == 'workspace'


def test_restart_requires_queue_reauthorization_and_preserves_remote_reservation(environment):
    _, app, deps, cfg = environment
    owner = Identity(cfg,deps).verify('synthetic-user-a')
    store = app.state.store
    app.state.engine.task_limit = 1
    base = dict(source={'mode':'none'},run_type='data',created_at=1)
    hit = store.create(owner,'runs',dict(base,status='running',package_ref={'ontology_id':'package_a'},
                                         cases=[{'status':'executing','remote_id':'remote_demo'}]))
    waiting = store.create(owner,'runs',dict(base,status='queued',package_ref={'ontology_id':'package_b'},
                                             cases=[{'status':'pending'}]))
    cfg.max_concurrent_tasks = '1'
    # Seed persisted state without sharing the first app's file lock.
    target = cfg.data_dir / 'restart'
    target.mkdir()
    store.backup(target / 'evaluation.sqlite')
    resumed = create_app(Config(**dict(vars(cfg),data_dir=target)),deps)
    with TestClient(resumed,headers={'Authorization':'Bearer synthetic-user-a'}) as client:
        capacity = client.get('/evaluation/api/task-capacity').json()
        assert (capacity['running'],capacity['reconciling'],capacity['queued']) == (1,1,0)
        row = client.get(f"/evaluation/api/runs/{waiting['id']}").json()
        assert row['status'] == 'waiting_auth' and row['error']['code'] == 'service_restarted'
        assert client.post(f"/evaluation/api/runs/{waiting['id']}/resume",json={}).json()['status'] == 'queued'
        assert client.get(f"/evaluation/api/runs/{hit['id']}").json()['status'] == 'interrupted'


def test_cancelling_worker_keeps_slot_until_consumer_settles(environment):
    client, app, deps, cfg = environment
    original = deps.json
    cancel_sent, confirmed = threading.Event(), threading.Event()

    def hold(method, base, path, **kwargs):
        if path.startswith('/api/packages/') and kwargs.get('token') == 'synthetic-user-b':
            return original(method, base, path, **{**kwargs, 'token':'synthetic-user-a'})
        if path.startswith('/agentic/runs/'):
            if method == 'POST' and path.endswith('/cancel'):
                cancel_sent.set()
                return {'status':'cancelling'}
            if method == 'GET':
                return {'status':'cancelled' if confirmed.is_set() else 'running'}
        return original(method, base, path, **kwargs)

    deps.json = hold
    app.state.engine.task_limit = 1
    first_owner = Identity(cfg,deps).verify('synthetic-user-a')
    second_owner = Identity(cfg,deps).verify('synthetic-user-b')
    package = dict(deps.receipt)
    cases = [{'question':'Synthetic question','reference':'','status':'pending'}]

    def seed(owner):
        return app.state.store.create(owner,'runs',{'status':'interrupted','package_ref':package,
            'cases':cases,'source':{'mode':'none'},'run_type':'data','concurrency':1,
            'judge':app.state.engine.judge.profile(owner=owner)})['id']

    first, second = seed(first_owner), seed(second_owner)
    other = {'Authorization':'Bearer synthetic-user-b'}
    assert client.post(f'/evaluation/api/runs/{first}/resume',json={}).status_code == 200
    wait(client,first,('running',))
    for _ in range(200):
        if deps.submissions: break
        threading.Event().wait(.01)
    assert deps.submissions
    assert client.post(f'/evaluation/api/runs/{second}/resume',json={},headers=other).json()['status'] == 'queued'
    assert client.post(f'/evaluation/api/runs/{first}/cancel',json={}).json()['status'] == 'cancelling'
    assert cancel_sent.wait(3)
    try:
        capacity = client.get('/evaluation/api/task-capacity',headers=other).json()
        assert capacity['running'] == 1 and capacity['queued'] == 1
        assert capacity['mine'] == {'running':0,'queued':1}
        assert second+'-0-t0' not in deps.submissions
    finally:
        confirmed.set()
    assert wait(client,first)['status'] == 'cancelled'
    for _ in range(200):
        if second+'-0-t0' in deps.submissions: break
        threading.Event().wait(.01)
    assert second+'-0-t0' in deps.submissions


def test_case_capacity_is_shared_and_handed_to_the_next_waiting_round():
    from evaluation.case_scheduler import CaseScheduler

    order = []
    release = {name:threading.Event() for name in ('a','b')}
    entered = threading.Event()
    scheduler = CaseScheduler(threading.RLock(),1)

    def work(name,index):
        order.append((name,index))
        entered.set()
        assert release[name].wait(5)

    try:
        first = scheduler.submit('a',range(4),4,lambda i:work('a',i),lambda i:False)
        assert entered.wait(3)
        second = scheduler.submit('b',range(2),2,lambda i:work('b',i),lambda i:False)
        with scheduler.guard:
            assert scheduler.status('b') == {'reason':'case_capacity'}
            assert scheduler.capacity() == {'in_flight':1,'limit':1,'waiting_tasks':1}
        release['a'].set()
        for result in first[:2]:
            result.result(timeout=3)
        second_started = threading.Event()
        for _ in range(100):
            if ('b',0) in order: break
            second_started.wait(.01)
        assert order == [('a',0),('a',1),('b',0)]
        scheduler.cancel_pending('a')
        release['b'].set()
        for result in first+second:
            result.result(timeout=3)
        assert order == [('a',0),('a',1),('b',0),('b',1)]
        assert scheduler.capacity() == {'in_flight':0,'limit':1,'waiting_tasks':0}
    finally:
        for event in release.values(): event.set()
        scheduler.close()
        scheduler.pool.shutdown(wait=True)


def test_exhausted_capacity_returns_unsettled_round_for_reconciliation():
    from evaluation.case_scheduler import CaseScheduler

    scheduler = CaseScheduler(threading.RLock(),1)
    try:
        executed = []
        broken = scheduler.submit('first',range(2),1,executed.append,lambda i:True)
        for result in broken:
            result.result(timeout=3)
        assert executed == [0]
        waiting = scheduler.submit('second',[0],1,lambda i:None,lambda i:False)
        assert scheduler.capacity() == {'in_flight':1,'limit':1,'waiting_tasks':1}
        assert not waiting[0].done()
        settled = scheduler.submit('first',[0],1,lambda i:None,lambda i:False)
        settled[0].result(timeout=3)
        waiting[0].result(timeout=3)
        assert scheduler.capacity() == {'in_flight':0,'limit':1,'waiting_tasks':0}
    finally:
        scheduler.close()
        scheduler.pool.shutdown(wait=True)
