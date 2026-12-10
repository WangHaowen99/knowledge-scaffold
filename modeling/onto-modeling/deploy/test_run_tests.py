"""Synthetic CI runner checks; no frontend or backend dependencies are needed."""

from pathlib import Path
import os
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
    assert calls[1:3] == ["test", "--"]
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
