import gzip
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import tarfile
import tempfile
from urllib.parse import urlparse
from urllib.request import urlopen

from enterprise_cli import run
from pinned_sources import checked_members
import releases


HERE = Path(__file__).resolve().parent / 'private-hub'
REVISION = '0d1034c6b5bc9cd61cbd613848a646223d54f802'
SHA256 = '5ee5f305bc67d7230a04c87d9dea90eaa0347592b20556ac71315c0279db3081'
SERVICES = ('hub-init', 'hub-credentials', 'hub-mysql', 'hub-redis', 'hub-objects',
            'hub-backend', 'hub-edge', 'hub-frontend')
VOLUMES = ('database', 'objects', 'signing', 'bundle', 'tls', 'trust')
ADAPTER = ('combined.py', 'enterprise_market.py')
MAX_DOWNLOAD_BYTES = 16 * 1024 * 1024
MAX_TAR_BYTES = 32 * 1024 * 1024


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


def read_archive():
    archive = os.getenv('KBS_SKILLHUB_ARCHIVE')
    url = f'https://codeload.github.com/openJiuwen-ai/skillhub/tar.gz/{REVISION}'
    with (Path(archive).open('rb') if archive else urlopen(url, timeout=120)) as stream:
        compressed = stream.read(MAX_DOWNLOAD_BYTES + 1)
    if len(compressed) > MAX_DOWNLOAD_BYTES:
        raise ValueError('SkillHub archive exceeds download limit')
    if hashlib.sha256(compressed).hexdigest() != SHA256:
        raise ValueError('Unexpected SkillHub archive checksum')
    with gzip.GzipFile(fileobj=BytesIO(compressed), mode='rb') as stream:
        content = stream.read(MAX_TAR_BYTES + 1)
    if len(content) > MAX_TAR_BYTES:
        raise ValueError('SkillHub archive exceeds extraction limit')
    return content


def source(directory):
    target = directory / ('skillhub-' + REVISION)
    if (target / 'docker/Dockerfile.skillhub-backend').is_file():
        return target
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        with tarfile.TarFile(fileobj=BytesIO(read_archive()), mode='r') as bundle:
            if bundle.pax_headers.get('comment') != REVISION:
                raise ValueError('Unexpected SkillHub archive revision')
            members = checked_members(bundle)
            bundle.extractall(scratch, members=members, filter='data')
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


def adapter_revision():
    """The backend loads its bind-mounted adapter once, so a code change must recreate it."""
    digest = hashlib.sha256()
    for name in ADAPTER:
        digest.update(name.encode() + b'\0' + (HERE / name).read_bytes().replace(b'\r\n', b'\n'))
    return digest.hexdigest()[:16]


def stack(api, directory, project, port, origin):
    command = api.compose_command() + ['-p', project, '-f', str(HERE / 'stack.yaml')]
    settings = dict(os.environ, HUB_PORT=str(port), HUB_SOURCE=(directory / ('skillhub-' + REVISION)).as_posix(),
                    HUB_MANAGER_ORIGIN=origin, HUB_ADAPTER_REVISION=adapter_revision(),
                    HUB_BACKEND_IMAGE=os.getenv('KBS_SKILLHUB_BACKEND_IMAGE', 'skillhub-marketplace:' + REVISION),
                    HUB_FRONTEND_IMAGE=os.getenv('KBS_SKILLHUB_FRONTEND_IMAGE', 'skillhub-gallery:' + REVISION))
    index = os.getenv('KBS_PYPI_INDEX', '').strip() or 'https://pypi.tuna.tsinghua.edu.cn/simple'
    if index:
        host = urlparse(index).hostname or ''
        settings.setdefault('HUB_PIP_TRUSTED_HOST_EXTRA', host)
        settings.setdefault('HUB_PIP_INDEX_URL', index)
        settings.setdefault('HUB_PIP_TRUSTED_HOST', host)
        apt = os.getenv('KBS_APT_MIRROR', '').strip()
        if apt:
            # SkillHub 的 Dockerfile 只替换 deb.debian.org 主机名，不能带协议头
            settings.setdefault('HUB_APT_MIRROR', urlparse(apt).hostname or apt)
    storage = os.getenv('KBS_SKILLHUB_STORAGE_IMAGE') or os.getenv('KBS_S3_IMAGE')
    if storage:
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
    idp_ports = platform['services'].get('identity', {}).get('ports', [])
    if (f'http://127.0.0.1:{port}' in (origin, api.frontend_url(platform, 'user-web'))
            or any(str(p['published']) == str(port) for p in idp_ports)):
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
