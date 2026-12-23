#!/usr/bin/env python3
"""Package a successful built-in WorkSwarm deployment, never its data or credentials."""

import argparse
import asyncio
from datetime import datetime, timezone
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
COMPOSE = HERE.parent / 'compose'
ENTERPRISE = COMPOSE / 'swarm/enterprise'
sys.path.append(str(ENTERPRISE))
from enterprise_cli import executable, run
import build_plan
import skillhub
import start

LOG = logging.Logger('ks_offline.pack', level=logging.INFO)


def docker(*args, data=None):
    result = run(start.docker_path(), *args, capture=True, data=data)
    return result.stdout.decode().strip()


def check_release(release):
    refs = release.get('refs', {})
    if not {'solution', 'core', 'runtime'} <= refs.keys():
        raise ValueError('Missing build inputs. Deploy from the online checkout before packing.')
    inputs = build_plan.inputs(refs, authz=True, backends=('dap',))
    stale = {role for role, digest in inputs.items() if release['inputs'].get(role) != digest}
    required = set().union(*start.offline_groups())
    stale.update(required.difference(release['ids']))
    for name, role in start.enterprise_images.ROLES.items():
        if role not in stale and name not in stale and not start.releases.qualified(
                start.docker_path(), release['ids'][name], role, inputs[role]):
            stale.add(role)
    if stale:
        raise ValueError('Rebuild and deploy before packing. Missing or stale: ' + ', '.join(sorted(stale)))
    return {name: release['ids'][name] for name in sorted(required)}


def check_marketplace(hub, revisions):
    gallery = skillhub.gallery_image()
    images = start.releases.image_ids(start.docker_path(), [gallery])
    if images.get(gallery) != hub['hub-frontend']:
        raise ValueError('Stale hub-frontend. Deploy the current gallery patch before packing.')
    for name in ('hub-edge', 'hub-backend'):
        if revisions.get(name) != skillhub.adapter_revision():
            raise ValueError(f'Stale {name}. Deploy the current marketplace adapter before packing.')


def build_info(release):
    git = str(executable('git.exe' if os.name == 'nt' else 'git'))
    commit = run(git, 'rev-parse', 'HEAD', cwd=ROOT, capture=True).stdout.decode().strip()
    dirty = run(git, 'status', '--porcelain', cwd=ROOT, capture=True).stdout
    return {'commit': commit, 'dirty': bool(dirty), 'release': release['version'],
            'packed_at': datetime.now(timezone.utc).isoformat(), 'inputs': release['inputs'],
            'adapter': skillhub.adapter_revision(), 'gallery': skillhub.gallery_image()}


def inventory(settings):
    state = settings / 'enterprise'
    release = json.loads((state / 'releases/history.json').read_bytes())['current']
    market = json.loads((state / 'skillhub/installation.json').read_bytes())
    if not market.get('ready') or not release.get('skillhub_port'):
        raise ValueError('Deploy the managed enterprise marketplace before packing.')
    if release['backends'] != ['dap']:
        raise ValueError('This edition requires the DAP knowledge backend and authorization.')
    main = check_release(release)
    project = release['projects'][0] + '-skills'
    if market['project'] != project:
        raise ValueError('SkillHub and platform project names do not match')
    containers = docker('ps', '-a', '-q', '--filter', 'label=com.docker.compose.project=' + project).split()
    if not containers:
        raise ValueError('Managed marketplace containers are missing')
    fields = ('{{index .Config.Labels "com.docker.compose.service"}} {{.Image}} '
              '{{index .Config.Labels "kbs.adapter-revision"}}')
    rows = docker('inspect', '--format', fields, *containers).splitlines()
    hub, revisions = {}, {}
    for row in rows:
        name, image, *revision = row.split()
        hub[name] = image
        revisions[name] = ''.join(revision)
    if set(hub) != set(skillhub.SERVICES) or len(rows) != len(hub):
        raise ValueError('Incomplete or ambiguous marketplace service inventory')
    check_marketplace(hub, revisions)
    ids = sorted(set(main.values()) | set(hub.values()))
    if not all(re.fullmatch('sha256:[0-9a-f]{64}', image) for image in ids):
        raise ValueError('Expected immutable image IDs')
    platforms = docker('image', 'inspect', '--format', '{{.Os}}/{{.Architecture}}', *ids).splitlines()
    if set(platforms) != {'linux/amd64'}:
        raise ValueError('All images must be linux/amd64')
    docker('run', '--rm', '--network=none', '--pull=never', '--entrypoint', 'python', main['gateway'],
           '/opt/enterprise-migrate-plugins.py', '--check-only')
    spec = state / 'releases' / release['version'] / 'knowledge-service.json'
    json.loads(spec.read_bytes())
    return {'platform': main, 'hub': hub, 'revision': skillhub.REVISION, 'build': build_info(release)}, spec


WEB_ROOTS = {
    'user-web': '/app/jiuwenswarm/jiuwenswarm/channels/web/frontend/dist',
    'manager-web': '/app/agent-runtime/applications/manager/manager_web/dist',
}


def web_image(service, base, dist):
    root = WEB_ROOTS[service]
    image = base
    if dist:
        if not (dist / 'index.html').is_file() or not (dist / 'assets').is_dir():
            raise ValueError(f'{service}: expected the built dist directory')
        for path in dist.rglob('*'):
            if path.is_symlink() or path.name.startswith('.') or path.suffix.lower() in {'.env', '.key', '.pem', '.map'}:
                raise ValueError(f'{service}: unexpected file in the static build: {path.name}')
        result = run(start.docker_path(), 'run', '--rm', '--pull=never', '--network=none', '--entrypoint', 'diff',
                     '--mount', f'type=bind,src={dist.resolve()},dst=/check,readonly', '--', image, '-qr',
                     '/check', root, capture=True, check=False)
        if result.returncode:
            raise ValueError(f'{service}: dist does not match the released image. Rebuild and deploy before packing.')
    marker = '/hub-sso/publish' if service == 'user-web' else '/api/v1/auth/workswarm/enter'
    result = run(start.docker_path(), 'run', '--rm', '--pull=never', '--network=none', '--entrypoint', 'grep',
                 '--', image, '-rFq', '--', marker, str(PurePosixPath(root) / 'assets'), check=False)
    if result.returncode:
        raise ValueError(f'{service}: missing WorkSwarm marketplace sign-in. Rebuild and deploy the frontends.')
    return image


def verify_preset_images(manifest):
    platform = manifest['platform']
    checks = [
        (platform['manager-web'], 'manager-web', ['grep', '-rFq', '--', 'enterpriseMarket.presetAbout',
                                                str(PurePosixPath(WEB_ROOTS['manager-web']) / 'assets')]),
        (manifest['hub']['hub-frontend'], 'hub-frontend', ['grep', '-rFq', '--', '/enterprise-presets',
                                                         '/usr/share/nginx/html']),
        (platform['manager'], 'manager', ['python', '-B', '-c',
                                          'from manager_server.schedulers.preset_export import run_preset_export']),
    ]
    for image, service, command in checks:
        result = run(start.docker_path(), 'run', '--rm', '--pull=never', '--network=none', '--entrypoint',
                     command[0], '--', image, *command[1:], capture=True, check=False)
        if result.returncode:
            raise ValueError(f'{service}: preset synchronization missing. Rebuild and deploy before packing.')


async def export_images(manifest, output):
    ids = sorted(set(manifest['platform'].values()) | set(manifest['hub'].values()))
    LOG.info('Exporting %d distinct linux/amd64 images ...', len(ids))
    with gzip.open(output, 'wb', compresslevel=1) as compressed:
        process = await asyncio.create_subprocess_exec(
            start.docker_path(), 'image', 'save', '--', *ids, stdout=asyncio.subprocess.PIPE,
        )
        try:
            while True:
                chunk = await process.stdout.read(1024 * 1024)
                if not chunk:
                    break
                compressed.write(chunk)
        finally:
            if not process.stdout.at_eof() and process.returncode is None:
                process.kill()
                await process.communicate()
        if await process.wait():
            raise ValueError('Docker image export failed')


COMPOSE_FILES = (
    'kbsuite.sh', 'compose.yaml', 'da/kbs-tools.yml', 'dap/providers.py', 'dap/zhparser.sql',
    'gateway/backends.yaml', 'da/prompt-overlay/prompt-assets/segments/output-format.zh.md',
    'da/prompt-overlay/prompt-assets/clauses/kb-answer-rules/clause.meta.yaml',
    'da/prompt-overlay/prompt-assets/clauses/kb-answer-rules/clause.zh.md',
)
ENTERPRISE_FILES = (
    'build_plan.py', 'desktop_tls.py', 'desktop-nginx.conf', 'employee.py', 'enterprise_cli.py', 'enterprise_images.py',
    'first_install.py', 'pinned_sources.py', 'provision.py', 'releases.py', 'skillhub.py', 'start.py',
    'verify_control_plane.py', 'federation/check_config.py', 'federation/demo_idp.py', 'http-uuid.conf',
    'native/compose.yaml', 'native/init-db.sh', 'native/seed.py', 'compose.authz-env.yaml',
    'compose.authz.yaml', 'compose.integration.yaml', 'compose.knowledge.yaml',
)
MARKET_FILES = (*skillhub.ADAPTER, 'initialize.py', 'connect.yaml', 'stack.yaml', 'gallery.conf',
                'market.conf', 'connector-hub.yaml', 'skill-hub.yaml')


def copy_text(source, target):
    if source.is_symlink() or not source.is_file():
        raise ValueError(f'Missing or linked runtime file: {source.name}')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source.read_text(encoding='utf-8'), encoding='utf-8', newline='\n')


def stage(directory, settings, manifest, spec):
    files = [ROOT / 'authz/deploy/init-openfga.sh', HERE / 'verify.py']
    files.extend(COMPOSE / name for name in COMPOSE_FILES)
    files.extend(ENTERPRISE / name for name in ENTERPRISE_FILES)
    files.extend(skillhub.HERE / name for name in MARKET_FILES)
    for path in files:
        copy_text(path, directory / path.relative_to(ROOT))
    copy_text(spec, directory / COMPOSE.relative_to(ROOT) / 'da/build/knowledge-service.json')
    source = settings / 'enterprise/skillhub' / ('skillhub-' + skillhub.REVISION)
    for name in ('docker/compose_credentials.py', 'docker/mysql-credentials.sh', 'docker/mysql-init/01-init.sh'):
        copy_text(source / name, directory / 'hub' / name)
    for sql in (source / 'sql').rglob('*.sql'):
        copy_text(sql, directory / 'hub' / sql.relative_to(source))
    if not (directory / 'hub/sql/baseline/openjiuwen_market/DDL/market_assets.sql').is_file():
        raise ValueError('SkillHub bootstrap SQL is missing')
    services = {name: {'image': start.releases.tag_for(image), 'pull_policy': 'never'}
                for name, image in manifest['hub'].items()}
    for name, data in [('images', manifest), ('hub-images', {'services': services})]:
        (directory / f'{name}.json').write_text(json.dumps(data, indent=2, sort_keys=True), encoding='utf-8')


def assemble(directory, images, output):
    target = output / 'workswarm-amd64.tar'
    temporary = directory.parent / target.name
    with tarfile.TarFile(temporary, mode='w', format=tarfile.PAX_FORMAT) as archive:
        for path in sorted(directory.rglob('*')):
            if path.is_file():
                name = path.relative_to(directory).as_posix()
                info = tarfile.TarInfo(name)
                info.mode = 0o755 if name.endswith('.sh') else 0o644
                info.size = path.stat().st_size
                with path.open('rb') as stream:
                    archive.addfile(info, stream)
        info = tarfile.TarInfo('images.tar.gz')
        info.size = images.stat().st_size
        with images.open('rb') as stream:
            archive.addfile(info, stream)
    with temporary.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    installer = directory.parent / 'install.sh'
    script = (HERE / 'install.sh').read_text(encoding='utf-8')
    installer.write_text(script.replace('@ARCHIVE_SHA256@', digest), encoding='utf-8', newline='\n')
    installer.chmod(0o755)
    temporary.replace(target)
    installer.replace(output / installer.name)
    LOG.info('%s: %s bytes, SHA256 %s', target.name, format(target.stat().st_size, ','), digest)
    LOG.info('Copy install.sh and %s from %s', target.name, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings', type=Path, default=Path(os.environ.get('KBS_SECRETS_DIR', Path.home() / '.config/kb-suite')))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--user-web-dist', type=Path)
    parser.add_argument('--manager-web-dist', type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(ROOT) or output.is_relative_to(args.settings.resolve()):
        raise ValueError('Choose an output directory outside the repository and installation settings')
    output.mkdir(parents=True, exist_ok=True)
    manifest, spec = inventory(args.settings)
    for service, dist in [('user-web', args.user_web_dist), ('manager-web', args.manager_web_dist)]:
        manifest['platform'][service] = web_image(service, manifest['platform'][service], dist)
    verify_preset_images(manifest)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        directory = Path(scratch) / 'runtime'
        stage(directory, args.settings, manifest, spec)
        images = Path(scratch) / 'images.tar.gz'
        asyncio.run(export_images(manifest, images))
        assemble(directory, images, output)


if __name__ == '__main__':
    LOG.addHandler(logging.StreamHandler(sys.stdout))
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f'Offline pack failed: {error}')
