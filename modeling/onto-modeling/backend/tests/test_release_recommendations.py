"""Release notification refresh regressions using synthetic data only."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.main import app
from app.services import hub_packages
from app.services.dependencies import DependencyCatalog
from app.services.dependencies import catalog as catalog_module
from app.services.workspace import WorkspaceManager


@pytest.fixture
def release_page(tmp_path, monkeypatch, hub_login):
    manager = WorkspaceManager(tmp_path / 'modeling', tmp_path / 'assets')
    monkeypatch.setattr(config, 'DATA_DIR', manager.data_dir)
    monkeypatch.setattr(deps, 'workspaces', manager)
    pid = manager.create_project('project_alpha', owner='operator_a')['id']
    monkeypatch.setattr(hub_packages, 'association', lambda *_: {'ontology_id': 'package-demo'})
    rows = [{'release_id': f'release-{index}',
             'version': f'0.1.{index + 1}', 'package_digest': str(index) * 64} for index in range(3)]
    listing = {'items': rows, 'offset': 0, 'limit': 10, 'total': 3, 'next_offset': None}
    calls = []

    def call(method, path, token, **_kwargs):
        calls.append((method, path))
        if '?' in path:
            return deepcopy(listing)
        return deepcopy(next(row for row in rows if path.endswith('/' + row['release_id'])))

    monkeypatch.setattr(hub_packages, 'call', call)
    return manager, pid, hub_login, listing, calls


def test_notification_and_stop_survive_fresh_page_requests(release_page):
    manager, pid, headers, _, _ = release_page
    url = f'/api/v1/projects/{pid}'

    def refreshed():
        response = TestClient(app, headers=headers).get(f"{url}/hub/releases")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body['items'] == body['releases']
        return body['releases'][0]

    assert refreshed()['recommendation'] == 'unnotified'
    client = TestClient(app, headers=headers)
    notified = client.post(f"{url}/releases/release-0/notify", json={'request_id': 'notify-1'})
    assert notified.status_code == 200, notified.text
    assert notified.json()['status'] == 'notified'
    assert DependencyCatalog(manager).release_state('package-demo', 'release-0')['status'] == 'notified'
    assert refreshed()['recommendation'] == 'notified'

    rejected = client.post(f"{url}/releases/release-0/stop-recommend",
                           json={'request_id': 'stop-invalid', 'reason': ''})
    assert rejected.status_code == 422, rejected.text
    assert refreshed()['recommendation'] == 'notified'

    stopped = client.post(f"{url}/releases/release-0/stop-recommend",
                          json={'request_id': 'stop-1', 'reason': 'Synthetic correction'})
    assert stopped.status_code == 200, stopped.text
    assert (refreshed()['recommendation'], refreshed()['reason']) == ('stopped', 'Synthetic correction')

    notified = client.post(f"{url}/releases/release-0/notify", json={'request_id': 'notify-2'})
    assert notified.status_code == 200, notified.text
    assert (refreshed()['recommendation'], refreshed()['reason']) == ('notified', '')


def test_release_page_uses_one_catalog_snapshot_and_keeps_pagination(release_page, monkeypatch):
    _, pid, headers, listing, _ = release_page
    reads = []
    read_state = catalog_module.read_state

    def counted_read(*args):
        reads.append(args[0])
        return read_state(*args)

    monkeypatch.setattr(catalog_module, 'read_state', counted_read)
    response = TestClient(app, headers=headers).get(f'/api/v1/projects/{pid}/hub/releases?offset=0&limit=10')
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(reads) == 1
    assert body['items'] == body['releases']
    assert all(row['recommendation'] == 'unnotified' and row['reason'] == '' for row in body['items'])
    assert {key: body[key] for key in ('offset', 'limit', 'total', 'next_offset')} == {
        key: listing[key] for key in ('offset', 'limit', 'total', 'next_offset')}
    assert all('recommendation' not in row for row in listing['items'])


def test_release_page_rechecks_project_ownership(release_page):
    manager, pid, headers, _, calls = release_page
    manager._update_meta(pid, owner='operator_b')
    response = TestClient(app, headers=headers).get(f'/api/v1/projects/{pid}/hub/releases')
    assert response.status_code == 403, response.text
    assert calls == []


def test_unreadable_catalog_does_not_break_the_hub_release_list(release_page):
    manager, pid, headers, listing, _ = release_page
    catalog = DependencyCatalog(manager)._path()
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text('{', encoding='utf-8')

    response = TestClient(app, headers=headers).get(f'/api/v1/projects/{pid}/hub/releases')

    assert response.status_code == 200, response.text
    assert response.json() == {**listing, 'releases': listing['items']}
