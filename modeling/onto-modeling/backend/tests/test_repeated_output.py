"""Synthetic model output: preserve progress while recovering a looping command."""

import asyncio
from pathlib import Path

import pytest

from app.services import agent_sessions
from app.services.engines.base import result_fingerprint
from app.services.session_host import exec_records, repetition
from tests.test_changesets import main_write, obj
from tests.test_session_host import FakeEngine, host, lock, release, result, settle  # noqa: F401


LOOP = "Let me run the precheck. Let me run begin. Let me run. " * 20
VARIED_LOOP = (
    "Let me run report_reconcile.py check.\n"
    "The lock is own:operation. Continuing the interrupted extract-operation run. "
    "Let me run the reconciliation check.\n"
    "Let me run report_reconcile.py check.\n"
    "The lock is own:operation. Continuing the interrupted run. "
    "Let me run the reconciliation check.\n"
    "Let me run report_reconcile.py check.\n"
    "The lock is own:operation. Continuing the interrupted extract-operation run "
    "- running the reconciliation check.\n"
) * 6
SYNTHETIC_REMINDER_LINE = (
    "<synthetic-reminder> For this synthetic regression, inspect only fabricated inputs, "
    "continue the current step from its latest saved checkpoint, verify completed work before acting, "
    "and never repeat a step that has already been recorded as complete. </synthetic-reminder>"
)
SYNTHETIC_LOOP_VARIANTS = (
    "Starting the synthetic checker now.",
    "I will inspect the two synthetic files next.",
    "The synthetic rule check is starting.",
    "Let me continue with the fabricated inputs.",
    "The next action is the synthetic validation.",
    "I will check the saved synthetic progress.",
)
SYNTHETIC_REMINDER_LOOP = "\n".join(
    f"{SYNTHETIC_REMINDER_LINE}\n{variant}" for variant in SYNTHETIC_LOOP_VARIANTS
)
SYNTHETIC_INLINE_LOOP = " ".join(
    f"{SYNTHETIC_REMINDER_LINE} {variant}" for variant in SYNTHETIC_LOOP_VARIANTS
)
SYNTHETIC_CHINESE_REMINDER = (
    "本次合成回归只检查人工构造的资料和文档，不读取或改变其他数据。继续之前，请检查最近一次成功保存的工作区检查点，"
    "确认已完成的对象、操作和校验步骤，再从首个未完成步骤继续。已有记录的成果只能复核，不能重复生成；如果无法确认"
    "当前阶段或保存状态，请停止并报告限制，不要反复试跑。这段说明是合成测试内容，用于验证不含空格的中文提示语重复时，"
    "即便相邻的短句有所变化，循环检测也能根据重合的文字片段发现重复，并保留已经安全保存的工作进度。"
)
SYNTHETIC_CHINESE_LOOP = "\n".join(
    f"{SYNTHETIC_CHINESE_REMINDER}\n{variant}"
    for variant in ("现在检查合成文件。", "接着核对人工构造的资料。", "即将开始合成校验。", "继续处理未完成的合成步骤。")
)


def message(text):
    return {"type": "assistant_message", "blocks": [{"kind": "text", "text": text}]}


@pytest.mark.parametrize("size", [1, 7, 80, 65536])
def test_detects_loop_independently_of_delta_boundaries(size):
    check = repetition.Repetition()
    assert any(check.feed(LOOP[i:i + size]) for i in range(0, len(LOOP), size))


@pytest.mark.parametrize("size", [1, 7, 80, 65536])
def test_repeated_command_intentions_with_variations_are_detected(size):
    check = repetition.Repetition()
    assert any(check.feed(VARIED_LOOP[i:i + size]) for i in range(0, len(VARIED_LOOP), size))


@pytest.mark.parametrize("channel", ["text", "thinking"])
def test_completed_short_messages_accumulate_without_counting_deltas_twice(channel):
    check = repetition.OutputRepetition()
    sentence = "Check again."
    for _ in range(17):
        assert not check.event({"type": "stream_delta", "kind": channel, "text": sentence})
        assert not check.event({"type": "assistant_message", "blocks": [{"kind": channel, "text": sentence}]})
    assert check.event({"type": "assistant_message", "blocks": [{"kind": channel, "text": sentence}]})


def test_real_tool_progress_and_new_turns_reset_repetition_but_subagents_do_not_count():
    for progress in (
        {"type": "assistant_message", "blocks": [{"kind": "tool_use", "tool": "Bash"}]},
        {"type": "tool_results"},
        result(),
    ):
        check = repetition.OutputRepetition()
        for _ in range(10):
            assert not check.event(message("Let me run the reconciliation check."))
        assert not check.event(progress)
        for _ in range(10):
            assert not check.event(message("Let me run the reconciliation check."))
        for key in ("subagent", "parent_tool_use_id"):
            assert not check.event({**message(LOOP), key: "synthetic-task"})


def test_repeated_table_rows_and_distinct_numbered_results_remain_allowed():
    for sample in (
        "\n".join("| column | synthetic |" for _ in range(60)),
        "\n".join(f"Synthetic item {i} has a distinct result {i}." for i in range(60)),
    ):
        assert not repetition.OutputRepetition().event(message(sample))


@pytest.mark.parametrize("unit", [
    "准备核对资料然后继续执行下一步",
    "abc",
    "Progress: inspect the synthetic documents and reconcile the pending operations; ",
    "".join(f"Synthetic element {i} is under review; " for i in range(15)) + "\n\n",
])
@pytest.mark.parametrize("size", [1, 13, 65536])
def test_fragment_cycles_do_not_depend_on_punctuation_or_delta_size(unit, size):
    text = unit * max(6, 2048 // len(unit))
    check = repetition.OutputRepetition()
    assert any(check.event({"type": "stream_delta", "kind": "thinking", "text": text[i:i + size]})
               for i in range(0, len(text), size))
    assert repetition.OutputRepetition().event(message(text))


@pytest.mark.parametrize("size", [1, 13, 65536])
def test_fenced_code_tables_and_changing_values_do_not_trigger(size):
    samples = [
        "```python\n" + "print('synthetic')\n" * 80 + "```\n",
        "~~~text\n" + "synthetic repeated line\n" * 80 + "~~~\n",
        "\n".join("| synthetic | unchanged |" for _ in range(80)),
        "\n".join(f"Synthetic item {i}: " + "repeatable schema description; " * 2 for i in range(80)),
        " \n" * 500,
    ]
    for sample in samples:
        check = repetition.OutputRepetition()
        assert not any(check.event({"type": "stream_delta", "kind": "text", "text": sample[i:i + size]})
                       for i in range(0, len(sample), size))
        assert not check.event(message(sample))


@pytest.mark.parametrize("text", [SYNTHETIC_REMINDER_LOOP, SYNTHETIC_INLINE_LOOP, SYNTHETIC_CHINESE_LOOP])
@pytest.mark.parametrize("size", [13, 80, 65536])
def test_long_repeated_prose_survives_varied_neighbor_text_and_chunking(text, size):
    check = repetition.OutputRepetition()
    assert any(check.event({"type": "stream_delta", "kind": "text", "text": text[i:i + size]})
               for i in range(0, len(text), size))
    assert repetition.OutputRepetition().event(message(text))


def test_repeated_output_is_still_checked_when_assistant_also_calls_a_tool():
    event = {"type": "assistant_message", "blocks": [
        {"kind": "text", "text": SYNTHETIC_REMINDER_LOOP},
        {"kind": "tool_use", "tool": "Agent"},
    ]}
    assert repetition.OutputRepetition().event(event)


def test_long_report_lines_with_distinct_numbers_are_not_repetition():
    line = "This synthetic report section describes a distinct record and its separately verified result. " * 3
    sample = "\n".join(f"Synthetic record {index}: {line}" for index in range(12))
    assert not repetition.OutputRepetition().event(message(sample))


def tool_events(index, tool="Read", args=None, value="synthetic-result", error=False, fingerprint=True):
    call_id = f"synthetic-call-{index}"
    call = {"type": "assistant_message", "blocks": [{
        "kind": "tool_use", "tool": tool, "tool_use_id": call_id,
        "input": {"file_path": "ontology/object/object_a.md"} if args is None else args,
    }]}
    block = {"kind": "tool_result", "tool_use_id": call_id,
             "is_error": error, "excerpt": value[:400]}
    if fingerprint:
        block["result_fingerprint"] = result_fingerprint(value)
    return call, {"type": "tool_results", "blocks": [block]}


@pytest.mark.parametrize("period", [1, 2, 4])
def test_tool_cycles_require_identical_completed_calls_and_no_progress(period):
    check = repetition.ToolRepetition()
    stalled = []
    for index in range(7 * period):
        args = {"file_path": f"ontology/object/object_{index % period}.md"}
        for event in tool_events(index, args=args):
            if check.event(event):
                stalled.append(check.stalled(("synthetic-tree", "operation")))
    assert stalled[0] is False and stalled[1] is True
    assert check.can_replay


@pytest.mark.parametrize("progress", ["result", "input", "workspace", "phase", "unavailable", "missing_digest"])
def test_tool_changes_and_incomplete_evidence_do_not_trigger(progress):
    check = repetition.ToolRepetition()
    for index in range(20):
        args = {"file_path": f"object_{index if progress == 'input' else 0}.md"}
        # Same displayed prefix, different complete results must remain distinct.
        value = "S" * 500 + (str(index) if progress == "result" else "constant")
        for event in tool_events(index, args=args, value=value, fingerprint=progress != "missing_digest"):
            if check.event(event):
                evidence = None if progress == "unavailable" else (
                    str(index) if progress == "workspace" else "tree",
                    str(index) if progress == "phase" else "phase",
                )
                assert not check.stalled(evidence)


def test_tool_results_are_matched_to_calls_and_wait_for_parallel_completion():
    check = repetition.ToolRepetition()
    for index in range(3):
        call, result_event = tool_events(index)
        pending, finished = tool_events(f"pending-{index}", args={"file_path": "object_b.md"})
        assert not check.event(call)
        assert not check.event(pending)
        assert not check.event(result_event)
        candidate = check.event(finished)
    assert candidate and not check.stalled(("tree", "phase"))
    assert not check.event(tool_events("unknown")[1])
    for key in ("parent_tool_use_id", "subagent"):
        assert not check.event({**tool_events("sub")[1], key: "synthetic-task"})


def test_unknown_or_side_effecting_calls_disable_automatic_replay():
    check = repetition.ToolRepetition()
    for event in tool_events(0, tool="Bash", args={"command": "printf synthetic"}):
        check.event(event)
    for index in range(1, 7):
        for event in tool_events(index):
            if check.event(event):
                check.stalled(("tree", "phase"))
    assert not check.can_replay


def test_result_digest_uses_complete_payload_with_a_bounded_size():
    prefix = "x" * 400
    assert result_fingerprint(prefix + "a") != result_fingerprint(prefix + "b")
    assert result_fingerprint({"a": 1, "b": 2}) == result_fingerprint({"b": 2, "a": 1})
    assert result_fingerprint("x" * (4 * 1024 * 1024 + 1)) is None
    assert result_fingerprint(object()) is None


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


@pytest.mark.parametrize("subagent_running", [False, True])
def test_plain_turn_stops_a_main_output_loop_without_replaying_work(host, monkeypatch, subagent_running):
    manager, project_id, root = host
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []
    events = [{"type": "subagent_started", "task_id": "synthetic-helper"}] if subagent_running else []
    FakeEngine.scripts = [[*events, message(SYNTHETIC_REMINDER_LOOP), result()]]

    async def scenario():
        await manager.send(project_id, root, "Inspect the fabricated inputs.")
        session = await settle(manager, project_id, until=lambda s: s.state == "error", rounds=1200)
        state = session.state
        await manager.shutdown()
        return session, state

    session, state = asyncio.run(scenario())
    assert state == "error"
    assert len(RecoveryEngine.instances) == 1 and RecoveryEngine.instances[0].stopped
    assert session.last_error_reason == "repeated_output"
    assert not any(e.get("type") == "result" for e in session.events)
    assert not any(SYNTHETIC_REMINDER_LINE in str(e) for e in session.events)


@pytest.mark.parametrize("tool,advancing,expected", [
    ("Read", False, "recovered"),
    ("Bash", False, "stopped"),
    ("Read", True, "finished"),
])
def test_tool_loop_recovery_respects_progress_and_tool_side_effects(host, monkeypatch, tool, advancing, expected):
    manager, project_id, root = host
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []

    def save_progress(ctx, *, index):
        artifact = Path(ctx.cwd) / "research/report_demo.md"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(f"# Synthetic progress {index}\n", encoding="utf-8")

    events = [lock("extract-operation", "operation")]
    for index in range(10):
        call, reply = tool_events(index, tool)
        events.append(call)
        if advancing:
            events.append(lambda ctx, index=index: save_progress(ctx, index=index))
        events.append(reply)
    complete = [release("extract-operation"), message("Synthetic extraction completed."), result()]
    FakeEngine.scripts = [events + complete, complete]

    async def scenario():
        await manager.send(project_id, root, "/ontology-extract-operation")
        session = await settle(manager, project_id,
                               until=lambda s: s.state in ("idle", "error") and not s.finishing, rounds=1200)
        state = session.state
        records = exec_records.all_records(project_id)
        await manager.shutdown()
        return session, state, records

    session, state, records = asyncio.run(scenario())
    assert len(RecoveryEngine.instances) == (2 if expected == "recovered" else 1)
    assert len(records) == 1
    resets = [e for e in session.events if e["type"] == agent_sessions.CONTEXT_RESET]
    if expected == "stopped":
        assert state == "error" and records[0]["state"] == "interrupted" and len(resets) == 1
        errors = [e for e in session.events if e.get("reason") == "repeated_output"]
        assert len(errors) == 1 and "工具调用" in errors[0]["error"]
    else:
        assert state == "idle" and records[0]["state"] == "done"
        assert len(resets) == (1 if expected == "recovered" else 0)
        if expected == "recovered":
            assert RecoveryEngine.starts[1] == (None, [])


@pytest.mark.parametrize("shape", ["text_stream", "thinking_stream", "thinking_message", "short_messages"])
def test_varied_loop_clears_context_and_resumes_same_execution(host, monkeypatch, shape):
    manager, project_id, root = host
    monkeypatch.setattr(manager, "_engine_class_for", lambda _: RecoveryEngine)
    RecoveryEngine.instances, RecoveryEngine.starts = [], []
    if shape.endswith("_stream"):
        channel = shape.removesuffix("_stream")
        events = [{"type": "stream_delta", "kind": channel, "text": VARIED_LOOP[i:i + 13]}
                  for i in range(0, len(VARIED_LOOP), 13)]
    elif shape == "thinking_message":
        events = [{"type": "assistant_message", "blocks": [{"kind": "thinking", "text": VARIED_LOOP}]}]
    else:
        events = [message(line) for line in VARIED_LOOP.splitlines()]
    FakeEngine.scripts = [
        [lock("extract-operation", "operation"), *events, result()],
        [release("extract-operation"), message("Synthetic extraction completed."), result()],
    ]

    async def scenario():
        await manager.send(project_id, root, "/ontology-extract-operation")
        session = await settle(manager, project_id,
                               until=lambda s: s.state in ("idle", "error") and not s.finishing, rounds=1200)
        records = exec_records.all_records(project_id)
        state = session.state
        await manager.shutdown()
        return session, state, records

    session, state, records = asyncio.run(scenario())
    assert state == "idle"
    assert len(RecoveryEngine.instances) == 2 and RecoveryEngine.instances[0].stopped
    assert RecoveryEngine.starts[1] == (None, [])
    assert len(records) == 1 and records[0]["state"] == "done"
    assert len([e for e in session.events if e["type"] == agent_sessions.CONTEXT_RESET]) == 1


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
    monkeypatch.setattr(question_gate, "check", lambda *args, **kwargs: None)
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
