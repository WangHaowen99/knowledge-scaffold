import json
import shutil
import subprocess
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import asyncpg
import httpx
import pytest
import yaml
from fastapi import HTTPException

from authz_service.access_journal import Logs
from authz_service.api.access import Evaluation, Search
from authz_service.config import ROOT, load_sources
from authz_service.connector import fetch_users
from authz_service.deps import KeyRing
from authz_service.engine import Engine, decode_id, encode_id
from authz_service.main import create_app
from authz_service.pdp import PDP
from authz_service.roles import Roles
from authz_service.sync import Sync, automatic_pairs, difference, normalize_email


@pytest.fixture
def roles():
    return Roles(ROOT / "model/roles.yaml")


@pytest.fixture
def app(monkeypatch, roles):
    monkeypatch.setenv("AUTHZ_SOURCE_KEY", "synthetic-source")
    sources = load_sources(ROOT / "deploy/sources.yaml")
    api = create_app()
    api.state.keys = KeyRing("sync@wk=AUTHZ_SOURCE_KEY:admin,resources,identity,access", sources)
    api.state.sync = Sync(None, roles, sources)
    api.state.logs = None
    return api


def test_role_expansion(roles):
    grant = dict(
        id="demo",
        subject_type="group",
        subject_id="ext:wk/group_demo",
        resource_type="space",
        resource_id="wk_demo",
        expires_at=None,
    )
    tuples = [edge.payload() for edge in roles.expand(grant, ["kb.meta", "kb.export", "space.meta", "agent.invoke"])]
    assert {item["relation"] for item in tuples} == {"assignee", "p_kb_meta", "p_export", "p_meta"}
    assert any(item["user"] == "group:ext%3Awk/group_demo#member" for item in tuples)
    grant.update(subject_type="agent", expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
    assert any(
        edge.payload().get("condition")
        == {
            "name": "not_expired",
            "context": {"expires_at": "2030-01-01T00:00:00Z"},
        }
        for edge in roles.expand(grant, ["kb.retrieve"])
    )


@pytest.mark.parametrize("value", ["ext:wk/member_demo", "ext%3Awk/member_demo", "demo%2Ftest", "ordinary"])
def test_id_round_trip(value):
    assert decode_id(encode_id(value)) == value


def test_difference():
    assert difference({"same": True, "old": True, "change": 1}, {"same": True, "new": True, "change": 2}) == (
        {"new"},
        {"change"},
        {"old"},
    )


def test_custom_roles(roles):
    assert roles.validate_custom("kb", ["kb.view", "kb.view"]) == ["kb.view"]
    for permission in ("kb.grant", "space.configure", "unknown"):
        with pytest.raises(HTTPException) as error:
            roles.validate_custom("kb", [permission])
        assert error.value.status_code == 422


def test_auto_link_uniqueness_and_revocation():
    email = normalize_email("  USER@EXAMPLE.COM  ")
    platform = dict(id="user_demo", email=email, source="platform")
    external = dict(id="ext:wk/user_demo", email=email, source="wk")
    assert automatic_pairs([platform, external]) == {("user_demo", "ext:wk/user_demo")}
    assert not automatic_pairs([platform, external, external | {"id": "ext:wk/duplicate"}])
    assert not automatic_pairs([platform, external, platform | {"id": "duplicate"}])
    assert not automatic_pairs([platform, external | {"email": "other@example.com"}])


def test_group_cycles():
    with pytest.raises(HTTPException, match="cycle"):
        Sync.validate_groups({"first": (None, {("group", "second")}), "second": (None, {("group", "first")})})


@pytest.fixture
def demo_grant():
    return dict(
        subject={"type": "user", "id": "ext:wk/user_demo"},
        role="reader",
        resource={"type": "kb", "id": "wk_demo"},
        external_key="demo",
        expires_at="2030-01-01T00:00:00Z",
    )


async def test_http_source_and_capability(app, monkeypatch):
    monkeypatch.setenv("AUTHZ_ACCESS_KEY", "synthetic-access")
    app.state.keys = KeyRing(
        "gateway=AUTHZ_ACCESS_KEY:access;sync@wk=AUTHZ_SOURCE_KEY:resources,identity", app.state.sync.sources
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://localhost") as client:
        assert (await client.get("/admin/v1/roles")).status_code == 401
        assert (
            await client.get("/admin/v1/roles", headers={"Authorization": "Bearer synthetic-access"})
        ).status_code == 403
        headers = {"Authorization": "Bearer synthetic-source"}
        assert (
            await client.put("/resources/v1/sources/other/snapshot", json={"resources": []}, headers=headers)
        ).status_code == 403
        assert (
            await client.post(
                "/resources/v1/register", json={"resources": [{"id": "foreign", "type": "space"}]}, headers=headers
            )
        ).status_code == 403
        assert (
            await client.put(
                "/identity/v1/sources/wk/snapshot",
                json={"users": [{"id": "ext:other/demo"}], "agents": [], "groups": []},
                headers=headers,
            )
        ).status_code == 403
        assert (await client.put("/identity/v1/platform-users/demo", json={}, headers=headers)).status_code == 403


async def test_rejects_expiration_before_any_mutation(app, demo_grant):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://localhost",
        headers={"Authorization": "Bearer synthetic-source"},
    ) as client:
        single = await client.post("/admin/v1/grants", json=demo_grant)
        assert single.status_code == 422
        assert single.json()["detail"] == "只有 agent 主体支持 expires_at"
        group = demo_grant | {"subject": {"type": "group", "id": "ext:wk/group_demo"}, "external_key": "group_demo"}
        agent = demo_grant | {"subject": {"type": "agent", "id": "ext:wk/agent_demo"}, "external_key": "agent_demo"}
        batch = await client.put("/admin/v1/sources/wk/grants", json={"grants": [demo_grant, agent, group]})
        assert batch.status_code == 422
        assert batch.json()["detail"] == {
            "message": "只有 agent 主体支持 expires_at",
            "external_keys": ["demo", "group_demo"],
        }


class MemoryConnection:
    enabled = True
    actor_enabled = True

    async def fetchrow(self, query, kind, identifier):
        if kind == "agent":
            return {"enabled": self.actor_enabled, "source": "wk"}
        return {"enabled": self.enabled, "source": "platform"}

    async def fetchval(self, query, *args):
        return True

    async def fetch(self, query, *args):
        if "user_links" in query:
            return [{"id": "ext:wk/user_demo"}]
        return [{"id": identifier} for identifier in args[1]]


class MemoryStore:
    def __init__(self):
        self.connection = MemoryConnection()

    @asynccontextmanager
    async def read(self, *, decision):
        assert decision
        yield self.connection, {"model_id": "demo"}


async def test_decision_expansion_intersection_and_disabled(roles):
    def fake_engine(request):
        body = json.loads(request.content)
        assert body.get("authorization_model_id") == "demo"
        operation = request.url.path.split("/")[-1]
        if operation == "list-objects":
            assert "consistency" not in body
            objects = {
                "user:demo": ["kb:wk_only_user"],
                "user:ext%3Awk/user_demo": ["kb:wk_demo"],
                "agent:ext%3Awk/agent_demo": ["kb:wk_demo"],
            }
            return httpx.Response(200, json={"objects": objects.get(body["user"], [])})
        assert body["consistency"] == "HIGHER_CONSISTENCY"
        if operation == "check":
            return httpx.Response(200, json={"allowed": body["tuple_key"]["user"] != "user:demo"})
        return httpx.Response(
            200,
            json={
                "result": {
                    item["correlation_id"]: {"allowed": item["tuple_key"]["user"] != "user:demo"}
                    for item in body["checks"]
                }
            },
        )

    store = MemoryStore()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake_engine), base_url="https://localhost") as client:
        policy = PDP(store, Engine(client), roles)
        common = dict(
            subject={"type": "user", "id": "demo"},
            action={"name": "kb.retrieve"},
            actor={"type": "agent", "id": "ext:wk/agent_demo"},
        )
        evaluation = Evaluation(**common, resource={"type": "kb", "id": "wk_demo"})
        search = Search(**common, resource={"type": "kb"})
        assert await policy.evaluate([evaluation]) == [True]
        assert await policy.evaluate([evaluation], batch=True) == [True]
        assert await policy.search(search) == ["wk_demo"]
        assert await policy.search(search.model_copy(update={"actor": None})) == ["wk_demo", "wk_only_user"]
        store.connection.actor_enabled = False
        assert await policy.evaluate([evaluation]) == [False]
        assert await policy.search(search) == []
        store.connection.enabled = False
        assert await policy.evaluate([evaluation.model_copy(update={"actor": None})]) == [False]


async def test_engine_error_returns_503(app, roles):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(500)), base_url="https://localhost"
    ) as engine_client:
        app.state.pdp = PDP(MemoryStore(), Engine(engine_client), roles)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://localhost") as client:
            result = await client.post(
                "/access/v1/evaluation",
                headers={"Authorization": "Bearer synthetic-source"},
                json={
                    "subject": {"type": "user", "id": "demo"},
                    "action": {"name": "kb.retrieve"},
                    "resource": {"type": "kb", "id": "wk_demo"},
                },
            )
    assert result.status_code == 503
    assert result.json() == {"detail": "OpenFGA check returned HTTP 500"}


@pytest.mark.parametrize("paginated", [True, False])
async def test_connector(paginated):
    def upstream(request):
        assert request.url.path == "/admin/users"
        assert request.headers["X-Admin-Token"] == "synthetic-connector"
        page = int(request.url.params["page"])
        users = [{"username": "demo_one", "email": "user@example.com"}, {"username": "demo_two", "enabled": False}]
        body = {"users": [users[page - 1]], "page": page, "has_next": page == 1} if paginated else {"users": users}
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream), base_url="https://localhost") as client:
        users = await fetch_users(client, "synthetic-connector")
    assert users["demo_one"].email == "user@example.com"
    assert users["demo_one"].active and not users["demo_two"].active


def test_model_matches_cli():
    docker = shutil.which("docker")
    if shutil.which("fga"):
        command = ["fga"]
    elif (
        docker
        and subprocess.run(  # NOSONAR(S4721)
            [docker, "image", "inspect", "openfga/cli"], capture_output=True
        ).returncode
        == 0
    ):
        command = [
            docker,
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "-v",
            f"{ROOT / 'model'}:/model:ro",
            "-w",
            "/model",
            "openfga/cli",
        ]
    else:
        pytest.skip("use a locally installed OpenFGA CLI or pre-pulled openfga/cli image")
    path = str(ROOT / "model/model.fga") if len(command) == 1 else "model.fga"
    cli = subprocess.check_output(  # NOSONAR(S4721)
        [*command, "model", "transform", "--file", path, "--output-format", "json"], timeout=30
    )
    assert json.loads(cli) == json.loads((ROOT / "model/model.json").read_text())


def test_openapi_matches_app():
    assert yaml.safe_load((ROOT / "openapi/authz-v1.yaml").read_text()) == create_app().openapi()


class MemoryLogPool:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.rows = []

    async def execute(self, query, rows):
        if self.fail:
            raise asyncpg.PostgresError("write failed")
        self.rows.extend(rows)


async def test_unauthenticated_log_endpoint(app, monkeypatch):
    monkeypatch.setenv("AUTHZ_ACCESS_KEY", "synthetic-access")
    monkeypatch.setenv("AUTHZ_ADMIN_KEY", "synthetic-admin")
    app.state.keys = KeyRing(
        "gateway=AUTHZ_ACCESS_KEY:access;admin=AUTHZ_ADMIN_KEY:admin", app.state.sync.sources
    )
    pool = MemoryLogPool()
    app.state.logs = Logs(pool, required=True, days=90)
    access_headers = {"Authorization": "Bearer synthetic-access"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://localhost") as client:
        # 1. 正常写入（带 resource 和 context）
        res = await client.post(
            "/access/v1/unauthenticated",
            headers=access_headers,
            json={
                "action": {"name": "kb.retrieve"},
                "resource": {"type": "kb", "id": "wk_demo"},
                "context": {
                    "request_id": "req-1",
                    "operation": "rest:search",
                    "mode": "shadow",
                    "client": "swarm",
                },
            },
        )
        assert res.status_code == 200
        assert res.json() == {"recorded": True}

        # 2. resource 省略，且 context.client 省略时回退到 caller.name
        res = await client.post(
            "/access/v1/unauthenticated",
            headers=access_headers,
            json={
                "action": {"name": "kb.meta"},
                "context": {"request_id": "req-2", "operation": "rest:list_kbs", "mode": "enforce"},
            },
        )
        assert res.status_code == 200
        assert res.json() == {"recorded": True}

        # 3. 非 access 调用方被拒
        denied = await client.post(
            "/access/v1/unauthenticated",
            headers={"Authorization": "Bearer synthetic-admin"},
            json={"action": {"name": "kb.retrieve"}},
        )
        assert denied.status_code == 403

        # 4. 日志写入失败且 required=True 时返回 503
        pool.fail = True
        failed = await client.post(
            "/access/v1/unauthenticated",
            headers=access_headers,
            json={"action": {"name": "kb.retrieve"}},
        )
        assert failed.status_code == 503

    assert len(pool.rows) == 2
    assert pool.rows[0] == {
        "caller": "gateway",
        "subject_type": "client",
        "subject_id": "swarm",
        "actor_type": None,
        "actor_id": None,
        "action": "kb.retrieve",
        "endpoint": "unauthenticated",
        "resource_type": "kb",
        "resource_id": "wk_demo",
        "decision": False,
        "result_count": None,
        "result_ids": None,
        "request_id": "req-1",
        "operation": "rest:search",
        "mode": "shadow",
        "client": "swarm",
        "trace": None,
        "participant": None,
    }
    assert pool.rows[1] == {
        "caller": "gateway",
        "subject_type": "client",
        "subject_id": "gateway",
        "actor_type": None,
        "actor_id": None,
        "action": "kb.meta",
        "endpoint": "unauthenticated",
        "resource_type": "kb",
        "resource_id": None,
        "decision": False,
        "result_count": None,
        "result_ids": None,
        "request_id": "req-2",
        "operation": "rest:list_kbs",
        "mode": "enforce",
        "client": "gateway",
        "trace": None,
        "participant": None,
    }


async def test_platform_users_skips_mutation_when_unchanged(roles):
    from authz_service.deps import Caller
    from authz_service.schemas import PlatformUser

    class FakeConn:
        def __init__(self, principals, links):
            self.principals = principals
            self.links = links

        async def fetch(self, sql, *args):
            if "WHERE source='platform'" in sql:
                return self.principals
            if "WHERE type='user' AND email IS NOT NULL" in sql:
                return self.principals
            if "FROM user_links" in sql:
                return self.links
            return []

        async def executemany(self, sql, rows):
            pass

    class FakeStore:
        def __init__(self, conn):
            self.conn = conn
            self.mutations = 0

        @asynccontextmanager
        async def read(self):
            yield self.conn, None

        @asynccontextmanager
        async def mutation(self, caller, operation, target):
            self.mutations += 1
            yield self.conn

    conn = FakeConn(
        principals=[
            {
                "id": "alice",
                "source": "platform",
                "email": "alice@example.com",
                "enabled": True,
                "display_name": None,
                "username": "alice",
            }
        ],
        links=[],
    )
    store = FakeStore(conn)
    sync = Sync(store, roles, load_sources(ROOT / "deploy/sources.yaml"))
    caller = Caller(name="connector", capabilities={"identity"}, source="platform")

    # No change -> skip mutation & audit
    await sync.platform_users(caller, {"alice": PlatformUser(email="ALICE@example.com", active=True)})
    assert store.mutations == 0

    # Email changed -> triggers mutation
    await sync.platform_users(caller, {"alice": PlatformUser(email="alice-new@example.com", active=True)})
    assert store.mutations == 1


async def test_sync_platform_users_endpoint(app, monkeypatch):
    from authz_service.connector import ConnectorError

    monkeypatch.setenv("AUTHZ_ACCESS_KEY", "synthetic-access")
    monkeypatch.setenv("AUTHZ_ADMIN_KEY", "synthetic-admin")
    app.state.keys = KeyRing(
        "gateway=AUTHZ_ACCESS_KEY:access;admin=AUTHZ_ADMIN_KEY:admin", app.state.sync.sources
    )
    admin_headers = {"Authorization": "Bearer synthetic-admin"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://localhost") as client:
        # 1. 非 admin 调用方被拒
        denied = await client.post(
            "/admin/v1/sync/platform-users",
            headers={"Authorization": "Bearer synthetic-access"},
        )
        assert denied.status_code == 403

        # 2. 未配置连接器返回 503
        app.state.platform_sync = None
        unconfigured = await client.post("/admin/v1/sync/platform-users", headers=admin_headers)
        assert unconfigured.status_code == 503

        # 3. 正常触发同步返回 Delta
        async def ok_sync():
            return {"added": 1, "updated": 0, "deleted": 0}

        app.state.platform_sync = ok_sync
        ok = await client.post("/admin/v1/sync/platform-users", headers=admin_headers)
        assert ok.status_code == 200
        assert ok.json() == {"added": 1, "updated": 0, "deleted": 0}

        # 4. 上游连接器报错返回 502
        async def failing_sync():
            raise ConnectorError("upstream error")

        app.state.platform_sync = failing_sync
        failed = await client.post("/admin/v1/sync/platform-users", headers=admin_headers)
        assert failed.status_code == 502


