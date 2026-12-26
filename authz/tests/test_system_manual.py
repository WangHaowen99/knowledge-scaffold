"""Isolated system manual tests using synthetic organizations and document IDs."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from test_enterprise import ADMIN, CREATE, LIST, ORG, OTHER, SEARCH, USER, VIEWER, api, enterprise_app

DIGEST = "a" * 64


def manual(tenant, suffix):
    return {"tenant_id": tenant, "kb_id": "dap_manual_" + suffix,
            "documents": {"dap_chapter_" + suffix: "01-demo.md"}}


@pytest.fixture
def enabled(enterprise_app):
    enterprise_app.state.manual_enabled = True
    return enterprise_app


async def test_reader_projection_for_initial_and_future_members(api, enabled):
    post, db, fga = api
    await post("session", USER)
    first = manual(ORG["tenant_id"], "first")
    body = {"digest": DIGEST, "previous": None, "items": [first]}
    await post("manual/publish", body, 403, admin=True)
    await post("manual/publish", body)
    assert not await db.fetchval("SELECT 1 FROM enterprise_kbs")
    assert not await db.fetchval("SELECT 1 FROM knowledge_assignments")
    relations = {"assignee", "p_meta", "p_retrieve", "p_view", "p_export"}
    assert {k["relation"] for k in fga.calls[-1][1]["writes"]["tuple_keys"]} == relations
    new_member = {**ORG, "user_id": VIEWER["user_id"]}
    for member in [USER, new_member]:
        result = await post("session", member)
        assert result["manual_id"] == first["kb_id"]
        assert {k["relation"] for k in fga.calls[-1][1]["writes"]["tuple_keys"]} == relations
        assert member["user_id"] in str(fga.calls[-1][1]["writes"])
        target = {**member, "kb_id": first["kb_id"]}
        check = await post("documents/check", {**target, "doc_ids": ["dap_chapter_first", "dap_other"]})
        assert check == {"read": ["dap_chapter_first"], "download": ["dap_chapter_first"], "restricted": True}
        await post("documents/sync", {**target, "items": [{"doc_id": "dap_chapter_first", "name": "01-demo.md"}]})
        await post("documents/sync", {**target, "items": [{"doc_id": "dap_unknown", "name": "02.md"}]}, 403)
        await post("documents/sync", {**target, "items": [], "remove_ids": ["dap_chapter_first"]}, 403)
        await post("kbs/remove", {**target, "backend_id": "dap"}, 403)
    await post("kbs", {**CREATE, "kb_id": first["kb_id"]}, 409)
    await post("management/grant", {**VIEWER, "kb_id": first["kb_id"]}, 403)
    await post("management/member", {**ADMIN, "user_id": new_member["user_id"], "action": "remove"})
    assert new_member["user_id"] in str(fga.calls[-1][1]["deletes"])
    await post("session", new_member, 403)


async def test_organization_isolation_publication_and_rollback(api, enabled):
    post, db, fga = api
    await post("session", USER)
    service = enabled.state.service
    service.membership = SimpleNamespace(organizations=AsyncMock(return_value={OTHER["tenant_id"]}))
    inventory = await post("manual/inventory", {"digest": DIGEST, "refresh": True})
    service.membership = None
    assert len(inventory["items"]) == 2
    a, b = manual(ORG["tenant_id"], "a"), manual(OTHER["tenant_id"], "b")
    publication = {"digest": DIGEST, "previous": None, "items": [a, b]}
    await post("manual/publish", {**publication, "items": [a]}, 409)
    await post("manual/publish", {**publication, "items": [a, {**b, "kb_id": a["kb_id"]}]}, 409)
    assert not await db.fetchval("SELECT 1 FROM enterprise_manuals")
    await post("manual/publish", publication)
    await post("session", {**USER, **OTHER})
    fga.objects = ["kb:org_a|dap_manual_a", "kb:org_b|dap_manual_b"]
    assert (await post(LIST, SEARCH))["results"] == [{"type": "kb", "id": a["kb_id"]}]
    assert (await post(LIST, {**SEARCH, "context": OTHER}))["results"] == [{"type": "kb", "id": b["kb_id"]}]
    await post("documents/check", {**USER, "kb_id": b["kb_id"], "doc_ids": ["dap_chapter_b"]}, 403)
    await post("manual/publish", publication, 409)
    nxt = {"digest": "b" * 64, "previous": DIGEST,
           "items": [manual(ORG["tenant_id"], "a2"), manual(OTHER["tenant_id"], "b2")]}
    await post("manual/publish", nxt)
    assert (await post("session", USER))["manual_id"] == "dap_manual_a2"
    assert (await post(LIST, SEARCH))["results"] == []
    await post("manual/publish", {**publication, "previous": nxt["digest"]})
    assert (await post("session", USER))["manual_id"] == a["kb_id"]


async def test_existing_private_library_cannot_be_adopted(api, enabled):
    post, db, _ = api
    await post("session", USER)
    await post("kbs", CREATE)
    entry = {**manual(ORG["tenant_id"], "test"), "kb_id": CREATE["kb_id"]}
    await post("manual/publish", {"digest": DIGEST, "previous": None, "items": [entry]}, 409)
    assert not await db.fetchval("SELECT 1 FROM enterprise_manuals")
    assert await db.fetchval("SELECT count(*) FROM enterprise_kbs") == 1


async def test_extend_only_adds_known_organizations_to_the_live_release(api, enabled):
    post, db, fga = api
    await post("session", USER)
    first = manual(ORG["tenant_id"], "first")
    await post("manual/publish", {"digest": DIGEST, "previous": None, "items": [first]})
    second = manual(OTHER["tenant_id"], "second")
    extension = {"digest": DIGEST, "previous": DIGEST, "items": [second]}
    await post("manual/publish", extension, 409)
    member = {**USER, **OTHER}
    await post("session", member)
    await post("session", {**USER, "tenant_id": "org_c", "group_id": "org_c"})
    await post("manual/publish", {**extension, "digest": "b" * 64}, 409)
    await post("manual/publish", {**extension, "previous": "b" * 64, "digest": "b" * 64}, 409)
    changed = {**second, "documents": {"dap_chapter_second": "02-other.md"}}
    await post("manual/publish", {**extension, "items": [changed]}, 409)
    await post("manual/publish", extension)
    assert first["kb_id"] not in str(fga.calls[-1])
    assert second["kb_id"] in str(fga.calls[-1])
    await post("manual/publish", extension)
    await post("manual/publish", {**extension, "items": [manual(OTHER["tenant_id"], "other")]}, 409)
    assert (await post("session", USER))["manual_id"] == first["kb_id"]
    assert (await post("session", member))["manual_id"] == second["kb_id"]
    assert await db.fetchval("SELECT count(*) FROM enterprise_manuals WHERE active") == 2


@pytest.mark.parametrize("invalid", ["01-demo.md", "02-demo.csv"])
async def test_manual_only_accepts_distinct_markdown_chapters(api, enabled, invalid):
    post, _, _ = api
    await post("session", USER)
    entry = manual(ORG["tenant_id"], "guide")
    body = {"digest": DIGEST, "previous": None, "items": [entry]}
    documents = entry["documents"]
    documents["dap_second"] = invalid
    await post("manual/publish", body, 422)
    documents["dap_second"] = "02-demo.md"
    for index in range(3, 7):
        documents[f"dap_chapter_{index}"] = f"{index:02}-demo.md"
    await post("manual/publish", body)
    member = {**ORG, "user_id": VIEWER["user_id"]}
    assert (await post("session", member))["manual_id"] == entry["kb_id"]
    target = {**member, "kb_id": entry["kb_id"]}
    docs = list(documents)
    assert await post("documents/check", {**target, "doc_ids": docs}) == {
        "read": docs, "download": docs, "restricted": False,
    }
    await post("documents/sync", {**target, "items": [], "remove_ids": docs}, 403)
