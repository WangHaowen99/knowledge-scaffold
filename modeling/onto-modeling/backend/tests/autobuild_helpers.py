"""自主构建测试共用的假引擎、项目与等待（测试数据全部为合成内容）。

自主构建按节点排：一个节点一个单元（提取对象、提取操作、校验……）。假引擎按收到的消息现做：对象提取一次写全部合成
对象、操作提取写全部操作、场景模拟写场景文件，命令锁开、放都按工具箱的样子；测试可以往 `AutoEngine.hooks` 里放「在某条
命令里先做的动作」（提问、等测试放行），键是命令（`/ontology-extract-object`）。不起真实 CLI。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.kernel.changesets import gates
from app.kernel.changesets import service as changesets
from app.main import app
from app.routers import sessions as session_routes
from app.services import agent_sessions, auth, streams
from app.services.agent_sessions import SessionManager
from app.services.autobuild.runner import runner
from app.services.packs import contracts
from app.services.workspace import WorkspaceManager
from tests.test_changesets import main_write, obj

ENTRIES = 5
OBJECTS = [f"对象{n}" for n in range(1, ENTRIES + 1)]
OPERATIONS = [f"操作{n}" for n in range(1, ENTRIES + 1)]
# 草稿写成老样子的多段也行：from_draft 合成一段「全部」（F8）
DRAFT = {"goal_md": "合成目标", "slices": [{"name": "合成业务", "objects": OBJECTS, "operations": OPERATIONS}]}
COMMANDS = {"/ontology-extract-object": "extract-object", "/ontology-extract-operation": "extract-operation",
            "/ontology-trace": "trace", "/ontology-validate": "validate"}


def op(name: str) -> str:
    return f"# {name}\n\n## 业务描述\n\n合成操作\n"


def result(**extra) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "duration_ms": 10, "num_turns": 1,
            "total_cost_usd": 0.01, "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 5},
            **extra}


def _write(rel: str, text: str):
    def action(ctx):
        path = Path(ctx.cwd) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return action


def _lock(command: str, phase: str = "write"):
    def action(ctx):
        path = Path(ctx.cwd) / ".ontology-state" / f"lock-{command}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"command": command, "phase": phase}), encoding="utf-8")
    return action


def _release_all(ctx):
    for path in (Path(ctx.cwd) / ".ontology-state").glob("lock-*.json"):
        path.unlink(missing_ok=True)


def gate(name: str) -> threading.Event:
    """测试放行之前，命令停在这里（引擎这一轮一直在跑）。"""
    event = threading.Event()

    async def wait(ctx):
        await asyncio.to_thread(event.wait, 30)
    AutoEngine.gates[name] = wait
    return event


def ask_registered(drafts: list[dict], *, into: list | None = None, origin: str = "提取对象"):
    """照提问规程（ADR-0113）先在工作区登记，再用登记输出的卡片提问；答过的不问。"""
    async def action(ctx):
        ledger = contracts.for_project(Path(ctx.cwd)).load("decisions")
        results, failed = ledger.register(Path(ctx.cwd), {"origin": origin, "questions": drafts})
        if failed:
            raise AssertionError(results)
        cards = [content for status, _label, content in results if status in ("ok", "pending")]
        if cards:
            decision = await ctx.request_permission("AskUserQuestion", {"questions": cards}, None, None)
            if into is not None:
                into.append(decision)
    return action


def ask(questions: list[dict], *, into: list | None = None, tool: str = "AskUserQuestion"):
    """引擎在这一步里提问（AskUserQuestion）或请求确认，答案记进 into。"""
    async def action(ctx):
        decision = await ctx.request_permission(tool, {"questions": questions} if tool == "AskUserQuestion" else
                                                {"file_path": "ontology/object/x.md"}, None, None)
        if into is not None:
            into.append(decision)
    return action


class AutoEngine:
    name = "fake"
    sent: list[str] = []
    hints: list[str] = []
    hooks: dict[str, list] = {}
    gates: dict[str, object] = {}
    leave_open: set[str] = set()

    @classmethod
    def available(cls) -> bool:
        return True

    @classmethod
    def reset(cls) -> None:
        cls.sent, cls.hints, cls.hooks, cls.gates, cls.leave_open = [], [], {}, {}, set()

    def __init__(self, ctx):
        self.ctx = ctx
        self.client = object()
        self.queue: asyncio.Queue = asyncio.Queue()

    async def connect(self) -> bool:
        return False

    def _script(self, text: str) -> list:
        from app.services.session_host import injection

        AutoEngine.hints.append(injection.autobuild_hint(Path(self.ctx.cwd), self.ctx.conversation_id))
        head = text.split()[0] if text.strip() else ""
        command = COMMANDS.get(head)
        items = list(AutoEngine.hooks.pop(head, []))
        if head in AutoEngine.gates:
            items.insert(0, AutoEngine.gates.pop(head))
        if command is None:
            return [*items, _release_all, result()]
        writes = {"extract-object": [(f"ontology/object/{name}.md", obj(name, "合成对象")) for name in OBJECTS],
                  "extract-operation": [(f"ontology/operation/{name}.md", op(name)) for name in OPERATIONS],
                  "trace": [(f"ontology/testcase/{name}.md", f"# 测试场景：{name}\n\n## 场景 1：合成\n")
                            for name in OPERATIONS],
                  "validate": [("reports/20260101-rule.md", "# 规则检查\n\n- [x] 合成\n")]}[command]
        steps = [_lock(command), *items, *(_write(rel, body) for rel, body in writes)]
        if head not in AutoEngine.leave_open:
            steps.append(_release_all)
        return [*steps, result()]

    async def send(self, text: str, context: str | None = None) -> None:
        AutoEngine.sent.append(text)
        for item in self._script(text):
            await self.queue.put(item)

    async def events(self):
        while True:
            event = await self.queue.get()
            if callable(event):
                outcome = event(self.ctx)
                if asyncio.iscoroutine(outcome):
                    await outcome
                continue
            yield event

    async def interrupt(self) -> None:
        await self.queue.put(result(subtype="interrupted"))

    async def disconnect(self) -> None:
        self.client = None

    async def kill(self) -> None:
        self.client = None

    def model_fingerprint(self) -> str:
        return "fake"

    def config_stale(self) -> bool:
        return False

    def context_limits(self):
        return 200_000, 160_000

    def add_observer(self, observer) -> None:
        pass


def blueprint(root: Path) -> None:
    """资料分析写下的蓝图草案（F8 起不用确认，自主构建照样能开始）。"""
    module = contracts.default().load("blueprint")
    main_write(root, "research/blueprint.json", module.dumps(module.from_draft(DRAFT)), "research: 合成蓝图")


def wait_until(predicate, timeout: float = 90.0, message: str = "条件没等到"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(message)


def run_of(client, project_id: str, run_id: str) -> dict:
    return client.get(f"/api/v1/projects/{project_id}/autobuild/runs/{run_id}").json()


def wait_state(client, project_id: str, run_id: str, *states: str, timeout: float = 120.0) -> dict:
    from app.services.autobuild import store

    def reached():
        run = run_of(client, project_id, run_id)
        state = run.get("state")
        if state in states:
            return run
        if state in store.ENDED:
            raise AssertionError(f"运行已提前结束为 {state}，期望 {states}；原因：{run.get('failure')}")
        return None

    return wait_until(reached, timeout, f"运行没到 {states}")


def _expect_status(response, status: int) -> None:
    if response.status_code != status:
        raise AssertionError(response.text)


def start(client, project_id: str, **policy) -> dict:
    base = f"/api/v1/projects/{project_id}/autobuild"
    if policy:
        saved = client.put(f"{base}/policy", json=policy)
        _expect_status(saved, 200)
    preview = client.post(f"{base}/runs/preview", json={})
    _expect_status(preview, 200)
    started = client.post(f"{base}/runs", json={"preview_token": preview.json()["preview_token"]})
    _expect_status(started, 201)
    return started.json()


def project_events(project_id: str, kind: str | None = None) -> list[dict]:
    return [envelope for _n, _ts, envelope in list(streams.project_channel(project_id)._buffer)
            if kind is None or envelope["type"] == kind]


def history(client, project_id: str, conversation_id: str) -> list[dict]:
    return client.get(f"/api/v1/projects/{project_id}/conversations/{conversation_id}/messages",
                      params={"limit": 500}).json()["items"]


def _no_gate(*args, **kwargs):
    return {"errors": 0, "warnings": 0, "findings": []}


@pytest.fixture()
def ab(tmp_path: Path, monkeypatch):
    """一个有蓝图草案的项目；门禁放行（合成文档不全，门禁另有用例）。假引擎照老 core 的样子提问（不登记），
    这里按没有登记功能的工作区处理、不设提问门槛；登记过的题用 `ab_registered`。"""
    from app.services.session_host import question_gate

    monkeypatch.setattr(question_gate, "ledger", lambda root: None)
    yield from _project(tmp_path, monkeypatch)


@pytest.fixture()
def ab_registered(tmp_path: Path, monkeypatch):
    """同 ab，提问门槛照常（ADR-0113）：假引擎要先登记再问（`ask_registered`）。"""
    yield from _project(tmp_path, monkeypatch)


def _project(tmp_path: Path, monkeypatch):
    from app import wiring

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ENABLED", False)
    monkeypatch.setattr(config, "BACKUP_INTERVAL_HOURS", 0)
    workspaces = WorkspaceManager(tmp_path / "data", Path(config.ASSETS_DIR))
    monkeypatch.setattr(deps, "workspaces", workspaces)
    manager = SessionManager()
    monkeypatch.setattr(manager, "_engine_class_for", lambda pid: AutoEngine)
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(session_routes, "manager", manager)
    monkeypatch.setattr(gates, "compare", _no_gate)
    AutoEngine.reset()
    streams.reset_all()
    runner._tasks.clear()
    runner._admit_lock = None
    with TestClient(app) as client:
        monkeypatch.setattr(changesets, "_activity_provider", wiring._session_activity)
        project_id = workspaces.create_project("自主构建", owner="employee_0001")["id"]
        root = workspaces.project_root(project_id)
        blueprint(root)
        yield client, workspaces, project_id, root
    runner._tasks.clear()
    runner._admit_lock = None
    streams.reset_all()
