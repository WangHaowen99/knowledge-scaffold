# Tests intentionally inspect internal state and error paths.
# pylint: disable=protected-access
"""The kb-modeling / kb-consumer harness against a fake onto-hub (httpx.MockTransport)."""

from __future__ import annotations

import asyncio
import json
import secrets
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from openjiuwen.harness_protocol import (
    HarnessContext,
    HarnessInput,
    ItemLifecycleEvent,
    OutputEvent,
    ProviderEvent,
    TurnEventKind,
    TurnLifecycleEvent,
    UsageUpdatedEvent,
)
from openjiuwen.harness_providers.base import ProviderStartupError

from onto_harness import (
    ConsumerHarness,
    ConsumerHarnessProvider,
    ModelingHarness,
    ModelingHarnessProvider,
    OntoHarnessConfig,
)
from onto_harness.harness import user_text
from tests.fake_hub import ANSWER, PACKAGE_ZIP_PATH, FakeHub

HUB = "https://hub.example.com"
SWARM = "https://swarm.example.com"
TICKET = f"swt1.{secrets.token_hex(6)}"
TOKEN = secrets.token_hex(8)


class Stack(FakeHub):
    """The fake hub plus Swarm's token endpoint."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.token_status = 200
        self.cut_first_stream_after = 0
        self._streams = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/trust/v1/token":
            self.records.append({"method": "POST", "path": "/trust/v1/token", "body": json.loads(request.content),
                                 "headers": {k.lower(): v for k, v in request.headers.items()}, "query": {}})
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "participant agent:kb-modeling is disabled"})
            return httpx.Response(200, json={"token": TOKEN, "expires_at": 0, "trace": "t"})
        response = super().handle(request)
        if request.url.path.endswith("/events") and self.cut_first_stream_after:
            self._streams += 1
            if self._streams == 1:
                frames = response.content.decode().split("\n\n")
                cut = "\n\n".join(frames[: 1 + self.cut_first_stream_after]) + "\n\n"
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=cut.encode())
        return response


@pytest.fixture
def key(monkeypatch: pytest.MonkeyPatch) -> str:
    value = secrets.token_hex(8)
    monkeypatch.setenv("ONTOHUB_AGENT_KEY", value)
    monkeypatch.setenv("ONTOHUB_URL", HUB)
    return value


def make(stack: Stack, cls: type = ModelingHarness, **config: Any) -> Any:
    return cls(OntoHarnessConfig.from_mapping({"reconnect_backoff_s": 0.01, **config}), transport=stack.transport())


def context(tmp_path: Path | None = None, **kw: Any) -> HarnessContext:
    return HarnessContext(agent_name="kb-modeling", agent_id="external_harness:kb-modeling:kb-modeling",
                          host_session_id=kw.pop("host_session_id", "sess-1"),
                          system_prompt=kw.pop("system_prompt", "你是建模助手。"),
                          cwd=str(tmp_path) if tmp_path else None, **kw)


def envelope(text: str) -> str:
    return "以下是用户消息：\n" + json.dumps({"source": "web", "content": text, "type": "user input"},
                                          ensure_ascii=False)


async def run_turn(harness: Any, text: str = "构建示例本体") -> list[Any]:
    receipt = await harness.send(HarnessInput(content=envelope(text)))
    return [event async for event in harness.turn_events(receipt.turn_id)]


def payloads(events: list[Any], kind: type) -> list[Any]:
    return [e.event for e in events if isinstance(e.event, kind)]


def finished(events: list[Any]) -> TurnLifecycleEvent:
    return [e for e in payloads(events, TurnLifecycleEvent) if e.kind is not TurnEventKind.STARTED][-1]


@pytest.mark.asyncio
async def test_a_turn_is_one_run_and_its_events_reach_the_host(key: str, tmp_path: Path) -> None:
    stack = Stack()
    harness = make(stack)
    await harness.start(context(tmp_path))
    events = await run_turn(harness)
    await harness.stop()

    [created] = stack.posted("/v1/runs")
    assert created["body"] == {
        "session_id": "sess-1", "agent": "modeling", "turn": 1, "instructions": "你是建模助手。",
        "message": {"text": "构建示例本体", "message_id": created["body"]["message"]["message_id"]},
    }
    assert created["headers"]["authorization"] == f"Bearer {key}"
    assert "x-delegation-token" not in created["headers"]  # Swarm trust off: no ticket, no token

    text = "".join(e.content for e in payloads(events, OutputEvent))
    assert text == "".join(ANSWER) and "```kb-card" in text
    items = payloads(events, ItemLifecycleEvent)
    todo = next(i for i in items if i.item_type == "todo")
    assert todo.data["todos"][0] == {"id": "s0", "content": "资料分析", "activeForm": "资料分析 · 完成",
                                     "status": "completed"}
    reference = next(i for i in items if i.item_type == "reference")
    assert [r["kind"] for r in reference.data["items"]] == ["kb", "package"]
    file_item = next(i for i in items if i.item_type == "file")
    path = Path(file_item.data["path"])
    assert path.parent == tmp_path.resolve() and path.name == "示例本体 v1.0.0.zip"
    assert zipfile.ZipFile(path).namelist() == ["manifest.json"]
    assert not list(tmp_path.glob(".*.part"))
    assert payloads(events, UsageUpdatedEvent)[0].usage.output_tokens == 40
    assert {e.event_type for e in payloads(events, ProviderEvent)} >= {"state", "artifact"}
    end = finished(events)
    assert end.kind is TurnEventKind.FINISHED and end.result.final_output == "".join(ANSWER)


@pytest.mark.asyncio
async def test_turns_count_up_and_the_consumer_asks_for_its_own_agent(key: str) -> None:
    del key
    stack = Stack()
    harness = make(stack, ConsumerHarness)
    await harness.start(context())
    await run_turn(harness, "3 号站昨天的失水率是多少？")
    await run_turn(harness, "超限了吗？")
    await harness.stop()

    bodies = [record["body"] for record in stack.posted("/v1/runs")]
    assert [(b["agent"], b["turn"], b["message"]["text"]) for b in bodies] == [
        ("consumer", 1, "3 号站昨天的失水率是多少？"), ("consumer", 2, "超限了吗？")]


@pytest.mark.asyncio
async def test_with_a_ticket_every_call_carries_a_delegation(key: str) -> None:
    del key
    stack = Stack()
    harness = make(stack, trust_url=SWARM)
    await harness.start(context(env={"SWARM_TRUST_TICKET": TICKET}))
    await run_turn(harness)
    await harness.stop()

    asked = [r for r in stack.records if r["path"] == "/trust/v1/token"][0]
    assert asked["body"] == {"audience": "onto-hub", "actor": "agent:kb-modeling",
                             "scope": "onto:read onto:write data:read kb:read ks:act", "session": "sess-1"}
    assert asked["headers"]["x-swarm-ticket"] == TICKET
    hub_calls = [r for r in stack.records if r["path"].startswith("/v1/")]
    assert hub_calls and all(r["headers"].get("x-delegation-token") == TOKEN for r in hub_calls)


@pytest.mark.asyncio
async def test_a_refused_delegation_fails_the_turn_before_any_run(key: str) -> None:
    del key
    stack = Stack()
    stack.token_status = 403
    harness = make(stack, trust_url=SWARM)
    await harness.start(context(env={"SWARM_TRUST_TICKET": TICKET}))
    events = await run_turn(harness)
    await harness.stop()

    end = finished(events)
    assert end.kind is TurnEventKind.FAILED and end.result.error.code == "TRUST_REFUSED"
    assert stack.posted("/v1/runs") == []


@pytest.mark.asyncio
async def test_a_busy_session_fails_the_turn_with_the_hub_message(key: str) -> None:
    del key
    stack = Stack()
    stack.create_status = 409
    harness = make(stack)
    await harness.start(context())
    events = await run_turn(harness)
    await harness.stop()

    end = finished(events)
    assert end.kind is TurnEventKind.FAILED
    assert end.result.error.code == "RUN_CONFLICT" and "未结束" in end.result.error.message


@pytest.mark.asyncio
async def test_a_dropped_stream_resumes_after_the_last_event(key: str) -> None:
    del key
    stack = Stack()
    stack.cut_first_stream_after = 3
    harness = make(stack)
    await harness.start(context())
    events = await run_turn(harness)
    await harness.stop()

    reads = [r for r in stack.records if r["path"].endswith("/events")]
    assert [r["query"].get("after") for r in reads] == [None, "3"]
    assert "".join(e.content for e in payloads(events, OutputEvent)) == "".join(ANSWER)
    assert finished(events).kind is TurnEventKind.FINISHED


@pytest.mark.asyncio
async def test_a_failed_run_fails_the_turn(key: str) -> None:
    del key
    failed = {"state": "failed", "error": {"code": "upstream", "message": "建模服务不可用"}}
    stack = Stack(events=[("output.delta", {"text": "半截"}), ("finished", failed)])
    harness = make(stack)
    await harness.start(context())
    end = finished(await run_turn(harness))
    await harness.stop()

    assert end.kind is TurnEventKind.FAILED
    assert (end.result.error.code, end.result.error.message) == ("upstream", "建模服务不可用")
    assert end.result.final_output == "半截"


@pytest.mark.asyncio
async def test_the_error_comes_with_finished_after_the_state(key: str) -> None:
    del key
    failed = {"state": "failed", "error": {"code": "bad_request", "message": "请先在输入框下方选择本体包"}}
    stack = Stack(events=[("state", {"state": "failed"}), ("finished", failed)])
    harness = make(stack)
    await harness.start(context())
    end = finished(await run_turn(harness))
    await harness.stop()

    assert end.kind is TurnEventKind.FAILED
    assert (end.result.error.code, end.result.error.message) == ("bad_request", "请先在输入框下方选择本体包")


@pytest.mark.asyncio
async def test_steer_and_interrupt_go_to_the_run(key: str) -> None:
    del key
    stack = Stack()
    harness = make(stack)
    await harness.start(context())
    await run_turn(harness)
    await harness._steer(None, HarnessInput(content=envelope("再加一条规则")))
    await harness._interrupt_turn(None, None)
    await harness.stop()

    assert stack.posted("/v1/runs/run_1/steer")[0]["body"] == {"text": "再加一条规则"}
    assert len(stack.posted("/v1/runs/run_1/cancel")) == 1


@pytest.mark.asyncio
async def test_a_turn_that_loses_its_run_cancels_it(key: str) -> None:
    del key
    stack = Stack(events=[("state", {"state": "running"}), ("output.delta", {"text": "半截"})])
    harness = make(stack, reconnect_max_attempts=1)
    await harness.start(context())
    end = finished(await run_turn(harness))
    await harness.stop()

    assert end.kind is TurnEventKind.FAILED and end.result.error.code == "STREAM_LOST"
    # the run on onto-hub would build on unseen: cancelled once, not again when the harness stops
    assert len(stack.posted("/v1/runs/run_1/cancel")) == 1


@pytest.mark.asyncio
async def test_stopping_the_harness_cancels_the_run_still_going(key: str) -> None:
    del key
    stack = Stack()
    opened, cancelled = asyncio.Event(), asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            async def frames():
                yield b'id: 1\nevent: state\ndata: {"state": "running"}\n\n'
                opened.set()
                await cancelled.wait()  # the run goes on until onto-hub takes the cancel
                yield b'id: 2\nevent: finished\ndata: {"state": "cancelled"}\n\n'

            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames())
        if request.url.path.endswith("/cancel"):
            cancelled.set()
        return stack.handle(request)

    harness = ModelingHarness(OntoHarnessConfig.from_mapping({"reconnect_backoff_s": 0.01}),
                              transport=httpx.MockTransport(handle))
    await harness.start(context())
    await harness.send(HarnessInput(content=envelope("构建示例本体")))
    await asyncio.wait_for(opened.wait(), 5)
    await asyncio.wait_for(harness.stop(), 10)

    assert len(stack.posted("/v1/runs/run_1/cancel")) == 1


@pytest.mark.asyncio
async def test_long_instructions_are_cut(key: str) -> None:
    del key
    stack = Stack()
    harness = make(stack, max_instructions_chars=10)
    await harness.start(context(system_prompt="提示" * 20))
    await run_turn(harness)
    await harness.stop()
    assert stack.posted("/v1/runs")[0]["body"]["instructions"] == "提示" * 5


@pytest.mark.asyncio
async def test_no_instructions_without_a_system_prompt_and_no_files_without_a_directory(key: str) -> None:
    del key
    stack = Stack()
    harness = make(stack)
    await harness.start(context(system_prompt=""))
    events = await run_turn(harness)
    await harness.stop()
    assert "instructions" not in stack.posted("/v1/runs")[0]["body"]
    assert [i for i in payloads(events, ItemLifecycleEvent) if i.item_type == "file"] == []
    assert not [r for r in stack.records if r["path"] == PACKAGE_ZIP_PATH]


@pytest.mark.asyncio
async def test_an_artifact_on_another_origin_is_not_fetched(key: str, tmp_path: Path) -> None:
    del key
    other = [("artifact", {"items": [{"kind": "package_version", "title": "x", "meta": "",
                                      "link": "https://elsewhere.example.org/x.zip"}]}),
             ("finished", {"state": "completed"})]
    stack = Stack(events=other)
    harness = make(stack)
    await harness.start(context(tmp_path))
    events = await run_turn(harness)
    await harness.stop()
    assert [i for i in payloads(events, ItemLifecycleEvent) if i.item_type == "file"] == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_start_needs_the_hub_and_its_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONTOHUB_URL", raising=False)
    monkeypatch.delenv("ONTOHUB_AGENT_KEY", raising=False)
    with pytest.raises(ProviderStartupError):
        await ModelingHarness(OntoHarnessConfig.from_mapping({})).start(context())
    monkeypatch.setenv("ONTOHUB_URL", HUB)
    with pytest.raises(ProviderStartupError):
        await ModelingHarness(OntoHarnessConfig.from_mapping({})).start(context())
    harness = ModelingHarness(OntoHarnessConfig.from_mapping({}), transport=Stack().transport())
    from_context = secrets.token_hex(8)
    await harness.start(context(env={"ONTOHUB_AGENT_KEY": from_context}))
    assert harness._client().headers["authorization"] == f"Bearer {from_context}"
    await harness.stop()


def test_providers_and_config() -> None:
    modeling, consumer = ModelingHarnessProvider(), ConsumerHarnessProvider()
    assert (modeling.card.name, consumer.card.name) == ("kb-modeling", "kb-consumer")
    assert isinstance(modeling.create({}), ModelingHarness)
    assert modeling.model_config(object()) == {}
    with pytest.raises(ValueError):
        modeling.create({"hub": "typo"})
    with pytest.raises(ValueError):
        OntoHarnessConfig.from_mapping({"hub_url": "gopher://hub.example.com"})
    assert OntoHarnessConfig.from_mapping({"skills": [], "hub_url": f"{HUB}/"}).hub_url == HUB


def test_user_text_takes_the_envelope_content() -> None:
    assert user_text(envelope("你好")) == "你好"
    assert user_text("没有信封") == "没有信封"
    assert user_text("前缀 {不是 json") == "前缀 {不是 json"
    assert user_text({"a": 1}) == '{"a": 1}'


@pytest.mark.asyncio
async def test_an_rsi_case_writes_its_session_context_before_the_first_run(key: str) -> None:
    del key
    stack = Stack()
    harness = make(stack, ConsumerHarness)
    picks = {"package": {"id": "pkg_demo00000001", "version": "1.3.0", "mode": "locked"}}
    await harness.start(context(system_prompt="候选提示词", metadata={"rsi": {"case_id": "c1", "evaluation": True},
                                                                  "session_context": picks}))
    await run_turn(harness, "3 号站昨天的失水率是多少？")
    await run_turn(harness, "超限了吗？")
    await harness.stop()

    calls = [(r["method"], r["path"]) for r in stack.records if r["path"].startswith("/v1/sessions/")]
    assert calls == [("PUT", "/v1/sessions/sess-1/context")]
    put = [r for r in stack.records if r["method"] == "PUT"][0]
    assert put["body"] == {"agent": "consumer", **picks}
    order = [r["path"] for r in stack.records if r["method"] in ("PUT", "POST")]
    assert order[:2] == ["/v1/sessions/sess-1/context", "/v1/runs"]
    assert stack.posted("/v1/runs")[0]["body"]["instructions"] == "候选提示词"


@pytest.mark.asyncio
async def test_without_rsi_no_session_context_is_written(key: str) -> None:
    del key
    stack = Stack()
    harness = make(stack, ConsumerHarness)
    await harness.start(context(metadata={"session_context": {"package": {"id": "p"}}}))
    await run_turn(harness)
    await harness.stop()
    assert [r for r in stack.records if r["method"] == "PUT"] == []
