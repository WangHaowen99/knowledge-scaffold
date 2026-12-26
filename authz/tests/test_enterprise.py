"""Synthetic ASGI tests with in-memory SQL and controlled OpenFGA HTTP responses."""

import json
import re
import sqlite3
from contextlib import asynccontextmanager

import httpx
import pytest

from authz_service.access_journal import Logs
from authz_service.config import ROOT, Settings
from authz_service.deps import KeyRing
from authz_service.engine import Engine
from authz_service.enterprise_store import EnterprisePDP, EnterpriseStore
from authz_service.main import create_app
from authz_service.manuals import initialize
from authz_service.management import ManagementService
from authz_service.membership import MembershipVerifier
from authz_service.roles import Roles


class Database:
    """Adapt the asyncpg calls used here to SQLite. Keep the production joins and constraints."""

    def __init__(self, roles):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("starts_with", 2, str.startswith)
        self.db.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE roles (id text PRIMARY KEY, permissions text);
            CREATE TABLE engine_state(singleton boolean, model_id text, pending_delete text, pending_write text);
            INSERT INTO engine_state VALUES(TRUE, 'demo', '[]', '[]');
            CREATE TABLE audit_log(id INTEGER PRIMARY KEY, caller, actor, operation, object, detail,
                                   created_at text DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE access_log(id INTEGER PRIMARY KEY, subject_id, action, decision, endpoint, resource_type,
                                    resource_id, request_id, trace, created_at text DEFAULT CURRENT_TIMESTAMP);
        """)
        # SQLite cannot ALTER CHECK constraints. Apply the actual 010 expressions at table creation.
        migration = (ROOT / "migrations/010_enterprise_weknora.sql").read_text()
        checks = dict(re.findall(r"ALTER TABLE (\w+) ADD CONSTRAINT \w+\s+(CHECK [^;]+);", migration))
        schema = (ROOT / "migrations/007_enterprise.sql").read_text()
        schema = schema.replace("CHECK (backend_id IN ('dap', 'ojw'))", checks["enterprise_spaces"])
        schema = schema.replace(
            "CHECK (starts_with(kb_id, backend_id || '_') AND length(kb_id) > length(backend_id) + 1)",
            checks["enterprise_kbs"],
        )
        schema = schema.replace("CREATE OR REPLACE VIEW", "CREATE VIEW")
        schema = schema.replace("ADD COLUMN IF NOT EXISTS", "ADD COLUMN")
        schema = schema.replace("SELECT FROM", "SELECT 1 FROM")
        self.db.executescript(schema)
        schema = (ROOT / "migrations/008_enterprise_da.sql").read_text()
        schema = schema.replace("ADD COLUMN IF NOT EXISTS", "ADD COLUMN")
        schema = re.sub(r"WHERE NOT EXISTS \(SELECT FROM pg_constraint.*?\)", "WHERE TRUE", schema, flags=re.S)
        schema = schema.replace("CHECK (starts_with(kb_id, 'dap_'))", "")
        schema = schema.replace("CHECK (starts_with(doc_id, 'dap_') AND length(doc_id)>4)",
                                checks["enterprise_documents"])
        # SQLite cannot drop constraints. Recreate the empty grants table with
        # the same constraints as the in-place PostgreSQL upgrade.
        schema = re.sub(r"DO \$upgrade\$.*?\$upgrade\$;", """
            DROP TABLE enterprise_grants;
            CREATE TABLE enterprise_grants (
                tenant_id text NOT NULL, kb_id text NOT NULL CHECK (starts_with(kb_id,'dap_')),
                user_id text, group_id text, doc_id text,
                role text NOT NULL CHECK (role IN ('viewer','reader')),
                CHECK ((user_id IS NULL) <> (group_id IS NULL)),
                FOREIGN KEY (tenant_id, kb_id) REFERENCES enterprise_kbs,
                FOREIGN KEY (tenant_id, user_id) REFERENCES enterprise_members,
                FOREIGN KEY (tenant_id, group_id) REFERENCES enterprise_groups ON DELETE CASCADE,
                FOREIGN KEY (tenant_id, kb_id, doc_id) REFERENCES enterprise_documents ON DELETE CASCADE
            );
        """, schema, flags=re.S)
        prefix = "CHECK (starts_with(kb_id,'dap_'))"
        self.db.executescript(schema.replace(prefix, checks["enterprise_grants"]))
        schema = (ROOT / "migrations/009_knowledge_roles.sql").read_text()
        self.db.executescript(schema.replace(prefix, checks["knowledge_assignments"]))
        self.db.executemany("INSERT INTO roles VALUES(?,?)", [(r[0], json.dumps(r[3])) for r in roles.seed])
        self.db.commit()

    @asynccontextmanager
    async def acquire(self, **kwargs):
        yield self

    @asynccontextmanager
    async def transaction(self):
        with self.db:
            self.db.execute("BEGIN")
            yield

    async def execute(self, sql, *args):
        if "pg_advisory" in sql:
            return
        if "jsonb_to_recordset" in sql:
            for row in args[0]:
                self.db.execute(
                    """INSERT INTO access_log(subject_id, action, decision, endpoint, resource_type, resource_id,
                                              request_id, trace, tenant_id, group_id)
                       VALUES(:subject_id,:action,:decision,:endpoint,:resource_type,:resource_id,
                              :request_id,:trace,:tenant_id,:group_id)""", row,
                )
            return
        sql = re.sub(r"::text(?:\[\])?", "", sql)
        sql = re.sub(r"CAST\((\$\d+) AS text(?:\[\])?\)", r"\1", sql)
        sql = re.sub(r"=ANY\((\$\d+)\)", r" IN (SELECT value FROM json_each(\1))", sql)
        values = {str(i): json.dumps(a) if isinstance(a, (list, dict)) else a for i, a in enumerate(args, 1)}
        return self.db.execute(sql, values)

    async def fetch(self, sql, *args):
        rows = [dict(row) for row in await self.execute(sql, *args)]
        for row in rows:
            if "enabled" in row:
                row["enabled"] = bool(row["enabled"])
            for key in ("permissions", "pending_delete", "pending_write", "actions", "settings"):
                if key in row:
                    row[key] = json.loads(row[key])
        return rows

    async def executemany(self, sql, rows):
        for row in rows:
            await self.execute(sql, *row)

    async def fetchrow(self, sql, *args):
        return next(iter(await self.fetch(sql, *args)), None)

    async def fetchval(self, sql, *args):
        row = await self.fetchrow(sql, *args)
        return next(iter(row.values())) if row else None


class OpenFGAResponses:
    def __init__(self):
        self.calls = []
        self.allow = False
        self.objects = []
        self.failure = None

    def __call__(self, request):
        operation = request.url.path.rsplit("/", 1)[1]
        body = json.loads(request.content)
        self.calls.append((operation, body))
        assert body["authorization_model_id"] == "demo"
        if self.failure == operation:
            return httpx.Response(503)
        if operation == "write":
            return httpx.Response(200, json={})
        assert body["consistency"] == "HIGHER_CONSISTENCY"
        if operation == "check":
            return httpx.Response(200, json={"allowed": self.allow})
        if operation == "batch-check":
            results = {item["correlation_id"]: {"allowed": self.allow} for item in body["checks"]}
            return httpx.Response(200, json={"result": results})
        assert operation == "list-objects"
        return httpx.Response(200, json={"objects": self.objects})


@pytest.fixture
def enterprise_app(monkeypatch):
    monkeypatch.setenv("AUTHZ_ENTERPRISE", "true")
    monkeypatch.setenv("AUTHZ_TEST_GATEWAY", "synthetic-gateway")
    monkeypatch.setenv("AUTHZ_TEST_MANAGER", "synthetic-manager")
    app = create_app()
    app.state.keys = KeyRing(
        "gateway=AUTHZ_TEST_GATEWAY:access;manager=AUTHZ_TEST_MANAGER:admin;sync@wk=UNSET:admin", {},
        enterprise=True,
    )
    return app


@pytest.fixture
async def api(enterprise_app):
    app = enterprise_app
    roles = Roles(ROOT / "model/roles.yaml", enterprise=True)
    db, fga = Database(roles), OpenFGAResponses()
    await initialize(db)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fga), base_url="https://example.org") as upstream:
        engine = Engine(upstream, consistent_lists=True)
        engine.store_id = "synthetic"
        store = EnterpriseStore(db, engine, roles)
        app.state.service = ManagementService(store)
        app.state.pdp = EnterprisePDP(store, engine, roles)
        app.state.logs = Logs(db, required=True, days=90)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
            async def post(path, body, status=200, *, admin=None):
                if admin is None:
                    admin = path.startswith("management/")
                if not path.startswith("/"):
                    path = f"/enterprise/v1/{path}"
                key = "synthetic-manager" if admin else "synthetic-gateway"
                response = await client.post(path, json=body, headers={"Authorization": "Bearer " + key})
                assert response.status_code == status, (path, response.status_code, response.json())
                return response.json()

            yield post, db, fga
    db.db.close()


ORG = {"tenant_id": "org_a", "group_id": "org_a"}
OTHER = {"tenant_id": "org_b", "group_id": "org_b"}
USER = {**ORG, "user_id": "employee_0001"}
KB = {**USER, "backend_id": "dap", "kb_id": "dap_demo"}
CREATE = {**KB, "name": "Demo"}
ADMIN = {"tenant_id": "org_a", "actor_id": "operator_a", "platform_admin": True}
VIEWER = {**ADMIN, "user_id": "employee_0002", "kb_id": KB["kb_id"], "role": "viewer", "remove": False}
READ = {"subject": {"type": "user", "id": USER["user_id"]}, "action": {"name": "kb.view"}}
CHECK = {**READ, "resource": {"type": "kb", "id": KB["kb_id"]}, "context": ORG}
SEARCH = {**READ, "resource": {"type": "kb"}, "context": ORG}
SINGLE = "/access/v1/evaluation"
BATCH = "/access/v1/evaluations"
LIST = "/access/v1/search/resource"
OVERVIEW = "management/overview"


async def setup_library(post):
    await post("session", USER)
    await post("session", {**ORG, "user_id": VIEWER["user_id"]})
    await post("kbs", CREATE)


async def test_boundary(api):
    post, db, fga = api
    await post("session", USER, 403, admin=True)
    await post(OVERVIEW, ADMIN, 403, admin=False)
    await post(OVERVIEW, {**ADMIN, "platform_admin": "true"}, 422)
    await post("session", {**USER, "tenant_id": "org_b"}, 403)
    await post("session", {**USER, "group_id": ""}, 422)
    await post("kbs", CREATE, 403)
    await post("kbs", {**CREATE, "kb_id": "ojw_other"}, 422)
    await post("kbs", {**CREATE, "backend_id": "wk"}, 422)
    for path, body in [(SINGLE, CHECK), (LIST, SEARCH), (BATCH, {"evaluations": []})]:
        for context in [None, {"tenant_id": "org_a"}, {**ORG, "group_id": "org_b"}]:
            await post(path, {**body, "context": context}, 403)
    for path in ["/admin/v1/grants", "/resources/v1/register", "/identity/v1/users", "/access/v1/unauthenticated"]:
        await post(path, {}, 404, admin=True)
    assert not fga.calls
    assert not await db.fetchval("SELECT 1 FROM enterprise_tenants")
    assert await db.fetchval("SELECT count(*) FROM audit_log WHERE operation='access.invalid_context'") == 9


async def test_no_organization_sentinel_is_never_registered(api):
    post, db, fga = api
    absent = {"group_id": "__none__", "tenant_id": "__none__"}
    event = {**USER, "request_id": "demo", "operation": "list", "result": "denied", "status_code": 403}
    for path, body in [("session", USER), ("kbs", CREATE), ("kbs/remove", KB), ("events", event)]:
        await post(path, {**body, **absent}, 403)
        await post(path, {**body, "group_id": "__none__"}, 403)
    for path, body in [(SINGLE, CHECK), (BATCH, {**CHECK, "evaluations": [{}]}), (LIST, SEARCH)]:
        await post(path, {**body, "context": absent}, 403)
    manager = {**ADMIN, "tenant_id": "__none__"}
    await post(OVERVIEW, manager, 403)
    await post("management/grant", {**VIEWER, **manager}, 403)
    await post("management/scope", {**manager, "user_id": USER["user_id"], "role": "tenant", "remove": False}, 403)
    await post("management/member", {**manager, "user_id": USER["user_id"], "action": "disable"}, 403)
    assert not (await post(OVERVIEW, {**ADMIN, "tenant_id": None}))["tenants"]
    assert not fga.calls
    assert not await db.fetchval("SELECT 1 FROM enterprise_tenants")
    assert not await db.fetchval("SELECT 1 FROM enterprise_members")
    assert not await db.fetchval("SELECT 1 FROM audit_log WHERE tenant_id IS NOT NULL OR group_id IS NOT NULL")
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute("INSERT INTO enterprise_tenants VALUES('__none__','__none__')")


async def test_namespace_and_openfga(api):
    post, db, fga = api
    await setup_library(post)
    write = fga.calls[-1][1]["writes"]["tuple_keys"]
    assert {item["relation"] for item in write} == {
        "space", "assignee", "p_meta", "p_retrieve", "p_view", "p_export", "p_write", "p_configure", "p_delete",
    }
    assert any(item["user"] == "user:org_a|employee_0001" for item in write)
    assert await post(SINGLE, CHECK) == {"decision": False}
    assert fga.calls[-1][0] == "check"
    assert fga.calls[-1][1]["tuple_key"] == {
        "user": "user:org_a|employee_0001", "object": "kb:org_a|dap_demo", "relation": "view",
    }
    fga.allow = True
    assert await post(SINGLE, CHECK) == {"decision": True}
    await post("session", {**USER, **OTHER})
    await post("kbs", {**CREATE, **OTHER}, 409)
    await post("kbs", {**CREATE, "user_id": VIEWER["user_id"]}, 409)
    await post("kbs", CREATE)
    assert await post(SINGLE, {**CHECK, "context": OTHER}) == {"decision": False}
    assert await post(SINGLE, {**CHECK, "actor": {"type": "agent", "id": "agent_a"}}) == {"decision": False}
    assert await post(SINGLE, {**CHECK, "action": {"name": "unknown"}}) == {"decision": False}
    assert await post(SINGLE, {**CHECK, "subject": {"type": "group", "id": USER["user_id"]}}) == {"decision": False}
    await post("kbs", {**CREATE, **OTHER, "kb_id": "dap_other"})
    fga.objects = ["kb:org_a|dap_demo", "kb:org_b|dap_other", "kb:org_a|dap_history", "kb:dap_old"]
    assert await post(LIST, SEARCH) == {"results": [CHECK["resource"]]}
    assert await post(LIST, {**SEARCH, "context": OTHER}) == {"results": [{"type": "kb", "id": "dap_other"}]}
    assert fga.calls[-1][1]["user"] == "user:org_b|employee_0001"
    entries = [{}, {"resource": {"type": "kb", "id": "dap_other"}}, {"resource": {"type": "kb", "id": "dap_old"}}]
    result = await post(BATCH, {**CHECK, "evaluations": entries})
    assert result["evaluations"] == [{"decision": value} for value in (True, False, False)]
    assert fga.calls[-1][0] == "batch-check" and len(fga.calls[-1][1]["checks"]) == 1
    assert "dap_other" not in json.dumps(await post(OVERVIEW, ADMIN))
    assert "dap_demo" not in json.dumps(await post(OVERVIEW, {**ADMIN, "tenant_id": "org_b"}))
    assert not await db.fetchval("SELECT 1 FROM access_log WHERE group_id<>tenant_id OR group_id IS NULL")
    await post("kbs/remove", {**KB, "user_id": VIEWER["user_id"]}, 403)
    await post("kbs/remove", {**KB, **OTHER}, 403)
    await post("kbs/remove", KB)
    assert await post(LIST, SEARCH) == {"results": []}
    await post("kbs", {**CREATE, **OTHER}, 409)
    await post("kbs", CREATE, 409)


async def test_viewer_revocation_and_recovery(api):
    post, db, fga = api
    await setup_library(post)
    await post("session", {**OTHER, "user_id": "employee_0003"})
    await post("management/grant", {**VIEWER, "user_id": "employee_0003"}, 403)
    await post("management/grant", {**VIEWER, "tenant_id": "org_b"}, 403)
    await post("management/grant", {**VIEWER, "role": "owner"}, 422)
    await post("management/grant", {**VIEWER, "user_id": USER["user_id"]}, 409)
    await post("management/grant", VIEWER)
    added = fga.calls[-1][1]["writes"]["tuple_keys"]
    assert {item["relation"] for item in added} == {"assignee", "p_view", "p_meta", "p_retrieve"}
    assert any(item["user"] == "user:org_a|employee_0002" for item in added)
    check = {**CHECK, "subject": {"type": "user", "id": VIEWER["user_id"]}}
    fga.allow = True
    assert (await post(SINGLE, check))["decision"]
    await post("management/grant", {**VIEWER, "remove": True})
    assert fga.calls[-1][1]["deletes"]["tuple_keys"] == added
    fga.allow = False
    assert not (await post(SINGLE, check))["decision"]
    view = await post(OVERVIEW, ADMIN)
    assert view["grants"] == []
    attempts = [event for event in view["events"] if event["operation"] == "management.grant"]
    assert any(e["result"] == "denied" for e in attempts)
    assert all(e["target_user_id"] is None for e in attempts if e["result"] == "denied")
    changes = [event for event in attempts if event["result"] == "success"]
    assert {event["remove"] for event in changes} == {True, False}
    assert all(event["target_user_id"] == VIEWER["user_id"] for event in changes)
    await post("management/grant", VIEWER)
    fga.failure = "write"
    await post("management/grant", {**VIEWER, "remove": True}, 503)
    await post(OVERVIEW, ADMIN, 503)
    assert await db.fetchval("SELECT result FROM audit_log WHERE operation='management.grant.sync'") == "error"
    for path, body in [(SINGLE, CHECK), (LIST, SEARCH), (BATCH, {**CHECK, "evaluations": [{}]})]:
        await post(path, body, 503)
    fga.failure = None
    await post("management/grant", {**VIEWER, "remove": True})
    assert not (await post(SINGLE, check))["decision"]
    assert (await db.fetchrow("SELECT * FROM engine_state"))["pending_delete"] == []
    fga.failure = "check"
    await post(SINGLE, {**CHECK, "context": {**ORG, "trace": "demo_error"}}, 503)
    assert await db.fetchval("SELECT result FROM audit_log WHERE trace='demo_error'") == "error"


async def test_administration_and_scoped_activity(api):
    post, db, fga = api
    await setup_library(post)
    await post("session", {**USER, **OTHER})
    await post("session", {**ORG, "user_id": "employee_0003"})
    await post("kbs", {**CREATE, "backend_id": "ojw", "kb_id": "ojw_library"})
    written = fga.calls[-1][1]["writes"]["tuple_keys"]
    assert {entry["relation"] for entry in written} == {"space", "assignee", "p_view", "p_retrieve", "p_meta"}
    await post("management/grant", {**VIEWER, "kb_id": "ojw_library"}, 403)
    actor = {"actor_id": "employee_0002", "platform_admin": False}
    tenant = {**actor, "tenant_id": "org_a"}
    limited = {**tenant, "actor_id": "employee_0003"}
    scope = {**ADMIN, "role": "tenant", "user_id": actor["actor_id"], "remove": False}
    await post(OVERVIEW, actor, 403)
    await post("management/scope", {**scope, "space_id": "dap_default"}, 422)
    await post("management/scope", scope)
    await post("management/scope", {**scope, **tenant}, 403)
    grant_scope = {**tenant, "role": "space", "space_id": "dap_default",
                   "user_id": limited["actor_id"], "remove": False}
    await post("management/scope", {**grant_scope, "space_id": "ojw_default"}, 403)
    await post("management/scope", grant_scope)
    await post("management/scope", {**grant_scope, **limited}, 403)
    await post(OVERVIEW, {**actor, "tenant_id": "org_b"}, 403)
    options = await post(OVERVIEW, actor)
    assert options["tenants"] == [{"tenant_id": "org_a"}]
    assert options["tenant_id"] is None and options["scope"] == "tenant" and not options["kbs"]
    assert len((await post(OVERVIEW, {**actor, "platform_admin": True}))["tenants"]) == 2
    assert not (await post(SINGLE, {**CHECK, "subject": {"type": "user", "id": limited["actor_id"]}}))["decision"]
    await post("management/grant", {**VIEWER, **limited})
    correlation = {"request_id": "request_demo", "trace": "trace_demo"}
    event = {**USER, **correlation, "operation": "download", "result": "error", "status_code": 503}
    fga.allow = True
    assert (await post(SINGLE, {**CHECK, "context": {**ORG, **correlation}}))["decision"]
    await post("events", {**event, "kb_id": "dap_demo"})
    await post("events", {**event, "kb_id": "ojw_library"})
    await post("events", {**event, **OTHER, "operation": "unrelated"})
    await post("events", event)
    space_view = await post(OVERVIEW, limited)
    assert space_view["scope"] == "space"
    assert space_view["spaces"] == [{
        "backend_id": "dap", "space_id": "dap_default", "name": "默认空间",
        "create_all": True, "create_users": [], "create_groups": [],
    }]
    assert [kb["kb_id"] for kb in space_view["kbs"]] == ["dap_demo"]
    assert space_view["grants"] == [{
        "kb_id": "dap_demo", "user_id": actor["actor_id"], "role": "viewer", "doc_id": None, "group_id": None,
    }]
    assert all(item["role"] == "space" for item in space_view["scopes"])
    assert all(item["kb_id"] in ("dap_demo", None) for item in space_view["events"])
    assert all(item["operation"] != "session" for item in space_view["events"])
    correlated = [item for item in space_view["events"] if item["trace"] == correlation["trace"]]
    assert {item["result"] for item in correlated} == {"success", "error"}
    assert len(correlated) == 2
    assert all(item["request_id"] == "request_demo" and isinstance(item["created_at"], str) for item in correlated)
    assert await db.fetchval("SELECT status_code FROM audit_log WHERE trace='trace_demo'") == 503
    view = await post(OVERVIEW, tenant)
    assert len(view["kbs"]) == 2 and view["scope"] == "tenant"
    assert not any(e["operation"] == "unrelated" for e in view["events"])
    await post("management/scope", {**grant_scope, "remove": True})
    await post("management/grant", {**VIEWER, **limited}, 403)
    await post("management/scope", {**scope, "remove": True})
    await post(OVERVIEW, tenant, 403)


async def test_membership_tombstones(api):
    post, db, fga = api
    await setup_library(post)
    await post("session", {**USER, **OTHER})
    await post("kbs", {**CREATE, **OTHER, "kb_id": "dap_other"})
    await post("management/scope", {**ADMIN, "role": "tenant", "user_id": USER["user_id"], "remove": False})
    await post("management/grant", VIEWER)
    member = {**ADMIN, "action": "remove", "user_id": USER["user_id"]}
    tenant = {**ADMIN, "platform_admin": False, "actor_id": USER["user_id"]}
    await post("management/member", {**member, **tenant, "action": "disable"}, 403)
    await post("management/member", {**member, **tenant}, 403)
    await post("management/member", member)
    assert fga.calls[-1][1]["deletes"]["tuple_keys"]
    await post("session", USER, 403)
    await post("kbs", {**CREATE, "kb_id": "dap_new"}, 403)
    await post(OVERVIEW, tenant, 403)
    fga.allow = True
    assert not (await post(SINGLE, CHECK))["decision"]
    assert (await post(LIST, SEARCH))["results"] == []
    await post("session", {**USER, **OTHER})
    another = {**CHECK, "resource": {"type": "kb", "id": "dap_other"}, "context": OTHER}
    assert (await post(SINGLE, another))["decision"]
    await post("management/member", {**member, "action": "disable", "tenant_id": "org_b"})
    assert not (await post(SINGLE, another))["decision"]
    await post("session", {**USER, **OTHER}, 403)
    await post("session", {**USER, "tenant_id": "org_c", "group_id": "org_c"}, 403)
    await post(OVERVIEW, {**ADMIN, "actor_id": USER["user_id"]}, 403)
    await post("management/member", {**member, "user_id": VIEWER["user_id"]})
    assert (await post(OVERVIEW, ADMIN))["grants"] == []
    await post("management/grant", VIEWER, 403)
    assert not await db.fetchval("SELECT 1 FROM enterprise_tenants WHERE tenant_id='org_c'")


async def test_disjoint_da_spaces(api):
    post, _, _ = api
    await setup_library(post)
    await post("session", {**ORG, "user_id": "employee_0003"})
    await post("management/space", {
        **ADMIN, "space_id": "second", "name": "Second", "create_all": True, "create_users": [], "create_groups": [],
    })
    await post("kbs", {**CREATE, "space_id": "second", "kb_id": "dap_second"})
    actor = {**ADMIN, "actor_id": "employee_0003", "platform_admin": False}
    await post("management/scope", {**ADMIN, "user_id": actor["actor_id"], "role": "space",
                                    "space_id": "dap_default", "remove": False})
    await post("management/grant", {**VIEWER, "kb_id": "dap_second"})
    for remove in (True, False):
        await post("management/grant", {**VIEWER, **actor, "kb_id": "dap_second", "remove": remove}, 403)
    await post("events", {**USER, "request_id": "demo", "operation": "list", "result": "success",
                          "status_code": 200, "kb_id": "dap_second"})
    await post(SINGLE, {**CHECK, "resource": {"type": "kb", "id": "dap_second"}})
    await post(LIST, SEARCH)
    overview = await post(OVERVIEW, actor)
    assert "dap_second" not in json.dumps(overview)
    assert not overview["grants"]
    assert not any(item["operation"].startswith("access.search") for item in overview["events"])
    assert (await post(OVERVIEW, ADMIN))["grants"][0]["kb_id"] == "dap_second"


def test_deployment_isolation(monkeypatch):
    monkeypatch.setenv("AUTHZ_ENTERPRISE", "false")
    assert not any(path.startswith("/enterprise/") for path in create_app().openapi()["paths"])
    monkeypatch.setenv("AUTHZ_ENTERPRISE", "true")
    paths = create_app().openapi()["paths"]
    assert not any(path.startswith(("/admin/", "/resources/", "/identity/")) for path in paths)
    monkeypatch.setenv("AUTHZ_TEST_GATEWAY", "synthetic-gateway")
    for invalid in ("", "bound@wk=UNSET:admin", "service=AUTHZ_TEST_GATEWAY:admin,access",
                    "gateway=AUTHZ_TEST_GATEWAY:access;admin=AUTHZ_TEST_GATEWAY:admin"):
        with pytest.raises(ValueError):
            KeyRing(invalid, {}, enterprise=True)


def test_membership_configuration(monkeypatch):
    monkeypatch.setenv("AUTHZ_ENTERPRISE", "true")
    monkeypatch.setenv("AUTHZ_IDENTITY_URL", "")
    monkeypatch.setenv("AUTHZ_MEMBERSHIP_KEY", "")
    with pytest.raises(ValueError, match="requires Identity"):
        Settings(database_url="synthetic")
    assert Settings(database_url="synthetic", enterprise=False).membership_key is None
    monkeypatch.setenv("AUTHZ_IDENTITY_URL", "https://example.org/")
    with pytest.raises(ValueError, match="configured together"):
        Settings(database_url="synthetic")
    monkeypatch.setenv("AUTHZ_MEMBERSHIP_KEY", "synthetic-readonly")
    settings = Settings(database_url="synthetic")
    assert settings.identity_url == "https://example.org/" and settings.membership_key
    assert "synthetic-readonly" not in repr(settings)
    monkeypatch.delenv("AUTHZ_IDENTITY_URL")
    with pytest.raises(ValueError, match="configured together"):
        Settings(database_url="synthetic")


@pytest.fixture
async def directory(api, enterprise_app):
    replies = []

    def respond(request):
        assert request.method == "POST"
        assert str(request.url) == "https://example.org/identity/v1/internal/knowledge/members"
        assert request.headers["Authorization"] == "Bearer synthetic-readonly"
        target, response = replies.pop(0)
        assert json.loads(request.content) == {"group_id": target["group_id"], "user_ids": [target["user_id"]]}
        if isinstance(response, Exception):
            raise response
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        enterprise_app.state.service.membership = MembershipVerifier(
            client, "https://example.org/identity/", "synthetic-readonly"
        )
        yield replies
    assert not replies


def member_response(user, status="active"):
    return httpx.Response(200, json={"users": [{"user_id": user["user_id"], "status": status}]})


async def test_membership_rechecked_on_every_session_and_rejoin(api, directory):
    post, db, fga = api
    await post("session", {**USER, "group_id": "__none__", "tenant_id": "__none__"}, 403)
    other = {**USER, **OTHER}
    directory.extend([
        (USER, httpx.Response(200, json={"users": []})),
        (USER, member_response(USER)),
        (other, member_response(other)),
        (USER, httpx.Response(200, json={"users": []})),
        (USER, member_response(USER)),
    ])
    await post("session", USER, 403)
    assert not await db.fetchval("SELECT 1 FROM enterprise_tenants")
    await post("session", USER)
    await post("kbs", CREATE)
    await post("session", other)
    await post("session", USER, 403)
    assert await db.fetchval("SELECT owner FROM enterprise_kbs WHERE NOT removed") == USER["user_id"]
    await post("session", USER)
    assert len(fga.calls) == 1
    fga.allow = True
    assert (await post(SINGLE, CHECK))["decision"]


@pytest.mark.parametrize("action", ["remove", "disable"])
async def test_membership_cannot_override_tombstone(api, directory, action):
    post, _, _ = api
    directory.extend([(USER, member_response(USER)), (USER, member_response(USER))])
    await post("session", USER)
    await post("management/member", {**ADMIN, "user_id": USER["user_id"], "action": action})
    await post("session", USER, 403)


async def test_membership_identity_failure_denies_even_registered_user(api, directory):
    post, db, _ = api
    directory.append((USER, member_response(USER)))
    await post("session", USER)
    for failure in (
        httpx.ReadTimeout("synthetic timeout"), httpx.Response(503), httpx.Response(401),
        httpx.Response(200, content=b"invalid"), httpx.Response(200, json={}),
        httpx.Response(200, json={"users": [{}]}), httpx.Response(200, json={"users": "invalid"}),
    ):
        directory.append((USER, failure))
        await post("session", USER, 503)
    assert await db.fetchval("SELECT count(*) FROM audit_log WHERE result='error'") == 7
    for response in [member_response(VIEWER), member_response(USER, "inactive")]:
        directory.append((USER, response))
        await post("session", USER, 403)


# Synthetic enterprise DA fixtures.
GUEST = {**ORG, "user_id": VIEWER["user_id"]}
SPACE = {**ADMIN, "space_id": "dap_default", "name": "Main", "create_all": False,
         "create_users": [], "create_groups": []}
GROUP = {**ADMIN, "group_id": "team", "name": "Team", "user_ids": [GUEST["user_id"]],
         "group_ids": [], "remove": False}
PARENT = {**GROUP, "group_id": "parent", "user_ids": [], "group_ids": ["team"]}
GROUP_GRANT = {**VIEWER, "user_id": None, "group_id": "parent", "role": "reader"}
DOCS = ["dap_one", "dap_two"]
SYNC = {**USER, "kb_id": KB["kb_id"], "items": [{"doc_id": doc, "name": doc} for doc in DOCS]}
QUERY = {**GUEST, "kb_id": KB["kb_id"], "doc_ids": DOCS}
DETACH = {**ADMIN, "kb_id": KB["kb_id"], "doc_id": DOCS[0], "inherit": False}
DENIED = {"restricted": True, "read": [], "download": []}


async def test_da_creation_policy_rechecked_and_nested_group_revocation(api):
    post, _, _ = api
    await post("session", USER)
    await post("session", GUEST)
    assert await post("spaces", USER) == {"items": [{"space_id": "dap_default", "name": "默认空间"}]}
    await post("management/space", {**SPACE, "name": "  "}, 422)
    await post("management/group", {**GROUP, "name": "  "}, 422)
    await post("management/space", SPACE)
    await post("session", USER)
    assert await post("spaces", USER) == {"items": []}
    await post("kbs", CREATE, 403)
    await post("kbs", {**CREATE, "space_id": "dap_default"}, 403)
    await post("management/group", GROUP)
    await post("management/group", PARENT)
    limited = {**SPACE, "space_id": "second", "create_groups": ["parent"], "create_users": [USER["user_id"]]}
    await post("management/space", limited)
    for actor in (USER, GUEST):
        assert await post("spaces", actor) == {"items": [{"space_id": "second", "name": "Main"}]}
    await post("kbs", CREATE)
    assert (await post(OVERVIEW, ADMIN))["kbs"][0]["space_id"] == "second"
    await post("management/space", {**SPACE, "create_all": True})
    await post("kbs", {**CREATE, "kb_id": "dap_new"}, 409)
    await post("kbs", {**CREATE, "kb_id": "dap_new", "space_id": "dap_default"})
    await post("management/group", {**GROUP, "user_ids": []})
    assert (await post("spaces", GUEST))["items"] == [{"space_id": "dap_default", "name": "Main"}]
    await post("kbs", {**CREATE, **GUEST, "kb_id": "dap_late", "space_id": "second"}, 403)
    await post("management/space", {**SPACE, "space_id": "ojw_default"}, 403)
    await post("kbs", {**CREATE, "kb_id": "ojw_demo", "backend_id": "ojw", "space_id": "second"}, 403)
    await post("kbs", {**CREATE, "kb_id": "ojw_demo", "backend_id": "ojw"})
    assert all(row["space_id"] != "ojw_default" for row in (await post("spaces", USER))["items"])


async def test_document_only_reader_never_inherits_projected_entry(api):
    post, db, fga = api
    await setup_library(post)
    await post("documents/sync", SYNC)
    await post("documents/sync", {**SYNC, **GUEST}, 403)
    assert await post("documents/check", QUERY) == DENIED
    doc = {**VIEWER, "doc_id": DOCS[0], "role": "reader"}
    await post("management/grant", doc)
    edges = fga.calls[-1][1]["writes"]["tuple_keys"]
    assert {e["relation"] for e in edges} == {"assignee", "p_meta", "p_view", "p_retrieve"}
    fga.allow = True
    fga.objects = ["kb:org_a|dap_demo"]
    guest = {"type": "user", "id": GUEST["user_id"]}
    assert (await post(SINGLE, {**CHECK, "subject": guest}))["decision"]
    assert (await post(LIST, {**SEARCH, "subject": guest}))["results"] == [CHECK["resource"]]
    assert await post("documents/check", {**QUERY, "doc_ids": []}) == DENIED
    batch = {**QUERY, "doc_ids": DOCS + [DOCS[0], "dap_unknown"]}
    access = {"restricted": True, "read": DOCS[:1], "download": DOCS[:1]}
    assert await post("documents/check", batch) == access
    detail = await db.fetchval(
        "SELECT detail FROM audit_log WHERE operation='documents.check' ORDER BY id DESC LIMIT 1"
    )
    assert json.loads(detail) == {**access, "user_id": GUEST["user_id"], "doc_ids": batch["doc_ids"]}
    await post("documents/sync", {**SYNC, **GUEST})
    await post("documents/sync", {**SYNC, **GUEST, "items": [], "remove_ids": DOCS}, 403)
    await post("management/grant", {**doc, "role": "viewer"})
    assert await post("documents/check", QUERY) == {**access, "download": []}
    await post("management/grant", {**doc, "role": "viewer", "remove": True})
    assert fga.calls[-1][1]["deletes"]["tuple_keys"] == edges
    assert await post("documents/check", QUERY) == DENIED


async def test_inheritance_union_and_owner_access(api):
    post, _, fga = api
    await setup_library(post)
    await post("documents/sync", SYNC)
    await post("management/grant", VIEWER)
    assert await post("documents/check", QUERY) == {"restricted": False, "read": DOCS, "download": []}
    assert await post("documents/check", {**QUERY, "doc_ids": []}) == {**DENIED, "restricted": False}
    assert await post("documents/check", {**QUERY, "doc_ids": ["dap_unknown"]}) == DENIED
    reader = {**VIEWER, "role": "reader"}
    await post("management/grant", reader)
    assert any(t["relation"] == "p_export" for t in fga.calls[-1][1]["writes"]["tuple_keys"])
    assert await post("documents/check", QUERY) == {"restricted": False, "read": DOCS, "download": DOCS}
    await post("management/document", DETACH)
    await post("documents/sync", {**SYNC, "items": [{"doc_id": DOCS[0], "name": "Renamed"}]})
    view = await post(OVERVIEW, ADMIN)
    assert view["documents"][0] == {"kb_id": KB["kb_id"], "doc_id": DOCS[0], "name": "Renamed", "inherit": False}
    assert any(e["doc_id"] == DOCS[0] and e["inherit"] is False for e in view["events"])
    assert await post("documents/check", QUERY) == {"restricted": True, "read": DOCS[1:], "download": DOCS[1:]}
    assert await post("documents/check", {**QUERY, **USER}) == {"restricted": True, "read": DOCS, "download": DOCS}
    await post("management/grant", {**VIEWER, "doc_id": DOCS[0]})
    assert await post("documents/check", QUERY) == {"restricted": True, "read": DOCS, "download": DOCS[1:]}
    await post("management/document", {**DETACH, "inherit": True})
    assert await post("documents/check", QUERY) == {"restricted": True, "read": DOCS, "download": DOCS}
    await post("management/grant", {**reader, "remove": True})
    assert await post("documents/check", QUERY) == {**DENIED, "read": DOCS[:1]}
    await post("documents/sync", {**SYNC, "items": [], "remove_ids": DOCS[:1]})
    assert await post("documents/check", QUERY) == DENIED
    assert not (await post(OVERVIEW, ADMIN))["grants"]
    assert fga.calls[-1][1]["deletes"]["tuple_keys"]
    await post("documents/sync", SYNC)
    assert await post("documents/check", QUERY) == DENIED


async def test_group_cycles_diamond_revocation_and_removal(api):
    post, _, fga = api
    await setup_library(post)
    await post("documents/sync", SYNC)
    await post("management/group", GROUP)
    await post("management/group", PARENT)
    await post("management/group", {**GROUP, "group_ids": ["team"]}, 409)
    await post("management/group", {**GROUP, "group_ids": ["parent"]}, 409)
    await post("management/group", {**GROUP, "group_ids": ["missing"]}, 403)
    await post("management/group", {**PARENT, "user_ids": GROUP["user_ids"]})
    await post("management/grant", GROUP_GRANT)
    edges = fga.calls[-1][1]["writes"]["tuple_keys"]
    assert {e["relation"] for e in edges} == {"assignee", "p_meta", "p_view", "p_retrieve", "p_export"}
    assert await post("documents/check", QUERY) == {"restricted": False, "read": DOCS, "download": DOCS}
    last = len(fga.calls)
    await post("management/group", PARENT)
    assert len(fga.calls) == last
    await post("management/document", DETACH)
    await post("management/grant", {**GROUP_GRANT, "doc_id": DOCS[0], "role": "viewer"})
    assert await post("documents/check", QUERY) == {"restricted": True, "read": DOCS, "download": DOCS[1:]}
    await post("management/group", {**GROUP, "remove": True})
    assert await post("documents/check", QUERY) == DENIED
    assert any(e["relation"] == "p_export" for e in fga.calls[-1][1]["deletes"]["tuple_keys"])
    view = await post(OVERVIEW, ADMIN)
    assert view["groups"] == [{"group_id": "parent", "name": "Team", "user_ids": [], "group_ids": []}]
    assert any(e["group_id"] == "parent" and e["doc_id"] == DOCS[0] for e in view["events"])
    await post("management/group", {**PARENT, "group_ids": [], "user_ids": GROUP["user_ids"]})
    await post("management/space", {**SPACE, "create_groups": ["parent"]})
    await post("management/group", {**PARENT, "remove": True})
    assert await post("documents/check", QUERY) == DENIED
    assert not (await post(OVERVIEW, ADMIN))["grants"]
    assert await post("spaces", GUEST) == {"items": []}


async def test_document_sync_batch_and_scoping(api):
    post, _, _ = api
    await setup_library(post)
    await post("session", {**USER, **OTHER})
    await post("kbs", {**CREATE, **OTHER, "kb_id": "dap_other"})
    await post("documents/sync", SYNC)
    await post("documents/sync", {**SYNC, **OTHER}, 403)
    await post("documents/sync", {**SYNC, **OTHER, "kb_id": "dap_other"}, 409)
    await post("documents/sync", {**SYNC, "remove_ids": DOCS}, 422)
    await post("documents/sync", {**SYNC, "items": [{"doc_id": "ojw_demo", "name": "demo"}]}, 422)
    await post("documents/sync", {**SYNC, "items": [{"doc_id": DOCS[0], "name": "demo", "text": "demo"}]}, 422)
    await post("documents/sync", SYNC, 403, admin=True)
    await post("documents/check", QUERY, 403, admin=True)
    await post("documents/check", {**QUERY, **USER, **OTHER}, 403)
    await post("documents/check", {**QUERY, "doc_ids": ["dap_"]}, 422)
    await post("documents/check", {**QUERY, "doc_ids": ["dap_one"] * 201}, 422)
    batch = [f"dap_{i}" for i in range(197)] + DOCS
    response = await post("documents/check", {**QUERY, **USER, "doc_ids": batch + DOCS[:1]})
    assert response == {"restricted": True, "read": DOCS, "download": DOCS}
    await post("management/grant", {**VIEWER, "user_id": None}, 422)
    await post("management/grant", {**VIEWER, "group_id": "team"}, 422)
    await post("management/grant", {**VIEWER, "doc_id": "dap_unknown"}, 403)
    await post("management/document", {**DETACH, "inherit": "false"}, 422)
    await post("management/document", {**DETACH, "doc_id": "dap_unknown"}, 403)
    await post("kbs/remove", KB)
    await post("documents/check", {**QUERY, **USER}, 403)
    assert not (await post(OVERVIEW, ADMIN))["documents"]


async def test_da_scoped_management_and_cross_tenant_subjects(api):
    post, _, _ = api
    await setup_library(post)
    await post("session", {**USER, **OTHER})
    await post("session", {**OTHER, "user_id": "other_member"})
    await post("management/group", {**GROUP, "tenant_id": "org_b", "user_ids": ["other_member"]})
    await post("management/group", PARENT, 403)
    await post("management/group", {**GROUP, "user_ids": ["other_member"]}, 403)
    await post("management/space", {**SPACE, "create_groups": ["team"]}, 403)
    await post("management/space", {**SPACE, "create_users": ["other_member"]}, 403)
    await post("management/grant", {**GROUP_GRANT, "group_id": "team"}, 403)
    await post("management/space", {**SPACE, "space_id": "second", "create_all": True})
    await post("kbs", {**CREATE, "kb_id": "dap_other", "space_id": "second"})
    await post("documents/sync", SYNC)
    await post("documents/sync", {**SYNC, "kb_id": "dap_other", "items": [{"doc_id": "dap_third", "name": "Third"}]})
    limited = {**ADMIN, "actor_id": GUEST["user_id"], "platform_admin": False}
    await post("management/scope", {**ADMIN, "user_id": GUEST["user_id"], "role": "space",
                                    "space_id": "dap_default", "remove": False})
    await post("management/group", {**GROUP, **limited}, 403)
    await post("management/space", {**SPACE, **limited}, 403)
    await post("management/space", {**SPACE, **limited, "name": "默认空间"})
    for sid in ("second", "new"):
        await post("management/space", {**SPACE, **limited, "space_id": sid}, 403)
    await post("management/document", {**DETACH, **limited})
    other = {"kb_id": "dap_other", "doc_id": "dap_third"}
    await post("management/document", {**DETACH, **other, **limited}, 403)
    await post("management/grant", {**VIEWER, **other, **limited}, 403)
    await post("management/grant", {**VIEWER, "doc_id": "dap_third"}, 403)
    await post("management/grant", {**VIEWER, **other})
    view = await post(OVERVIEW, limited)
    assert "dap_third" not in json.dumps(view) and not view["groups"] and not view["grants"]
    assert [row["doc_id"] for row in view["documents"]] == DOCS
    assert await post("documents/check", QUERY) == DENIED


async def test_directory_required_for_new_members_and_grants_but_not_revocation(api, directory):
    post, db, _ = api
    directory.extend([(USER, member_response(USER)), (GUEST, member_response(GUEST))])
    await setup_library(post)
    for path, payload in (
        ("management/group", GROUP), ("management/grant", VIEWER),
        ("management/space", {**SPACE, "create_users": [GUEST["user_id"]]}),
    ):
        directory.append((GUEST, member_response(GUEST, "inactive")))
        await post(path, payload, 403)
    directory.extend([(GUEST, member_response(GUEST)), (GUEST, member_response(GUEST))])
    await post("management/group", GROUP)
    await post("management/group", PARENT)
    directory.append((GUEST, httpx.Response(503)))
    await post("management/grant", GROUP_GRANT, 503)
    assert await db.fetchval("SELECT result FROM audit_log WHERE operation='management.grant.identity'") == "error"
    assert not (await post(OVERVIEW, ADMIN))["grants"]
    directory.append((GUEST, member_response(GUEST)))
    await post("management/grant", GROUP_GRANT)
    await post("management/grant", {**GROUP_GRANT, "remove": True})
    await post("management/group", {**GROUP, "user_ids": []})
    await post("management/group", {**PARENT, "remove": True})
    assert not (await post(OVERVIEW, ADMIN))["grants"]


async def test_group_changed_during_directory_verification(api, enterprise_app):
    post, db, _ = api
    await setup_library(post)
    await post("session", {**ORG, "user_id": "employee_0003"})
    await post("management/group", GROUP)
    await post("management/group", PARENT)

    class ChangingDirectory:
        async def all_active(self, tenant, users):
            assert users == [GUEST["user_id"]]
            assert not db.db.in_transaction
            await db.execute("INSERT INTO enterprise_group_users VALUES($1,'team','employee_0003')", tenant)
            return True

    enterprise_app.state.service.membership = ChangingDirectory()
    await post("management/grant", GROUP_GRANT, 409)
    assert not (await post(OVERVIEW, ADMIN))["grants"]


async def test_document_entry_survives_kb_viewer_removal_without_inheritance(api):
    post, _, fga = api
    await setup_library(post)
    await post("documents/sync", SYNC)
    await post("management/grant", VIEWER)
    calls = len(fga.calls)
    doc = {**VIEWER, "doc_id": DOCS[0]}
    await post("management/grant", doc)
    await post("management/grant", {**VIEWER, "remove": True})
    # Both paths use exactly the same FGA viewer tuples. Only the explicit doc remains.
    assert len(fga.calls) == calls
    assert await post("documents/check", QUERY) == {**DENIED, "read": DOCS[:1]}
    fga.failure = "write"
    await post("management/grant", {**doc, "remove": True}, 503)
    await post("documents/check", QUERY, 503)
    await post("spaces", GUEST, 503)
    fga.failure = None
    await post("management/grant", {**doc, "remove": True})
    assert await post("documents/check", QUERY) == DENIED
