"""Synthetic end-to-end revisions on scoped task and engine requests."""
import pytest

from kb_gateway.access import Access
from conftest import da
from test_trust import as_user, token, trusted


@pytest.fixture
def task(trusted):
    with trusted('required') as client:
        client.app.state.gateway.access.put(Access('wk_kb1', 'default', owner='owner', tenant_read=True), 'owner')
        yield client


def request(client, user, session='task-1'):
    headers = as_user(token(user, session=session))
    context_path = client.app.url_path_for('put_context', session_id=session)
    revisions_path = client.app.url_path_for('revisions', session_id=session)
    selection = {'kbs': [{'kb_id': 'wk_kb1'}]}
    assert client.put(context_path, headers=headers, json=selection).status_code == 200

    def call(action, **values):
        return client.post(revisions_path, headers=headers, json=dict(kb='wk_kb1', action=action, **values))
    return call


def draft(call, scope='library'):
    row = call('find', doc='wk_d1').json()['chunks'][1]
    return dict(scope=scope, doc='wk_d1', seq=1, digest=row['digest'], effective='2025-01-01',
                basis='合成测试更新说明', replacement='离心泵上限为 0.8 MPa，使用橙色标志。')


def search(client, user, session='task-1', query='离心泵'):
    result = client.post('/v1/search', headers=as_user(token(user, session=session)),
                         json={'query':query,'kb_ids':['wk_kb1']})
    assert result.status_code == 200
    return result.json()['items'][0]['content']


def test_review_historical_and_rollback(task):
    reader = request(task, 'reader')
    owner = request(task, 'owner', 'task-2')
    pending = reader('submit', **draft(reader)).json()
    assert pending['status'] == 'pending'
    assert '0.8 MPa' not in search(task, 'reader')
    assert reader('approve', id=pending['id']).status_code == 403
    assert owner('approve', id=pending['id']).json()['status'] == 'published'
    assert '0.8 MPa' in search(task, 'another')
    assert '0.8 MPa' not in search(task, 'another', query='2024年离心泵')
    assert owner('date', effective='2024-12-31').status_code == 200
    assert '0.8 MPa' not in search(task, 'owner', 'task-2')
    assert owner('revert', id=pending['id']).status_code == 200
    assert '0.8 MPa' not in search(task, 'another')
    assert reader('list').json()['items'][0]['reverted_by'] == 'owner'


def test_overlay_is_scoped_and_check_source_version(task, providers):
    mine = request(task, 'reader')
    item = draft(mine, 'session')
    assert mine('submit', **item).status_code == 200
    assert '0.8 MPa' in search(task, 'reader')
    assert '0.8 MPa' not in search(task, 'reader', 'task-2')
    assert '0.8 MPa' not in search(task, 'another')
    assert mine('submit', **item).status_code == 409
    providers['wk'].docs['wk_d1']['_l1'] = '新标题\n\n新内容'
    assert mine('submit', **dict(item, base=1)).status_code == 409
    assert request(task, 'another', 'task-3')('list').json()['items'] == []


def test_retrieval_agrees_across_native_and_da(task, providers):
    owner = request(task, 'owner')
    item = draft(owner)
    assert owner('submit', **item).status_code == 200
    assert owner('submit', **item).status_code == 409
    headers = as_user(token('reader', actor='agent:deepanalyze', session='s1'), 'mcp-key')
    assert task.put('/v1/trust/sessions/s1', headers=headers).status_code == 200
    search_result = task.post('/v1/tools/kb_search', headers=da('wk_kb1'), json={'query':'离心泵'})
    assert '0.8 MPa' in search_result.text and '0.3 MPa' not in search_result.text
    detail = task.post('/v1/tools/expand', headers=da('wk_kb1'), json={'docId':'wk_d1'})
    assert '0.8 MPa' in detail.json()['message']
    assert '0.3 MPa' in providers['wk'].docs['wk_d1']['_l1']


def test_selection_and_caller_binding(task):
    account = request(task, 'reader')
    assert account('find', doc='d1').status_code == 400
    root='/v1/sessions/task-1/revisions'
    payload={'action':'list','kb':'wk_kb1'}
    for t in [token('reader',session='other'),token('reader',actor='agent:deepanalyze',session='task-1')]:
        assert task.post(root, headers=as_user(t), json=payload).status_code == 403
    assert task.post(root, headers=as_user(token('reader',session='task-1')),
                     json=dict(payload,kb='kb1')).status_code == 403


def test_continuing_revision_and_reject(task):
    mine = request(task, 'owner')
    item = draft(mine)
    first = mine('submit', **item).json()['id']
    target = {k:item[k] for k in ('doc','seq','digest')}
    current = mine('read', **target).json()
    assert current['current'] == item['replacement']
    assert current['heads'] == [first, 0]
    assert mine('submit', **dict(item, base=first, kind='append', replacement='新增例外条款')).status_code == 200
    assert '新增例外条款' in search(task,'reader') and '0.8 MPa' in search(task,'reader')
    other = request(task,'reader','task-2')
    head = other('read', **target).json()['heads'][0]
    pending = other('submit', **dict(item,base=head,kind='retire')).json()['id']
    assert mine('reject',id=pending).json()['status']=='rejected'
    assert '新增例外条款' in search(task,'reader')
    assert mine('submit', **dict(item,base=head,kind='retire')).status_code==200
    assert '已废止' in search(task,'reader')


def test_index_failure_and_no_native_hits(task, providers, monkeypatch):
    from kb_gateway.revisions import Revisions
    mine = request(task, 'owner')
    item = draft(mine)
    with monkeypatch.context() as ctx:
        def failed(*args):
            raise RuntimeError('synthetic index failure')
        ctx.setattr(Revisions, '_index', failed)
        with pytest.raises(RuntimeError):
            mine('submit', **item)
    assert mine('list').json()['items']==[]
    assert mine('submit', **item).status_code==200
    wk = providers['wk']
    normal = wk.handle
    def no_hits(req):
        if req.url.path == '/v1/search':
            return wk._json({'items':[]})
        return normal(req)
    monkeypatch.setattr(wk,'handle',no_hits)
    assert '0.8 MPa' in search(task,'reader',query='橙色标志')


def turn_view(client, user='owner', session='task-1', query='现在呢？'):
    path = client.app.url_path_for('turn_context', session_id=session)
    result = client.post(path, headers=as_user(token(user, session=session)), json={'query': query})
    assert result.status_code == 200
    return result.json().get('revision_context', {}).get('items', [])


def test_live_turn_follows_newer_publication_and_rollback(task):
    call = request(task, 'owner')
    request(task, 'reader', 'task-2')
    local = draft(call, 'session')
    first = call('submit', **local).json()['id']
    assert turn_view(task)[0]['id'] == first
    assert turn_view(task, 'reader', 'task-2') == []
    shared = dict(local, scope='library', replacement='合成数据：上限为 0.9 MPa')
    second = call('submit', **shared).json()['id']
    target = {k:local[k] for k in ('doc', 'seq', 'digest')}
    current = call('read', **target).json()
    assert current['heads'] == [second, first] and 'local' not in current
    assert current['current'] == shared['replacement']
    assert '0.9 MPa' in search(task, 'owner') and '0.8 MPa' not in search(task, 'owner')
    assert turn_view(task)[0]['id'] == turn_view(task, 'reader', 'task-2')[0]['id'] == second
    assert turn_view(task, query='2024年是多少？') == []
    assert call('revert', id=second).status_code == 200
    assert turn_view(task)[0]['id'] == first
    assert turn_view(task, 'reader', 'task-2') == []


def test_turn_rechecks_selection_approval_and_effective_date(task):
    call = request(task, 'reader')
    owner = request(task, 'owner', 'task-2')
    pending = call('submit', **dict(draft(call), effective='2099-01-01')).json()['id']
    assert turn_view(task, 'reader') == []
    assert owner('approve', id=pending).status_code == 200
    assert turn_view(task, 'reader') == []
    assert call('date', effective='2099-01-01').status_code == 200
    assert turn_view(task, 'reader')[0]['id'] == pending
    path = '/v1/sessions/task-1/knowledge-context'
    assert task.post(path, headers=as_user(token('reader',session='wrong')), json={'query':'测试'}).status_code == 403
    assert task.put(path, headers=as_user(token('reader',session='task-1')), json={'kbs':[]}).status_code == 200
    assert turn_view(task, 'reader') == []
