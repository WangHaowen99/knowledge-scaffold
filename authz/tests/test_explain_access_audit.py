from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from authz_service.access_journal import Logs
from authz_service.config import ROOT, load_sources
from authz_service.deps import KeyRing
from authz_service.explain import Inspector
from authz_service.main import create_app
from authz_service.roles import Roles

ADMIN = {"Authorization": "Bearer synthetic-admin"}
BOUND_ADMIN = {"Authorization": "Bearer synthetic-bound"}
ACCESS = {"Authorization": "Bearer synthetic-access"}


class FakeExplainConnection:
    """In-memory PostgreSQL query responder for Inspector unit tests."""

    def __init__(
        self,
        *,
        principals=None,
        groups=None,
        group_members=None,
        resources=None,
        grants=None,
        user_links=None,
    ):
        self.principals = principals or []
        self.groups = groups or []
        self.group_members = group_members or []
        self.resources = resources or []
        self.grants = grants or []
        self.user_links = user_links or []

    async def fetchval(self, query, *args):
        if "FROM principals WHERE type='agent'" in query:
            for p in self.principals:
                if p["type"] == "agent" and p["id"] == args[0]:
                    return p["enabled"]
            return None
        raise AssertionError(f"unexpected fetchval: {query}")

    async def fetchrow(self, query, *args):
        if "FROM resources WHERE type=$1 AND id=$2" in query:
            for r in self.resources:
                if r["type"] == args[0] and r["id"] == args[1]:
                    return {"parent": r.get("parent")}
            return None
        if "FROM groups WHERE id=$1" in query:
            for g in self.groups:
                if g["id"] == args[0]:
                    return g
            return None
        if "FROM principals WHERE type=$1 AND id=$2" in query:
            for p in self.principals:
                if p["type"] == args[0] and p["id"] == args[1]:
                    return p
            return None
        raise AssertionError(f"unexpected fetchrow: {query}")

    async def fetch(self, query, *args):
        if "FROM user_links links" in query:
            platform_uid = args[0]
            results = []
            for link in self.user_links:
                if link["platform_user"] != platform_uid:
                    continue
                for p in self.principals:
                    is_external_user = p["type"] == "user" and p["source"] != "platform"
                    if is_external_user and p["id"] == link["external_user"] and p["enabled"]:
                        results.append(
                            {
                                "id": p["id"],
                                "display_name": p.get("display_name"),
                                "username": p.get("username"),
                                "method": link["method"],
                            }
                        )
            return results
        if "FROM user_links" in query:
            return sorted(self.user_links, key=lambda x: x["platform_user"])
        if "FROM groups" in query:
            return self.groups
        if "FROM group_members" in query:
            return self.group_members
        if "FROM principals WHERE enabled" in query:
            return [p for p in self.principals if p["enabled"]]
        if "FROM grants g" in query:
            res_type, res_id, parent_space = args
            out = []
            for g in self.grants:
                direct_match = g["resource_type"] == res_type and g["resource_id"] == res_id
                space_match = (
                    parent_space is not None
                    and g["resource_type"] == "space"
                    and g["resource_id"] == parent_space
                )
                if direct_match or space_match:
                    out.append(g)
            return sorted(out, key=lambda x: x["id"])
        raise AssertionError(f"unexpected fetch: {query}")


class FakeStore:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def read(self, *, decision=False):
        yield self.conn, {"model_id": "demo"}


def _make_app(monkeypatch, conn, pdp_mock=None, pool_mock=None):
    monkeypatch.setenv("AUTHZ_TEST_ACCESS", "synthetic-access")
    monkeypatch.setenv("AUTHZ_TEST_ADMIN", "synthetic-admin")
    monkeypatch.setenv("AUTHZ_SOURCE_KEY", "synthetic-bound")
    app = create_app()
    app.state.keys = KeyRing(
        "service=AUTHZ_TEST_ACCESS:access;admin=AUTHZ_TEST_ADMIN:admin;bound@wk=AUTHZ_SOURCE_KEY:admin",
        load_sources(ROOT / "deploy/sources.yaml"),
    )
    roles = Roles(ROOT / "model/roles.yaml")
    pdp = pdp_mock or AsyncMock()
    app.state.pdp = pdp
    app.state.inspector = Inspector(FakeStore(conn), pdp, roles)
    app.state.logs = Logs(pool_mock or AsyncMock(), required=True, days=90)
    return app


def _fixture_data():
    now = datetime.now(timezone.utc)
    return dict(
        principals=[
            {"type": "user", "id": "alice", "source": "platform", "enabled": True, "display_name": "Alice Platform", "username": "alice"},
            {"type": "user", "id": "bob", "source": "platform", "enabled": True, "display_name": None, "username": "bob"},
            {"type": "user", "id": "disabled_user", "source": "platform", "enabled": False, "display_name": "Disabled", "username": "disabled_user"},
            {"type": "user", "id": "ext:wk/u_alice", "source": "wk", "enabled": True, "display_name": "Alice WK", "username": "alice_wk"},
            {"type": "user", "id": "ext:wk/u_carol", "source": "wk", "enabled": True, "display_name": "Carol WK", "username": "carol_wk"},
            {"type": "agent", "id": "ext:wk/a_temp", "source": "wk", "enabled": True, "display_name": "Temp Agent", "username": None},
        ],
        groups=[
            {"id": "ext:wk/g_leaf", "source": "wk", "display_name": "Leaf Group"},
            {"id": "ext:wk/g_parent", "source": "wk", "display_name": "Parent Group"},
        ],
        group_members=[
            {"group_id": "ext:wk/g_leaf", "type": "user", "member_id": "ext:wk/u_alice"},
            {"group_id": "ext:wk/g_parent", "type": "group", "member_id": "ext:wk/g_leaf"},
        ],
        resources=[
            {"type": "space", "id": "wk_t1", "parent": None, "source": "wk"},
            {"type": "kb", "id": "wk_k1", "parent": "wk_t1", "source": "wk"},
            {"type": "kb", "id": "wk_k2", "parent": "wk_t1", "source": "wk"},
        ],
        user_links=[
            {"platform_user": "alice", "external_user": "ext:wk/u_alice", "method": "email_auto"},
        ],
        grants=[
            # Direct grant on kb wk_k1 to carol
            {
                "id": "g_direct",
                "subject_type": "user",
                "subject_id": "ext:wk/u_carol",
                "role": "wk_share_editor",
                "role_name": "编辑",
                "permissions": ["kb.meta", "kb.retrieve", "kb.view", "kb.export", "kb.write"],
                "resource_type": "kb",
                "resource_id": "wk_k1",
                "source": "wk",
                "expires_at": None,
            },
            # Space-inherited grant on space wk_t1 to parent group (reached via nested group + link from alice)
            {
                "id": "g_space_nested",
                "subject_type": "group",
                "subject_id": "ext:wk/g_parent",
                "role": "wk_visitor",
                "role_name": "访客",
                "permissions": ["space.meta", "kb.meta", "kb.retrieve", "kb.view"],
                "resource_type": "space",
                "resource_id": "wk_t1",
                "source": "wk",
                "expires_at": None,
            },
            # Expired agent grant on kb wk_k1
            {
                "id": "g_expired",
                "subject_type": "agent",
                "subject_id": "ext:wk/a_temp",
                "role": "reader",
                "role_name": "读者",
                "permissions": ["space.meta", "kb.meta", "kb.retrieve", "kb.view", "kb.export"],
                "resource_type": "kb",
                "resource_id": "wk_k1",
                "source": "wk",
                "expires_at": now - timedelta(hours=1),
            },
            # Active (non-expired) agent grant on kb wk_k2
            {
                "id": "g_active_agent",
                "subject_type": "agent",
                "subject_id": "ext:wk/a_temp",
                "role": "asker",
                "role_name": "问答者",
                "permissions": ["space.meta", "kb.meta", "kb.retrieve"],
                "resource_type": "kb",
                "resource_id": "wk_k2",
                "source": "wk",
                "expires_at": now + timedelta(hours=2),
            },
        ],
    )


async def test_explain_direct_grant(monkeypatch):
    pdp = AsyncMock()
    pdp.evaluate.return_value = [True]
    app = _make_app(monkeypatch, FakeExplainConnection(**_fixture_data()), pdp_mock=pdp)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        resp = await client.get(
            "/admin/v1/explain",
            headers=ADMIN,
            params={"subject": "user:ext:wk/u_carol", "resource": "kb:wk_k1", "action": "kb.write"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allowed"] is True
    assert body["subject"] == {"type": "user", "id": "ext:wk/u_carol", "display_name": "Carol WK"}
    assert len(body["paths"]) == 1
    path = body["paths"][0]
    assert path["grant_id"] == "g_direct"
    assert path["role"] == "wk_share_editor"
    assert path["role_name"] == "编辑"
    assert path["via"] == "direct"
    assert [s["kind"] for s in path["steps"]] == ["subject", "grant", "target"]
    assert path["steps"][2]["via"] == "direct"
    pdp.evaluate.assert_awaited_once()


async def test_explain_linked_user_nested_groups_and_space_inheritance(monkeypatch):
    pdp = AsyncMock()
    pdp.evaluate.return_value = [True]
    app = _make_app(monkeypatch, FakeExplainConnection(**_fixture_data()), pdp_mock=pdp)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        resp = await client.get(
            "/admin/v1/explain",
            headers=ADMIN,
            params={"subject": "user:alice", "resource": "kb:wk_k1", "action": "kb.retrieve"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allowed"] is True
    assert len(body["paths"]) == 1
    path = body["paths"][0]
    assert path["grant_id"] == "g_space_nested"
    assert path["via"] == "space_inherited"
    steps = path["steps"]
    assert [s["kind"] for s in steps] == ["subject", "link", "group", "group", "grant", "target"]
    assert steps[0]["display_name"] == "Alice Platform"
    assert steps[1]["id"] == "ext:wk/u_alice" and steps[1]["display_name"] == "Alice WK" and steps[1]["method"] == "email_auto"
    assert steps[2]["id"] == "ext:wk/g_leaf" and steps[2]["display_name"] == "Leaf Group"
    assert steps[3]["id"] == "ext:wk/g_parent" and steps[3]["display_name"] == "Parent Group"
    assert steps[4]["grant_id"] == "g_space_nested" and steps[4]["resource_type"] == "space" and steps[4]["resource_id"] == "wk_t1"
    assert steps[5]["via"] == "space_inherited"
    # space.meta should not appear in kb permissions
    assert "space.meta" not in path["permissions"]
    assert "kb.retrieve" in path["permissions"]


async def test_explain_no_path_and_action_not_in_role(monkeypatch):
    pdp = AsyncMock()
    pdp.evaluate.return_value = [False]
    app = _make_app(monkeypatch, FakeExplainConnection(**_fixture_data()), pdp_mock=pdp)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        # bob has no grants
        r1 = await client.get(
            "/admin/v1/explain",
            headers=ADMIN,
            params={"subject": "user:bob", "resource": "kb:wk_k1", "action": "kb.retrieve"},
        )
        assert r1.status_code == 200
        assert r1.json()["allowed"] is False
        assert r1.json()["paths"] == []

        # alice only has wk_visitor (no kb.write)
        r2 = await client.get(
            "/admin/v1/explain",
            headers=ADMIN,
            params={"subject": "user:alice", "resource": "kb:wk_k1", "action": "kb.write"},
        )
        assert r2.status_code == 200
        assert r2.json()["allowed"] is False
        assert r2.json()["paths"] == []


async def test_explain_expired_grant_excluded(monkeypatch):
    pdp = AsyncMock()
    pdp.evaluate.side_effect = [[False], [True]]
    app = _make_app(monkeypatch, FakeExplainConnection(**_fixture_data()), pdp_mock=pdp)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        # Expired grant on wk_k1
        r1 = await client.get(
            "/admin/v1/explain",
            headers=ADMIN,
            params={"subject": "agent:ext:wk/a_temp", "resource": "kb:wk_k1", "action": "kb.retrieve"},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["allowed"] is False
        assert b1["paths"] == []
        assert any("expired" in note for note in b1["notes"])

        # Non-expired grant on wk_k2
        r2 = await client.get(
            "/admin/v1/explain",
            headers=ADMIN,
            params={"subject": "agent:ext:wk/a_temp", "resource": "kb:wk_k2", "action": "kb.retrieve"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["allowed"] is True
        assert len(b2["paths"]) == 1
        assert b2["paths"][0]["expires_at"] is not None


async def test_explain_without_action_returns_all_paths_and_allowed_null(monkeypatch):
    pdp = AsyncMock()
    app = _make_app(monkeypatch, FakeExplainConnection(**_fixture_data()), pdp_mock=pdp)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        resp = await client.get(
            "/admin/v1/explain",
            headers=ADMIN,
            params={"subject": "user:alice", "resource": "kb:wk_k1"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["allowed"] is None
    assert len(body["paths"]) == 1
    pdp.evaluate.assert_not_awaited()


async def test_access_expands_groups_and_linked_platform_users(monkeypatch):
    app = _make_app(monkeypatch, FakeExplainConnection(**_fixture_data()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        # All principals with any access to wk_k1 (expired agent excluded)
        r_all = await client.get("/admin/v1/access", headers=ADMIN, params={"resource": "kb:wk_k1"})
        assert r_all.status_code == 200
        body = r_all.json()
        by_id = {p["id"]: p for p in body["principals"]}
        assert set(by_id.keys()) == {"alice", "ext:wk/u_alice", "ext:wk/u_carol"}
        assert by_id["alice"]["source"] == "platform"
        assert by_id["alice"]["display_name"] == "Alice Platform"
        assert by_id["alice"]["grants"][0]["grant_id"] == "g_space_nested"
        assert by_id["alice"]["grants"][0]["subject_type"] == "group"
        assert by_id["alice"]["grants"][0]["subject_id"] == "ext:wk/g_parent"
        assert by_id["ext:wk/u_carol"]["grants"][0]["grant_id"] == "g_direct"
        assert by_id["ext:wk/u_carol"]["grants"][0]["subject_type"] == "user"
        assert by_id["ext:wk/u_carol"]["grants"][0]["subject_id"] == "ext:wk/u_carol"
        assert any("expired" in note for note in body["notes"])

        # Filtered by action=kb.write -> only carol has kb.write
        r_write = await client.get(
            "/admin/v1/access", headers=ADMIN, params={"resource": "kb:wk_k1", "action": "kb.write"}
        )
        assert r_write.status_code == 200
        assert [p["id"] for p in r_write.json()["principals"]] == ["ext:wk/u_carol"]


async def test_audit_events_write_validation_filter_and_authz(monkeypatch):
    pool = AsyncMock()
    now = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    pool.fetchrow.return_value = {
        "id": 42,
        "created_at": now,
        "caller": "admin",
        "actor": "platform_admin",
        "operation": "weknora.member.add",
        "object": "tenant:123/user:abc",
        "detail": {"role": "editor"},
    }
    pool.fetch.return_value = [pool.fetchrow.return_value]
    app = _make_app(monkeypatch, FakeExplainConnection(), pool_mock=pool)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        payload = {
            "actor": "platform_admin",
            "operation": "weknora.member.add",
            "object": "tenant:123/user:abc",
            "detail": {"role": "editor"},
        }
        # 1. Valid write returns 201 and created record
        created = await client.post("/admin/v1/audit-events", headers=ADMIN, json=payload)
        assert created.status_code == 201
        assert created.json()["id"] == 42
        assert created.json()["caller"] == "admin"
        assert created.json()["actor"] == "platform_admin"
        assert created.json()["detail"] == {"role": "editor"}

        # 2. Validation: missing required fields, control chars, oversized detail (>8KB)
        assert (await client.post("/admin/v1/audit-events", headers=ADMIN, json={"actor": "a", "operation": "op"})).status_code == 422
        assert (await client.post("/admin/v1/audit-events", headers=ADMIN, json={**payload, "actor": "bad\nactor"})).status_code == 422
        assert (await client.post("/admin/v1/audit-events", headers=ADMIN, json={**payload, "object": "x" * 129})).status_code == 422
        assert (
            await client.post("/admin/v1/audit-events", headers=ADMIN, json={**payload, "detail": {"blob": "x" * 9000}})
        ).status_code == 422

        # 3. Query audit-log with actor filter and actor_only filter
        listed = await client.get("/admin/v1/audit-log", headers=ADMIN, params={"actor": "platform_admin"})
        assert listed.status_code == 200
        assert listed.json()["items"][0]["actor"] == "platform_admin"
        assert listed.json()["items"][0]["detail"] == {"role": "editor"}
        sql, *args = pool.fetch.await_args.args
        assert "actor = $1" in sql
        assert args[0] == "platform_admin"

        actor_only_res = await client.get("/admin/v1/audit-log", headers=ADMIN, params={"actor_only": "true"})
        assert actor_only_res.status_code == 200
        sql_ao, *args_ao = pool.fetch.await_args.args
        assert "actor IS NOT NULL" in sql_ao
        assert args_ao == [101]

        all_res = await client.get("/admin/v1/audit-log", headers=ADMIN, params={"actor_only": "false"})
        assert all_res.status_code == 200
        sql_all, *args_all = pool.fetch.await_args.args
        assert "actor IS NOT NULL" not in sql_all
        assert args_all == [101]

        # 4. Non-admin and source-bound admin rejected on all three endpoints
        for method, path, kwargs in (
            ("POST", "/admin/v1/audit-events", {"json": payload}),
            ("GET", "/admin/v1/explain", {"params": {"subject": "user:alice", "resource": "kb:wk_k1"}}),
            ("GET", "/admin/v1/access", {"params": {"resource": "kb:wk_k1"}}),
        ):
            assert (await client.request(method, path, headers=BOUND_ADMIN, **kwargs)).status_code == 403
            assert (await client.request(method, path, headers=ACCESS, **kwargs)).status_code == 403
            assert (await client.request(method, path, **kwargs)).status_code == 401
