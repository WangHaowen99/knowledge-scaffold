import gzip
import hashlib
from io import BytesIO
import sys
import tarfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'swarm/enterprise'), *sys.path]):
    import releases
    import skillhub
    import start


def test_gallery_defaults_on_only_for_new_installations(monkeypatch):
    monkeypatch.delenv('KBS_PRIVATE_SKILLHUB', raising=False)
    monkeypatch.delenv('KBS_SKILLHUB_PORT', raising=False)
    assert skillhub.select_port(None, first_install=True) == 9002
    assert skillhub.select_port(None) is None
    assert skillhub.select_port(9100) == 9100
    monkeypatch.setenv('KBS_PRIVATE_SKILLHUB', 'on')
    assert skillhub.select_port(None) == 9002
    monkeypatch.setenv('KBS_SKILLHUB_PORT', '9101')
    assert skillhub.select_port(9100) == 9101
    monkeypatch.setenv('KBS_PRIVATE_SKILLHUB', 'off')
    assert skillhub.select_port(None, first_install=True) is None
    assert skillhub.select_port(9100) is None


@pytest.mark.parametrize('switch,port', [('true', '9002'), ('on', '1023'), ('on', '65536'), ('on', 'invalid')])
def test_invalid_preview_fails_without_installing(tmp_path, monkeypatch, switch, port):
    monkeypatch.setenv('KBS_PRIVATE_SKILLHUB', switch)
    monkeypatch.setenv('KBS_SKILLHUB_PORT', port)
    with pytest.raises(ValueError):
        releases.deploy(start, tmp_path, 'plan')
    assert not list(tmp_path.iterdir())


def test_plan_never_downloads_or_writes_gallery_config(tmp_path, monkeypatch):
    monkeypatch.delenv('KBS_PRIVATE_SKILLHUB', raising=False)
    monkeypatch.delenv('KBS_SKILLHUB_PORT', raising=False)
    monkeypatch.setattr(start, 'docker_path', Mock(side_effect=AssertionError))
    monkeypatch.setattr(skillhub, 'source', Mock(side_effect=AssertionError))
    settings = tmp_path / 'settings'
    with patch.object(start, 'LOG') as log:
        releases.deploy(start, settings, 'plan')
    assert any('Private SkillHub' in call.args[0] and 9002 in call.args for call in log.info.call_args_list)
    with patch.dict('os.environ'):
        skillhub.connect(['compose'], settings, 9101, True)
        assert not settings.exists()
        skillhub.connect(['compose'], settings, 9101, False)
        assert '127.0.0.1:9101/' in (settings / 'gallery-9101.conf').read_text()


@pytest.mark.parametrize('mode,expected', [('new', 9002), ('adopt', None), ('resume-off', None), ('resume-on', 9100)])
def test_up_applies_gallery_defaults_only_to_new_installations(tmp_path, monkeypatch, mode, expected):
    monkeypatch.delenv('KBS_PRIVATE_SKILLHUB', raising=False)
    monkeypatch.delenv('KBS_SKILLHUB_PORT', raising=False)
    root = tmp_path / 'enterprise/releases'
    root.mkdir(parents=True)
    if mode == 'adopt':
        (root.parent / 'access.ready').touch()
    elif mode.startswith('resume'):
        staged = {'version': 'first'}
        if mode == 'resume-on':
            staged['skillhub_port'] = 9100
        releases.save(root / 'initial.json', staged)
    monkeypatch.setattr(releases.first_install, 'prepare', Mock())
    monkeypatch.setattr(releases, 'run', Mock(return_value=Mock(stdout=b'')))
    api = Mock(skillhub=skillhub)
    api.managed_groups.return_value = ((), ())
    app = ['compose', '-f', 'compose.https.json']
    api.projects.return_value = (app, ['knowledge'])
    api.read_project.side_effect = RuntimeError('stop before building images')
    with patch.dict('os.environ'), pytest.raises(RuntimeError, match='stop before building'):
        releases.execute(api, tmp_path, root, 'up')
    api.projects.assert_called_once_with(tmp_path, action='up')
    command = api.read_project.call_args.args[0]
    if expected:
        assert command == app + ['-f', str(skillhub.HERE / 'connect.yaml')]
        assert (root.parent / 'skillhub' / f'gallery-{expected}.conf').is_file()
    else:
        assert command == app
        assert not (root.parent / 'skillhub').exists()


def test_reject_unverified_archive_before_extraction(tmp_path, monkeypatch):
    archive = tmp_path / 'source.tar.gz'
    archive.write_bytes(b'invalid')
    monkeypatch.setenv('KBS_SKILLHUB_ARCHIVE', str(archive))
    with pytest.raises(ValueError, match='checksum'):
        skillhub.source(tmp_path)
    assert list(tmp_path.iterdir()) == [archive]


@pytest.mark.parametrize('case,reason', [
    ('compressed', 'download limit'), ('expanded', 'extraction limit'),
    ('revision', 'revision'), ('link', 'Unsupported source archive entry'),
])
def test_rejected_source_never_populates_cache(tmp_path, monkeypatch, case, reason):
    archive = tmp_path / 'source.tar.gz'
    revision = '0' * 40 if case == 'revision' else skillhub.REVISION
    content = BytesIO()
    with tarfile.TarFile(fileobj=content, mode='w', pax_headers={'comment': revision}) as bundle:
        entry = tarfile.TarInfo(f'skillhub-{revision}/docker/Dockerfile.skillhub-backend')
        entry.size = 1024
        bundle.addfile(entry, BytesIO(bytes(entry.size)))
        if case == 'link':
            link = tarfile.TarInfo(f'skillhub-{revision}/link')
            link.type = tarfile.SYMTYPE
            link.linkname = 'docker'
            bundle.addfile(link)
    archive.write_bytes(gzip.compress(content.getvalue(), mtime=0))
    monkeypatch.setenv('KBS_SKILLHUB_ARCHIVE', str(archive))
    monkeypatch.setattr(skillhub, 'SHA256', hashlib.sha256(archive.read_bytes()).hexdigest())
    if case == 'compressed':
        monkeypatch.setattr(skillhub, 'MAX_DOWNLOAD_BYTES', archive.stat().st_size - 1)
    elif case == 'expanded':
        monkeypatch.setattr(skillhub, 'MAX_TAR_BYTES', 1024)
    with pytest.raises(ValueError, match=reason):
        skillhub.source(tmp_path)
    assert list(tmp_path.iterdir()) == [archive]


@pytest.mark.parametrize('volume,network,service', [
    ('demo-skills_database demo-skills', '', ''), ('', 'demo-skills_link foreign', ''), ('', '', 'hub-edge'),
])
def test_never_adopt_a_manual_project(monkeypatch, volume, network, service):
    resources = [Mock(stdout=row.encode()) for row in (volume, network, service)]
    monkeypatch.setattr(skillhub, 'run', Mock(side_effect=resources))
    with pytest.raises(ValueError, match='Existing'):
        skillhub.verify_project('docker', 'demo-skills', {})


def test_missing_credentials_abort_resume_and_do_not_replace_database(monkeypatch):
    volumes = '\n'.join('demo-skills_' + name + ' demo-skills' for name in skillhub.VOLUMES if name != 'bundle')
    resources = [Mock(stdout=row.encode()) for row in (volumes, '', 'hub-mysql')]
    monkeypatch.setattr(skillhub, 'run', Mock(side_effect=resources))
    with pytest.raises(ValueError, match='volumes'):
        skillhub.verify_project('docker', 'demo-skills', {'project': 'demo-skills', 'ready': False})


def test_managed_trust_volume_not_treated_as_a_core_data_migration():
    config = {'volumes': {'hub-trust': {'external': True}, 'data': {'name': 'original'}},
              'services': {'web': {'volumes': [{'source': name, 'type': 'volume', 'target': f'/{name}'}
                                               for name in ('hub-trust', 'data')]}}}
    assert releases.volumes(config, ['web']) == {'web:/data': 'original'}


@pytest.mark.parametrize('port', [None, 9100])
@pytest.mark.parametrize('https', [False, True])
def test_activation_uses_target_release_and_stops_only_after_verification(tmp_path, monkeypatch, port, https):
    api = Mock(PLATFORM=(), KNOWLEDGE=(), STORES=(), ENGINES=())
    api.read_project.side_effect = [{'name': 'demo', 'services': {'identity': {}}}, {}]
    api.stores_for.return_value = ()
    api.check_http.return_value = ('http://localhost', 'http://localhost')
    monkeypatch.setattr(releases, 'release_commands', lambda *_: ([], []))
    monkeypatch.setattr(releases, 'verify', lambda *_: api.verified())
    release = {'images': {'desktop-https': 'nginx'} if https else {}, 'skillhub_port': port, 'ids': {}}
    monkeypatch.setenv('KBS_PRIVATE_SKILLHUB', 'off' if port else 'on')
    releases.activate(api, tmp_path / 'releases', release, set())
    order = [call[0] for call in api.mock_calls]
    gateway_starts = [c for c in api.run_up.call_args_list if 'desktop-https' in c.args[1]]
    assert len(gateway_starts) == int(https)
    if port:
        assert order.index('skillhub.prepare') < order.index('run_up')
        api.skillhub.stop.assert_not_called()
    else:
        assert order.index('verified') < order.index('skillhub.stop')
        api.skillhub.prepare.assert_not_called()


@pytest.mark.parametrize('action', ['status', 'logs', 'restart', 'stop'])
def test_manage_gallery_and_desktop_gateway_together(tmp_path, monkeypatch, action):
    overlay = tmp_path / 'compose.https.json'
    overlay.write_text('{"services":{"desktop-https":{}}}', encoding='utf-8')
    app = ['app', '-f', str(overlay)]
    monkeypatch.setenv('KBS_ENTERPRISE_PROJECT', 'demo')
    monkeypatch.setenv('KBS_SECRETS_DIR', str(tmp_path))
    monkeypatch.setattr(start, 'projects', Mock(return_value=(app, ['knowledge'])))
    state = {'project': 'demo-skills', 'origin': 'https://service.example.net', 'port': 9100}
    monkeypatch.setattr(releases, 'load', Mock(side_effect=[state, {'current': {'skillhub_port': 9100}}]))
    monkeypatch.setattr(skillhub, 'stack', Mock(return_value=(['gallery'], {'HUB_PORT': '9100'})))
    monkeypatch.setattr(start, 'run', Mock())
    monkeypatch.setattr(sys, 'argv', ['start.py', str(tmp_path), action, 'desktop-https', 'hub-edge'])
    start.main()
    calls = start.run.call_args_list
    assert any(c.args[0] == 'app' and 'desktop-https' in c.args for c in calls)
    gallery, = [c for c in calls if c.args[0] == 'gallery']
    assert gallery.kwargs['env'] == {'HUB_PORT': '9100'}
    assert 'desktop-https' not in gallery.args
    assert ('stop' if action == 'stop' else 'hub-edge') in gallery.args
