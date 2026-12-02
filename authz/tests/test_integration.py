import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from urllib.parse import quote
from uuid import uuid4

import asyncpg
import httpx
import pytest

from authz_service.access_journal import Logs
from authz_service.config import ROOT, Caller, load_sources
from authz_service.engine import Engine
from authz_service.roles import Roles
from authz_service.store import Store

pytestmark = pytest.mark.integration


async def test_access_log_request_id(clients):
    request_id = f"synthetic-{uuid4().hex}"
    context = {"request_id": request_id, "operation": "rest:search", "mode": "enforce", "client": "service_demo"}
    base = {"subject": {"type": "user", "id": "employee_0001"}, "action": {"name": "kb.retrieve"}, "context": context}
    resource = {"type": "kb", "id": "wk_demo_missing"}
    await clients("POST", "/access/v1/evaluation", {**base, "resource": resource}, key="ACCESS")
    batch = await clients("POST", "/access/v1/evaluations", {
        **base, "resource": resource, "evaluations": [{}, {"resource": {**resource, "id": "wk_demo_other"}}],
    }, key="ACCESS")
    assert batch == {"evaluations": [{"decision": False}, {"decision": False}]}
    assert await clients("POST", "/access/v1/search/resource", {
        **base, "resource": {"type": "kb"},
    }, key="ACCESS") == {"results": []}
    path = f"/admin/v1/access-log?request_id={request_id}&subject=employee_0001&limit=2"
    page_one = await clients("GET", path, key="ADMIN")
    page_two = await clients("GET", f"{path}&cursor={quote(page_one['next_cursor'], safe='')}", key="ADMIN")
    assert page_two["next_cursor"] is None
    rows = page_one["items"] + page_two["items"]
    assert len({row["id"] for row in rows}) == 4
    assert [row["endpoint"] for row in rows] == ["search", "evaluations", "evaluations", "evaluation"]
    assert rows[0]["result_ids"] == [] and rows[0]["result_count"] == 0 and rows[0]["decision"] is None
    assert all(row["decision"] is False for row in rows[1:])
    assert all(all(row[field] == value for field, value in context.items()) for row in rows)
    filtered = await clients("GET", f"{path}&resource=wk_demo_missing&decision=false", key="ADMIN")
    assert len(filtered["items"]) == 2
    assert filtered["next_cursor"] is None
    await clients("GET", path, key="SOURCE", status=403)

    database = await asyncpg.connect(os.environ["AUTHZ_TEST_DATABASE_URL"])
    try:
        await database.execute("UPDATE access_log SET created_at = now() - interval '91 days' WHERE id=$1", rows[-1]["id"])
        await Logs(database, required=True, days=90).prune()
    finally:
        await database.close()
    recent = await clients("GET", f"/admin/v1/access-log?request_id={request_id}", key="ADMIN")
    assert {row["id"] for row in recent["items"]} == {row["id"] for row in rows[:-1]}

    unauth_req_id = f"synthetic-unauth-{uuid4().hex}"
    unauth_ctx = {"request_id": unauth_req_id, "operation": "rest:list_kbs", "mode": "shadow", "client": "swarm"}
    assert await clients(
        "POST",
        "/access/v1/unauthenticated",
        {"action": {"name": "kb.meta"}, "context": unauth_ctx},
        key="ACCESS",
    ) == {"recorded": True}
    unauth_page = await clients(
        "GET", f"/admin/v1/access-log?request_id={unauth_req_id}&endpoint=unauthenticated", key="ADMIN"
    )
    assert len(unauth_page["items"]) == 1
    row = unauth_page["items"][0]
    assert row["endpoint"] == "unauthenticated"
    assert row["subject_type"] == "client"
    assert row["subject_id"] == "swarm"
    assert row["decision"] is False
    assert row["resource_type"] == "kb"
    assert row["resource_id"] is None
    assert row["action"] == "kb.meta"
    assert all(row[field] == value for field, value in unauth_ctx.items())


def subject(kind, suffix):
    return {"type": kind, "id": f"ext:wk/{suffix}"}


def kb(suffix):
    return {"type": "kb", "id": f"wk_demo_{suffix}"}


def space(suffix):
    return {"type": "space", "id": f"wk_demo_{suffix}"}


def grant(key, grantee, role, resource, expires_at=None):
    return {"external_key": key, "subject": grantee, "role": role, "resource": resource, "expires_at": expires_at}


@pytest.fixture
async def clients():
    names = (
        "AUTHZ_TEST_URL",
        "AUTHZ_TEST_OPENFGA_URL",
        "AUTHZ_TEST_DATABASE_URL",
        "AUTHZ_SOURCE_KEY",
        "AUTHZ_ACCESS_KEY",
        "AUTHZ_PLATFORM_KEY",
        "AUTHZ_ADMIN_KEY",
    )
    settings = {name: os.getenv(name) for name in names}
    if not all(settings.values()):
        pytest.skip("configure the isolated Compose stack and AUTHZ_TEST_* endpoints")
    async with httpx.AsyncClient(base_url=settings["AUTHZ_TEST_OPENFGA_URL"], trust_env=False) as engine:
        assert (await engine.get("/healthz")).status_code == 200
    database = await asyncpg.connect(settings["AUTHZ_TEST_DATABASE_URL"])
    try:
        assert await database.fetchval("SELECT 1") == 1
    finally:
        await database.close()
    async with httpx.AsyncClient(base_url=settings["AUTHZ_TEST_URL"], timeout=20, trust_env=False) as client:
        assert (await client.get("/healthz")).status_code == 200

        async def call(method, path, body=None, *, key="SOURCE", status=200):
            response = await client.request(
                method, path, json=body, headers={"Authorization": f"Bearer {settings[f'AUTHZ_{key}_KEY']}"}
            )
            assert response.status_code == status, f"{method} {path}: {response.status_code} {response.text}"
            return response.json() if response.content else None

        yield call


class MappingFixture(NamedTuple):
    first: dict
    second: dict
    third: dict
    inactive: dict
    shared_agent: dict
    temporary_reader: dict
    editor: dict
    remote: dict
    identity: dict
    resources: dict
    grants: list


@pytest.fixture
def mapping():
    first = subject("user", "demo_user_a")
    second = subject("user", "demo_user_b")
    third = subject("user", "demo_user_c")
    inactive = subject("user", "demo_inactive")
    shared_agent = subject("agent", "demo_shared_agent")
    temporary_reader = subject("agent", "demo_temporary_reader")
    home = subject("group", "demo_home")
    remote = subject("group", "demo_remote")
    editor = subject("group", "demo_editor")
    viewers = subject("group", "demo_viewers")
    shared_viewers = subject("group", "demo_shared_viewers")

    def group(group_subject, *members):
        return {
            "id": group_subject["id"],
            "members": [{"type": member["type"], "value": member["id"]} for member in members],
        }

    identity = {
        "users": [
            {"id": first["id"], "displayName": "operator_a", "emails": [{"value": " user@example.com "}]},
            {"id": second["id"], "displayName": "operator_b"},
            {"id": third["id"], "displayName": "operator_c"},
            {"id": inactive["id"], "active": False},
        ],
        "agents": [{"id": shared_agent["id"]}, {"id": temporary_reader["id"]}],
        "groups": [
            group(home, first, second, inactive),
            group(remote, third),
            group(editor, first),
            group(viewers, home, remote),
            group(shared_viewers, home, remote),
        ],
    }
    resources = {
        "resources": [
            space("home"),
            space("remote"),
            space("provider"),
            kb("home_kb") | {"parent": space("home")["id"]},
            kb("remote_kb") | {"parent": space("remote")["id"]},
            kb("shared") | {"parent": space("provider")["id"]},
            kb("selected") | {"parent": space("provider")["id"]},
            kb("hidden") | {"parent": space("provider")["id"]},
        ]
    }
    expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    expired = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    grants = [
        grant("demo_home", home, "wk_visitor", space("home")),
        grant("demo_remote", remote, "wk_visitor", space("remote")),
        grant("demo_home_owner", first, "owner", kb("home_kb")),
        grant("demo_remote_owner", third, "owner", kb("remote_kb")),
        grant("demo_shared_read", viewers, "wk_share_viewer", kb("shared")),
        grant("demo_shared_write", editor, "wk_share_editor", kb("shared")),
        grant("demo_selected", shared_viewers, "wk_share_viewer", kb("selected")),
        grant("demo_invoke", shared_viewers, "test_invoker", shared_agent),
        grant("demo_agent_selected", shared_agent, "wk_share_viewer", kb("selected")),
        grant("demo_temporary_read_valid", temporary_reader, "test_reader", kb("shared"), expiry),
        grant("demo_temporary_read_expired", temporary_reader, "test_reader", kb("hidden"), expired),
    ]
    return MappingFixture(
        first, second, third, inactive, shared_agent, temporary_reader, editor, remote, identity, resources, grants
    )


async def test_source_mapping(clients, mapping):
    call = clients
    first, second, third, inactive, shared_agent, temporary_reader, editor, remote, identity, resources, grants = mapping
    await call("PUT", "/admin/v1/roles/test_invoker", {"resource_type": "agent", "permissions": ["agent.invoke"]})
    await call(
        "PUT", "/admin/v1/roles/test_reader", {"resource_type": "kb", "permissions": ["kb.meta", "kb.retrieve", "kb.view"]}
    )
    await call("PUT", "/admin/v1/sources/wk/grants", {"grants": []})
    await call("PUT", "/identity/v1/sources/wk/snapshot", {"users": [], "agents": [], "groups": []})
    await call("PUT", "/resources/v1/sources/wk/snapshot", {"resources": []})
    model = await call("GET", "/admin/v1/model")
    assert model["store_id"] and model["model_id"] and len(model["model_hash"]) == 64
    await call("POST", "/resources/v1/register", resources)
    assert await call("PUT", "/resources/v1/sources/wk/snapshot", resources) == {"added": 0, "updated": 0, "deleted": 0}
    assert await call("PUT", "/identity/v1/sources/wk/snapshot", identity) == {"added": 11, "updated": 0, "deleted": 0}
    user_path = f"/identity/v1/Users/{quote(first['id'], safe='')}"
    assert (await call("GET", user_path))["emails"] == [{"value": "user@example.com", "primary": True}]
    assert (await call("GET", f"/identity/v1/Groups/{quote(editor['id'], safe='')}"))["members"] == [
        {"type": "user", "value": first["id"]}
    ]
    assert await call("PUT", "/admin/v1/sources/wk/grants", {"grants": grants}) == {
        "added": len(grants),
        "updated": 0,
        "deleted": 0,
    }
    assert await call("PUT", "/admin/v1/sources/wk/grants", {"grants": grants}) == {
        "added": 0,
        "updated": 0,
        "deleted": 0,
    }
    before = await call("GET", "/admin/v1/grants?source=wk")
    roles = {role["id"]: role for role in await call("GET", "/admin/v1/roles")}
    assert roles["wk_share_admin"]["name"] == "管理员"
    assert roles["wk_admin"]["source"] == "wk"
    assert all(grant["role_name"] == roles[grant["role"]]["name"] for grant in before)

    async def evaluate(principal, action, resource, actor=None):
        body = {"subject": principal, "action": {"name": action}, "resource": resource, "actor": actor}
        return (await call("POST", "/access/v1/evaluation", body, key="ACCESS"))["decision"]

    async def search(principal, actor=None):
        body = {"subject": principal, "action": {"name": "kb.retrieve"}, "resource": {"type": "kb"}, "actor": actor}
        return (await call("POST", "/access/v1/search/resource", body, key="ACCESS"))["results"]

    assert await evaluate(first, "kb.write", kb("home_kb"))
    assert await evaluate(first, "kb.export", kb("shared"))
    assert await evaluate(second, "kb.view", kb("shared"))
    assert not await evaluate(second, "kb.export", kb("home_kb"))
    assert not await evaluate(third, "kb.write", kb("shared"))
    assert await evaluate(third, "kb.write", kb("remote_kb"))
    assert not await evaluate(inactive, "kb.retrieve", kb("home_kb"))
    assert await evaluate(first, "agent.invoke", shared_agent)
    assert await evaluate(first, "kb.retrieve", kb("selected"), shared_agent)
    assert not await evaluate(first, "kb.retrieve", kb("shared"), shared_agent)
    assert not await evaluate(first, "kb.export", kb("selected"))
    assert await evaluate(temporary_reader, "kb.retrieve", kb("shared"))
    assert not await evaluate(temporary_reader, "kb.retrieve", kb("hidden"))
    assert not await evaluate(temporary_reader, "kb.export", kb("shared"))
    assert await search(first) == [kb("home_kb"), kb("selected"), kb("shared")]
    assert await search(third) == [kb("remote_kb"), kb("selected"), kb("shared")]
    assert await search(first, shared_agent) == [kb("selected")]
    assert await search(temporary_reader) == [kb("shared")]
    batch = {
        "subject": first,
        "action": {"name": "kb.write"},
        "resource": kb("shared"),
        "evaluations": [
            {},
            {"subject": second},
            {"subject": third},
            {"resource": kb("selected"), "action": {"name": "kb.retrieve"}, "actor": shared_agent},
        ],
    }
    assert await call("POST", "/access/v1/evaluations", batch, key="ACCESS") == {
        "evaluations": [{"decision": value} for value in (True, False, False, True)],
    }

    invalid = grants[0] | {"expires_at": grants[-1]["expires_at"]}
    rejection = await call("PUT", "/admin/v1/sources/wk/grants", {"grants": [invalid]}, status=422)
    assert rejection["detail"]["external_keys"] == ["demo_home"]
    group = next(item for item in identity["groups"] if item["id"] == editor["id"])
    group["members"].append({"type": "group", "value": remote["id"]})
    assert await call("PUT", "/identity/v1/sources/wk/snapshot", identity) == {"added": 0, "updated": 1, "deleted": 0}
    assert await evaluate(third, "kb.write", kb("shared"))
    assert await call("GET", "/admin/v1/grants?source=wk") == before

    platform_user = {"type": "user", "id": "demo_platform_user"}
    await call(
        "PUT",
        "/identity/v1/platform-users/demo_platform_user",
        {"email": " USER@EXAMPLE.COM "},
        key="PLATFORM",
        status=204,
    )
    assert await evaluate(platform_user, "kb.write", kb("home_kb"))
    assert await search(platform_user) == await search(first)
    duplicate = {"id": "ext:wk/demo_duplicate", "emails": [{"value": "user@example.com"}]}
    identity["users"].append(duplicate)
    await call("PUT", "/identity/v1/sources/wk/snapshot", identity)
    assert not await evaluate(platform_user, "kb.write", kb("home_kb"))
    assert not [row for row in await call("GET", "/admin/v1/links") if row["method"] == "email_auto"]
    manual = await call(
        "POST",
        "/admin/v1/links",
        {"platform_user": platform_user["id"], "external_user": first["id"]},
        key="ADMIN",
        status=201,
    )
    assert await evaluate(platform_user, "kb.write", kb("home_kb"))
    explain_resp = await call(
        "GET",
        f"/admin/v1/explain?subject=user:{platform_user['id']}&resource=kb:{kb('home_kb')['id']}&action=kb.write",
        key="ADMIN",
    )
    assert explain_resp["allowed"] is True
    assert len(explain_resp["paths"]) >= 1
    access_resp = await call(
        "GET",
        f"/admin/v1/access?resource=kb:{kb('home_kb')['id']}&action=kb.write",
        key="ADMIN",
    )
    access_ids = {p["id"] for p in access_resp["principals"]}
    assert platform_user["id"] in access_ids and first["id"] in access_ids
    audit_ev = await call(
        "POST",
        "/admin/v1/audit-events",
        {
            "actor": "admin_demo",
            "operation": "weknora.member.add",
            "object": f"kb:{kb('home_kb')['id']}",
            "detail": {"note": "integration-check"},
        },
        key="ADMIN",
        status=201,
    )
    assert audit_ev["actor"] == "admin_demo"
    audit_page = await call("GET", "/admin/v1/audit-log?actor=admin_demo&limit=5", key="ADMIN")
    assert any(item["id"] == audit_ev["id"] for item in audit_page["items"])
    await call("DELETE", f"/admin/v1/links/{manual['id']}", key="ADMIN", status=204)
    assert not await evaluate(platform_user, "kb.write", kb("home_kb"))
    await call(
        "POST",
        "/admin/v1/grants",
        grant(None, platform_user, "reader", kb("hidden")) | {"source": "wk"},
        key="ADMIN",
        status=201,
    )
    assert await search(platform_user) == [kb("hidden")]
    assert await call("PUT", "/admin/v1/sources/wk/grants", {"grants": grants}) == {
        "added": 0,
        "updated": 0,
        "deleted": 1,
    }
    assert await search(platform_user) == []

    await call("PATCH", f"/admin/v1/agents/{quote(shared_agent['id'], safe='')}", {"enabled": False})
    assert not await evaluate(first, "kb.retrieve", kb("selected"), shared_agent)
    assert not await evaluate(first, "agent.invoke", shared_agent)
    assert await search(first, shared_agent) == []

    custom = {"resource_type": "kb", "permissions": ["kb.view"]}
    await call("PUT", "/admin/v1/roles/demo_custom", custom | {"permissions": ["kb.grant"]}, status=422)
    await call("PUT", "/admin/v1/roles/demo_custom", custom)
    extra = await call(
        "POST", "/admin/v1/grants", grant("demo_custom_grant", first, "demo_custom", kb("hidden")), status=201
    )
    assert await evaluate(first, "kb.view", kb("hidden"))
    await call("PUT", "/admin/v1/roles/demo_custom", custom | {"permissions": ["kb.retrieve"]})
    assert not await evaluate(first, "kb.view", kb("hidden"))
    assert await evaluate(first, "kb.retrieve", kb("hidden"))
    await call("DELETE", f"/admin/v1/grants/{extra['id']}", status=204)
    assert not await evaluate(first, "kb.retrieve", kb("hidden"))
    await call("POST", "/resources/v1/unregister", {"resources": [kb("shared")]})
    assert not await call("GET", "/admin/v1/grants?resource=kb:wk_demo_shared")
    assert not await evaluate(first, "kb.retrieve", kb("shared"))


async def test_startup_reconciles_role_changes_on_existing_grants(clients):
    call = clients
    await call("PUT", "/admin/v1/sources/wk/grants", {"grants": []})
    library = kb("startup_kb")
    user = subject("user", "demo_startup")
    await call(
        "PUT",
        "/resources/v1/sources/wk/snapshot",
        {
            "resources": [
                space("startup"),
                library | {"parent": space("startup")["id"]},
            ]
        },
    )
    await call("PUT", "/identity/v1/sources/wk/snapshot", {"users": [{"id": user["id"]}], "groups": [], "agents": []})

    roles = Roles(ROOT / "model/roles.yaml")
    original = roles.seed
    sources = load_sources(ROOT / "deploy/sources.yaml")
    model = json.loads((ROOT / "model/model.json").read_text())
    model_hash = hashlib.sha256((ROOT / "model/model.fga").read_bytes()).hexdigest()
    async with httpx.AsyncClient(base_url=os.environ["AUTHZ_TEST_OPENFGA_URL"], trust_env=False) as client:
        store = await Store.connect(os.environ["AUTHZ_TEST_DATABASE_URL"], Engine(client), roles)
        try:
            async with store.read() as (connection, _):
                callers = [
                    Caller(row["name"], frozenset(row["capabilities"]), row["source"])
                    for row in await connection.fetch("SELECT * FROM callers")
                ]
            roles.seed = [
                (*entry[:3], ["kb.retrieve", "kb.write"], entry[-1]) if entry[0] == "wk_share_viewer" else entry
                for entry in original
            ]
            await store.start(sources, callers, model, model_hash)
            created = await call(
                "POST", "/admin/v1/grants", grant("demo_startup", user, "wk_share_viewer", library), status=201
            )

            async def decision(action):
                result = await call(
                    "POST",
                    "/access/v1/evaluation",
                    {
                        "subject": user,
                        "resource": library,
                        "action": {"name": action},
                    },
                    key="ACCESS",
                )
                return result["decision"]

            assert await decision("kb.write") and not await decision("kb.view")
            roles.seed = original
            await store.start(sources, callers, model, model_hash)
            assert not await decision("kb.write") and await decision("kb.view")
            assert await call("GET", "/admin/v1/grants?source=wk") == [created]
        finally:
            try:
                if roles.seed is not original:
                    roles.seed = original
                    await store.start(sources, callers, model, model_hash)
            finally:
                await store.pool.close()
