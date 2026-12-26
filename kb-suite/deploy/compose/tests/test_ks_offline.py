import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import secrets
import sys
import tarfile
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.parse import urlsplit

import pytest


DEPLOY = Path(__file__).resolve().parents[2]
with patch.object(sys, 'path', [str(DEPLOY / 'ks-offline'), *sys.path]):
    import pack
    from pinned_sources import checked_members


def _load_verify(tmp_path, manifest, monkeypatch):
    monkeypatch.setenv('KBS_SECRETS_DIR', str(tmp_path / 'state'))
    spec = importlib.util.spec_from_file_location('ks_offline_verify_test', DEPLOY / 'ks-offline/verify.py')
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, 'path', [str(DEPLOY / 'compose/swarm/enterprise'), *sys.path]):
        spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'MANIFEST', manifest)
    monkeypatch.setattr(module, 'STATE', tmp_path / 'state')
    return module


def _full_manifest(backends=('dap', 'weknora'), default_auth_mode='oauth2-demo'):
    api = pack.start
    services = tuple(sorted(set().union(*api.offline_groups(backends))))
    platform = {name: f'sha256:{index:064x}' for index, name in enumerate(services, start=1)}
    hub = {name: f'sha256:{index + 100:064x}' for index, name in enumerate(api.skillhub.SERVICES, start=1)}
    return {
        'platform': platform,
        'hub': hub,
        'revision': api.skillhub.REVISION,
        'backends': list(backends),
        'default_auth_mode': default_auth_mode,
    }


def _valid_oauth2_config(work_origin='https://workswarm.example.org', secret=None):
    return {
        'connections': [{
            'provider_type': 'oauth2_userinfo',
            'connection_id': 'staff',
            'name': '员工统一认证',
            'issuer': 'https://sso.example.org/saaslogin1/oauth2',
            'organization_id': 'org_staff',
            'client_id': 'synthetic-client',
            'client_secret': secret or secrets.token_urlsafe(24),
            'redirect_uri': f'{work_origin}/idp/v1/auth/federation/staff/callback',
            'authorization_endpoint': 'https://sso.example.org/saaslogin1/oauth2/authorize',
            'token_endpoint': 'https://sso.example.org/saaslogin1/oauth2/accesstoken',
            'userinfo_endpoint': 'https://sso.example.org/saaslogin1/oauth2/userinfo',
            'scope': 'base.profile',
            'display': 'page',
            'userinfo_auth': 'query',
            'pkce': False,
            'handoff_access_token': False,
            'subject_field': 'uuid',
            'subject_prefix': 'uuid~',
            'user_id_strategy': 'external_subject',
            'name_fields': ['displayName', 'cn'],
        }]
    }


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
    example = output / 'deploy.example.env'
    assert example.is_file()
    assert 'KBS_KNOWLEDGE_BACKENDS=dap,weknora' in example.read_text(encoding='utf-8')
    if os.name != 'nt':
        assert example.stat().st_mode & 0o777 == 0o644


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
    async def run_export():
        stream = asyncio.StreamReader()
        stream.feed_data(b'synthetic partial image')
        stream.feed_eof()
        process = AsyncMock(stdout=stream)
        process.wait.return_value = 1
        with patch.object(pack.start, 'docker_path', return_value=sys.executable), \
                patch.object(asyncio, 'create_subprocess_exec', return_value=process):
            with pytest.raises(ValueError, match='Docker image export failed'):
                await pack.export_images({'platform': {'gateway': 'synthetic'}, 'hub': {}}, tmp_path / 'image.gz')

    asyncio.run(run_export())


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


def test_offline_pack_probes_actual_handbook_without_network(monkeypatch):
    expected = 'a' * 64
    monkeypatch.setattr(pack.build_plan, 'manual_digest', lambda: expected)
    docker = Mock(side_effect=['b' * 64, expected])
    monkeypatch.setattr(pack, 'docker', docker)
    with pytest.raises(ValueError, match='Stale knowledge manual'):
        pack.check_manual('synthetic')
    assert pack.check_manual('synthetic') == expected
    assert '--network=none' in docker.call_args.args and '--pull=never' in docker.call_args.args


def test_offline_manual_mismatch_stops_before_configuration(tmp_path, monkeypatch):
    manifest = _full_manifest()
    manifest['manual'] = 'a' * 64
    verify = _load_verify(tmp_path, manifest, monkeypatch)
    configure = Mock()
    docker = Mock(side_effect=['b' * 64, manifest.get('manual')])
    monkeypatch.setattr(verify, 'images', Mock())
    monkeypatch.setattr(verify, 'docker', docker)
    monkeypatch.setattr(verify.setup_wizard, 'configure_offline', configure)
    with pytest.raises(ValueError, match='knowledge manual'):
        verify.configure()
    configure.assert_not_called()
    verify.configure()
    configure.assert_called_once_with(verify.STATE, manifest, enterprise_dir=verify.ENTERPRISE)
    assert '--pull=never' in docker.call_args.args and '--network=none' in docker.call_args.args
    assert manifest.get('platform', {}).get('kb-gateway') in docker.call_args.args


def test_invalid_manifest_is_reported_when_loaded(tmp_path, monkeypatch):
    verify = _load_verify(tmp_path, None, monkeypatch)
    monkeypatch.setattr(verify, 'ROOT', tmp_path)
    (tmp_path / 'images.json').write_text('{', encoding='utf-8')
    with pytest.raises(ValueError, match='Offline manifest validation failed'):
        verify.configure()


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
        with patch.object(sys, 'path', [str(pack.ENTERPRISE), *sys.path]):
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


def _prepare_pack_settings(tmp_path, backends=('dap', 'weknora'), login_mode='oauth2-demo'):
    api = pack.start
    state = tmp_path / 'settings/enterprise'
    rel_dir = state / 'releases/20261222-test'
    rel_dir.mkdir(parents=True)
    services = tuple(sorted(set().union(*api.offline_groups(backends))))
    ids = {name: f'sha256:{index:064x}' for index, name in enumerate(services, start=1)}
    if login_mode == 'oauth2-demo':
        ids['employee-idp'] = ids['identity']
    refs = {name: {'sha': '1' * 40} for name in ('solution', 'core', 'runtime')}
    refs['solution']['trees'] = dict.fromkeys(pack.build_plan.TREES, '1' * 40)
    computed_inputs = pack.build_plan.inputs(refs, authz=True, backends=backends)
    history = {
        'current': {
            'version': '20261222-test',
            'projects': ['demo-ent', 'demo-kb'],
            'backends': list(backends),
            'skillhub_port': 9002,
            'refs': refs,
            'inputs': computed_inputs,
            'ids': ids,
        }
    }
    (state / 'releases/history.json').write_text(json.dumps(history), encoding='utf-8')
    (rel_dir / 'knowledge-service.json').write_text('{}', encoding='utf-8')
    hub_dir = state / 'skillhub'
    hub_dir.mkdir(parents=True)
    (hub_dir / 'installation.json').write_text(
        json.dumps({'ready': True, 'project': 'demo-ent-skills'}), encoding='utf-8',
    )
    if login_mode:
        (state / 'login-mode').write_text(login_mode + '\n', encoding='utf-8')
    return tmp_path / 'settings'


def _mock_pack_docker(*args, **kwargs):
    if args[-1] == 'kb_gateway.manual_bundle':
        return 'a' * 64
    if args[:2] == ('ps', '-a'):
        return '\n'.join(f'cid-{idx}' for idx in range(len(pack.skillhub.SERVICES)))
    if args[0] == 'inspect':
        rev = pack.skillhub.adapter_revision()
        rows = []
        for idx, name in enumerate(pack.skillhub.SERVICES, start=1):
            label = rev if name in ('hub-edge', 'hub-backend') else ''
            rows.append(f'{name} sha256:{idx + 200:064x} {label}'.strip())
        return '\n'.join(rows)
    if args[:2] == ('image', 'inspect'):
        count = len(args) - 4
        return '\n'.join(['linux/amd64'] * count)
    return ''


def test_pack_inventory_supports_all_backends_and_records_default_auth_mode(tmp_path, monkeypatch):
    settings = _prepare_pack_settings(tmp_path, backends=('dap', 'weknora'), login_mode='oauth2-demo')
    monkeypatch.setattr(pack, 'docker', _mock_pack_docker)
    monkeypatch.setattr(pack.build_plan, 'manual_digest', Mock(return_value='a' * 64))
    monkeypatch.setattr(pack.start.releases, 'qualified', lambda *a: True)
    gallery_idx = pack.skillhub.SERVICES.index('hub-frontend') + 1
    monkeypatch.setattr(
        pack.start.releases, 'image_ids',
        lambda _d, names: {names[0]: f'sha256:{gallery_idx + 200:064x}'},
    )
    manifest, spec = pack.inventory(settings)
    assert manifest.get('manual') == 'a' * 64
    assert manifest['backends'] == ['dap', 'weknora']
    assert manifest['default_auth_mode'] == 'oauth2-demo'
    assert 'employee-idp' not in manifest['platform']
    assert 'desktop-https' in manifest['platform']
    assert {'weknora-app', 'weknora-adapter', 'dap-knowledge', 'dap-adapter'} <= set(manifest['platform'])
    assert 'build' in manifest and manifest['build']['release'] == '20261222-test'
    assert spec.name == 'knowledge-service.json'


@pytest.mark.parametrize('backend, missing', [('dap', 'weknora'), ('weknora', 'dap')])
def test_pack_inventory_rejects_partial_backends_unless_explicitly_allowed(tmp_path, monkeypatch, backend, missing):
    settings = _prepare_pack_settings(tmp_path, backends=(backend,), login_mode='local')
    monkeypatch.setattr(pack, 'docker', _mock_pack_docker)
    digest = Mock(return_value='a' * 64)
    monkeypatch.setattr(pack.build_plan, 'manual_digest', digest)
    monkeypatch.setattr(pack.start.releases, 'qualified', lambda *a: True)
    gallery_idx = pack.skillhub.SERVICES.index('hub-frontend') + 1
    monkeypatch.setattr(
        pack.start.releases, 'image_ids',
        lambda _d, names: {names[0]: f'sha256:{gallery_idx + 200:064x}'},
    )
    with pytest.raises(ValueError, match=missing):
        pack.inventory(settings)
    manifest, _ = pack.inventory(settings, allow_partial_backends=True)
    if backend == 'dap':
        assert manifest.get('manual') == 'a' * 64
    else:
        assert 'manual' not in manifest
        digest.assert_not_called()
    assert manifest['backends'] == [backend]
    assert manifest['default_auth_mode'] == 'local'
    assert f'{missing}-adapter' not in manifest['platform']


def test_pack_stage_includes_federation_demo_and_weknora_files(tmp_path):
    settings = tmp_path / 'settings'
    hub_src = settings / 'enterprise/skillhub' / ('skillhub-' + pack.skillhub.REVISION)
    for rel in ('docker/compose_credentials.py', 'docker/mysql-credentials.sh', 'docker/mysql-init/01-init.sh',
                'sql/baseline/openjiuwen_market/DDL/market_assets.sql'):
        target = hub_src / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('-- synthetic\n', encoding='utf-8')
    spec = tmp_path / 'knowledge-service.json'
    spec.write_text('{}', encoding='utf-8')
    manifest = _full_manifest()
    staged = tmp_path / 'runtime'
    pack.stage(staged, settings, manifest, spec)
    expected_files = (
        'kb-suite/deploy/compose/deploy.example.env',
        'kb-suite/deploy/compose/weknora/bootstrap.py',
        'kb-suite/deploy/compose/swarm/enterprise/setup_wizard.py',
        'kb-suite/deploy/compose/swarm/enterprise/compose.federation.yaml',
        'kb-suite/deploy/compose/swarm/enterprise/compose.federation-only.yaml',
        'kb-suite/deploy/compose/swarm/enterprise/native/compose.demo.yaml',
        'kb-suite/deploy/compose/swarm/enterprise/federation/connections.example.json',
        'kb-suite/deploy/compose/swarm/enterprise/federation/demo_login.html',
        'kb-suite/deploy/compose/swarm/enterprise/federation/employee-login.css',
        'kb-suite/deploy/compose/swarm/enterprise/federation/employee-login.js',
        'kb-suite/deploy/compose/swarm/enterprise/federation/login/blueprint.svg',
        'kb-suite/deploy/compose/swarm/enterprise/federation/login/theme.css',
        'kb-suite/deploy/compose/swarm/enterprise/federation/oauth_userinfo.py',
    )
    for rel in expected_files:
        assert (staged / rel).is_file(), f'missing staged file: {rel}'


@pytest.mark.parametrize('auth_mode,backends', [
    ('local', ('dap',)),
    ('oauth2', ('dap', 'weknora')),
    ('oauth2-demo', ('weknora',)),
])
def test_offline_images_and_selection_support_modes_and_backend_subsets(tmp_path, monkeypatch, auth_mode, backends):
    api = pack.start
    manifest = _full_manifest(('dap', 'weknora'), default_auth_mode='oauth2-demo')
    (tmp_path / 'images.json').write_text(json.dumps(manifest), encoding='utf-8')
    all_ids = manifest['platform'] | manifest['hub']
    monkeypatch.setenv('KBS_AUTH_MODE', auth_mode)
    monkeypatch.setenv('KBS_KNOWLEDGE_AUTHZ', 'on')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', ','.join(backends))
    with patch.object(api, 'docker_path', return_value='docker'), \
            patch.object(api.releases, 'image_ids', return_value={v: v for v in all_ids.values()}), \
            patch.object(api.releases, 'pin') as pin:
        offline, packaged = api.releases.offline_images(api, tmp_path)
    assert packaged == ('dap', 'weknora')
    pin.assert_called_once()
    groups = api.managed_groups()
    candidate = {'images': {name: 'synthetic' for group in groups for name in group}}
    selected_ids = api.releases._select_offline_ids(candidate, offline, packaged)
    assert set(selected_ids) == set(candidate['images'])
    if auth_mode == 'oauth2-demo':
        assert selected_ids['employee-idp'] == offline['identity']
    if 'weknora' not in backends:
        assert 'weknora-app' not in selected_ids


def test_offline_selection_rejects_unpackaged_backend(monkeypatch):
    api = pack.start
    manifest = _full_manifest(('dap',), default_auth_mode='local')
    monkeypatch.setenv('KBS_AUTH_MODE', 'local')
    monkeypatch.setenv('KBS_KNOWLEDGE_AUTHZ', 'on')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', 'dap,weknora')
    candidate = {'images': dict.fromkeys(manifest['platform'], 'synthetic')}
    with pytest.raises(ValueError, match='weknora'):
        api.releases._select_offline_ids(candidate, manifest['platform'], ('dap',))


def test_offline_reexecute_matches_selected_ids_without_false_mismatch(tmp_path, monkeypatch):
    api = pack.start
    manifest = _full_manifest(('dap', 'weknora'), default_auth_mode='oauth2-demo')
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    (bundle / 'images.json').write_text(json.dumps(manifest), encoding='utf-8')
    monkeypatch.setenv('KBS_OFFLINE_BUNDLE', str(bundle))
    monkeypatch.setenv('KBS_AUTH_MODE', 'oauth2-demo')
    monkeypatch.setenv('KBS_KNOWLEDGE_AUTHZ', 'on')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', 'dap')
    monkeypatch.setenv('KBS_PRIVATE_SKILLHUB', 'on')
    monkeypatch.setenv('KBS_ENTERPRISE_PROJECT', 'demo-ent')
    monkeypatch.setenv('KBS_PROJECT', 'demo-kb')
    root = tmp_path / 'settings/enterprise/releases'
    (root / 'v1').mkdir(parents=True)
    (root / 'v1/knowledge-service.json').write_text('{}', encoding='utf-8')
    for marker in ('prepared', 'projects.json', 'manager.ready', 'dap.ready', 'authz.ready', 'access.ready'):
        (root.parent / marker).write_text('1\n', encoding='utf-8')
    groups = api.managed_groups()
    selected_ids = {}
    for group in groups:
        for name in group:
            selected_ids[name] = (
                manifest['platform']['identity'] if name == 'employee-idp' else manifest['platform'][name]
            )
    current = {
        'version': 'v1', 'projects': ['demo-ent', 'demo-kb'], 'volumes': {}, 'ids': selected_ids,
        'images': dict.fromkeys(selected_ids, 'synthetic'), 'config': dict.fromkeys(selected_ids, 'sig'),
        'skillhub_port': 9002,
    }
    api.releases.save(root / 'history.json', {'current': current})
    all_ids = manifest['platform'] | manifest['hub']
    fake_configs = [
        {'name': 'demo-ent', 'volumes': {}, 'services': {n: {'image': 'synthetic'} for n in groups[0]}},
        {'name': 'demo-kb', 'volumes': {}, 'services': {n: {'image': 'synthetic'} for n in groups[1]}},
    ]

    def fake_image_ids(_docker, names):
        return {name: name for name in names if name in set(all_ids.values())}

    with patch.object(api, 'docker_path', return_value='docker'), \
            patch.object(api.releases, 'run', return_value=Mock(stdout=b'')), \
            patch.object(api.releases, 'image_ids', side_effect=fake_image_ids), \
            patch.object(api.releases, 'pin'), \
            patch.object(api.releases, 'inventory', return_value={}), \
            patch.object(api.releases, 'apply') as apply_mock, \
            patch.object(api.first_install, 'prepare'), \
            patch.object(api.first_install, 'verify_installation'), \
            patch.object(api, 'projects', return_value=(['app'], ['kb'])), \
            patch.object(api.skillhub, 'connect', return_value=['app']), \
            patch.object(api, 'read_project', side_effect=fake_configs), \
            patch.object(api, 'check_networks'), \
            patch.object(api, 'check_authorization'):
        api.releases.execute(api, tmp_path / 'settings', root, 'up')
    apply_mock.assert_called_once()


def test_offline_configure_weknora_never_pulls_or_builds(tmp_path, monkeypatch):
    monkeypatch.setenv('KBS_OFFLINE_BUNDLE', str(tmp_path))
    weknora_secret = secrets.token_hex(12)
    (tmp_path / 'weknora.env').write_text(f'WEKNORA_ADMIN_PASSWORD={weknora_secret}\n', encoding='utf-8')
    (tmp_path / 'secrets.env').write_text('KBS_LLM_BASE_URL=http://127.0.0.1:1/v1\n', encoding='utf-8')
    calls = []

    def record(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(pack.start.provision, 'run', record)
    pack.start.provision.configure_weknora(['compose'], tmp_path)
    assert len(calls) == 2
    assert '--pull' in calls[0] and 'never' in calls[0]
    assert '--no-build' in calls[1] and '--pull' in calls[1] and 'never' in calls[1]


def test_verify_configure_interactive_oauth2_imports_and_validates_connections(tmp_path, monkeypatch):
    manifest = _full_manifest(('dap', 'weknora'), default_auth_mode='oauth2-demo')
    verify = _load_verify(tmp_path, manifest, monkeypatch)
    for key in ('KBS_PUBLIC_HOST', 'KBS_WEB_BIND', 'KBS_AUTH_MODE', 'KBS_KNOWLEDGE_BACKENDS',
                'KBS_USER_PORT', 'KBS_MANAGER_PORT', 'KBS_SKILLHUB_PORT', 'KBS_DEMO_IDP_PORT',
                'KBGW_PORT', 'LF_ENGINE_PORT', 'DA_ENGINE_PORT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(verify, 'images', Mock())
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    bad_dir = tmp_path / 'bad'
    bad_dir.mkdir()
    (bad_dir / 'connections.json').write_text('{}', encoding='utf-8')
    good_dir = tmp_path / 'good'
    good_dir.mkdir()
    work_origin = 'http://workswarm.example.org:16199'  # NOSONAR(S5332) Synthetic offline workbench test.
    (good_dir / 'connections.json').write_text(json.dumps(_valid_oauth2_config(work_origin)), encoding='utf-8')
    answers = [
        'workswarm.example.org',
        '2',
        'dap',
        '16199',
        '16200',
        '9102',
        'n',
        str(bad_dir),
        str(good_dir),
    ]
    monkeypatch.setattr('builtins.input', Mock(side_effect=answers))
    verify.configure()
    env_values = verify.read_env_file(tmp_path / 'state/deploy.env')
    assert env_values['KBS_PUBLIC_HOST'] == 'workswarm.example.org'
    assert env_values['KBS_WEB_BIND'] == '0.0.0.0'
    assert env_values['KBS_AUTH_MODE'] == 'oauth2'
    assert env_values['KBS_KNOWLEDGE_BACKENDS'] == 'dap'
    assert env_values['KBS_USER_PORT'] == '16199'
    assert env_values['WORK_ORIGIN'] == work_origin
    copied = tmp_path / 'state/federation/connections.json'
    assert copied.is_file()
    if os.name != 'nt':
        assert copied.stat().st_mode & 0o777 == 0o600


def test_verify_configure_interactive_oauth2_runs_wizard_on_blank_path(tmp_path, monkeypatch):
    manifest = _full_manifest(('dap', 'weknora'), default_auth_mode='local')
    verify = _load_verify(tmp_path, manifest, monkeypatch)
    for key in ('KBS_PUBLIC_HOST', 'KBS_WEB_BIND', 'KBS_AUTH_MODE', 'KBS_KNOWLEDGE_BACKENDS',
                'KBS_USER_PORT', 'KBS_MANAGER_PORT', 'KBS_SKILLHUB_PORT', 'KBS_DEMO_IDP_PORT',
                'KBGW_PORT', 'LF_ENGINE_PORT', 'DA_ENGINE_PORT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(verify, 'images', Mock())
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    captured = {}

    def fake_wizard(state):
        captured['state'] = state
        captured['work_origin'] = os.environ.get('WORK_ORIGIN')
        (state / 'federation').mkdir(parents=True, exist_ok=True)
        (state / 'federation/connections.json').write_text('{}', encoding='utf-8')

    monkeypatch.setattr(verify.employee, '_wizard', fake_wizard)
    answers = ['', '2', '', '', '', '', 'n', '']
    monkeypatch.setattr('builtins.input', Mock(side_effect=answers))
    verify.configure()
    assert captured.get('state') == tmp_path / 'state'
    assert captured.get('work_origin') == 'http://127.0.0.1:15199'
    env_values = verify.read_env_file(tmp_path / 'state/deploy.env')
    assert env_values['KBS_KNOWLEDGE_BACKENDS'] == 'dap,weknora'
    assert env_values['KBS_AUTH_MODE'] == 'oauth2'


def test_verify_configure_interactive_demo_prompts_demo_and_advanced_ports(tmp_path, monkeypatch):
    manifest = _full_manifest(('dap', 'weknora'), default_auth_mode='oauth2-demo')
    verify = _load_verify(tmp_path, manifest, monkeypatch)
    for key in ('KBS_PUBLIC_HOST', 'KBS_WEB_BIND', 'KBS_AUTH_MODE', 'KBS_KNOWLEDGE_BACKENDS',
                'KBS_USER_PORT', 'KBS_MANAGER_PORT', 'KBS_SKILLHUB_PORT', 'KBS_DEMO_IDP_PORT',
                'KBGW_PORT', 'LF_ENGINE_PORT', 'DA_ENGINE_PORT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(verify, 'images', Mock())
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    answers = ['', '', '', '', '', '', '8770', '15298', 'y', '5295', '5296', '5297']
    monkeypatch.setattr('builtins.input', Mock(side_effect=answers))
    verify.configure()
    env_values = verify.read_env_file(tmp_path / 'state/deploy.env')
    assert env_values['KBS_AUTH_MODE'] == 'oauth2-demo'
    assert env_values['KBS_DEMO_IDP_PORT'] == '15298'
    assert env_values['KBGW_PORT'] == '5295'
    assert env_values['LF_ENGINE_PORT'] == '5296'
    assert env_values['DA_ENGINE_PORT'] == '5297'


@pytest.mark.parametrize('auth_mode,backends', [
    ('oauth2', ('dap',)),
    ('oauth2-demo', ('dap', 'weknora')),
    ('local', ('weknora',)),
])
def test_verify_services_matches_selected_mode_and_backends(tmp_path, monkeypatch, auth_mode, backends):
    manifest = _full_manifest(('dap', 'weknora'), default_auth_mode='oauth2-demo')
    verify = _load_verify(tmp_path, manifest, monkeypatch)
    state = tmp_path / 'state'
    (state / 'enterprise').mkdir(parents=True)
    (state / 'enterprise/login-mode').write_text(auth_mode + '\n', encoding='utf-8')
    (state / 'enterprise/backends-mode').write_text(','.join(backends) + '\n', encoding='utf-8')
    (state / 'deploy.env').write_text(
        'KBS_PUBLIC_HOST=127.0.0.1\nKBS_WEB_BIND=127.0.0.1\n'
        'KBS_USER_PORT=15199\nKBS_MANAGER_PORT=15200\nKBS_SKILLHUB_PORT=9002\n'
        'KBS_SKILLHUB_ORIGIN=http://127.0.0.1:9002\nWORK_ORIGIN=http://127.0.0.1:15199\n',
        encoding='utf-8',
    )
    if auth_mode == 'oauth2':
        (state / 'federation').mkdir()
        (state / 'federation/connections.json').write_text(
            json.dumps(_valid_oauth2_config('http://127.0.0.1:15199')), encoding='utf-8',
        )
    monkeypatch.setenv('KBS_ENTERPRISE_PROJECT', 'demo-ent')
    monkeypatch.setenv('KBS_PROJECT', 'demo-kb')
    checked = {}

    def fake_verify_project(project, expected):
        checked[project] = expected
        return {name: f'cid-{name}' for name in expected}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, _limit):
            return b'/workswarm-http-uuid.js http://127.0.0.1:9002'

    fake_http = MagicMock()
    fake_http.getresponse.return_value = FakeResponse()
    monkeypatch.setattr(verify, 'verify_project', fake_verify_project)
    monkeypatch.setattr(verify, 'docker', Mock())
    monkeypatch.setattr(verify, 'HTTPConnection', Mock(return_value=fake_http))
    entry_check = Mock()
    monkeypatch.setattr(verify.employee, 'check_entry', entry_check)
    verify.services()
    ent_services = checked.get('demo-ent', {})
    kb_services = checked.get('demo-kb', {})
    assert ('employee-idp' in ent_services) == (auth_mode == 'oauth2-demo')
    assert ('weknora-app' in kb_services) == ('weknora' in backends)
    assert ('dap-knowledge' in kb_services) == ('dap' in backends)
    assert entry_check.call_count == (1 if auth_mode == 'oauth2' else 0)


@pytest.mark.parametrize('auth_mode', ['local', 'oauth2', 'oauth2-demo'])
def test_first_install_interactive_model_prompt_supports_placeholder_and_real(tmp_path, monkeypatch, capsys, auth_mode):
    first = pack.start.first_install
    monkeypatch.setenv('KBS_AUTH_MODE', auth_mode)
    monkeypatch.setenv('KBS_KNOWLEDGE_AUTHZ', 'on')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', 'dap,weknora')
    for key in ('KBS_LLM_BASE_URL', 'KBS_LLM_API_KEY', 'DA_KB_CHAT_MODEL', 'DA_KB_EMBED_MODEL',
                'DA_MODEL_NAME', 'LF_MODEL_NAME', 'WEKNORA_CHAT_MODEL', 'WEKNORA_EMBED_MODEL'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', Mock(side_effect=['', '', '']))
    monkeypatch.setattr(first.getpass, 'getpass', Mock(return_value=''))
    first.model_settings(tmp_path)
    captured = capsys.readouterr()
    assert not captured.out
    assert 'KBS_LLM_BASE_URL' in captured.err and 'DA_KB_CHAT_MODEL' in captured.err
    saved = first.values(tmp_path / 'secrets.env')
    assert saved['KBS_LLM_BASE_URL'] == first.DEMO_OFFLINE
    assert saved['KBS_LLM_API_KEY'] and saved['KBS_LLM_API_KEY'] not in captured.err
    assert saved['DA_KB_CHAT_MODEL'] == 'login-only'
    assert saved['DA_KB_EMBED_MODEL'] == 'login-only'
    assert saved['WEKNORA_CHAT_MODEL'] == 'login-only'
    assert saved['WEKNORA_EMBED_MODEL'] == 'login-only'


def test_first_install_interactive_real_url_requires_nonempty_key_and_syncs_models(tmp_path, monkeypatch):
    first = pack.start.first_install
    monkeypatch.setenv('KBS_AUTH_MODE', 'oauth2-demo')
    monkeypatch.setenv('KBS_KNOWLEDGE_AUTHZ', 'on')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', 'dap,weknora')
    for key in ('KBS_LLM_BASE_URL', 'KBS_LLM_API_KEY', 'DA_KB_CHAT_MODEL', 'DA_KB_EMBED_MODEL',
                'DA_MODEL_NAME', 'LF_MODEL_NAME', 'WEKNORA_CHAT_MODEL', 'WEKNORA_EMBED_MODEL'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', Mock(side_effect=['https://llm.example.org/v1']))
    monkeypatch.setattr(first.getpass, 'getpass', Mock(return_value=''))
    with pytest.raises(ValueError, match='KBS_LLM_API_KEY'):
        first.model_settings(tmp_path)
    api_key = secrets.token_urlsafe(24)
    monkeypatch.setattr('builtins.input', Mock(side_effect=[
        'https://llm.example.org/v1', 'custom-chat', 'custom-embed',
    ]))
    monkeypatch.setattr(first.getpass, 'getpass', Mock(return_value=api_key))
    first.model_settings(tmp_path)
    saved = first.values(tmp_path / 'secrets.env')
    assert saved['KBS_LLM_BASE_URL'] == 'https://llm.example.org/v1'
    assert saved['KBS_LLM_API_KEY'] == api_key
    assert saved['DA_KB_CHAT_MODEL'] == 'custom-chat'
    assert saved['DA_MODEL_NAME'] == 'custom-chat'
    assert saved['LF_MODEL_NAME'] == 'custom-chat'
    assert saved['WEKNORA_CHAT_MODEL'] == 'custom-chat'
    assert saved['DA_KB_EMBED_MODEL'] == 'custom-embed'
    assert saved['WEKNORA_EMBED_MODEL'] == 'custom-embed'


def test_user_web_nginx_sub_filters_use_distinct_anchors():
    enterprise = DEPLOY / 'compose/swarm/enterprise'
    gallery = (enterprise / 'private-hub/gallery.conf').read_text(encoding='utf-8')
    fed_only = (enterprise / 'compose.federation-only.yaml').read_text(encoding='utf-8')
    http_uuid = (enterprise / 'http-uuid.conf').read_text(encoding='utf-8')
    import re
    anchors = []
    for text in (gallery, fed_only, http_uuid):
        match = re.search(r"sub_filter\s+'([^']+)'", text)
        assert match is not None
        anchors.append(match.group(1))
    assert len(set(anchors)) == len(anchors)


def test_pack_progress_logs_during_export_and_assemble(tmp_path, monkeypatch):
    records = []

    class CaptureHandler(pack.logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = CaptureHandler()
    pack.LOG.addHandler(handler)
    try:
        monkeypatch.setattr(pack, 'PROGRESS_INTERVAL_SECONDS', 0.0)
        images_gz = tmp_path / 'images.tar.gz'

        async def run_export():
            stream = asyncio.StreamReader()
            stream.feed_data(b'a' * 4096)
            stream.feed_data(b'b' * 4096)
            stream.feed_eof()
            process = AsyncMock(stdout=stream)
            process.wait.return_value = 0
            with patch.object(pack.start, 'docker_path', return_value=sys.executable), \
                    patch.object(pack, '_estimate_images_bytes', return_value=8192), \
                    patch.object(asyncio, 'create_subprocess_exec', return_value=process):
                await pack.export_images({'platform': {'gateway': 'sha256:' + '1' * 64}, 'hub': {}}, images_gz)

        asyncio.run(run_export())
        stage_dir = tmp_path / 'scratch/runtime'
        stage_dir.mkdir(parents=True)
        (stage_dir / 'images.json').write_text('{}', encoding='utf-8')
        out_dir = tmp_path / 'out'
        out_dir.mkdir()
        pack.assemble(stage_dir, images_gz, out_dir)
    finally:
        pack.LOG.removeHandler(handler)
    joined = '\n'.join(records)
    assert '[3/5] Exporting and compressing' in joined
    assert 'Export progress:' in joined
    assert '[4/5] Assembling workswarm-amd64.tar' in joined
    assert 'Archive write progress:' in joined
    assert '[5/5] Calculating SHA-256' in joined
    assert 'SHA-256 progress:' in joined
    assert (out_dir / 'workswarm-amd64.tar').is_file()
    assert (out_dir / 'install.sh').is_file()


def test_pack_runtime_files_cover_all_federation_compose_and_hub_runtime_assets():
    staged = {path.resolve() for path in pack.runtime_files()}
    enterprise = DEPLOY / 'compose/swarm/enterprise'
    # Every compose*.yaml, federation/* asset, and non-test private-hub runtime file must be collected automatically.
    for path in enterprise.glob('compose*.yaml'):
        assert path.resolve() in staged, f'missing enterprise compose file: {path.name}'
    for path in (enterprise / 'federation').rglob('*'):
        if path.is_file() and '__pycache__' not in path.parts and not path.name.endswith('.pyc'):
            assert path.resolve() in staged, f'missing federation runtime file: {path}'
    for path in (enterprise / 'private-hub').rglob('*'):
        is_runtime = path.is_file() and '__pycache__' not in path.parts and not path.name.endswith('.pyc')
        is_excluded = path.name in pack.MARKET_EXCLUDED_FILES or path.name.startswith('test_')
        if is_runtime and not is_excluded:
            assert path.resolve() in staged, f'missing private-hub runtime file: {path}'
    # Tests and docs must remain excluded.
    assert (enterprise / 'private-hub/README.md').resolve() not in staged
    assert (enterprise / 'private-hub/test_enterprise_sso.py').resolve() not in staged


def test_pack_export_logs_heartbeat_while_waiting_for_first_byte(tmp_path, monkeypatch):
    records = []

    class CaptureHandler(pack.logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = CaptureHandler()
    pack.LOG.addHandler(handler)
    try:
        monkeypatch.setattr(pack, 'PROGRESS_INTERVAL_SECONDS', 0.05)

        class DelayedStream:
            def __init__(self):
                self._calls = 0

            async def read(self, _n):
                self._calls += 1
                if self._calls == 1:
                    await asyncio.sleep(0.15)
                    return b'chunk'
                return b''

            def at_eof(self):
                return self._calls > 1

        async def run_export():
            process = AsyncMock(stdout=DelayedStream())
            process.returncode = 0
            process.wait.return_value = 0
            real_wait = asyncio.wait

            async def short_wait(tasks, timeout=None):
                return await real_wait(tasks, timeout=0.05)

            with patch.object(pack.start, 'docker_path', return_value=sys.executable), \
                    patch.object(pack, '_estimate_images_bytes', return_value=0), \
                    patch.object(asyncio, 'wait', side_effect=short_wait), \
                    patch.object(asyncio, 'create_subprocess_exec', return_value=process):
                await pack.export_images({'platform': {'gateway': 'sha256:' + '1' * 64}, 'hub': {}},
                                         tmp_path / 'delayed.tar.gz')

        asyncio.run(run_export())
    finally:
        pack.LOG.removeHandler(handler)
    joined = '\n'.join(records)
    assert 'Waiting for Docker daemon to prepare image layers' in joined


def _setup_offline_upgrade_fixture(tmp_path, monkeypatch, *, new_gateway_id, service='gateway'):
    from types import SimpleNamespace

    api = pack.start
    old_manifest = _full_manifest(('dap', 'weknora'), default_auth_mode='local')
    new_manifest = json.loads(json.dumps(old_manifest))
    new_manifest['platform'][service] = new_gateway_id
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    (bundle / 'images.json').write_text(json.dumps(new_manifest), encoding='utf-8')
    new_spec = tmp_path / 'new-da-spec.json'
    new_spec.write_text('{"version": "v2"}\n', encoding='utf-8')
    monkeypatch.setenv('KBS_OFFLINE_BUNDLE', str(bundle))
    monkeypatch.setenv('KBS_AUTH_MODE', 'local')
    monkeypatch.setenv('KBS_KNOWLEDGE_AUTHZ', 'on')
    monkeypatch.setenv('KBS_KNOWLEDGE_BACKENDS', 'dap,weknora')
    monkeypatch.setenv('KBS_PRIVATE_SKILLHUB', 'on')
    monkeypatch.setenv('KBS_ENTERPRISE_PROJECT', 'demo-ent')
    monkeypatch.setenv('KBS_PROJECT', 'demo-kb')
    monkeypatch.setattr(api, 'DA_SPEC', new_spec)
    root = tmp_path / 'settings/enterprise/releases'
    (root / 'v1').mkdir(parents=True)
    (root / 'v1/knowledge-service.json').write_text('{"version": "v1"}\n', encoding='utf-8')
    for marker in ('prepared', 'projects.json', 'manager.ready', 'dap.ready',
                   'weknora.ready', 'authz.ready', 'access.ready'):
        (root.parent / marker).write_text('1\n', encoding='utf-8')
    groups = api.managed_groups()
    fake_configs = [
        {'name': 'demo-ent', 'volumes': {}, 'services': {n: {'image': 'synthetic'} for n in groups[0]}},
        {'name': 'demo-kb', 'volumes': {}, 'services': {n: {'image': 'synthetic'} for n in groups[1]}},
    ]
    old_ids = {name: old_manifest['platform'][name] for group in groups for name in group}
    config_sigs = {}
    for project in fake_configs:
        for name in project['services']:
            config_sigs[name] = api.releases.signature(project['services'][name], project.get('configs'))
    current = {
        'version': 'v1', 'projects': ['demo-ent', 'demo-kb'], 'volumes': {}, 'ids': old_ids,
        'images': dict.fromkeys(old_ids, 'synthetic'), 'config': config_sigs,
        'skillhub_port': 9002,
    }
    api.releases.save(root / 'history.json', {'current': current})
    all_ids = set(old_manifest['platform'].values()) | set(new_manifest['platform'].values()) | set(
        new_manifest['hub'].values()
    )
    return SimpleNamespace(
        api=api, root=root, current=current, manifest=new_manifest,
        new_spec=new_spec, all_ids=all_ids, fake_configs=fake_configs,
    )


@pytest.mark.parametrize('service', ['gateway', 'kb-gateway'])
def test_offline_upgrade_requires_flag_and_switches_only_changed_images(tmp_path, monkeypatch, service):
    new_gateway_id = 'sha256:' + 'f' * 64
    ctx = _setup_offline_upgrade_fixture(tmp_path, monkeypatch, new_gateway_id=new_gateway_id, service=service)
    api, root, current = ctx.api, ctx.root, ctx.current
    monkeypatch.delenv('KBS_OFFLINE_UPGRADE', raising=False)

    def fake_image_ids(_docker, names):
        return {name: name for name in names if name in ctx.all_ids}

    with patch.object(api, 'docker_path', return_value='docker'), \
            patch.object(api.releases, 'run', return_value=Mock(stdout=b'')), \
            patch.object(api.releases, 'image_ids', side_effect=fake_image_ids), \
            patch.object(api.releases, 'pin'), \
            patch.object(api.releases, 'inventory', return_value={}), \
            patch.object(api.first_install, 'prepare'), \
            patch.object(api.first_install, 'verify_installation'), \
            patch.object(api, 'projects', return_value=(['app'], ['kb'])), \
            patch.object(api.skillhub, 'connect', return_value=['app']), \
            patch.object(api, 'read_project', side_effect=[dict(ctx.fake_configs[0]), dict(ctx.fake_configs[1])]), \
            patch.object(api, 'check_networks'), \
            patch.object(api, 'check_authorization'):
        with pytest.raises(ValueError, match='install.sh --upgrade'):
            api.releases.execute(api, tmp_path / 'settings', root, 'up')

    monkeypatch.setenv('KBS_OFFLINE_UPGRADE', '1')
    running = {name: (image, 'running') for name, image in current['ids'].items()}
    switched = {}

    def fake_switch(_api, _root, old, new, targets):
        switched['old'] = old
        switched['new'] = new
        switched['targets'] = set(targets)
        api.releases.save(_root / 'history.json', {'current': new, 'previous': old})

    with patch.object(api, 'docker_path', return_value='docker'), \
            patch.object(api.releases, 'run', return_value=Mock(stdout=b'')), \
            patch.object(api.releases, 'image_ids', side_effect=fake_image_ids), \
            patch.object(api.releases, 'pin'), \
            patch.object(api.releases, 'inventory', return_value=running), \
            patch.object(api.releases, 'snapshot') as snapshot_mock, \
            patch.object(api.releases, 'switch', side_effect=fake_switch), \
            patch.object(api.first_install, 'prepare'), \
            patch.object(api.first_install, 'verify_installation'), \
            patch.object(api, 'projects', return_value=(['app'], ['kb'])), \
            patch.object(api.skillhub, 'connect', return_value=['app']), \
            patch.object(api, 'read_project', side_effect=[dict(ctx.fake_configs[0]), dict(ctx.fake_configs[1])]), \
            patch.object(api, 'check_networks'), \
            patch.object(api, 'check_authorization'):
        api.releases.execute(api, tmp_path / 'settings', root, 'up')

    assert switched.get('old', {}).get('version') == 'v1'
    assert switched.get('new', {}).get('ids', {}).get(service) == new_gateway_id
    assert switched.get('targets') == {service}
    assert snapshot_mock.call_args.args[4] == ctx.new_spec


def test_offline_upgrade_rolls_back_to_previous_release_when_switch_fails(tmp_path, monkeypatch):
    new_gateway_id = 'sha256:' + 'e' * 64
    ctx = _setup_offline_upgrade_fixture(tmp_path, monkeypatch, new_gateway_id=new_gateway_id)
    api, root, current = ctx.api, ctx.root, ctx.current
    monkeypatch.setenv('KBS_OFFLINE_UPGRADE', '1')
    reference = 'manual-' + 'b' * 32
    monkeypatch.setenv('KBS_MANUAL_ABANDON_PENDING', reference)
    running = {name: (image, 'running') for name, image in current['ids'].items()}
    activated = []

    def fake_activate(_api, _root, release, targets, *, abandon_pending=None):
        activated.append((release['version'], set(targets), abandon_pending))
        if release['version'] != 'v1':
            raise ValueError('simulated health failure')

    def fake_image_ids(_docker, names):
        return {name: name for name in names if name in ctx.all_ids}

    with patch.object(api, 'docker_path', return_value='docker'), \
            patch.object(api.releases, 'run', return_value=Mock(stdout=b'')), \
            patch.object(api.releases, 'image_ids', side_effect=fake_image_ids), \
            patch.object(api.releases, 'pin'), \
            patch.object(api.releases, 'inventory', return_value=running), \
            patch.object(api.releases, 'snapshot'), \
            patch.object(api.releases, 'activate', side_effect=fake_activate), \
            patch.object(api.first_install, 'prepare'), \
            patch.object(api.first_install, 'verify_installation'), \
            patch.object(api, 'projects', return_value=(['app'], ['kb'])), \
            patch.object(api.skillhub, 'connect', return_value=['app']), \
            patch.object(api, 'read_project', side_effect=[dict(ctx.fake_configs[0]), dict(ctx.fake_configs[1])]), \
            patch.object(api, 'check_networks'), \
            patch.object(api, 'check_authorization'):
        with pytest.raises(ValueError, match='previous release restored and verified'):
            api.releases.execute(api, tmp_path / 'settings', root, 'up')

    assert len(activated) == 2
    assert activated[0][0] != 'v1' and activated[0][1] == {'gateway'}
    assert activated[0][2] == reference
    assert activated[1] == ('v1', {'gateway'}, None)
    assert api.releases.load(root / 'history.json')['current']['version'] == 'v1'
    assert not (root / 'pending.json').exists()


def _make_fake_offline_bundle(tmp_path, name, *, marker_text, fail_up=False, fail_verify=False):
    out_dir = tmp_path / name
    out_dir.mkdir()
    stage = tmp_path / f'{name}-stage'
    (stage / 'kb-suite/deploy/ks-offline').mkdir(parents=True)
    (stage / 'kb-suite/deploy/compose').mkdir(parents=True)
    (stage / 'version.txt').write_text(marker_text + '\n', encoding='utf-8')
    (stage / 'images.json').write_text('{}', encoding='utf-8')
    (stage / 'kb-suite/deploy/ks-offline/verify.py').write_text(
        'import os, sys\n'
        'arg = sys.argv[1] if len(sys.argv) > 1 else ""\n'
        'log = os.environ.get("TEST_EVENT_LOG")\n'
        'if log:\n'
        '    open(log, "a", encoding="utf-8").write(f"verify:{arg}:{open(\'version.txt\').read().strip()}\\n")\n'
        f'if arg == "--services" and {fail_verify!r}:\n'
        '    sys.exit("simulated verify failure")\n',
        encoding='utf-8',
    )
    exit_line = 'exit 1' if fail_up else 'exit 0'
    (stage / 'kb-suite/deploy/compose/kbsuite.sh').write_text(
        f'#!/usr/bin/env bash\n'
        f'set -euo pipefail\n'
        f'ver=$(cat version.txt)\n'
        f'printf "kbsuite:%s:upgrade=%s\\n" "$ver" "${{KBS_OFFLINE_UPGRADE:-0}}" >> "$TEST_EVENT_LOG"\n'
        'if [[ -n ${KBS_MANUAL_ABANDON_PENDING:-} ]]; then echo "recovery:$ver" >> "$TEST_EVENT_LOG"; fi\n'
        f'{exit_line}\n',
        encoding='utf-8',
    )
    images = tmp_path / f'{name}-images.tar.gz'
    images.write_bytes(f'images-{name}'.encode())
    pack.assemble(stage, images, out_dir)
    return out_dir


def _fake_install_bin(tmp_path):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir(exist_ok=True)
    docker_bin = bin_dir / 'docker'
    docker_bin.write_text(
        '#!/usr/bin/env bash\n'
        'if [ "$1" = "info" ]; then echo "linux/amd64"; exit 0; fi\n'
        'if [ "$1" = "compose" ] && [ "$2" = "version" ]; then echo "v2.29.0"; exit 0; fi\n'
        'if [ "$1" = "image" ] && [ "$2" = "load" ]; then cat >/dev/null; exit 0; fi\n'
        'exit 0\n',
        encoding='utf-8',
    )
    docker_bin.chmod(0o755)
    openssl_bin = bin_dir / 'openssl'
    openssl_bin.write_text('#!/usr/bin/env bash\necho "OpenSSL 3.0.0"\n', encoding='utf-8')
    openssl_bin.chmod(0o755)
    return bin_dir


@pytest.mark.skipif(os.name == 'nt', reason='install.sh runs on Linux x86_64')
def test_install_sh_upgrade_replaces_runtime_and_restores_on_failure(tmp_path):
    import shutil
    import subprocess

    shell_bin = shutil.which('bash')
    assert shell_bin
    bin_dir = _fake_install_bin(tmp_path)
    v1_dir = _make_fake_offline_bundle(tmp_path, 'bundle-v1', marker_text='v1')
    v2_ok_dir = _make_fake_offline_bundle(tmp_path, 'bundle-v2-ok', marker_text='v2-ok')
    v2_fail_dir = _make_fake_offline_bundle(tmp_path, 'bundle-v2-fail', marker_text='v2-fail', fail_up=True)
    install_dir = tmp_path / 'installed'
    event_log = tmp_path / 'events.log'
    env = dict(
        os.environ,
        PATH=f'{bin_dir}:{os.environ["PATH"]}',
        PYTHON=sys.executable,
        KS_INSTALL_DIR=str(install_dir),
        KS_PROJECT='ks-upg',
        TEST_EVENT_LOG=str(event_log),
    )

    def run_installer(bundle_dir, *extra_args):
        return subprocess.run(  # NOSONAR(S4721) Synthetic install.sh test with local stub binaries
            [shell_bin, str(bundle_dir / 'install.sh'), *extra_args],
            env=env, capture_output=True, text=True, check=False,
        )

    # 1. Fresh install v1
    res = run_installer(v1_dir)
    assert res.returncode == 0, res.stderr
    (install_dir / 'state').mkdir(exist_ok=True)
    (install_dir / 'state/keep.txt').write_text('preserved\n', encoding='utf-8')
    v1_release = (install_dir / '.release').read_text(encoding='utf-8').strip()

    # 2. Running v2 without --upgrade must be rejected
    res = run_installer(v2_ok_dir)
    assert res.returncode != 0
    assert '--upgrade' in res.stderr

    # 3. Running failing v2 with --upgrade restores v1 runtime, .release, and preserves state
    env['KBS_MANUAL_ABANDON_PENDING'] = 'manual-' + 'a' * 32
    res = run_installer(v2_fail_dir, '--upgrade')
    env.pop('KBS_MANUAL_ABANDON_PENDING')
    assert res.returncode != 0
    assert (install_dir / 'runtime/version.txt').read_text(encoding='utf-8').strip() == 'v1'
    assert (install_dir / '.release').read_text(encoding='utf-8').strip() == v1_release
    assert not (install_dir / '.runtime.prev').exists()
    assert (install_dir / 'state/keep.txt').read_text(encoding='utf-8') == 'preserved\n'
    assert 'kbsuite:v1:upgrade=0' in event_log.read_text(encoding='utf-8')
    events = event_log.read_text(encoding='utf-8')
    assert 'recovery:v2-fail' in events and 'recovery:v1' not in events

    # 4. Running healthy v2 with --upgrade updates runtime and .release while preserving state
    res = run_installer(v2_ok_dir, '--upgrade')
    assert res.returncode == 0, res.stderr
    assert (install_dir / 'runtime/version.txt').read_text(encoding='utf-8').strip() == 'v2-ok'
    assert (install_dir / '.release').read_text(encoding='utf-8').strip() != v1_release
    assert not (install_dir / '.runtime.prev').exists()
    assert (install_dir / 'state/keep.txt').read_text(encoding='utf-8') == 'preserved\n'
    assert 'kbsuite:v2-ok:upgrade=1' in event_log.read_text(encoding='utf-8')



