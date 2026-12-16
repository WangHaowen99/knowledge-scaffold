import hashlib
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from urllib.request import urlopen

from enterprise_cli import run
import releases


HERE = Path(__file__).resolve().parent / 'private-hub'
REVISION = '0d1034c6b5bc9cd61cbd613848a646223d54f802'
SHA256 = '5ee5f305bc67d7230a04c87d9dea90eaa0347592b20556ac71315c0279db3081'
SERVICES = ('hub-init', 'hub-credentials', 'hub-mysql', 'hub-redis', 'hub-objects',
            'hub-backend', 'hub-edge', 'hub-frontend')
VOLUMES = ('database', 'objects', 'signing', 'bundle', 'tls', 'trust')


def select_port(current, *, first_install=False):
    switch = os.getenv('KBS_PRIVATE_SKILLHUB', 'on' if first_install or current else 'off')
    if switch not in ('on', 'off'):
        raise ValueError('KBS_PRIVATE_SKILLHUB must be on or off')
    if switch == 'off':
        return None
    port = int(os.getenv('KBS_SKILLHUB_PORT', current or 9002))
    if not 1024 <= port <= 65535:
        raise ValueError('KBS_SKILLHUB_PORT must be between 1024 and 65535')
    return port


def source(directory):
    target = directory / ('skillhub-' + REVISION)
    if (target / 'docker/Dockerfile.skillhub-backend').is_file():
        return target
    archive = os.getenv('KBS_SKILLHUB_ARCHIVE')
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        path = Path(scratch) / 'source.tar.gz'
        if archive:
            path = Path(archive)
        else:
            url = f'https://codeload.github.com/openJiuwen-ai/skillhub/tar.gz/{REVISION}'
            with urlopen(url, timeout=120) as response, path.open('xb') as output:
                shutil.copyfileobj(response, output)
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != SHA256:
                raise ValueError('Unexpected SkillHub archive checksum')
        with tarfile.open(path, 'r:gz') as bundle:
            bundle.extractall(scratch, filter='data')
        (Path(scratch) / target.name).rename(target)
    return target


def connect(command, directory, port, preview):
    if not port:
        return command
    gallery = directory / f'gallery-{port}.conf'
    if not gallery.exists():
        template = HERE / 'gallery.conf'
        if preview:
            gallery = template
        else:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            text = template.read_text(encoding='utf-8').replace('__GALLERY_PORT__', str(port))
            gallery.write_text(text, encoding='utf-8', newline='\n')
    os.environ.update(KBS_HUB_ADAPTER=HERE.as_posix(), KBS_HUB_GALLERY_CONF=gallery.as_posix(),
                      KBS_HUB_PROJECT=os.getenv('KBS_ENTERPRISE_PROJECT', 'jiuwenswarm-enterprise') + '-skills')
    return command + ['-f', str(HERE / 'connect.yaml')]


def stack(api, directory, project, port, origin):
    command = api.compose_command() + ['-p', project, '-f', str(HERE / 'stack.yaml')]
    settings = dict(os.environ, HUB_PORT=str(port), HUB_SOURCE=(directory / ('skillhub-' + REVISION)).as_posix(),
                    HUB_MANAGER_ORIGIN=origin,
                    HUB_BACKEND_IMAGE=os.getenv('KBS_SKILLHUB_BACKEND_IMAGE', 'skillhub-marketplace:' + REVISION),
                    HUB_FRONTEND_IMAGE=os.getenv('KBS_SKILLHUB_FRONTEND_IMAGE', 'skillhub-gallery:' + REVISION))
    if storage := os.getenv('KBS_SKILLHUB_STORAGE_IMAGE') or os.getenv('KBS_S3_IMAGE'):
        settings['HUB_STORAGE_IMAGE'] = storage
    return command, settings


def verify_project(docker, project, state):
    if state and state['project'] != project:
        raise ValueError('Use the original SkillHub project')
    label = 'com.docker.compose.project=' + project
    prefix = 'name=^' + re.escape(project) + '_'
    names = set()
    for kind in ('volume', 'network'):
        result = run(docker, kind, 'ls', '--filter', prefix, '--format',
                     '{{.Name}} {{.Label "com.docker.compose.project"}}', capture=True)
        for row in result.stdout.decode().splitlines():
            name, _, owner = row.partition(' ')
            if not state or owner != project:
                raise ValueError('Existing SkillHub resources found. Restore the matching installation directory.')
            if kind == 'volume':
                names.add(name)
    services = run(docker, 'ps', '-a', '--filter', 'label=' + label, '--format',
                   '{{.Label "com.docker.compose.service"}}', capture=True).stdout.decode().splitlines()
    if services and (not state or not set(services) <= set(SERVICES)):
        raise ValueError('Existing containers belong to another SkillHub installation')
    expected = {f'{project}_{name}' for name in VOLUMES}
    initialized = state and (state['ready'] or services)
    if initialized and not expected <= names:
        raise ValueError('Missing SkillHub data volumes. Restore matching volumes and configuration.')


def prepare(api, directory, platform, port):
    if not port:
        return
    project = platform['name'] + '-skills'
    if platform['networks']['skillhub']['name'] != project + '_link' or project == os.getenv('KBS_PROJECT', 'kb-suite'):
        raise ValueError('SkillHub project does not match the enterprise project')
    origin = api.frontend_url(platform, 'manager-web')
    if f'http://127.0.0.1:{port}' in (origin, api.frontend_url(platform, 'user-web')):
        raise ValueError('Choose a separate KBS_SKILLHUB_PORT')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = directory / 'installation.json'
    state = releases.load(marker)
    verify_project(api.docker_path(), project, state)
    if not state:
        releases.save(marker, {'project': project, 'ready': False, 'port': port, 'origin': origin})
    source(directory)
    command, env = stack(api, directory, project, port, origin)
    for role, image in (('hub-init', 'HUB_BACKEND_IMAGE'), ('hub-frontend', 'HUB_FRONTEND_IMAGE')):
        if run(api.docker_path(), 'image', 'inspect', '--format', '{{.Id}}', '--', env[image],
               capture=True, check=False).returncode:
            run(*command, 'build', role, env=env)
    run(*command, 'up', '-d', '--no-build', '--wait', '--wait-timeout', str(api.start_timeout(True)), env=env)
    releases.save(marker, {'project': project, 'ready': True, 'port': port, 'origin': origin})
    api.LOG.info('Private SkillHub ready: http://127.0.0.1:%s', port)


def stop(api, directory, platform_name):
    state = releases.load(directory / 'installation.json')
    if not state:
        return
    if state['project'] != platform_name + '-skills':
        raise ValueError('Use the original SkillHub project')
    command, env = stack(api, directory, state['project'], state['port'], state['origin'])
    run(*command, 'stop', env=env)
