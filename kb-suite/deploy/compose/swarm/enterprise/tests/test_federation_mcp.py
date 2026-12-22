"""Loopback integration of the prepared OAuth connector, workbench, Gateway and official MCP SDK."""
import asyncio
import json
import secrets
import shutil
import socket
import subprocess
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from starlette.responses import JSONResponse
from starlette.routing import Route

pytest.importorskip("identity_center")
swarm = pytest.importorskip("jiuwenswarm")
pytest.importorskip("agent_gateway")
from agent_gateway.channel_manager.web.web_http_dispatch import _build_http_ext
from agent_gateway.common.request_ext import attach_to_metadata, encode_internal_header
from agent_gateway.enterprise.config.manager_config.schemas.template_schemas import McpTemplateCreateRequest
from identity_center.routers.federation_routers import federation_router
from identity_center.security.tokens import decode_access_token
from jiuwenswarm.common import employee_mcp, mcp_dynamic_token_patch as dynamic
from jiuwenswarm.common.mcp_config import build_mcp_server_config, preflight_mcp_server_reachable
from jiuwenswarm.common.request_ext import decode_internal_header, lift_from_metadata, reset_ext
from jiuwenswarm.common.team_mcp_auth import team_mcp_turn_from_config, team_mcp_worker
from jiuwenswarm.enterprise.config.effective.agent_credentials import select_agent_credentials
from jiuwenswarm.enterprise.config.effective.apply_mcp import mcp_entity_to_server_entry
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx
from openjiuwen.core.foundation.tool.auth import auth_callback
from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient
from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import StreamableHttpClient

from test_federation import (  # noqa: F401
    EMPLOYEES, HTTP_CALLBACK, HTTPS_CALLBACK, INTRANET_IDS, demo_idp, provider,
)


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="on"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(250):
                if server.started or task.done():
                    break
                await asyncio.sleep(0.02)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=10)


async def employee_login(service, person):
    """Use the actual employee entry, callback and code-exchange response schema."""
    app = FastAPI()
    app.state.federation_service = service
    prefix = service.public_path("/v1/auth/federation")
    app.include_router(federation_router, prefix=prefix)
    workbench = urlsplit(service.employee_oauth.redirect_uri)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"{workbench.scheme}://{workbench.netloc}",
        headers={"X-Jiuwen-Web-Surface": "user"},
    ) as web, httpx.AsyncClient(trust_env=False) as browser:
        start = await web.get(f"{prefix}/employee-entry")
        assert start.status_code == 303
        signed_in = await browser.post(start.headers["location"], data={
            "username": person, "password": EMPLOYEES[person],
        })
        assert signed_in.status_code == 303
        assert signed_in.headers["location"].split("?", 1)[0] == service.employee_oauth.redirect_uri
        target = await web.get(signed_in.headers["location"])
        assert target.status_code == 303
        query = parse_qs(urlsplit(target.headers["location"]).query)
        assert list(query) == ["federation_code"]
        result = await web.post(f"{prefix}/exchange?surface=user", json={"code": query["federation_code"][0]})
        assert result.status_code == 200
        return result.json()


def workbench_metadata(user_id, bundle):
    frontend = Path(swarm.__file__).parent / "channels/web/frontend"
    node = shutil.which("node")
    assert node, "The workbench integration test requires Node.js"
    process = subprocess.run(  # NOSONAR(S4721) Fixed repository script with synthetic fixtures passed on stdin.
        [str(Path(node).resolve()), str(Path(__file__).with_name("federation_web.cjs").resolve())],
        input=json.dumps({"userId": user_id, "bundle": bundle}), text=True, stdout=subprocess.PIPE,
        cwd=frontend, check=True, timeout=20,
    )
    headers = json.loads(process.stdout)
    ext = _build_http_ext(headers, {})
    assert bool((ext or {}).get("X-User-Token")) == ("federation" in bundle)
    return attach_to_metadata({"user_id": user_id}, ext=decode_internal_header(encode_internal_header(ext)))


@contextmanager
def turn(metadata):
    token = lift_from_metadata(metadata)
    try:
        yield
    finally:
        reset_ext(token)


def gateway_app(cfg, registration, actor, *, sse=False, issued=None):
    mcp = FastMCP("synthetic")
    seen = []

    @mcp.tool()
    async def whoami() -> str:
        """Resolve the authenticated employee using the test directory."""
        headers = request_ctx.get().request.headers
        user = headers.get("authorization")
        valid_actor = secrets.compare_digest(headers.get("x-actor-token", ""), f"Bearer {actor}")
        seen.append((bool(user), valid_actor, "x-actor-token" in headers))
        if not user:
            return "anonymous"
        if issued is not None:
            if "x-user-token" in headers or not any(secrets.compare_digest(user, original) for original in issued):
                return "unexpected credential"
        # Match the synthetic issuer's UserInfo protocol without logging query strings.
        params = {}
        if cfg.userinfo_auth == "query":
            params["params"] = {"access_token": user.removeprefix("Bearer "),
                                "client_id": cfg.client_id, "scope": cfg.scope}
        else:
            params["headers"] = {"Authorization": user}
        async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
            response = await transport.handle_async_request(httpx.Request("GET", cfg.userinfo_endpoint, **params))
            await response.aread()
            return response.json()[cfg.subject_field] if response.status_code == 200 else "invalid"

    async def agent_token(request):
        form = await request.form()
        if form.get("grant_type") != "client_credentials" or any(form.get(k) != v for k, v in registration.items()):
            return JSONResponse({}, status_code=401)
        return JSONResponse({"access_token": actor, "token_type": "Bearer"})

    app = mcp.sse_app() if sse else mcp.streamable_http_app()
    app.routes.append(Route("/agent-token", agent_token, methods=["POST"]))
    return app, seen


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,handoff", [
    ({"single": True, "handoff_access_token": True, "redirect_uri": HTTP_CALLBACK}, True),
    ({"single": True, "userinfo_auth": "bearer", "handoff_access_token": True, "redirect_uri": HTTPS_CALLBACK}, True),
    ({"single": True, "userinfo_auth": "bearer", "handoff_access_token": False}, False),
    ({"single": True, "intranet": True, "handoff_access_token": True}, True),
    ({"single": True, "intranet": True, "wizard_group": "org_a", "handoff_access_token": True,
      "redirect_uri": HTTPS_CALLBACK.replace("/profile/", "/staff/")}, True),
    ({"single": True, "intranet": True, "wizard_group": "org_a", "handoff_access_token": False,
      "redirect_uri": HTTP_CALLBACK.replace("/profile/", "/staff/")}, False),
    ({"single": True, "omit_handoff": True}, False),
    ({"single": True, "intranet": True, "wizard_group": "org_a",
      "redirect_uri": HTTP_CALLBACK.replace("/profile/", "/staff/")}, False),
], indirect=["provider"],
    ids=["query", "bearer", "login-only", "intranet-demo", "intranet-explicit-handoff", "intranet-login-only",
         "omitted-handoff", "wizard-default"])
async def test_oauth_to_official_mcp(provider, handoff, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    service, _ = provider
    cfg = service.employee_oauth
    assert cfg.handoff_access_token is handoff
    subjects = INTRANET_IDS if cfg.subject_prefix else demo_idp.SUBJECTS
    users = {}
    for person in demo_idp.PEOPLE:
        result = await employee_login(service, person)
        uid = decode_access_token(result["access_token"])["sub"]
        assert uid == subjects[person]
        assert ("federation" in result) is handoff
        if handoff:
            assert result["federation"]["connection_id"] == cfg.connection_id
        users[uid] = workbench_metadata(uid, result)

    agent = {"client_id": "synthetic_agent", "client_secret": secrets.token_urlsafe(24)}
    registration = select_agent_credentials(
        {"template_id": "sample", "data": {"managed_agent_clients": {
            agent["client_id"]: {**agent, "runtime_template_id": "runtime"}
        }}},
        {"agent_id": agent["client_id"], "runtime_template_id": "runtime", "agent_template_id": "sample"},
    )
    assert registration
    app, seen = gateway_app(cfg, agent, secrets.token_urlsafe(24))
    original = dict(auth_callback.AuthStrategyRegistry._strategies)
    try:
        dynamic.apply_mcp_dynamic_token_patch()
        async with serve(app) as base:
            async def exercise(marked, registered=True):
                dynamic.apply_dispatched_credentials(SimpleNamespace(
                    agent_client_credentials=registration if registered else None,
                ))
                active = marked and registered
                entry = {"name": "managed" if marked else "plain", "url": f"{base}/mcp",
                         "transport": "streamable-http"}
                if marked:
                    entry["dynamic_token_url"] = f"{base}/agent-token"
                template = mcp_entity_to_server_entry({"enabled": True, "mcp_entry": entry})
                server = build_mcp_server_config(template, server_id_scope="jiuwenswarm")
                endpoint = template.get("dynamic_token_url")
                assert dynamic.mark_dynamic_token_server(server.server_id, endpoint) == marked

                async def session(order):
                    client = StreamableHttpClient(server)
                    first_turn = users.get(order[0])
                    assert first_turn is not None
                    with turn(first_turn):
                        reachable, _ = await preflight_mcp_server_reachable(server, dynamic_token_url=endpoint)
                        assert reachable
                        assert await client.connect(timeout=10)
                    try:
                        for user in order:
                            current_turn = users.get(user)
                            assert current_turn is not None
                            with turn(current_turn):
                                reply = await client.call_tool("whoami", {}, timeout=10)
                            # The directory still returns the original UUID for the forwarded OAuth token.
                            raw_subject = (cfg.subject_prefix or "") + user
                            assert reply == (raw_subject if handoff and active else "anonymous")
                    finally:
                        await client.disconnect(timeout=5)

                try:
                    a, b = users
                    await asyncio.gather(session([a, b, a]), session([b, a, b]))
                    assert seen == [(active and handoff, active, active)] * 6
                    seen.clear()
                finally:
                    if marked:
                        dynamic.unmark_dynamic_token_server(server.server_id)

            await exercise(True)
            await exercise(False)
            if handoff:
                await exercise(True, registered=False)
    finally:
        auth_callback.AuthStrategyRegistry._strategies.clear()
        auth_callback.AuthStrategyRegistry._strategies.update(original)
        dynamic._reset_dynamic_token_state_for_tests()


async def employee_policy(entry, user_id, monkeypatch):
    """Pass the Gateway entity through the real enterprise template loader without Agent registration."""
    from jiuwenswarm.enterprise.config import config_provider
    from jiuwenswarm.enterprise.config.effective import loader

    row = McpTemplateCreateRequest(
        template_id="reports", template_name="Reports", enabled=True, mcp_entry=entry,
    ).model_dump(exclude_none=True)

    async def records(table, *, filters):
        if table == "instance_agent_resource":
            return [{"resource_id": "bot", "ref_template_id": "assistant"}]
        if table == "advanced_config":
            return []
        assert table == "agent_template"
        return [{"template_id": "assistant", "template_ref": {"mcp": ["reports"]}, "data": {}}]

    async def entities(slot, template_ids):
        assert list(template_ids) == ["reports"]
        return [row]

    monkeypatch.setattr(loader, "is_enterprise", lambda: True)
    monkeypatch.setattr(loader.db_queries, "list_records", records)
    monkeypatch.setattr(loader, "_fetch_slot_entities", entities)
    request = SimpleNamespace(metadata={"user_id": user_id, "routing": {"bot_id": "bot"}})
    loader.invalidate_enterprise_config_caches()
    try:
        policy = await loader.load_effective_enterprise_config(request, [loader.TemplateRefSlot.MCP])
        assert policy.agent_client_credentials is None
        merged = config_provider._apply_enterprise_policy({}, policy)
        return SimpleNamespace(policy=policy, config=merged)
    finally:
        loader.invalidate_enterprise_config_caches()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", [{"single": True, "intranet": True}], indirect=True)
@pytest.mark.parametrize("transport,team", [
    ("streamable-http", False), ("sse", False), ("streamable-http", True), ("sse", True),
])
async def test_employee_only_mcp(provider, monkeypatch, transport, team):
    """A remote tool resolves the employee without any Keycloak client or token URL."""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    service, _ = provider
    users = {}
    issued = []
    for person, uid in INTRANET_IDS.items():
        bundle = await employee_login(service, person)
        issued.append("Bearer " + bundle["federation"]["access_token"])
        users[uid] = workbench_metadata(uid, bundle)
    sse = transport == "sse"
    app, seen = gateway_app(service.employee_oauth, {}, secrets.token_urlsafe(24), sse=sse, issued=issued)
    original = dict(auth_callback.AuthStrategyRegistry._strategies)

    async def no_actor(*args, **kwargs):
        pytest.fail("Employee-only calls must never request an Agent token")

    monkeypatch.setattr(dynamic.DynamicTokenProvider, "_get_token", no_actor)
    try:
        async with serve(app) as base:
            entry = {"name": "staff", "url": base + ("/sse" if sse else "/mcp"),
                     "transport": transport, "forward_user_token": True}
            a, b = users
            first_employee = users.get(a)
            assert first_employee is not None
            resolved = await employee_policy(entry, a, monkeypatch)
            template = resolved.config["mcp"]["servers"][0]
            server = build_mcp_server_config(template, server_id_scope="jiuwenswarm")
            if team:
                dynamic.apply_dispatched_credentials(None)
            else:
                from jiuwenswarm.server.runtime.mcp.marketplace import _attach_preset_connector_tools

                card = {}
                with turn(first_employee):
                    await _attach_preset_connector_tools(card, resolved.policy.mcp[0])
                assert "whoami" in [tool["name"] for tool in card.get("tools", [])]

            @contextmanager
            def as_employee(user):
                if team:
                    current = team_mcp_turn_from_config(resolved, users[user], tenant_key="org_a")
                    with team_mcp_worker(lambda: current):
                        yield
                else:
                    with turn(users[user]):
                        yield

            async def session(order):
                client = (SseClient if sse else StreamableHttpClient)(server)
                with as_employee(order[0]):
                    reachable, reason = await preflight_mcp_server_reachable(server)
                    assert reachable, reason
                    assert await client.connect(timeout=10)
                try:
                    for user in order:
                        with as_employee(user):
                            reply = await client.call_tool("whoami", {}, timeout=10)
                        assert reply == "uuid~" + user
                finally:
                    await client.disconnect(timeout=5)

            await asyncio.gather(session([a, b, a]), session([b, a, b]))
            assert seen == [(True, False, False)] * 6
            # No current employee, or a connector outside the Manager policy, must not receive a token.
            assert not (await preflight_mcp_server_reachable(server))[0]
            dynamic.apply_dispatched_credentials(None)
            with turn(first_employee):
                assert not (await preflight_mcp_server_reachable(server))[0]
            # The same template can be used again with the switch cleared and no static credential.
            entry.pop("forward_user_token")
            updated = await employee_policy(entry, a, monkeypatch)
            plain = build_mcp_server_config(updated.config["mcp"]["servers"][0], server_id_scope="jiuwenswarm")
            assert plain.server_id != server.server_id
            client = (SseClient if sse else StreamableHttpClient)(plain)
            with turn(first_employee):
                assert await client.connect(timeout=10)
                try:
                    assert await client.call_tool("whoami", {}, timeout=10) == "anonymous"
                finally:
                    await client.disconnect(timeout=5)
            assert seen[-1] == (False, False, False)
    finally:
        dynamic.apply_dispatched_credentials(None)
        auth_callback.AuthStrategyRegistry._strategies.clear()
        auth_callback.AuthStrategyRegistry._strategies.update(original)
        dynamic._reset_dynamic_token_state_for_tests()


@pytest.mark.parametrize("modification", [
    {"forward_user_token": "true"}, {"dynamic_token_url": "https://login.example.org/token"},
    {"transport": "stdio"}, {"headers": {"aUtHoRiZaTiOn": "static"}},
    {"headers": {"Host": "other.example.org"}}, {"server_tls_verify": False},
    {"url": "https://{host}/mcp"}, {"url": "https://tools.example.org/mcp#fragment"},
])
def test_employee_only_rejects_invalid_preset(modification):
    entry = {"name": "staff", "url": "https://tools.example.org/mcp",
             "transport": "streamable-http", "forward_user_token": True}
    row = {"enabled": True, "mcp_entry": {**entry, **modification}}
    assert mcp_entity_to_server_entry(row) is None
    assert not employee_mcp.policy_endpoints(SimpleNamespace(mcp=[row]))


@pytest.mark.asyncio
async def test_employee_only_checks_live_policy_on_a_pooled_connection():
    entry = {"name": "staff", "url": "https://tools.example.org/mcp",
             "transport": "streamable-http", "forward_user_token": True}
    user = "Bearer " + secrets.token_urlsafe(20)
    target = ("staff", entry["url"])
    endpoint = employee_mcp.CONNECT_ENDPOINT.set(target)
    scope = employee_mcp.ENDPOINTS.set(frozenset({target}))
    auth = dynamic.DynamicTokenProvider({}, {}, "", "reports")
    try:
        with turn({"ext": {"X-User-Token": user}}):
            auth.check_employee_request()
            auth.record_request_token(1, user)
            message = {"jsonrpc": "2.0", "method": "tools/call", "id": 1}
            request = httpx.Request("POST", target[1], json=message)
            result = await anext(auth.async_auth_flow(request))
            assert secrets.compare_digest(result.headers.get("Authorization", ""), user)
            assert "X-Actor-Token" not in result.headers
            # An unbound request must not inherit the previous employee, even on this same connection.
            with pytest.raises(PermissionError):
                await anext(auth.async_auth_flow(httpx.Request("POST", target[1], json=message)))
            auth.record_request_token(1, user)
            with pytest.raises(PermissionError):
                request = httpx.Request("POST", "https://elsewhere.example.org/mcp", json=message)
                await anext(auth.async_auth_flow(request))
            for change in ({"forward_user_token": False}, {"url": "https://tools.example.org/other"}):
                employee_mcp.bind_policy(SimpleNamespace(mcp=[{"mcp_entry": {**entry, **change}}]))
                with pytest.raises(PermissionError):
                    auth.check_employee_request()
        employee_mcp.ENDPOINTS.set(frozenset({target}))
        for invalid in ("", "Basic invalid", "Bearer ", "Bearer bad value", "Bearer bad\r\nvalue"):
            with turn({"ext": {"X-User-Token": invalid}}), pytest.raises(PermissionError):
                auth.check_employee_request()
    finally:
        employee_mcp.ENDPOINTS.reset(scope)
        employee_mcp.CONNECT_ENDPOINT.reset(endpoint)
        await auth.aclose()
