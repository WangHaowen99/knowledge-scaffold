"""Synthetic DA streams and controlled network timing for recovery and cancellation tests."""

import asyncio

import httpx
import pytest
from openjiuwen.harness_protocol import (
    OutputChannel,
    OutputEvent,
    OutputOperation,
    TurnEventKind,
    TurnLifecycleEvent,
    UsageUpdatedEvent,
)
from test_harness import TASK, TEXT_TURN, FakeDA, context, make, payloads, run_turn, sse


@pytest.mark.parametrize("replay", [
    [("done", {"status": "completed"})],
    [("done", {"status": "completed", "output": "你好"})],
    [("reconnect_done", {})],
])
async def test_terminal_replay_repairs_both_stream_and_result(monkeypatch, replay):
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:3])
    fake.status_payload = {"status": "completed", "output": "你好", "lastEventId": f"{TASK}-9"}
    fake.reconnect_stream = sse(replay, start_id=9)
    harness = make(fake, monkeypatch)
    await harness.start(context())
    try:
        events = await run_turn(harness)
        terminal = payloads(events, TurnLifecycleEvent)[-1]
        assert terminal.kind is TurnEventKind.FINISHED
        assert terminal.result.final_output == "你好"
        answers = [e for e in payloads(events, OutputEvent) if e.channel is OutputChannel.ANSWER]
        assert [(e.operation, e.content) for e in answers] == [
            (OutputOperation.DELTA, "你"), (OutputOperation.SNAPSHOT, "你好"),
        ]
        assert answers[0].output_id == answers[1].output_id
        # A second status request could race task eviction after the first snapshot.
        assert sum("/status/" in path for _, path, *_ in fake.calls) == 1
        assert sum(path.endswith("/run-stream") for _, path, *_ in fake.calls) == 1
    finally:
        await harness.stop()


@pytest.mark.parametrize("status", ["running", "completed"])
async def test_evicted_middle_delta_does_not_leave_an_unrepairable_suffix(monkeypatch, status):
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:3])
    fake.status_payload = {"status": status, "output": "你好呀"}
    original = fake.handler

    def handler(request):
        if "/stream/" in request.url.path:
            # A running task may have finished by the time replay reaches done.
            fake.status_payload = {"status": "completed", "output": "你好呀"}
        return original(request)

    monkeypatch.setattr(fake, "handler", handler)
    # Event 4 ("好") was evicted. The host can only append to the text it already showed.
    fake.reconnect_stream = sse([
        ("content_delta", {"delta": "呀", "turn": 0}),
        ("done", {"status": "completed"}),
    ], start_id=5)
    harness = make(fake, monkeypatch)
    await harness.start(context())
    try:
        events = await run_turn(harness)
        terminal = payloads(events, TurnLifecycleEvent)[-1]
        assert terminal.kind is TurnEventKind.FINISHED
        assert terminal.result.final_output == "你好呀"
        answers = [e for e in payloads(events, OutputEvent) if e.channel is OutputChannel.ANSWER]
        assert [(e.operation, e.content) for e in answers] == [
            (OutputOperation.DELTA, "你"), (OutputOperation.SNAPSHOT, "你好呀"),
        ]
        assert sum("/status/" in path for _, path, *_ in fake.calls) == (2 if status == "running" else 1)
    finally:
        await harness.stop()


async def test_matching_cursor_without_final_output_cannot_confirm_completion(monkeypatch):
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:3])
    fake.status_payload = {"status": "completed", "lastEventId": f"{TASK}-3"}
    fake.reconnect_stream = b"event: reconnect_done\ndata: {}\n\n"
    harness = make(fake, monkeypatch)
    await harness.start(context())
    try:
        terminal = payloads(await run_turn(harness), TurnLifecycleEvent)[-1]
        assert terminal.kind is TurnEventKind.FAILED
        assert terminal.result.error.code == "STREAM_INCOMPLETE"
    finally:
        await harness.stop()


@pytest.mark.parametrize("status", ["running", "completed"])
async def test_replay_from_start_does_not_repeat_deltas_usage_or_answers(monkeypatch, status):
    fake = FakeDA()
    # Both DA and LF may return the entire buffer for an unknown Last-Event-ID.
    prefix = [*TEXT_TURN[:3], TEXT_TURN[4], ("ask_user", {"question": "Synthetic choice?"})]
    fake.run_stream = sse(prefix)
    fake.status = status
    fake.reconnect_stream = sse([*prefix, TEXT_TURN[3], TEXT_TURN[-1]])
    harness = make(fake, monkeypatch)
    await harness.start(context())
    try:
        events = await run_turn(harness)
        assert payloads(events, TurnLifecycleEvent)[-1].result.final_output == "你好"
        answers = [e.content for e in payloads(events, OutputEvent) if e.channel is OutputChannel.ANSWER]
        assert answers == ["你", "好"]
        assert len(payloads(events, UsageUpdatedEvent)) == 1
        assert len(fake.posted("answer")) == 1
    finally:
        await harness.stop()


@pytest.mark.parametrize("phase", ["initial", "retry", "status"])
async def test_abort_during_lookup_never_starts_or_reconnects_task(monkeypatch, phase):
    fake = FakeDA()
    entered, release = asyncio.Event(), asyncio.Event()
    original = fake.handler
    if phase == "status":
        fake.run_stream = sse(TEXT_TURN[:3])
        fake.status_payload = {"status": "completed", "output": "你好"}
        fake.reconnect_stream = sse(TEXT_TURN[3:], start_id=4)
    elif phase == "retry":
        fake.run_stream = [sse([TEXT_TURN[0], ("error", {"code": "ENGINE_BUSY"}),
                                ("done", {"status": "failed"})]), sse(TEXT_TURN)]
    else:
        fake.run_stream = sse(TEXT_TURN)

    async def handler(request: httpx.Request):
        path = request.url.path
        if phase == "status":
            block = "/status/" in path
        else:
            retried = any(p.endswith("/run-stream") for _, p, *_ in fake.calls)
            block = path.endswith("/knowledge-context") and (phase == "initial" or retried)
        if block:
            entered.set()
            await release.wait()
        return original(request)

    monkeypatch.setattr(fake, "handler", handler)
    harness = make(fake, monkeypatch, kb_gateway_url="https://service.example.net", busy_poll_s=0.01)
    await harness.start(context())
    try:
        pending = asyncio.create_task(run_turn(harness))
        await asyncio.wait_for(entered.wait(), timeout=2)
        await harness.abort()
        release.set()
        events = await asyncio.wait_for(pending, timeout=2)
        assert sum(path.endswith("/run-stream") for _, path, *_ in fake.calls) == int(phase != "initial")
        assert not any("/stream/" in path for _, path, *_ in fake.calls)
        assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.ABORTED
    finally:
        release.set()
        await harness.stop()


async def test_replayed_busy_failure_does_not_submit_another_task(monkeypatch):
    fake = FakeDA()
    fake.run_stream = [sse(TEXT_TURN[:1]), sse(TEXT_TURN)]
    fake.status = "failed"
    fake.reconnect_stream = sse([
        ("error", {"code": "ENGINE_BUSY", "message": "synthetic busy"}),
        ("done", {"status": "failed"}),
    ], start_id=2)
    harness = make(fake, monkeypatch, busy_poll_s=0.01)
    await harness.start(context())
    try:
        terminal = payloads(await run_turn(harness), TurnLifecycleEvent)[-1]
        assert terminal.kind is TurnEventKind.FAILED
        assert terminal.result.error.code == "ENGINE_BUSY"
        assert sum(path.endswith("/run-stream") for _, path, *_ in fake.calls) == 1
    finally:
        await harness.stop()


async def test_finished_task_replay_does_not_answer_historical_question(monkeypatch):
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:1])
    fake.status = "completed"
    fake.reconnect_stream = sse([
        ("ask_user", {"question": "Synthetic choice?"}), TEXT_TURN[-1],
    ], start_id=2)
    harness = make(fake, monkeypatch)
    await harness.start(context())
    try:
        terminal = payloads(await run_turn(harness), TurnLifecycleEvent)[-1]
        assert terminal.result.final_output == "你好"
        assert not fake.posted("answer")
    finally:
        await harness.stop()


async def test_late_cancel_response_does_not_disarm_next_turn_deadline(monkeypatch):
    fake = FakeDA()
    original = fake.handler
    ready = [asyncio.Event(), asyncio.Event()]
    finish = [asyncio.Event(), asyncio.Event()]
    cancel_sent, release_cancel = asyncio.Event(), asyncio.Event()

    async def stream(index):
        yield sse([("start", {"taskId": f"task-{index}"})])
        ready[index].set()
        await finish[index].wait()
        yield sse([("done", {"status": "cancelled"})], start_id=2)

    async def handler(request: httpx.Request):
        if request.url.path.endswith("/cancel/task-0"):
            cancel_sent.set()
            await release_cancel.wait()
        return original(request)

    fake.run_stream = [stream(0), stream(1)]
    monkeypatch.setattr(fake, "handler", handler)
    harness = make(fake, monkeypatch, abort_wait_s=10)
    await harness.start(context())
    try:
        first = asyncio.create_task(run_turn(harness))
        await asyncio.wait_for(ready[0].wait(), 2)
        cancel = asyncio.create_task(harness.abort())
        await asyncio.wait_for(cancel_sent.wait(), 2)
        finish[0].set()
        await asyncio.wait_for(first, 2)

        second = asyncio.create_task(run_turn(harness))
        await asyncio.wait_for(ready[1].wait(), 2)
        await harness.abort()
        deadline = harness._abort_timer
        release_cancel.set()
        await asyncio.wait_for(cancel, 2)
        assert deadline is not None and harness._abort_timer is deadline
        assert not deadline.done()
        finish[1].set()
        events = await asyncio.wait_for(second, 2)
        assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.ABORTED
        assert harness._abort_timer is None
    finally:
        release_cancel.set()
        for done in finish:
            done.set()
        await harness.stop()
