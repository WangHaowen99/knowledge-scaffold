"""插件数据存放方式的合成数据集成测试：版本提交、独立状态、确认和回退。"""
import io
import json
import os
import re
import subprocess
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.main import app
from app.services import auth, pack_data
from app.services.packs import builtin, checks, extensions, service
from app.services.workspace import WorkspaceError, WorkspaceManager
from tests.artifact_process_policy import child_environment, git_executable
from tests.pack_helpers import make_assets, make_pack


@pytest.fixture()
def env(tmp_path, monkeypatch):
    builtin.clear_cache()
    manager = WorkspaceManager(tmp_path / 'data', make_assets(tmp_path))
    monkeypatch.setattr(config, 'DATA_DIR', manager.data_dir)
    monkeypatch.setattr(deps, 'workspaces', manager)
    monkeypatch.setattr(auth, 'ENABLED', False)
    client = TestClient(app)
    pid = manager.create_project('project_alpha', owner='local')['id']
    source = make_pack(tmp_path / 'source', 'data-demo', '1.0.0', contributes={'data': [
        {'key': 'preferences'}, {'key': 'groups', 'storage': 'independent'}, {'key': 'catalog', 'storage': 'versioned'},
    ]})
    manager.packs.repository.install(source, origin='upload')
    service.enable(manager, pid, 'data-demo', '1.0.0')
    monkeypatch.setattr(pack_data, '_existing_copy', lambda root: None)
    yield client, manager, pid, manager.project_root(pid)
    builtin.clear_cache()


def url(pid, key):
    return f'/api/v1/projects/{pid}/packs/data-demo/data/{key}'


def git(root, *args):
    allowed = args in (('rev-parse', 'HEAD'), ('status', '--porcelain'),
                       ('ls-files', '--others', '--exclude-standard'))
    if len(args) == 4 and args[:2] == ('diff', '--name-only'):
        allowed = bool(re.fullmatch(r'[a-f0-9]{40,64}', args[2])) and args[3] == 'HEAD'
    if len(args) == 2 and args[0] == 'show':
        allowed = args[1].startswith('HEAD:.onto/data/') and '..' not in args[1].split('/')
    if len(args) == 3 and args[:2] == ('ls-files', '--'):
        allowed = args[2].startswith('.onto/data/') and '..' not in args[2].split('/')
    if not allowed:
        raise ValueError('Git operation outside the storage test allowlist')
    return subprocess.check_output([git_executable(), '-c', 'core.hooksPath=/dev/null', *args], cwd=root, text=True, shell=False, timeout=60, env=child_environment(root)).strip()


@pytest.mark.parametrize('storage', [None, 'independent', 'versioned'])
def test_storage_declarations_pass(tmp_path, storage):
    declaration = {'key': 'items', **({'storage': storage} if storage else {})}
    source = make_pack(tmp_path, 'data-demo', '1.0.0', contributes={'data': [declaration]})
    manifest, results = checks.run(source)
    assert next(item for item in results if item['id'] == 'extensions')['result'] == 'pass'
    assert extensions.data_storage(manifest, 'items') == (storage or 'independent')


@pytest.mark.parametrize('storage', ['arbitrary', '', None, True, {'path': '../escape'}])
def test_storage_declarations_reject_unknown_values(tmp_path, storage):
    source = make_pack(tmp_path, 'data-demo', '1.0.0', contributes={'data': [{'key': 'items', 'storage': storage}]})
    _, results = checks.run(source)
    check = next(item for item in results if item['id'] == 'extensions')
    assert check['result'] == 'fail' and 'storage' in check['detail']


def test_mixed_storage_uses_config_and_commits_only_the_versioned_key(env):
    client, _, pid, root = env
    unrelated = root / 'ontology/rule/rule_0001.md'
    unrelated.parent.mkdir(parents=True, exist_ok=True)
    unrelated.write_text('# 合成规则\n', encoding='utf-8')
    head = git(root, 'rev-parse', 'HEAD')
    for key in ('preferences', 'groups'):
        response = client.put(url(pid, key), json={'revision': 0, 'value': {'items': [key]}, 'storage': 'versioned'})
        assert response.status_code == 200 and response.json()['storage'] == 'independent'
        assert (root / pack_data.data_rel('data-demo', key)).is_file()
        assert git(root, 'rev-parse', 'HEAD') == head
    response = client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'items': ['synthetic']}})
    assert response.status_code == 200, response.text
    assert response.json()['storage'] == 'versioned'
    path = pack_data.data_rel('data-demo', 'catalog', 'versioned')
    assert git(root, 'rev-parse', 'HEAD') != head
    assert git(root, 'diff', '--name-only', head, 'HEAD') == path
    assert json.loads(git(root, 'show', f'HEAD:{path}'))['value'] == {'items': ['synthetic']}
    assert unrelated.is_file() and 'ontology/rule/rule_0001.md' in git(root, 'ls-files', '--others', '--exclude-standard')
    conflict = client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {}})
    assert conflict.status_code == 409 and conflict.json()['code'] == 'pack_data_conflict'


def test_rollback_restores_versioned_data_but_keeps_independent_data(env):
    client, manager, pid, root = env
    assert client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'step': 1}}).status_code == 200
    first = git(root, 'rev-parse', 'HEAD')
    assert client.put(url(pid, 'catalog'), json={'revision': 1, 'value': {'step': 2}}).status_code == 200
    assert client.put(url(pid, 'groups'), json={'revision': 0, 'value': {'step': 3}}).status_code == 200
    independent = root / pack_data.data_rel('data-demo', 'groups')
    original = independent.read_bytes()
    manager.revert_to(pid, first)
    versioned = client.get(url(pid, 'catalog')).json()
    assert versioned['value'] == {'step': 1} and versioned['revision'] == 1
    assert independent.read_bytes() == original
    assert client.get(url(pid, 'groups')).json()['value'] == {'step': 3}


def test_apply_versioned_proposal_creates_version_discard_does_not(env):
    client, _, pid, root = env
    proposal = root / pack_data.proposal_rel('data-demo', 'catalog')
    proposal.parent.mkdir(parents=True, exist_ok=True)
    proposal.write_text(json.dumps({'base_revision': 0, 'value': {'items': ['synthetic']}}), encoding='utf-8')
    before = git(root, 'rev-parse', 'HEAD')
    shown = client.get(url(pid, 'catalog')).json()
    assert shown['value'] is None and git(root, 'rev-parse', 'HEAD') == before
    assert client.delete(f"{url(pid, 'catalog')}/proposal").status_code == 200
    assert git(root, 'rev-parse', 'HEAD') == before
    proposal.write_text(json.dumps({'base_revision': 0, 'value': {'items': ['synthetic']}}), encoding='utf-8')
    shown = client.get(url(pid, 'catalog')).json()
    result = pack_data.write(deps.workspaces, pid, 'data-demo', 'catalog', revision=0, value=None,
                             actor='local', clear_proposal=True, proposal_id=shown['proposal']['id'])
    assert result['storage'] == 'versioned' and result['proposal'] is None
    assert git(root, 'rev-parse', 'HEAD') != before and not proposal.exists()


def test_commit_failure_restores_data_and_keeps_proposal(env, monkeypatch):
    from app.kernel.writepath.tx import MainlineTarget
    client, _, pid, root = env
    assert client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'step': 1}}).status_code == 200
    path = root / pack_data.data_rel('data-demo', 'catalog', 'versioned')
    before = path.read_bytes()
    head = git(root, 'rev-parse', 'HEAD')
    proposal = root / pack_data.proposal_rel('data-demo', 'catalog')
    proposal.parent.mkdir(parents=True, exist_ok=True)
    proposal.write_text(json.dumps({'base_revision': 1, 'value': {'step': 2}}), encoding='utf-8')
    def fail(*args, **kwargs):
        raise WorkspaceError('synthetic commit failure', 500)
    monkeypatch.setattr(MainlineTarget, 'commit', fail)
    response = client.put(url(pid, 'catalog'), json={'revision': 1, 'value': {'step': 2}, 'clear_proposal': True})
    assert response.status_code == 500
    assert path.read_bytes() == before and proposal.is_file() and git(root, 'rev-parse', 'HEAD') == head


def test_versioned_data_snapshot_uses_existing_assistant_view_path(env, tmp_path, monkeypatch):
    client, _, pid, root = env
    copy = tmp_path / 'copy'
    copy.mkdir()
    monkeypatch.setattr(pack_data, '_existing_copy', lambda root: copy)
    client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'items': ['synthetic']}})
    view = copy / pack_data.data_rel('data-demo', 'catalog')
    assert json.loads(view.read_text())['value'] == {'items': ['synthetic']}
    view.write_text('{}', encoding='utf-8')
    assert client.get(url(pid, 'catalog')).json()['value'] == {'items': ['synthetic']}
    assert json.loads(view.read_text())['revision'] == 1


def test_imported_default_does_not_move_existing_data(env):
    client, _, pid, root = env
    old = root / pack_data.data_rel('data-demo', 'catalog')
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text(json.dumps({'revision': 1, 'value': {'items': ['synthetic']}}), encoding='utf-8')
    before = old.read_bytes()
    response = client.get(url(pid, 'catalog'))
    assert response.status_code == 200 and response.json()['storage'] == 'independent'
    assert old.read_bytes() == before


def test_existing_data_in_both_locations_is_a_conflict(env):
    client, _, pid, root = env
    paths = [root / pack_data.data_rel('data-demo', 'catalog', mode) for mode in extensions.DATA_STORAGE_MODES]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'revision': 1, 'value': {'items': ['synthetic']}}), encoding='utf-8')
    before = [path.read_bytes() for path in paths]
    response = client.get(url(pid, 'catalog'))
    assert response.status_code == 409 and response.json()['code'] == 'pack_data_storage_conflict'
    assert [path.read_bytes() for path in paths] == before


def test_versioned_data_goes_with_project_clone_transfer_and_backup(env, tmp_path):
    from app.services import backup
    import tarfile
    client, manager, pid, root = env
    client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'items': ['synthetic']}})
    client.put(url(pid, 'groups'), json={'revision': 0, 'value': {'items': ['synthetic']}})
    tracked = pack_data.data_rel('data-demo', 'catalog', 'versioned')
    standalone = pack_data.data_rel('data-demo', 'groups')
    exported = manager.export_zip(pid, 'workspace', tmp_path / 'transfer.zip')
    with zipfile.ZipFile(exported) as archive:
        assert tracked in archive.namelist() and standalone not in archive.namelist()
    imported = manager.import_transfer_zip(exported, owner='local', name='project_gamma')
    imported_root = manager.project_root(imported['id'])
    assert json.loads((imported_root / tracked).read_text())['value'] == {'items': ['synthetic']}
    assert not (imported_root / standalone).exists()
    clone = manager.clone_project(pid, owner='local', name='project_beta')
    clone_root = manager.project_root(clone['id'])
    assert (clone_root / tracked).is_file() and not (clone_root / standalone).exists()
    archive_bytes = io.BytesIO()
    with tarfile.open(fileobj=archive_bytes, mode='w') as archive:
        backup._add_path(archive, root, 'workspace_demo', tmp_path)
    archive_bytes.seek(0)
    with tarfile.open(fileobj=archive_bytes, mode='r|') as archive:
        names = set()
        total = 0
        for count, member in enumerate(archive, 1):
            total += member.size
            assert count <= 10000 and total <= 32 * 1024 * 1024
            names.add(member.name)
        assert f'workspace_demo/{tracked}' in names
        assert f'workspace_demo/{standalone}' not in names


def test_versioned_data_rejects_symlink_parents(env, tmp_path):
    client, _, pid, root = env
    outside = tmp_path / 'outside'
    outside.mkdir()
    try:
        os.symlink(outside, root / '.onto/data', target_is_directory=True)
    except OSError:
        pytest.skip('symlink unavailable')
    response = client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {}})
    assert response.status_code == 409 and not list(outside.iterdir())


def test_roll_back_before_first_versioned_save_returns_empty(env):
    client, manager, pid, root = env
    target = git(root, 'rev-parse', 'HEAD')
    assert client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'step': 1}}).status_code == 200
    manager.revert_to(pid, target)
    data = client.get(url(pid, 'catalog')).json()
    assert data['storage'] == 'versioned' and data['revision'] == 0 and data['value'] is None
    assert not (root / pack_data.data_rel('data-demo', 'catalog', 'versioned')).exists()


def test_versioned_archived_and_disabled_project_guards(env):
    client, manager, pid, root = env
    assert client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'step': 1}}).status_code == 200
    before = git(root, 'rev-parse', 'HEAD')
    assert client.post(f'/api/v1/projects/{pid}/archive', json={'archived': True}).status_code == 200
    assert client.get(url(pid, 'catalog')).json()['value'] == {'step': 1}

    response = client.put(url(pid, 'catalog'), json={'revision': 1, 'value': {'step': 2}})
    assert response.status_code == 409 and response.json()['code'] == 'project_archived'
    assert git(root, 'rev-parse', 'HEAD') == before
    assert client.post(f'/api/v1/projects/{pid}/archive', json={'archived': False}).status_code == 200
    service.disable(manager, pid, 'data-demo')
    assert client.get(url(pid, 'catalog')).json()['code'] == 'pack_not_enabled'
    service.enable(manager, pid, 'data-demo')
    assert client.get(url(pid, 'catalog')).json()['value'] == {'step': 1}


def test_project_storage_setting_migrates_existing_data_both_directions(env):
    client, _, pid, root = env
    value = {'items': ['synthetic']}
    client.put(url(pid, 'groups'), json={'revision': 0, 'value': value})
    prefix = f'/api/v1/projects/{pid}/packs/data-demo/data-storage'
    listed = client.get(prefix)
    assert listed.status_code == 200 and {item['key'] for item in listed.json()['items']} == {'groups', 'catalog', 'preferences'}
    head = git(root, 'rev-parse', 'HEAD')
    migrated = client.put(f"{prefix}/groups", json={'storage': 'versioned', 'expected_storage': 'independent', 'revision': 1})
    assert migrated.status_code == 200, migrated.text
    assert git(root, 'rev-parse', 'HEAD') != head
    assert client.get(url(pid, 'groups')).json()['value'] == value
    assert client.get(url(pid, 'groups')).json()['storage'] == 'versioned'
    tracked = root / pack_data.data_rel('data-demo', 'groups', 'versioned')
    standalone = root / pack_data.data_rel('data-demo', 'groups')
    assert tracked.is_file() and not standalone.exists()
    assert client.put(url(pid, 'groups'), json={'revision': 1, 'value': {'items': ['updated']}}).status_code == 200
    result = client.put(f"{prefix}/groups", json={'storage': 'independent', 'expected_storage': 'versioned', 'revision': 2})
    assert result.status_code == 200, result.text
    assert standalone.is_file() and not tracked.exists()
    assert client.get(url(pid, 'groups')).json()['value'] == {'items': ['updated']}
    assert client.get(url(pid, 'groups')).json()['storage'] == 'independent'
    assert git(root, 'ls-files', '--', pack_data.data_rel('data-demo', 'groups', 'versioned')) == ''


def test_version_history_exposes_plugin_data_changes_and_revert_preview(env):
    client, _, pid, root = env
    path = pack_data.data_rel('data-demo', 'catalog', 'versioned')
    client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'step': 1}})
    first = git(root, 'rev-parse', 'HEAD')
    client.put(url(pid, 'catalog'), json={'revision': 1, 'value': {'step': 2}})
    second = git(root, 'rev-parse', 'HEAD')
    detail = client.get(f'/api/v1/projects/{pid}/versions/{second}').json()
    assert len(detail['changes']) == 1
    target = detail['changes'][0]['target']
    assert target['key'] == path and '插件数据' in target['label']
    preview = client.get(f'/api/v1/projects/{pid}/versions/revert-preview', params={'commit': first}).json()
    assert {'path': path, 'change': 'restore'} in preview['files']


def test_revert_past_storage_migration_preserves_current_independent_data(env):
    client, manager, pid, root = env
    client.put(url(pid, 'groups'), json={'revision': 0, 'value': {'step': 1}})
    endpoint = f'/api/v1/projects/{pid}/packs/data-demo/data-storage/groups'
    client.put(endpoint, json={'storage': 'versioned', 'expected_storage': 'independent', 'revision': 1})
    target = git(root, 'rev-parse', 'HEAD')
    client.put(endpoint, json={'storage': 'independent', 'expected_storage': 'versioned', 'revision': 1})
    client.put(url(pid, 'groups'), json={'revision': 1, 'value': {'step': 2}})
    standalone = root / pack_data.data_rel('data-demo', 'groups')
    original = standalone.read_bytes()
    # Another versioned key makes the rollback meaningful; independent groups must stay untouched.
    client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'step': 3}})
    preview = client.get(f'/api/v1/projects/{pid}/versions/revert-preview', params={'commit': target}).json()
    group_path = pack_data.data_rel('data-demo', 'groups', 'versioned')
    assert group_path not in preview['changes']['added']
    manager.revert_to(pid, target)
    assert standalone.read_bytes() == original
    assert not (root / group_path).exists()
    current = client.get(url(pid, 'groups'))
    assert current.status_code == 200 and current.json()['value'] == {'step': 2}


def test_storage_setting_before_first_save_overrides_imported_default(env):
    client, _, pid, root = env
    endpoint = f'/api/v1/projects/{pid}/packs/data-demo/data-storage/catalog'
    before = git(root, 'rev-parse', 'HEAD')
    result = client.put(endpoint, json={'storage': 'independent', 'expected_storage': 'versioned', 'revision': 0})
    assert result.status_code == 200, result.text
    assert git(root, 'rev-parse', 'HEAD') == before
    item = next(item for item in result.json()['items'] if item['key'] == 'catalog')
    assert item['storage'] == 'independent' and item['default_storage'] == 'versioned'
    saved = client.put(url(pid, 'catalog'), json={'revision': 0, 'value': {'items': ['synthetic']}})
    assert saved.status_code == 200 and saved.json()['storage'] == 'independent'
    assert git(root, 'rev-parse', 'HEAD') == before


def test_versioned_override_survives_clone_and_transfer_without_local_settings(env, tmp_path):
    client, manager, pid, root = env
    value = {'items': ['synthetic']}
    endpoint = f'/api/v1/projects/{pid}/packs/data-demo/data-storage/groups'
    assert client.put(endpoint, json={'storage': 'versioned', 'expected_storage': 'independent', 'revision': 0}).status_code == 200
    assert client.put(url(pid, 'groups'), json={'revision': 0, 'value': value}).status_code == 200
    clone = manager.clone_project(pid, owner='local', name='project_beta')
    archive = manager.export_zip(pid, 'workspace', tmp_path / 'transfer.zip')
    restored = manager.import_transfer_zip(archive, owner='local', name='project_gamma')
    # Transfer imports retain data but require enabling plugins in the receiving environment.
    unavailable = client.get(url(restored['id'], 'groups'))
    assert unavailable.status_code == 409 and unavailable.json()['code'] == 'pack_not_enabled'
    service.enable(manager, restored['id'], 'data-demo', '1.0.0')
    for project in (clone, restored):
        copied_root = manager.project_root(project['id'])
        assert not (copied_root / pack_data._settings_rel('data-demo')).exists()
        data = client.get(url(project['id'], 'groups'))
        assert data.status_code == 200 and data.json()['storage'] == 'versioned'
        assert data.json()['value'] == value


def test_imported_versioned_data_rolls_back_without_restoring_source_locks(env, tmp_path):
    client, manager, pid, root = env
    first = {'items': ['synthetic_a']}
    second = {'items': ['synthetic_b']}
    assert client.put(url(pid, 'catalog'), json={'revision': 0, 'value': first}).status_code == 200
    target = git(root, 'rev-parse', 'HEAD')
    assert client.put(url(pid, 'catalog'), json={'revision': 1, 'value': second}).status_code == 200
    archive = manager.export_zip(pid, 'workspace', tmp_path / 'transfer.zip')
    restored = manager.import_transfer_zip(archive, owner='local', name='project_gamma')
    restored_root = manager.project_root(restored['id'])
    local_lock = restored_root / '.onto/packs.lock'
    lock_before_revert = local_lock.read_bytes()

    manager.revert_to(restored['id'], target, author='local')

    tracked = pack_data.data_rel('data-demo', 'catalog', 'versioned')
    assert json.loads((restored_root / tracked).read_text())['value'] == first
    assert local_lock.read_bytes() == lock_before_revert
    service.enable(manager, restored['id'], 'data-demo', '1.0.0')
    assert client.get(url(restored['id'], 'catalog')).json()['value'] == first


def test_storage_setting_refuses_stale_and_pending_proposal(env):
    client, _, pid, root = env
    endpoint = f'/api/v1/projects/{pid}/packs/data-demo/data-storage/groups'
    client.put(url(pid, 'groups'), json={'revision': 0, 'value': {'items': ['synthetic']}})
    stale = client.put(endpoint, json={'storage': 'versioned', 'expected_storage': 'independent', 'revision': 0})
    assert stale.status_code == 409 and stale.json()['code'] == 'pack_data_conflict'
    proposal = root / pack_data.proposal_rel('data-demo', 'groups')
    proposal.parent.mkdir(parents=True, exist_ok=True)
    proposal.write_text(json.dumps({'base_revision': 1, 'value': {'items': ['proposal']}}), encoding='utf-8')
    busy = client.put(endpoint, json={'storage': 'versioned', 'expected_storage': 'independent', 'revision': 1})
    assert busy.status_code == 409 and busy.json()['code'] == 'pack_data_busy'
    assert proposal.is_file() and client.get(url(pid, 'groups')).json()['storage'] == 'independent'


def test_failed_storage_migration_restores_data_and_setting(env, monkeypatch):
    from app.kernel.writepath.tx import MainlineTarget
    client, _, pid, root = env
    client.put(url(pid, 'groups'), json={'revision': 0, 'value': {'items': ['synthetic']}})
    before = (root / pack_data.data_rel('data-demo', 'groups')).read_bytes()
    def fail(*args, **kwargs):
        raise WorkspaceError('synthetic migration failure', 500)
    monkeypatch.setattr(MainlineTarget, 'commit', fail)
    response = client.put(f'/api/v1/projects/{pid}/packs/data-demo/data-storage/groups',
                          json={'storage': 'versioned', 'expected_storage': 'independent', 'revision': 1})
    assert response.status_code == 500
    assert (root / pack_data.data_rel('data-demo', 'groups')).read_bytes() == before
    assert not (root / pack_data.data_rel('data-demo', 'groups', 'versioned')).exists()
    assert client.get(url(pid, 'groups')).json()['storage'] == 'independent'


def test_storage_migration_keeps_committed_files_if_later_notification_fails(env, monkeypatch):
    from app.kernel.writepath import ChangeTx
    client, _, pid, root = env
    value = {'items': ['synthetic']}
    client.put(url(pid, 'groups'), json={'revision': 0, 'value': value})
    commit = ChangeTx.commit
    def fail_after_commit(tx, message):
        commit(tx, message)
        raise WorkspaceError('synthetic notification failure', 500)
    monkeypatch.setattr(ChangeTx, 'commit', fail_after_commit)
    response = client.put(f'/api/v1/projects/{pid}/packs/data-demo/data-storage/groups',
                          json={'storage': 'versioned', 'expected_storage': 'independent', 'revision': 1})
    assert response.status_code == 500
    assert not (root / pack_data.data_rel('data-demo', 'groups')).exists()
    tracked = pack_data.data_rel('data-demo', 'groups', 'versioned')
    assert (root / tracked).is_file()
    assert json.loads(git(root, 'show', f'HEAD:{tracked}'))['value'] == value
    current = client.get(url(pid, 'groups')).json()
    assert current['storage'] == 'versioned' and current['value'] == value
