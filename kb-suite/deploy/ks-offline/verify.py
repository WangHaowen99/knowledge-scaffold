"""Prepare a local installation and check the services of this bundle only."""

from contextlib import closing
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
ENTERPRISE = ROOT / 'kb-suite/deploy/compose/swarm/enterprise'
sys.path.append(str(ENTERPRISE))
import employee
from enterprise_cli import executable, run
from first_install import values as read_env_file
import setup_wizard
import start

LOG = logging.Logger('ks_offline.verify', level=logging.INFO)
MANIFEST = None
STATE = None
AUTH_MODES = setup_wizard.AUTH_MODES
CORE_PORTS = setup_wizard.CORE_PORTS
DEMO_PORT = setup_wizard.DEMO_PORT
ADVANCED_PORTS = setup_wizard.ADVANCED_PORTS
PORTS = setup_wizard.PORTS
PLATFORM_CORE = (
    'identity', 'manager', 'manager-web', 'gateway', 'user-web',
    'web-server', 'agentserver', 'postgres', 'redis', 'minio',
)


def _manifest():
    if MANIFEST is not None:
        return MANIFEST
    try:
        return json.loads((ROOT / 'images.json').read_bytes())
    except (ValueError, OSError) as error:
        raise ValueError(f'Offline manifest validation failed: {error}') from error


def _state():
    if STATE is not None:
        return STATE
    return Path(os.environ['KBS_SECRETS_DIR'])


def docker(*args):
    program = executable('docker.exe' if os.name == 'nt' else 'docker')
    return run(  # NOSONAR(S4721) Resolved Docker executable with explicit argv.
        str(program), *args, capture=True,
    ).stdout.decode().strip()


def web_origin(host, port):
    return setup_wizard.web_origin(host, port)


def _packaged_backends(manifest):
    return setup_wizard.packaged_backends(manifest)


def _parse_backends(raw, packaged):
    return setup_wizard.parse_backends(raw, packaged)


def images():
    manifest = _manifest()
    expected = set(manifest['platform'].values()) | set(manifest['hub'].values())
    template = '{{.Id}} {{.Os}}/{{.Architecture}}'
    installed = docker('image', 'inspect', '--format', template, *sorted(expected)).splitlines()
    if set(installed) != {f'{image} linux/amd64' for image in expected}:
        raise ValueError('Unexpected offline image platform or ID')


def check_manual(manifest):
    image = manifest.get('platform', {}).get('kb-gateway')
    if not image or not manifest.get('manual'):
        raise ValueError('Missing knowledge gateway image or manual digest')
    digest = docker('run', '--rm', '--network=none', '--pull=never', '--entrypoint', 'python',
                    image, '-B', '-m', 'kb_gateway.manual_bundle')
    if digest != manifest.get('manual'):
        raise ValueError('The knowledge manual in the gateway does not match this offline package')


def desktop_settings(host, port, bind):
    origin = os.getenv('IDENTITY_DESKTOP_SERVER_ORIGIN', '').strip()
    if origin:
        target = start.desktop_tls.endpoint({'IDENTITY_DESKTOP_SERVER_ORIGIN': origin})
        if not target.auto_tls or target.host != host or target.port != port:
            raise ValueError('Set IDENTITY_DESKTOP_SERVER_ORIGIN to the HTTPS origin of KBS_PUBLIC_HOST:KBS_USER_PORT')
    if int(os.getenv('ENT_WEB_PORT', port)) != port or os.getenv('ENT_WEB_BIND', bind) != bind:
        raise ValueError('ENT_WEB_PORT and ENT_WEB_BIND must match KBS_USER_PORT and KBS_WEB_BIND')
    return origin


def configure():
    images()
    manifest = _manifest()
    if 'manual' in manifest:
        check_manual(manifest)
    state = _state()
    setup_wizard.configure_offline(state, manifest, enterprise_dir=ENTERPRISE)


def verify_project(project, expected):
    containers = docker('ps', '-aq', '--filter', 'label=com.docker.compose.project=' + project).split()
    if not containers:
        raise ValueError(f'No containers for {project}')
    fmt = ('{{index .Config.Labels "com.docker.compose.service"}} {{.Image}} {{.State.Status}} '
           '{{.State.ExitCode}} {{with index .State "Health"}}{{.Status}}{{else}}none{{end}} {{.Id}}')
    found = {}
    for row in docker('inspect', '--format', fmt, *containers).splitlines():
        name, image, status, code, health, container = row.split()
        if name not in expected:
            continue
        ready = (status == 'exited' and code == '0') if name == 'hub-init' else status == 'running'
        if name in found:
            raise ValueError(f'{project}/{name}: duplicate service')
        if not ready or health not in ('none', 'healthy') or image != expected[name]:
            raise ValueError(f'{project}/{name}: image or service state mismatch ({status}, {health})')
        found[name] = container
    if expected.keys() - found.keys():
        raise ValueError(f'Missing services: {sorted(expected.keys() - found.keys())}')
    LOG.info('%s: %d services checked', project, len(found))
    return found


def _installed_auth_mode(state, config):
    marker = state / 'enterprise/login-mode'
    if marker.is_file():
        saved = marker.read_text(encoding='utf-8').strip()
        if saved in AUTH_MODES:
            return saved
    return config.get('KBS_AUTH_MODE', 'local')


def _installed_backends(state, config, manifest):
    marker = state / 'enterprise/backends-mode'
    raw = marker.read_text(encoding='utf-8').strip() if marker.is_file() else config.get('KBS_KNOWLEDGE_BACKENDS', '')
    packaged = _packaged_backends(manifest)
    return _parse_backends(raw or ','.join(packaged), packaged)


def services():
    manifest = _manifest()
    state = _state()
    config = read_env_file(state / 'deploy.env')
    auth_mode = _installed_auth_mode(state, config)
    backends = _installed_backends(state, config, manifest)
    project = os.environ['KBS_ENTERPRISE_PROJECT']
    main = manifest['platform']
    platform_expected = {name: main[name] for name in PLATFORM_CORE}
    if auth_mode == 'oauth2-demo':
        platform_expected[employee.DEMO_SERVICE] = main['identity']
    desktop_file = state / 'desktop-https/compose.https.json'
    has_desktop = (
        desktop_file.is_file() and 'desktop-https' in json.loads(desktop_file.read_bytes()).get('services', {})
    )
    if has_desktop:
        if 'desktop-https' not in main:
            raise ValueError('Offline manifest is missing desktop-https image')
        platform_expected['desktop-https'] = main['desktop-https']
    knowledge_names = start.stores_for(backends) + start.ENGINES + start.AUTHORIZATION
    knowledge_expected = {name: main[name] for name in knowledge_names}
    platform = verify_project(project, platform_expected)
    verify_project(os.environ['KBS_PROJECT'], knowledge_expected)
    verify_project(project + '-skills', manifest['hub'])
    if has_desktop:
        start.desktop_tls.wait_ready(desktop_file, timeout=30)
        LOG.info('Verified desktop HTTPS and HTTP on the shared workstation port.')
    for role in ('gateway', 'agentserver'):
        docker('exec', platform[role], 'python', '/opt/enterprise-migrate-plugins.py', '--check-only',
               '--source', '/home/app/.jiuwenswarm/profile/application_plugins')
    bind = ipaddress.IPv4Address(config['KBS_WEB_BIND'])
    probe = '127.0.0.1' if bind.is_unspecified else str(bind)
    for key in ('KBS_USER_PORT', 'KBS_MANAGER_PORT', 'KBS_SKILLHUB_PORT'):
        port = int(config[key])
        authority = f"{config['KBS_PUBLIC_HOST']}:{port}"
        route = '/api/health' if key == 'KBS_SKILLHUB_PORT' else '/'
        with closing(HTTPConnection(probe, port, timeout=10)) as client:
            client.request('GET', route, headers={'Host': authority})
            with client.getresponse() as response:
                if response.status != 200:
                    raise ValueError(f'{key}: unexpected HTTP status {response.status}')
                data = response.read(1024 * 1024)
        if route == '/' and b'/workswarm-http-uuid.js' not in data:
            raise ValueError(f'{key}: HTTP compatibility script missing')
        if key == 'KBS_USER_PORT' and config['KBS_SKILLHUB_ORIGIN'].encode() not in data:
            raise ValueError('User Web is not connected to the bundled marketplace')
        LOG.info('%s: %s', key, web_origin(config['KBS_PUBLIC_HOST'], port))
    federation_only = config.get('IDENTITY_FEDERATION_ONLY', 'true' if auth_mode == 'oauth2' else 'false').lower()
    if auth_mode == 'oauth2' and federation_only == 'true':
        previous_origin = os.environ.get('WORK_ORIGIN')
        previous_mode = os.environ.get(employee.MODE)
        os.environ['WORK_ORIGIN'] = config.get('WORK_ORIGIN') or web_origin(
            config['KBS_PUBLIC_HOST'], config['KBS_USER_PORT']
        )
        os.environ[employee.MODE] = 'oauth2'
        try:
            entry = employee.read_connection(state / 'federation')
        finally:
            if previous_origin is None:
                os.environ.pop('WORK_ORIGIN', None)
            else:
                os.environ['WORK_ORIGIN'] = previous_origin
            if previous_mode is None:
                os.environ.pop(employee.MODE, None)
            else:
                os.environ[employee.MODE] = previous_mode
        employee.check_entry(web_origin(probe, config['KBS_USER_PORT']), entry)
        LOG.info('OAuth 2.0 employee entry verified')
    if auth_mode == 'oauth2':
        LOG.info('Manager admin credentials file: %s (employees sign in via enterprise OAuth 2.0)',
                 state / 'enterprise/enterprise.env')
    elif auth_mode == 'oauth2-demo':
        LOG.info('Initial credentials file: %s | Demo employee credentials: %s',
                 state / 'enterprise/enterprise.env', state / 'enterprise/demo')
    else:
        LOG.info('Initial local credentials file: %s', state / 'enterprise/enterprise.env')


if __name__ == '__main__':
    LOG.addHandler(logging.StreamHandler(sys.stdout))
    try:
        {'--configure': configure, '--images': images, '--services': services}[sys.argv[1]]()
    except (OSError, ValueError, KeyError, HTTPException, subprocess.CalledProcessError) as error:
        sys.exit(f'Offline validation failed: {error}')
