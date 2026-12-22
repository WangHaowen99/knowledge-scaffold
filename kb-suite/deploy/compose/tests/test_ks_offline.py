from pathlib import Path
import hashlib
import json
import sys
import tarfile
from unittest.mock import patch

import pytest


DEPLOY = Path(__file__).resolve().parents[2]
with patch.object(sys, 'path', [str(DEPLOY / 'ks-offline'), *sys.path]):
    import pack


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
    with tarfile.open(target) as archive:
        assert set(archive.getnames()) == {'images.json', 'images.tar.gz'}
        assert archive.extractfile('images.tar.gz').read() == images.read_bytes()
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    assert digest in (output / 'install.sh').read_text(encoding='utf-8')


@pytest.mark.parametrize('role', ['user-web', 'manager-web'])
def test_stale_web_image_cannot_be_packaged(role):
    with patch.object(pack.subprocess, 'run') as probe:
        probe.return_value.returncode = 1
        with pytest.raises(ValueError, match='missing WorkSwarm marketplace sign-in'):
            pack.web_image(role, 'old-test-image', None)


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
        assert api.skillhub.browser_origin(api, platform, service) == f'http://workswarm.example.org:{port}'
