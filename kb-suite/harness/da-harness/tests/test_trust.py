# Tests intentionally inspect internal state.
# pylint: disable=protected-access
"""The turn's user reaches kb-gateway: delegation from Swarm, the user's catalog, DA's session bound."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from openjiuwen.harness_protocol import TurnEventKind, TurnLifecycleEvent

from deepanalyze_harness import DeepAnalyzeConfig, DeepAnalyzeHarness

from test_harness import TEXT_TURN, FakeDA, context, payloads, run_turn, sse

GATEWAY = "https://kb-gateway.example.com"
SWARM = "https://swarm.example.com"


class World(FakeDA):
    """The DA engine plus Swarm's token endpoint and kb-gateway's catalog and session binding."""

    def __init__(self, token_status: int = 200, bind_status: int = 200) -> None:
        super().__init__()
        self.token_status, self.bind_status = token_status, bind_status
        self.token_requests: list[httpx.Request] = []
        self.bindings: list[httpx.Request] = []
        self.catalog_requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/trust/v1/token":
            self.token_requests.append(request)
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": {"message": "参与者已停用"}})
            return httpx.Response(200, json={"token": "deleg-token", "expires_at": 2_000_000_000})
        if path.startswith("/v1/trust/sessions/"):
            self.bindings.append(request)
            if self.bind_status != 200:
                return httpx.Response(self.bind_status, json={"error": {"message": "invalid key"}})
            return httpx.Response(200, json={"user": "alice"})
        if path == "/v1/kbs" and request.url.host == "kb-gateway.example.com":
            self.catalog_requests.append(request)
            mine = request.headers.get("x-delegation-token") == "deleg-token"
            items = [{"id": "kb-a"}] if mine else [{"id": "kb-a"}, {"id": "kb-b"}]
            return httpx.Response(200, json={"items": items})
        return super().handler(request)


def build(world: World, monkeypatch: pytest.MonkeyPatch, **config: Any) -> DeepAnalyzeHarness:
    monkeypatch.setenv("DA_ENGINE_SECRET", "s3cret")
    monkeypatch.setenv("KBS_MCP_KEY", "mcp-key")
    cfg = DeepAnalyzeConfig.from_mapping({
        "base_url": "https://da.example.com", "tenant_id": "t1", "session_prefix": "swarm-",
        "kb_catalog_url": f"{GATEWAY}/v1/kbs", "kb_catalog_key_env": "KBS_MCP_KEY", "trust_url": SWARM,
        "reconnect_backoff_s": 0.01, "abort_wait_s": 0.5, **config,
    })
    return DeepAnalyzeHarness(cfg, transport=httpx.MockTransport(world.handler))


def run_body(world: World) -> dict[str, Any]:
    return next(body for method, path, body, _ in world.calls if path.endswith("/run-stream"))


async def test_turn_runs_for_the_principals_user(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    world.run_stream = sse(TEXT_TURN)
    harness = build(world, monkeypatch, trust_principal="principal-1")
    await harness.start(context())
    events = await run_turn(harness)
    assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.FINISHED
    asked = world.token_requests[0]
    assert asked.headers["x-swarm-principal"] == "principal-1"
    assert json.loads(asked.content) == {"audience": "kb-gateway", "actor": "agent:deepanalyze", "scope": "kb:read",
                                         "session": "t1:swarm-host-1"}
    # both forms of DA's session id are bound, with the read-only service key and the token
    assert [r.url.path for r in world.bindings] == ["/v1/trust/sessions/t1:swarm-host-1",
                                                    "/v1/trust/sessions/swarm-host-1"]
    assert {r.headers["authorization"] for r in world.bindings} == {"Bearer mcp-key"}
    assert {r.headers["x-delegation-token"] for r in world.bindings} == {"deleg-token"}
    # "every knowledge base" is every one this user may read
    assert run_body(world)["scope"] == {"kbIds": ["kb-a"]}
    await harness.stop()


async def test_picker_context_uses_a_gateway_token_for_the_host_session(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    world.run_stream = sse(TEXT_TURN)
    world.knowledge_context = {"kbs": [{"kb_id": "synthetic-picked-kb"}]}
    harness = build(world, monkeypatch, trust_principal="synthetic-principal")
    await harness.start(context())
    await run_turn(harness)
    requests = [json.loads(request.content) for request in world.token_requests]
    assert {"audience": "kb-gateway", "actor": "agent:deepanalyze", "scope": "kb:read",
            "session": "host-1"} in requests
    asked = [headers for _, path, _, headers in world.calls if path.endswith("/knowledge-context")]
    assert len(asked) == 1 and asked[0]["x-delegation-token"] == "deleg-token"
    assert run_body(world)["scope"] == {"kbIds": ["synthetic-picked-kb"]}
    await harness.stop()


async def test_team_member_ticket_comes_from_the_hosts_env_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWARM_TRUST_TICKET", "process-wide-ticket")
    plain = DeepAnalyzeConfig.from_mapping({"base_url": "https://da.example.com"})
    assert plain.trust_ticket == ""
    world = World()
    world.run_stream = sse(TEXT_TURN)
    harness = build(world, monkeypatch, env={"SWARM_TRUST_TICKET": "member-ticket"})
    await harness.start(context())
    await run_turn(harness)
    assert world.token_requests[0].headers["x-swarm-ticket"] == "member-ticket"
    assert "member-ticket" not in repr(harness._config)
    await harness.stop()


async def test_a_refusal_fails_the_turn_before_da_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(token_status=403)
    harness = build(world, monkeypatch, trust_principal="principal-1")
    await harness.start(context())
    events = await run_turn(harness)
    result = payloads(events, TurnLifecycleEvent)[-1].result
    assert result.error.code == "TRUST_REFUSED" and "HTTP 403" in result.error.message
    assert not any(path.endswith("/run-stream") for _, path, _, _ in world.calls)
    await harness.stop()


async def test_an_unbound_session_does_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(bind_status=401)
    harness = build(world, monkeypatch, trust_principal="principal-1")
    await harness.start(context())
    events = await run_turn(harness)
    assert payloads(events, TurnLifecycleEvent)[-1].result.error.code == "TRUST_REFUSED"
    assert not any(path.endswith("/run-stream") for _, path, _, _ in world.calls)
    await harness.stop()


async def test_swarm_without_trust_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(token_status=404)
    world.run_stream = sse(TEXT_TURN)
    harness = build(world, monkeypatch, trust_principal="principal-1")
    await harness.start(context())
    await run_turn(harness)
    assert not world.bindings
    assert run_body(world)["scope"] == {"kbIds": ["kb-a", "kb-b"]}
    await harness.stop()


async def test_no_identity_no_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    world.run_stream = sse(TEXT_TURN)
    harness = build(world, monkeypatch)
    await harness.start(context())
    await run_turn(harness)
    assert not world.token_requests and not world.bindings
    await harness.stop()


async def test_main_conversation_ticket_comes_from_the_context_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The main conversation's external harness gets its ticket in ``HarnessContext.env``, not in the config."""
    world = World()
    world.run_stream = sse(TEXT_TURN)
    harness = build(world, monkeypatch)
    await harness.start(context(env={"SWARM_TRUST_TICKET": "main-chat-ticket"}))
    await run_turn(harness)
    assert world.token_requests[0].headers["x-swarm-ticket"] == "main-chat-ticket"
    await harness.stop()
