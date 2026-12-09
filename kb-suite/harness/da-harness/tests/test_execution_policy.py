"""Synthetic policy cases: fail closed before execution and keep fallback visible."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from openjiuwen.harness_protocol import (
    HarnessInput,
    OutputChannel,
    OutputEvent,
    ToolApprovalDecision,
    TurnEventKind,
    TurnLifecycleEvent,
)

from deepanalyze_harness import DeepAnalyzeConfig
from test_harness import TASK, TEXT_TURN, FakeDA, Handler, context, make, payloads, run_turn, sse
from test_trust import World, build, run_body


def notices(events: list[Any]) -> str:
    return "".join(str(item.content) for item in payloads(events, OutputEvent)
                   if item.channel is OutputChannel.SYSTEM)


@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False), ("true", True), ("false", False),
    ("ON", True), ("off", False), ("1", True), ("0", False),
])
def test_policy_flag_parsing(value: Any, expected: bool) -> None:
    cfg = DeepAnalyzeConfig.from_mapping({
        "base_url": "https://engine.example.org", "require_delegation": value, "require_kb_scope": value,
    })
    assert cfg.require_delegation is expected and cfg.require_kb_scope is expected


@pytest.mark.parametrize("key", ["require_delegation", "require_kb_scope"])
@pytest.mark.parametrize("value", ["sometimes", "", None, [], 2])
def test_invalid_policy_flags_rejected(key: str, value: Any) -> None:
    with pytest.raises(ValueError, match=f"{key} must be a boolean"):
        DeepAnalyzeConfig.from_mapping({"base_url": "https://engine.example.org", key: value})


def test_environment_policy_and_explicit_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DA_REQUIRE_DELEGATION", "true")
    monkeypatch.setenv("DA_REQUIRE_KB_SCOPE", "false")
    cfg = DeepAnalyzeConfig.from_mapping({"base_url": "https://engine.example.org"})
    assert cfg.require_delegation is True and cfg.require_kb_scope is False
    cfg = DeepAnalyzeConfig.from_mapping({
        "base_url": "https://engine.example.org", "require_delegation": False,
        "env": {"DA_REQUIRE_KB_SCOPE": "true"},
    })
    assert cfg.require_delegation is False and cfg.require_kb_scope is True
    other = DeepAnalyzeConfig.from_mapping({
        "base_url": "https://engine.example.org", "env": {"LF_REQUIRE_DELEGATION": "true"},
    }, env_prefix="LF_")
    assert other.require_delegation is True


@pytest.mark.parametrize("identity,token_status", [(False, 200), (True, 404), (True, 401), (True, 403)])
async def test_strict_delegation_refuses_before_run(
    monkeypatch: pytest.MonkeyPatch, identity: bool, token_status: int,
) -> None:
    world = World(token_status=token_status)
    harness = build(world, monkeypatch, require_delegation=True,
                    trust_principal="synthetic-principal" if identity else "")
    await harness.start(context())
    try:
        events = await run_turn(harness)
        terminal = payloads(events, TurnLifecycleEvent)[-1]
        assert terminal.kind is TurnEventKind.FAILED and terminal.result.error.code == "TRUST_REFUSED"
        assert not any(path.endswith("/run-stream") for _, path, _, _ in world.calls)
        assert not world.bindings and not world.catalog_requests
    finally:
        await harness.stop()


@pytest.mark.parametrize("token", ["", " ", None, 123])
async def test_malformed_token_never_falls_back_to_service_identity(
    monkeypatch: pytest.MonkeyPatch, token: Any,
) -> None:
    class EmptyTokenWorld(World):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/trust/v1/token":
                return httpx.Response(200, json={"token": token})
            return super().handler(request)

    world = EmptyTokenWorld()
    harness = build(world, monkeypatch, trust_principal="synthetic-principal", require_delegation=True)
    await harness.start(context())
    try:
        events = await run_turn(harness)
        assert payloads(events, TurnLifecycleEvent)[-1].result.error.code == "TRUST_REFUSED"
        assert not any(path.endswith("/run-stream") for _, path, _, _ in world.calls)
        assert not world.bindings and not world.catalog_requests
    finally:
        await harness.stop()


@pytest.mark.parametrize("backend", ["gateway", "hub"])
async def test_strict_delegation_does_not_swallow_picker_identity_failure(
    monkeypatch: pytest.MonkeyPatch, backend: str,
) -> None:
    class PickerRefusalWorld(World):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/trust/v1/token" and json.loads(request.content)["session"] == "host-1":
                return httpx.Response(403, json={"error": {"message": "synthetic refusal"}})
            return super().handler(request)

    world = PickerRefusalWorld()
    picker_config = {} if backend == "gateway" else {
        "kb_catalog_url": "", "hub_url": "https://hub.example.org",
    }
    harness = build(world, monkeypatch, trust_principal="synthetic-principal", require_delegation=True, **picker_config)
    await harness.start(context())
    try:
        events = await run_turn(harness)
        assert payloads(events, TurnLifecycleEvent)[-1].result.error.code == "TRUST_REFUSED"
        assert not any(path.endswith("/run-stream") for _, path, _, _ in world.calls)
    finally:
        await harness.stop()


async def test_token_timeout_fails_before_engine_run(monkeypatch: pytest.MonkeyPatch) -> None:
    class TimeoutWorld(World):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/trust/v1/token":
                raise httpx.ReadTimeout("synthetic timeout", request=request)
            return super().handler(request)

    world = TimeoutWorld()
    harness = build(world, monkeypatch, trust_principal="synthetic-principal", require_delegation=True)
    await harness.start(context())
    try:
        events = await run_turn(harness)
        assert payloads(events, TurnLifecycleEvent)[-1].result.error.code == "TRUST_REFUSED"
        assert not any(path.endswith("/run-stream") for _, path, _, _ in world.calls)
        assert not world.bindings
    finally:
        await harness.stop()


async def test_strict_mode_rechecks_catalog_and_does_not_use_revoked_cached_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RevokedWorld(World):
        revoked = False

        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/kbs" and self.revoked:
                return httpx.Response(403, json={"error": {"message": "synthetic revoked"}})
            return super().handler(request)

    world = RevokedWorld()
    world.run_stream = sse(TEXT_TURN)
    harness = build(world, monkeypatch, trust_principal="synthetic-principal", require_delegation=True)
    await harness.start(context())
    try:
        first = await run_turn(harness)
        assert payloads(first, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
        world.revoked = True
        second = await run_turn(harness)
        assert payloads(second, TurnLifecycleEvent)[-1].result.error.code == "TRUST_REFUSED"
        assert len([path for _, path, _, _ in world.calls if path.endswith("/run-stream")]) == 1
    finally:
        await harness.stop()


async def test_trust_server_error_body_is_not_copied_into_user_events(monkeypatch: pytest.MonkeyPatch) -> None:
    class ErrorWorld(World):
        def handler(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/trust/v1/token":
                return httpx.Response(403, json={"error": {"message": "synthetic-secret https://private.example.org"}})
            return super().handler(request)

    world = ErrorWorld()
    harness = build(world, monkeypatch, trust_principal="synthetic-principal", require_delegation=True)
    await harness.start(context())
    try:
        events = await run_turn(harness)
        text = repr(events)
        assert "synthetic-secret" not in text and "https://private.example.org" not in text
        assert not any(path.endswith("/run-stream") for _, path, _, _ in world.calls)
    finally:
        await harness.stop()


async def test_compatibility_fallback_visible_without_secret_or_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(token_status=404)
    world.run_stream = sse(TEXT_TURN)
    harness = build(world, monkeypatch, trust_principal="synthetic-principal")
    await harness.start(context())
    try:
        events = await run_turn(harness)
        text = notices(events)
        assert "兼容模式，未建立用户委托" in text and "2 个知识库" in text
        assert "引擎默认模型" in text and "知识目录后备" in text
        assert not world.bindings
        assert run_body(world)["scope"] == {"kbIds": ["kb-a", "kb-b"]}
        for hidden in ("synthetic-principal", "deleg-token", "mcp-key", "s3cret", "https://", "t1:", "kb-a"):
            assert hidden not in text
        assert payloads(events, TurnLifecycleEvent)[-1].result.final_output == "你好"
    finally:
        await harness.stop()


async def test_effective_model_and_scope_match_actual_request(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    model = {"model": "synthetic-model", "baseUrl": "https://model.example.org/v1", "apiKey": "synthetic-secret"}
    harness = make(fake, monkeypatch, model_config=model)
    await harness.start(context())
    try:
        receipt = await harness.send(HarnessInput(content="synthetic request", metadata={"kb_ids": ["synthetic-kb"]}))
        events = [event async for event in harness.turn_events(receipt.turn_id)]
        text = notices(events)
        body = next(body for _, path, body, _ in fake.calls if path.endswith("/run-stream"))
        assert body["scope"] == {"kbIds": ["synthetic-kb"]}
        assert body["runtimeConfig"]["modelConfig"]["model"] == "synthetic-model"
        assert "synthetic-model" in text and "1 个知识库（本轮显式选择）" in text
        assert "synthetic-secret" not in text and "https://" not in text and "synthetic-kb" not in text
    finally:
        await harness.stop()


@pytest.mark.parametrize("required", [False, True])
async def test_explicit_empty_scope_never_expands_to_catalog(
    monkeypatch: pytest.MonkeyPatch, required: bool,
) -> None:
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    harness = make(fake, monkeypatch, require_kb_scope=required,
                   kb_catalog_url="https://gateway.example.org/v1/kbs")
    await harness.start(context())
    try:
        receipt = await harness.send(HarnessInput(content="synthetic request", metadata={"kb_ids": []}))
        events = [event async for event in harness.turn_events(receipt.turn_id)]
        terminal = payloads(events, TurnLifecycleEvent)[-1]
        runs = [body for _, path, body, _ in fake.calls if path.endswith("/run-stream")]
        assert not any(path == "/v1/kbs" for _, path, _, _ in fake.calls)
        if required:
            assert terminal.kind is TurnEventKind.FAILED and terminal.result.error.code == "KB_SCOPE_REQUIRED"
            assert not runs
        else:
            assert terminal.kind is TurnEventKind.FINISHED and runs[0]["scope"] == {"kbIds": []}
            assert "0 个知识库（本轮显式选择）" in notices(events)
    finally:
        await harness.stop()


@pytest.mark.parametrize("source", ["turn", "session", "config", "gateway", "hub", "catalog"])
@pytest.mark.parametrize("valid", [False, True])
@pytest.mark.parametrize("required", [False, True])
async def test_effective_scope_filters_invalid_ids_without_expanding_explicit_selection(
    monkeypatch: pytest.MonkeyPatch, source: str, valid: bool, required: bool,
) -> None:
    values = ["", "   ", None, False, 7, {}]
    if valid:
        values += [" synthetic-kb ", "synthetic-kb"]

    class ScopeDA(FakeDA):
        def handler(self, request):
            if source == "catalog" and request.url.path == "/v1/kbs":
                self.calls.append((request.method, request.url.path, {}, dict(request.headers)))
                return httpx.Response(200, json={"items": [{"id": value} for value in values]})
            return super().handler(request)

    fake = ScopeDA()
    fake.run_stream = sse(TEXT_TURN)
    config = {"require_kb_scope": required}
    context_options = {}
    if source == "config":
        config["kb_ids"] = values
    elif source == "session":
        context_options["metadata"] = {"kb_ids": values}
        config["kb_catalog_url"] = "https://gateway.example.org/v1/kbs"
    elif source == "gateway":
        fake.knowledge_context = {"kbs": [{"kb_id": value} for value in values]}
        config["kb_gateway_url"] = "https://gateway.example.org"
        config["kb_catalog_url"] = "https://gateway.example.org/v1/kbs"
    elif source == "hub":
        fake.session_context = {"kbs": [{"kb_id": value} for value in values]}
        config["hub_url"] = "https://hub.example.org"
        config["kb_catalog_url"] = "https://gateway.example.org/v1/kbs"
    elif source == "catalog":
        config.update(kb_ids=[], kb_catalog_url="https://gateway.example.org/v1/kbs")
    else:
        config["kb_catalog_url"] = "https://gateway.example.org/v1/kbs"
    harness = make(fake, monkeypatch, **config)
    await harness.start(context(**context_options))
    try:
        request = HarnessInput(content="synthetic request", metadata={"kb_ids": values} if source == "turn" else {})
        receipt = await harness.send(request)
        events = [event async for event in harness.turn_events(receipt.turn_id)]
        terminal = payloads(events, TurnLifecycleEvent)[-1]
        runs = [body for _, path, body, _ in fake.calls if path.endswith("/run-stream")]
        if required and not valid:
            assert not runs and terminal.result.error.code == "KB_SCOPE_REQUIRED"
        else:
            assert terminal.kind is TurnEventKind.FINISHED
            assert runs[0]["scope"] == {"kbIds": ["synthetic-kb"] if valid else []}
        if source != "catalog":
            assert not any(path == "/v1/kbs" for _, path, _, _ in fake.calls)
    finally:
        await harness.stop()


@pytest.mark.parametrize("handler", [None, Handler(decision=ToolApprovalDecision.DENY)])
async def test_denial_feedback_is_visible_and_does_not_abort_other_work(
    monkeypatch: pytest.MonkeyPatch, handler: Any,
) -> None:
    fake = FakeDA()
    fake.run_stream = sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"question": "synthetic approval", "kind": "permission_confirm",
                      "toolCallId": "synthetic-call", "toolName": "synthetic-tool"}),
        ("done", {"status": "completed", "output": "synthetic done"}),
    ])
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    try:
        events = await run_turn(harness)
        assert fake.posted("answer") == [{"answer": "拒绝", "toolCallId": "synthetic-call"}]
        text = notices(events)
        assert "返回拒绝" in text and "synthetic-tool" in text
        assert ("审批通道" in text) is (handler is None)
        assert not fake.posted("cancel")
        assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
    finally:
        await harness.stop()
