"""Synthetic model output: preserve progress while recovering a looping command."""

import asyncio
from pathlib import Path

import pytest

from app.services import agent_sessions
from app.services.session_host import exec_records, repetition
from tests.test_changesets import main_write, obj
from tests.test_session_host import FakeEngine, host, lock, release, result, settle  # noqa: F401


LOOP = "Let me run the precheck. Let me run begin. Let me run. " * 20


def message(text):
    return {"type": "assistant_message", "blocks": [{"kind": "text", "text": text}]}


@pytest.mark.parametrize("size", [1, 7, 80, 65536])
def test_detects_loop_independently_of_delta_boundaries(size):
    check = repetition.Repetition()
    assert any(check.feed(LOOP[i:i + size]) for i in range(0, len(LOOP), size))


@pytest.mark.parametrize("text", [
    "现在读取合成资料。马上开始提取。" * 20,
    "I will inspect the source, then verify it. " * 20,
])
def test_detects_repeated_complete_message(text):
    assert repetition.Repetition().message(message(text))


def test_legitimate_list_table_and_long_answer_do_not_trigger():
    samples = [
        "\n".join(f"项目 {i} 的结论是合成结果 {i}。" for i in range(200)),
        "\n".join("| " + str(i) + " | 同意 |" for i in range(200)),
        "这是正常的长段落" * 100 + "。接下来给出一份简短摘要。",
        "检查完成。" * 5,
    ]
    for text in samples:
        assert not repetition.Repetition().message(message(text))
    for key in ("subagent", "parent_tool_use_id"):
        assert not repetition.Repetition().message({**message(LOOP), key: "task-a"})
    assert not repetition.Repetition().message({
        "type": "assistant_message", "blocks": [
            {"kind": "text", "text": LOOP}, {"kind": "tool_use", "tool": "Read"}]})


class RecoveryEngine(FakeEngine):
    instances = []
    starts = []

    def __init__(self, ctx):
        super().__init__(ctx)
        self.instances.append(self)
        self.stopped = False

    async def connect(self):
        self.starts.append((self.ctx.load_resume_token(), self.ctx.load_history()))
        self.ctx.save_resume_token("synthetic-resume")
        return False

    async def disconnect(self):
        self.stopped = True
        await super().disconnect()


@pytest.mark.parametrize("command,phase,stream", [
    ("/ontology-research", "source", False),
    ("/ontology-extract-object", "source", True),
    ("/ontology-extract-operation", "source", False),
    ("/ontology-validate", "check", True),
    ("/ontology-update", "analyze", False),
])
def test_loop_recovers_same_command_and_finishes_without_manual_retry(host, monkeypatch, command, phase, stream):
    manager, project_id, root = host
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []
    created = []
    if command == "/ontology-update":
        from app.api import deps

        main_write(root, "research/report_demo.md", "# 合成资料分析\n")
        main_write(root, "ontology/object/object_a.md", obj("object_a", "合成对象"))
        main_write(root, "ontology/operation/operation_a.md", "# 合成操作\n读取[[object_a]]。\n")
        deps.workspaces.save_resource(project_id, "others", "material_demo.md", b"# synthetic material\n",
                                      author="operator_a")

    def write_artifact(ctx):
        path = Path(ctx.cwd) / "research/report_demo.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# 合成资料分析\n", encoding="utf-8")
        created.append(path)

    name = command.removeprefix("/ontology-")
    looping = ([{"type": "stream_delta", "kind": "text", "text": LOOP[i:i + 11]}
                for i in range(0, len(LOOP), 11)] if stream else [message(LOOP)])
    FakeEngine.scripts = [
        [lock(name, phase), *looping, result()],
        [write_artifact, release(name), message("本次任务完成。"), result()],
    ]

    async def scenario():
        session = await manager.send(project_id, root, command + " synthetic_argument")
        session = await settle(manager, project_id,
                               until=lambda s: s.state in ("idle", "error") and not s.finishing, rounds=1200)
        state = session.state
        records = exec_records.all_records(project_id)
        await manager.shutdown()
        return session, state, records

    session, state, records = asyncio.run(scenario())
    assert state == "idle"
    assert len(RecoveryEngine.instances) == 2 and RecoveryEngine.instances[0].stopped
    assert RecoveryEngine.starts[1] == (None, [])
    assert RecoveryEngine.instances[1].ctx.injector.recovery_hint == repetition.RECOVERY_HINT
    assert FakeEngine.sent == [command + " synthetic_argument"] * 2
    assert len(records) == 1 and records[0]["state"] == "done"
    assert created and created[0].is_file()
    assert len([e for e in session.events if e["type"] == "user_message"]) == 1
    assert not [e for e in session.events if e["type"] in ("session_error", "session_interrupted")]
    assert not any(LOOP in str(e) for e in session.events)


def test_repeated_failure_has_only_one_automatic_retry(host, monkeypatch):
    manager, project_id, root = host
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []
    FakeEngine.scripts = [
        [lock("extract-operation", "source"), message(LOOP)],
        [message(LOOP)],
    ]

    async def scenario():
        await manager.send(project_id, root, "/ontology-extract-operation")
        session = await settle(manager, project_id, until=lambda s: s.state == "error", rounds=1200)
        await manager.shutdown()
        return session

    session = asyncio.run(scenario())
    assert len(RecoveryEngine.instances) == 2
    errors = [e for e in session.events if e["type"] == "session_error"]
    assert len(errors) == 1 and errors[0]["reason"] == "repeated_output"
    assert exec_records.all_records(project_id)[0]["state"] == "interrupted"


@pytest.mark.parametrize("phase,recovered", [("source", False), ("operation", True)])
def test_existing_file_change_requires_a_resumable_phase(host, monkeypatch, phase, recovered):
    manager, project_id, root = host
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []
    written = []

    def change(ctx):
        path = Path(ctx.cwd) / "research/report_demo.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# 已保存的合成成果\n", encoding="utf-8")
        written.append(path)

    def finish(ctx):
        assert written[0] == Path(ctx.cwd) / "research/report_demo.md"
        assert written[0].read_text(encoding="utf-8") == "# 已保存的合成成果\n"

    FakeEngine.scripts = [
        [lock("extract-operation", phase), change, message(LOOP)],
        [finish, release("extract-operation"), message("读取了已有产物，验证完成。"), result()],
    ]

    async def scenario():
        await manager.send(project_id, root, "/ontology-extract-operation")
        session = await settle(manager, project_id,
                               until=lambda s: s.state in ("idle", "error") and not s.finishing, rounds=1200)
        await manager.shutdown()
        return session

    session = asyncio.run(scenario())
    assert len(RecoveryEngine.instances) == (2 if recovered else 1)
    assert written and written[0].read_text(encoding="utf-8") == "# 已保存的合成成果\n"
    assert exec_records.all_records(project_id)[0]["state"] == ("done" if recovered else "interrupted")
    assert any(e.get("reason") == "repeated_output" for e in session.events) == (not recovered)


def test_user_stop_during_recovery_cancels_the_restart(host, monkeypatch):
    manager, project_id, root = host
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []
    FakeEngine.scripts = [[lock("extract-operation", "source"), message(LOOP)]]
    stopping = asyncio.Event()
    stopped = asyncio.Event()
    disconnect = RecoveryEngine.disconnect

    async def wait_for_stop(engine):
        stopping.set()
        await stopped.wait()
        await disconnect(engine)

    monkeypatch.setattr(RecoveryEngine, "disconnect", wait_for_stop)

    async def scenario():
        await manager.send(project_id, root, "/ontology-extract-operation")
        await asyncio.wait_for(stopping.wait(), 12)
        await manager.interrupt(project_id)
        stopped.set()
        session = await settle(manager, project_id, rounds=1200)
        await manager.shutdown()
        return session

    session = asyncio.run(scenario())
    assert len(RecoveryEngine.instances) == 1
    assert exec_records.all_records(project_id)[0]["interrupted"]["reason"] == "user"
    assert any(e.get("type") == "session_interrupted" for e in session.events)


def test_answered_question_survives_recovery_without_authorizing_new_work(host, monkeypatch):
    manager, project_id, root = host
    from app.services.session_host import question_gate

    # Exercise the permission callback; question registration has its own tests.
    monkeypatch.setattr(question_gate, "check", lambda *args: None)
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []
    FakeEngine.scripts = [[lock("research", "source")], [release("research"), message("已按口径完成。"), result()]]

    async def scenario():
        session = await manager.send(project_id, root, "/ontology-research synthetic_argument")
        session = await settle(manager, project_id,
                               until=lambda s: s.engine is not None and s.turns_in_flight == 1, rounds=1200)
        request = asyncio.create_task(session.engine.ctx.request_permission(
            "AskUserQuestion", {"questions": [{"question": "采用哪个合成口径？", "options": [
                {"label": "口径甲"}, {"label": "口径乙"}]}]}, None, None))
        await settle(manager, project_id, until=lambda s: bool(s.pending_permissions), rounds=1200)
        question = next(iter(session.pending_permissions.values())).questions[0]
        manager.answer_question(project_id, question["question_id"], {"option_id": "0.1"})
        await request
        engine = session.engine
        await engine.queue.put(message(LOOP))
        session = await settle(manager, project_id,
                               until=lambda s: s.state in ("idle", "error") and not s.finishing, rounds=1200)
        await manager.shutdown()
        return session

    session = asyncio.run(scenario())
    assert len(RecoveryEngine.instances) == 2
    hint = RecoveryEngine.instances[1].ctx.injector.recovery_hint
    assert "采用哪个合成口径" in hint and "口径乙" in hint and "不得用作新的确认" in hint
    assert exec_records.all_records(project_id)[0]["state"] == "done"
    assert len([e for e in session.events if e["type"] == "question_asked"]) == 1


def test_recovery_injection_is_sent_once_and_normal_prompts_stay_unchanged(tmp_path, monkeypatch):
    from app.services.session_host import injection

    monkeypatch.setattr(injection, "build_context",
                        lambda *a, **k: injection.InjectionResult(text="合成阶段", digest="synthetic"))
    normal = injection.Injector(tmp_path)
    assert normal.context_for("/ontology-research") == "合成阶段"
    recovered = injection.Injector(tmp_path, recovery_hint=repetition.RECOVERY_HINT)
    assert recovered.context_for("/ontology-research").startswith(repetition.RECOVERY_HINT)
    assert recovered.context_for("继续") == "合成阶段"


def test_worker_receives_recovery_hint(tmp_path):
    import io
    from app.services.engines.jiuwen_worker import Worker

    worker = Worker(engine_class=None, out=io.StringIO())
    ctx = worker._context("session_demo", {"project_id": "project_alpha", "cwd": str(tmp_path),
                                         "recovery_hint": repetition.RECOVERY_HINT})
    assert ctx.injector.recovery_hint == repetition.RECOVERY_HINT
