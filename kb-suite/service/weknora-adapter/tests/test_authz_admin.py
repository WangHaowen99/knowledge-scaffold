"""Tests for /v1/authz-admin control-plane endpoints and serialized sync_now."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from weknora_adapter import client as client_mod
from weknora_adapter.app import create_app
from weknora_adapter.authz_admin import AdminWeKnora, parse_admin_tenant_keys
from weknora_adapter.authz_sync.reader import (
    Agent,
    Library,
    Membership,
    OrgMember,
    Share,
    Snapshot,
    User,
)
from weknora_adapter.authz_sync.runner import Runner
from weknora_adapter.client import WeKnora


def _snapshot() -> Snapshot:
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return Snapshot(
        at=at,
        tenants=(100, 200),
        organizations=("org-alpha",),
        tenant_names={100: "工作空间甲", 200: "工作空间乙"},
        organization_names={"org-alpha": "共享空间甲"},
        users=(
            User("u-owner", True, "owner@example.com", "owner_name"),
            User("u-viewer", True, "viewer@example.com", "viewer_name"),
            User("u-no-email", True, None, "no_email_name"),
        ),
        memberships=(
            Membership("u-owner", 100, "owner", "active"),
            Membership("u-viewer", 100, "viewer", "active"),
        ),
        libraries=(
            Library("kb-1", 100, "u-owner", False, "测试知识库一"),
            Library("kb-2", 200, None, True, "临时知识库二"),
        ),
        org_members=(
            OrgMember("org-alpha", 100, "admin"),
            OrgMember("org-alpha", 200, "editor"),
        ),
        shares=(Share("sh-1", "kb-1", "org-alpha", 100, "viewer"),),
        agent_shares=(Share("ash-1", "ag-1", "org-alpha", 100, "viewer"),),
        agents=(Agent("ag-1", 100, "selected", ("kb-1",), "测试智能体"),),
    )


def _dummy_weknora() -> WeKnora:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"success": True, "data": []}))
    return WeKnora(httpx.AsyncClient(base_url="https://weknora.example/api/v1", transport=transport))


def _make_runner(snapshot: Snapshot | None = None) -> tuple[Runner, SimpleNamespace, SimpleNamespace, SimpleNamespace]:
    reader = SimpleNamespace(read=AsyncMock(return_value=snapshot or _snapshot()))
    client = SimpleNamespace(replace=AsyncMock(return_value={"added": 0, "updated": 0, "deleted": 0}))
    evaluator = SimpleNamespace(evaluate=AsyncMock(side_effect=lambda rows, *, context: [True] * len(rows)))
    runner = Runner(reader, client, evaluator)
    return runner, reader, client, evaluator


@pytest.fixture
def env_reset(monkeypatch):
    client_mod.get_settings.cache_clear()
    monkeypatch.setenv("WEKNORA_API_BASE", "https://weknora.example/api/v1")
    monkeypatch.setenv("WEKNORA_API_KEY", "test-base-key")
    monkeypatch.setenv("WEKNORA_ADAPTER_KEY", "test-adapter-key")
    monkeypatch.delenv("WEKNORA_AUTHZ_ADMIN_KEY", raising=False)
    monkeypatch.delenv("WEKNORA_ADMIN_TENANT_KEYS", raising=False)
    monkeypatch.setenv("WEKNORA_AUTHZ_SYNC_ENABLED", "false")
    yield
    client_mod.get_settings.cache_clear()


def test_parse_admin_tenant_keys_validation(monkeypatch):
    assert parse_admin_tenant_keys("") == {}
    monkeypatch.setenv("ADMIN_KEY_100", "wk-admin-100")
    monkeypatch.setenv("ADMIN_KEY_200", "wk-admin-200")
    assert parse_admin_tenant_keys("100=ADMIN_KEY_100, 200=ADMIN_KEY_200") == {
        "100": "wk-admin-100",
        "200": "wk-admin-200",
    }
    with pytest.raises(ValueError, match="缺少"):
        parse_admin_tenant_keys("100=MISSING_ADMIN_KEY")
    monkeypatch.setenv("ADMIN_KEY_DUP", "wk-admin-100")
    with pytest.raises(ValueError, match="同一管理通道密钥"):
        parse_admin_tenant_keys("100=ADMIN_KEY_100,200=ADMIN_KEY_DUP")
    with pytest.raises(ValueError, match="格式错误"):
        parse_admin_tenant_keys("default=ADMIN_KEY_100")


def test_authz_admin_disabled_returns_404(env_reset):
    app = create_app(_dummy_weknora(), admin_client=AdminWeKnora({}))
    with TestClient(app) as tc:
        resp = tc.get("/v1/authz-admin/state", headers={"Authorization": "Bearer any", "X-Operator": "op-1"})
        assert resp.status_code == 404


def test_authz_admin_auth_and_operator_checks(env_reset, monkeypatch):
    monkeypatch.setenv("WEKNORA_AUTHZ_ADMIN_KEY", "secret-admin-key")
    client_mod.get_settings.cache_clear()
    runner, _, _, _ = _make_runner()
    app = create_app(_dummy_weknora(), admin_client=AdminWeKnora({}))
    with TestClient(app) as tc:
        app.state.authz_sync = runner

        # Missing / wrong key -> 401
        assert tc.get("/v1/authz-admin/state", headers={"X-Operator": "op-1"}).status_code == 401
        assert (
            tc.get(
                "/v1/authz-admin/state",
                headers={"Authorization": "Bearer wrong-key", "X-Operator": "op-1"},
            ).status_code
            == 401
        )
        # Adapter key cannot access admin route -> 401
        assert (
            tc.get(
                "/v1/authz-admin/state",
                headers={"Authorization": "Bearer test-adapter-key", "X-Operator": "op-1"},
            ).status_code
            == 401
        )
        # Missing X-Operator -> 400
        resp = tc.get(
            "/v1/authz-admin/state",
            headers={"Authorization": "Bearer secret-admin-key"},
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "missing_operator"


def test_get_state_returns_complete_snapshot(env_reset, monkeypatch):
    monkeypatch.setenv("WEKNORA_AUTHZ_ADMIN_KEY", "secret-admin-key")
    client_mod.get_settings.cache_clear()
    runner, _, _, _ = _make_runner()
    app = create_app(_dummy_weknora(), admin_client=AdminWeKnora({}))
    with TestClient(app) as tc:
        app.state.authz_sync = runner
        resp = tc.get(
            "/v1/authz-admin/state",
            headers={"Authorization": "Bearer secret-admin-key", "X-Operator": "admin@example.com"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["at"] == "2026-01-01T00:00:00+00:00"
        assert [w["id"] for w in data["workspaces"]] == ["100", "200"]
        assert data["workspaces"][0]["name"] == "工作空间甲"
        assert len(data["workspaces"][0]["members"]) == 2
        assert data["workspaces"][0]["members"][0]["username"] == "owner_name"
        assert data["workspaces"][0]["members"][0]["status"] == "active"
        assert [u["id"] for u in data["users"]] == ["u-no-email", "u-owner", "u-viewer"]
        assert [k["name"] for k in data["kbs"]] == ["测试知识库一", "临时知识库二"]
        assert data["shared_spaces"] == [
            {
                "id": "org-alpha",
                "name": "共享空间甲",
                "workspaces": [
                    {"workspace_id": "100", "role": "admin"},
                    {"workspace_id": "200", "role": "editor"},
                ],
            }
        ]
        assert data["kb_shares"] == [
            {
                "id": "sh-1",
                "kb_id": "kb-1",
                "kb_authz_id": "wk_kb-1",
                "space_id": "org-alpha",
                "source_workspace_id": "100",
                "permission": "viewer",
            }
        ]
        assert data["agent_shares"] == [
            {
                "id": "ash-1",
                "agent_id": "ag-1",
                "agent_name": "测试智能体",
                "space_id": "org-alpha",
                "source_workspace_id": "100",
                "permission": "viewer",
                "kb_selection_mode": "selected",
                "knowledge_bases": ["kb-1"],
            }
        ]


def test_member_crud_and_immediate_sync(env_reset, monkeypatch, caplog):
    monkeypatch.setenv("WEKNORA_AUTHZ_ADMIN_KEY", "secret-admin-key")
    client_mod.get_settings.cache_clear()

    recorded: list[tuple[str, str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        recorded.append((request.headers["X-API-Key"], request.method, request.url.path, body))
        if request.method == "POST" and request.url.path.endswith("/members"):
            if body and body.get("email") == "owner@example.com":
                return httpx.Response(409, json={"success": False, "error": {"code": "conflict", "message": "already member"}})
            return httpx.Response(201, json={"success": True, "data": {"user_id": "u-viewer", "role": body["role"]}})
        if request.method == "PUT":
            return httpx.Response(200, json={"success": True})
        if request.method == "DELETE":
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404, json={"success": False, "error": {"message": "not found"}})

    admin_client = AdminWeKnora(
        {
            "100": httpx.AsyncClient(
                base_url="https://weknora.example/api/v1",
                headers={"X-API-Key": "admin-key-100"},
                transport=httpx.MockTransport(handler),
            )
        }
    )
    runner, _, sync_client, evaluator = _make_runner()
    headers = {"Authorization": "Bearer secret-admin-key", "X-Operator": "op-alice"}

    app = create_app(_dummy_weknora(), admin_client=admin_client)
    with caplog.at_level("INFO", logger="weknora_adapter.authz_admin"):
        with TestClient(app) as tc:
            app.state.authz_sync = runner

            # Reject owner role -> 422
            r = tc.post("/v1/authz-admin/workspaces/100/members", json={"user_id": "u-viewer", "role": "owner"}, headers=headers)
            assert r.status_code == 422

            # Reject unconfigured workspace -> 501
            r = tc.post("/v1/authz-admin/workspaces/200/members", json={"user_id": "u-viewer", "role": "viewer"}, headers=headers)
            assert r.status_code == 501

            # Reject user missing email -> 422
            r = tc.post("/v1/authz-admin/workspaces/100/members", json={"user_id": "u-no-email", "role": "viewer"}, headers=headers)
            assert r.status_code == 422

            # Upstream 409 conflict passthrough
            r = tc.post("/v1/authz-admin/workspaces/100/members", json={"user_id": "u-owner", "role": "admin"}, headers=headers)
            assert r.status_code == 409

            # Add member succeeds and triggers sync
            r = tc.post("/v1/authz-admin/workspaces/100/members", json={"user_id": "u-viewer", "role": "contributor"}, headers=headers)
            assert r.status_code == 200
            assert r.json()["sync"]["error"] is None
            assert recorded[-1] == ("admin-key-100", "POST", "/api/v1/tenants/100/members", {"email": "viewer@example.com", "role": "contributor"})
            assert sync_client.replace.await_count == 3
            assert evaluator.evaluate.await_count > 0

            # Update member role succeeds and forces sync even if snapshot hash unchanged
            sync_client.replace.reset_mock()
            r = tc.put("/v1/authz-admin/workspaces/wk_t100/members/u-viewer", json={"role": "admin"}, headers=headers)
            assert r.status_code == 200
            assert recorded[-1] == ("admin-key-100", "PUT", "/api/v1/tenants/100/members/u-viewer", {"role": "admin"})
            assert sync_client.replace.await_count == 3

            # URL-encoded ext:wk/ user id also works
            sync_client.replace.reset_mock()
            r = tc.put("/v1/authz-admin/workspaces/100/members/ext%3Awk%2Fu-viewer", json={"role": "viewer"}, headers=headers)
            assert r.status_code == 200
            assert recorded[-1] == ("admin-key-100", "PUT", "/api/v1/tenants/100/members/u-viewer", {"role": "viewer"})
            assert sync_client.replace.await_count == 3

            # Delete member succeeds and triggers sync
            sync_client.replace.reset_mock()
            r = tc.delete("/v1/authz-admin/workspaces/100/members/u-viewer", headers=headers)
            assert r.status_code == 200
            assert recorded[-1] == ("admin-key-100", "DELETE", "/api/v1/tenants/100/members/u-viewer", None)
            assert sync_client.replace.await_count == 3

    assert any("operator=op-alice" in rec.message and "action=add_member" in rec.message for rec in caplog.records)


def test_kb_share_crud_and_error_passthrough(env_reset, monkeypatch):
    monkeypatch.setenv("WEKNORA_AUTHZ_ADMIN_KEY", "secret-admin-key")
    client_mod.get_settings.cache_clear()

    recorded: list[tuple[str, str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else None
        recorded.append((request.headers["X-API-Key"], request.method, request.url.path, body))
        if request.method == "POST":
            return httpx.Response(201, json={"success": True, "data": {"id": "sh-new", "permission": body["permission"]}})
        if request.method == "PUT":
            if request.url.path.endswith("/sh-missing"):
                return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "share not found"}})
            return httpx.Response(200, json={"success": True, "message": "updated"})
        if request.method == "DELETE":
            return httpx.Response(200, json={"success": True, "message": "deleted"})
        return httpx.Response(400, json={"success": False})

    admin_client = AdminWeKnora(
        {
            "100": httpx.AsyncClient(
                base_url="https://weknora.example/api/v1",
                headers={"X-API-Key": "admin-key-100"},
                transport=httpx.MockTransport(handler),
            )
        }
    )
    runner, _, sync_client, _ = _make_runner()
    headers = {"Authorization": "Bearer secret-admin-key", "X-Operator": "op-bob"}

    app = create_app(_dummy_weknora(), admin_client=admin_client)
    with TestClient(app) as tc:
        app.state.authz_sync = runner

        # Invalid permission -> 422
        r = tc.post("/v1/authz-admin/kbs/kb-1/shares", json={"space_id": "org-alpha", "permission": "owner"}, headers=headers)
        assert r.status_code == 422

        # KB in workspace without admin key -> 501
        r = tc.post("/v1/authz-admin/kbs/kb-2/shares", json={"space_id": "org-alpha", "permission": "viewer"}, headers=headers)
        assert r.status_code == 501

        # Unknown KB -> 404
        r = tc.post("/v1/authz-admin/kbs/kb-unknown/shares", json={"space_id": "org-alpha", "permission": "viewer"}, headers=headers)
        assert r.status_code == 404

        # Create share (accepts wk_ prefix too)
        r = tc.post("/v1/authz-admin/kbs/wk_kb-1/shares", json={"space_id": "org-alpha", "permission": "editor"}, headers=headers)
        assert r.status_code == 200
        assert r.json()["share"]["id"] == "sh-new"
        assert recorded[-1] == (
            "admin-key-100",
            "POST",
            "/api/v1/knowledge-bases/kb-1/shares",
            {"organization_id": "org-alpha", "permission": "editor"},
        )
        assert sync_client.replace.await_count == 3

        # Update share -> upstream 404 passthrough (no sync triggered)
        sync_client.replace.reset_mock()
        r = tc.put("/v1/authz-admin/kbs/kb-1/shares/sh-missing", json={"permission": "admin"}, headers=headers)
        assert r.status_code == 404
        assert sync_client.replace.await_count == 0

        # Update share success
        r = tc.put("/v1/authz-admin/kbs/kb-1/shares/sh-1", json={"permission": "admin"}, headers=headers)
        assert r.status_code == 200
        assert recorded[-1] == ("admin-key-100", "PUT", "/api/v1/knowledge-bases/kb-1/shares/sh-1", {"permission": "admin"})
        assert sync_client.replace.await_count == 3

        # Delete share success
        sync_client.replace.reset_mock()
        r = tc.delete("/v1/authz-admin/kbs/kb-1/shares/sh-1", headers=headers)
        assert r.status_code == 200
        assert recorded[-1] == ("admin-key-100", "DELETE", "/api/v1/knowledge-bases/kb-1/shares/sh-1", None)
        assert sync_client.replace.await_count == 3


async def test_sync_now_serializes_coalesces_and_forces_compare():
    snapshot = _snapshot()
    in_flight = 0
    max_concurrent = 0
    first_entered = asyncio.Event()
    allow_first_finish = asyncio.Event()
    read_calls = 0

    async def slow_read():
        nonlocal in_flight, max_concurrent, read_calls
        read_calls += 1
        in_flight += 1
        max_concurrent = max(max_concurrent, in_flight)
        if read_calls == 1:
            first_entered.set()
            await allow_first_finish.wait()
        await asyncio.sleep(0.01)
        in_flight -= 1
        return snapshot

    reader = SimpleNamespace(read=AsyncMock(side_effect=slow_read))
    client = SimpleNamespace(replace=AsyncMock(return_value={"added": 0, "updated": 0, "deleted": 0}))
    evaluator = SimpleNamespace(evaluate=AsyncMock(side_effect=lambda rows, *, context: [True] * len(rows)))
    runner = Runner(reader, client, evaluator, compare_seconds=3600)

    # Start a background periodic round
    bg = asyncio.create_task(runner.once())
    await first_entered.wait()

    # While background round is running, fire two concurrent sync_now calls
    t1 = asyncio.create_task(runner.sync_now(timeout=5.0))
    t2 = asyncio.create_task(runner.sync_now(timeout=5.0))
    await asyncio.sleep(0.02)
    assert not t1.done() and not t2.done()

    # Release the background round; both sync_now callers should coalesce into ONE follow-up forced round
    allow_first_finish.set()
    await bg
    res1, res2 = await asyncio.gather(t1, t2)

    assert max_concurrent == 1
    assert read_calls == 2  # 1 background + 1 coalesced follow-up
    assert res1 == res2
    assert res1["error"] is None
    assert res1["comparison"] is not None
    # Both rounds wrote all 3 stages because the follow-up forced write despite unchanged hash
    assert client.replace.await_count == 6
    assert evaluator.evaluate.await_count >= 2


def test_post_sync_timeout_returns_504(env_reset, monkeypatch):
    monkeypatch.setenv("WEKNORA_AUTHZ_ADMIN_KEY", "secret-admin-key")
    client_mod.get_settings.cache_clear()

    async def very_slow_read():
        await asyncio.sleep(2.0)
        return _snapshot()

    reader = SimpleNamespace(read=AsyncMock(side_effect=very_slow_read))
    client = SimpleNamespace(replace=AsyncMock(return_value={"added": 0, "updated": 0, "deleted": 0}))
    evaluator = SimpleNamespace(evaluate=AsyncMock(return_value=[]))
    runner = Runner(reader, client, evaluator)

    app = create_app(_dummy_weknora(), admin_client=AdminWeKnora({}))
    with TestClient(app) as tc:
        app.state.authz_sync = runner
        app.state.authz_sync_timeout_s = 0.05
        resp = tc.post(
            "/v1/authz-admin/sync",
            headers={"Authorization": "Bearer secret-admin-key", "X-Operator": "op-timeout"},
        )
        assert resp.status_code == 504
        assert resp.json()["error"]["code"] == "sync_timeout"


def test_get_sync_status_matches_authz_sync_status(env_reset, monkeypatch):
    monkeypatch.setenv("WEKNORA_AUTHZ_ADMIN_KEY", "secret-admin-key")
    client_mod.get_settings.cache_clear()
    runner, _, _, _ = _make_runner()
    runner.latest = {
        "started_at": "2026-01-01T00:00:00+00:00",
        "finished_at": "2026-01-01T00:00:01+00:00",
        "duration_ms": 120,
        "deltas": {"grants": {"added": 1, "updated": 0, "deleted": 0}},
        "comparison": {"total": 4, "matched": 4, "differences": 0, "examples": []},
        "last_comparison_at": "2026-01-01T00:00:01+00:00",
        "error": None,
    }
    app = create_app(_dummy_weknora(), admin_client=AdminWeKnora({}))
    with TestClient(app) as tc:
        # Without runner -> enabled=False, latest=None
        r_disabled = tc.get(
            "/v1/authz-admin/sync",
            headers={"Authorization": "Bearer secret-admin-key", "X-Operator": "op-1"},
        )
        assert r_disabled.status_code == 200
        assert r_disabled.json() == {"enabled": False, "latest": None}

        # With runner -> matches /v1/authz-sync/status
        app.state.authz_sync = runner
        r_admin = tc.get(
            "/v1/authz-admin/sync",
            headers={"Authorization": "Bearer secret-admin-key", "X-Operator": "op-1"},
        )
        r_sync = tc.get(
            "/v1/authz-sync/status",
            headers={"Authorization": "Bearer test-adapter-key"},
        )
        assert r_admin.status_code == 200
        assert r_sync.status_code == 200
        assert r_admin.json() == r_sync.json()

        # Auth & X-Operator required
        assert tc.get("/v1/authz-admin/sync", headers={"X-Operator": "op-1"}).status_code == 401
        assert (
            tc.get("/v1/authz-admin/sync", headers={"Authorization": "Bearer secret-admin-key"}).status_code
            == 400
        )

