"""Synthetic Identity directory and enterprise authorization integration."""

import asyncio
import json

import httpx
import pytest

from authz_service.directory import DirectorySync
from authz_service.membership import MembershipUnavailable, MembershipVerifier
from test_enterprise import ADMIN, GROUP, GUEST, ORG, OTHER, OVERVIEW, SPACE, USER, api, enterprise_app, setup_library
from test_knowledge_roles import LIMIT, SHARE, apply_policy


def page(*members, offset=0, total=None):
    return {
        "members": [{"group_id": m["group_id"], "user_id": m["user_id"]} for m in members],
        "offset": offset, "total": len(members) if total is None else total, "scanned": len(members),
    }


@pytest.fixture
async def sync(api, enterprise_app):
    pages = []

    def respond(request):
        assert request.headers["Authorization"] == "Bearer synthetic-directory"
        if request.url.path.endswith("/members"):
            return httpx.Response(200, json={"users": []})
        assert request.url.path == "/v1/internal/knowledge/directory"
        payload = pages.pop(0)
        assert json.loads(request.content) == {"offset": payload["offset"]}
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        verifier = MembershipVerifier(client, "https://example.org", "synthetic-directory")
        worker = DirectorySync(enterprise_app.state.service, verifier)
        enterprise_app.state.directory = worker
        yield worker, pages
    assert not pages


async def test_first_sync_enables_selection_before_any_session(api, sync):
    post, db, fga = api
    worker, pages = sync
    other = {**USER, **OTHER}
    pages.extend([page(GUEST, total=2), page(other, offset=1, total=2), page(other, GUEST)])
    await worker.sync()
    view = await post(OVERVIEW, ADMIN)
    assert view["users"] == [{"user_id": GUEST["user_id"]}]
    assert not view["kbs"] and not view["scopes"] and not view["assignments"]
    assert not fga.calls
    await post("management/group", GROUP)
    await post("management/space", {**SPACE, "create_users": [GUEST["user_id"]]})
    await post("management/group", {**GROUP, "user_ids": [USER["user_id"]]}, 403)
    await worker.sync()
    repeat = await post(OVERVIEW, ADMIN)
    assert repeat["groups"][0]["user_ids"] == repeat["spaces"][0]["create_users"] == [GUEST["user_id"]]
    assert await db.fetchval("SELECT count(*) FROM enterprise_members") == 2
    assert await db.fetchval("SELECT count(*) FROM audit_log WHERE operation='directory.sync'") == 2


@pytest.mark.parametrize("backends, expected", [
    (("weknora",), {"wk_default"}),
    (("dap", "weknora", "ojw"), {"dap_default", "wk_default"}),
    (("ojw",), set()),
])
async def test_new_organization_only_creates_enabled_managed_spaces(api, sync, backends, expected):
    _, db, _ = api
    worker, pages = sync
    worker.service.enabled_backends = backends
    pages.append(page(GUEST))
    await worker.sync()
    rows = await db.fetch("SELECT space_id FROM enterprise_spaces WHERE tenant_id=$1", ORG["tenant_id"])
    assert {row["space_id"] for row in rows} == expected


@pytest.mark.parametrize("action", ["remove", "disable"])
async def test_directory_never_overrides_local_removal(api, sync, action):
    post, _, _ = api
    worker, pages = sync
    pages.extend([page(GUEST), page(), page(GUEST)])
    await worker.sync()
    await post("management/member", {**ADMIN, "user_id": GUEST["user_id"], "action": action})
    await worker.sync()
    await worker.sync()
    assert not (await post(OVERVIEW, ADMIN))["users"]
    await post("session", GUEST, 403)


async def test_all_members_projection_follows_directory_and_session_fallback(api, sync):
    post, _, fga = api
    worker, pages = sync
    await setup_library(post)
    await apply_policy(post, LIMIT)
    await post("shares/change", {**SHARE, "subject_type": "all", "subject_id": "all"})
    member = {**ORG, "user_id": "employee_0003"}
    pages.extend([page(USER, GUEST, member), page(USER, GUEST)])
    await worker.sync()
    assert member["user_id"] in str(fga.calls[-1][1]["writes"])
    await worker.sync()
    assert member["user_id"] in str(fga.calls[-1][1]["deletes"])
    await post("spaces", member, 403)
    await post("session", member)
    assert member["user_id"] in str(fga.calls[-1][1]["writes"])


async def test_partial_scan_cannot_replace_members(api, sync):
    post, _, _ = api
    worker, pages = sync
    await post("session", USER)
    pages.extend([page(GUEST, total=2), page(offset=1, total=2)])
    with pytest.raises(MembershipUnavailable):
        await worker.sync()
    assert (await post(OVERVIEW, ADMIN))["users"] == [{"user_id": USER["user_id"]}]


async def test_notification_only_triggers_authoritative_refresh(api, sync, enterprise_app):
    post, db, _ = api
    worker, pages = sync
    pages.extend([page(), page(GUEST)])
    task = asyncio.create_task(worker.run(300))
    try:
        async with asyncio.timeout(2):
            while len(pages) > 1:
                await asyncio.sleep(0.01)
            await post("directory/refresh", {}, 403, admin=True)
            assert not worker.requested.is_set()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=enterprise_app),
                                         base_url="https://example.org") as client:
                result = await client.post("/enterprise/v1/directory/refresh", json=page(USER),
                                           headers={"Authorization": "Bearer synthetic-directory"})
                assert result.status_code == 202
            while not await db.fetchval("SELECT 1 FROM enterprise_active_members"):
                await asyncio.sleep(0.01)
            assert (await post(OVERVIEW, ADMIN))["users"] == [{"user_id": GUEST["user_id"]}]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
