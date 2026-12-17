"""Synthetic offline installer checks for independently owned Auth."""

import json
import os
import hashlib
import shutil
import subprocess
import tarfile

import pytest

from test_knowledge_hub_deploy import _run as run_script
from test_separated_evaluation_deploy import _prepare, _repack
from test_workbench_deploy import DEPLOY_ROOT, REPO_ROOT, _calls, _write_executable


AUTH_IMAGE = 'sha256:' + 'a' * 64
AUTH_ADMIN_TOKEN = 'synthetic-auth-admin-token-00000000000000000000'


def _auth_package(tmp_path):
    root = tmp_path / 'auth-stage' / 'onto-auth'
    (root / 'deploy/auth-shell').mkdir(parents=True)
    (root / 'images').mkdir()
    (root / 'images/auth-server.tar').write_text('synthetic image')
    (root / 'images/auth-runtime.tar').write_text('synthetic tool image')
    (root / 'images/auth-runtime.sha256').write_text('synthetic checksum')
    (root / 'deploy/auth-runtime.image').write_text(AUTH_IMAGE)
    (root / 'deploy/auth-shell/main.sh').write_text('# synthetic shell entry\n')
    (root / 'deploy/auth-upgrade.sh').write_text('# synthetic upgrade entry\n')
    _write_executable(root / 'deploy/auth-runtime.sh', """
operation="$1"; shift
python3 - "$operation" "$@" <<'PY_AUTH'
import json
import os
import sys
from pathlib import Path

operation = sys.argv[1]
consumer = Path(os.environ['STUB_CONSUMER_DIR'])
owner = Path(sys.argv[sys.argv.index('--owner-dir') + 1])
with Path(os.environ['CALLS_FILE']).open('a') as stream:
    stream.write('auth-' + operation + '\\n')
    if operation == 'migrate' and (consumer / 'deploy/state/auth-owner.json').exists():
        stream.write('auth-migrate-resume\\n')
if operation == 'upgrade':
    raise SystemExit(int(os.environ.get('STUB_AUTH_UPGRADE_RC', '0')))
if operation == 'migrate' and os.environ.get('STUB_AUTH_MIGRATE_RC'):
    raise SystemExit(int(os.environ['STUB_AUTH_MIGRATE_RC']))
if operation == 'install':
    owner_env = Path(sys.argv[sys.argv.index('--env-file') + 1])
    assert owner_env == owner / '.env' and owner_env.is_file()
    assert (consumer / 'backend/.env').is_file()
    def token(path):
        return next((line.split('=', 1)[1].strip().strip('\\"\\'')
                     for line in path.read_text().splitlines()
                     if line.startswith('AUTH_SERVER_ADMIN_TOKEN=')), '')
    if (owner / 'deploy/state/ownership.json').exists() \
            or (consumer / 'deploy/state/auth-owner.json').exists():
        assert not token(consumer / 'backend/.env') or token(owner_env) == token(consumer / 'backend/.env')
    owner_values = dict((key, value.strip().strip(chr(34) + chr(39)))
                        for key, value in (line.removeprefix('export ').split('=', 1)
                                           for line in owner_env.read_text().splitlines() if '=' in line))
    client_env = consumer / 'backend/.env'
    lines = [line for line in client_env.read_text().splitlines()
             if not line.startswith(('AUTH_SERVER_ADMIN_TOKEN=', 'AUTH_SERVER_URL=', 'AUTH_SERVER_ISSUER=',
                                     'AUTH_SERVER_AUDIENCE='))]
    lines.append(f"AUTH_SERVER_ADMIN_TOKEN={owner_values['AUTH_SERVER_ADMIN_TOKEN']}")
    lines.extend((f'{key}={owner_values[key]}' for key in
                  ('AUTH_SERVER_ISSUER', 'AUTH_SERVER_AUDIENCE')))
    lines.append('AUTH_SERVER_URL=http://auth-server:5056')
    client_env.write_text('\\n'.join(lines) + '\\n')
    client_record = consumer / 'deploy/state/auth-owner.json'
    if client_record.is_file() and json.loads(client_record.read_text()).get('source') == 'independent-client':
        assert '--attach-only' not in sys.argv
    if (owner / 'deploy/state/ownership.json').exists():
        assert '--attach-only' in sys.argv
state = json.loads(Path(os.environ['STUB_AUTH_RECORD']).read_text())
state['ownerDir'] = str(owner)
state['targetProject'] = sys.argv[sys.argv.index('--project') + 1]
state['step'] = 'completed'
(consumer / 'deploy/state').mkdir(parents=True, exist_ok=True)
(consumer / 'deploy/state/auth-owner.json').write_text(json.dumps(state))
(owner / 'deploy/state').mkdir(parents=True, exist_ok=True)
(owner / 'deploy/state/ownership.json').write_text(json.dumps(state))
PY_AUTH
""")
    files = {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in root.rglob('*') if path.is_file()}
    (root / 'auth-release.json').write_text(json.dumps({
        'schema_version': 1, 'contract': 'auth-v1', 'version': 'test',
        'architecture': 'amd64', 'image_id': AUTH_IMAGE, 'files': files}))
    package = tmp_path / 'onto-auth-test-linux-amd64.tar.gz'
    with tarfile.open(package, 'w:gz') as archive:  # NOSONAR(S5042): synthetic test archive
        archive.add(root, arcname=root.name)
    return package


def _run(setup, *, interactive=False, **overrides):
    assert not interactive
    args = [str(DEPLOY_ROOT / 'install-consumer-modeling.sh')]
    if setup['mode'] == 'upgrade':
        args.append('upgrade')
    elif setup['mode'] == 'legacy':
        args.extend(['--upgrade-from', str(setup['legacy'])])
    args.extend(['--consumer-package', str(setup['packages'][0]),
                 '--auth-package', str(setup['auth_package']),
                 '--onto-modeling-package', str(setup['packages'][2]),
                 '--knowledge-hub-package', str(setup['hub_package']),
                 '--evaluation-package', str(setup['evaluation_package'])])
    env = {**setup['env'], 'INSTALL_ROOT': str(setup['target']),
           **({'AUTH_OWNER_DIR': setup['env']['STUB_AUTH_OWNER']} if setup['mode'] == 'install' else {}),
           **({'ONTO_WEB_PORT': '5110'} if setup['mode'] == 'legacy' else {}), **overrides}
    result = run_script(args, env)
    return result.returncode, result.stdout + result.stderr


def independent_setup(tmp_path, mode):
    setup = _prepare(tmp_path, mode)
    consumer = setup['target'] / 'onto-agent'
    owner = tmp_path / 'independent-auth'
    (consumer / 'deploy/state').mkdir(parents=True, exist_ok=True)
    (consumer / 'backend').mkdir(parents=True, exist_ok=True)
    (owner / 'deploy/state').mkdir(parents=True)
    state = {'step': 'completed', 'ownerDir': str(owner), 'container': 'auth-owner',
             'targetProject': 'independent-auth', 'oldImage': AUTH_IMAGE,
             'dataIdentity': ['volume', 'synthetic-auth-data'],
             'consumerNetworks': {'default': 'onto-agent_default'}}
    owner_record = json.dumps(state)
    (consumer / 'deploy/state/auth-owner.json').write_text(owner_record)
    (owner / 'deploy/state/ownership.json').write_text(owner_record)
    record_path = tmp_path / 'auth-record.json'
    record_path.write_text(owner_record)
    setup['env'].update(STUB_AUTH_RECORD=str(record_path), STUB_AUTH_OWNER=str(owner))
    with (consumer / 'backend/.env').open('a') as stream:
        stream.write('AUTH_SERVER_URL=http://auth-server:5056\n'
                     'AUTH_DEPLOYMENT_MODE=external\n'
                     f'AUTH_SERVER_ADMIN_TOKEN={AUTH_ADMIN_TOKEN}\n')
        if mode != 'install':
            stream.write('AUTH_SERVER_ISSUER=https://auth.example.com\n'
                         'AUTH_SERVER_AUDIENCE=synthetic\n')
    verifier = '''#!/bin/bash
python3 - "$@" <<'PY_AUTH'
import os
import sys
from pathlib import Path
if sys.argv[1] not in ('verify', 'health', 'consumer-health'):
    raise SystemExit(1)
if sys.argv[1] in ('health', 'consumer-health'):
    calls_file = Path(os.environ['CALLS_FILE'])
    calls = calls_file.read_text() if calls_file.exists() else ''
    if 'consumer-install' not in calls and 'consumer-upgrade' not in calls:
        raise SystemExit(1)
    if sys.argv[1] == 'consumer-health':
        Path(str(calls_file) + '.auth-health').write_text(calls)
PY_AUTH
'''
    (consumer / 'deploy/auth_external.sh').write_text(verifier)
    package = setup['packages'][0]
    stage = package.parent / (package.name + '.stage') / 'onto-agent'
    (stage / 'deploy/manifest.json').write_text(json.dumps({'auth_deployment_mode': 'external'}))
    (stage / 'deploy/docker-compose.release.yml').write_text(json.dumps({'services': {'backend': {}}, 'volumes': {}}))
    (stage / 'deploy/auth_external.sh').write_text(verifier)
    (stage / 'deploy/auth-runtime.sh').write_text('# synthetic\n')
    (stage / 'deploy/auth-runtime.image').write_text(AUTH_IMAGE)
    (stage / 'deploy/auth-shell').mkdir(exist_ok=True)
    (stage / 'deploy/auth-shell/main.sh').write_text('# synthetic\n')
    (stage / 'images').mkdir(exist_ok=True)
    (stage / 'images/auth-runtime.tar').write_text('synthetic tool image')
    (stage / 'images/auth-runtime.sha256').write_text('synthetic checksum')
    (stage / 'deploy/deploy_support.py').write_text('# synthetic\n')
    (stage / 'deploy/common.sh').write_text('external_auth_enabled() { :; }\n')
    _repack(package)
    docker = tmp_path / 'bin/docker'
    original = docker.read_text()
    _write_executable(docker, '''
if [ "$1" = container ] && [ "$2" = inspect ] && [ "${3:-}" = auth-owner ]; then
    [ "${STUB_AUTH_MISSING:-0}" != 1 ] || exit 1
    if [ "${4:-}" != --format ]; then
        project="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["targetProject"])' "${STUB_CONSUMER_DIR}/deploy/state/auth-owner.json")"
        printf '[{"Config":{"Labels":{"com.docker.compose.project":"%s"}},"Mounts":[{"Destination":"/data","Type":"volume","Name":"%s"}]}]\\n' "$project" "${STUB_AUTH_VOLUME:-synthetic-auth-data}"
        exit 0
    fi
    case "$*" in *'.Image'*) printf '%s\\n' "${STUB_AUTH_CURRENT_IMAGE:-sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb}" ;; esac
    case "$*" in *NetworkSettings.Networks*) printf '%s\\n' "${STUB_AUTH_NETWORK:-onto-agent_default}" ;; esac
    case "$*" in *Aliases*) printf 'auth-server\\n' ;; esac
    case "$*" in *State.Running*)
        if [ "${STUB_AUTH_STOPPED:-0}" = 1 ] && [ ! -f "${CALLS_FILE}.auth-started" ]; then
            printf 'false\\n'
        else
            printf 'true\\n'
        fi ;;
    esac
    exit 0
fi
if [ "$1" = start ] && [ "${2:-}" = auth-owner ]; then
    printf 'auth-start\\n' >> "$CALLS_FILE"
    [ "${STUB_AUTH_START_FAIL:-0}" != 1 ] || exit 1
    : > "${CALLS_FILE}.auth-started"
    exit 0
fi
if [ "$1" = stop ] && [ "${3:-}" = 30 ] && [ "${4:-}" = auth-owner ]; then
    printf 'auth-stop\\n' >> "$CALLS_FILE"
    exit "${STUB_AUTH_STOP_RC:-0}"
fi
if [ "$1" = exec ] && [ "${2:-}" = -i ] && [ "${3:-}" = auth-owner ]; then
    read -r token || :
    [ "$token" = "${STUB_AUTH_ADMIN_TOKEN:-synthetic-auth-admin-token-00000000000000000000}" ]
    exit $?
fi
if [ "$1" = exec ] && [ "${2:-}" = auth-owner ]; then
    if [ -f "${STUB_AUTH_OWNER}/.env" ] || [ -f "${STUB_CONSUMER_DIR}/../onto-auth/.env" ]; then
        owner_env="${STUB_AUTH_OWNER}/.env"
        [ -f "$owner_env" ] || owner_env="${STUB_CONSUMER_DIR}/../onto-auth/.env"
        issuer="$(sed -n 's/^AUTH_SERVER_ISSUER=//p; s/^export AUTH_SERVER_ISSUER=//p' "$owner_env" | tail -n 1)"
        audience="$(sed -n 's/^AUTH_SERVER_AUDIENCE=//p; s/^export AUTH_SERVER_AUDIENCE=//p' "$owner_env" | tail -n 1)"
        issuer="${issuer#\\'}"; issuer="${issuer%\\'}"
        printf '%s\\n%s\\n' "${issuer:-http://auth-server:5056}" "${audience:-knowledge-scaffold}"
    else
        printf 'https://auth.example.com\\nsynthetic\\n'
    fi
    exit 0
fi
if [ "$1" = container ] && [ "$2" = inspect ] && [ "${3:-}" = onto-agent-backend ] && [ "${5:-}" = '{{range $name, $_ := .NetworkSettings.Networks}}{{println $name}}{{end}}' ]; then
    [ "${STUB_CONSUMER_NETWORK_MISSING:-0}" != 1 ] || exit 1
    printf 'unrelated-network\\n%s\\n' "${STUB_AUTH_NETWORK:-onto-agent_default}"
    exit 0
fi
''' + original)
    setup['auth_package'] = setup.get('auth_package') or _auth_package(tmp_path)
    return setup, owner_record


def test_first_install_preserves_auth_owner_record_and_never_stops_auth(tmp_path):
    setup, owner_record = independent_setup(tmp_path, 'install')
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    assert (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').read_text() == owner_record
    assert 'CONSUMER_NETWORK=onto-agent_default' in (tmp_path / 'knowledge-hub.snapshot').read_text()
    assert _calls(setup)[0] == 'onto-preflight'
    assert _calls(setup).index('auth-upgrade') < _calls(setup).index('consumer-install')
    assert _calls(setup)[-4:] == ['consumer-install', 'hub-deploy', 'onto-deploy', 'evaluation-compose']
    onto_env = (setup['target'] / 'onto-modeling/.env').read_text()
    assert f'ONTO_WEB_AUTH_ADMIN_TOKEN={AUTH_ADMIN_TOKEN}' in onto_env
    stopped = tmp_path / 'calls.txt.stopped'
    assert not stopped.exists() or 'auth-owner' not in stopped.read_text()


def test_upgrade_from_missing_directory_fails_without_installing(tmp_path):
    setup, _ = independent_setup(tmp_path, 'legacy')
    absent = tmp_path / 'missing' / 'onto-agent'
    setup['legacy'] = absent
    status, output = _run(setup)
    assert status != 0
    assert '--upgrade-from 指向的 Consumer 安装目录不存在' in output
    assert _calls(setup) == []


def test_fresh_install_creates_auth_from_package_before_consumer(tmp_path):
    setup, owner_record = independent_setup(tmp_path, 'install')
    consumer_state = setup['target'] / 'onto-agent/deploy/state/auth-owner.json'
    consumer_state.unlink()
    (tmp_path / 'independent-auth/deploy/state/ownership.json').unlink()
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    assert _calls(setup).index('auth-install') < _calls(setup).index('consumer-install')
    assert 'consumer-install' in (tmp_path / 'calls.txt.auth-health').read_text()
    assert json.loads(consumer_state.read_text())['targetProject'] == 'onto-auth'
    owner_env = tmp_path / 'independent-auth/.env'
    values = dict(line.split('=', 1) for line in owner_env.read_text().splitlines())
    assert owner_env.stat().st_mode & 0o777 == 0o600
    assert values['AUTH_SERVER_AUDIENCE'] == 'knowledge-scaffold'
    assert values['AUTH_SERVER_ADMIN_TOKEN'] == AUTH_ADMIN_TOKEN
    assert len(values['AUTH_SERVER_ADMIN_TOKEN']) >= 32
    assert len(values['AUTH_BOOTSTRAP_ADMIN_PASSWORD']) >= 8
    assert values['AUTH_SERVER_ADMIN_TOKEN'] not in output
    assert values['AUTH_BOOTSTRAP_ADMIN_PASSWORD'] not in output


@pytest.mark.parametrize('relative,key', [
    ('knowledge-hub/.env', 'HUB_AUTH_URL'),
    ('eval-service/deploy/.env', 'EVAL_AUTH_ISSUER'),
    ('onto-modeling/.env', 'ONTO_WEB_AUTH_AUDIENCE'),
    ('onto-modeling/.env', 'ONTO_WEB_AUTH_ADMIN_TOKEN'),
])
def test_fresh_install_rejects_auth_reference_conflict_before_target_changes(tmp_path, relative, key):
    setup, _ = independent_setup(tmp_path, 'install')
    target = setup['target']
    (target / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner_state = tmp_path / 'independent-auth/deploy/state/ownership.json'
    owner_state.unlink()
    conflict = target / relative
    conflict.parent.mkdir(parents=True, exist_ok=True)
    conflict.write_text(f'{key}=synthetic-mismatch\n')
    before = {path.relative_to(target): path.read_bytes() for path in target.rglob('*') if path.is_file()}
    status, output = _run(setup)
    assert status != 0
    assert key in output and '与独立 Auth 不一致' in output
    assert _calls(setup) == []
    assert not owner_state.exists()
    assert not (tmp_path / 'independent-auth/.env').exists()
    assert {path.relative_to(target): path.read_bytes() for path in target.rglob('*') if path.is_file()} == before


def test_fresh_install_precheck_uses_auth_url_written_by_attachment(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    target = setup['target']
    (target / 'onto-agent/deploy/state/auth-owner.json').unlink()
    (tmp_path / 'independent-auth/deploy/state/ownership.json').unlink()
    consumer_env = target / 'onto-agent/backend/.env'
    consumer_env.write_text(consumer_env.read_text().replace(
        'AUTH_SERVER_URL=http://auth-server:5056',
        'AUTH_SERVER_URL=http://previous-auth.example.net:5056'))
    hub_env = target / 'knowledge-hub/.env'
    hub_env.parent.mkdir(parents=True, exist_ok=True)
    hub_env.write_text('HUB_AUTH_URL=http://previous-auth.example.net:5056\n')

    status, output = _run(setup)
    assert status != 0
    assert 'HUB_AUTH_URL 与独立 Auth 不一致' in output
    assert _calls(setup) == []
    assert not (tmp_path / 'independent-auth/.env').exists()


@pytest.mark.parametrize('consumer_token', [True, False])
def test_fresh_install_rejects_stale_modeling_token_before_generating_auth_owner(tmp_path, consumer_token):
    setup, _ = independent_setup(tmp_path, 'install')
    target = setup['target']
    (target / 'onto-agent/deploy/state/auth-owner.json').unlink()
    (tmp_path / 'independent-auth/deploy/state/ownership.json').unlink()
    consumer_env = target / 'onto-agent/backend/.env'
    if not consumer_token:
        consumer_env.write_text('\n'.join(
            line for line in consumer_env.read_text().splitlines()
            if not line.startswith('AUTH_SERVER_ADMIN_TOKEN=')) + '\n')
    modeling_env = target / 'onto-modeling/.env'
    modeling_env.parent.mkdir(parents=True, exist_ok=True)
    modeling_env.write_text('ONTO_WEB_AUTH_ADMIN_TOKEN=synthetic-stale-token\n')
    before = {path.relative_to(target): path.read_bytes() for path in target.rglob('*') if path.is_file()}

    status, output = _run(setup)
    assert status != 0
    assert 'ONTO_WEB_AUTH_ADMIN_TOKEN 与独立 Auth 不一致' in output
    assert _calls(setup) == []
    assert not (tmp_path / 'independent-auth/.env').exists()
    assert {path.relative_to(target): path.read_bytes() for path in target.rglob('*') if path.is_file()} == before


@pytest.mark.parametrize('source', ['consumer', 'owner'])
def test_fresh_install_rejects_short_auth_token_before_changes(tmp_path, source):
    setup, _ = independent_setup(tmp_path, 'install')
    target = setup['target']
    (target / 'onto-agent/deploy/state/auth-owner.json').unlink()
    (tmp_path / 'independent-auth/deploy/state/ownership.json').unlink()
    if source == 'consumer':
        consumer_env = target / 'onto-agent/backend/.env'
        consumer_env.write_text(consumer_env.read_text().replace(AUTH_ADMIN_TOKEN, 'synthetic-short'))
    else:
        owner_env = tmp_path / 'independent-auth/.env'
        owner_env.write_text('AUTH_SERVER_ADMIN_TOKEN=synthetic-short\n')
        owner_env.chmod(0o600)
    before = {path.relative_to(target): path.read_bytes() for path in target.rglob('*') if path.is_file()}

    status, output = _run(setup)
    assert status != 0
    assert '管理令牌至少需要 32 个字符' in output
    assert _calls(setup) == []
    assert {path.relative_to(target): path.read_bytes() for path in target.rglob('*') if path.is_file()} == before


def test_fresh_install_checks_existing_owner_identity_before_preparing_env(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    target = setup['target']
    (target / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner_env = tmp_path / 'independent-auth/.env'
    owner_env.write_text('AUTH_SERVER_ISSUER=https://service.example.net\n'
                         'AUTH_SERVER_AUDIENCE=synthetic-audience\n')
    owner_env.chmod(0o600)
    before = owner_env.read_bytes()
    onto_env = target / 'onto-modeling/.env'
    onto_env.parent.mkdir(parents=True, exist_ok=True)
    onto_env.write_text('ONTO_WEB_AUTH_AUDIENCE=knowledge-scaffold\n')

    status, output = _run(setup)
    assert status != 0
    assert 'ONTO_WEB_AUTH_AUDIENCE 与独立 Auth 不一致' in output
    assert _calls(setup) == []
    assert owner_env.read_bytes() == before


@pytest.mark.parametrize('key', ['AUTH_SERVER_ISSUER', 'AUTH_SERVER_AUDIENCE'])
def test_fresh_install_replaces_existing_consumer_identity_with_owner(tmp_path, key):
    setup, _ = independent_setup(tmp_path, 'install')
    target = setup['target']
    (target / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner_env = tmp_path / 'independent-auth/.env'
    owner_value = ('https://auth.example.com' if key == 'AUTH_SERVER_ISSUER'
                   else 'synthetic-owner-value')
    owner_env.write_text(f'{key}={owner_value}\n')
    owner_env.chmod(0o600)
    consumer_env = target / 'onto-agent/backend/.env'
    with consumer_env.open('a') as stream:
        stream.write(f'{key}=synthetic-previous-value\n')

    status, output = _run(setup)
    assert status == 0, output
    assert _calls(setup).index('auth-install') < _calls(setup).index('consumer-install')
    assert f'{key}={owner_value}' in consumer_env.read_text()


def test_fresh_install_precheck_reads_exported_owner_identity(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    target = setup['target']
    (target / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner_env = tmp_path / 'independent-auth/.env'
    owner_env.write_text("export AUTH_SERVER_ISSUER='https://auth.example.com'\n"
                         'export AUTH_SERVER_AUDIENCE=synthetic\n')
    owner_env.chmod(0o600)
    onto_env = target / 'onto-modeling/.env'
    onto_env.parent.mkdir(parents=True, exist_ok=True)
    onto_env.write_text('ONTO_WEB_AUTH_ISSUER=https://auth.example.com\n'
                        'ONTO_WEB_AUTH_AUDIENCE=synthetic\n')

    status, output = _run(setup)
    assert status == 0, output
    assert _calls(setup).index('auth-install') < _calls(setup).index('consumer-install')


def test_fresh_install_checks_external_evaluation_auth_before_target_changes(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    (tmp_path / 'independent-auth/deploy/state/ownership.json').unlink()
    external_env = tmp_path / 'synthetic-evaluation.env'
    external_env.write_text('EVAL_AUTH_ISSUER=synthetic-mismatch\n')
    before = {path.relative_to(setup['target']): path.read_bytes()
              for path in setup['target'].rglob('*') if path.is_file()}

    status, output = _run(setup, EVAL_ENV_FILE=str(external_env))
    assert status != 0
    assert 'EVAL_AUTH_ISSUER 与独立 Auth 不一致' in output
    assert _calls(setup) == []
    assert not (tmp_path / 'independent-auth/.env').exists()
    assert {path.relative_to(setup['target']): path.read_bytes()
            for path in setup['target'].rglob('*') if path.is_file()} == before


def _consumer_first_setup(tmp_path, mode):
    setup, _ = independent_setup(tmp_path, mode)
    consumer = setup['target'] / 'onto-agent'
    state = consumer / 'deploy/state/auth-owner.json'
    state.write_text(json.dumps({
        'step': 'completed', 'source': 'independent-client',
        'dataIdentity': [None, None], 'authVolumeKeys': [],
        'consumerNetworks': {'default': 'onto-auth-network'},
        'statusDir': str(tmp_path / 'synthetic-status'),
    }))
    (consumer / 'deploy/manifest.json').write_text(json.dumps({'auth_deployment_mode': 'external'}))
    (tmp_path / 'independent-auth/deploy/state/ownership.json').unlink()
    record_path = tmp_path / 'auth-record.json'
    record = json.loads(record_path.read_text())
    record['consumerNetworks']['default'] = 'onto-auth-network'
    record_path.write_text(json.dumps(record))
    setup['env']['STUB_AUTH_NETWORK'] = 'onto-auth-network'
    return setup, state


def test_consumer_first_fresh_install_reuses_client_token(tmp_path):
    setup, state = _consumer_first_setup(tmp_path, 'install')
    status, output = _run(setup)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-install') < calls.index('consumer-install') < calls.index('onto-deploy')
    assert 'ownerDir' in json.loads(state.read_text())
    assert f'AUTH_SERVER_ADMIN_TOKEN={AUTH_ADMIN_TOKEN}' in (
        setup['target'] / 'onto-agent/backend/.env').read_text()
    assert AUTH_ADMIN_TOKEN not in output


def test_consumer_first_existing_install_runs_upgrade_without_reextracting(tmp_path):
    setup, state = _consumer_first_setup(tmp_path, 'upgrade')
    setup['mode'] = 'install'
    original_version = (setup['target'] / 'onto-agent/VERSION').read_text()
    status, output = _run(setup)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-install') < calls.index('auth-upgrade') < calls.index('consumer-upgrade')
    assert 'consumer-install' not in calls
    assert (setup['target'] / 'onto-agent/VERSION').read_text() == original_version
    assert 'ownerDir' in json.loads(state.read_text())


def test_consumer_first_upgrade_command_attaches_before_upgrade(tmp_path):
    setup, _ = _consumer_first_setup(tmp_path, 'upgrade')
    status, output = _run(setup)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-install') < calls.index('auth-upgrade') < calls.index('consumer-upgrade')


def test_consumer_first_token_conflict_stops_before_service_change(tmp_path):
    setup, state = _consumer_first_setup(tmp_path, 'upgrade')
    owner_env = setup['target'] / 'onto-auth/.env'
    owner_env.parent.mkdir()
    owner_env.write_text('AUTH_SERVER_ADMIN_TOKEN=synthetic-other-token-00000000000000000000\n')
    owner_env.chmod(0o600)
    before = state.read_bytes()
    status, output = _run(setup)
    assert status != 0
    assert 'credentials differ' in output
    assert _calls(setup) == []
    assert state.read_bytes() == before
    assert AUTH_ADMIN_TOKEN not in output


def test_invalid_consumer_first_record_cannot_be_treated_as_owner(tmp_path):
    setup, state = _consumer_first_setup(tmp_path, 'upgrade')
    record = json.loads(state.read_text())
    record['consumerNetworks']['default'] = 'other-network'
    state.write_text(json.dumps(record))
    status, output = _run(setup)
    assert status != 0
    assert '接入记录无效' in output
    assert _calls(setup) == []


def test_modeling_installed_first_then_joint_install_reuses_its_network(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    consumer_state = setup['target'] / 'onto-agent/deploy/state/auth-owner.json'
    consumer_state.unlink()
    (tmp_path / 'independent-auth/deploy/state/ownership.json').unlink()
    record_path = tmp_path / 'auth-record.json'
    record = json.loads(record_path.read_text())
    record['consumerNetworks']['default'] = 'onto-auth-network'
    record_path.write_text(json.dumps(record))
    onto = setup['target'] / 'onto-modeling'
    onto.mkdir(exist_ok=True)
    (onto / '.env').write_text('ONTO_MODELING_EXTERNAL_AUTH_NETWORK=onto-auth-network\n')
    (onto / '.dependencies.json').write_text(json.dumps({
        'network': 'onto-auth-network', 'phase': 'waiting-dependencies',
    }))
    setup['calls'].write_text('modeling-installed\n')
    status, output = _run(setup, STUB_ONTO_MODELING_DIR=str(onto),
                          STUB_AUTH_NETWORK='onto-auth-network')
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('modeling-installed') < calls.index('auth-install') < calls.index('consumer-install')
    assert calls.index('consumer-install') < calls.index('onto-deploy')
    assert 'ONTO_MODELING_EXTERNAL_AUTH_NETWORK=onto-auth-network' in (onto / '.env').read_text()


def test_upgrade_fails_when_consumer_network_cannot_be_inspected(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    status, output = _run(setup, STUB_CONSUMER_NETWORK_MISSING='1')
    assert status != 0
    assert 'Consumer 已启动但无法读取其容器网络' in output
    assert 'auth-upgrade' not in _calls(setup)
    assert 'consumer-upgrade' not in _calls(setup)


def test_first_install_fails_if_consumer_network_remains_unreadable_after_start(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    status, output = _run(setup, STUB_CONSUMER_NETWORK_MISSING='1')
    assert status != 0
    assert 'Consumer 已启动但无法读取其容器网络' in output
    assert 'consumer-install' in _calls(setup)
    assert 'hub-deploy' not in _calls(setup)


def test_fresh_install_attaches_an_existing_independent_auth_owner(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner = tmp_path / 'independent-auth'
    (owner / '.env').write_text(
        'AUTH_SERVER_ISSUER=https://auth.example.com\n'
        'AUTH_SERVER_AUDIENCE=synthetic\n'
        f'AUTH_SERVER_ADMIN_TOKEN={AUTH_ADMIN_TOKEN}\n'
        'AUTH_BOOTSTRAP_ADMIN_PASSWORD=SyntheticPassword123!\n'
    )
    (owner / '.env').chmod(0o600)
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    assert _calls(setup).index('auth-install') < _calls(setup).index('consumer-install')


def test_fresh_install_requires_explicit_previous_owner_for_attachment(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    old_owner = setup['target'] / 'independent-auth/deploy/state'
    old_owner.mkdir(parents=True)
    (old_owner / 'ownership.json').write_text('{"step":"completed"}')
    status, output = _run(setup, interactive=False, AUTH_OWNER_DIR='')
    assert status != 0
    assert 'Consumer 接入记录缺失' in output
    assert _calls(setup) == []


def test_fresh_install_attaches_explicit_previous_owner(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner = setup['target'] / 'independent-auth'
    (owner / 'deploy/state').mkdir(parents=True)
    record = json.loads((tmp_path / 'auth-record.json').read_text())
    record['ownerDir'] = str(owner)
    (owner / 'deploy/state/ownership.json').write_text(json.dumps(record))
    (owner / '.env').write_text(
        'AUTH_SERVER_ISSUER=https://auth.example.com\n'
        'AUTH_SERVER_AUDIENCE=synthetic\n'
        f'AUTH_SERVER_ADMIN_TOKEN={AUTH_ADMIN_TOKEN}\n'
        'AUTH_BOOTSTRAP_ADMIN_PASSWORD=SyntheticPassword123!\n'
    )
    (owner / '.env').chmod(0o600)
    status, output = _run(setup, interactive=False,
                          AUTH_OWNER_DIR=str(owner), STUB_AUTH_OWNER=str(owner))
    assert status == 0, output
    assert json.loads((setup['target'] / 'onto-agent/deploy/state/auth-owner.json').read_text())['ownerDir'] == str(owner)
    assert _calls(setup).index('auth-install') < _calls(setup).index('consumer-install')


def test_existing_independent_auth_needs_matching_attach_package(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner = tmp_path / 'independent-auth'
    state = owner / 'deploy/state/ownership.json'
    record = json.loads(state.read_text())
    record['oldImage'] = 'sha256:' + 'b' * 64
    state.write_text(json.dumps(record))
    (owner / '.env').write_text(
        'AUTH_SERVER_ISSUER=https://auth.example.com\n'
        'AUTH_SERVER_AUDIENCE=synthetic\n'
        f'AUTH_SERVER_ADMIN_TOKEN={AUTH_ADMIN_TOKEN}\n'
        'AUTH_BOOTSTRAP_ADMIN_PASSWORD=SyntheticPassword123!\n'
    )
    (owner / '.env').chmod(0o600)
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert '请先用原首装包接入 Consumer' in output
    assert 'auth-install' not in _calls(setup)
    assert 'consumer-install' not in _calls(setup)


def test_existing_auth_owner_uses_its_original_package_before_upgrade(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner = tmp_path / 'independent-auth'
    original = tmp_path / 'auth-stage/onto-auth'
    for relative in ('auth-release.json', 'deploy/auth-runtime.sh'):
        destination = owner / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original / relative, destination)
    (owner / '.env').write_text(
        'AUTH_SERVER_ISSUER=https://auth.example.com\n'
        'AUTH_SERVER_AUDIENCE=synthetic\n'
        f'AUTH_SERVER_ADMIN_TOKEN={AUTH_ADMIN_TOKEN}\n'
        'AUTH_BOOTSTRAP_ADMIN_PASSWORD=SyntheticPassword123!\n'
    )
    (owner / '.env').chmod(0o600)
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-install') < calls.index('auth-upgrade') < calls.index('consumer-install')


def test_fresh_install_preserves_existing_auth_identity_and_credentials(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner_env = tmp_path / 'independent-auth/.env'
    owner_env.write_text('AUTH_SERVER_ISSUER=https://auth.example.com\n'
                         'AUTH_SERVER_AUDIENCE=custom-audience\n'
                         'AUTH_SERVER_ADMIN_TOKEN=custom-private-token-value-at-least-32-characters\n'
                         'AUTH_BOOTSTRAP_ADMIN_PASSWORD=CustomPrivatePassword123!\n')
    owner_env.chmod(0o600)
    consumer_env = setup['target'] / 'onto-agent/backend/.env'
    consumer_env.write_text(consumer_env.read_text().replace(
        AUTH_ADMIN_TOKEN, 'custom-private-token-value-at-least-32-characters'))
    setup['env']['STUB_AUTH_ADMIN_TOKEN'] = 'custom-private-token-value-at-least-32-characters'
    before = owner_env.read_bytes()
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    assert owner_env.read_bytes() == before


def test_fresh_install_generates_missing_fields_without_overwriting_existing_values(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner_env = tmp_path / 'independent-auth/.env'
    owner_env.write_text('AUTH_SERVER_ISSUER=https://auth.example.com\n'
                         'AUTH_SERVER_AUDIENCE=\n')
    owner_env.chmod(0o600)
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    values = dict(line.split('=', 1) for line in owner_env.read_text().splitlines())
    assert values['AUTH_SERVER_ISSUER'] == 'https://auth.example.com'
    assert values['AUTH_SERVER_AUDIENCE'] == 'knowledge-scaffold'
    assert len(values['AUTH_SERVER_ADMIN_TOKEN']) >= 32
    assert len(values['AUTH_BOOTSTRAP_ADMIN_PASSWORD']) >= 8


def test_fresh_install_rejects_unsafe_auth_owner_env_permissions(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    owner_env = tmp_path / 'independent-auth/.env'
    owner_env.write_text('AUTH_SERVER_ISSUER=https://auth.example.com\n')
    owner_env.chmod(0o644)
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert '权限必须为 0600' in output
    assert 'consumer-install' not in _calls(setup)


def test_auth_package_is_required_before_any_change(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    args = [str(DEPLOY_ROOT / 'install-consumer-modeling.sh'), 'upgrade',
            '--consumer-package', str(setup['packages'][0]),
            '--onto-modeling-package', str(setup['packages'][2]),
            '--knowledge-hub-package', str(setup['hub_package']),
            '--evaluation-package', str(setup['evaluation_package'])]
    result = run_script(args, setup['env'])
    assert result.returncode != 0
    assert '必须指定 --auth-package' in result.stderr
    assert _calls(setup) == []


def test_upgrade_rejects_consumer_auth_mode_before_auth_change(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    consumer_env = setup['target'] / 'onto-agent/backend/.env'
    consumer_env.write_text(consumer_env.read_text().replace('AUTH_DEPLOYMENT_MODE=external',
                                                             'AUTH_DEPLOYMENT_MODE=internal'))
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert 'Consumer 未配置 external Auth 模式' in output
    assert 'auth-upgrade' not in _calls(setup)
    assert 'consumer-upgrade' not in _calls(setup)


def test_upgrade_rejects_consumer_admin_token_mismatch_before_auth_change(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    consumer_env = setup['target'] / 'onto-agent/backend/.env'
    consumer_env.write_text(consumer_env.read_text().replace(AUTH_ADMIN_TOKEN, 'synthetic-wrong-token'))
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert 'Consumer Auth 管理令牌与独立 owner 不一致' in output
    assert 'auth-upgrade' not in _calls(setup)
    assert 'consumer-upgrade' not in _calls(setup)


def test_upgrade_rejects_auth_account_volume_mismatch(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    status, output = _run(setup, interactive=False, STUB_AUTH_VOLUME='unrelated-volume')
    assert status != 0
    assert '账号卷身份校验失败' in output
    assert 'auth-upgrade' not in _calls(setup)
    assert 'consumer-upgrade' not in _calls(setup)


def test_upgrade_rejects_mismatched_onto_identity_before_consumer_change(tmp_path):
    setup, owner_record = independent_setup(tmp_path, 'upgrade')
    onto = setup['target'] / 'onto-modeling'
    onto.mkdir(exist_ok=True)
    (onto / '.env').write_text('ONTO_WEB_AUTH_ISSUER=https://wrong.example.com\n')
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert '与独立 Auth 不一致' in output
    assert 'consumer-upgrade' not in _calls(setup)
    assert 'auth-stop' not in _calls(setup)
    assert (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').read_text() == owner_record


def test_install_rejects_preinstalled_modeling_on_another_auth_network(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    onto = setup['target'] / 'onto-modeling'
    onto.mkdir(exist_ok=True)
    (onto / '.env').write_text('ONTO_MODELING_EXTERNAL_AUTH_NETWORK=onto-auth-network\n')
    status, output = _run(setup, interactive=False, AUTH_PROJECT='independent-auth')
    assert status != 0
    assert '网络与独立 Auth 项目不一致' in output
    assert _calls(setup) == []


def test_upgrade_rejects_mismatched_onto_admin_token_before_auth_change(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    onto = setup['target'] / 'onto-modeling'
    onto.mkdir(exist_ok=True)
    (onto / '.env').write_text('ONTO_WEB_AUTH_ADMIN_TOKEN=synthetic-wrong-token\n')
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert 'Onto ONTO_WEB_AUTH_ADMIN_TOKEN 与独立 Auth 不一致' in output
    assert 'auth-upgrade' not in _calls(setup)
    assert 'consumer-upgrade' not in _calls(setup)


def test_install_rejects_mismatched_onto_identity_before_auth_upgrade(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    onto = setup['target'] / 'onto-modeling'
    onto.mkdir(exist_ok=True)
    (onto / '.env').write_text('ONTO_WEB_AUTH_ISSUER=https://wrong.example.com\n')
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert '与独立 Auth 不一致' in output
    assert 'auth-upgrade' not in _calls(setup)


def test_upgrade_uses_auth_package_before_consumer(tmp_path):
    setup, owner_record = independent_setup(tmp_path, 'upgrade')
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('consumer-upgrade') < calls.index('hub-deploy') < calls.index('onto-deploy')
    assert calls[-1] == 'evaluation-compose'
    assert calls.index('auth-upgrade') < calls.index('consumer-upgrade')
    assert 'auth-stop' not in calls
    assert (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').read_text() == owner_record


def test_upgrade_rejects_owner_record_overlaid_from_consumer_stage(tmp_path):
    setup, owner_record = independent_setup(tmp_path, 'upgrade')
    package = setup['packages'][0]
    release = package.parent / (package.name + '.stage') / 'onto-agent'
    upgrade = release / 'deploy/upgrade.sh'
    original = upgrade.read_text()
    upgrade.write_text(original.replace('exit "${STUB_CONSUMER_UPGRADE_RC:-0}"', '''
if [ "${STUB_OVERLAY_PENDING_OWNER:-0}" = 1 ]; then
    mkdir -p "$(dirname "$0")/state"
    printf '%s\\n' '{"step":"completed","source":"independent-client","dataIdentity":[null,null],"authVolumeKeys":[],"consumerNetworks":{"default":"onto-agent_default"}}' > "$(dirname "$0")/state/auth-owner.json"
    cp "$(dirname "$0")/state/auth-owner.json" "$1/deploy/state/auth-owner.json"
fi
exit "${STUB_CONSUMER_UPGRADE_RC:-0}"
'''))
    _repack(package)
    status, output = _run(setup, STUB_OVERLAY_PENDING_OWNER='1')
    assert status != 0
    assert 'Consumer 升级更改了独立 Auth 接入记录' in output
    assert (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').read_text() != owner_record
    assert 'consumer-upgrade' in _calls(setup)
    assert 'onto-deploy' not in _calls(setup)


def test_upgrade_preserves_previous_independent_auth_owner(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    owner = setup['target'] / 'independent-auth'
    (owner / 'deploy/state').mkdir(parents=True)
    state = setup['target'] / 'onto-agent/deploy/state/auth-owner.json'
    record = json.loads(state.read_text())
    record.update(ownerDir=str(owner), targetProject='independent-auth')
    state.write_text(json.dumps(record))
    (owner / 'deploy/state/ownership.json').write_text(json.dumps(record))
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    assert json.loads(state.read_text()) == record
    assert (owner / 'deploy/state/ownership.json').is_file()
    assert not (setup['target'] / 'onto-auth').exists()
    assert _calls(setup).index('auth-upgrade') < _calls(setup).index('consumer-upgrade')


def test_upgrade_rejects_missing_client_record_when_previous_owner_exists(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    state = setup['target'] / 'onto-agent/deploy/state/auth-owner.json'
    state.unlink()
    old_owner = setup['target'] / 'independent-auth/deploy/state'
    old_owner.mkdir(parents=True)
    (old_owner / 'ownership.json').write_text('{"step":"completed"}')
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert 'Consumer 接入记录缺失' in output
    assert _calls(setup) == []
    assert not (setup['target'] / 'onto-auth').exists()


def test_legacy_upgrade_uses_auth_package_before_consumer(tmp_path):
    setup, _ = independent_setup(tmp_path, 'legacy')
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-upgrade') < calls.index('consumer-upgrade')


def test_legacy_upgrade_migrates_merged_auth_before_package_upgrade(tmp_path):
    setup, _ = independent_setup(tmp_path, 'legacy')
    state = setup['target'] / 'onto-agent/deploy/state/auth-owner.json'
    state.unlink()
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-migrate') < calls.index('auth-upgrade') < calls.index('consumer-upgrade')
    assert json.loads(state.read_text())['step'] == 'completed'
    backup = setup['target'] / 'onto-agent/deploy/backups/auth-migration-tools'
    assert (setup['target'] / 'onto-agent/deploy/auth_external.sh').is_file()


def test_legacy_auth_migration_failure_blocks_all_package_upgrades(tmp_path):
    setup, _ = independent_setup(tmp_path, 'legacy')
    (setup['target'] / 'onto-agent/deploy/state/auth-owner.json').unlink()
    status, output = _run(setup, interactive=False, STUB_AUTH_MIGRATE_RC='1')
    assert status != 0
    assert '旧 Auth 所有权迁移失败' in output
    calls = _calls(setup)
    assert 'auth-migrate' in calls
    assert 'auth-upgrade' not in calls
    assert 'consumer-upgrade' not in calls


def test_legacy_auth_migration_resumes_recorded_owner(tmp_path):
    setup, _ = independent_setup(tmp_path, 'legacy')
    state_path = setup['target'] / 'onto-agent/deploy/state/auth-owner.json'
    state = json.loads(state_path.read_text())
    state.update(step='backed-up', targetProject='recorded-auth')
    state_path.write_text(json.dumps(state))
    status, output = _run(setup, interactive=False)
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-migrate-resume') < calls.index('auth-upgrade')
    assert json.loads(state_path.read_text())['targetProject'] == 'recorded-auth'
    assert (setup['target'] / 'onto-agent/deploy/auth_external.sh').is_file()


def test_install_starts_stopped_independent_auth_before_consumer(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    status, output = _run(setup, interactive=False, STUB_AUTH_STOPPED='1')
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-start') < calls.index('consumer-install')
    assert calls.count('auth-start') == 1


def test_upgrade_starts_stopped_independent_auth_before_consumer(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    status, output = _run(setup, interactive=False, STUB_AUTH_STOPPED='1')
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('auth-start') < calls.index('consumer-upgrade')
    assert calls.count('auth-start') == 1
    assert calls.index('auth-upgrade') < calls.index('consumer-upgrade')


def test_missing_auth_owner_container_does_not_install_services(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    status, output = _run(setup, interactive=False, STUB_AUTH_MISSING='1')
    assert status != 0
    assert '独立 Auth 容器不存在' in output
    assert 'consumer-upgrade' not in _calls(setup)
    assert 'auth-start' not in _calls(setup)


def test_auth_start_failure_blocks_consumer_install(tmp_path):
    setup, _ = independent_setup(tmp_path, 'install')
    status, output = _run(setup, interactive=False, STUB_AUTH_STOPPED='1', STUB_AUTH_START_FAIL='1')
    assert status != 0
    assert '独立 Auth 容器启动失败' in output
    assert 'consumer-install' not in _calls(setup)


def test_auth_package_upgrade_failure_blocks_consumer_upgrade(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    status, output = _run(setup, interactive=False, STUB_AUTH_UPGRADE_RC='1')
    assert status != 0
    assert '独立 Auth 升级失败' in output
    assert 'auth-upgrade' in _calls(setup)
    assert 'consumer-upgrade' not in _calls(setup)


def test_auth_same_image_skips_upgrade(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    status, output = _run(setup, interactive=False, STUB_AUTH_CURRENT_IMAGE=AUTH_IMAGE)
    assert status == 0, output
    assert 'auth-upgrade' not in _calls(setup)
    assert 'consumer-upgrade' in _calls(setup)


def test_tampered_auth_package_blocks_all_service_changes(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    package = setup['auth_package']
    stage = tmp_path / 'auth-stage/onto-auth'
    (stage / 'images/auth-server.tar').write_text('changed after manifest')
    with tarfile.open(package, 'w:gz') as archive:  # NOSONAR(S5042): synthetic test archive
        archive.add(stage, arcname=stage.name)
    status, output = _run(setup, interactive=False)
    assert status != 0
    assert '发布包哈希或元数据校验失败' in output
    assert _calls(setup) == []


def test_legacy_auth_package_is_rejected_before_owner_check(tmp_path):
    setup, _ = independent_setup(tmp_path, 'upgrade')
    package = setup['packages'][0]
    stage = package.parent / (package.name + '.stage') / 'onto-agent'
    (stage / 'deploy/manifest.json').write_text(json.dumps({'auth_deployment_mode': 'internal'}))
    _repack(package)
    args = [str(DEPLOY_ROOT / 'install-consumer-modeling.sh'), 'upgrade',
            '--consumer-package', str(package), '--auth-package', str(setup['auth_package']),
            '--onto-modeling-package', str(setup['packages'][2]),
            '--knowledge-hub-package', str(setup['hub_package']),
            '--evaluation-package', str(setup['evaluation_package'])]
    result = run_script(args, setup['env'])
    assert result.returncode != 0
    assert 'external Consumer' in result.stderr
    assert _calls(setup) == []


def test_onto_deploy_checks_auth_before_creating_runtime_configuration(tmp_path):
    release = tmp_path / 'onto-modeling'
    release.mkdir()
    shutil.copy2(REPO_ROOT / 'modeling/onto-modeling/deploy/deploy.sh', release / 'deploy.sh')
    _write_executable(release / 'preflight.sh', 'exit 0')
    (release / '.env.example').write_text(
        'ONTO_MODELING_EXTERNAL_AUTH_NETWORK=synthetic-network\n'
        'ONTO_MODELING_AUTH_URL=http://auth-server:5056\n'
        'ONTO_WEB_AUTH_ISSUER=https://auth.example.com\n'
        'ONTO_WEB_AUTH_AUDIENCE=synthetic\n')
    (release / 'images.env').write_text('ONTO_WEB_IMAGE=onto-modeling:synthetic\n')
    fake_bin = tmp_path / 'bin'
    _write_executable(fake_bin / 'docker', '''
if [ "$1 $2 $3" = 'container inspect onto-modeling-auth-server' ]; then exit 1; fi
if [ "$1 $2" = 'container inspect' ]; then exit 1; fi
if [ "$1 $2" = 'volume inspect' ]; then exit 1; fi
if [ "$1 $2" = 'network inspect' ] && [ "$4" = '--format' ]; then echo true; exit 0; fi
if [ "$1" = run ]; then exit 1; fi
exit 0
''')
    bash = shutil.which('bash')
    assert bash is not None
    result = subprocess.run([bash, str(release / 'deploy.sh')],  # NOSONAR(S4721): fixed synthetic test script
                            env={**os.environ, 'PATH': f"{fake_bin}:{os.environ['PATH']}"},
                            text=True, capture_output=True, check=False, shell=False)
    assert result.returncode != 0
    assert 'Auth 或 Consumer 依赖配置无效' in result.stderr
    assert not (release / '.env').exists()
    assert not (release / 'docker-compose.external-auth.yml').exists()


def test_onto_deploy_fills_missing_auth_defaults_before_compose(tmp_path):
    release = tmp_path / 'onto-modeling'
    release.mkdir()
    shutil.copy2(REPO_ROOT / 'modeling/onto-modeling/deploy/deploy.sh', release / 'deploy.sh')
    _write_executable(release / 'preflight.sh', 'exit 0')
    (release / '.env').write_text('ONTO_MODELING_AUTH_URL=\nONTO_WEB_AUTH_ISSUER=\n')
    (release / 'images.env').write_text('ONTO_WEB_IMAGE=onto-modeling:synthetic\n')
    (release / 'dependency_probe.py').write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv
data = {name: args[args.index(name) + 1] for name in
        ('--network', '--auth-url', '--issuer', '--audience')}
Path(args[args.index('--state-file') + 1]).write_text(
    json.dumps({'phase': 'waiting-dependencies', 'probe': data}))
''')
    fake_bin = tmp_path / 'bin'
    _write_executable(fake_bin / 'docker', '''
if [ "$1 $2" = 'container inspect' ] || [ "$1 $2" = 'volume inspect' ]; then exit 1; fi
if [ "$1 $2" = 'network inspect' ]; then
    if [ "${4:-}" = '--format' ]; then echo true; exit 0; fi
    [ -f "$DOCKER_TEST_NETWORK_MARKER" ]; exit $?
fi
if [ "$1 $2" = 'network create' ]; then touch "$DOCKER_TEST_NETWORK_MARKER"; exit 0; fi
exit 0
''')
    marker = tmp_path / 'network-created'
    bash = shutil.which('bash')
    assert bash is not None
    result = subprocess.run([bash, str(release / 'deploy.sh')],  # NOSONAR(S4721): fixed synthetic test script
                            env={**os.environ, 'PATH': f"{fake_bin}:{os.environ['PATH']}",
                                 'DOCKER_TEST_NETWORK_MARKER': str(marker)},
                            text=True, capture_output=True, check=False, shell=False)
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    values = dict(line.split('=', 1) for line in (release / '.env').read_text().splitlines()
                  if '=' in line and not line.startswith('#'))
    expected = {'ONTO_MODELING_EXTERNAL_AUTH_NETWORK': 'onto-auth-network',
                'ONTO_WEB_AUTH_AUDIENCE': 'knowledge-scaffold'}
    assert {key: values[key] for key in expected} == expected
    assert values['ONTO_MODELING_AUTH_URL'] == values['ONTO_WEB_AUTH_ISSUER']
    assert json.loads((release / '.dependencies.json').read_text())['probe'] == {
        '--network': expected['ONTO_MODELING_EXTERNAL_AUTH_NETWORK'],
        '--auth-url': values['ONTO_MODELING_AUTH_URL'],
        '--issuer': values['ONTO_WEB_AUTH_ISSUER'],
        '--audience': expected['ONTO_WEB_AUTH_AUDIENCE']}
