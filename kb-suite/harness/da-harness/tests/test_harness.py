# Tests intentionally inspect internal state and error paths.
# pylint: disable=protected-access
"""DeepAnalyzeHarness against a fake DA engine (httpx.MockTransport)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx
import pytest
from openjiuwen.harness_protocol import (
    DeliveryMode,
    HarnessContext,
    HarnessInput,
    HarnessState,
    HostCapability,
    InteractionResponseStatus,
    ItemEventKind,
    ItemLifecycleEvent,
    OutputChannel,
    OutputEvent,
    ProviderEvent,
    ResumePolicy,
    ToolApprovalDecision,
    ToolApprovalResponse,
    TurnEventKind,
    TurnLifecycleEvent,
    UsageUpdatedEvent,
    UserInputResponse,
)
from openjiuwen.harness_providers.base import ProviderStartupError

from deepanalyze_harness import DeepAnalyzeConfig, DeepAnalyzeHarness, DeepAnalyzeHarnessProvider

TASK = "task-1"


def sse(events: list[tuple[str, dict[str, Any]]], *, start_id: int = 1) -> bytes:
    out = []
    for offset, (name, data) in enumerate(events):
        out.append(f"id: {TASK}-{start_id + offset}\nevent: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n")
    return "".join(out).encode()


class FakeDA:
    def __init__(self) -> None:
        self.run_body: bytes = b""
        self.calls: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []
        self.run_stream: Any = b""
        self.reconnect_stream: Any = b""
        self.reconnect_status: int = 200
        self.status = "running"
        self.status_payload: dict[str, Any] | None = None
        # onto-hub's session context: None = not there (404)
        self.session_context: dict[str, Any] | None = None
        self.knowledge_context: dict[str, Any] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, request.url.path, body, dict(request.headers)))
        path = request.url.path
        if path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        if path.endswith("/run-stream"):
            stream = self.run_stream.pop(0) if isinstance(self.run_stream, list) else self.run_stream
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)
        if path.startswith("/api/agents/stream/"):
            if self.reconnect_status >= 400:
                return httpx.Response(self.reconnect_status, json={"error": "stream unavailable"})
            stream = self.reconnect_stream.pop(0) if isinstance(self.reconnect_stream, list) else self.reconnect_stream
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)
        if path.startswith("/api/agents/status/"):
            payload = dict(self.status_payload) if self.status_payload is not None else {"taskId": TASK, "status": self.status}
            return httpx.Response(200, json=payload)
        if path.startswith(("/api/agents/answer/", "/api/agents/cancel/", "/api/agents/inject/")):
            return httpx.Response(200, json={"taskId": TASK, "status": "ok"})
        if path.startswith("/v1/sessions/") and path.endswith("/knowledge-context"):
            return httpx.Response(404) if self.knowledge_context is None else httpx.Response(200, json=self.knowledge_context)
        if path.startswith("/v1/sessions/") and path.endswith("/context"):
            if self.session_context is None:
                return httpx.Response(404)
            return httpx.Response(200, json=self.session_context)
        if path == "/v1/kbs":
            return httpx.Response(200, json={"items": [{"id": "kb-a", "name": "A"}, {"id": "kb-b", "name": "B"}]})
        return httpx.Response(404)

    def posted(self, kind: str) -> list[dict[str, Any]]:
        return [body for method, path, body, _ in self.calls if method == "POST" and f"/{kind}/" in path]


class Handler:
    def __init__(self, user_answer: Any = "蓝色", decision: ToolApprovalDecision = ToolApprovalDecision.ALLOW,
                 status: InteractionResponseStatus = InteractionResponseStatus.COMPLETED) -> None:
        self.requests: list[Any] = []
        self.user_answer, self.decision, self.status = user_answer, decision, status

    async def handle(self, request: Any) -> Any:
        self.requests.append(request)
        if type(request).__name__ == "ToolApprovalRequest":
            return ToolApprovalResponse(request_id=request.request_id, decision=self.decision)
        return UserInputResponse(request_id=request.request_id, status=self.status, content=self.user_answer)

    async def cancel(self, request_id: str, **_: Any) -> None:
        pass


def make(fake: FakeDA, monkeypatch: pytest.MonkeyPatch, **config: Any) -> DeepAnalyzeHarness:
    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    monkeypatch.delenv("ONTOHUB_URL", raising=False)
    cfg = DeepAnalyzeConfig.from_mapping({"base_url": "https://da.example.com", "tenant_id": "t1", "kb_ids": ["kb1"],
                                          "reconnect_backoff_s": 0.01, "abort_wait_s": 0.5, **config})
    return DeepAnalyzeHarness(cfg, transport=httpx.MockTransport(fake.handler))


def context(handler: Any = None, **kw: Any) -> HarnessContext:
    caps = frozenset({HostCapability.USER_INPUT, HostCapability.TOOL_APPROVAL}) if handler else frozenset()
    return HarnessContext(agent_name="t", agent_id=kw.pop("agent_id", "agent-t"),
                          host_session_id=kw.pop("host_session_id", "host-1"),
                          system_prompt=kw.pop("system_prompt", ""), host_capabilities=caps, interactions=handler,
                          **kw)


async def run_turn(harness: DeepAnalyzeHarness, text: str = "hi") -> list[Any]:
    receipt = await harness.send(HarnessInput(content=text))
    return [event async for event in harness.turn_events(receipt.turn_id)]


def payloads(events: list[Any], kind: type) -> list[Any]:
    return [e.event for e in events if isinstance(e.event, kind)]


TEXT_TURN = [
    ("start", {"taskId": TASK}),
    ("content_start", {"turn": 0}),
    ("content_delta", {"delta": "你", "turn": 0}),
    ("content_delta", {"delta": "好", "turn": 0}),
    ("turn_usage", {"turn": 0, "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}}),
    ("turn", {"turn": 0}),
    ("content", {"content": "你好"}),
    ("complete", {"output": "你好", "toolCalls": []}),
    ("done", {"status": "completed", "output": "你好"}),
]


async def test_the_knowledge_bases_picked_for_the_session_scope_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONTOHUB_AGENT_KEY", "hub-key")
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    fake.session_context = {"kbs": [{"kb_id": "kb-x", "name": "X", "folder": {"path": "a", "name": "a"}},
                                    {"kb_id": "kb-x", "name": "X"}, {"kb_id": "kb-y", "name": "Y"}]}
    harness = make(fake, monkeypatch, hub_url="https://hub.example.com/")
    await harness.start(context(host_session_id="host 1"))
    await run_turn(harness, "分析一下")
    asked = [headers for method, path, _, headers in fake.calls if path == "/v1/sessions/host 1/context"]
    assert len(asked) == 1 and asked[0]["authorization"] == "Bearer hub-key"
    run_body = next(body for method, path, body, _ in fake.calls if path.endswith("/run-stream"))
    assert run_body["scope"] == {"kbIds": ["kb-x", "kb-y"]}


async def test_without_picks_the_turn_keeps_its_configured_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    harness = make(fake, monkeypatch, hub_url="https://hub.example.com")  # onto-hub answers 404
    await harness.start(context())
    await run_turn(harness)
    run_body = next(body for method, path, body, _ in fake.calls if path.endswith("/run-stream"))
    assert run_body["scope"] == {"kbIds": ["kb1"]}


async def test_independent_gateway_selection_scopes_turn_without_ontology(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KBS_MCP_KEY", "synthetic-key")
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    fake.knowledge_context = {"kbs": [{"kb_id": "kb-picked"}, {"kb_id": "kb-picked"}]}
    harness = make(fake, monkeypatch, kb_gateway_url="https://gateway.example.org", kb_catalog_key_env="KBS_MCP_KEY")
    await harness.start(context())
    await run_turn(harness)
    run = next(body for _, path, body, _ in fake.calls if path.endswith("/run-stream"))
    assert run["scope"] == {"kbIds": ["kb-picked"]}
    asked = [headers for _, path, _, headers in fake.calls if path.endswith("/knowledge-context")]
    assert len(asked) == 1 and asked[0]["authorization"] == "Bearer synthetic-key"
    assert not any(path.endswith("/context") for _, path, _, _ in fake.calls)
    await harness.stop()


async def test_explicit_empty_gateway_context_does_not_revive_legacy_picks(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    fake.knowledge_context = {"kbs": []}
    fake.session_context = {"kbs": [{"kb_id": "old-kb"}]}
    harness = make(fake, monkeypatch, kb_gateway_url="https://gateway.example.org", hub_url="https://hub.example.org")
    await harness.start(context())
    await run_turn(harness)
    run = next(body for _, path, body, _ in fake.calls if path.endswith("/run-stream"))
    assert run["scope"] == {"kbIds": []}
    assert not any(path.endswith("/context") for _, path, _, _ in fake.calls)
    await harness.stop()


async def test_missing_gateway_context_can_read_legacy_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    fake.session_context = {"kbs": [{"kb_id": "old-kb"}]}
    harness = make(fake, monkeypatch, kb_gateway_url="https://gateway.example.org", hub_url="https://hub.example.org")
    await harness.start(context())
    await run_turn(harness)
    run = next(body for _, path, body, _ in fake.calls if path.endswith("/run-stream"))
    assert run["scope"] == {"kbIds": ["old-kb"]}
    assert any(path.endswith("/knowledge-context") for _, path, _, _ in fake.calls)
    assert any(path.endswith("/context") for _, path, _, _ in fake.calls)
    await harness.stop()


async def test_main_task_session_without_picked_kbs_does_not_fall_back_to_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    harness = make(
        fake,
        monkeypatch,
        kb_ids=(),
        kb_catalog_url="https://gateway.example.org/v1/kbs",
        kb_gateway_url="https://gateway.example.org",
    )
    await harness.start(context(agent_id="external_harness:deepanalyze:deepanalyze"))
    await run_turn(harness)
    run = next(body for _, path, body, _ in fake.calls if path.endswith("/run-stream"))
    assert run["scope"] == {"kbIds": []}
    assert not any(path == "/v1/kbs" for _, path, _, _ in fake.calls)
    await harness.stop()


async def test_main_task_session_with_picked_kbs_uses_picked_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    fake.knowledge_context = {"kbs": [{"kb_id": "kb-picked"}]}
    harness = make(
        fake,
        monkeypatch,
        kb_ids=(),
        kb_catalog_url="https://gateway.example.org/v1/kbs",
        kb_gateway_url="https://gateway.example.org",
    )
    await harness.start(context(agent_id="external_harness:deepanalyze:deepanalyze"))
    await run_turn(harness)
    run = next(body for _, path, body, _ in fake.calls if path.endswith("/run-stream"))
    assert run["scope"] == {"kbIds": ["kb-picked"]}
    await harness.stop()


async def test_text_turn_maps_outputs_usage_and_result(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    harness = make(fake, monkeypatch)
    await harness.start(context())
    assert harness.state is HarnessState.IDLE
    events = await run_turn(harness, "打个招呼")
    lifecycle = payloads(events, TurnLifecycleEvent)
    assert [e.kind for e in lifecycle] == [TurnEventKind.STARTED, TurnEventKind.FINISHED]
    deltas = [e for e in payloads(events, OutputEvent) if e.channel is OutputChannel.ANSWER]
    assert "".join(str(e.content) for e in deltas if e.operation.value == "delta") == "你好"
    assert payloads(events, UsageUpdatedEvent)[0].usage.total_tokens == 12
    steps = [e for e in payloads(events, ItemLifecycleEvent) if e.item_type == "step"]
    assert steps and steps[0].kind is ItemEventKind.COMPLETED
    result = lifecycle[-1].result
    assert result.final_output == "你好" and result.usage.total_tokens == 12 and result.duration_ms is not None
    run_body = fake.calls[1][2]
    assert run_body["scope"] == {"kbIds": ["kb1"]} and run_body["sessionId"] == "t1:host-1"
    headers = fake.calls[1][3]
    assert headers["x-engine-secret"] == "s3cret" and headers["x-da-tenant-id"] == "t1"
    checkpoint = await harness.export_checkpoint()
    assert checkpoint.data["da_session_id"] == "t1:host-1" and checkpoint.data["last_task_id"] == TASK
    assert "s3cret" not in json.dumps(dict(checkpoint.data))
    await harness.stop()
    assert harness.state is HarnessState.TERMINATED


async def test_tool_items_and_unknown_events(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("tool_call", {"id": "c1", "toolName": "kb_search", "input": {"query": "油泵"}}),
        ("tool_result", {"id": "c1", "toolName": "kb_search", "output": "[]"}),
        ("todo_update", {"items": [1]}),
        ("done", {"status": "completed", "output": "ok"}),
    ])
    harness = make(fake, monkeypatch)
    await harness.start(context())
    events = await run_turn(harness)
    tools = [e for e in events if isinstance(e.event, ItemLifecycleEvent) and e.event.item_type == "tool"]
    assert [t.event.kind for t in tools] == [ItemEventKind.STARTED, ItemEventKind.COMPLETED]
    assert tools[0].item_id == tools[1].item_id == f"{TASK}:0:c1"
    assert tools[0].event.data["name"] == "kb_search" and tools[1].event.data["tool_name"] == "kb_search"
    assert [p.event_type for p in payloads(events, ProviderEvent)] == ["todo_update"]
    await harness.stop()


async def test_ask_user_with_several_questions_asks_each_with_its_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"question": "", "options": [], "kind": "question", "toolCallId": "ask-2", "taskId": TASK,
                      "questions": [{"question": "哪一年？", "options": ["2024", "2025"]},
                                    {"question": "哪个范围？", "options": ["全球", "国内"]}]}),
        ("done", {"status": "completed", "output": "好的"}),
    ])
    handler = Handler()
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    await run_turn(harness)
    assert [request.prompt for request in handler.requests] == ["第 1/2 题：哪一年？", "第 2/2 题：哪个范围？"]
    assert [request.choices for request in handler.requests] == [("2024", "2025"), ("全球", "国内")]
    assert [request.request_id for request in handler.requests] == [f"{TASK}:0:ask:1:q:1", f"{TASK}:0:ask:1:q:2"]
    assert fake.posted("answer") == [{"answer": "1. 蓝色\n2. 蓝色", "toolCallId": "ask-2"}]
    await harness.stop()


async def test_ask_user_option_objects_show_their_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"question": "整段", "options": [], "kind": "question", "toolCallId": "ask-3", "taskId": TASK,
                      "multiQuestion": True,
                      "questions": [{"question": "哪一年？",
                                     "options": [{"label": "2024"}, {"label": "2025", "description": "最新"}]},
                                    {"question": "哪个范围？", "options": [{"label": "全球"}, {"label": "国内"}]}]}),
        ("done", {"status": "completed", "output": "好的"}),
    ])
    handler = Handler()
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    await run_turn(harness)
    assert [request.choices for request in handler.requests] == [("2024", "2025"), ("全球", "国内")]
    await harness.stop()


async def test_ask_user_routes_through_host_and_bumps_segment(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"question": "你喜欢什么颜色？", "options": ["红", "蓝色"], "kind": "question",
                      "toolCallId": "ask-1", "taskId": TASK}),
        ("tool_call", {"id": "c1", "toolName": "expand", "input": {}}),
        ("tool_result", {"id": "c1", "toolName": "expand", "output": "x"}),
        ("done", {"status": "completed", "output": "COLOR: 蓝色"}),
    ])
    handler = Handler()
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    events = await run_turn(harness)
    assert handler.requests[0].prompt == "你喜欢什么颜色？" and handler.requests[0].choices == ("红", "蓝色")
    assert fake.posted("answer") == [{"answer": "蓝色", "toolCallId": "ask-1"}]
    tool = next(e for e in events if isinstance(e.event, ItemLifecycleEvent) and e.event.item_type == "tool")
    assert tool.item_id == f"{TASK}:1:c1"
    assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
    await harness.stop()


async def test_ask_user_tool_result_closes_the_call_opened_before_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # DA reports the ask_user result after the resume and restarts tool numbering,
    # so a fresh call in the new segment can reuse the same DA id.
    ask_id = f"{TASK}-tc-0-0-ask_user"
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("tool_call", {"id": ask_id, "toolName": "ask_user", "input": {}}),
        ("ask_user", {"question": "哪个子系统？", "options": ["润滑油", "冷却水"], "kind": "question",
                      "toolCallId": ask_id, "taskId": TASK}),
        ("tool_result", {"id": ask_id, "toolName": "ask_user", "output": "冷却水"}),
        ("tool_call", {"id": f"{TASK}-tc-0-0-expand", "toolName": "expand", "input": {}}),
        ("tool_result", {"id": f"{TASK}-tc-0-0-expand", "toolName": "expand", "output": "x"}),
        ("done", {"status": "completed", "output": "ok"}),
    ])
    harness = make(fake, monkeypatch)
    await harness.start(context(Handler()))
    events = await run_turn(harness)
    tools = [(e.item_id, e.event.kind) for e in events
             if isinstance(e.event, ItemLifecycleEvent) and e.event.item_type == "tool"]
    assert tools == [
        (f"{TASK}:0:{ask_id}", ItemEventKind.STARTED),
        (f"{TASK}:0:{ask_id}", ItemEventKind.COMPLETED),
        (f"{TASK}:1:{TASK}-tc-0-0-expand", ItemEventKind.STARTED),
        (f"{TASK}:1:{TASK}-tc-0-0-expand", ItemEventKind.COMPLETED),
    ]
    await harness.stop()


async def test_declined_question_cancels_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"question": "继续吗？", "kind": "question", "toolCallId": "ask-1"}),
        ("done", {"status": "cancelled"}),
    ])
    harness = make(fake, monkeypatch)
    await harness.start(context(Handler(status=InteractionResponseStatus.DECLINED)))
    events = await run_turn(harness)
    assert fake.posted("cancel") and not fake.posted("answer")
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.ABORTED and terminal.result.termination is not None
    await harness.stop()


async def test_approval_shows_the_arguments_of_the_call_it_is_about(monkeypatch: pytest.MonkeyPatch) -> None:
    # DA's question carries the tool name and a call id of another numbering; the arguments
    # come from the open tool_call of that tool (the oldest one not asked about yet)
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("tool_call", {"id": "da-tc-1", "toolName": "write_file", "input": {"path": "a.md", "content": "甲"}}),
        ("tool_call", {"id": "da-tc-2", "toolName": "write_file", "input": {"path": "b.md", "content": "乙"}}),
        ("ask_user", {"question": "Tool `write_file` requires permission", "kind": "permission_confirm",
                      "toolName": "write_file", "toolCallId": "call_x1"}),
        ("ask_user", {"question": "Tool `write_file` requires permission", "kind": "permission_confirm",
                      "toolName": "write_file", "toolCallId": "call_x2"}),
        ("tool_call", {"id": "da-tc-3", "toolName": "bash", "input": {"command": "ls"}}),
        ("tool_result", {"id": "da-tc-3", "toolName": "bash", "output": "ok"}),
        ("ask_user", {"question": "Tool `bash` requires permission", "kind": "permission_confirm",
                      "toolName": "bash", "toolCallId": "call_x3"}),
        ("done", {"status": "completed", "output": "done"}),
    ])
    handler = Handler(decision=ToolApprovalDecision.ALLOW)
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    await run_turn(harness)
    assert [r.arguments for r in handler.requests] == [
        {"path": "a.md", "content": "甲"}, {"path": "b.md", "content": "乙"}, {}]
    await harness.stop()


async def test_permission_confirm_maps_to_tool_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"question": "允许执行 bash 吗？", "kind": "permission_confirm", "toolName": "bash",
                      "toolCallId": "tc-9", "options": ["允许", "拒绝"]}),
        ("done", {"status": "completed", "output": "done"}),
    ])
    handler = Handler(decision=ToolApprovalDecision.DENY)
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    await run_turn(harness)
    assert type(handler.requests[0]).__name__ == "ToolApprovalRequest"
    assert handler.requests[0].tool_name == "bash" and handler.requests[0].call_id == "tc-9"
    assert fake.posted("answer") == [{"answer": "拒绝", "toolCallId": "tc-9"}]
    await harness.stop()


async def test_without_host_interactions_questions_continue_and_permissions_deny(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"question": "q?", "kind": "question", "toolCallId": "a1"}),
        ("ask_user", {"question": "允许？", "kind": "permission_confirm", "toolCallId": "a2", "toolName": "bash"}),
        ("done", {"status": "completed", "output": "ok"}),
    ])
    harness = make(fake, monkeypatch)
    await harness.start(context())
    await run_turn(harness)
    answers = fake.posted("answer")
    assert answers[0]["toolCallId"] == "a1" and "无法向用户提问" in answers[0]["answer"]
    assert answers[1] == {"answer": "拒绝", "toolCallId": "a2"}
    await harness.stop()


async def test_reconnects_with_last_event_id(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:3])  # ends after ids 1..3, no done
    fake.reconnect_stream = sse(TEXT_TURN[3:], start_id=4)
    harness = make(fake, monkeypatch)
    await harness.start(context())
    events = await run_turn(harness)
    reconnect = [c for c in fake.calls if c[1] == f"/api/agents/stream/{TASK}"]
    assert reconnect and reconnect[0][3]["last-event-id"] == f"{TASK}-3"
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FINISHED and terminal.result.final_output == "你好"
    await harness.stop()


async def test_completed_task_disconnect_replays_remaining_events_without_duplication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:3])  # start, content_start, delta("你")
    fake.reconnect_stream = sse(TEXT_TURN[3:], start_id=4)
    fake.status_payload = {"taskId": TASK, "status": "completed", "output": "你好", "lastEventId": f"{TASK}-9"}
    harness = make(fake, monkeypatch)
    await harness.start(context())
    events = await run_turn(harness)
    reconnect = [c for c in fake.calls if c[1] == f"/api/agents/stream/{TASK}"]
    assert len(reconnect) == 1 and reconnect[0][3]["last-event-id"] == f"{TASK}-3"
    assert sum(1 for c in fake.calls if c[1].endswith("/run-stream")) == 1
    deltas = [
        str(e.content) for e in payloads(events, OutputEvent)
        if e.channel is OutputChannel.ANSWER and e.operation.value == "delta"
    ]
    assert deltas == ["你", "好"]
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FINISHED and terminal.result.final_output == "你好"
    await harness.stop()


async def test_completed_task_disconnect_after_start_recovers_via_replay_or_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Case 1: disconnect right after start, recover via replay
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:1])  # only start
    fake.reconnect_stream = sse(TEXT_TURN[1:], start_id=2)
    fake.status_payload = {"taskId": TASK, "status": "completed", "output": "你好", "lastEventId": f"{TASK}-9"}
    harness = make(fake, monkeypatch)
    await harness.start(context())
    events = await run_turn(harness)
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FINISHED and terminal.result.final_output == "你好"
    assert sum(1 for c in fake.calls if c[1].endswith("/run-stream")) == 1
    await harness.stop()

    # Case 2: replay unavailable (404), reconcile from status snapshot output
    fake2 = FakeDA()
    fake2.run_stream = sse(TEXT_TURN[:3])  # only "你"
    fake2.reconnect_status = 404
    fake2.status_payload = {"taskId": TASK, "status": "completed", "output": "你好", "lastEventId": f"{TASK}-9"}
    harness2 = make(fake2, monkeypatch)
    await harness2.start(context())
    events2 = await run_turn(harness2)
    terminal2 = payloads(events2, TurnLifecycleEvent)[-1]
    assert terminal2.kind is TurnEventKind.FINISHED and terminal2.result.final_output == "你好"
    snapshots = [
        str(e.content) for e in payloads(events2, OutputEvent)
        if e.channel is OutputChannel.ANSWER and e.operation.value == "snapshot"
    ]
    assert snapshots == ["你好"]
    assert sum(1 for c in fake2.calls if c[1].endswith("/run-stream")) == 1
    await harness2.stop()


async def test_completed_task_disconnect_fails_when_completeness_cannot_be_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN[:3])  # only "你" (ids 1..3)
    fake.reconnect_stream = b"event: reconnect_done\ndata: {}\n\n"  # replay had no remaining events/done
    fake.status_payload = {"taskId": TASK, "status": "completed", "lastEventId": f"{TASK}-9"}  # no output snapshot
    harness = make(fake, monkeypatch)
    await harness.start(context())
    events = await run_turn(harness)
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FAILED
    assert terminal.result.error is not None and terminal.result.error.code == "STREAM_INCOMPLETE"
    assert sum(1 for c in fake.calls if c[1].endswith("/run-stream")) == 1
    await harness.stop()


async def test_failed_and_cancelled_task_disconnect_preserve_terminal_status_and_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Failed task keeps FAILED and recovers error message from replay or snapshot without rerunning
    fake_fail = FakeDA()
    fake_fail.run_stream = sse([("start", {"taskId": TASK}), ("tool_call", {"id": "c1", "toolName": "kb_search", "input": {}})])
    fake_fail.reconnect_status = 404
    fake_fail.status_payload = {"taskId": TASK, "status": "failed", "error": "model timeout"}
    harness_fail = make(fake_fail, monkeypatch)
    await harness_fail.start(context())
    events_fail = await run_turn(harness_fail)
    terminal_fail = payloads(events_fail, TurnLifecycleEvent)[-1]
    assert terminal_fail.kind is TurnEventKind.FAILED
    assert terminal_fail.result.error is not None and "model timeout" in terminal_fail.result.error.message
    assert sum(1 for c in fake_fail.calls if c[1].endswith("/run-stream")) == 1
    await harness_fail.stop()

    # Cancelled task keeps ABORTED without rerunning
    fake_cancel = FakeDA()
    fake_cancel.run_stream = sse([("start", {"taskId": TASK})])
    fake_cancel.reconnect_status = 404
    fake_cancel.status_payload = {"taskId": TASK, "status": "cancelled"}
    harness_cancel = make(fake_cancel, monkeypatch)
    await harness_cancel.start(context())
    events_cancel = await run_turn(harness_cancel)
    terminal_cancel = payloads(events_cancel, TurnLifecycleEvent)[-1]
    assert terminal_cancel.kind is TurnEventKind.ABORTED
    assert sum(1 for c in fake_cancel.calls if c[1].endswith("/run-stream")) == 1
    await harness_cancel.stop()


async def test_abort_cancels_and_ends_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    cancelled = asyncio.Event()
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/agents/cancel/"):
            cancelled.set()
        return original(request)

    async def slow_stream():
        yield sse(TEXT_TURN[:3])
        await cancelled.wait()
        yield sse([("done", {"status": "cancelled"})], start_id=4)

    fake.run_stream = slow_stream()
    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    harness = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({"base_url": "https://da.example.com", "tenant_id": "t1"}),
        transport=httpx.MockTransport(handler),
    )
    await harness.start(context())
    receipt = await harness.send(HarnessInput(content="long"))
    events = []
    async for event in harness.turn_events(receipt.turn_id):
        events.append(event)
        if isinstance(event.event, OutputEvent) and not cancelled.is_set():
            await harness.abort()
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.ABORTED and fake.posted("cancel")
    assert harness.state is HarnessState.IDLE
    await harness.stop()


async def test_abort_during_busy_retry_wait_does_not_submit_second_run(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    first_returned = asyncio.Event()
    original = fake.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/run-stream") and not first_returned.is_set():
            first_returned.set()
            body = json.loads(request.content) if request.content else {}
            fake.calls.append((request.method, request.url.path, body, dict(request.headers)))
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse([
                    ("start", {"taskId": TASK}),
                    ("error", {"code": "ENGINE_BUSY", "message": "Conversation busy"}),
                    ("done", {"status": "failed"}),
                ]),
            )
        return original(request)

    fake.run_stream = sse(TEXT_TURN)
    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    harness = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "busy_poll_s": 5.0,
            "busy_retry_s": 30.0,
            "abort_wait_s": 0.2,
        }),
        transport=httpx.MockTransport(handler),
    )
    await harness.start(context())
    receipt = await harness.send(HarnessInput(content="retry-me"))
    await asyncio.wait_for(first_returned.wait(), timeout=2.0)
    await asyncio.sleep(0.05)  # allow first _run_task to finish and enter busy wait
    await harness.abort()
    events = [event async for event in harness.turn_events(receipt.turn_id)]
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.ABORTED
    assert sum(1 for _, path, _, _ in fake.calls if path.endswith("/run-stream")) == 1
    assert harness._abort_timer is None
    await harness.stop()


async def test_abort_on_failed_first_turn_does_not_close_next_turn_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    first_in_flight = asyncio.Event()
    release_first = asyncio.Event()
    run_count = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal run_count
        body = json.loads(request.content) if request.content else {}
        fake.calls.append((request.method, request.url.path, body, dict(request.headers)))
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        if request.url.path.endswith("/run-stream"):
            run_count += 1
            if run_count == 1:
                first_in_flight.set()
                await release_first.wait()
                return httpx.Response(400, json={"error": "bad request"})

            async def second_stream():
                yield sse(TEXT_TURN[:3])
                await asyncio.sleep(0.35)
                yield sse(TEXT_TURN[3:], start_id=4)

            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=second_stream())
        if request.url.path.startswith("/api/agents/status/"):
            return httpx.Response(200, json={"taskId": TASK, "status": "completed", "output": "你好"})
        return httpx.Response(200, json={"status": "ok"})

    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    harness = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "abort_wait_s": 0.15,
        }),
        transport=httpx.MockTransport(handler),
    )
    await harness.start(context())

    first = await harness.send(HarnessInput(content="turn-1"))
    await asyncio.wait_for(first_in_flight.wait(), timeout=2.0)
    await harness.abort()
    release_first.set()
    first_events = [event async for event in harness.turn_events(first.turn_id)]
    assert payloads(first_events, TurnLifecycleEvent)[-1].kind in (TurnEventKind.FAILED, TurnEventKind.ABORTED)
    assert harness._abort_timer is None

    second_events = await run_turn(harness, "turn-2")
    terminal = payloads(second_events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FINISHED
    assert terminal.result.final_output == "你好"
    assert not any(path.startswith("/api/agents/status/") for _, path, _, _ in fake.calls)
    assert not any(path.startswith("/api/agents/stream/") for _, path, _, _ in fake.calls)
    await harness.stop()


async def test_abort_on_network_error_leaves_no_dangling_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        in_flight.set()
        await release.wait()
        raise httpx.ConnectError("network down")

    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    harness = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "abort_wait_s": 0.15,
        }),
        transport=httpx.MockTransport(handler),
    )
    await harness.start(context())
    receipt = await harness.send(HarnessInput(content="net-err"))
    await asyncio.wait_for(in_flight.wait(), timeout=2.0)
    await harness.abort()
    release.set()
    events = [event async for event in harness.turn_events(receipt.turn_id)]
    assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.ABORTED
    assert harness._abort_timer is None
    await harness.stop()


async def test_follow_up_and_steer(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    harness = make(fake, monkeypatch)
    await harness.start(context())
    first = await harness.send(HarnessInput(content="a"))
    second = await harness.send(HarnessInput(content="b"))
    assert second.accepted_mode is DeliveryMode.FOLLOW_UP
    for receipt in (first, second):
        events = [e async for e in harness.turn_events(receipt.turn_id)]
        assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
    await harness.stop()


async def test_steer_hook_takes_the_receipt_message_id(monkeypatch: pytest.MonkeyPatch) -> None:
    # Newer openjiuwen passes the receipt's message_id to _steer; older ones do not.
    fake = FakeDA()
    harness = make(fake, monkeypatch)
    await harness.start(context())
    harness._task_id = TASK  # noqa: SLF001 - a task is running
    await harness._steer(None, HarnessInput(content="补充"), message_id="message-1")  # noqa: SLF001
    await harness._steer(None, HarnessInput(content="再补充"))  # noqa: SLF001
    assert fake.posted("inject") == [{"message": "补充"}, {"message": "再补充"}]
    await harness.stop()


async def test_resume_uses_checkpoint_session(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    first = make(fake, monkeypatch, session_prefix="p-")
    await first.start(context(host_session_id="h-9"))
    await run_turn(first)
    checkpoint = await first.export_checkpoint()
    await first.stop()
    fake.run_stream = sse(TEXT_TURN)
    second = make(fake, monkeypatch)
    await second.start(context(host_session_id="h-9", resume_policy=ResumePolicy.REQUIRE_RESUME,
                               checkpoint=checkpoint))
    assert second.provider_session_id == "t1:p-h-9"
    await second.stop()
    third = make(fake, monkeypatch)
    with pytest.raises(ProviderStartupError):
        await third.start(context(host_session_id=str(uuid.uuid4()), resume_policy=ResumePolicy.REQUIRE_RESUME))


async def test_engine_busy_is_retried_before_output(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = [
        sse([("start", {"taskId": TASK}),
             ("error", {"code": "ENGINE_BUSY", "message": "Conversation busy"}),
             ("done", {"status": "failed"})]),
        sse(TEXT_TURN),
    ]
    harness = make(fake, monkeypatch, busy_poll_s=0.01)
    await harness.start(context())
    events = await run_turn(harness)
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FINISHED and terminal.result.final_output == "你好"
    assert sum(1 for c in fake.calls if c[1].endswith("/run-stream")) == 2
    assert [e.kind for e in payloads(events, TurnLifecycleEvent)] == [TurnEventKind.STARTED, TurnEventKind.FINISHED]
    await harness.stop()


async def test_http_503_engine_busy_retries_respecting_retry_after_and_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time as real_time

    calls = 0
    timestamps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        if request.url.path.endswith("/run-stream"):
            calls += 1
            timestamps.append(real_time.monotonic())
            if calls == 1:
                return httpx.Response(
                    503,
                    headers={"Retry-After": "0.15"},
                    json={"code": "ENGINE_BUSY", "error": "internal pool saturated", "retryAfterSeconds": 0.15},
                )
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(TEXT_TURN))
        return httpx.Response(404)

    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    harness = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "busy_retry_s": 5.0,
            "busy_poll_s": 0.01,
        }),
        transport=httpx.MockTransport(handler),
    )
    await harness.start(context())
    events = await run_turn(harness, "hello")
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FINISHED and terminal.result.final_output == "你好"
    assert calls == 2
    assert timestamps[1] - timestamps[0] >= 0.12
    await harness.stop()

    # Budget exceeded by Retry-After: stop without retrying and preserve ENGINE_BUSY + retry_after_s
    calls2 = 0

    def handler_over_budget(request: httpx.Request) -> httpx.Response:
        nonlocal calls2
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        if request.url.path.endswith("/run-stream"):
            calls2 += 1
            return httpx.Response(
                503,
                headers={"Retry-After": "10"},
                json={"code": "ENGINE_BUSY", "error": "secret pool detail", "retryAfterSeconds": 10},
            )
        return httpx.Response(404)

    harness2 = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "busy_retry_s": 1.0,
            "busy_poll_s": 0.05,
        }),
        transport=httpx.MockTransport(handler_over_budget),
    )
    await harness2.start(context())
    events2 = await run_turn(harness2, "over-budget")
    terminal2 = payloads(events2, TurnLifecycleEvent)[-1]
    assert terminal2.kind is TurnEventKind.FAILED
    assert calls2 == 1
    assert terminal2.result.error is not None
    assert terminal2.result.error.code == "ENGINE_BUSY"
    assert terminal2.result.error.category == "rate_limited"
    assert terminal2.result.error.retryable is True
    assert terminal2.result.error.provider_data["retry_after_s"] == 10.0
    assert "secret pool detail" not in terminal2.result.error.message
    await harness2.stop()


async def test_http_503_engine_degraded_and_unknown_503_are_distinguished_and_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. ENGINE_DEGRADED is preserved distinctly without misreporting as busy or auto-retrying
    degraded_calls = 0

    def handler_degraded(request: httpx.Request) -> httpx.Response:
        nonlocal degraded_calls
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        if request.url.path.endswith("/run-stream"):
            degraded_calls += 1
            return httpx.Response(
                503,
                headers={"Retry-After": "12"},
                json={
                    "code": "ENGINE_DEGRADED",
                    "error": "sensitive upstream trace",
                    "degraded": True,
                    "retryable": True,
                    "state": "OPEN",
                    "retryAfterSeconds": 12,
                },
            )
        return httpx.Response(404)

    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    harness = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "busy_retry_s": 10.0,
            "busy_poll_s": 0.05,
        }),
        transport=httpx.MockTransport(handler_degraded),
    )
    await harness.start(context())
    events = await run_turn(harness, "check-degraded")
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert degraded_calls == 1
    assert terminal.kind is TurnEventKind.FAILED
    err = terminal.result.error
    assert err is not None
    assert err.code == "ENGINE_DEGRADED"
    assert err.category == "server_unavailable"
    assert err.retryable is True
    assert "degraded" in err.message.lower() and "busy" not in err.message.lower()
    assert "sensitive upstream trace" not in err.message
    assert err.provider_data["degraded"] is True
    assert err.provider_data["degradation_state"] == "OPEN"
    assert err.provider_data["retry_after_s"] == 12.0
    await harness.stop()

    # 2. Unknown 503 is NOT retried and maps to HTTP_503 / server_unavailable
    unknown_calls = 0

    def handler_unknown(request: httpx.Request) -> httpx.Response:
        nonlocal unknown_calls
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        if request.url.path.endswith("/run-stream"):
            unknown_calls += 1
            return httpx.Response(503, text="upstream proxy error html")
        return httpx.Response(404)

    harness2 = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "busy_retry_s": 10.0,
            "busy_poll_s": 0.05,
        }),
        transport=httpx.MockTransport(handler_unknown),
    )
    await harness2.start(context())
    events2 = await run_turn(harness2, "check-unknown-503")
    terminal2 = payloads(events2, TurnLifecycleEvent)[-1]
    assert unknown_calls == 1
    assert terminal2.kind is TurnEventKind.FAILED
    err2 = terminal2.result.error
    assert err2 is not None
    assert err2.code == "HTTP_503"
    assert err2.category == "server_unavailable"
    assert "upstream proxy error html" not in err2.message
    await harness2.stop()


async def test_http_503_engine_busy_abort_during_retry_after_stops_without_resubmit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_seen = asyncio.Event()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/ready":
            return httpx.Response(200, json={"status": "UP"})
        if request.url.path.endswith("/run-stream"):
            calls += 1
            first_seen.set()
            return httpx.Response(
                503,
                headers={"Retry-After": "5"},
                json={"code": "ENGINE_BUSY", "retryAfterSeconds": 5},
            )
        return httpx.Response(404)

    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    harness = DeepAnalyzeHarness(
        DeepAnalyzeConfig.from_mapping({
            "base_url": "https://da.example.com",
            "tenant_id": "t1",
            "busy_retry_s": 30.0,
            "busy_poll_s": 0.1,
        }),
        transport=httpx.MockTransport(handler),
    )
    await harness.start(context())
    receipt = await harness.send(HarnessInput(content="abort-during-503-wait"))
    await asyncio.wait_for(first_seen.wait(), timeout=2.0)
    await asyncio.sleep(0.05)
    await harness.abort()
    events = [event async for event in harness.turn_events(receipt.turn_id)]
    assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.ABORTED
    assert calls == 1
    await harness.stop()


async def test_engine_busy_after_tool_side_effect_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = [
        sse([
            ("start", {"taskId": TASK}),
            ("tool_call", {"id": "c1", "toolName": "write_file", "input": {"path": "a.txt"}}),
            ("error", {"code": "ENGINE_BUSY", "message": "busy after tool"}),
            ("done", {"status": "failed"}),
        ]),
        sse(TEXT_TURN),
    ]
    harness = make(fake, monkeypatch, busy_poll_s=0.01)
    await harness.start(context())
    events = await run_turn(harness)
    terminal = payloads(events, TurnLifecycleEvent)[-1]
    assert terminal.kind is TurnEventKind.FAILED
    assert terminal.result.error is not None and terminal.result.error.code == "ENGINE_BUSY"
    assert sum(1 for c in fake.calls if c[1].endswith("/run-stream")) == 1
    await harness.stop()


async def test_start_requires_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DA_ENGINE_SECRET", raising=False)
    harness = DeepAnalyzeHarnessProvider.create({"base_url": "https://da.example.com", "tenant_id": "t"})
    with pytest.raises(ProviderStartupError):
        await harness.start(context())


def test_config_rejects_unknown_keys() -> None:
    with pytest.raises(ValueError):
        DeepAnalyzeConfig.from_mapping({"base_url": "https://da.example.com", "bogus": 1})
    with pytest.raises(ValueError):
        DeepAnalyzeConfig.from_mapping({"base_url": "da.example.com"})
    assert DeepAnalyzeHarnessProvider().card.name == "deepanalyze"


def test_turn_result_survives_a_wall_clock_step_back(monkeypatch: pytest.MonkeyPatch) -> None:
    import time as real_time

    from deepanalyze_harness import mapping

    started_at, started_monotonic = real_time.time(), real_time.monotonic()
    monkeypatch.setattr(mapping.time, "time", lambda: started_at - 5)  # clock resynced backwards
    kind, result = mapping.DaTurnState(user_text="q").result(
        started_at=started_at, started_monotonic=started_monotonic)
    assert kind is TurnEventKind.FINISHED and result.completed_at >= result.started_at


async def test_dynamic_mcp_sync_and_runtime_model_override(monkeypatch: pytest.MonkeyPatch) -> None:
    import secrets
    from openjiuwen.harness_protocol import (
        McpServerConfig,
        McpTransport,
        ModelChoice,
        ModelEndpoint,
        ModelSelection,
    )

    fake = FakeDA()
    fake.run_stream = [sse(TEXT_TURN), sse(TEXT_TURN)]
    ticket_one = f"swt1.{secrets.token_hex(4)}"
    ticket_two = f"swt1.{secrets.token_hex(4)}"
    choice = ModelChoice(
        model="qwen-plus",
        endpoint=ModelEndpoint(
            api_base="https://swarm.example.com/trust/v1/llm",
            api_key=ticket_one,
            provider="openai",
        ),
    )
    model_cfg = DeepAnalyzeHarnessProvider.model_config(choice)
    harness = make(fake, monkeypatch, **model_cfg)
    ctx = context(
        mcp_servers=(
            McpServerConfig(
                name="swarm_skills",
                transport=McpTransport.HTTP,
                url="https://swarm.example.com/trust/v1/skills/mcp",
            ),
        ),
    )
    await harness.start(ctx)
    await run_turn(harness, "turn 1")

    await harness.sync_mcp_servers((
        McpServerConfig(
            name="swarm_skills",
            transport=McpTransport.HTTP,
            url="https://swarm.example.com/trust/v1/skills/mcp",
        ),
        McpServerConfig(
            name="custom_mcp",
            transport=McpTransport.HTTP,
            url="https://swarm.example.com/trust/v1/mcp/custom_mcp/",
        ),
    ))
    await harness.set_model(
        ModelSelection(
            model="qwen-max",
            endpoint=ModelEndpoint(
                api_base="https://swarm.example.com/trust/v1/llm",
                api_key=ticket_two,
                provider="openai",
            ),
        )
    )
    await run_turn(harness, "turn 2")
    await harness.stop()

    runs = [call[2] for call in fake.calls if call[1].endswith("/run-stream")]
    assert len(runs) == 2
    rc1 = runs[0]["runtimeConfig"]
    assert rc1["modelConfig"]["model"] == "qwen-plus"
    assert rc1["modelConfig"]["baseUrl"] == "https://swarm.example.com/trust/v1/llm"
    assert [m["serverName"] for m in rc1["mcpServers"]] == ["swarm_skills"]

    rc2 = runs[1]["runtimeConfig"]
    assert rc2["modelConfig"]["model"] == "qwen-max"
    assert rc2["modelConfig"]["apiKey"] == ticket_two
    assert [m["serverName"] for m in rc2["mcpServers"]] == ["swarm_skills", "custom_mcp"]


async def test_revision_is_refreshed_on_follow_up_and_not_reused_after_clear(monkeypatch):
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    harness = make(fake, monkeypatch, kb_gateway_url="https://gateway.example.org")
    await harness.start(context())
    try:
        for value in ("0.6", "0.7", None):
            fake.knowledge_context = {"kbs": [{"kb_id": "kb-picked"}]}
            if value:
                fake.knowledge_context["revision_context"] = {"items": [{"content": "合成系数 " + value}]}
            await run_turn(harness, "现在呢？")
        inputs = [body["input"] for _, path, body, _ in fake.calls if path.endswith("/run-stream")]
        assert "0.6" in inputs[0] and "0.7" in inputs[1] and "0.6" not in inputs[1]
        assert inputs[2] == "现在呢？"
    finally:
        await harness.stop()
