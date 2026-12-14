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


def dispatch(method, sid, params):
    host = ExecutionRequests()
    host.services = SimpleNamespace(send=AsyncMock(), encode_response=Mock())
    host._dispatch_gateway_adapter_request = AsyncMock(return_value=True)
    request = AgentRequest(
        request_id="synthetic-request", channel_id="web", session_id=sid,
        req_method=ReqMethod(method), params=params,
        metadata=apply_routing_metadata({}, {
            "user_id": "demo-user", "group_id": "demo-group", "bot_id": "demo-bot",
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


@pytest.mark.parametrize("method,sid,params", [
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
