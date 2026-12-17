"""Opt in with AUTHZ_TEST_DA_DOCKER=1. Uses only disposable instances and synthetic data."""

import asyncio
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from uuid import uuid4

import asyncpg
import httpx
import pytest

from authz_service.config import ROOT
from authz_service.main import create_app
from authz_service.membership import MembershipVerifier

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("AUTHZ_TEST_DA_DOCKER") != "1", reason="requires disposable DA test containers"),
]


@contextmanager
def container(image, port, options=(), args=(), **env):
    docker = shutil.which("docker")
    if docker is None:
        raise FileNotFoundError("Docker CLI required for the DA integration test")
    docker = os.path.abspath(docker)
    publish = f"127.0.0.1::{port}"  # NOSONAR(S1313) Docker assigns an ephemeral port on IPv4 loopback.
    cid = subprocess.check_output(  # NOSONAR(S4721) Fixed test images and arguments, no shell.
        [docker, "run", "--rm", "-d", "--pull=never", "--memory=128m", "-p", publish,
         *options, image, *args], text=True, env={**os.environ, **env},
    ).strip()
    try:
        binding = subprocess.check_output(  # NOSONAR(S4721) Use the ID returned by Docker, no shell.
            [docker, "port", cid, str(port)], text=True,
        ).strip()
        host, _, published = binding.rpartition(":")
        if host != "127.0.0.1" or not published.isdecimal() or not 0 < int(published) <= 65535:
            raise RuntimeError("Expected a private IPv4 loopback port for the test service")
        yield int(published)
    finally:
        subprocess.run(  # NOSONAR(S4721) Stop only this test's container, no shell.
            [docker, "stop", "-t", "2", cid], check=True, stdout=subprocess.DEVNULL,
        )


async def seed_previous_schema(url):
    for attempt in range(80):
        try:
            conn = await asyncpg.connect(url, timeout=2)
            break
        except (OSError, asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError):
            if attempt == 79:
                raise
            await asyncio.sleep(0.2)
    try:
        for migration in sorted((ROOT / "migrations").glob("00[1-7]_*.sql")):
            await conn.execute(migration.read_text())
        await conn.execute("""
            INSERT INTO enterprise_tenants VALUES ('org_a','org_a'), ('org_b','org_b');
            INSERT INTO enterprise_members(tenant_id,user_id) VALUES ('org_a','owner_a'), ('org_a','reader_a');
            INSERT INTO enterprise_spaces VALUES ('org_a','dap_default','dap');
            INSERT INTO enterprise_kbs(tenant_id,kb_id,backend_id,space_id,name,owner)
                VALUES ('org_a','dap_old','dap','dap_default','Demo','owner_a');
            INSERT INTO enterprise_grants VALUES ('org_a','dap_old','reader_a','viewer');
        """)
    finally:
        await conn.close()


async def test_da_upgrade_and_openfga(monkeypatch):
    password = uuid4().hex
    postgres = container(
        "postgres:16-alpine", 5432, options=("--tmpfs", "/var/lib/postgresql/data", "-e", "POSTGRES_PASSWORD"),
        args=("-c", "shared_buffers=8MB", "-c", "max_connections=20"), POSTGRES_PASSWORD=password,
    )
    openfga = container("openfga/openfga:v1.23.0", 8080, args=("run", "--datastore-engine", "memory"))
    with postgres as db_port, openfga as fga_port:
        url = f"postgresql://postgres:{password}@127.0.0.1:{db_port}/postgres"
        await seed_previous_schema(url)
        monkeypatch.setenv("AUTHZ_ENTERPRISE", "true")
        monkeypatch.setenv("AUTHZ_KEYS", "gateway=TEST_DA_GATEWAY:access;manager=TEST_DA_MANAGER:admin")
        monkeypatch.setenv("TEST_DA_GATEWAY", uuid4().hex)
        monkeypatch.setenv("TEST_DA_MANAGER", uuid4().hex)
        monkeypatch.setenv("AUTHZ_DATABASE_URL", url)
        monkeypatch.setenv("AUTHZ_OPENFGA_URL", f"http://127.0.0.1:{fga_port}")
        monkeypatch.setenv("AUTHZ_IDENTITY_URL", "https://example.org")
        monkeypatch.setenv("AUTHZ_MEMBERSHIP_KEY", uuid4().hex)
        app = create_app()

        def identity(request):
            users = json.loads(request.content)["user_ids"]
            return httpx.Response(200, json={"users": [{"user_id": u, "status": "active"} for u in users]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(identity)) as directory:
            async with app.router.lifespan_context(app):
                app.state.service.membership = MembershipVerifier(directory, "https://example.org", uuid4().hex)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://example.org") as api:
                    await grant_cycle(api)
            # A second startup replays all migrations against the new schema.
            async with app.router.lifespan_context(app):
                db = app.state.store.pool
                assert not await db.fetchval("SELECT create_all FROM enterprise_spaces WHERE tenant_id='org_a'")
                assert await db.fetchval("SELECT count(*) FROM enterprise_documents WHERE NOT inherit") == 1
                assert await db.fetchval("SELECT count(*) FROM enterprise_spaces WHERE tenant_id='org_b'") == 1


async def grant_cycle(api):
    async def post(path, body):
        key = "TEST_DA_MANAGER" if path.startswith("management/") else "TEST_DA_GATEWAY"
        if not path.startswith("/"):
            path = f"/enterprise/v1/{path}"
        response = await api.post(path, json=body, headers={"Authorization": "Bearer " + os.environ[key]})
        assert response.status_code == 200, (path, response.status_code, response.json())
        return response.json()

    tenant = {"tenant_id": "org_a", "group_id": "org_a"}
    owner = {**tenant, "user_id": "owner_a"}
    guest = {**tenant, "user_id": "reader_a"}
    admin = {"tenant_id": "org_a", "actor_id": "operator_a", "platform_admin": True}
    kb = {"kb_id": "dap_demo"}
    resource = {"type": "kb", "id": kb["kb_id"]}
    docs = ["dap_first", "dap_second"]
    query = {**guest, **kb, "doc_ids": docs}

    async def verify(action, expected, target=None):
        if target is None:
            target = resource
        data = {"subject": {"type": "user", "id": guest["user_id"]}, "action": {"name": action}, "context": tenant}
        item = {**data, "resource": target}
        assert (await post("/access/v1/evaluation", item))["decision"] is expected
        batch = await post("/access/v1/evaluations", {**item, "evaluations": [{}]})
        assert batch["evaluations"] == [{"decision": expected}]
        listed = await post("/access/v1/search/resource", {**data, "resource": {"type": "kb"}})
        assert (target in listed["results"]) is expected

    assert (await post("management/overview", admin))["grants"][0]["role"] == "viewer"
    await post("session", guest)
    await post("session", owner)
    legacy = {"type": "kb", "id": "dap_old"}
    await verify("kb.view", True, legacy)
    await verify("kb.export", False, legacy)
    await post("management/space", {**admin, "space_id": "dap_default", "name": "Main", "create_all": False,
                                    "create_users": ["owner_a"], "create_groups": []})
    assert not (await post("spaces", guest))["items"]
    await post("kbs", {**owner, **kb, "backend_id": "dap", "name": "Demo"})
    await post("documents/sync", {**owner, **kb, "items": [{"doc_id": doc, "name": doc} for doc in docs]})
    await post("management/document", {**admin, **kb, "doc_id": docs[0], "inherit": False})
    group = {**admin, "name": "Team", "group_id": "team", "user_ids": ["reader_a"], "group_ids": [], "remove": False}
    await post("management/group", group)
    await post("management/group", {**group, "group_id": "parent", "user_ids": [], "group_ids": ["team"]})
    grant = {**admin, **kb, "role": "reader", "group_id": "parent", "remove": False}
    await post("management/grant", {**grant, "doc_id": docs[0]})
    for action in ("kb.meta", "kb.view", "kb.retrieve"):
        await verify(action, True)
    for action in ("kb.export", "kb.write"):
        await verify(action, False)
    assert await post("documents/check", query) == {"restricted": True, "read": docs[:1], "download": docs[:1]}
    await post("management/grant", grant)
    await verify("kb.export", True)
    await post("management/grant", {**grant, "doc_id": docs[0], "remove": True})
    assert await post("documents/check", query) == {"restricted": True, "read": docs[1:], "download": docs[1:]}
    await post("management/group", {**group, "user_ids": []})
    await verify("kb.view", False)
    await verify("kb.export", False)
    assert not (await post("documents/check", query))["read"]
    assert len((await post("management/overview", admin))["documents"]) == 2

    # The old database now has a versioned, upload-only grant. Exercise checks, batch and ListObjects.
    role = {**admin, "scope": "tenant", "name": "Collector", "actions": ["upload"], "enabled": True}
    await post("management/role", role)
    directory = await post("management/overview", admin)
    role_id = next(item["role_id"] for item in directory["roles"] if item["name"] == role["name"])
    assign = {**admin, **kb, "subject_type": "user", "subject_id": guest["user_id"],
              "role_id": role_id, "version": 1, "remove": False}
    await post("management/assignment", assign)
    for action in ("kb.meta", "kb.upload"):
        await verify(action, True)
    for action in ("kb.write", "kb.update", "kb.remove_document", "kb.delete", "kb.view", "kb.configure"):
        await verify(action, False)
    await post("management/role", {**role, "role_id": role_id, "version": 1,
                                   "actions": ["read", "config", "update", "delete"]})
    await verify("kb.view", False)
    await post("management/assignment", {**assign, "version": 2})
    for action in ("kb.view", "kb.configure", "kb.update", "kb.remove_document"):
        await verify(action, True)
    for action in ("kb.delete", "kb.upload", "kb.write"):
        await verify(action, False)
    for action in ("update", "delete"):
        assert (await post("documents/mutable", {**query, "action": action}))["allowed"] == docs[1:]

    async def policy(actions):
        payload = {**admin, "enabled": True, "subjects": ["all"], "actions": actions}
        preview = await post("management/policy-preview", payload)
        await post("management/policy", {**payload, "revision": preview["revision"]})
        return preview["impacts"]

    await policy(["read", "download"])
    share = {**kb, "subject_type": "all", "subject_id": "all", "role_id": "reader", "version": 1}
    await post("shares/change", {**owner, **share, "remove": False})
    await verify("kb.export", True)
    assert (await post("documents/check", query))["download"] == docs[1:]
    await post("management/revoke-share", {**admin, **share, "shared_by": owner["user_id"],
                                          "actions": ["read", "download"]})
    await verify("kb.export", False)
    await verify("kb.configure", True)
    assert (await post("documents/check", query))["read"] == docs[1:]
    await post("shares/change", {**owner, **share, "remove": False})
    await verify("kb.export", True)
    assert (await policy(["read"]))[0]["lost"] == ["download"]
    await policy(["read", "download"])
    await verify("kb.export", False)
    await post("management/assignment", {**assign, "version": 2, "remove": True})
    await verify("kb.view", True)
    await verify("kb.configure", False)
    await post("session", {**guest, "user_id": "new_joiner"})
    assert (await post("documents/check", {**query, "user_id": "new_joiner"}))["read"] == docs[1:]
    assert (await post("/access/v1/evaluation", {
        "subject": {"type": "user", "id": "new_joiner"}, "resource": resource, "action": {"name": "kb.view"},
        "context": tenant,
    }))["decision"]
    options = await post("shares/query", {**owner, **kb})
    assert options["assignments"][0]["actions"] == ["read"]
