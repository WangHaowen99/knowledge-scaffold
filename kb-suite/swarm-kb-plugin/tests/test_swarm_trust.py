# Tests intentionally inspect internal state.
# pylint: disable=protected-access
"""Swarm trust in the plugins (contract swarm-trust/v1).

The delegation token reaches kb-gateway and a refusal stops the call.

Runs without Swarm: the SDK import is stubbed when Swarm is not installed, Swarm's token endpoint and the
gateway are httpx mock transports.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

PLUGINS = Path(__file__).resolve().parents[1] / "plugin"


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def fake_token(sub: str, exp: float = 2_000_000_000) -> str:
    """Shaped like Swarm's delegation token; the plugins only read the claims of what Swarm returned."""
    return f"{_b64({'alg': 'EdDSA', 'typ': 'deleg+jwt'})}.{_b64({'sub': sub, 'exp': exp})}.c2ln"


def _load(name: str, path: Path) -> Any:
    try:
        import jiuwenswarm.extensions.sdk  # noqa: F401 - the real one when Swarm is installed
    except ImportError:
        sdk = types.ModuleType("jiuwenswarm.extensions.sdk")
        sdk.ApplicationPluginExtension = object
        sdk.FrontendContribution = object
        sdk.WebSocketRouteContribution = object
        for parent in ("jiuwenswarm", "jiuwenswarm.extensions"):
            sys.modules.setdefault(parent, types.ModuleType(parent))
        sys.modules["jiuwenswarm.extensions.sdk"] = sdk
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Swarm:
    """Swarm's token endpoint: answers with ``status`` and records what it was asked."""

    def __init__(self, status: int = 200, sub: str = "alice") -> None:
        self.status, self.sub = status, sub
        self.asked: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "参与者 plugin:x 已停用"}})
        return httpx.Response(200, json={"token": fake_token(self.sub), "expires_at": 2_000_000_000,
                                         "grant_until": 2_000_000_000, "trace": "t1"})


def source(trust: Any, swarm: Swarm, clock: Any = None) -> Any:
    kwargs = {"clock": clock} if clock else {}
    return trust.DelegationSource("plugin:kb-manager", "kb:read", transport=httpx.MockTransport(swarm.handler),
                                  **kwargs)


@pytest.fixture(scope="module")
def trust() -> Any:
    return _load("swarm_trust_under_test", PLUGINS / "kb-manager" / "swarm_trust.py")


def test_principal_is_read_from_either_header_attribute(trust: Any) -> None:
    starlette_like = types.SimpleNamespace(headers={"x-swarm-principal": "p1"})
    websockets_like = types.SimpleNamespace(request_headers={"X-Swarm-Principal": "p2"})
    assert trust.principal_of(starlette_like) == "p1"
    assert trust.principal_of(websockets_like) == "p2"
    assert trust.principal_of(types.SimpleNamespace()) == ""
    assert trust.principal_of(object()) == ""


def test_no_principal_means_no_token_and_no_request(trust: Any) -> None:
    swarm = Swarm()
    assert asyncio.run(source(trust, swarm).token("")) == ""
    assert not swarm.asked


def test_token_is_asked_with_the_principal_and_cached(trust: Any) -> None:
    swarm = Swarm()
    delegation = source(trust, swarm)
    first = asyncio.run(delegation.token("p1"))
    assert trust.claims_of(first)["sub"] == "alice"
    assert asyncio.run(delegation.token("p1")) == first
    assert len(swarm.asked) == 1
    request = swarm.asked[0]
    assert request.url.path == "/trust/v1/token"
    assert request.headers["X-Swarm-Principal"] == "p1"
    assert json.loads(request.content) == {"audience": "kb-gateway", "actor": "plugin:kb-manager", "scope": "kb:read"}


def test_token_is_renewed_before_it_expires(trust: Any) -> None:
    now = [1_999_999_000.0]
    swarm = Swarm()
    delegation = source(trust, swarm, clock=lambda: now[0])
    asyncio.run(delegation.token("p1"))
    now[0] = 2_000_000_000 - 30  # inside the refresh margin
    asyncio.run(delegation.token("p1"))
    assert len(swarm.asked) == 2


def test_no_endpoint_keeps_the_old_behaviour(trust: Any) -> None:
    swarm = Swarm(status=404)
    delegation = source(trust, swarm)
    assert asyncio.run(delegation.token("p1")) == ""
    assert asyncio.run(delegation.token("p1")) == ""
    assert len(swarm.asked) == 1  # not asked again for a while


def test_a_refusal_is_an_error_not_a_fallback(trust: Any) -> None:
    delegation = source(trust, Swarm(status=403))
    with pytest.raises(trust.TrustRefused, match="已停用"):
        asyncio.run(delegation.token("p1"))


# ---- kb-manager ---------------------------------------------------------------


@pytest.fixture()
def kb_manager(trust: Any) -> Any:
    del trust
    return _load("kb_manager_trust_under_test", PLUGINS / "kb-manager" / "extension.py")


class Channel:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.responses: list[dict[str, Any]] = []

    def register_method(self, name: str, handler: Any, local_only: bool = False) -> None:
        del local_only
        self.handlers[name] = handler

    async def send_response(self, ws: Any, req_id: str, **kwargs: Any) -> None:
        del ws
        self.responses.append({"id": req_id, **kwargs})


def _kb_manager_call(kb_manager: Any, swarm: Swarm, headers: dict[str, str]) -> tuple[Channel, list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"items": [], "unavailable_backends": []})

    plugin = kb_manager.KbManagerPlugin()
    plugin._delegation = kb_manager.trust.DelegationSource(
        kb_manager.ACTOR, kb_manager.SCOPE, transport=httpx.MockTransport(swarm.handler))
    plugin._client = httpx.AsyncClient(base_url="https://gw.example.com", transport=httpx.MockTransport(gateway),
                                       event_hooks={"request": [kb_manager._stamp_delegation]})
    channel = Channel()
    plugin.bind_web_channel(channel, None)
    ws = types.SimpleNamespace(headers=headers)
    asyncio.run(channel.handlers["plugin.kb_manager.kbs.list"](ws, "r1", {}, None))
    return channel, sent


def test_kb_manager_sends_the_users_delegation(kb_manager: Any) -> None:
    swarm = Swarm()
    channel, sent = _kb_manager_call(kb_manager, swarm, {"x-swarm-principal": "p1"})
    assert channel.responses[0]["ok"] is True
    assert kb_manager.trust.claims_of(sent[0].headers["X-Delegation-Token"])["sub"] == "alice"
    assert json.loads(swarm.asked[0].content)["scope"] == "kb:read kb:write kb:manage"


def test_kb_manager_without_sign_in_is_unchanged(kb_manager: Any) -> None:
    channel, sent = _kb_manager_call(kb_manager, Swarm(), {})
    assert channel.responses[0]["ok"] is True
    assert "X-Delegation-Token" not in sent[0].headers


def test_kb_manager_refusal_reaches_the_page_and_nothing_else(kb_manager: Any) -> None:
    channel, sent = _kb_manager_call(kb_manager, Swarm(status=403), {"x-swarm-principal": "p1"})
    assert channel.responses[0]["ok"] is False and channel.responses[0]["code"] == "trust_refused"
    assert not sent
