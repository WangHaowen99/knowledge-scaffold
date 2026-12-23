"""Prepare a local installation and check the services of this bundle only."""

from contextlib import closing
from http.client import HTTPConnection, HTTPException
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlunsplit

ROOT = Path(__file__).resolve().parents[3]
sys.path.append(str(ROOT / 'kb-suite/deploy/compose/swarm/enterprise'))
from enterprise_cli import executable, run
import start

LOG = logging.Logger('ks_offline.verify', level=logging.INFO)
MANIFEST = json.loads((ROOT / 'images.json').read_bytes())
STATE = Path(os.environ['KBS_SECRETS_DIR'])
PORTS = {'KBS_USER_PORT': 15199, 'KBS_MANAGER_PORT': 15200, 'KBS_SKILLHUB_PORT': 9002,
         'KBGW_PORT': 5195, 'LF_ENGINE_PORT': 5196, 'DA_ENGINE_PORT': 5197}


def docker(*args):
    program = executable('docker.exe' if os.name == 'nt' else 'docker')
    return run(str(program), *args, capture=True).stdout.decode().strip()


def web_origin(host, port):
    return urlunsplit(('http', f'{host}:{int(port)}', '', '', ''))


def images():
    expected = set(MANIFEST['platform'].values()) | set(MANIFEST['hub'].values())
    template = '{{.Id}} {{.Os}}/{{.Architecture}}'
    installed = docker('image', 'inspect', '--format', template, *sorted(expected)).splitlines()
    if set(installed) != {image + ' linux/amd64' for image in expected}:
        raise ValueError('Unexpected offline image platform or ID')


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
    path = STATE / 'deploy.env'
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists():
        saved = dict(line.split('=', 1) for line in path.read_text().splitlines())
        origin = desktop_settings(saved['KBS_PUBLIC_HOST'], int(saved['KBS_USER_PORT']), saved['KBS_WEB_BIND'])
        if origin and origin != saved.get('IDENTITY_DESKTOP_SERVER_ORIGIN'):
            raise ValueError('Reuse the original IDENTITY_DESKTOP_SERVER_ORIGIN for this installation')
        return
    host = os.getenv('KBS_PUBLIC_HOST', '').strip().lower()
    if not host and sys.stdin.isatty():
        host = input('HTTP server hostname or IPv4 address [127.0.0.1]: ').strip().lower()
    host = host or '127.0.0.1'
    if not re.fullmatch('[a-z0-9][a-z0-9.-]*', host) or host == '0.0.0.0':
        raise ValueError('Set KBS_PUBLIC_HOST to the browser-visible host without a scheme or port')
    default_bind = '127.0.0.1' if host in ('localhost', '127.0.0.1') else '0.0.0.0'
    bind = str(ipaddress.IPv4Address(os.getenv('KBS_WEB_BIND', os.getenv('ENT_WEB_BIND', default_bind))))
    ports = {key: int(os.getenv(key, default)) for key, default in PORTS.items()}
    if 'KBS_USER_PORT' not in os.environ and 'ENT_WEB_PORT' in os.environ:
        ports['KBS_USER_PORT'] = int(os.environ['ENT_WEB_PORT'])
    if len(set(ports.values())) != len(ports) or not all(1024 <= port <= 65535 for port in ports.values()):
        raise ValueError('Use distinct ports in the range 1024..65535')
    values = dict(ports, KBS_PUBLIC_HOST=host, KBS_WEB_BIND=bind, KBS_SKILLHUB_BIND=bind,
                  KBS_ALLOWED_HOSTS='localhost,127.0.0.1,agentserver,gateway,' + host,
                  KBS_SKILLHUB_ORIGIN=web_origin(host, ports['KBS_SKILLHUB_PORT']))
    origin = desktop_settings(host, ports['KBS_USER_PORT'], bind)
    if origin:
        values['IDENTITY_DESKTOP_SERVER_ORIGIN'] = origin
    with path.open('x', encoding='utf-8') as stream:
        for name, value in values.items():
            stream.write(f'{name}={value}\n')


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


def services():
    project = os.environ['KBS_ENTERPRISE_PROJECT']
    main = MANIFEST['platform']
    frontend, knowledge = start.offline_groups()
    platform = verify_project(project, {name: main[name] for name in frontend})
    verify_project(os.environ['KBS_PROJECT'], {name: main[name] for name in knowledge})
    verify_project(project + '-skills', MANIFEST['hub'])
    start.desktop_tls.wait_ready(STATE / 'desktop-https/compose.https.json', timeout=30)
    LOG.info('Verified desktop HTTPS and HTTP on the shared workstation port.')
    for role in ('gateway', 'agentserver'):
        docker('exec', platform[role], 'python', '/opt/enterprise-migrate-plugins.py', '--check-only',
               '--source', '/home/app/.jiuwenswarm/profile/application_plugins')
    config = dict(line.split('=', 1) for line in (STATE / 'deploy.env').read_text().splitlines())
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
    LOG.info('Initial local credentials file: %s', STATE / 'enterprise/enterprise.env')


if __name__ == '__main__':
    LOG.addHandler(logging.StreamHandler(sys.stdout))
    try:
        {'--configure': configure, '--images': images, '--services': services}[sys.argv[1]]()
    except (OSError, ValueError, KeyError, HTTPException, subprocess.CalledProcessError) as error:
        sys.exit(f'Offline validation failed: {error}')
