"""合成项目：主/子代理只读取本项目的场景、资料和工具模板。"""

import asyncio
import json
import os
import struct
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.governance import agent_exec, agent_identity, project_scope
from app.services.engines import project_guard
from tests import proc


@pytest.fixture
def projects(tmp_path):
    main = tmp_path / "workspaces/project_alpha"
    copy = tmp_path / "changesets/project_alpha/assistant"
    other = tmp_path / "workspaces/workspace_demo"
    assembly = tmp_path / "assembled/demo"
    for folder in (main / "resource", main / ".git", copy / "ontology/testcase", other / "reports",
                   other / "ontology/testcase", assembly / "templates"):
        folder.mkdir(parents=True)
    (main / "resource/source.md").write_text("合成资料")
    (assembly / "templates/testcase-template.md").write_text("合成模板")
    (copy / ".claude").symlink_to(assembly)
    (copy / "resource").symlink_to(main / "resource")
    (other / "reports/trace.md").write_text("合成旧报告")
    (other / "ontology/testcase/demo.md").write_text("合成旧场景")
    (copy / "linked").symlink_to(other)
    return copy, other


def test_subagent_dispatch_and_read_scope(projects, monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    from app.services.engines.base import EngineContext
    from app.services.engines.claude import ClaudeEngine

    root, other = projects
    events = []
    monkeypatch.setattr(project_guard.audit, "record", lambda **entry: events.append(entry))
    ctx = EngineContext(project_id="project_alpha", cwd=root, request_permission=lambda *args: None,
                        load_resume_token=lambda: None, save_resume_token=lambda token: None,
                        clear_resume_token=lambda: None, log_error=lambda *args: None)
    options = ClaudeEngine(ctx)._build_options(None)
    assert options.env[project_scope.SCOPE_ENV] == str(root)
    hook = options.hooks["PreToolUse"][0].hooks[0]

    def call(tool, **args):
        event = {"tool_name": tool, "tool_input": args, "agent_id": "synthetic"}
        return asyncio.run(hook(event, None, None)).get("hookSpecificOutput", {})

    for tool in ("Task", "Agent"):
        prompt = call(tool, prompt="合成任务")["updatedInput"]["prompt"]
        assert "禁止枚举" in prompt and prompt.endswith("合成任务")
    assert not call("Read", file_path="resource/source.md")
    assert not call("Read", file_path=".claude/templates/testcase-template.md")
    assert not call("Read", file_path="ontology/testcase/demo.md")
    assert call("Read", file_path="linked/reports/trace.md")["permissionDecision"] == "deny"
    assert call("Glob", path=str(other.parent))["permissionDecision"] == "deny"
    assert call("Bash", command=f"find {other.parent} -name '*.md'")["permissionDecision"] == "deny"
    assert project_guard.check(root, "read_file", {"file_path": str(other / "reports/trace.md")})
    assert events[0]["detail"]["source"] == "ontology/testcase/demo.md"
    assert [event["action"] for event in events[1:]] == ["agent.scope.denied"] * 4
    assert str(other) not in json.dumps(events)


@pytest.mark.parametrize("channel", ["stdout", "content"])
def test_history_constraints_and_verified_receipt(projects, monkeypatch, channel):
    root, _other = projects
    note = project_guard.instructions([{"type": "user_message", "text": "只读取本项目，禁止联网，不生成 mock，不修改数据"}])
    assert all(text in note for text in ("禁止联网", "禁止生成模拟数据", "不得修改原始资料"))
    events = []
    monkeypatch.setattr(project_guard.audit, "record", lambda **entry: events.append(entry))
    source = root / "ontology/testcase/demo.md"
    source.write_text("合成场景")
    import hashlib

    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    receipt = {"status": "passed", "source": "ontology/testcase/demo.md", "source_sha256": digest}
    output = json.dumps(receipt)
    if channel == "content":
        renderer = pytest.importorskip("openjiuwen.harness.tools.shell.bash._output")
        command = renderer.CommandOutput(command="trace_inputs.py", stdout=output, stderr="", exit_code=0,
                                         warning=None, max_output_chars=4096)
        output, _ = renderer.render_tool_content(command, is_error=False)
    event = {"tool_name": "Bash", "tool_input": {"command": "python3 .claude/scripts/trace_inputs.py ontology/testcase/demo.md"},
             "tool_response": {channel: output}, "tool_use_id": "synthetic"}
    project_guard.after_tool(root, event)
    source.write_text("合成修订")
    project_guard.after_tool(root, event)
    assert len(events) == 1 and events[0]["detail"]["sha256"] == digest
    assert events[0]["action"] == "agent.scope.verified"


def test_worker_refreshes_restrictions_across_turns(tmp_path):
    from unittest.mock import AsyncMock
    from tests.test_jiuwen_worker import make_engine

    engine = make_engine(tmp_path, "project_alpha", {})
    history = []

    def load_history():
        return history

    engine._ctx.load_history = load_history
    engine._worker = AsyncMock()
    asyncio.run(engine.send("合成任务"))
    assert "禁止联网" not in engine._worker.write.call_args.args[0]["source_note"]
    history.append({"type": "user_message", "text": "禁止联网，不要生成 mock"})
    asyncio.run(engine.send("开始推演"))
    note = engine._worker.write.call_args.args[0]["source_note"]
    assert "禁止联网" in note and "禁止生成模拟数据" in note


def test_standalone_wrapper_loads_sibling_without_changing_import_path(tmp_path):
    """隔离模式按固定路径加载模块，不复用合成同名模块或改变搜索顺序。"""
    (tmp_path / "project_scope.py").write_text("raise AssertionError('synthetic module collision')\n", encoding="utf-8")
    command = """
import runpy
import sys
from pathlib import Path
from types import ModuleType

original_path = list(sys.path)
collision = ModuleType('project_scope')
sys.modules['project_scope'] = collision
namespace = runpy.run_path(sys.argv[1])
scope = namespace['project_scope']
assert sys.path == original_path
assert sys.modules['project_scope'] is collision
assert Path(scope.__file__).resolve() == Path(sys.argv[1]).resolve().with_name('project_scope.py')
root = Path.cwd() / 'workspaces/project_alpha'
assert scope.ProjectScope.for_root(root).root == root
"""
    result = proc.run([sys.executable, "-I", "-c", command, agent_exec.__file__], cwd=tmp_path,
                      capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(sys.platform != "linux", reason="需要 Linux 路径句柄")
@pytest.mark.parametrize("abi, directory_mask, file_mask", [
    (1, 0x1FFF, 0x0007),
    (2, 0x3FFF, 0x0007),
    (3, 0x7FFF, 0x4007),
    (6, 0x7FFF, 0x4007),
])
def test_landlock_negotiates_ruleset_and_path_masks(tmp_path, monkeypatch, abi, directory_mask, file_mask):
    root = tmp_path / "changesets/project_alpha/assistant"
    root.mkdir(parents=True)
    git_file = tmp_path / "workspaces/project_alpha/.git"
    git_file.parent.mkdir(parents=True)
    git_file.write_text("合成文件")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(project_scope.platform, "machine", lambda: "x86_64")
    handled = []
    granted = {}

    def syscall(number, *args):
        if number == project_scope._CREATE_RULESET:
            if args == (None, 0, project_scope._VERSION):
                return abi
            handled.append(struct.unpack("=Q", args[0])[0])
            return os.open(os.devnull, os.O_RDONLY)
        if number == project_scope._ADD_RULE:
            access, handle = struct.unpack("=Qi", args[2])
            for path in (root, git_file):
                if os.path.samefile(path, handle):
                    granted[path] = access
        return 0

    libc = Mock()
    libc.syscall.side_effect = syscall
    libc.prctl.return_value = 0
    monkeypatch.setattr(project_scope.ctypes, "CDLL", lambda *args, **kwargs: libc)
    assert project_scope.supports_landlock()
    project_scope.restrict(str(root), {})
    assert handled == [directory_mask]
    assert granted == {root: directory_mask, git_file: file_mask}
    assert libc.syscall.call_args.args[0] == project_scope._RESTRICT_SELF


@pytest.mark.parametrize("mode", ["cli", "shell"])
@pytest.mark.parametrize("abi", [0, -1, 1], ids=["unsupported", "probe-failed", "create-failed"])
def test_landlock_failure_stops_before_exec(projects, monkeypatch, mode, abi):
    root, _ = projects
    monkeypatch.setattr(project_scope, "landlock_abi", lambda: abi)
    libc = Mock()
    libc.syscall.return_value = -1
    monkeypatch.setattr(project_scope.ctypes, "CDLL", lambda *args, **kwargs: libc)
    monkeypatch.setenv(project_scope.SCOPE_ENV, str(root))
    monkeypatch.delenv(agent_exec.AGENT_USER_ENV, raising=False)
    monkeypatch.setattr(os, "execve", lambda *args: pytest.fail("不应启动未隔离的进程"))
    assert project_scope.supports_landlock() == (abi >= 1)
    assert agent_exec.main(["agent_exec.py", mode, "true"]) == 126
    assert libc.syscall.call_count == (1 if abi >= 1 else 0)
    assert not (root.parent / ".runtime").exists()


@pytest.mark.skipif(os.name != "posix", reason="需要 POSIX shell")
@pytest.mark.parametrize("engine", ["claude", "jiuwen"])
def test_real_process_tree_restricts_runtime_paths(projects, engine, monkeypatch):
    root, other = projects
    monkeypatch.setenv("HOME", str(root.parent.parent.parent / "home"))
    Path.home().mkdir()
    (Path.home() / "other-session").write_text("合成会话")
    command = '''
set -eu
cat resource/source.md .claude/templates/testcase-template.md
touch ontology/testcase/new.md
python3 - "$1" <<'PY'
import sys
from pathlib import Path
other = Path(sys.argv[1])
for path in (other.parent, other / 'reports/trace.md', Path('linked/ontology/testcase/demo.md'),
             other.parent.parent / 'home/other-session', Path('/tmp')):
    try:
        list(path.iterdir()) if path.is_dir() else path.read_text()
    except PermissionError:
        continue
    raise AssertionError('项目边界未生效')
PY
'''
    env = {"PATH": os.environ["PATH"], "HOME": str(Path.home())}
    if engine == "claude":
        monkeypatch.setenv(agent_exec.REAL_CLI_ENV, "/bin/bash")
        monkeypatch.setattr(agent_identity, "real_cli_path", lambda: "/bin/bash")
        options = agent_identity.claude_options(env, root)
        env = options["env"]
        args = [options["cli_path"], "-c", command, "--", other]
    else:
        env = agent_identity.jiuwen_env(env, root)
        args = [agent_identity.SHELL_SHIM, "/bin/bash", "-c", command, "--", other]
    result = proc.run(args, cwd=root, env=env, capture_output=True, text=True, timeout=20)
    if not project_scope.supports_landlock():
        assert result.returncode == 126 and "项目文件隔离无法启用" in result.stderr
        assert not result.stdout and not (root / "ontology/testcase/new.md").exists()
        return
    assert result.returncode == 0, result.stderr
    assert result.stdout == "合成资料合成模板"
    assert (root / "ontology/testcase/new.md").is_file()


def test_trace_receipt_names_current_source_and_refuses_link(projects):
    root, other = projects
    script = Path(__file__).resolve().parents[2] / "assets/packs/trace/scripts/trace_inputs.py"
    source = root / "ontology/testcase/demo.md"
    source.write_text("# 测试场景：合成统计\n## 场景 1：正常\n- **输入**：{}\n- **预期路径**：完成\n- **数据来源**：合成资料\n")
    result = proc.run([sys.executable, script, source], cwd=root, capture_output=True, text=True, check=True)
    receipt = json.loads(result.stdout)
    assert receipt["fields"] == 0 and receipt["source"] == "ontology/testcase/demo.md"
    assert len(receipt["source_sha256"]) == 64
    link = source.with_name("linked.md")
    link.symlink_to(other / "ontology/testcase/demo.md")
    denied = proc.run([sys.executable, script, link], cwd=root, capture_output=True, text=True)
    assert denied.returncode != 0 and "当前项目" in json.loads(denied.stdout)["reason"]
