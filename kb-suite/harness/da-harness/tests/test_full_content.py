"""Synthetic evidence retention, resource bounds and cancellation cases."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openjiuwen.harness_protocol import OutputChannel, OutputEvent, TurnEventKind, TurnLifecycleEvent

import deepanalyze_harness.harness as harness_module
from deepanalyze_harness.full_content import ContentCancelled, FullContent, write_content
from test_harness import FakeDA, context, make, payloads, run_turn, sse
from test_items import items, turn


def notices(events: list) -> str:
    return "".join(str(event.content) for event in payloads(events, OutputEvent)
                   if event.channel is OutputChannel.SYSTEM)


async def test_full_tool_result_survives_display_truncation(monkeypatch, tmp_path: Path) -> None:
    output = "合成文本" * 6000 + "synthetic-tail"
    fake = FakeDA()
    fake.run_stream = turn(("tool_result", {"id": "tool-demo", "toolName": "read_text", "output": output}))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        files = items(events, "file")
        assert len(files) == 1
        path = Path(files[0].event.data["path"])
        assert path.parent == tmp_path and path.read_text(encoding="utf-8") == output
        tools = items(events, "tool")
        assert str(tools[0].event.data["result"]).endswith("…[truncated]")
        assert "已保存为附件" in notices(events)
        assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
        assert not list(tmp_path.glob("*.part"))
    finally:
        await harness.stop()


async def test_full_large_plan_keeps_every_item(monkeypatch, tmp_path: Path) -> None:
    todos = [{"id": f"demo-{index}", "content": f"Synthetic step {index}", "status": "pending"}
             for index in range(205)]
    fake = FakeDA()
    fake.run_stream = turn(("todo_update", {"todos": todos}))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        file = items(events, "file")[0].event.data
        saved = json.loads(Path(file["path"]).read_text(encoding="utf-8"))
        assert len(saved["todos"]) == 205
        assert saved["todos"][-1]["id"] == "demo-204"
        assert file["mime_type"] == "application/json"
        assert len(items(events, "todo")[0].event.data["todos"]) == 205
    finally:
        await harness.stop()


@pytest.mark.parametrize("workspace", [True, False])
async def test_unavailable_or_oversize_attachment_is_visible(monkeypatch, tmp_path: Path, workspace: bool) -> None:
    fake = FakeDA()
    fake.run_stream = turn(("tool_result", {"id": "demo", "output": "x" * 20001}))
    harness = make(fake, monkeypatch, max_file_bytes=200)
    await harness.start(context(cwd=str(tmp_path)) if workspace else context())
    try:
        events = await run_turn(harness)
        assert not items(events, "file")
        assert "未保存" in notices(events)
        assert list(tmp_path.iterdir()) == []
        assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
    finally:
        await harness.stop()


async def test_multiple_outputs_share_turn_byte_budget(monkeypatch, tmp_path: Path) -> None:
    fake = FakeDA()
    fake.run_stream = turn(*[("tool_result", {"id": f"demo-{n}", "output": "x" * 20001}) for n in range(2)])
    harness = make(fake, monkeypatch, max_file_bytes=30000)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert len(items(events, "file")) == 1
        assert "累计上限" in notices(events)
        assert sum(p.stat().st_size for p in tmp_path.iterdir()) == 20001
    finally:
        await harness.stop()


async def test_attachment_count_is_bounded(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(harness_module, "MAX_TURN_ATTACHMENTS", 2)
    fake = FakeDA()
    fake.run_stream = turn(*[("tool_result", {"id": f"demo-{n}", "output": "x" * 20001}) for n in range(5)])
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert len(items(events, "file")) == 2
        assert notices(events).count("数量上限") == 1
    finally:
        await harness.stop()


async def test_publish_failure_cleans_temporary_file(monkeypatch, tmp_path: Path) -> None:
    def fail_publish(*args):
        raise OSError("synthetic failure")
    monkeypatch.setattr(harness_module, "_publish", fail_publish)
    fake = FakeDA()
    fake.run_stream = turn(("tool_result", {"id": "demo", "output": "x" * 20001}))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert not items(events, "file") and list(tmp_path.iterdir()) == []
        assert "保存失败" in notices(events)
    finally:
        await harness.stop()


@pytest.mark.parametrize("kind", ["tool_result", "todo_update"])
async def test_invalid_unicode_attachment_is_visible_and_does_not_stop_turn(monkeypatch, tmp_path: Path, kind) -> None:
    data = ({"id": "synthetic-tool", "output": "x" * 20001 + "\ud800"} if kind == "tool_result" else
            {"todos": [{"id": f"synthetic-{n}", "content": "synthetic \ud800", "status": "pending"}
                       for n in range(205)]})
    # A JSON escape is legal on the wire even when its decoded string contains a lone surrogate.
    events = [("start", {"taskId": "task-1"}), (kind, data),
              ("done", {"status": "completed", "output": "synthetic final answer"})]
    fake = FakeDA()
    fake.run_stream = "".join(f"event: {name}\ndata: {json.dumps(value, ensure_ascii=True)}\n\n"
                              for name, value in events).encode("ascii")
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        result = await run_turn(harness)
        assert not items(result, "file") and list(tmp_path.iterdir()) == []
        assert "无效文本编码" in notices(result)
        assert items(result, "tool" if kind == "tool_result" else "todo")
        terminal = payloads(result, TurnLifecycleEvent)[-1]
        assert terminal.kind is TurnEventKind.FINISHED and terminal.result.final_output == "synthetic final answer"
    finally:
        await harness.stop()


async def test_short_output_does_not_create_an_attachment(monkeypatch, tmp_path: Path) -> None:
    existing = tmp_path / "synthetic-existing.txt"
    existing.write_text("unchanged")
    fake = FakeDA()
    fake.run_stream = turn(("tool_result", {"id": "demo", "output": "x" * 20000}))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert not items(events, "file") and list(tmp_path.iterdir()) == [existing]
        assert existing.read_text() == "unchanged"
    finally:
        await harness.stop()


async def test_replayed_event_is_retained_only_once(monkeypatch, tmp_path: Path) -> None:
    fake = FakeDA()
    event = sse([("tool_result", {"id": "demo", "output": "x" * 20001})], start_id=2)
    fake.run_stream = (sse([("start", {"taskId": "task-1"})]) + event + event
                       + sse([("done", {"status": "completed", "output": "ok"})], start_id=3))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert len(items(events, "file")) == 1
    finally:
        await harness.stop()


async def test_events_without_ids_do_not_reuse_a_previous_event_id(monkeypatch, tmp_path: Path) -> None:
    fake = FakeDA()
    fake.run_stream = turn(*[("tool_result", {"id": f"demo-{n}", "output": "x" * 20001}) for n in range(2)])
    fake.run_stream = b"\n".join(line for line in fake.run_stream.split(b"\n") if not line.startswith(b"id:"))
    harness = make(fake, monkeypatch)
    await harness.start(context(cwd=str(tmp_path)))
    try:
        events = await run_turn(harness)
        assert len(items(events, "file")) == 2
    finally:
        await harness.stop()


async def test_content_writer_observes_cancellation_between_chunks(tmp_path: Path) -> None:
    checks = 0
    def cancelled() -> bool:
        nonlocal checks
        checks += 1
        return checks > 1
    with pytest.raises(ContentCancelled):
        await write_content(tmp_path / "synthetic.part", FullContent("demo", ".txt", "demo", "text/plain", "x" * 50000),
                            100000, cancelled)
    assert (tmp_path / "synthetic.part").stat().st_size < 50000
