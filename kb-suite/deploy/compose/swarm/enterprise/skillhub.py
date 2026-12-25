import gzip
import hashlib
import ipaddress
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from urllib.parse import urlparse, urlsplit
from urllib.request import urlopen

from enterprise_cli import executable, run
from pinned_sources import checked_members
import releases


HERE = Path(__file__).resolve().parent / 'private-hub'
REVISION = '0d1034c6b5bc9cd61cbd613848a646223d54f802'
SHA256 = '5ee5f305bc67d7230a04c87d9dea90eaa0347592b20556ac71315c0279db3081'
SERVICES = ('hub-init', 'hub-credentials', 'hub-mysql', 'hub-redis', 'hub-objects',
            'hub-backend', 'hub-edge', 'hub-frontend')
VOLUMES = ('database', 'objects', 'signing', 'bundle', 'tls', 'trust')
ADAPTER = ('combined.py', 'enterprise_market.py', 'preset_catalog.py', 'enterprise_policy.py', 'enterprise_sso.py',
           'gallery-presets.patch',
           'identity_extensions/workswarm/__init__.py', 'edge.conf')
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


def site(port, origin='', bind=''):
    """Browser origin and listen address of the Hub site.

    KBS_SKILLHUB_ORIGIN / KBS_SKILLHUB_BIND win, then the recorded values passed in, then loopback.
    The origin is the address browsers use (directly or through a TLS gateway that keeps the Host header);
    Hub sign-in callbacks and links are built from it, so other host names are redirected to it.
    """
    origin = (os.getenv('KBS_SKILLHUB_ORIGIN', '').strip() or origin).rstrip('/') or f'http://127.0.0.1:{port}'
    address = urlsplit(origin)
    try:
        address_port = address.port
    except ValueError:
        address_port = -1
    valid_authority = bool(address.hostname) and address_port != -1
    extra_parts = (address.username, address.password, address.path, address.query, address.fragment)
    if address.scheme not in ('http', 'https') or not valid_authority or any(extra_parts):
        raise ValueError('KBS_SKILLHUB_ORIGIN must be an origin such as https://hub.example.com')
    host = f'[{address.hostname}]' if ':' in address.hostname else address.hostname
    default = 443 if address.scheme == 'https' else 80
    authority = host + (f':{address_port}' if address_port and address_port != default else '')
    try:
        listen = ipaddress.ip_address((os.getenv('KBS_SKILLHUB_BIND', '').strip() or bind or '127.0.0.1').strip('[]'))
    except ValueError:
        raise ValueError('KBS_SKILLHUB_BIND must be an IP address such as 127.0.0.1 or 0.0.0.0') from None
    return {'origin': f'{address.scheme}://{authority}', 'authority': authority, 'bind': str(listen),
            'secure': address.scheme == 'https'}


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
    template = HERE / 'gallery.conf'
    recorded = releases.load(directory / 'installation.json') or {}
    origin = site(port, recorded.get('site', ''))['origin']
    text = template.read_text(encoding='utf-8').replace('__GALLERY_ORIGIN__', origin)
    current = gallery.read_text(encoding='utf-8') if gallery.exists() else None
    if current != text:
        if preview:
            gallery = gallery if current is not None else template
        else:
            # Rewrite on upgrade so User Web picks up new routes such as the Hub sign-in page.
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            gallery.write_text(text, encoding='utf-8', newline='\n')
    os.environ.update(KBS_HUB_ADAPTER=HERE.as_posix(), KBS_HUB_GALLERY_CONF=gallery.as_posix(),
                      KBS_HUB_PROJECT=os.getenv('KBS_ENTERPRISE_PROJECT', 'jiuwenswarm-enterprise') + '-skills')
    return command + ['-f', str(HERE / 'connect.yaml')]


def adapter_revision():
    """The backend and edge load bind-mounted files once, so a change must recreate them."""
    digest = hashlib.sha256()
    for name in ADAPTER:
        digest.update(name.encode() + b'\0' + (HERE / name).read_bytes().replace(b'\r\n', b'\n'))
    return digest.hexdigest()[:16]


def gallery_image():
    patch = (HERE / 'gallery-presets.patch').read_bytes().replace(b'\r\n', b'\n')
    return 'skillhub-gallery:' + REVISION + '-' + hashlib.sha256(patch).hexdigest()[:12]


def stack(api, directory, project, port, origin, user_origin='', hub_origin='', bind=''):
    command = api.compose_command() + ['-p', project, '-f', str(HERE / 'stack.yaml')]
    hub = site(port, hub_origin, bind)
    listen = f"[{hub['bind']}]" if ':' in hub['bind'] else hub['bind']
    settings = dict(os.environ, HUB_PORT=str(port), HUB_SOURCE=(directory / ('skillhub-' + REVISION)).as_posix(),
                    HUB_ORIGIN=hub['origin'], HUB_AUTHORITY=hub['authority'], HUB_BIND=listen,
                    HUB_COOKIE_SECURE='true' if hub['secure'] else 'auto',
                    HUB_MANAGER_ORIGIN=origin, HUB_USER_ORIGIN=user_origin, HUB_ADAPTER_REVISION=adapter_revision(),
                    HUB_BACKEND_IMAGE=os.getenv('KBS_SKILLHUB_BACKEND_IMAGE', 'skillhub-marketplace:' + REVISION),
                    HUB_FRONTEND_IMAGE=os.getenv('KBS_SKILLHUB_FRONTEND_IMAGE', gallery_image()))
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
    if os.getenv('KBS_OFFLINE_BUNDLE'):
        bundle = Path(os.environ['KBS_OFFLINE_BUNDLE'])
        settings['HUB_SOURCE'] = (bundle / 'hub').as_posix()
        command.extend(['-f', api.required(bundle / 'hub-images.json')])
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


def browser_origin(api, platform, service):
    url = urlsplit(api.frontend_url(platform, service))
    host = os.getenv('KBS_PUBLIC_HOST', '')
    if not host:
        return url.geturl()
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]*', host):
        raise ValueError('KBS_PUBLIC_HOST must be a host name or IPv4 address without a port')
    default_port = 443 if url.scheme == 'https' else 80
    port = f':{url.port}' if url.port and url.port != default_port else ''
    return url._replace(netloc=host.lower() + port).geturl()


def prepare(api, directory, platform, port):
    if not port:
        return
    project = platform['name'] + '-skills'
    if platform['networks']['skillhub']['name'] != project + '_link' or project == os.getenv('KBS_PROJECT', 'kb-suite'):
        raise ValueError('SkillHub project does not match the enterprise project')
    origin = browser_origin(api, platform, 'manager-web')
    marker = directory / 'installation.json'
    state = releases.load(marker)
    hub = site(port, (state or {}).get('site', ''), (state or {}).get('bind', ''))
    # The site's WorkSwarm sign-in page is served by User Web, at the address browsers use for it.
    user_origin = user_web_origin(api, directory, platform)
    idp_ports = platform['services'].get('identity', {}).get('ports', [])
    if (f'http://127.0.0.1:{port}' in (origin, user_origin)
            or any(str(p['published']) == str(port) for p in idp_ports)):
        raise ValueError('Choose a separate KBS_SKILLHUB_PORT')
    if not _loopback(hub['origin']) and _loopback(user_origin):
        api.LOG.warning('KBS_SKILLHUB_ORIGIN is reachable from other machines, but User Web is not; '
                        'set IDENTITY_DESKTOP_SERVER_ORIGIN so WorkSwarm sign-in works for them')
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    verify_project(api.docker_path(), project, state)
    if not state:
        releases.save(marker, {'project': project, 'ready': False, 'port': port, 'origin': origin,
                               'user_origin': user_origin, 'site': hub['origin'], 'bind': hub['bind']})
    if os.getenv('KBS_OFFLINE_BUNDLE'):
        command, env = stack(api, directory, project, port, origin, user_origin, hub['origin'], hub['bind'])
        api.LOG.info('[企业广场] 正在使用离线镜像启动托管企业广场（SkillHub）并等待就绪 ...')
        run(*command, 'up', '-d', '--no-build', '--pull', 'never', '--wait', '--wait-timeout',
            str(api.start_timeout(True)), env=env)
    else:
        start_online(api, directory, project, port, origin, user_origin, hub)
    releases.save(marker, {'project': project, 'ready': True, 'port': port, 'origin': origin,
                           'user_origin': user_origin, 'site': hub['origin'], 'bind': hub['bind']})
    api.LOG.info('Private SkillHub ready: %s (listening on %s:%s)', hub['origin'], hub['bind'], port)


def build_gallery(command, env, directory):
    git = str(executable('git.exe' if os.name == 'nt' else 'git'))
    upstream = Path(env['HUB_SOURCE'])
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        context = Path(scratch)
        (context / 'docker').mkdir()
        recipe = 'docker/Dockerfile.skillhub-frontend'
        shutil.copyfile(upstream / recipe, context / recipe)
        shutil.copytree(upstream / 'frontend', context / 'frontend',
                        ignore=shutil.ignore_patterns('node_modules', 'dist', '.env*', '.git'))
        run(git, 'init', '--quiet', cwd=context)
        run(git, '-c', 'core.autocrlf=false', 'apply', '--whitespace=error-all', '--',
            str(HERE / 'gallery-presets.patch'), cwd=context)
        run(*command, 'build', 'hub-frontend', env=dict(env, HUB_SOURCE=context.as_posix()))


def start_online(api, directory, project, port, origin, user_origin, hub):
    api.LOG.info('[企业广场] 正在准备 SkillHub 源码与配置 ...')
    source(directory)
    command, env = stack(api, directory, project, port, origin, user_origin, hub['origin'], hub['bind'])
    for role, image in (('hub-init', 'HUB_BACKEND_IMAGE'), ('hub-frontend', 'HUB_FRONTEND_IMAGE')):
        if run(api.docker_path(), 'image', 'inspect', '--format', '{{.Id}}', '--', env[image],
               capture=True, check=False).returncode:
            api.LOG.info('[企业广场] 正在构建 %s 镜像（%s）...', role, env[image])
            if role == 'hub-frontend':
                build_gallery(command, env, directory)
            else:
                run(*command, 'build', role, env=env)
    api.LOG.info('[企业广场] 正在启动托管企业广场服务并等待就绪 ...')
    run(*command, 'up', '-d', '--no-build', '--wait', '--wait-timeout', str(api.start_timeout(True)), env=env)


def _loopback(origin):
    host = urlsplit(origin).hostname or ''
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def user_web_origin(api, directory, platform):
    """Prefer the public User Web address (IDENTITY_DESKTOP_SERVER_ORIGIN) over the local port."""
    # Built-in installations keep enterprise.env next to skillhub/, external packages under deploy/.
    for settings in (directory.parent / 'enterprise.env', directory.parent / 'deploy/enterprise.env'):
        if settings.is_file():
            endpoint = api.desktop_tls.read_endpoint(settings)
            if endpoint:
                return endpoint.origin
            break
    return browser_origin(api, platform, 'user-web')


def stop(api, directory, platform_name):
    state = releases.load(directory / 'installation.json')
    if not state:
        return
    if state['project'] != platform_name + '-skills':
        raise ValueError('Use the original SkillHub project')
    command, env = stack(api, directory, state['project'], state['port'], state['origin'],
                         state.get('user_origin', ''), state.get('site', ''), state.get('bind', ''))
    run(*command, 'stop', env=env)
