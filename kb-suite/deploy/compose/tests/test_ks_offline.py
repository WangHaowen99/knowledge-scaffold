import asyncio
from pathlib import Path
import hashlib
import json
import os
import runpy
import sys
import tarfile
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

import pytest


DEPLOY = Path(__file__).resolve().parents[2]
with patch.object(sys, 'path', [str(DEPLOY / 'ks-offline'), *sys.path]):
    import pack
    from pinned_sources import checked_members


def test_delivery_contains_only_runtime_and_matches_installer(tmp_path):
    output = tmp_path / 'out'
    output.mkdir()
    directory = tmp_path / 'runtime'
    directory.mkdir()
    (directory / 'images.json').write_text('{}')
    images = tmp_path / 'images.tar.gz'
    images.write_bytes(b'synthetic image stream')
    (tmp_path / 'secrets.env').write_text('SYNTHETIC=test')
    pack.assemble(directory, images, output)
    target = output / 'workswarm-amd64.tar'
    assert target.stat().st_size <= 64 * 1024
    with tarfile.TarFile(target, mode='r') as archive:
        assert [entry.name for entry in checked_members(archive)] == ['images.json', 'images.tar.gz']
        with archive.extractfile('images.tar.gz') as stream:
            assert stream.read(images.stat().st_size + 1) == images.read_bytes()
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    assert digest in (output / 'install.sh').read_text(encoding='utf-8')


@pytest.mark.parametrize('role', ['user-web', 'manager-web'])
def test_stale_web_image_cannot_be_packaged(role):
    with patch.object(pack.start, 'docker_path', return_value=sys.executable), patch.object(pack, 'run') as probe:
        probe.return_value.returncode = 1
        with pytest.raises(ValueError, match='missing WorkSwarm marketplace sign-in'):
            pack.web_image(role, 'old-test-image', None)


@pytest.mark.parametrize('stale', ['manager', 'manager-web', 'hub-frontend'])
def test_rejects_partial_preset_rollout(stale):
    manifest = {'platform': {'manager': 'manager', 'manager-web': 'manager-web'},
                'hub': {'hub-frontend': 'hub-frontend'}}

    def probe(*args, **kwargs):
        return Mock(returncode=int(stale in args))

    with patch.object(pack.start, 'docker_path', return_value=sys.executable), patch.object(pack, 'run', probe):
        with pytest.raises(ValueError, match=f'{stale}: preset synchronization missing'):
            pack.verify_preset_images(manifest)


def test_export_rejects_incomplete_image_stream(tmp_path):
    stream = asyncio.StreamReader()
    stream.feed_data(b'synthetic partial image')
    stream.feed_eof()
    process = AsyncMock(stdout=stream)
    process.wait.return_value = 1
    with patch.object(pack.start, 'docker_path', return_value=sys.executable), \
            patch.object(asyncio, 'create_subprocess_exec', return_value=process):
        with pytest.raises(ValueError, match='Docker image export failed'):
            asyncio.run(pack.export_images({'platform': {'gateway': 'synthetic'}, 'hub': {}}, tmp_path / 'image.gz'))


def test_missing_hub_image_stops_before_build_or_pull(tmp_path):
    api = pack.start
    main = set().union(*api.offline_groups())
    manifest = {'platform': dict.fromkeys(main, 'platform-test'),
                'hub': dict.fromkeys(api.skillhub.SERVICES, 'hub-test'),
                'revision': api.skillhub.REVISION}
    (tmp_path / 'images.json').write_text(json.dumps(manifest))
    with patch.object(api, 'docker_path', return_value='docker'), \
            patch.object(api.releases, 'image_ids', return_value={'platform-test': 'platform-test'}), \
            patch.object(api.releases, 'pin') as pin:
        with pytest.raises(ValueError, match='hub-mysql'):
            api.releases.offline_images(api, tmp_path)
        pin.assert_not_called()


def test_old_manifest_reports_missing_desktop_before_tagging(tmp_path):
    api = pack.start
    old = api.PLATFORM + api.stores_for(('dap',)) + api.ENGINES + api.AUTHORIZATION
    manifest = {'platform': dict.fromkeys(old, 'old'), 'hub': dict.fromkeys(api.skillhub.SERVICES, 'hub'),
                'revision': api.skillhub.REVISION}
    (tmp_path / 'images.json').write_text(json.dumps(manifest))
    with patch.object(api.releases, 'pin') as pin, pytest.raises(ValueError, match='missing=.*desktop-https'):
        api.releases.offline_images(api, tmp_path)
    pin.assert_not_called()


def test_packaged_runtime_can_render_desktop_https(tmp_path, monkeypatch):
    api = pack.start
    monkeypatch.setenv('KBS_KNOWLEDGE_AUTHZ', 'on')
    monkeypatch.setenv('KBS_AUTH_MODE', 'local')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', 'dap')
    runtime = tmp_path / 'runtime' / pack.ENTERPRISE.relative_to(pack.ROOT)
    for name in pack.ENTERPRISE_FILES:
        pack.copy_text(pack.ENTERPRISE / name, runtime / name)
    monkeypatch.setattr(api.desktop_tls, '__file__', str(runtime / 'desktop_tls.py'))
    state = tmp_path / 'state'
    target = api.desktop_tls.endpoint({}, default_port=18199)
    with patch.object(api.desktop_tls, 'issue_certificate', return_value='synthetic'):
        (state / 'gateway').mkdir(parents=True)
        (state / 'gateway/server.crt').write_bytes(b'synthetic')
        path = api.desktop_tls.prepare(state, target, port=5173, published=18199)
    overlay = json.loads(Path(path).read_text())
    assert overlay['services']['desktop-https']['ports'][0]['published'] == '18199'
    assert api.managed_groups(overlay) == api.offline_groups()
    assert 'user-web:5173' in (state / 'gateway/nginx.conf').read_text()


def test_rejects_outdated_release_even_with_valid_enterprise_labels(monkeypatch):
    release = {'refs': dict.fromkeys(('solution', 'core', 'runtime')), 'inputs': {'authz-admin': 'before'},
               'ids': dict.fromkeys(set().union(*pack.start.offline_groups()), 'synthetic')}
    inputs = dict.fromkeys(pack.start.enterprise_images.ROLES.values(), 'ok')
    release['inputs'].update(inputs)
    monkeypatch.setattr(pack.build_plan, 'inputs', lambda *args, **kwargs: {**inputs, 'authz-admin': 'after'})
    monkeypatch.setattr(pack.start, 'docker_path', lambda: 'docker')
    monkeypatch.setattr(pack.start.releases, 'qualified', lambda *args: True)
    with pytest.raises(ValueError, match='authz-admin'):
        pack.check_release(release)


def test_rejects_stale_gallery_or_adapter(monkeypatch):
    monkeypatch.setattr(pack.start, 'docker_path', lambda: 'docker')
    monkeypatch.setattr(pack.start.releases, 'image_ids', lambda _, names: {names[0]: 'current'})
    with pytest.raises(ValueError, match='hub-frontend'):
        pack.check_marketplace({'hub-frontend': 'old'}, {})
    with pytest.raises(ValueError, match='hub-backend'):
        pack.check_marketplace({'hub-frontend': 'current'}, {'hub-edge': pack.skillhub.adapter_revision()})


def test_offline_desktop_configuration_persists_and_rejects_port_drift(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    script = runtime / 'kb-suite/deploy/ks-offline/verify.py'
    pack.copy_text(pack.HERE / 'verify.py', script)
    (runtime / 'images.json').write_text('{}')
    state = tmp_path / 'state'
    origin = 'https://workswarm.example.org:18199'
    with patch.dict(os.environ, {'KBS_SECRETS_DIR': str(state), 'KBS_PUBLIC_HOST': 'workswarm.example.org',
                                 'IDENTITY_DESKTOP_SERVER_ORIGIN': origin, 'ENT_WEB_PORT': '18199',
                                 'ENT_WEB_BIND': '127.0.0.1', 'ENTERPRISE_TLS_MODE': 'auto'}, clear=True):
        with patch.object(sys, 'path', sys.path.copy()):
            configure = runpy.run_path(str(script))['configure']
        monkeypatch.setitem(configure.__globals__, 'images', lambda: None)
        configure()
        saved = (state / 'deploy.env').read_text()
        assert 'KBS_USER_PORT=18199' in saved
        assert 'IDENTITY_DESKTOP_SERVER_ORIGIN=' + origin in saved
        configure()
        os.environ['ENT_WEB_PORT'] = '18200'
        with pytest.raises(ValueError, match='ENT_WEB_PORT'):
            configure()
        assert (state / 'deploy.env').read_text() == saved


def test_static_override_must_match_release(tmp_path):
    (tmp_path / 'index.html').write_text('synthetic')
    (tmp_path / 'assets').mkdir()
    with patch.object(pack.start, 'docker_path', return_value='docker'), patch.object(pack, 'run') as probe:
        probe.return_value.returncode = 1
        with pytest.raises(ValueError, match='dist does not match'):
            pack.web_image('user-web', 'released', tmp_path)
        probe.assert_called_once()


def test_http_origins_use_browser_host_without_changing_local_probe(monkeypatch):
    api = pack.start
    monkeypatch.setenv('KBS_PUBLIC_HOST', 'workswarm.example.org')
    for service, port in [('user-web', 15199), ('manager-web', 15200)]:
        platform = {'services': {service: {'ports': [{'host_ip': '0.0.0.0', 'published': port}]}}}
        assert api.frontend_url(platform, service) == f'http://127.0.0.1:{port}'
        origin = urlsplit(api.skillhub.browser_origin(api, platform, service))
        assert (origin.scheme, origin.hostname, origin.port) == ('http', 'workswarm.example.org', port)


def test_browser_host_override_preserves_https(monkeypatch):
    monkeypatch.setenv('KBS_PUBLIC_HOST', 'workswarm.example.org')
    with patch.object(pack.start, 'frontend_url', return_value='https://localhost:443'):
        origin = pack.skillhub.browser_origin(pack.start, {}, 'manager-web')
    assert origin == 'https://workswarm.example.org'
