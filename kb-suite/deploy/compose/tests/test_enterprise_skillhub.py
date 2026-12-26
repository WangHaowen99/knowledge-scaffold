import gzip
import hashlib
import importlib.util
import json
from io import BytesIO
import re
import sys
import tarfile
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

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


@pytest.mark.parametrize('external', ['hub-trust', 'hub-presets'])
def test_managed_volume_not_treated_as_a_core_data_migration(external):
    config = {'volumes': {external: {'external': True}, 'data': {'name': 'original'}},
              'services': {'web': {'volumes': [{'source': name, 'type': 'volume', 'target': f'/{name}'}
                                               for name in (external, 'data')]}}}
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
    api.provision.ensure_manual.assert_called_once_with(
        [], {}, api.start_timeout.return_value, api.LOG, abandon_pending=None,
    )
    assert order.index('verified') < order.index('provision.ensure_manual')
    gateway_starts = [c for c in api.run_up.call_args_list if 'desktop-https' in c.args[1]]
    assert len(gateway_starts) == int(https)
    if port:
        assert order.index('skillhub.prepare') < order.index('run_up')
        assert order.index('verified') < order.index('provision.connect_hub_sources')
        api.skillhub.stop.assert_not_called()
    else:
        assert order.index('verified') < order.index('skillhub.stop')
        api.skillhub.prepare.assert_not_called()
        api.provision.connect_hub_sources.assert_not_called()


def test_manual_recovery_runs_only_on_retried_upgrade(tmp_path, monkeypatch):
    api = Mock(PLATFORM=(), KNOWLEDGE=(), ENGINES=(), provision=start.provision)
    api.stores_for.return_value = ()
    api.start_timeout.return_value = 60
    api.check_http.return_value = ('http://localhost', 'http://localhost')
    old = {'version': 'old', 'images': {}, 'ids': {}}
    new = {'version': 'new', 'images': {}, 'ids': {}}
    enabled = {'KBGW_MANUAL_ENABLED': 'true', 'KBGW_AUTHZ_MODE': 'enforce'}
    reference = 'manual-' + 'a' * 32

    def project(command, _names):
        if command == ['app']:
            return {'name': 'demo', 'services': {'identity': {}}}
        environment = enabled if command == ['new'] else {}
        return {'services': {'kb-gateway': {'environment': environment}}}

    api.read_project.side_effect = project
    monkeypatch.setattr(releases, 'release_commands', lambda _, root, release: (['app'], [release.get('version')]))
    monkeypatch.setattr(releases, 'verify', Mock())
    command = Mock(side_effect=[ValueError('synthetic lost response'), None, None])
    monkeypatch.setattr(start.provision, 'run', command)
    monkeypatch.delenv('KBS_MANUAL_ABANDON_PENDING', raising=False)
    releases.save(tmp_path / 'history.json', {'current': old})
    with pytest.raises(ValueError, match='restored'):
        releases.switch(api, tmp_path, old, new, {'kb-gateway'})
    assert releases.load(tmp_path / 'history.json').get('current') == old
    monkeypatch.setenv('KBS_MANUAL_ABANDON_PENDING', reference)
    releases.switch(api, tmp_path, old, new, {'kb-gateway'})
    assert releases.load(tmp_path / 'history.json').get('current') == new
    assert [c.args[0] for c in command.call_args_list] == ['new'] * 3
    assert [c.args[8:] for c in command.call_args_list] == [('60',), ('--abandon-pending', reference), ('60',)]
    releases.switch(api, tmp_path, new, old, {'kb-gateway'}, rollback=True)
    assert command.call_count == 3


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


STACK = Path(skillhub.HERE / 'stack.yaml').read_text(encoding='utf-8')
seed_spec = importlib.util.spec_from_file_location('enterprise_seed', Path(start.HERE / 'native/seed.py'))
seed = importlib.util.module_from_spec(seed_spec)
seed_spec.loader.exec_module(seed)


def test_object_store_leaves_volume_slots_for_the_bucket():
    # SeaweedFS fills up to seven slots for its internal _meta collection before the first upload.
    assert int(re.search(r'-volume\.max=(\d+)', STACK).group(1)) >= 12


def test_adapter_change_recreates_the_backend(tmp_path, monkeypatch):
    assert 'kbs.adapter-revision: ${HUB_ADAPTER_REVISION:' in STACK
    for name in skillhub.ADAPTER:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes((skillhub.HERE / name).read_bytes())
    monkeypatch.setattr(skillhub, 'HERE', tmp_path)
    api = Mock(compose_command=Mock(return_value=['docker', 'compose']))

    def settings():
        return skillhub.stack(api, tmp_path, 'example-skills', 9002, 'http://127.0.0.1:15200')[1]

    before = settings()['HUB_ADAPTER_REVISION']
    market = tmp_path / 'enterprise_market.py'
    market.write_bytes(market.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
    assert settings()['HUB_ADAPTER_REVISION'] == before
    market.write_bytes(market.read_bytes() + b'# changed\n')
    assert settings()['HUB_ADAPTER_REVISION'] != before


ALIASES = re.search(r'aliases: \[([^\]]*)\]', STACK).group(1).split(', ')


@pytest.mark.parametrize('kind', ['skill', 'connector'])
def test_hub_sources_target_the_managed_edge_alias(kind):
    template = seed.HUB_SOURCES[kind]
    entry = template['source_entry']
    host = urlsplit(entry['endpoint_ref']).hostname
    assert template['kind'] == kind
    assert host in ALIASES and entry['download_policy']['allowed_hosts'] == [host]
    assert 'get_artifact' in entry['capabilities']


def test_sources_keep_the_skill_id_and_replace_the_public_connector_catalog():
    assert seed.SKILL_SOURCE['source_entry']['source_id'] == seed.SKILL_SOURCE_ID == 'corp-skills'
    connector = seed.CONNECTOR_SOURCE['source_entry']
    # The AgentServer drops its built-in default when a configured source reuses this ID.
    assert connector['source_id'] == connector['provider_type'] == 'openjiuwen-hub'
    assert set(connector['capabilities']) == {'search', 'get_detail', 'get_artifact', 'check_updates'}


def test_market_clients_use_the_managed_edge_for_every_hub_catalog():
    connect = (skillhub.HERE / 'connect.yaml').read_text(encoding='utf-8')
    client = connect.split('\nservices:')[0]
    assert client.startswith('x-market-client: &market-client')
    assert urlsplit(re.search(r'TEAM_SKILLS_HUB_BASE_URL: (\S+)', client).group(1)).hostname in ALIASES
    for service in ('agentserver', 'gateway', 'web-server'):
        assert f'  {service}: *market-client\n' in connect
    assert re.search(r'^\s+TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS: (\S+)$', client, re.M).group(1) in ALIASES
    # Manager lists expert packages with trust_env disabled, so it uses the edge's in-network listener.
    manager = connect.split('\n  manager:\n', 1)[1].split('\n  manager-web:')[0]
    catalog = urlsplit(re.search(r'TEAM_SKILLS_HUB_BASE_URL: (\S+)', manager).group(1))
    assert (catalog.hostname, catalog.port) in {(alias, 8080) for alias in ALIASES}


@pytest.mark.parametrize('overlay, extension', [('connector-hub.yaml', 'swarm_connector_hub'),
                                                ('skill-hub.yaml', 'swarm_skill_hub')])
def test_built_in_hub_sources_point_at_the_managed_edge(overlay, extension):
    # Built-in sources come from the extension's config.yaml, not source_config: connector list, detail and
    # install always use it, and the default skill source is listed beside the configured one.
    target = f'/src/jiuwenswarm/jiuwenswarm/extensions/{extension}/config.yaml'
    connect = (skillhub.HERE / 'connect.yaml').read_text(encoding='utf-8')
    assert f'${{KBS_HUB_ADAPTER}}/{overlay}:{target}:ro' in connect.split('\nservices:')[0]
    config = (skillhub.HERE / overlay).read_text(encoding='utf-8')
    host = urlsplit(re.search(r'^endpoint: "([^"]+)"', config, re.M).group(1)).hostname
    assert host in ALIASES
    assert re.findall(r'^  - "([^"]+)"', config, re.M) == [host]


class FakeManager:
    def __init__(self, sources, refs):
        self.sources, self.refs, self.writes = sources, refs, []

    def wait_for(self, path):
        assert path == '/instances/'

    def call(self, path, body=None, method=None):
        if body is not None:
            self.writes.append((method or 'POST', path))
        if path.startswith('/source-config-templates?'):
            query = parse_qs(urlsplit(path).query)
            # Manager search is fuzzy; the seed must still check the exact kind and source ID.
            return {'items': [item for item in self.sources if query['search'][0] in json.dumps(item)]}
        if path == '/source-config-templates':
            created = dict(body, template_id=f"source-{body['kind']}")
            self.sources.append(created)
            return created
        if path.startswith('/agent-templates/?'):
            return {'items': [{'template_id': 'other', 'template_name': 'Example'},
                              {'template_id': 'agent', 'template_name': seed.AGENT_TEMPLATE}]}
        assert path == '/agent-templates/agent'
        if method == 'PATCH':
            self.refs = body['template_ref']
            return {}
        return {'template_ref': self.refs}


def test_new_deployment_creates_and_binds_the_enterprise_sources():
    manager = FakeManager([], {'default_model': ['model']})
    seed.connect_hub_sources(manager)
    assert manager.refs == {'default_model': ['model'], 'source_config': ['source-skill', 'source-connector']}
    assert manager.writes == [('POST', '/source-config-templates')] * 2 + [('PATCH', '/agent-templates/agent')]
    seed.connect_hub_sources(manager)
    assert len(manager.writes) == 3


def test_existing_source_is_reused_and_other_references_are_kept():
    source = {'template_id': 'source-old', 'kind': 'skill', 'source_entry': {'source_id': 'corp-skills'}}
    other = {'template_id': 'source-other', 'kind': 'skill', 'source_entry': {'source_id': 'corp-skills-archive'}}
    manager = FakeManager([other, source], {'default_model': ['model'], 'source_config': ['source-other']})
    seed.connect_hub_sources(manager, ['skill'])
    assert manager.refs['source_config'] == ['source-other', 'source-old']
    assert manager.writes == [('PATCH', '/agent-templates/agent')]


def test_source_with_the_same_id_but_another_kind_is_not_reused():
    skill = {'template_id': 'source-skill-hub', 'kind': 'skill', 'source_entry': {'source_id': 'openjiuwen-hub'}}
    manager = FakeManager([skill], {})
    seed.connect_hub_sources(manager, ['connector'])
    assert manager.refs['source_config'] == ['source-connector']


def test_missing_default_template_is_reported():
    manager = FakeManager([], {})
    manager.call = Mock(side_effect=lambda path, *a, **k: {'items': []})
    with pytest.raises(ValueError, match='template'):
        seed.connect_hub_sources(manager)


@pytest.fixture
def default_site(monkeypatch):
    monkeypatch.delenv('KBS_SKILLHUB_ORIGIN', raising=False)
    monkeypatch.delenv('KBS_SKILLHUB_BIND', raising=False)


@pytest.mark.parametrize('origin, bind, expected', [
    ('', '', ('http://127.0.0.1:9002', '127.0.0.1:9002', '127.0.0.1', False)),
    ('https://hub.example.com:443/', '0.0.0.0', ('https://hub.example.com', 'hub.example.com', '0.0.0.0', True)),
    ('https://[::1]:9002', '::', ('https://[::1]:9002', '[::1]:9002', '::', True)),
])
def test_site_defaults_to_loopback_and_normalizes_the_origin(default_site, origin, bind, expected):
    site = skillhub.site(9002, origin, bind)
    assert (site['origin'], site['authority'], site['bind'], site['secure']) == expected


def test_site_settings_override_the_recorded_address(monkeypatch):
    monkeypatch.setenv('KBS_SKILLHUB_ORIGIN', 'https://hub.example.org')
    monkeypatch.setenv('KBS_SKILLHUB_BIND', '::1')
    site = skillhub.site(9002, 'http://127.0.0.1:9002', '127.0.0.1')
    assert (site['origin'], site['bind']) == ('https://hub.example.org', '::1')


@pytest.mark.parametrize('origin, bind', [
    ('hub.example.com', ''), ('sftp://hub.example.com', ''), ('https://hub.example.com/market', ''),
    ('https://user@hub.example.com', ''), ('https://hub.example.com?next=x', ''), ('https://hub.example.com:99999', ''),
    ('https://hub.example.com', 'hub.example.com'),
])
def test_site_rejects_addresses_that_are_not_origins(default_site, origin, bind):
    with pytest.raises(ValueError, match='KBS_SKILLHUB_'):
        skillhub.site(9002, origin, bind)


def test_stack_publishes_the_site_origin_and_listen_address(default_site, tmp_path):
    api = Mock(compose_command=Mock(return_value=['docker', 'compose']))
    settings = skillhub.stack(api, tmp_path, 'example-skills', 9002, 'http://127.0.0.1:15200',
                              'https://swarm.example.com', 'https://hub.example.com', '::')[1]
    assert settings['HUB_ORIGIN'] == 'https://hub.example.com'
    assert settings['HUB_AUTHORITY'] == 'hub.example.com'
    assert settings['HUB_BIND'] == '[::]'
    assert settings['HUB_COOKIE_SECURE'] == 'true'
    assert settings['HUB_USER_ORIGIN'] == 'https://swarm.example.com'
    loopback = skillhub.stack(api, tmp_path, 'example-skills', 9002, 'http://127.0.0.1:15200')[1]
    assert (loopback['HUB_ORIGIN'], loopback['HUB_BIND'], loopback['HUB_COOKIE_SECURE']) == (
        'http://127.0.0.1:9002', '127.0.0.1', 'auto')


def test_sign_in_addresses_follow_the_site_origin():
    assert '127.0.0.1:${HUB_PORT}' not in STACK
    for name in ('ENTERPRISE_HUB_ORIGIN', 'ENTERPRISE_SSO_CALLBACK', 'redirect_uri', 'MARKET_OAUTH_FRONTEND_ORIGIN'):
        assert re.search(name + r': \$\{HUB_ORIGIN[}:]', STACK), name
    assert "ports: ['${HUB_BIND:-127.0.0.1}:${HUB_PORT}:8090']" in STACK
    assert './edge.conf:/etc/nginx/templates/default.conf.template:ro' in STACK
    assert 'NGINX_ENVSUBST_FILTER: ^HUB_' in STACK


def test_other_host_names_are_redirected_to_the_site_origin():
    edge = (skillhub.HERE / 'edge.conf').read_text(encoding='utf-8')
    browser = edge[edge.index('listen 8090;'):]
    assert 'if ($site_host != "${HUB_AUTHORITY}") { return 308 ${HUB_ORIGIN}$request_uri; }' in browser
    # Only the browser listener is redirected; managed services keep using their internal names.
    assert edge.count('${HUB_') == 2 and edge.index('${HUB_') > edge.index('listen 8090;')


def test_gallery_link_follows_the_recorded_site(default_site, tmp_path, monkeypatch):
    monkeypatch.delenv('KBS_ENTERPRISE_PROJECT', raising=False)
    with patch.dict('os.environ'):
        skillhub.connect(['compose'], tmp_path, 9002, False)
        gallery = tmp_path / 'gallery-9002.conf'
        assert 'content="http://127.0.0.1:9002/?type=agent-plugin"' in gallery.read_text()
        releases.save(tmp_path / 'installation.json', {'site': 'https://hub.example.com'})
        skillhub.connect(['compose'], tmp_path, 9002, True)
        assert 'http://127.0.0.1:9002/' in gallery.read_text()
        skillhub.connect(['compose'], tmp_path, 9002, False)
        assert 'content="https://hub.example.com/?type=agent-plugin"' in gallery.read_text()


@pytest.mark.parametrize('location', ['enterprise.env', 'deploy/enterprise.env'])
def test_sign_in_page_uses_the_public_user_web_address(tmp_path, location):
    settings = tmp_path / location
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('IDENTITY_DESKTOP_SERVER_ORIGIN=https://swarm.example.com\n', encoding='utf-8')
    api = Mock(desktop_tls=start.desktop_tls, frontend_url=Mock(return_value='http://127.0.0.1:15199'))
    with patch.dict('os.environ'):
        for name in ('IDENTITY_DESKTOP_SERVER_ORIGIN', 'ENTERPRISE_TLS_MODE', 'ENT_WEB_PORT', 'ENT_WEB_BIND'):
            sys.modules['os'].environ.pop(name, None)
        assert skillhub.user_web_origin(api, tmp_path / 'skillhub', {}) == 'https://swarm.example.com'
        settings.write_text('ENT_WEB_PORT=15199\n', encoding='utf-8')
        assert skillhub.user_web_origin(api, tmp_path / 'skillhub', {}) == 'http://127.0.0.1:15199'


def test_apt_mirror_passes_hostname_without_scheme(tmp_path, monkeypatch):
    monkeypatch.setenv('KBS_APT_MIRROR', 'http://mirrors.huaweicloud.com')  # NOSONAR(S5332) Debian mirror default
    api = Mock(compose_command=Mock(return_value=['docker', 'compose']))
    settings = skillhub.stack(api, tmp_path, 'example-skills', 9002, 'http://127.0.0.1:15200')[1]
    assert settings['HUB_APT_MIRROR'] == 'mirrors.huaweicloud.com'
