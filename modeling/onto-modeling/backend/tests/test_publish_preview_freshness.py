"""首次 MCP 确认核对当前内容；所有项目、Hub 存储和身份均为隔离合成数据。"""

import json
import time
import zipfile

import pytest

from app.services import hub_packages, knowledge_hub, publish_checks
from app.services.onto_mcp import package_publish
from app.services.workspace import WorkspaceError, _git
from tests.publish_fixtures import VALID_OBJECT_MD
from tests.test_hub_packages import commit, setup  # noqa: F401


def test_first_confirmation_rejects_stale_commit_without_reserving_hub_version(setup):
    manager, pid, store, captured, _ = setup
    root = manager.project_root(pid)
    preview_commit = _git(root, 'rev-parse', 'HEAD').strip()
    _, preview_digest = knowledge_hub.source_state(manager, pid, False)
    (root / 'ontology/object/object_next.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_next'), encoding='utf-8')
    commit(root)
    assert publish_checks.run_and_record(root)['passed']
    with pytest.raises(WorkspaceError) as exc:
        hub_packages.publish(manager, pid, 'stale_preview', 'actor_a', 'scope_a',
                             commit=preview_commit, expected_input_digest=preview_digest,
                             expected_base=(None, None))
    assert exc.value.code == 'publish_preview_stale'
    assert not captured
    assert store.packages('actor_a')['total'] == 0


def test_unchanged_content_and_completed_retries_keep_the_confirmed_release(setup):
    manager, pid, store, _, _ = setup
    root = manager.project_root(pid)
    preview_commit = _git(root, 'rev-parse', 'HEAD').strip()
    _, preview_digest = knowledge_hub.source_state(manager, pid, False)
    commit(root, 'test: synthetic empty commit')
    arguments = dict(commit=preview_commit, expected_input_digest=preview_digest, expected_base=(None, None))
    first = hub_packages.publish(manager, pid, 'unchanged_preview', 'actor_a', 'scope_a', **arguments)
    (root / 'ontology/object/object_next.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_next'), encoding='utf-8')
    commit(root)
    repeated = hub_packages.publish(manager, pid, 'unchanged_preview', 'actor_a', 'scope_a', **arguments)
    assert repeated['release_id'] == first['release_id']
    assert store.listing(first['ontology_id'], 'actor_a')['total'] == 1


def test_explicit_historical_publication_does_not_require_current_head(setup):
    manager, pid, store, _, _ = setup
    root = manager.project_root(pid)
    selected_commit = _git(root, 'rev-parse', 'HEAD').strip()
    (root / 'ontology/object/object_next.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_next'), encoding='utf-8')
    commit(root)
    assert publish_checks.run_and_record(root)['passed']
    result = hub_packages.publish(manager, pid, 'historical_release', 'actor_a', 'scope_a', commit=selected_commit)
    _, archive = store.release(result['ontology_id'], result['release_id'], 'actor_a')
    with zipfile.ZipFile(archive) as package:
        assert any(name.endswith('/object_demo.md') for name in package.namelist())
        assert not any(name.endswith('/object_next.md') for name in package.namelist())


def _wait(manager, principal, job_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = package_publish.status(manager, principal, {'job_id': job_id})
        if result['status'] in {'committed', 'failed'}:
            return result
        time.sleep(.01)
    raise AssertionError('Synthetic publish did not finish')


def test_mcp_new_preview_publishes_new_content_after_stale_confirmation_is_rejected(setup, monkeypatch):
    manager, pid, store, captured, call = setup
    root = manager.project_root(pid)
    principal = {'project_id': pid, 'token_id': '1' * 32, 'username': 'operator_a',
                 'scopes': ['package.publish'], 'hub_issuer': 'https://example.com', 'hub_sub': 'operator_a'}
    monkeypatch.setattr(package_publish.knowledge_hub, 'configured', lambda: True)
    monkeypatch.setattr(package_publish.tokens, 'verify_id', lambda *args: principal)
    monkeypatch.setattr(hub_packages, 'check_delegation', lambda *args: {'active': True})
    monkeypatch.setattr(package_publish, '_blockers', lambda *args: (
        {'commit': _git(root, 'rev-parse', 'HEAD').strip(), 'solver': {'enabled': False}}, []))
    monkeypatch.setattr(hub_packages, 'delegated_call',
                        lambda method, path, *args, **kwargs: call(method, path, 'actor_a', **kwargs))

    def authenticated_call(method, path, token, **kwargs):
        if not token:
            raise WorkspaceError('Hub 需要登录用户身份', 401)
        return call(method, path, token, **kwargs)

    monkeypatch.setattr(hub_packages, 'call', authenticated_call)
    old = package_publish.preview(manager, principal, {'request_id': 'preview_before_edit'})
    assert old['ready']
    (root / 'ontology/object/object_next.md').write_text(
        VALID_OBJECT_MD.replace('object_demo', 'object_next'), encoding='utf-8')
    commit(root)
    assert publish_checks.run_and_record(root)['passed']
    started = package_publish.start(manager, principal, {
        'request_id': old['request_id'], 'confirmation_token': old['confirmation_token']})
    rejected = _wait(manager, principal, started['job_id'])
    assert rejected['status'] == 'failed', rejected
    assert rejected['error']['code'] == 'publish_preview_stale'
    assert not captured
    fresh = package_publish.preview(manager, principal, {'request_id': 'preview_after_edit'})
    assert fresh['source_digest'] != old['source_digest']
    request = {'request_id': fresh['request_id'], 'confirmation_token': fresh['confirmation_token']}
    started = package_publish.start(manager, principal, request)
    result = _wait(manager, principal, started['job_id'])
    assert result['status'] == 'committed', result
    receipt, archive = store.release(result['receipt']['ontology_id'], result['receipt']['release_id'], 'actor_a')
    with zipfile.ZipFile(archive) as package:
        assert any(name.endswith('/object_next.md') for name in package.namelist())
    assert package_publish.start(manager, principal, request)['receipt']['release_id'] == receipt['release_id']
    assert store.listing(receipt['ontology_id'], 'actor_a')['total'] == 1
    subject = json.dumps([principal['hub_issuer'], principal['hub_sub']], ensure_ascii=False)
    assert hub_packages.association(pid, subject)['release_id'] == receipt['release_id']
