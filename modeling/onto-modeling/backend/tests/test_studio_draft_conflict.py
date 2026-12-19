"""草稿覆盖保护：所有数据为合成数据，不涉及外部服务。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import urljoin


from app.services import studio
from tests.test_i1_studio_entries import api  # noqa: F401


def setup_entry(client, pid):
    created = client.post(f'/api/v1/projects/{pid}/studio/entries', json={'kind': 'object', 'name': 'demo_item'})
    assert created.status_code == 201
    url = f'/api/v1/projects/{pid}/studio/entries/object:demo_item'
    current = client.get(url).json()
    return url, current


def payload(revision, tag, text):
    return {'base_revision': revision, 'expected_draft_update_tag': tag, 'content': text}


def test_concurrent_drafts_one_winner_and_safe_continuation(api):
    client, pid, _ = api
    url, current = setup_entry(client, pid)
    draft_url = urljoin(f'{url}/', 'draft')
    gate = Barrier(2)
    def write(text):
        gate.wait()
        return client.put(draft_url, json=payload(current['revision'], None, text))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ['合成甲', '合成乙']))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(r.json()['draft'] for r in results if r.status_code == 200)
    assert next(r.json()['code'] for r in results if r.status_code == 409) == 'draft_update_conflict'
    assert client.get(draft_url).json()['draft']['content'] == winner['content']
    next_write = client.put(draft_url, json=payload(current['revision'], winner['draft_update_tag'], '合成后续'))
    assert next_write.status_code == 200
    assert next_write.json()['draft']['draft_update_tag'] != winner['draft_update_tag']
    assert client.get(url).json()['revision'] == current['revision']


def test_stale_tag_cannot_submit_discard_or_save_raw(api):
    client, pid, root = api
    url, current = setup_entry(client, pid)
    draft_url = urljoin(f'{url}/', 'draft')
    response = client.put(draft_url, json=payload(current['revision'], None, '合成草稿'))
    tag = response.json()['draft']['draft_update_tag']
    before = (root / current['path']).read_bytes()
    for method, path, body in [
        ('POST', urljoin(draft_url, 'submit'), {'expected_draft_update_tag': None}),
        ('DELETE', draft_url, {'expected_draft_update_tag': None}),
        ('PUT', f'/api/v1/projects/{pid}/files/content', {'path': current['path'], 'content': '合成覆盖', 'base_revision': current['revision'], 'expected_draft_update_tag': None}),
    ]:
        rejected = client.request(method, path, json=body)
        assert rejected.status_code == 409
        assert rejected.json()['code'] == 'draft_update_conflict'
    assert (root / current['path']).read_bytes() == before
    assert client.get(draft_url).json()['draft']['draft_update_tag'] == tag


def test_missing_tag_old_baseline_and_recreated_draft(api):
    client, pid, _ = api
    url, current = setup_entry(client, pid)
    draft_url = urljoin(f'{url}/', 'draft')
    assert client.put(draft_url, json={'content': '合成内容'}).status_code == 428
    old = client.put(draft_url, json=payload('outdated-formal-revision', None, '合成内容'))
    assert old.status_code == 409 and old.json()['details']['draft_state'] == 'stale'
    first = client.put(draft_url, json=payload(current['revision'], None, '合成甲')).json()['draft']
    assert client.request('DELETE', draft_url, json={'expected_draft_update_tag': first['draft_update_tag']}).status_code == 204
    second = client.put(draft_url, json=payload(current['revision'], None, '合成乙')).json()['draft']
    assert first['draft_update_tag'] != second['draft_update_tag']
    assert client.put(draft_url, json=payload(current['revision'], first['draft_update_tag'], '合成旧客户端')).status_code == 409


def test_legacy_draft_tag_is_stable_and_old_client_rejected(api):
    client, pid, _ = api
    url, current = setup_entry(client, pid)
    draft_url = urljoin(f'{url}/', 'draft')
    studio._save(pid, 'drafts', {current['path']: {'content': '合成旧格式草稿', 'base_revision': current['revision'], 'updated_at': 1}})
    first = client.get(draft_url).json()['draft']
    second = client.get(draft_url).json()['draft']
    assert first['draft_update_tag'] == second['draft_update_tag']
    assert client.put(draft_url, json={'content': '合成覆盖'}).status_code == 428
