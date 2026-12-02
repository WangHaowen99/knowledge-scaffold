"""Identity tests.

The two-step exchange (Swarm narrows, auth-server exchanges) with mocked Swarm and auth-server, caching and
renewal; the static account; and a whole build run as a federated user against the fake engine.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from urllib.parse import parse_qs

import httpx
import pytest

from onto_kit.caller import Caller
from onto_kit.delegation import Delegation, Renewer
from onto_kit.errors import ApiError
from onto_kit.exchange import GRANT_TYPE, TokenExchanger
from onto_kit.testing import TokenMinter

from modeling_adapter.app import create_app
from modeling_adapter.identity import ExchangeIdentity, StaticIdentity, build_identity

from .conftest import Adapter, of_type, settings_for

SWARM_URL = "https://swarm.example.org/trust/v1/token"
AUTH_URL = "https://auth.example.org/token"


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


class Upstream:
    """Swarm's token endpoint and auth-server's /token, recording what they were sent."""

    def __init__(self, minter: TokenMinter, secret: str, clock=time.time) -> None:
        self.minter = minter
        self.clock = clock
        self.secret = secret
        self.swarm: list[dict] = []
        self.auth: list[dict] = []
        self.issued = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == SWARM_URL:
            body = json.loads(request.content)
            self.swarm.append({"body": body, "bearer": request.headers["authorization"][7:]})
            claims = json.loads(base64.urlsafe_b64decode(body_part(request.headers["authorization"][7:])))
            token = self.minter.mint(audience=body["audience"], user=claims["sub"], tenant=claims["tenant"],
                                     actor=claims["act"]["sub"], scope=body["scope"], now=self.clock())
            return httpx.Response(200, json={"token": token, "expires_at": int(self.clock()) + 600})
        if str(request.url) == AUTH_URL:
            form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
            basic = base64.b64decode(request.headers["authorization"][6:]).decode()
            self.auth.append({"form": form, "client": basic})
            if basic != f"modeling-adapter:{self.secret}":
                return httpx.Response(401, json={"error": "invalid_client"})
            claims = json.loads(base64.urlsafe_b64decode(body_part(form["subject_token"])))
            self.issued += 1
            return httpx.Response(200, json={"access_token": f"at:kbs.{claims['tenant']}.{claims['sub']}:{self.issued}",
                                             "token_type": "Bearer", "expires_in": 900})
        return httpx.Response(404)


def body_part(token: str) -> str:
    part = token.split(".")[1]
    return part + "=" * (-len(part) % 4)


def _caller(minter: TokenMinter, *, scope: str = "onto:read onto:write ks:act", ttl: int = 600,
            now: float | None = None) -> Caller:
    token = minter.mint(audience="onto-hub", user="alice", tenant="tenant-a", actor="plugin:kb-onto", scope=scope,
                        ttl=ttl, now=now)
    claims = json.loads(base64.urlsafe_b64decode(body_part(token)))
    return Caller(key="hub", capabilities=frozenset({"read", "write"}), user="alice", tenant="tenant-a",
                  delegation=Delegation.from_claims(claims, token))


def _identity(upstream: Upstream, minter: TokenMinter, clock: Clock) -> ExchangeIdentity:
    transport = httpx.MockTransport(upstream)
    exchanger = TokenExchanger(token_url=AUTH_URL, client_id="modeling-adapter", client_secret=upstream.secret,
                               audience="knowledge-scaffold", clock=clock, transport=transport)
    return ExchangeIdentity(swarm_token_url=SWARM_URL, ks_audience="ks-auth", swarm_scopes=frozenset({"ks:act"}),
                            actor="agent:kb-modeling", exchanger=exchanger,
                            renewer=Renewer(SWARM_URL, clock=clock, transport=transport),
                            verifier=minter.verifier("onto-hub", clock=clock), clock=clock, transport=transport)


async def test_exchange_narrows_at_swarm_then_exchanges_at_auth_server():
    minter, clock = TokenMinter(), Clock()
    upstream = Upstream(minter, secrets.token_hex(8), clock)
    identity = _identity(upstream, minter, clock)
    caller = _caller(minter, now=clock.now)
    identity.remember(caller)

    first = await identity.token(("tenant-a", "alice"))
    assert first == "at:kbs.tenant-a.alice:1"
    swarm = upstream.swarm[0]
    assert swarm["bearer"] == caller.delegation.token
    assert swarm["body"]["audience"] == "ks-auth" and swarm["body"]["scope"] == "ks:act"
    assert swarm["body"]["actor"] == "plugin:kb-onto"  # the incoming token's actor, which Swarm keeps
    form = upstream.auth[0]["form"]
    assert form["grant_type"] == GRANT_TYPE and form["audience"] == "knowledge-scaffold"
    narrowed = json.loads(base64.urlsafe_b64decode(body_part(form["subject_token"])))
    assert narrowed["aud"] == "ks-auth" and narrowed["scope"] == "ks:act"

    # cached until shortly before it expires
    assert await identity.token(("tenant-a", "alice")) == first
    assert len(upstream.swarm) == 1 and len(upstream.auth) == 1
    # the delegation nears its end while the engine token is still good: renewed at Swarm (aud onto-hub)
    clock.now += 500
    assert await identity.token(("tenant-a", "alice")) == first
    # the engine token nears its end: a new exchange with the renewed delegation
    clock.now += 350
    assert await identity.token(("tenant-a", "alice")) == "at:kbs.tenant-a.alice:2"
    audiences = [call["body"]["audience"] for call in upstream.swarm]
    assert audiences == ["ks-auth", "onto-hub", "ks-auth"]


async def test_exchange_needs_the_ks_scope_and_a_delegation():
    minter, clock = TokenMinter(), Clock()
    upstream = Upstream(minter, secrets.token_hex(8), clock)
    identity = _identity(upstream, minter, clock)
    with pytest.raises(ApiError) as missing:
        await identity.token(("tenant-a", "alice"))
    assert missing.value.code == "auth_required"
    identity.remember(_caller(minter, scope="onto:read onto:write", now=clock.now))
    with pytest.raises(ApiError) as narrow:
        await identity.token(("tenant-a", "alice"))
    assert narrow.value.code == "forbidden"
    assert upstream.swarm == []


async def test_exchange_refused_by_auth_server_and_expired_delegation():
    minter, clock = TokenMinter(), Clock()
    upstream = Upstream(minter, secrets.token_hex(8), clock)
    identity = _identity(upstream, minter, clock)
    identity.exchanger.client_secret = secrets.token_hex(8)  # not the one auth-server knows
    identity.remember(_caller(minter, now=clock.now))
    with pytest.raises(ApiError) as refused:
        await identity.token(("tenant-a", "alice"))
    assert refused.value.code == "auth_required"
    # past its expiry and grant the delegation cannot be renewed any more
    clock.now += 4000
    with pytest.raises(ApiError) as expired:
        await identity.token(("tenant-a", "alice"))
    assert expired.value.code == "auth_required"


async def test_static_identity_logs_in_and_refreshes():
    calls: list[str] = []
    issued = {"n": 0}

    def engine(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/v1/client-config":
            return httpx.Response(200, json={"auth": {"enabled": True}})
        issued["n"] += 1
        return httpx.Response(200, json={"access_token": f"at:builder:{issued['n']}", "refresh_token": "rt:builder",
                                         "expires_in": 900})

    clock = Clock()
    identity = StaticIdentity(engine_url="https://modeling.example.org", username="builder",
                              password=secrets.token_hex(6), clock=clock, transport=httpx.MockTransport(engine))
    assert await identity.token(("t", "anyone")) == "at:builder:1"
    assert await identity.token(("t", "someone-else")) == "at:builder:1"
    clock.now += 900
    assert await identity.token(("t", "anyone")) == "at:builder:2"
    assert calls == ["/api/v1/client-config", "/api/v1/auth/login", "/api/v1/auth/refresh"]


async def test_static_identity_without_engine_auth_sends_no_token():
    def engine(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"auth": {"enabled": False}})

    identity = StaticIdentity(engine_url="https://modeling.example.org", username="", password="",
                              transport=httpx.MockTransport(engine))
    assert await identity.token(("t", "u")) is None


def test_build_identity_requires_the_exchange_settings(tmp_path):
    settings = settings_for("https://modeling.example.org", tmp_path, identity="exchange", trust_mode="required")
    with pytest.raises(ValueError):
        settings.check()
    assert build_identity(settings_for("https://modeling.example.org", tmp_path)).mode == "static"


async def test_a_run_as_a_federated_user(engine, service_key, tmp_path):
    """The whole chain against the fake engine with auth on: every engine call carries the user's exchanged token."""
    engine.auth_enabled = True
    minter = TokenMinter()
    upstream = Upstream(minter, secrets.token_hex(8))
    settings = settings_for(engine.url, tmp_path, identity="exchange", trust_mode="required",
                            jwks_url="https://swarm.example.org/.well-known/jwks.json", swarm_token_url=SWARM_URL,
                            auth_token_url=AUTH_URL, auth_client_secret=upstream.secret)
    app = create_app(settings, identity_transport=httpx.MockTransport(upstream), verifier=minter.verifier("onto-hub"))
    adapter = Adapter(app, service_key)
    token = minter.mint(audience="onto-hub", user="alice", tenant="tenant-a", actor="plugin:kb-onto",
                        scope="onto:read onto:write ks:act")
    try:
        resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "pkg_x", "name": "设备运维本体"})
        assert resp.status_code == 401 and resp.json()["error"]["code"] == "auth_required"
        headers = {"X-Delegation-Token": token}
        resp = await adapter.call("POST", "/v1/workspaces", headers=headers,
                                  json={"package_id": "pkg_x", "name": "设备运维本体"})
        assert resp.status_code == 201, resp.text
        wid = resp.json()["workspace_id"]
        project = next(iter(engine.projects.values()))
        assert project.owner == "kbs.tenant-a.alice"
        resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", headers=headers, json={"mode": "guided"})
        rid = resp.json()["run_id"]
        events = await adapter.wait_finished(rid)
        assert of_type(events, "finished")[-1]["state"] == "completed"
        users = {user for _, path, user in engine.requests if path.startswith("/api/v1/projects/")}
        assert users == {"kbs.tenant-a.alice"}
        assert len(upstream.auth) == 1  # one exchange served the whole run

        # another builder cannot use this engine project (single owner)
        bob = minter.mint(audience="onto-hub", user="bob", tenant="tenant-a", actor="plugin:kb-onto",
                          scope="onto:read onto:write ks:act")
        resp = await adapter.call("GET", f"/v1/workspaces/{wid}", headers={"X-Delegation-Token": bob})
        assert resp.status_code == 403 and resp.json()["error"]["code"] == "forbidden"
    finally:
        await adapter.close()
