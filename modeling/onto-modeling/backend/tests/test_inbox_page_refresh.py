"""Synthetic inbox requests for stale nodes handled on a dedicated page."""

import asyncio
import json

import pytest
from starlette.requests import Request

from app.api import deps
from app.routers import flow as flow_routes
from app.routers import inbox as routes
from app.services.flow import inbox, model


def item(node_id="core.publish", page="publish"):
    action = {"page": page} if page else {"command": "/synthetic-check"}
    return {"id": f"stale:{node_id}", "kind": "stale", "actions": ["refresh", "keep_stale"],
            "_extra": {"node": {"id": node_id, "title": "Synthetic node", "actions": [action]}}}


def request(body):
    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode("utf-8"), "more_body": False}

    return Request({"type": "http", "method": "POST", "path": "/", "headers": []}, receive)


def test_stale_page_detail_has_navigation_but_command_detail_is_unchanged():
    detail = routes._detail("project_alpha", item())
    assert detail["refresh_action"] == {"page": "publish", "label": "前往Synthetic node"}
    assert "页面处理" in detail["impact"]["action"]
    command = routes._detail("project_alpha", item("check", page=""))
    assert set(command) == {"upstream_diff", "impact", "siblings"}


def test_opening_a_page_keeps_the_item_unresolved_and_does_not_record_completion(tmp_path, monkeypatch):
    entry = item()
    monkeypatch.setattr(deps, "require_writable", lambda *_: tmp_path)
    monkeypatch.setattr(inbox, "find", lambda *_: entry)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Navigation must not execute a command or mark the item handled")

    monkeypatch.setattr(flow_routes, "start_node", unexpected)
    monkeypatch.setattr(inbox, "record_handled", unexpected)
    result = asyncio.run(routes.act_on_item("project_alpha", entry["id"], request({"action": "refresh"})))
    assert result == {"item_id": entry["id"], "resolved": False,
                      "result": {"page": "publish"}, "next_item_id": entry["id"]}


@pytest.mark.parametrize("with_command", [False, True])
def test_batch_skips_page_nodes_and_only_starts_an_executable_node(tmp_path, monkeypatch, with_command):
    entries = [item()]
    if with_command:
        entries.append(item("check", page=""))
    monkeypatch.setattr(deps, "require_writable", lambda *_: tmp_path)
    monkeypatch.setattr(deps.workspaces, "project_root", lambda *_: tmp_path)
    monkeypatch.setattr(inbox, "collect", lambda *_: entries)
    monkeypatch.setattr(model, "load_for", lambda *_: {"nodes": [x["_extra"]["node"] for x in entries]})
    started = []

    async def start(_project_id, node_id, _request):
        started.append(node_id)
        return {"task": {"task_id": "synthetic_task"}}

    monkeypatch.setattr(flow_routes, "start_node", start)
    result = asyncio.run(routes.batch("project_alpha", request({"action": "refresh_stale"})))
    assert result["accepted"] == int(with_command)
    assert started == (["check"] if with_command else [])
    assert result["skipped"][0]["id"] == "stale:core.publish"
    assert "页面处理" in result["skipped"][0]["reason"]
    assert result["command_task"] == ({"task_id": "synthetic_task"} if with_command else None)


def test_human_decision_with_a_page_is_not_treated_as_navigation():
    node = item()["_extra"]["node"]
    node["decision"] = {"options": [{"id": "synthetic_option"}]}
    assert routes._refresh_page(node) == ""
