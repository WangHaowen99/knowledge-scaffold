import asyncio
from pathlib import Path
import hashlib
import json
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
    main = api.PLATFORM + api.stores_for(('dap',)) + api.ENGINES + api.AUTHORIZATION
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
