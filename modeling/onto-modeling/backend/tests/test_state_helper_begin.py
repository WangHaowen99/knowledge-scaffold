"""命令开场一次做完（ADR-0112）。

state_helper begin 合并查锁、查前置、取锁、取时间、建报告目录、加载业务知识，
release --stamp 合并收尾的进度时间。判断规则与原来分开跑的子命令一致。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import config
from tests.proc import run as run_cmd

HELPER = Path(config.ASSETS_DIR) / "workspace-toolkit" / "scripts" / "state_helper.py"


def run_helper(workspace: Path, *args: str) -> subprocess.CompletedProcess:
    return run_cmd([sys.executable, str(HELPER), *args], cwd=workspace, capture_output=True, text=True, timeout=60)


def parse(stdout: str) -> dict:
    fields = {}
    for line in stdout.splitlines():
        match = re.match(r"^(lock|prereq|stage|phase|time|ts|knowledge):\s?(.*)$", line)
        if match:
            fields[match.group(1)] = match.group(2)
    return fields


def lock_file(workspace: Path, command: str) -> Path:
    return workspace / ".ontology-state" / f"lock-{command}.json"


def write_lock(workspace: Path, command: str, phase: str, **extra) -> Path:
    path = lock_file(workspace, command)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"command": command, "phase": phase,
                                "started_at": time.strftime("%Y-%m-%d %H:%M:%S"), **extra}), encoding="utf-8")
    return path


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    (tmp_path / "ontology" / "object").mkdir(parents=True)
    return tmp_path


def test_begin_does_the_whole_opening_in_one_call(workspace):
    result = run_helper(workspace, "begin", "research", "--knowledge", "global")
    assert result.returncode == 0, result.stderr
    fields = parse(result.stdout)
    assert fields["lock"] == "ok" and fields["prereq"] == "ok" and fields["phase"] == "start"
    assert "stage" not in fields
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} 北京时间", fields["time"])
    assert re.fullmatch(r"\d{8}-\d{6}", fields["ts"])
    assert fields["knowledge"] == "无"
    assert json.loads(lock_file(workspace, "research").read_text(encoding="utf-8"))["phase"] == "start"
    # 写入范围与 acquire 一样登记
    active = json.loads((workspace / ".onto" / "run" / "active.json").read_text(encoding="utf-8"))
    assert active["commands"]["research"]["node"] == "core.research"
    assert (workspace / "reports").is_dir()


def test_begin_takes_the_given_phase(workspace):
    fields = parse(run_helper(workspace, "begin", "research", "source").stdout)
    assert fields["phase"] == "source"
    assert "knowledge" not in fields  # 没要业务知识就不加载


def test_missing_prerequisite_takes_no_lock_and_reports_the_stage(workspace):
    fields = parse(run_helper(workspace, "begin", "extract-object").stdout)
    assert fields["prereq"].startswith("missing:") and "资料分析完成" in fields["prereq"]
    assert fields["stage"] == "未开始"
    # 跳步守卫说一句缺什么就停：不取锁；用户明说要跳过时命令自己 acquire
    assert fields["phase"] == "none"
    assert not lock_file(workspace, "extract-object").exists()


def test_read_only_commands_take_no_lock(workspace):
    fields = parse(run_helper(workspace, "begin", "overview").stdout)
    assert fields["lock"] == "none" and fields["phase"] == "none"
    assert not lock_file(workspace, "overview").exists()


def test_stale_lock_is_cleared_without_a_word(workspace):
    write_lock(workspace, "research", "objects", owner="engine:gone")  # 引擎实例不在了
    fields = parse(run_helper(workspace, "begin", "research").stdout)
    assert fields["lock"] == "ok" and fields["phase"] == "start"


def test_unfinished_run_with_a_named_phase_resumes(workspace):
    write_lock(workspace, "research", "source")  # 没有持有者信息、没过期：上次没做完
    fields = parse(run_helper(workspace, "begin", "research").stdout)
    assert fields["lock"] == "resume:source" and fields["phase"] == "source"
    assert json.loads(lock_file(workspace, "research").read_text(encoding="utf-8"))["phase"] == "source"


def test_unfinished_run_without_a_named_phase_restarts(workspace):
    write_lock(workspace, "research", "confirm")
    fields = parse(run_helper(workspace, "begin", "research").stdout)
    assert fields["lock"] == "restart" and fields["phase"] == "start"


def test_own_lock_reports_the_previous_phase(workspace):
    marker = workspace / ".onto" / "run" / "engine.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    import os

    marker.write_text(json.dumps({"engine_id": "engine_a", "host_pid": os.getpid(), "engine": "claude"}),
                      encoding="utf-8")
    assert run_helper(workspace, "acquire", "research", "source").stdout.strip() == "ok"
    fields = parse(run_helper(workspace, "begin", "research").stdout)
    assert fields["lock"] == "own:source" and fields["phase"] == "start"


def test_bad_knowledge_scope_is_rejected(workspace):
    result = run_helper(workspace, "begin", "research", "--knowledge", "everything")
    assert result.returncode == 1 and not lock_file(workspace, "research").exists()


def test_release_stamps_progress_keys(workspace):
    run_helper(workspace, "begin", "research")
    result = run_helper(workspace, "release", "research", "--stamp", "validate_last_run")
    assert result.returncode == 0 and result.stdout.strip() == "ok"
    assert not lock_file(workspace, "research").exists()
    progress = json.loads((workspace / ".ontology-state" / "progress.json").read_text(encoding="utf-8"))
    assert progress["last_command"] == "research"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", progress["validate_last_run"])


def test_old_subcommands_keep_their_output(workspace):
    assert run_helper(workspace, "check-lock", "research").stdout.strip() == "ok"
    assert run_helper(workspace, "acquire", "research", "start").stdout.strip() == "ok"
    assert run_helper(workspace, "release", "research").stdout.strip() == "ok"
    assert run_helper(workspace, "recover", "research").stdout.strip() == "ok"
