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
    for name in ("start.py", "enterprise_cli.py", "first_install.py", "provision.py", "desktop_tls.py", "skillhub.py",
                 "enterprise_images.py", "releases.py", "build_plan.py", "verify_control_plane.py", "pinned_sources.py"):
        shutil.copyfile(COMPOSE_ROOT / "swarm" / "enterprise" / name, enterprise / name)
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


def test_swarm_not_ready_stops_before_edge_and_retirement(startup):
    result, calls = startup(TEST_FAIL_READY="1", TEST_OLD_BACKEND="1")
    assert result.returncode != 0
    assert not any("up" in call and "edge" in call or call[0] == "rm" for call in calls)


def test_custom_compat_swarm_keeps_original_startup(startup):
    result, calls = startup(KBS_COMPAT_SWARM_IMAGE="example/compatible:v1")
    assert result.returncode == 0
    assert not any("--wait-ready" in call for call in calls)
