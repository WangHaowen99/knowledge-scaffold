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
import time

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


VALID_AUTH_MODES = ('local', 'oauth2', 'oauth2-demo')


def check_release(release, backends=('dap',)):
    refs = release.get('refs', {})
    if not {'solution', 'core', 'runtime'} <= refs.keys():
        raise ValueError('Missing build inputs. Deploy from the online checkout before packing.')
    inputs = build_plan.inputs(refs, authz=True, backends=backends)
    stale = {role for role, digest in inputs.items() if release['inputs'].get(role) != digest}
    required = set().union(*start.offline_groups(backends))
    stale.update(required.difference(release['ids']))
    for name, role in start.enterprise_images.ROLES.items():
        if role not in stale and name not in stale and not start.releases.qualified(
                start.docker_path(), release['ids'][name], role, inputs[role]):
            stale.add(role)
    if stale:
        raise ValueError('Rebuild and deploy before packing. Missing or stale: ' + ', '.join(sorted(stale)))
    return {name: release['ids'][name] for name in sorted(required)}


def check_manual(image):
    expected = build_plan.manual_digest()
    actual = docker('run', '--rm', '--network=none', '--pull=never', '--entrypoint', 'python',
                    image, '-B', '-m', 'kb_gateway.manual_bundle')
    if actual != expected:
        raise ValueError('Stale knowledge manual. Deploy the current kb-gateway before packing.')
    return expected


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


def inventory(settings, *, allow_partial_backends=False):
    state = settings / 'enterprise'
    release = json.loads((state / 'releases/history.json').read_bytes())['current']
    market = json.loads((state / 'skillhub/installation.json').read_bytes())
    if not market.get('ready') or not release.get('skillhub_port'):
        raise ValueError('Deploy the managed enterprise marketplace before packing.')
    builtin = start.employee.BUILTIN_BACKENDS
    raw_backends = tuple(release.get('backends') or ())
    if (not raw_backends or any(name not in builtin for name in raw_backends)
            or len(set(raw_backends)) != len(raw_backends)):
        raise ValueError('Invalid or missing knowledge backends in current release; '
                         'deploy with --authz and --backends dap,weknora first.')
    backends = tuple(name for name in builtin if name in raw_backends)
    if not allow_partial_backends and set(backends) != set(builtin):
        missing = ','.join(name for name in builtin if name not in backends)
        raise ValueError(
            f'Offline bundle requires all built-in knowledge backends ({",".join(builtin)}), missing: {missing}. '
            'Deploy online with --backends dap,weknora first, or pass --allow-partial-backends for testing.'
        )
    main = check_release(release, backends)
    login_mode_file = state / 'login-mode'
    default_auth_mode = 'local'
    if login_mode_file.is_file():
        saved_mode = login_mode_file.read_text(encoding='utf-8').strip()
        if saved_mode in VALID_AUTH_MODES:
            default_auth_mode = saved_mode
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
    manifest = {
        'platform': main,
        'hub': hub,
        'revision': skillhub.REVISION,
        'backends': list(backends),
        'default_auth_mode': default_auth_mode,
        'build': build_info(release),
    }
    if 'dap' in backends:
        manifest['manual'] = check_manual(main['kb-gateway'])
    return manifest, spec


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


PROGRESS_INTERVAL_SECONDS = 5.0
HASH_CHUNK_BYTES = 4 * 1024 * 1024


def _format_size(num_bytes):
    if num_bytes >= 1024 ** 3:
        return f'{num_bytes / (1024 ** 3):.2f} GiB'
    return f'{num_bytes / (1024 ** 2):.1f} MiB'


def _format_duration(seconds):
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    return f'{minutes}m{secs:02d}s' if minutes else f'{secs}s'


def _estimate_images_bytes(ids):
    try:
        output = docker('image', 'inspect', '--format', '{{.Size}}', *ids)
    except (OSError, subprocess.CalledProcessError, ValueError):
        return 0
    sizes = [int(line) for line in output.splitlines() if line.strip().isdigit()]
    return sum(sizes)


class _ProgressReader:
    """Wrap a binary stream to log copy progress while writing large tar entries."""

    def __init__(self, stream, total_bytes, label):
        self._stream = stream
        self._total = total_bytes
        self._label = label
        self._done = 0
        self._started = time.monotonic()
        self._last_report = self._started

    def read(self, size=-1):
        chunk = self._stream.read(size)
        if not chunk:
            return chunk
        self._done += len(chunk)
        now = time.monotonic()
        if now - self._last_report >= PROGRESS_INTERVAL_SECONDS:
            pct = (self._done * 100.0 / self._total) if self._total > 0 else 0.0
            LOG.info(
                '%s %s / %s (%.1f%%, elapsed %s)',
                self._label, _format_size(self._done), _format_size(self._total),
                pct, _format_duration(now - self._started),
            )
            self._last_report = now
        return chunk


def _sha256_with_progress(path):
    total = path.stat().st_size
    hasher = hashlib.sha256()
    done = 0
    started = time.monotonic()
    last_report = started
    LOG.info('[5/5] Calculating SHA-256 for %s (%s) ...', path.name, _format_size(total))
    with path.open('rb') as stream:
        while True:
            chunk = stream.read(HASH_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
            done += len(chunk)
            now = time.monotonic()
            if now - last_report >= PROGRESS_INTERVAL_SECONDS:
                pct = (done * 100.0 / total) if total > 0 else 0.0
                LOG.info(
                    '  SHA-256 progress: %s / %s (%.1f%%, elapsed %s)',
                    _format_size(done), _format_size(total), pct, _format_duration(now - started),
                )
                last_report = now
    LOG.info('  SHA-256 finished in %s.', _format_duration(time.monotonic() - started))
    return hasher.hexdigest()


async def export_images(manifest, output):
    ids = sorted(set(manifest['platform'].values()) | set(manifest['hub'].values()))
    estimated = _estimate_images_bytes(ids)
    est_hint = f' (~{_format_size(estimated)} uncompressed)' if estimated > 0 else ''
    LOG.info('[3/5] Exporting and compressing %d distinct linux/amd64 images%s ...', len(ids), est_hint)
    started = time.monotonic()
    last_report = started
    raw_bytes = 0
    with gzip.open(output, 'wb', compresslevel=1) as compressed:
        process = await asyncio.create_subprocess_exec(
            start.docker_path(), 'image', 'save', '--', *ids, stdout=asyncio.subprocess.PIPE,
        )
        try:
            read_task = None
            while True:
                if read_task is None:
                    read_task = asyncio.create_task(process.stdout.read(1024 * 1024))
                done, _ = await asyncio.wait(
                    {read_task}, timeout=max(PROGRESS_INTERVAL_SECONDS, 1.0),
                )
                if not done:
                    now = time.monotonic()
                    if raw_bytes == 0:
                        LOG.info(
                            '  Waiting for Docker daemon to prepare image layers (elapsed %s) ...',
                            _format_duration(now - started),
                        )
                    else:
                        LOG.info(
                            '  Export still running (read %s, elapsed %s) ...',
                            _format_size(raw_bytes), _format_duration(now - started),
                        )
                    last_report = now
                    continue
                chunk = read_task.result()
                read_task = None
                if not chunk:
                    break
                compressed.write(chunk)
                raw_bytes += len(chunk)
                now = time.monotonic()
                if now - last_report >= PROGRESS_INTERVAL_SECONDS:
                    out_bytes = output.stat().st_size if output.exists() else 0
                    if estimated > 0:
                        pct = min(99.9, raw_bytes * 100.0 / estimated)
                        LOG.info(
                            '  Export progress: read %s / ~%s (%.1f%%), compressed %s, elapsed %s',
                            _format_size(raw_bytes), _format_size(estimated), pct,
                            _format_size(out_bytes), _format_duration(now - started),
                        )
                    else:
                        LOG.info(
                            '  Export progress: read %s, compressed %s, elapsed %s',
                            _format_size(raw_bytes), _format_size(out_bytes),
                            _format_duration(now - started),
                        )
                    last_report = now
        finally:
            if read_task is not None and not read_task.done():
                read_task.cancel()
                try:
                    await read_task
                except asyncio.CancelledError:
                    pass
            if not process.stdout.at_eof() and process.returncode is None:
                process.kill()
                await process.communicate()
        if await process.wait():
            raise ValueError('Docker image export failed')
    final_size = output.stat().st_size if output.exists() else 0
    LOG.info(
        '  Exported %s -> %s compressed in %s.',
        _format_size(raw_bytes), _format_size(final_size), _format_duration(time.monotonic() - started),
    )


COMPOSE_FILES = (
    'kbsuite.sh', 'compose.yaml', 'deploy.example.env', 'da/kbs-tools.yml', 'dap/providers.py', 'dap/zhparser.sql',
    'gateway/backends.yaml', 'weknora/bootstrap.py',
)
COMPOSE_DIRS = ('da/prompt-overlay',)
ENTERPRISE_FILES = (
    'build_plan.py', 'desktop-nginx.conf', 'desktop_tls.py', 'employee.py', 'enterprise_cli.py', 'enterprise_images.py',
    'first_install.py', 'pinned_sources.py', 'provision.py', 'releases.py', 'setup_wizard.py', 'skillhub.py',
    'start.py', 'verify_control_plane.py', 'http-uuid.conf',
    'native/compose.yaml', 'native/compose.demo.yaml', 'native/init-db.sh', 'native/seed.py',
)
ENTERPRISE_DIRS = ('federation',)
MARKET_EXCLUDED_FILES = {'README.md', 'compose.yaml'}


def _walk_runtime_dir(base_dir, *, exclude_files=(), exclude_prefixes=('test_',)):
    results = []
    for root, dirs, names in os.walk(base_dir):
        dirs[:] = sorted(d for d in dirs if d != '__pycache__' and not d.startswith('.'))
        for name in sorted(names):
            if name in exclude_files or name.startswith('.') or name.endswith('.pyc'):
                continue
            if any(name.startswith(prefix) for prefix in exclude_prefixes):
                continue
            results.append(Path(root) / name)
    return results


def runtime_files():
    files = [ROOT / 'authz/deploy/init-openfga.sh', HERE / 'verify.py']
    files.extend(COMPOSE / name for name in COMPOSE_FILES)
    for rel in COMPOSE_DIRS:
        files.extend(_walk_runtime_dir(COMPOSE / rel))
    files.extend(ENTERPRISE / name for name in ENTERPRISE_FILES)
    files.extend(sorted(ENTERPRISE.glob('compose*.yaml')))
    for rel in ENTERPRISE_DIRS:
        files.extend(_walk_runtime_dir(ENTERPRISE / rel))
    files.extend(_walk_runtime_dir(skillhub.HERE, exclude_files=MARKET_EXCLUDED_FILES))
    return list(dict.fromkeys(files))


def copy_text(source, target):
    if source.is_symlink() or not source.is_file():
        raise ValueError(f'Missing or linked runtime file: {source.name}')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source.read_text(encoding='utf-8'), encoding='utf-8', newline='\n')


def stage(directory, settings, manifest, spec):
    for path in runtime_files():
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
    image_size = images.stat().st_size
    started = time.monotonic()
    LOG.info('[4/5] Assembling %s (images.tar.gz: %s) ...', target.name, _format_size(image_size))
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
        info.size = image_size
        with images.open('rb') as stream:
            archive.addfile(info, _ProgressReader(stream, image_size, '  Archive write progress:'))
    LOG.info('  Assembled %s in %s.', target.name, _format_duration(time.monotonic() - started))
    digest = _sha256_with_progress(temporary)
    installer = directory.parent / 'install.sh'
    script = (HERE / 'install.sh').read_text(encoding='utf-8')
    installer.write_text(script.replace('@ARCHIVE_SHA256@', digest), encoding='utf-8', newline='\n')
    installer.chmod(0o755)
    template = directory.parent / 'deploy.example.env'
    copy_text(COMPOSE / 'deploy.example.env', template)
    template.chmod(0o644)
    temporary.replace(target)
    installer.replace(output / installer.name)
    template.replace(output / template.name)
    LOG.info('%s: %s bytes, SHA256 %s', target.name, format(target.stat().st_size, ','), digest)
    LOG.info('Copy install.sh and %s from %s (optional config template: %s)', target.name, output, template.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--settings', type=Path,
        default=Path(os.environ.get('KBS_SECRETS_DIR', Path.home() / '.config/kb-suite')),
    )
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--user-web-dist', type=Path)
    parser.add_argument('--manager-web-dist', type=Path)
    parser.add_argument(
        '--allow-partial-backends', action='store_true',
        help='Allow packaging a subset of built-in knowledge backends (for development/testing only)',
    )
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(ROOT) or output.is_relative_to(args.settings.resolve()):
        raise ValueError('Choose an output directory outside the repository and installation settings')
    output.mkdir(parents=True, exist_ok=True)
    LOG.info('[1/5] Checking deployment inventory and image integrity ...')
    manifest, spec = inventory(args.settings, allow_partial_backends=args.allow_partial_backends)
    for service, dist in [('user-web', args.user_web_dist), ('manager-web', args.manager_web_dist)]:
        manifest['platform'][service] = web_image(service, manifest['platform'][service], dist)
    verify_preset_images(manifest)
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        directory = Path(scratch) / 'runtime'
        LOG.info('[2/5] Staging offline runtime files and manifests ...')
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
