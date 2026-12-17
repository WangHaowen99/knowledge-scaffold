"""Required service packages; synthetic release archives and local commands only."""
import os
import shutil
import tarfile

import pytest

from test_knowledge_hub_deploy import _run as run_script, _write_executable
from test_independent_auth_install import _auth_package, _run as run_with_auth, independent_setup
from test_separated_evaluation_deploy import _prepare
from test_workbench_deploy import DEPLOY_ROOT, _calls, _drive_tty


REQUIRED = ('--consumer-package', '--auth-package', '--onto-modeling-package',
            '--knowledge-hub-package', '--evaluation-package')
EVAL_FILES = ('deploy/deploy.sh', 'deploy/docker-compose.eval-service.yml', 'evaluation-image.tar', 'IMAGE')


@pytest.mark.parametrize('mode', ['install', 'upgrade', 'legacy'])
@pytest.mark.parametrize('missing', REQUIRED)
def test_missing_required_package_fails_before_any_service_change(tmp_path, mode, missing):
    setup = _prepare(tmp_path, mode)
    auth_package = _auth_package(tmp_path)
    args = [str(DEPLOY_ROOT / 'install-consumer-modeling.sh')]
    if mode == 'upgrade':
        args.append('upgrade')
    elif mode == 'legacy':
        args.extend(['--upgrade-from', str(setup['legacy'])])
    packages = (setup['packages'][0], auth_package, setup['packages'][2],
                setup['hub_package'], setup['evaluation_package'])
    for option, package in zip(REQUIRED, packages):
        if option != missing:
            args.extend([option, str(package)])
    result = run_script(args, setup['env'])
    assert result.returncode != 0
    assert missing in result.stderr
    assert _calls(setup) == []


@pytest.mark.parametrize('mode', ['install', 'upgrade', 'legacy'])
@pytest.mark.parametrize('missing', ['Consumer', 'Auth', 'Onto Modeling', 'Hub', 'evaluation'])
def test_interactive_deployment_rejects_empty_required_package(tmp_path, mode, missing):
    setup = _prepare(tmp_path, mode)
    auth_package = _auth_package(tmp_path)
    if mode == 'legacy':
        script = DEPLOY_ROOT / 'upgrade-consumer-modeling-legacy-interactive.sh'
        answers = [('旧合并部署根目录', str(setup['legacy'])),
                   ('请输入新版 Consumer 发布包路径', str(setup['packages'][0])),
                   ('请输入独立 Auth 发布包路径', str(auth_package)),
                   ('请输入 Onto Modeling 发布包路径', str(setup['packages'][2])),
                   ('请输入 Knowledge Hub 发布包路径', str(setup['hub_package'])),
                   ('请输入评测发布包路径', str(setup['evaluation_package']))]
    elif mode == 'upgrade':
        script = DEPLOY_ROOT / 'install-consumer-modeling-interactive.sh'
        answers = [('请选择模式', '2'),
                   ('请输入已分离部署的安装根目录', str(setup['root'])),
                   ('请输入 Consumer 发布包路径', str(setup['packages'][0])),
                   ('请输入独立 Auth 发布包路径', str(auth_package)),
                   ('请输入 Onto Modeling 发布包路径', str(setup['packages'][2])),
                   ('请输入知识包 Hub 发布包路径', str(setup['hub_package'])),
                   ('请输入独立评测服务发布包', str(setup['evaluation_package']))]
    else:
        script = DEPLOY_ROOT / 'install-consumer-modeling-interactive.sh'
        answers = [('请选择模式', '1'), ('安装根目录（', '2'),
                   ('请输入自定义安装根目录', str(setup['target'])), ('端口配置', '1'),
                   ('请输入 Consumer 发布包路径', str(setup['packages'][0])),
                   ('请输入独立 Auth 发布包路径', str(auth_package)),
                   ('请输入 Onto Modeling 发布包路径', str(setup['packages'][2])),
                   ('请输入知识包 Hub 发布包路径', str(setup['hub_package'])),
                   ('请输入独立评测服务发布包', str(setup['evaluation_package']))]
    prompt = '评测' if missing == 'evaluation' else missing
    answers = [(label, '' if prompt in label else value) for label, value in answers]
    status, output = _drive_tty(script, answers, setup['env'])
    assert status != 0, output
    assert _calls(setup) == []


def _run_five_packages(setup, *, interactive, **overrides):
    if not interactive:
        return run_with_auth(setup, interactive=False, **overrides)
    mode = setup['mode']
    if mode == 'legacy':
        script = DEPLOY_ROOT / 'upgrade-consumer-modeling-legacy-interactive.sh'
        answers = [('旧合并部署根目录', str(setup['legacy'])),
                   ('请输入新版 Consumer 发布包路径', str(setup['packages'][0])),
                   ('请输入独立 Auth 发布包路径', str(setup['auth_package'])),
                   ('请输入 Onto Modeling 发布包路径', str(setup['packages'][2])),
                   ('请输入 Knowledge Hub 发布包路径', str(setup['hub_package'])),
                   ('请输入评测发布包路径', str(setup['evaluation_package'])),
                   ('请输入 Onto Modeling 宿主端口', '5110')]
    else:
        script = DEPLOY_ROOT / 'install-consumer-modeling-interactive.sh'
        answers = [('请选择模式', '1' if mode == 'install' else '2')]
        if mode == 'install':
            answers += [('安装根目录（', '2'),
                        ('请输入自定义安装根目录', str(setup['target'])),
                        ('端口配置', '1')]
        else:
            answers.append(('请输入已分离部署的安装根目录', str(setup['root'])))
        answers += [('请输入 Consumer 发布包路径', str(setup['packages'][0])),
                    ('请输入独立 Auth 发布包路径', str(setup['auth_package'])),
                    ('请输入 Onto Modeling 发布包路径', str(setup['packages'][2])),
                    ('请输入知识包 Hub 发布包路径', str(setup['hub_package'])),
                    ('请输入独立评测服务发布包', str(setup['evaluation_package']))]
    answers.append(('确认开始执行？[y/N]', 'y'))
    env = {**setup['env'], **overrides}
    if mode == 'install':
        env['AUTH_OWNER_DIR'] = setup['env']['STUB_AUTH_OWNER']
    elif mode == 'legacy':
        env.pop('INSTALL_ROOT', None)
    return _drive_tty(script, answers, env)


@pytest.mark.parametrize('mode', ['install', 'upgrade', 'legacy'])
@pytest.mark.parametrize('answer', ['', 'n', 'no'])
def test_interactive_confirmation_can_cancel_without_changes(tmp_path, mode, answer):
    setup, _ = independent_setup(tmp_path, mode)
    if mode == 'legacy':
        custom_install_root = tmp_path / 'synthetic-install-root'
        setup['env']['INSTALL_ROOT'] = str(custom_install_root)
        legacy_env = setup['legacy'] / '.env'
        legacy_env.write_text("export BACKEND_PORT='5101'\nFRONTEND_PORT=8801\nMCP_SERVER_PORT=7401\n")
        script = DEPLOY_ROOT / 'upgrade-consumer-modeling-legacy-interactive.sh'
        answers = [('旧合并部署根目录', str(setup['legacy'])),
                   ('请输入新版 Consumer 发布包路径', str(setup['packages'][0])),
                   ('请输入独立 Auth 发布包路径', str(setup['auth_package'])),
                   ('请输入 Onto Modeling 发布包路径', str(setup['packages'][2])),
                   ('请输入 Knowledge Hub 发布包路径', str(setup['hub_package'])),
                   ('请输入评测发布包路径', str(setup['evaluation_package'])),
                   ('请输入 Onto Modeling 宿主端口', '5110')]
    else:
        script = DEPLOY_ROOT / 'install-consumer-modeling-interactive.sh'
        answers = [('请选择模式', '1' if mode == 'install' else '2')]
        if mode == 'install':
            answers += [('安装根目录（', '2'), ('请输入自定义安装根目录', str(setup['target'])),
                        ('端口配置', '1')]
        else:
            answers.append(('请输入已分离部署的安装根目录', str(setup['root'])))
            legacy_env = setup['root'] / 'onto-agent/.env'
            legacy_env.write_text("export BACKEND_PORT='5101'\nFRONTEND_PORT=8801\nMCP_SERVER_PORT=7401\n")
        answers += [('请输入 Consumer 发布包路径', str(setup['packages'][0])),
                    ('请输入独立 Auth 发布包路径', str(setup['auth_package'])),
                    ('请输入 Onto Modeling 发布包路径', str(setup['packages'][2])),
                    ('请输入知识包 Hub 发布包路径', str(setup['hub_package'])),
                    ('请输入独立评测服务发布包', str(setup['evaluation_package']))]
    answers.append(('确认开始执行？[y/N]', answer))
    before = {path: path.read_bytes() for path in setup['target'].rglob('*') if path.is_file()}
    status, output = _drive_tty(script, answers, setup['env'])
    assert status == 0, output
    assert '已取消' in output
    assert str(setup['legacy'] if mode == 'legacy' else setup['target']) in output
    if mode == 'legacy':
        assert f'其他组件目标目录：{custom_install_root}' in output
        assert not custom_install_root.exists()
    if mode in ('legacy', 'upgrade'):
        assert 'Backend=5101，MCP=7401，Frontend=8801' in output
    assert 'Consumer 端口' in output or 'Consumer Backend=' in output
    assert 'Onto Modeling' in output
    assert str(setup['auth_package']) in output
    assert str(setup['evaluation_package']) in output
    assert _calls(setup) == []
    assert {path: path.read_bytes() for path in setup['target'].rglob('*') if path.is_file()} == before


@pytest.mark.parametrize('interactive', [True, False], ids=['interactive', 'noninteractive'])
@pytest.mark.parametrize('mode', ['install', 'upgrade', 'legacy'])
def test_all_five_packages_are_deployed_without_touching_workbench(tmp_path, mode, interactive):
    setup, _ = independent_setup(tmp_path, mode)
    workbench_env = setup['target'] / 'modeling/.env'
    before = workbench_env.read_bytes() if workbench_env.is_file() else None
    status, output = _run_five_packages(setup, interactive=interactive)
    assert status == 0, output
    calls = _calls(setup)
    consumer = 'consumer-install' if mode == 'install' else 'consumer-upgrade'
    assert calls.index(consumer) < calls.index('hub-deploy') < calls.index('onto-deploy')
    assert calls[-1] == 'evaluation-compose'
    assert 'modeling-install' not in calls
    assert (setup['target'] / 'knowledge-hub/deploy.sh').is_file()
    assert (setup['target'] / 'onto-modeling/deploy.sh').is_file()
    assert (setup['target'] / 'eval-service/deploy/deploy.sh').is_file()
    assert (workbench_env.read_bytes() if workbench_env.is_file() else None) == before
    stopped = tmp_path / 'calls.txt.stopped'
    if stopped.exists():
        assert 'mw-modeling' not in stopped.read_text()
    if mode != 'install':
        # 独立 Consumer 发布包的 upgrade.sh 只接受安装目录，多传参数会被拒绝
        arguments = tmp_path / 'calls.txt.consumer-upgrade-args'
        assert arguments.read_text().splitlines() == [setup['env']['STUB_CONSUMER_DIR']]


@pytest.mark.parametrize('interactive', [True, False], ids=['interactive', 'noninteractive'])
@pytest.mark.parametrize('mode', ['upgrade', 'legacy'])
def test_consumer_upgrade_warning_still_deploys_remaining_services(tmp_path, mode, interactive):
    """Consumer upgrade.sh 返回 10 表示升级完成但验收有 WARN，Hub、Onto Modeling 和评测仍要部署。"""
    setup, _ = independent_setup(tmp_path, mode)
    status, output = _run_five_packages(setup, interactive=interactive, STUB_CONSUMER_UPGRADE_RC='10')
    assert status == 0, output
    calls = _calls(setup)
    assert calls.index('consumer-upgrade') < calls.index('hub-deploy') < calls.index('onto-deploy')
    assert calls[-1] == 'evaluation-compose'


def test_modeling_package_option_is_rejected_before_any_change(tmp_path):
    setup = _prepare(tmp_path, 'install')
    args = [str(DEPLOY_ROOT / 'install-consumer-modeling.sh'),
            '--consumer-package', str(setup['packages'][0]),
            '--modeling-package', str(setup['packages'][1]),
            '--onto-modeling-package', str(setup['packages'][2]),
            '--knowledge-hub-package', str(setup['hub_package']),
            '--evaluation-package', str(setup['evaluation_package'])]
    result = run_script(args, setup['env'])
    assert result.returncode != 0
    assert '未知参数：--modeling-package' in result.stderr
    assert _calls(setup) == []


def _stub_package_build(script, top, package, files):
    """Sub-build stub: packs synthetic files under top/ into <script dir>/dist/<package>."""
    _write_executable(script, f'''dist="$(cd "$(dirname "$0")" && pwd)/dist"
stage="$(mktemp -d)"
for name in {' '.join(files)}; do
    mkdir -p "$(dirname "$stage/{top}/$name")"
    printf synthetic > "$stage/{top}/$name"
done
mkdir -p "$dist"
tar -C "$stage" -czf "$dist/{package}" {top}''')


def test_independent_build_refuses_legacy_consumer_before_staging(tmp_path):
    script = tmp_path / 'deploy/build.sh'
    script.parent.mkdir()
    shutil.copy2(DEPLOY_ROOT / 'build.sh', script)
    result = run_script([str(script), 'v-test', 'amd'], dict(os.environ))
    assert result.returncode != 0 and 'dual-read consumer' in result.stderr
    assert not (tmp_path / 'dist').exists()


def test_full_build_keeps_standalone_packages_of_the_four_required_services(tmp_path):
    repo = tmp_path / 'repo'
    for relative in ('deploy/build.sh', 'deploy/deploy.sh', 'eval-service/build.sh',
                     'eval-service/deploy/deploy.sh', 'eval-service/deploy/docker-compose.eval-service.yml'):
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(DEPLOY_ROOT.parent / relative, repo / relative)
    for name in ('README.md', '.env.example'):
        (repo / 'eval-service' / name).write_text('# Synthetic build fixture\n')
    marker = repo / 'consumer/backend/agent/tools/business_data/mapping_binding.py'
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    _stub_package_build(repo / 'consumer/build.sh', 'onto-agent', 'onto-agent-$1-linux-amd64.tar.gz',
                        ('deploy/deploy.sh', 'images/onto-agent-backend-$1.tar'))
    # The full build must not call the Workbench build.
    _write_executable(repo / 'modeling/build.sh', 'exit 1')
    _stub_package_build(repo / 'modeling/onto-modeling/build.sh', 'onto-modeling',
                        'onto-modeling-$1-linux-amd64.tar.gz', ('deploy.sh',))
    _stub_package_build(repo / 'knowledge-hub/build.sh', 'knowledge-hub', 'knowledge-hub-$1-linux-amd64.tar.gz',
                        ('deploy.sh', 'images/knowledge-hub-$1.tar'))
    for script in ('consumer/deploy/stub.sh', 'modeling/onto-modeling/deploy/stub.sh',
                   'knowledge-hub/deploy/deploy.sh'):
        _write_executable(repo / script, 'exit 0')
    # Empty image substitute; no Docker daemon or image build is used.
    _write_executable(tmp_path / 'bin/docker', 'if [ "$1" = save ]; then printf synthetic > "$3"; fi')
    (tmp_path / 'tmp').mkdir()
    env = {key: value for key, value in os.environ.items() if key != 'RELEASE_BUNDLE_DIR'}
    env.update(PATH=f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}", TMPDIR=str(tmp_path / 'tmp'))

    # The second run rebuilds the same version over the packages left by the first.
    for _ in range(2):
        result = run_script([str(repo / 'deploy/build.sh'), 'v-test', 'amd'], env)
        assert result.returncode == 0, result.stdout + result.stderr

    for package in ('consumer/dist/onto-agent', 'modeling/onto-modeling/dist/onto-modeling',
                    'knowledge-hub/dist/knowledge-hub', 'eval-service/dist/evaluation'):
        assert (repo / f'{package}-v-test-linux-amd64.tar.gz').is_file(), package
    evaluation = repo / 'eval-service/dist/evaluation-v-test-linux-amd64.tar.gz'
    with tarfile.open(evaluation) as archive:  # NOSONAR(S5042): synthetic stub archive, names only
        names = set(archive.getnames())
    assert all(name.split('/')[0] == 'eval-service' for name in names)
    assert {f'eval-service/{relative}' for relative in EVAL_FILES} <= names
    with tarfile.open(repo / 'dist/onto-agent-v-test-linux-amd64.tar.gz') as archive:  # NOSONAR(S5042)
        bundled = set(archive.getnames())
        manifest = archive.extractfile('onto-agent/deploy/manifest.json').read().decode()
    assert {f'onto-agent/eval-service/{relative}' for relative in EVAL_FILES} <= bundled
    assert '"modeling_image"' not in manifest and '"modeling_agent_image"' not in manifest
    assert '"onto_modeling_auth_server_image"' not in manifest
    assert not (repo / 'eval-service/dist/release-v-test-amd64').exists()
