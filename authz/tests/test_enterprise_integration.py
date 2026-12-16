"""Opt-in contract test for an isolated enterprise authz + PostgreSQL + OpenFGA stack."""

import os
from uuid import uuid4

import httpx
import pytest

pytestmark = pytest.mark.integration


async def test_enterprise_openfga_grant_cycle():
    url = os.getenv("AUTHZ_TEST_ENTERPRISE_URL")
    if not url or not os.getenv("AUTHZ_ACCESS_KEY") or not os.getenv("AUTHZ_ADMIN_KEY"):
        pytest.skip("configure an isolated enterprise stack and its dedicated test keys")

    suffix = uuid4().hex
    # Both test subjects must be active in both isolated Identity organizations.
    tenant = os.getenv("AUTHZ_TEST_TENANT")
    other = os.getenv("AUTHZ_TEST_OTHER_TENANT")
    owner = os.getenv("AUTHZ_TEST_OWNER")
    reader = os.getenv("AUTHZ_TEST_READER")
    if not all((tenant, other, owner, reader)):
        pytest.skip("configure two isolated Identity organizations and two shared test members")
    assert tenant != other and owner != reader
    context = {"tenant_id": tenant, "group_id": tenant}
    alternate = {"tenant_id": other, "group_id": other}
    kb = f"dap_{suffix}"
    resource = {"type": "kb", "id": kb}
    admin = {"actor_id": f"operator_{suffix}", "tenant_id": tenant, "platform_admin": True}
    grant = {**admin, "user_id": reader, "kb_id": kb, "role": "viewer", "remove": False}
    registration = {**context, "user_id": owner, "backend_id": "dap", "kb_id": kb, "name": "Synthetic library"}

    async with httpx.AsyncClient(base_url=url, timeout=20, trust_env=False) as client:
        async def post(path, body, status=200):
            key = "AUTHZ_ADMIN_KEY" if "/management/" in path else "AUTHZ_ACCESS_KEY"
            response = await client.post(path, json=body, headers={"Authorization": "Bearer " + os.environ[key]})
            assert response.status_code == status, (path, response.status_code)
            return response.json()

        async def verify(user, action, allowed, org=None):
            if org is None:
                org = context
            data = {"subject": {"type": "user", "id": user}, "action": {"name": action}, "context": org}
            item = {**data, "resource": resource}
            assert await post("/access/v1/evaluation", item) == {"decision": allowed}
            batch = await post("/access/v1/evaluations", {**item, "evaluations": [{}]})
            assert batch == {"evaluations": [{"decision": allowed}]}
            listed = await post("/access/v1/search/resource", {**data, "resource": {"type": "kb"}})
            assert listed["results"] == ([resource] if allowed else [])

        for user in (owner, reader):
            for org in (context, alternate):
                await post("/enterprise/v1/session", {**org, "user_id": user})
        await verify(owner, "kb.view", False)
        await post("/enterprise/v1/kbs", registration)
        await post("/enterprise/v1/kbs", {**registration, **alternate}, 409)
        await verify(owner, "kb.view", True)
        await verify(owner, "kb.view", False, alternate)
        await verify(reader, "kb.retrieve", False)
        await post("/enterprise/v1/management/grant", grant)
        await verify(reader, "kb.retrieve", True)
        await verify(reader, "kb.write", False)
        await verify(reader, "kb.retrieve", False, alternate)
        await post("/enterprise/v1/management/grant", {**grant, "remove": True})
        await verify(reader, "kb.retrieve", False)
        overview = await post("/enterprise/v1/management/overview", admin)
        assert not overview["grants"] and overview["kbs"][0]["owner"] == owner
