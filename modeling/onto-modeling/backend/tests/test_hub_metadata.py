"""Fixed Hub metadata proxies, tested with synthetic loopback responses only."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import posixpath
from pathlib import Path
import tempfile
import threading
import urllib.parse

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from app.routers import hub_packages as routes
from app.services import auth
from app.services.workspace import WorkspaceError


PACKAGE_ID = 'ontology_demo'
RELEASE_ID = 'release_demo'
USER_TOKEN = 'synthetic-user-token'
SERVICE_TOKEN = 'synthetic-service-token'
ISSUER = 'https://service.example.net'
AUTH = {'Authorization': 'Bearer ' + USER_TOKEN}
PROXY_ROOT = posixpath.join('/api/v1/hub/package-metadata', PACKAGE_ID)
UPSTREAM_ROOT = posixpath.join('/api/package-metadata', PACKAGE_ID)


def _proxy_path(*segments, query=''):
    base = posixpath.join(PROXY_ROOT, *segments)
    return f'{base}?{query}' if query else base


def _upstream_path(*segments, query=''):
    base = posixpath.join(UPSTREAM_ROOT, *segments)
    return f'{base}?{query}' if query else base


@pytest.fixture
def metadata_proxy(monkeypatch):
    responses = {}
    requests = []

    class SyntheticHub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append({
                'path': self.path,
                'authorization': self.headers.get('Authorization'),
                'service_token': self.headers.get('X-Hub-Service-Token'),
            })
            status, body, headers = responses.get(
                self.path, (500, {'code': 'unexpected_synthetic_path'}, {}))
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/octet-stream' if isinstance(body, bytes) else 'application/json')
            if not any(key.lower() == 'content-length' for key in headers):
                self.send_header('Content-Length', str(len(raw)))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), SyntheticHub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv('ONTO_HUB_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('ONTO_HUB_SERVICE_TOKEN', SERVICE_TOKEN)
    monkeypatch.delenv('ONTO_HUB_MAX_DOWNLOAD_BYTES', raising=False)
    monkeypatch.setattr(auth, 'ENABLED', True)
    monkeypatch.setattr(auth, 'verify_access_token', lambda token: (
        {'sub': 'operator_a', 'iss': ISSUER} if token == USER_TOKEN else None))

    app = FastAPI()
    app.include_router(routes.router)

    @app.exception_handler(WorkspaceError)
    async def workspace_error(request, exc):
        return JSONResponse({'error': str(exc), 'code': exc.code}, status_code=exc.status)

    try:
        with TestClient(app) as client:
            yield client, responses, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


@pytest.fixture
def download_folders(monkeypatch, tmp_path):
    original = tempfile.mkdtemp
    folders = []

    def tracked_mkdtemp(*args, **kwargs):
        kwargs['dir'] = tmp_path
        folder = Path(original(*args, **kwargs))
        folders.append(folder)
        return str(folder)

    monkeypatch.setattr(routes.tempfile, 'mkdtemp', tracked_mkdtemp)
    return folders


def test_changes_fixed_url_user_token_response_whitelist_and_pagination(metadata_proxy):
    client, responses, requests = metadata_proxy
    upstream = _upstream_path('changes', query='offset=3&limit=1')
    counts = {'added': 1, 'deleted': 0, 'modified': 1, 'unchanged': 2}
    responses[upstream] = (200, {
        'items': [{
            'ontology_id': PACKAGE_ID,
            'release_id': RELEASE_ID,
            'name': 'knowledge_package_demo',
            'filename': 'knowledge_package_demo.zip',
            'version': '0.1.2',
            'kind': 'release',
            'source_service': 'modeling',
            'change_type': 'modeling_content',
            'base_release_id': 'release_base',
            'base_digest': 'b' * 64,
            'package_digest': 'c' * 64,
            'size': 123,
            'committed_at': '2026-01-02T00:00:00+00:00',
            'published_at': '2026-01-02T00:00:00+00:00',
            'publisher': {'issuer': ISSUER, 'sub': 'operator_a', 'private': 'drop'},
            'previous_release_id': 'release_previous',
            'previous_version': '0.1.1',
            'summary_text': 'Synthetic change summary',
            'summary': {
                'files': {**counts, 'private': 'drop'},
                'categories': {'objects': {**counts, 'private': 'drop'}},
                'affected_categories': ['objects'],
                'private': 'drop',
            },
            'internal_request_id': 'drop',
            'storage_path': 'drop',
        }],
        'total': 8,
        'offset': 3,
        'limit': 1,
        'next_offset': 4,
        'storage_root': 'drop',
    }, {})

    response = client.get(_proxy_path('changes'), params={
        'offset': 3, 'limit': 1, 'not_defined': 'not-forwarded'}, headers=AUTH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {'items', 'total', 'offset', 'limit', 'next_offset'}
    assert body['next_offset'] == 4
    row = body['items'][0]
    assert set(row) == {
        'ontology_id', 'release_id', 'name', 'filename', 'version', 'kind',
        'source_service', 'change_type', 'base_release_id', 'base_digest',
        'package_digest', 'size', 'committed_at', 'published_at', 'publisher',
        'previous_release_id', 'previous_version', 'previous', 'base', 'summary_text',
        'summary_source', 'summary_status', 'summary', 'summary_points', 'iteration_commits'}
    assert row['base_release_id'] == 'release_base'
    assert row['base_digest'] == 'b' * 64
    assert row['previous_release_id'] == 'release_previous'
    assert row['previous_version'] == '0.1.1'
    assert row['publisher'] == {'issuer': ISSUER, 'sub': 'operator_a'}
    assert row['summary_text'] == 'Synthetic change summary'
    assert row['summary'] == {
        'files': counts,
        'categories': {'objects': counts},
        'affected_categories': ['objects'],
    }
    assert requests == [{
        'path': upstream,
        'authorization': 'Bearer ' + USER_TOKEN,
        'service_token': SERVICE_TOKEN,
    }]
    assert SERVICE_TOKEN not in response.text


def test_single_change_preserves_previous_and_base_navigation_metadata(metadata_proxy):
    client, responses, requests = metadata_proxy
    upstream = _upstream_path('changes', RELEASE_ID)
    counts = {'added': 0, 'deleted': 0, 'modified': 1, 'unchanged': 1}
    responses[upstream] = (200, {
        'ontology_id': PACKAGE_ID, 'release_id': RELEASE_ID,
        'name': 'knowledge_package_demo', 'filename': 'package.zip',
        'version': '0.1.2', 'kind': 'release', 'source_service': 'modeling',
        'change_type': 'modeling_content', 'base_release_id': 'release_base',
        'base_digest': 'b' * 64, 'package_digest': 'c' * 64, 'size': 100,
        'committed_at': '2026-01-02T00:00:00+00:00',
        'published_at': '2026-01-02T00:00:00+00:00',
        'publisher': {'issuer': ISSUER, 'sub': 'operator_a'},
        'previous_release_id': 'release_previous', 'previous_version': '0.1.1',
        'previous': {'version': '0.1.1', 'release_id': 'release_previous',
                     'package_digest': 'a' * 64, 'published_at': '2026-01-01T00:00:00+00:00',
                     'publisher': {'issuer': ISSUER, 'sub': 'operator_a'}},
        'base': {'version': '0.1.0', 'release_id': 'release_base',
                 'package_digest': 'b' * 64, 'published_at': '2026-01-01T00:00:00+00:00',
                 'publisher': {'issuer': ISSUER, 'sub': 'operator_a'}},
        'summary_text': 'Synthetic summary',
        'summary': {'files': counts, 'categories': {}, 'affected_categories': ['objects']},
        'summary_points': [{'path': 'objects/object_demo.md', 'category': 'objects',
                            'status': 'modified', 'aspects': ['「对象描述」章节'],
                            'text': '调整对象 object_demo的「对象描述」章节', 'private': 'drop'}],
        'internal_path': 'drop',
    }, {})

    response = client.get(_proxy_path('changes', RELEASE_ID), headers=AUTH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body['previous']['release_id'] == 'release_previous'
    assert body['previous']['publisher']['sub'] == 'operator_a'
    assert body['base']['version'] == '0.1.0'
    assert body['base']['package_digest'] == 'b' * 64
    assert body['summary_points'] == [{'path': 'objects/object_demo.md', 'category': 'objects',
                                      'status': 'modified', 'aspects': ['「对象描述」章节'],
                                      'text': '调整对象 object_demo的「对象描述」章节'}]
    assert 'internal_path' not in body
    assert requests[0]['path'] == upstream


def synthetic_file_item():
    return {
        'path': 'objects/object_demo.md',
        'category': 'objects',
        'status': 'modified',
        'before': {'size': 8, 'digest': 'a' * 64, 'storage_path': 'drop'},
        'after': {'size': 9, 'digest': 'b' * 64, 'storage_path': 'drop'},
        'is_text': True,
        'private': 'drop',
    }


def public_file_item():
    return {
        'path': 'objects/object_demo.md',
        'category': 'objects',
        'status': 'modified',
        'before': {'size': 8, 'digest': 'a' * 64},
        'after': {'size': 9, 'digest': 'b' * 64},
        'is_text': True,
    }


def test_file_listings_use_fixed_filters_and_filter_nested_fields(metadata_proxy):
    client, responses, requests = metadata_proxy
    change_upstream = _upstream_path(
        'changes', RELEASE_ID, 'files',
        query='offset=2&limit=5&status=modified&category=objects&query=%E5%AF%B9%E8%B1%A1%26demo')
    release_upstream = _upstream_path(
        'releases', RELEASE_ID, 'files',
        query='offset=1&limit=4&category=objects&query=demo')
    responses[change_upstream] = (200, {
        'ontology_id': PACKAGE_ID,
        'release_id': RELEASE_ID,
        'previous_release_id': 'release_previous',
        'summary_text': 'Synthetic change summary',
        'items': [synthetic_file_item()],
        'total': 10,
        'offset': 2,
        'limit': 5,
        'next_offset': 7,
        'private': 'drop',
    }, {})
    responses[release_upstream] = (200, {
        'ontology_id': PACKAGE_ID,
        'release_id': RELEASE_ID,
        'items': [synthetic_file_item()],
        'total': 2,
        'offset': 1,
        'limit': 4,
        'next_offset': None,
        'private': 'drop',
    }, {})

    changed = client.get(_proxy_path('changes', RELEASE_ID, 'files'), params={
        'offset': 2, 'limit': 5, 'status': 'modified', 'category': 'objects', 'query': '对象&demo'}, headers=AUTH)
    tree = client.get(_proxy_path('releases', RELEASE_ID, 'files'), params={
        'offset': 1, 'limit': 4, 'category': 'objects', 'query': 'demo'}, headers=AUTH)

    assert changed.status_code == tree.status_code == 200
    assert set(changed.json()) == {
        'ontology_id', 'release_id', 'previous_release_id', 'summary_text',
        'items', 'total', 'offset', 'limit', 'next_offset'}
    assert changed.json()['previous_release_id'] == 'release_previous'
    assert changed.json()['summary_text'] == 'Synthetic change summary'
    assert changed.json()['next_offset'] == 7
    assert set(tree.json()) == {
        'ontology_id', 'release_id', 'items', 'total', 'offset', 'limit', 'next_offset'}
    assert tree.json()['next_offset'] is None
    assert changed.json()['items'] == tree.json()['items'] == [public_file_item()]
    assert [request['path'] for request in requests] == [change_upstream, release_upstream]

    before = len(requests)
    invalid = client.get(_proxy_path('changes', RELEASE_ID, 'files'), params={
        'status': 'unchanged'}, headers=AUTH)
    assert invalid.status_code == 422
    assert len(requests) == before


def test_change_file_preserves_public_diff_and_drops_unknown_fields(metadata_proxy):
    client, responses, requests = metadata_proxy
    upstream = _upstream_path('changes', RELEASE_ID, 'file', query='path=objects%2Fobject_demo.md')
    responses[upstream] = (200, {
        'ontology_id': PACKAGE_ID,
        'release_id': RELEASE_ID,
        'previous_release_id': 'release_previous',
        'path': 'objects/object_demo.md',
        'category': 'objects',
        'status': 'modified',
        'before': {
            'size': 8, 'digest': 'a' * 64, 'available': True, 'reason': None,
            'content': '# Before\n', 'private': 'drop'},
        'after': {
            'size': 7, 'digest': 'b' * 64, 'available': True, 'reason': None,
            'content': '# After\n', 'private': 'drop'},
        'diff': {'content': '-# Before\n+# After\n', 'truncated': False, 'private': 'drop'},
        'storage_path': 'drop',
    }, {})

    response = client.get(_proxy_path('changes', RELEASE_ID, 'file'),
                          params={'path': 'objects/object_demo.md'}, headers=AUTH)

    assert response.status_code == 200, response.text
    assert response.json() == {
        'ontology_id': PACKAGE_ID,
        'release_id': RELEASE_ID,
        'previous_release_id': 'release_previous',
        'path': 'objects/object_demo.md',
        'category': 'objects',
        'status': 'modified',
        'before': {
            'size': 8, 'digest': 'a' * 64, 'available': True, 'reason': None,
            'content': '# Before\n'},
        'after': {
            'size': 7, 'digest': 'b' * 64, 'available': True, 'reason': None,
            'content': '# After\n'},
        'diff': {'content': '-# Before\n+# After\n', 'truncated': False},
    }
    assert requests[0]['path'] == upstream


def test_change_file_accepts_bounded_diff_above_the_default_json_limit(metadata_proxy):
    client, responses, _ = metadata_proxy
    upstream = _upstream_path('changes', RELEASE_ID, 'file', query='path=objects%2Fobject_demo.md')
    before_text = 'a' * (700 * 1024)
    after_text = 'b' * (700 * 1024)
    diff_text = 'c' * (800 * 1024)
    responses[upstream] = (200, {
        'ontology_id': PACKAGE_ID, 'release_id': RELEASE_ID, 'previous_release_id': 'release_previous',
        'path': 'objects/object_demo.md', 'category': 'objects', 'status': 'modified',
        'before': {'size': len(before_text), 'digest': 'a' * 64,
                   'available': True, 'reason': None, 'content': before_text},
        'after': {'size': len(after_text), 'digest': 'b' * 64,
                  'available': True, 'reason': None, 'content': after_text},
        'diff': {'content': diff_text, 'truncated': False},
    }, {})

    response = client.get(_proxy_path('changes', RELEASE_ID, 'file'),
                          params={'path': 'objects/object_demo.md'}, headers=AUTH)

    assert response.status_code == 200, response.text[:200]
    body = response.json()
    assert len(body['before']['content']) == len(before_text)
    assert len(body['after']['content']) == len(after_text)
    assert len(body['diff']['content']) == len(diff_text)


def test_release_file_encodes_once_checks_digest_and_cleans_up(metadata_proxy, download_folders):
    client, responses, requests = metadata_proxy
    synthetic_path = 'objects/空 格&100%/结果\r\n".txt'
    encoded_query = (
        'path=objects%2F%E7%A9%BA%20%E6%A0%BC%26100%25%2F'
        '%E7%BB%93%E6%9E%9C%0D%0A%22.txt'
    )
    upstream = _upstream_path('releases', RELEASE_ID, 'file', query=encoded_query)
    content = b'\x00Synthetic file\n\xff'
    responses[upstream] = (200, content, {
        'X-File-Digest': hashlib.sha256(content).hexdigest(),
        'Content-Disposition': 'attachment; filename="upstream-name.txt"',
        'X-Upstream-Storage': 'synthetic-private',
    })

    response = client.get(_proxy_path('releases', RELEASE_ID, 'file'),
                          params={'path': synthetic_path}, headers=AUTH)

    assert response.status_code == 200, response.text
    assert response.content == content
    assert response.headers['content-length'] == str(len(content))
    assert response.headers['content-disposition'] == (
        "attachment; filename*=utf-8''" + urllib.parse.quote('结果___.txt'))
    assert 'upstream-name.txt' not in response.headers['content-disposition']
    assert 'x-upstream-storage' not in response.headers
    assert 'x-hub-service-token' not in response.headers
    assert requests[0]['path'] == upstream
    assert requests[0]['authorization'] == 'Bearer ' + USER_TOKEN
    assert '\r' not in requests[0]['path'] and '\n' not in requests[0]['path']
    assert len(download_folders) == 1 and not download_folders[0].exists()


def test_release_file_upstream_error_is_mapped_and_cleans_up(metadata_proxy, download_folders):
    client, responses, requests = metadata_proxy
    upstream = _upstream_path('releases', RELEASE_ID, 'file', query='path=objects%2Fmissing.md')
    responses[upstream] = (404, {
        'code': 'not_found', 'phase': 'query', 'storage_path': 'synthetic-private'}, {})

    response = client.get(_proxy_path('releases', RELEASE_ID, 'file'),
                          params={'path': 'objects/missing.md'}, headers=AUTH)

    assert response.status_code == 404
    assert response.json()['code'] == 'not_found'
    assert 'synthetic-private' not in response.text
    assert requests[0]['path'] == upstream
    assert len(download_folders) == 1 and not download_folders[0].exists()


def test_release_file_rejects_bad_file_digest_and_cleans_up(metadata_proxy, download_folders):
    client, responses, _ = metadata_proxy
    content = b'Synthetic content'
    upstream = _upstream_path('releases', RELEASE_ID, 'file', query='path=objects%2Fobject_demo.md')
    responses[upstream] = (200, content, {'X-File-Digest': '0' * 64})

    response = client.get(_proxy_path('releases', RELEASE_ID, 'file'),
                          params={'path': 'objects/object_demo.md'}, headers=AUTH)

    assert response.status_code == 502
    assert '完整性校验失败' in response.json()['error']
    assert len(download_folders) == 1 and not download_folders[0].exists()


def test_release_file_size_limit_still_applies_and_cleans_up(
        metadata_proxy, download_folders, monkeypatch):
    client, responses, _ = metadata_proxy
    content = b'four'
    upstream = _upstream_path('releases', RELEASE_ID, 'file', query='path=objects%2Fobject_demo.md')
    responses[upstream] = (200, content, {'X-File-Digest': hashlib.sha256(content).hexdigest()})
    monkeypatch.setenv('ONTO_HUB_MAX_DOWNLOAD_BYTES', '3')

    response = client.get(_proxy_path('releases', RELEASE_ID, 'file'),
                          params={'path': 'objects/object_demo.md'}, headers=AUTH)

    assert response.status_code == 413
    assert '超过限制' in response.json()['error']
    assert len(download_folders) == 1 and not download_folders[0].exists()


def test_all_metadata_routes_reject_anonymous_users_without_upstream_calls(metadata_proxy):
    client, _, requests = metadata_proxy
    urls = [
        _proxy_path('changes'),
        _proxy_path('changes', RELEASE_ID),
        _proxy_path('changes', RELEASE_ID, 'files'),
        _proxy_path('changes', RELEASE_ID, 'file', query='path=objects%2Fobject_demo.md'),
        _proxy_path('releases', RELEASE_ID, 'files'),
        _proxy_path('releases', RELEASE_ID, 'file', query='path=objects%2Fobject_demo.md'),
    ]

    for headers in ({}, {'Authorization': 'Bearer invalid-synthetic-token'}):
        for url in urls:
            response = client.get(url, headers=headers)
            assert response.status_code == 401
    assert requests == []


def test_query_credential_middleware_forwards_only_the_three_query_routes(monkeypatch):
    from app.main import app

    calls = []
    query_token = 'hubq_' + 'a' * 32 + '.' + 'b' * 43
    headers = {'Authorization': 'Bearer ' + query_token}
    detail = f'/api/hub/package-metadata/{PACKAGE_ID}/changes/{RELEASE_ID}'
    upstream_detail = f'{UPSTREAM_ROOT}/changes/{RELEASE_ID}'

    def hub_call(method, path, token):
        calls.append((method, path, token))
        if path == upstream_detail:
            published_at = '2026-01-01T00:00:00Z'
            counts = dict(added=0, deleted=0, modified=0, unchanged=0)
            return dict(ontology_id=PACKAGE_ID, release_id=RELEASE_ID, version='1.0.0',
                        name='knowledge_package_demo', filename='package.zip', kind='release',
                        source_service='modeling', change_type='modeling_content', package_digest='a' * 64,
                        size=1, committed_at=published_at, published_at=published_at, summary_text='Synthetic release',
                        summary=dict(files=counts, categories={}, affected_categories=[]))
        return {'items': []}

    monkeypatch.setattr(auth, 'ENABLED', True)
    monkeypatch.setattr(auth, 'verify_access_token', lambda _: None)
    monkeypatch.setattr(routes.hub_packages, 'call', hub_call)
    client = TestClient(app)
    allowed = {
        '/api/hub/packages?offset=2&limit=3': '/api/packages?offset=2&limit=3',
        f'/api/hub/packages/{PACKAGE_ID}/releases': f'/api/packages/{PACKAGE_ID}/releases?offset=0&limit=20',
        detail: upstream_detail,
    }
    for path in allowed:
        result = client.get(path, headers=headers)
        assert result.status_code == 200 and result.headers['Cache-Control'] == 'no-store'
    assert calls == [('GET', upstream, query_token) for upstream in allowed.values()]

    calls.clear()
    blocked = [
        ('POST', '/api/hub/packages'), ('POST', '/api/hub/imports'),
        ('POST', '/api/v1/hub/query-credentials'), ('GET', '/api/v1/projects'),
        ('GET', '/api/v1/hub/packages'), ('GET', '/api/hub/package-projects'),
        ('GET', '/api/auth/me'), ('GET', f'{detail}/files'),
        ('GET', f'/api/hub/packages/{PACKAGE_ID}/releases/{RELEASE_ID}/download'),
    ]
    for method, path in blocked:
        assert client.request(method, path, headers=headers).status_code == 403
    assert client.get('/api/hub/packages', params={'token': query_token}).status_code == 401
    assert calls == []


def test_query_credential_management_forwards_the_login_identity(monkeypatch):
    from app.main import app

    calls = []
    credential_id = 'a' * 32
    upstream = '/api/package-query-credentials'

    def hub_call(method, path, token, **kwargs):
        calls.append((method, path, token, kwargs))
        if method == 'POST':
            return {'id': credential_id, 'token': 'hubq_' + credential_id + '.' + 'b' * 43}
        if method == 'GET':
            return {'items': [{'id': credential_id}]}
        return {'id': credential_id, 'revoked': True}

    monkeypatch.setattr(auth, 'ENABLED', True)
    monkeypatch.setattr(auth, 'verify_access_token', lambda token: (
        {'sub': 'operator_a', 'iss': ISSUER} if token == USER_TOKEN else None))
    monkeypatch.setattr(auth, 'current_user', lambda token, claims: {
        'sub': claims['sub'], 'role': 'user', 'password_change_required': False,
    })
    monkeypatch.setattr(auth, 'touch', lambda *_: None)
    monkeypatch.setattr(routes.hub_packages, 'call', hub_call)
    client = TestClient(app)
    path = '/api/v1/hub/query-credentials'
    for data in ({'ttl_days': 30}, {'ttl_days': None}, {}):
        result = client.post(path, headers=AUTH, json=data)
        assert result.status_code == 201 and result.headers['Cache-Control'] == 'no-store'
    for invalid in ({'ttl_days': 0}, {'ttl_minutes': 60}):
        response = client.post(path, headers=AUTH, json=invalid)
        assert response.status_code == 400 and response.json()['code'] == 'invalid_argument'
    assert client.get(path, headers=AUTH).json() == {'items': [{'id': credential_id}]}
    assert client.delete(f'{path}/{credential_id}', headers=AUTH).json()['revoked'] is True
    assert client.get(path, params={'token': USER_TOKEN}).status_code == 401
    assert calls == [
        ('POST', upstream, USER_TOKEN, {'body': {'ttl_days': 30}}),
        ('POST', upstream, USER_TOKEN, {'body': {'ttl_days': None}}),
        ('POST', upstream, USER_TOKEN, {'body': {'ttl_days': 1}}),
        ('GET', upstream, USER_TOKEN, {}),
        ('DELETE', f'{upstream}/{credential_id}', USER_TOKEN, {}),
    ]
