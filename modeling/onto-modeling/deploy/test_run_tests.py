"""Synthetic CI runner checks; no frontend or backend dependencies are needed."""

from pathlib import Path
import json
import os
import runpy
import shutil
import subprocess

import pytest


RUNNER = Path(__file__).with_name("run-tests.sh")
REQUIRED = (
    "modeling/onto-modeling/Dockerfile",
    "modeling/onto-modeling/backend/tests/fixtures/ui_api_ranges.json",
    "modeling/onto-modeling/assets/packs/diagram/ui/flowchart/FlowchartDialog.jsx",
    "modeling/onto-modeling/plugins/build_pack.py",
    "modeling/onto-modeling/plugins/common-ontology/scripts/co_inventory.py",
    "modeling/onto-modeling/plugins/common-ontology/scripts/co_check.py",
    "modeling/onto-modeling/plugins/common-ontology/ui/page/index.html",
    "modeling/onto-modeling/frontend/package.json",
    "modeling/onto-modeling/frontend/tests/pack-resolve.mjs",
    "modeling/onto-modeling/frontend/tests/pack-resolve-hooks.mjs",
    "modeling/onto-modeling/frontend/build/precompress.js",
    "consumer/backend/agent/direct_execution/provider_broker.py",
    "consumer/backend/ontology/operation_execution.py",
)


@pytest.fixture()
def checkout(tmp_path):
    root = tmp_path / "synthetic checkout"
    runner = root / "modeling/onto-modeling/deploy/run-tests.sh"
    runner.parent.mkdir(parents=True)
    shutil.copyfile(RUNNER, runner)
    shutil.copyfile(RUNNER.with_name("check-consumer-tests.py"), runner.with_name("check-consumer-tests.py"))
    runner.chmod(0o700)
    for relative in REQUIRED:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic\n", encoding="utf-8")
    bin_dir = tmp_path / "synthetic bin"
    bin_dir.mkdir()
    # Record cwd/arguments and return controlled failures without invoking real tests.
    for name, result in (("npm", "FRONTEND_EXIT"), ("test-python", "BACKEND_EXIT")):
        stub = bin_dir / name
        stub.write_text(
            '#!/usr/bin/env bash\n'
            'printf "%s\\n" "$PWD" "$@" >> "$CALL_LOG"\n'
            'printf "%s\\n" "${ONTO_WEB_DATA_DIR:-}" >> "$CALL_LOG"\n'
            'printf "%s\\n" "${LOG_DIR:-}" >> "$CALL_LOG"\n'
            'printf "%s\\n" "${CONSUMER_TEST_BACKEND:-}" >> "$CALL_LOG"\n'
            'if [[ "${1:-}" == */check-consumer-tests.py ]]; then exit "${PREFLIGHT_EXIT:-0}"; fi\n'
            f'exit "${{{result}:-0}}"\n',
            encoding="utf-8",
        )
        stub.chmod(0o755)
    env = {
        "PATH": os.pathsep.join((str(bin_dir), os.defpath)),
        "PYTHON": str(bin_dir / "test-python"),
        "CALL_LOG": str(tmp_path / "calls.txt"),
        "ONTO_TEST_REPORT_DIR": str(tmp_path / "synthetic reports"),
    }
    return root, runner, env


def run(checkout, *args, **overrides):
    root, runner, env = checkout
    # Only execute the repository script copied into this synthetic fixture.
    return subprocess.run(  # NOSONAR(S4721): fixed fixture executable and argv; no shell command string
        [str(runner), *args], cwd=root.parent, shell=False,
        env={**env, **overrides}, capture_output=True, text=True, check=False, timeout=30,
    )


def test_complete_checkout_uses_package_loader_and_preserves_consumer_paths(checkout):
    root, _runner, env = checkout
    result = run(checkout)
    assert result.returncode == 0, result.stderr
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8").splitlines()
    assert str(root / "modeling/onto-modeling/frontend") in calls
    assert str(root / "modeling/onto-modeling/backend") in calls
    frontend_call = calls.index(str(root / "modeling/onto-modeling/frontend"))
    assert calls[frontend_call + 1:frontend_call + 3] == ["test", "--"]
    assert "-m" in calls and "pytest" in calls and "tests/" in calls
    report_dir = Path(env["ONTO_TEST_REPORT_DIR"])
    assert f"--test-reporter-destination={report_dir / 'onto-modeling-frontend.xml'}" in calls
    assert f"--junitxml={report_dir / 'onto-modeling-backend.xml'}" in calls
    assert str(report_dir / "runtime") in calls
    assert str(report_dir / "logs") in calls


@pytest.mark.parametrize("missing", [REQUIRED[2], REQUIRED[-1]])
def test_incomplete_sandbox_fails_before_invoking_suites(checkout, missing):
    root, _runner, env = checkout
    (root / missing).unlink()
    result = run(checkout)
    assert result.returncode == 2
    assert missing in result.stderr
    assert not Path(env["CALL_LOG"]).exists()


@pytest.mark.parametrize("frontend,backend", [("1", "0"), ("0", "3"), ("2", "4")])
def test_failure_still_runs_both_suites_and_fails_the_job(checkout, frontend, backend):
    _root, _runner, env = checkout
    result = run(checkout, FRONTEND_EXIT=frontend, BACKEND_EXIT=backend)
    assert result.returncode == 1
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8")
    assert "frontend\n" in calls and "backend\n" in calls
    assert f"frontend exit={frontend}; backend exit={backend}" in result.stdout


@pytest.mark.parametrize("mode,expected,absent", [
    ("frontend", "--test-reporter=junit", "pytest"),
    ("backend", "pytest", "--test-reporter=junit"),
])
def test_suite_selection(checkout, mode, expected, absent):
    _root, _runner, env = checkout
    result = run(checkout, mode)
    assert result.returncode == 0, result.stderr
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8").splitlines()
    assert expected in calls
    assert absent not in calls


def test_unknown_mode_is_rejected_without_running_tests(checkout):
    _root, _runner, env = checkout
    result = run(checkout, "unknown")
    assert result.returncode == 2
    assert not Path(env["CALL_LOG"]).exists()


def test_mode_is_passed_as_literal_argument(checkout):
    root, _runner, env = checkout
    result = run(checkout, "$(touch synthetic-marker)")
    assert result.returncode == 2
    assert not (root.parent / "synthetic-marker").exists()
    assert not Path(env["CALL_LOG"]).exists()


def test_shell_startup_environment_is_not_inherited(checkout, monkeypatch):
    root, _runner, env = checkout
    startup = root.parent / "synthetic-startup.sh"
    marker = root.parent / "synthetic-marker"
    startup.write_text('touch synthetic-marker\n', encoding="utf-8")
    monkeypatch.setenv("BASH_ENV", str(startup))
    result = run(checkout)
    assert result.returncode == 0, result.stderr
    assert not marker.exists()


def test_consumer_preflight_failure_stops_before_suites(checkout):
    _root, _runner, env = checkout
    result = run(checkout, PREFLIGHT_EXIT="2")
    assert result.returncode == 2
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8").splitlines()
    assert "pytest" not in calls
    assert "test" not in calls


def test_cross_repo_mode_runs_all_three_cases_with_explicit_consumer_path(checkout):
    root, _runner, env = checkout
    backend = str(root.parent / "paired checkout/common/knowledge-scaffold/consumer/backend")
    result = run(checkout, "cross-repo", CONSUMER_TEST_BACKEND=backend)
    assert result.returncode == 0, result.stderr
    calls = Path(env["CALL_LOG"]).read_text(encoding="utf-8").splitlines()
    assert backend in calls
    assert "tests/test_deterministic_contract.py::test_exported_package_passes_consumer_install_validation" in calls
    assert "tests/test_deterministic_contract.py::test_generated_parser_runs_through_consumer_execution_service" in calls
    assert "tests/" not in calls
    assert "test" not in calls


def test_frontend_does_not_require_external_consumer(checkout):
    _root, _runner, env = checkout
    result = run(checkout, "frontend", PREFLIGHT_EXIT="2")
    assert result.returncode == 0, result.stderr
    assert "check-consumer-tests.py" not in Path(env["CALL_LOG"]).read_text(encoding="utf-8")


@pytest.fixture()
def consumer_checkout(tmp_path, monkeypatch):
    root = tmp_path / "synthetic consumer"
    backend = root / "common/knowledge-scaffold/consumer/backend"
    for relative in (
        "ontology/operation_execution.py", "agent/direct_execution/service.py",
        "agent/script_execution/process.py", "requirements.txt",
    ):
        target = backend / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# synthetic\n", encoding="utf-8")
    executable = shutil.which("git")
    if executable is None:
        pytest.fail("Git is required to construct the synthetic Consumer checkout")

    def fixture_git(*args):
        return subprocess.check_output(  # NOSONAR(S4721): synthetic fixture, internal argv, shell disabled
            [executable, "-C", str(root), *args], text=True, shell=False, timeout=30,
        ).strip()
    fixture_git("init", "-q")
    fixture_git("add", ".")
    fixture_git("-c", "user.name=operator_a", "-c", "user.email=user@example.com", "commit", "-qm", "synthetic")
    revision = fixture_git("rev-parse", "HEAD")
    monkeypatch.setenv("CONSUMER_TEST_BACKEND", str(backend))
    monkeypatch.setenv("CONSUMER_TEST_REVISION", revision)
    monkeypatch.delenv("CONSUMER_TEST_ALLOW_DIRTY", raising=False)
    check = runpy.run_path(str(RUNNER.with_name("check-consumer-tests.py")))["check_checkout"]
    return backend, revision, check


def test_consumer_preflight_accepts_exact_clean_revision(consumer_checkout):
    backend, revision, check = consumer_checkout
    report = check()
    assert report["consumer_backend"] == str(backend)
    assert report["consumer_revision"] == revision
    assert report["release_evidence"] is True
    assert report["consumer_dirty"] is False


@pytest.mark.parametrize("revision", ["", "common", "0" * 40])
def test_consumer_preflight_rejects_missing_floating_or_wrong_revision(consumer_checkout, monkeypatch, revision):
    _backend, _revision, check = consumer_checkout
    monkeypatch.setenv("CONSUMER_TEST_REVISION", revision)
    with pytest.raises(ValueError, match="commit SHA|revision mismatch"):
        check()


def test_consumer_preflight_rejects_missing_checkout(consumer_checkout, monkeypatch):
    backend, _revision, check = consumer_checkout
    monkeypatch.setenv("CONSUMER_TEST_BACKEND", str(backend / "missing"))
    with pytest.raises(FileNotFoundError):
        check()


def test_consumer_preflight_dirty_requires_explicit_local_mode(consumer_checkout, monkeypatch):
    backend, _revision, check = consumer_checkout
    (backend / "requirements.txt").write_text("# synthetic local edit\n", encoding="utf-8")
    with pytest.raises(ValueError, match="checkout is dirty"):
        check()
    monkeypatch.setenv("CONSUMER_TEST_ALLOW_DIRTY", "1")
    report = check()
    assert report["consumer_dirty"] is True
    assert report["release_evidence"] is False


def test_consumer_preflight_missing_dependency_writes_failure_report(tmp_path, monkeypatch):
    namespace = runpy.run_path(str(RUNNER.with_name("check-consumer-tests.py")))
    main = namespace["main"]
    monkeypatch.setitem(main.__globals__, "check_checkout", lambda: {"consumer_revision": "0" * 40})
    def missing_dependency():
        raise ModuleNotFoundError("synthetic missing dependency")
    monkeypatch.setitem(main.__globals__, "check_imports", missing_dependency)
    report = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", ["check-consumer-tests.py", "--report", str(report)])
    assert main() == 2
    result = json.loads(report.read_text(encoding="utf-8"))
    assert result["ready"] is False
    assert "synthetic missing dependency" in result["error"]
