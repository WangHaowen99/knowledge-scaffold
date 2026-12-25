"""Synthetic command-level checks for WorkSwarm's default OJW startup.

The real deployment script runs with local shell substitutes for Docker and Git.
No container, model endpoint, repository or deployment credential is accessed.
"""

from __future__ import annotations

import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys

import pytest

COMPOSE_ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_COMMIT = "1" * 40


def bash_executable() -> str:
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            candidate = Path(git).resolve().parents[1] / "bin" / "bash.exe"
            if candidate.is_file():
                return str(candidate)
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is required for deployment script checks")
    return bash


SHELL_SUBSTITUTES = r"""
docker() {
  printf '%s\t' "$@" >>"$TEST_TRACE"
  printf '\n' >>"$TEST_TRACE"
  if [ "$1" = ps ] && [ "${TEST_OLD_BACKEND:-0}" = 1 ]; then
    if [ "$4" = label=com.docker.compose.project=synthetic-startup ]; then
      printf '%s\n' "synthetic-${6##*=}"
    fi
    return 0
  fi
  if [ "$1" = image ] && [ "$2" = inspect ]; then
    if [ "$TEST_MISSING_ADAPTER" = 1 ] && [ "$3" = kb-suite/ojw-knora-adapter:dev ] && [ ! -f "$TEST_BUILT" ]; then
      return 1
    fi
    case "$3" in
      kb-suite/deepanalyze-java:*|kb-suite/loop-forest:*) return 1 ;;
      kb-suite/ojw-knora:*|kb-suite/ojw-knora-adapter:*)
        if [ "$TEST_MISSING_OJW" = 1 ] && [ ! -f "$TEST_BUILT" ]; then return 1; fi ;;
    esac
    return 0
  fi
  if [ "$1" = build ]; then
    if [ "$TEST_FAIL_BUILD" = 1 ]; then return 1; fi
    touch "$TEST_BUILT"
    return 0
  fi
  if [ "$1" = inspect ]; then
    if [ "$TEST_UNHEALTHY_OJW" = 1 ] && [ "${@: -1}" = synthetic-startup-ojw-knora-1 ]; then
      printf 'unhealthy\n'
      return 0
    fi
    printf 'healthy\n'
    return 0
  fi
  if [ "$1" = compose ]; then
    if [ "$TEST_FAIL_AUTH" = 1 ]; then
      case " $* " in *" exec -T ojw-adapter python "*) return 1 ;; esac
    fi
    case " $* " in
      *" exec -T swarm python - --wait-ready "*)
        if [ "${TEST_FAIL_READY:-0}" = 1 ]; then return 1; fi ;;
      *" up -d ojw-knora "*)
        if [ "$TEST_FAIL_OJW" = 1 ]; then return 1; fi ;;
      *" up -d ojw-adapter "*)
        if [ "$TEST_FAIL_ADAPTER" = 1 ]; then return 1; fi ;;
    esac
    return 0
  fi
  return 0
}
git() {
  printf 'git\t%s\n' "$*" >>"$TEST_TRACE"
  case " $* " in
    *" init "*) return 0 ;;
    *" fetch "*) return 0 ;;
    *" rev-parse "*) printf '%s\n' "$TEST_COMMIT"; return 0 ;;
    *" archive "*) tar -C "$TEST_SOURCE" -cf - .; return ;;
    *" remote get-url "*) printf 'https://example.org/source.git\n'; return 0 ;;
  esac
  return 0
}
sleep() { :; }
openssl() { printf '%s\n' "$TEST_RANDOM"; }
"""


@pytest.fixture
def startup(tmp_path):
    deploy = tmp_path / "deployment"
    deploy.mkdir()
    (deploy / "onto").mkdir()
    for relative in ("kbsuite.sh", "sources.sh", "onto/onto.sh"):
        target = deploy / relative
        target.write_text((COMPOSE_ROOT / relative).read_text(encoding="utf-8"), encoding="utf-8")

    enterprise = deploy / "swarm" / "enterprise"
    enterprise.mkdir(parents=True)
    shutil.copyfile(COMPOSE_ROOT / "swarm/provision_swarm.py", deploy / "swarm/provision_swarm.py")
    for name in (
        "start.py", "desktop_tls.py", "employee.py", "skillhub.py", "enterprise_cli.py",
        "first_install.py", "provision.py", "enterprise_images.py", "releases.py",
        "build_plan.py", "verify_control_plane.py", "pinned_sources.py", "setup_wizard.py",
    ):
        shutil.copyfile(COMPOSE_ROOT / "swarm" / "enterprise" / name, enterprise / name)
    shutil.copytree(COMPOSE_ROOT / "swarm/enterprise/federation", enterprise / "federation")
    settings = tmp_path / "settings"
    settings.mkdir()
    (settings / "secrets.env").write_text("", encoding="utf-8")
    (settings / "keys.env").write_text("KBS_MCP_KEY=" + secrets.token_hex(24) + "\n", encoding="utf-8")
    source = tmp_path / "synthetic-source"
    source.mkdir()
    (source / "pyproject.toml").write_text('[project]\nname="synthetic-source"\nversion="0.0.0"\n',
                                           encoding="utf-8")
    (deploy / "dap").mkdir()
    (deploy / "dap/Dockerfile.postgres").write_text("FROM scratch\n", encoding="utf-8")
    (source / "common/agents/deepanalyze-java/deploy/postgres").mkdir(parents=True)
    services = source / "common/agents/deepanalyze-java/DeepAnalyze/packages/service-knowledge/src/da/services"
    services.mkdir(parents=True)
    (services / "processing-queue.ts").write_text("let parserSignal: AbortSignal;\n", encoding="utf-8")
    bootstrap = tmp_path / "shell-substitutes.sh"
    bootstrap.write_text(SHELL_SUBSTITUTES, encoding="utf-8")
    trace = tmp_path / "trace.txt"
    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith(("KBS_", "OJW_", "SWARM_", "KBGW_")):
            env.pop(key)
    env.update({
        "BASH_ENV": bootstrap.as_posix(),
        "KBS_SECRETS_DIR": settings.as_posix(),
        "KBS_SOURCE_CACHE": (tmp_path / "source-cache").as_posix(),
        "KBS_PROJECT": "synthetic-startup",
        "KBS_TRUST_MODE": "off",
        "KBS_EDITION": "release",
        "TEST_TRACE": trace.as_posix(),
        "TEST_BUILT": (tmp_path / "image-built").as_posix(),
        "TEST_SOURCE": source.as_posix(),
        "TEST_COMMIT": SYNTHETIC_COMMIT,
        "TEST_RANDOM": secrets.token_hex(24),
        "TEST_MISSING_OJW": "0",
        "TEST_MISSING_ADAPTER": "0",
        "TEST_FAIL_AUTH": "0",
        "TEST_FAIL_OJW": "0",
        "TEST_FAIL_ADAPTER": "0",
        "TEST_FAIL_BUILD": "0",
        "TEST_UNHEALTHY_OJW": "0",
    })

    def run(*arguments, **overrides):
        if overrides.pop("old_platform", False):
            (services / "processing-queue.ts").write_text("// synthetic old queue\n", encoding="utf-8")
        trace.unlink(missing_ok=True)
        test_env = env | overrides
        result = subprocess.run(  # NOSONAR(S4721) synthetic deployment with Docker/Git shell substitutes
            [bash_executable(), str(deploy / "kbsuite.sh"), *arguments],
            env=test_env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
        )
        calls = [line.split("\t") for line in trace.read_text(encoding="utf-8").splitlines()] if trace.exists() else []
        return result, calls

    return run


def test_default_script_refuses_missing_bundle_instead_of_starting_release(startup, tmp_path):
    (tmp_path / "settings/enterprise-start.json").write_text('{"bundle":"missing"}', encoding="utf-8")
    result, calls = startup(KBS_EDITION="enterprise", PYTHON=Path(sys.executable).as_posix())
    assert result.returncode != 0
    assert "Missing compose.yaml" in result.stderr
    assert not calls


@pytest.mark.parametrize("fail", ["0", "1"])
def test_enterprise_builds_before_up_and_stops_on_failure(startup, tmp_path, fail):
    (tmp_path / "settings/enterprise-start.json").write_text("{}", encoding="utf-8")
    # Simulate the planner; run the real Bash dispatch and synthetic OJW build.
    planner = tmp_path / "deployment/swarm/enterprise/start.py"
    planner.write_text(
        'import sys\n'
        'if sys.argv[2] == "plan":\n'
        '    sys.stdout.write("build-ojw\\n")\n'
        'else:\n'
        '    sys.stderr.write("entered-up")\n', encoding="utf-8")
    result, calls = startup(KBS_EDITION="enterprise", PYTHON=Path(sys.executable).as_posix(),
                            TEST_FAIL_BUILD=fail)
    assert any(call[0] == "build" for call in calls)
    assert (result.returncode == 0) == (fail == "0"), result.stderr
    assert ("entered-up" in result.stderr) == (fail == "0")


def test_plugin_build_preserves_authorized_manager_images(startup, tmp_path):
    enterprise = tmp_path / "deployment/swarm/enterprise"
    (enterprise / "prepare_sources.sh").write_text('mkdir -p "$1"\n', encoding="utf-8")
    for name in ("start.py", "build_frontend.py", "enterprise_images.py"):
        (enterprise / name).write_text("", encoding="utf-8")
    result, calls = startup("build-enterprise-plugins", PYTHON=Path(sys.executable).as_posix(),
                            KBS_EDITION="enterprise", KBS_AUTHZ_TAG="knowledge")
    assert result.returncode == 0, result.stderr
    tags = {cmd[cmd.index("-t") + 1] for cmd in calls if cmd[0] == "build" and "-t" in cmd}
    assert {"workswarm-enterprise/execution:knowledge", "workswarm-enterprise/user-web:knowledge"} <= tags
    assert not any("manager" in tag or "management" in tag for tag in tags)


def command_position(calls, *parts):
    return next(index for index, call in enumerate(calls) if all(part in call for part in parts))


@pytest.mark.parametrize("arguments", [(), ("up",)], ids=["no-arguments", "explicit-up"])
def test_release_startup_runs_ojw_before_swarm(startup, arguments):
    result, calls = startup(*arguments)
    assert result.returncode == 0, result.stderr
    ojw = command_position(calls, "compose", "up", "ojw-knora")
    adapter = command_position(calls, "compose", "up", "ojw-adapter")
    swarm = command_position(calls, "compose", "up", "swarm")
    ready = command_position(calls, "compose", "exec", "swarm", "--wait-ready")
    assert ojw < adapter < swarm < ready < command_position(calls, "compose", "up", "edge")
    assert not any(call[0] == "build" for call in calls)


@pytest.mark.parametrize("missing", ["TEST_MISSING_OJW", "TEST_MISSING_ADAPTER"])
def test_missing_ojw_images_trigger_remote_build(startup, missing):
    result, calls = startup(**{missing: "1"})
    assert result.returncode == 0, result.stderr
    fetches = [call[1] for call in calls if call[0] == "git" and " fetch " in call[1]]
    assert len(fetches) == 1
    assert "refs/heads/dev:refs/heads/dev" in fetches[0]
    assert "ojw-knora.git" in fetches[0]
    builds = [call for call in calls if call[0] == "build"]
    assert any("kb-suite/ojw-knora:dev" in call for call in builds)
    assert any("kb-suite/ojw-knora-adapter:dev" in call for call in builds)
    assert command_position(calls, "build") < command_position(calls, "compose", "up", "ojw-knora")


@pytest.mark.parametrize("failure", ["TEST_FAIL_OJW", "TEST_FAIL_ADAPTER"])
def test_ojw_start_failure_stops_platform_startup(startup, failure):
    result, calls = startup(**{failure: "1"})
    assert result.returncode != 0
    assert not any("compose" in call and "up" in call and "swarm" in call for call in calls)


def test_ojw_build_failure_stops_service_startup(startup):
    result, calls = startup(TEST_MISSING_OJW="1", TEST_FAIL_BUILD="1")
    assert result.returncode != 0
    assert not any("compose" in call and "up" in call and "ojw-knora" in call for call in calls)


def test_repeat_start_reuses_built_ojw_images(startup):
    first, _ = startup(TEST_MISSING_OJW="1")
    assert first.returncode == 0, first.stderr
    second, calls = startup(TEST_MISSING_OJW="1")
    assert second.returncode == 0, second.stderr
    assert not any(call[0] == "build" for call in calls)
    assert not any(call[0] == "git" and " fetch " in call[1] for call in calls)
    command_position(calls, "compose", "up", "ojw-knora")


def test_unhealthy_ojw_stops_adapter_and_swarm(startup):
    result, calls = startup(TEST_UNHEALTHY_OJW="1")
    assert result.returncode != 0
    assert "ojw-knora did not become healthy" in result.stderr
    assert not any("compose" in call and "up" in call and "ojw-adapter" in call for call in calls)
    assert not any("compose" in call and "up" in call and "swarm" in call for call in calls)


def test_unknown_command_keeps_usage_error(startup):
    result, calls = startup("unknown-synthetic-command")
    assert result.returncode != 0
    assert not any(call[0] == "compose" for call in calls)


def test_rejected_adapter_credentials_stop_gateway_and_swarm(startup):
    result, calls = startup(TEST_FAIL_AUTH="1")
    assert result.returncode != 0
    command_position(calls, "compose", "exec", "ojw-adapter")
    assert not any("compose" in call and "up" in call and "kb-gateway" in call for call in calls)
    assert not any("compose" in call and "up" in call and "swarm" in call for call in calls)


def test_full_build_includes_ojw_service(startup):
    result, calls = startup("build")
    assert result.returncode == 0, result.stderr
    command_position(calls, "build", "kb-suite/ojw-knora:dev")
    assert any(call[0] == "git" and " fetch " in call[1] for call in calls)


def test_bootstrap_keeps_existing_keys_and_initializes_fresh_deployment(startup, tmp_path):
    keys = tmp_path / "settings" / "keys.env"
    previous = keys.read_text(encoding="utf-8").splitlines()
    for initial in (previous, []):
        keys.write_text("\n".join(initial) + "\n", encoding="utf-8")
        result, calls = startup("bootstrap")
        assert result.returncode == 0, result.stderr
        assert not any(call[0] == "compose" for call in calls)
        generated = keys.read_text(encoding="utf-8").splitlines()
        values = dict(line.split("=", 1) for line in generated if line)
        assert set(values) == {"KBS_PLUGIN_KEY", "KBS_MCP_KEY", "KBS_DA_KEY"}
        assert all(values.values())
        assert set(initial).issubset(generated)
        result, _ = startup("bootstrap")
        assert result.returncode == 0
        assert keys.read_text(encoding="utf-8").splitlines() == generated


def test_upgrade_removes_only_retired_project_containers(startup):
    result, calls = startup(TEST_OLD_BACKEND="1")
    assert result.returncode == 0, result.stderr
    removed = [call[1:-1] for call in calls if call[0] == "rm"]
    retired = {"kbs-api", "kbs-worker", "kbs-postgres", "kbs-docreader"}
    assert sorted(removed) == sorted([["-f", "synthetic-" + service] for service in retired])
    assert not any("volume" in call or "--remove-orphans" in call for call in calls)
    assert not any(call[0] == "compose" and retired.intersection(call) for call in calls)
    edge = command_position(calls, "compose", "up", "edge")
    assert all(index > edge for index, call in enumerate(calls) if call[0] == "rm")


def test_failed_replacement_keeps_retired_containers(startup):
    result, calls = startup(TEST_OLD_BACKEND="1", TEST_FAIL_OJW="1")
    assert result.returncode != 0
    assert not any(call[0] == "rm" for call in calls)


@pytest.mark.parametrize("command", ["build-swarm-dev", "build", "up"])
def test_retired_development_image_stops_before_docker(startup, command):
    result, calls = startup(command, SWARM_TAG="dev")
    assert result.returncode != 0
    assert "build-enterprise" in result.stderr
    assert not any(call[0] != "git" for call in calls)


def test_platform_build_uses_current_solution_for_both_images(startup):
    result, calls = startup("build-dap", DA_SOLUTION_REF="2" * 40)
    assert result.returncode == 0, result.stderr
    fetches = [call for call in calls if call[0] == "git" and " fetch " in call[1]]
    assert len(fetches) == 1 and "refs/heads/common" in fetches[0][1]
    builds = [call for call in calls if call[0] == "build"]
    assert len(builds) == 2
    for build, label in zip(builds, ("platform", "schema")):
        assert f"kb-suite.{label}-source=agent-solution:{SYNTHETIC_COMMIT[:9]}" in build


def test_platform_build_refuses_to_lose_cancellation(startup):
    result, calls = startup("build-dap", old_platform=True)
    assert result.returncode != 0
    assert "lacks document parser cancellation" in result.stderr
    assert not any(call[0] == "build" for call in calls)


@pytest.mark.parametrize("arguments,mode,authz", [
    (["--auth", "oauth2", "logs", "manager", "--authz"], "oauth2", "on"),
    (["restart", "--auth=oauth2-demo", "manager-web", "--no-authz"], "oauth2-demo", "off"),
    (["--authz", "plan", "--auth", "local"], "local", "on"),
])
def test_global_modes_override_environment_and_deploy_file(startup, tmp_path, arguments, mode, authz):
    settings = tmp_path / "settings"
    (settings / "deploy.env").write_text("KBS_AUTH_MODE=local\nKBS_KNOWLEDGE_AUTHZ=off\nKBS_USER_PORT=19012\n")
    planner = tmp_path / "deployment/swarm/enterprise/start.py"
    planner.write_text(
        'import json, os, sys\n'
        'print(json.dumps([sys.argv[2:], os.getenv("KBS_AUTH_MODE"), '
        'os.getenv("KBS_KNOWLEDGE_AUTHZ"), os.getenv("KBS_USER_PORT")]))\n'
    )
    result, calls = startup(*arguments, KBS_EDITION="enterprise", PYTHON=sys.executable,
                            KBS_AUTH_MODE="local", KBS_KNOWLEDGE_AUTHZ="off")
    assert result.returncode == 0, result.stderr
    import json
    args, selected, permission, port = json.loads(result.stdout)
    assert (selected, permission, port) == (mode, authz, "19012")
    assert args == [a for a in arguments if a in ("logs", "manager", "restart", "manager-web", "plan")]
    assert all(call[0] != "docker" for call in calls)


@pytest.mark.parametrize("arguments", [["--auth"], ["--auth=wrong"], ["plan", "--auth", "--authz"]])
def test_invalid_global_auth_stops_before_docker(startup, arguments):
    result, calls = startup(*arguments, KBS_EDITION="enterprise")
    assert result.returncode != 0
    assert "--auth" in result.stderr
    assert not calls


@pytest.mark.parametrize("source", ["environment", "deploy.env"])
def test_old_login_mode_is_explicitly_rejected(startup, tmp_path, source):
    kwargs = {"KBS_EDITION": "enterprise"}
    if source == "environment":
        kwargs["KBS_LOGIN_MODE"] = "obsolete"
    else:
        (tmp_path / "settings/deploy.env").write_text("KBS_LOGIN_MODE=obsolete\n")
    result, calls = startup("plan", **kwargs)
    assert result.returncode != 0
    assert "KBS_LOGIN_MODE" in result.stderr and "KBS_AUTH_MODE" in result.stderr
    assert not calls


@pytest.mark.parametrize("environment,expected", [({}, ["oauth2-demo", "on", "19012"]),
    ({"KBS_AUTH_MODE": "local", "KBS_KNOWLEDGE_AUTHZ": "off", "KBS_USER_PORT": "19013"},
     ["local", "off", "19013"])])
def test_deploy_modes_are_loaded_without_overwriting_environment(startup, tmp_path, environment, expected):
    (tmp_path / "settings/deploy.env").write_text(
        "KBS_AUTH_MODE=oauth2-demo\nKBS_KNOWLEDGE_AUTHZ=on\nKBS_USER_PORT=19012\n"
    )
    planner = tmp_path / "deployment/swarm/enterprise/start.py"
    planner.write_text(
        'import json, os\n'
        'print(json.dumps([os.getenv(k) for k in ("KBS_AUTH_MODE", "KBS_KNOWLEDGE_AUTHZ", "KBS_USER_PORT")]))\n'
    )
    result, _ = startup("status", KBS_EDITION="enterprise", PYTHON=sys.executable, **environment)
    assert result.returncode == 0
    import json
    assert json.loads(result.stdout) == expected



def test_deploy_file_project_names_reach_enterprise_launcher(startup, tmp_path):
    (tmp_path / "settings/deploy.env").write_text(
        "KBS_ENTERPRISE_PROJECT=team-enterprise\nKBGW_PORT=15211\nKBS_USER_PORT=15201\n",
        encoding="utf-8",
    )
    planner = tmp_path / "deployment/swarm/enterprise/start.py"
    planner.write_text(
        'import json, os\n'
        'print(json.dumps([os.getenv(k) for k in ("KBS_ENTERPRISE_PROJECT", "KBGW_PORT", "KBS_USER_PORT")]))\n',
        encoding="utf-8",
    )
    result, _ = startup("status", KBS_EDITION="enterprise", PYTHON=sys.executable)
    assert result.returncode == 0, result.stderr
    import json
    assert json.loads(result.stdout) == ["team-enterprise", "15211", "15201"]




def test_interactive_prompt_selects_modes(startup, tmp_path, monkeypatch):
    import pty
    import select
    import time
    for key in ('KBS_PUBLIC_HOST', 'KBS_WEB_BIND', 'KBS_AUTH_MODE', 'KBS_KNOWLEDGE_AUTHZ',
                'KBS_KNOWLEDGE_BACKENDS', 'KBS_USER_PORT', 'KBS_MANAGER_PORT', 'KBS_SKILLHUB_PORT',
                'KBS_DEMO_IDP_PORT', 'KBGW_PORT', 'LF_ENGINE_PORT', 'DA_ENGINE_PORT', 'KBS_DEPLOY_CONFIG'):
        monkeypatch.delenv(key, raising=False)
    planner = tmp_path / "deployment/swarm/enterprise/start.py"
    planner.write_text(
        'import json, os\n'
        'print(json.dumps([os.getenv(k) for k in ("KBS_AUTH_MODE", "KBS_KNOWLEDGE_AUTHZ", "KBS_PUBLIC_HOST")]))\n',
        encoding="utf-8",
    )
    master, slave = pty.openpty()
    process = subprocess.Popen(  # NOSONAR(S4721) Local synthetic deployment with shell substitutes
        [bash_executable(), str(tmp_path / "deployment/kbsuite.sh"), "up"],
        stdin=slave, stdout=slave, stderr=slave,
        env={**os.environ, "KBS_SECRETS_DIR": (tmp_path / "settings").as_posix(),
             "KBS_EDITION": "enterprise", "PYTHON": sys.executable,
             "KBS_PROJECT": "synthetic-startup"},
        close_fds=True,
    )
    os.close(slave)
    output = ""
    prompts = [
        ("[127.0.0.1]: ", "\n"),
        ("1/2/3", "3\n"),
        ("1/2（", "2\n"),
        ("KBS_USER_PORT [15199]: ", "\n"),
        ("KBS_MANAGER_PORT [15200]: ", "\n"),
        ("KBS_SKILLHUB_PORT [9002]: ", "\n"),
        ("KBS_DEMO_IDP_PORT [15198]: ", "\n"),
        ("[y/N]: ", "n\n"),
    ]
    sent = 0
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk.decode("utf-8", "replace")
            if sent < len(prompts) and prompts[sent][0] in output and output.endswith(": "):
                os.write(master, prompts[sent][1].encode())
                sent += 1
        if process.poll() is not None and sent == len(prompts):
            break
    process.wait(timeout=10)
    os.close(master)
    assert process.returncode == 0, output
    assert "模拟企业统一认证" in output
    assert '"oauth2-demo"' in output and '"off"' in output and '"127.0.0.1"' in output
    deploy_env = (tmp_path / "settings/deploy.env").read_text(encoding="utf-8")
    assert "KBS_AUTH_MODE=oauth2-demo" in deploy_env
    assert "KBS_KNOWLEDGE_AUTHZ=off" in deploy_env


def test_online_config_file_runs_without_prompt_and_respects_cli_precedence(startup, tmp_path):
    import json
    config_file = tmp_path / "my-deploy.env"
    llm_token = secrets.token_urlsafe(16)
    config_file.write_text(
        "KBS_PUBLIC_HOST=workswarm.example.org\n"
        "KBS_AUTH_MODE=local\n"
        "KBS_KNOWLEDGE_AUTHZ=on\n"
        "KBS_KNOWLEDGE_BACKENDS=dap\n"
        "KBS_USER_PORT=16199\n"
        "KBS_LLM_BASE_URL=https://llm.example.org/v1\n"
        f"KBS_LLM_API_KEY={llm_token}\n",
        encoding="utf-8",
    )
    planner = tmp_path / "deployment/swarm/enterprise/start.py"
    planner.write_text(
        'import json, os\n'
        'keys = ("KBS_AUTH_MODE", "KBS_KNOWLEDGE_AUTHZ", "KBS_KNOWLEDGE_BACKENDS",\n'
        '        "KBS_PUBLIC_HOST", "KBS_USER_PORT")\n'
        'print(json.dumps({k: os.getenv(k) for k in keys}))\n',
        encoding="utf-8",
    )
    result, _ = startup(
        "--config", str(config_file), "--backends", "dap,weknora", "up",
        KBS_EDITION="enterprise", PYTHON=sys.executable,
    )
    assert result.returncode == 0, result.stderr
    exported = json.loads(result.stdout)
    assert exported == {
        "KBS_AUTH_MODE": "local",
        "KBS_KNOWLEDGE_AUTHZ": "on",
        "KBS_KNOWLEDGE_BACKENDS": "dap,weknora",
        "KBS_PUBLIC_HOST": "workswarm.example.org",
        "KBS_USER_PORT": "16199",
    }
    deploy_env = (tmp_path / "settings/deploy.env").read_text(encoding="utf-8")
    assert "KBS_LLM_API_KEY" not in deploy_env
    assert "KBS_LLM_BASE_URL" not in deploy_env
    secrets_env = (tmp_path / "settings/secrets.env").read_text(encoding="utf-8")
    assert f"KBS_LLM_API_KEY='{llm_token}'" in secrets_env
    assert "DA_KB_CHAT_MODEL='qwen-plus'" in secrets_env
    if os.name != "nt":
        assert (tmp_path / "settings/secrets.env").stat().st_mode & 0o777 == 0o600


def test_swarm_not_ready_stops_before_edge_and_retirement(startup):
    result, calls = startup(TEST_FAIL_READY="1", TEST_OLD_BACKEND="1")
    assert result.returncode != 0
    assert not any("up" in call and "edge" in call or call[0] == "rm" for call in calls)


def test_custom_compat_swarm_keeps_original_startup(startup):
    result, calls = startup(KBS_COMPAT_SWARM_IMAGE="example/compatible:v1")
    assert result.returncode == 0
    assert not any("--wait-ready" in call for call in calls)
