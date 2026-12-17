# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Use synthetic routes, real dispatch and a temporary lifecycle store."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.channel_manager.web.lifecycle_handlers import _session_target_error
from agent_gateway.channel_manager.web.outbound import bind_http_session
from jiuwenswarm.common.request_identity import apply_routing_metadata
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.session import lifecycle as lc, session_metadata
from jiuwenswarm.server.runtime.session.session_archive import SessionArchiveService
from jiuwenswarm.server.worker.execution_requests import ExecutionRequests


@pytest.fixture
def store(monkeypatch, tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(lc, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions)
    return sessions


def write_record(kind, target, state):
    lc.atomic_json(lc.resource_path(kind, target), {
        "blocked": True, "deleted": state == "delete",
        "operation": {"kind": state, "status": "completed"},
    })


def dispatch(method, sid, params, *, user="demo-user", channel="web"):
    host = ExecutionRequests()
    host.services = SimpleNamespace(send=AsyncMock(), encode_response=Mock())
    host._dispatch_gateway_adapter_request = AsyncMock(return_value=True)
    request = AgentRequest(
        request_id="synthetic-request", channel_id=channel, session_id=sid, user_id=user,
        req_method=ReqMethod(method), params=params,
        metadata=apply_routing_metadata({}, {
            "user_id": user, "group_id": "demo-group", "bot_id": "demo-bot",
        }),
    )
    asyncio.run(host.dispatch_parsed_request(None, request, asyncio.Lock()))
    if host._dispatch_gateway_adapter_request.await_count:
        return "admitted"
    response = host.services.encode_response.call_args.args[0]
    return response.payload["code"]


@pytest.mark.parametrize("method", [
    "team.list", "team.quota.get", "agent_templates.list", "agent_groups.list",
    "mcp.list", "mcp.sources.providers", "models.list", "locale.get_conf",
    "skills.list", "plugins.list",
])
@pytest.mark.parametrize("state", ["new", "delete", "archive"])
def test_catalog_without_task(store, method, state):
    sid, params = bind_http_session(method, {"user_id": "demo-user"}, bind_param=False)
    if state != "new":
        write_record("session", sid, state)
    assert dispatch(method, sid, params) == "admitted"


@pytest.mark.parametrize("state", ["delete", "archive"])
def test_install_reaches_connector_and_connects(store, monkeypatch, state):
    from e2a.gateway_normalize import e2a_from_agent_fields
    from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
    from jiuwenswarm.server.context import RequestContext
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.mcp import connection_ops, marketplace

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")

    identity = {"user_id": "demo-user", "group_id": "demo-group", "bot_id": "demo-bot"}
    sid, params = bind_http_session("mcp.install", {**identity, "id": "demo-asset"}, bind_param=False)
    write_record("session", sid, state)
    envelope = e2a_from_agent_fields(
        request_id="synthetic-install", channel_id="web", session_id=sid, user_id=identity["user_id"],
        req_method="mcp.install", params=params,
        metadata=apply_routing_metadata({}, identity),
    )
    request = e2a_to_agent_request(envelope)
    install = AsyncMock(return_value={"name": "demo-connector"})
    monkeypatch.setattr(marketplace, "install_hub_mcp", install)
    host = ExecutionRequests()
    host.services = SimpleNamespace(send=AsyncMock(), encode_response=Mock())
    connect = AsyncMock(return_value={"type": "connected"})
    monkeypatch.setattr(connection_ops, "run_mcp_connect_flow", connect)
    manager = JiuWenSwarm.__new__(JiuWenSwarm)
    source = Mock()
    monkeypatch.setattr(manager, "_ensure_connector_source_manager", lambda: source)
    sink = SimpleNamespace(send_response=AsyncMock())
    ctx = RequestContext(
        request=request, sink=sink, services=SimpleNamespace(agent_manager=manager),
        connection_id="synthetic-connection",
    )
    monkeypatch.setattr("jiuwenswarm.server.context.build_ws_request_context", lambda *_: ctx)
    asyncio.run(host.dispatch_parsed_request(None, request, asyncio.Lock()))
    host.services.encode_response.assert_not_called()
    sink.send_response.assert_awaited_once()
    result = sink.send_response.await_args.args[0]
    assert result.ok, result.payload
    assert result.payload["type"] == "installed"
    install.assert_awaited_once_with(
        "demo-asset", source_id=None, version_id=None, package_name=None, metadata=request.metadata, manager=source,
    )
    connect.assert_awaited_once_with(
        SimpleNamespace(agent_manager=manager), "demo-connector", rollback_on_probe_failure=False,
    )


@pytest.mark.parametrize("method,sid,params", [
    ("mcp.install", "task-a", {}),
    ("mcp.connect", "shared_user_demo-user", {"session_id": "task-a"}),
    ("mcp.install", "shared_user_demo-user", {"project_id": "project-a"}),
    ("mcp.install", "shared_user_other", {}),
    ("mcp.install", "shared_user_demo-user", {"user_id": "other"}),
    ("mcp.uninstall", "shared_user_demo-user", {}),
    ("mcp_app.call_tool", "shared_user_demo-user", {}),
    ("team.list", "task-a", {}),
    ("agent_templates.list", "shared_user_demo-user", {"session_id": "task-a"}),
    ("mcp.list", "shared_user_demo-user", {"project_id": "project-a"}),
    ("agent_templates.delete", "shared_user_demo-user", {}),
    ("chat.send", "task-a", {}),
])
def test_real_targets_and_writes_still_guarded(store, method, sid, params):
    kind = "project" if "project_id" in params else "session"
    target = params.get(kind + "_id", sid)
    write_record(kind, target, "delete")
    assert dispatch(method, sid, params) == "NOT_FOUND"


@pytest.mark.parametrize("method", [
    "mcp.connect", "mcp.save_credentials", "mcp.oauth.start", "mcp.wait_auth", "mcp.cancel_connect",
])
def test_connector_setup_after_install(store, method):
    sid, params = bind_http_session(method, {"user_id": "demo-user"}, bind_param=False)
    write_record("session", sid, "delete")
    assert dispatch(method, sid, params) == "admitted"


@pytest.mark.parametrize("user,channel", [("", "web"), ("demo-user", "cli")])
def test_install_requires_web_identity(store, user, channel):
    sid = "shared_user_demo-user"
    write_record("session", sid, "delete")
    assert dispatch("mcp.install", sid, {}, user=user, channel=channel) == "NOT_FOUND"


def test_install_respects_owner_denial(store, monkeypatch):
    monkeypatch.setattr("jiuwenswarm.trust.runtime.session_owner_denial", lambda *_: "denied")
    assert dispatch("mcp.install", "shared_user_demo-user", {}) == "FORBIDDEN"


def test_internal_route_not_in_task_lists(store, monkeypatch):
    route = store / "shared_user_demo-user"
    route.mkdir()
    monkeypatch.setattr(session_metadata, "_build_project_lookup", lambda: ({}, {}))
    assert session_metadata.get_all_sessions_metadata() == ([], 0)
    assert not SessionArchiveService._listable_archived_directory(route, store.resolve())


@pytest.mark.parametrize("method", ["session.delete", "session.archive", "session.unarchive"])
def test_guard_lifecycle_targets_not_caller_context(method):
    route = "shared_user_demo-user"
    assert _session_target_error(method, {"session_id": route})
    mixed = {"session_ids": ["task-a", route]}
    assert _session_target_error(method, mixed)
    with pytest.raises(lc.LifecycleError, match="internal route"):
        lc.parse_ids(mixed, delete=method == "session.delete")
    assert _session_target_error(method, {"session_id": route, "session_ids": ["task-a"]}) is None
    assert lc.parse_ids({"session_ids": ["task-a"]}) == ["task-a"]
