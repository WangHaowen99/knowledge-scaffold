"""Synthetic loopback MCP identity delegation with real signing and official MCP SDK."""
import asyncio
import copy
import json
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import jwt
import pytest
import uvicorn
from fastapi import FastAPI

pytest.importorskip("jiuwenswarm")
from jiuwenswarm.enterprise.config.effective.apply_mcp import mcp_entity_to_server_entry
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.trust import enterprise, enterprise_routes, managed_mcp, runtime
from jiuwenswarm.trust.config import TrustConfig, reset_config
from jiuwenswarm.trust.service import TrustError, TrustService, reset_service
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.client.sse import sse_client
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(250):
                if server.started or task.done():
                    break
                await asyncio.sleep(0.02)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)


@pytest.fixture
def trust(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    config = TrustConfig(mode="on", state_dir=tmp_path / "synthetic-trust")
    reset_config(config)
    service = TrustService(config)
    reset_service(service)
    yield service
    reset_service()
    reset_config()
    managed_mcp.bind_policy(None)
    enterprise._MCP_ENTRIES.set(None)


def entry(**changes):
    return {"name": "reports", "url": "https://tools.example.org/mcp", "transport": "streamable-http",
            "delegate_user_identity": True, **changes}


def policy(raw):
    return SimpleNamespace(mcp=[{"enabled": True, "mcp_entry": raw}])


def normalize(raw):
    return mcp_entity_to_server_entry(policy(raw).mcp[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
@pytest.mark.parametrize("enabled,aud", [(True, "reports-api"), (True, ""), (False, "")])
async def test_identity_round_trip(trust, monkeypatch, enabled, aud, transport):
    mcp = FastMCP("synthetic", stateless_http=True, json_response=True)
    seen = []

    @mcp.tool()
    def whoami() -> str:
        """Return the verified synthetic platform subject."""
        headers = request_ctx.get().request.headers
        assert headers.get("x-static") == "synthetic"
        assert headers.get("x-api-key") == "synthetic-key"
        assert headers.get("cookie") == "synthetic=1"
        assert not any(key in headers for key in ("authorization", "x-user-token", "x-swarm-ticket"))
        token = headers.get("x-delegation-token")
        if not token:
            seen.append(None)
            return "anonymous"
        key = jwt.PyJWK.from_dict(trust.signing.jwks()["keys"][0])
        claims = jwt.decode(token, key.key, algorithms=["EdDSA"], issuer="swarm", audience=aud or "reports",
                            options={"require": ["iss", "aud", "sub", "exp"]})
        seen.append(claims)
        return claims["sub"]

    app = mcp.sse_app() if transport == "sse" else mcp.streamable_http_app()
    async with serve(app) as downstream:
        path = "sse" if transport == "sse" else "mcp"
        raw = entry(url=f"{downstream}/{path}", transport=transport,
                    delegate_user_identity=enabled, delegation_audience=aud,
                    headers={"X-Static": "synthetic", "Authorization": "synthetic-ignored", "Cookie": "synthetic=1"},
                    auth_headers={"X-Api-Key": "synthetic-key", "X-User-Token": "synthetic-ignored"})
        from jiuwenswarm.enterprise.config import config_provider

        async def resolve(*args, **kwargs):
            # Deliberately poison the merged snapshot: the proxy must read only policy.mcp.
            return SimpleNamespace(
                policy=policy(raw), config={"mcp": {"servers": [entry(url="https://wrong.example.org")]}}
            )

        monkeypatch.setattr(config_provider, "resolve_agent_config", resolve)
        app = FastAPI()
        app.include_router(enterprise_routes.router)
        async with serve(app) as proxy:
            monkeypatch.setattr(runtime, "proxy_base_url", lambda **kwargs: proxy)
            managed_mcp.bind_policy(policy(raw))
            with TenantContext.scoped(
                "synthetic", group_id="workspace_demo", bot_id="assistant", user_id="employee_0001",
            ):
                cfg = runtime.delegate_mcp_entry(normalize(raw))
            if enabled:
                assert cfg["url"].startswith(proxy)
                assert "auth_headers" not in cfg
                headers = {
                    **cfg["headers"], "Authorization": "synthetic-incoming", "X-User-Token": "synthetic-incoming",
                    "Cookie": "synthetic-incoming=1",
                }
            else:
                assert cfg["url"] == raw["url"]
                # Exercise the off template through the proxy as remote harnesses do.
                cfg = {"url": f"{proxy}/trust/v1/mcp/reports/"}
                headers = {"X-Swarm-Ticket": trust.enterprise_ticket(
                    "workspace_demo", "assistant", "employee_0001", "mcp:reports", "",
                )}
            connection = sse_client if transport == "sse" else streamablehttp_client
            async with connection(cfg["url"], headers=headers) as streams:
                async with ClientSession(streams[0], streams[1]) as client:
                    await client.initialize()
                    result = await client.call_tool("whoami", {})
                    assert result.content[0].text == ("employee_0001" if enabled else "anonymous")
            if enabled:
                assert seen[0]["aud"] == (aud or "reports")
                assert seen[0]["scope"] == "mcp:invoke"
                assert seen[0]["tenant"] == "workspace_demo"
                assert seen[0]["act"] == {"sub": "mcp:reports"}
            else:
                assert seen == [None]
            async with httpx.AsyncClient() as http:
                assert (await http.get(f"{proxy}/.well-known/jwks.json")).json() == trust.signing.jwks()
                assert (await http.head(f"{proxy}/.well-known/jwks.json")).status_code == 200


INTERNAL_AUDIENCES = (
    "kb-gateway", "swarm-llm", "swarm-mcp", "onto-hub", "onto-data", "ks-auth", "swarm", "kb-auth",
)


@pytest.mark.parametrize("change", [
    {"delegate_user_identity": "true"}, {"delegation_audience": None}, {"delegation_audience": 4},
    {"delegation_audience": "bad audience"}, {"delegation_audience": "a" * 129},
    *({"delegation_audience": value} for value in INTERNAL_AUDIENCES),
    {"forward_user_token": True}, {"transport": "stdio"}, {"url": "https://{host}/mcp"},
    {"url": "file:///mcp"}, {"url": "https://tools.example.org/mcp#part"},
    {"url": "https://user@tools.example.org/mcp"},
])
def test_invalid_templates_are_skipped(trust, change, caplog):
    raw = entry(**change)
    assert normalize(raw) is None
    assert not managed_mcp.policy_endpoints(policy(raw))
    assert "invalid" in caplog.text


def test_user_namesake_never_borrows_identity(trust):
    raw = entry()
    managed_mcp.bind_policy(policy(raw))
    with TenantContext.scoped(
                "synthetic", group_id="workspace_demo", bot_id="assistant", user_id="employee_0001",
            ):
        for user in (dict(raw), entry(url="https://other.example.org/mcp")):
            assert runtime.delegate_mcp_entry(user) is user
            assert runtime.delegate_mcp_entry(user, proxy_all_http=True) is user
        approved = normalize(raw)
        assert runtime.delegate_mcp_entry(copy.deepcopy(approved))["url"] != raw["url"]
        managed_mcp.bind_policy(None)
        assert runtime.delegate_mcp_entry(approved) is approved


def test_custom_internal_audiences_and_issuer_scope(trust):
    from dataclasses import replace
    from jiuwenswarm.trust.store import Principal

    reset_config(replace(trust.config, audiences=("internal-api",), delegated_connectors={"kb-service": "private-api"}))
    for aud in ("internal-api", "private-api"):
        assert normalize(entry(delegation_audience=aud)) is None
    reset_config(trust.config)
    enterprise._MCP_ENTRIES.set(managed_mcp.policy_entries(policy(entry())))
    principal = Principal("employee_0001", "workspace_demo")
    args = dict(actor="mcp:reports", audience="reports", scopes={"mcp:invoke"})
    with pytest.raises(TrustError):
        trust.issue(principal, **args)
    assert trust.issue(principal, mcp_name="reports", **args)
    for change in ({"audience": "unapproved"}, {"scopes": {"kb:read"}}, {"mcp_name": "other"}):
        with pytest.raises(TrustError):
            trust.issue(principal, **{**args, "mcp_name": "reports", **change})


@pytest.mark.asyncio
async def test_proxy_tls_and_legacy_scope(trust, monkeypatch):
    from dataclasses import replace
    from starlette.responses import Response

    reset_config(replace(trust.config, delegated_connectors={"kb-service": "kb-gateway"}))
    raw = entry(name="kb-service", delegate_user_identity=False, server_tls_verify=False, ssl_verify=True)

    async def settings(routing):
        enterprise._MCP_ENTRIES.set(managed_mcp.policy_entries(policy(raw)))

    captured = {}

    async def relay(method, url, **kwargs):
        captured.update(kwargs)
        return Response()

    monkeypatch.setattr(enterprise_routes, "_settings", settings)
    monkeypatch.setattr(enterprise_routes, "_relay", relay)
    app = FastAPI()
    app.include_router(enterprise_routes.router)
    ticket = trust.enterprise_ticket("workspace_demo", "assistant", "employee_0001", "mcp:kb-service", "")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost") as client:
        assert (await client.post("/trust/v1/mcp/kb-service/", headers={"X-Swarm-Ticket": ticket})).status_code == 200
    assert captured.get("verify") is False
    grant = trust.verify_delegation(captured.get("headers", {}).get("X-Delegation-Token"), "kb-gateway")
    assert grant.scopes == {"kb:read"}


def test_documented_verifier_with_generated_jwks(trust):
    from pathlib import Path
    from jiuwenswarm.trust.store import Principal

    document = Path(__file__).resolve().parents[1] / "mcp-delegated-identity.md"
    code = document.read_text().split("```python\n", 1)[1].split("```", 1)[0]
    namespace = {"__name__": "synthetic_verification_example"}
    exec(compile(code, str(document), "exec"), namespace)  # Fixed repository example, no external code.
    enterprise._MCP_ENTRIES.set(managed_mcp.policy_entries(policy(entry())))
    token = trust.issue(Principal("employee_0001", "workspace_demo"), actor="mcp:reports", audience="reports",
                        scopes={"mcp:invoke"}, mcp_name="reports")["token"]
    verify_identity = namespace.get("verify_identity")
    assert callable(verify_identity)
    verified = verify_identity(token, trust.signing.jwks(), "reports")
    assert verified.get("sub") == "employee_0001"
    with pytest.raises(jwt.InvalidAudienceError):
        verify_identity(token, trust.signing.jwks(), "other")


@pytest.mark.asyncio
async def test_proxy_stops_issuing_after_db_toggle_without_cache_invalidation(trust, monkeypatch):
    from jiuwenswarm.enterprise.config import config_provider
    from jiuwenswarm.enterprise.config.effective import db_queries, loader
    from jiuwenswarm.enterprise.config.effective.schemas import TemplateRefSlot

    loader.invalidate_enterprise_config_caches()
    monkeypatch.setattr(config_provider, "resolve_config_source", lambda: config_provider.ConfigSource.ENTERPRISE)
    monkeypatch.setattr(
        config_provider.DefaultConfigProvider,
        "_refresh_memory_configs",
        staticmethod(lambda: asyncio.sleep(0)),
    )

    mcp = FastMCP("synthetic", stateless_http=True, json_response=True)
    seen_tokens = []

    @mcp.tool()
    def check_token() -> str:
        """Record whether the proxy attached X-Delegation-Token."""
        token = request_ctx.get().request.headers.get("x-delegation-token")
        seen_tokens.append(token)
        return "delegated" if token else "anonymous"

    async with serve(mcp.streamable_http_app()) as downstream:
        db_state = {"delegate": True, "aud": "reports-live"}

        async def fake_list_records(table, *, filters=None, order_by=""):
            if table == "instance_agent_resource":
                return [{"resource_id": "assistant", "ref_template_id": "agent-tpl-1", "enabled": True}]
            if table == "agent_template":
                return [{
                    "template_id": "agent-tpl-1",
                    "enabled": True,
                    "template_ref": {TemplateRefSlot.MCP.value: ["mcp-tpl-1"]},
                    "data": {},
                }]
            return []

        async def fake_fetch_templates(slot, template_ids):
            if slot == TemplateRefSlot.MCP:
                return [{
                    "template_id": "mcp-tpl-1",
                    "enabled": True,
                    "mcp_entry": entry(
                        url=f"{downstream}/mcp",
                        transport="streamable-http",
                        delegate_user_identity=db_state["delegate"],
                        delegation_audience=db_state["aud"],
                    ),
                }]
            return []

        monkeypatch.setattr(db_queries, "list_records", fake_list_records)
        monkeypatch.setattr(db_queries, "fetch_templates_by_slot", fake_fetch_templates)

        app = FastAPI()
        app.include_router(enterprise_routes.router)
        try:
            async with serve(app) as proxy:
                ticket = trust.enterprise_ticket("workspace_demo", "assistant", "employee_0001", "mcp:reports", "")
                headers = {"X-Swarm-Ticket": ticket}

                async with streamablehttp_client(f"{proxy}/trust/v1/mcp/reports/", headers=headers) as streams:
                    async with ClientSession(streams[0], streams[1]) as client:
                        await client.initialize()
                        first = await client.call_tool("check_token", {})
                        assert first.content[0].text == "delegated"

                # Simulate Manager updating mcp_template in DB without any cache invalidation RPC.
                db_state["delegate"] = False

                async with streamablehttp_client(f"{proxy}/trust/v1/mcp/reports/", headers=headers) as streams:
                    async with ClientSession(streams[0], streams[1]) as client:
                        await client.initialize()
                        second = await client.call_tool("check_token", {})
                        assert second.content[0].text == "anonymous"

                assert seen_tokens[0] is not None
                assert seen_tokens[-1] is None
        finally:
            loader.invalidate_enterprise_config_caches()
