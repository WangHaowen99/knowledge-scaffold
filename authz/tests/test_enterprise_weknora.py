"""Synthetic enterprise backend selection, isolation, sharing and document decisions."""

import pytest

from authz_service.config import Settings
from authz_service.enterprise_store import EnterprisePDP
from authz_service.management import ManagementService
from test_enterprise import (
    ADMIN, CHECK, CREATE, DENIED, GROUP, GUEST, LIST, OTHER, OVERVIEW, SEARCH, SINGLE, SPACE, USER, VIEWER,
    api as api, enterprise_app as enterprise_app,
)
from test_knowledge_roles import ASSIGN, LIMIT, LOOK, REVOKE, SHARE, apply_policy, create_role

WK = {"backend_id": "weknora"}
KB = {"kb_id": "wk_a"}
REF = {**USER, **WK, **KB}
REGISTER = {**REF, "name": "Demo"}
DEFAULT = {**WK, "space_id": "wk_default", "name": "WeKnora 默认空间"}
CUSTOM = {**SPACE, **WK, "space_id": "second", "create_all": True}
DOCS = ["wk_1", "wk_2"]
SYNC = {**USER, **KB, "items": [{"doc_id": d, "name": d} for d in DOCS]}
QUERY = {**GUEST, **KB, "doc_ids": DOCS}


def configure(app, backends=("weknora", "dap", "ojw")):
    store = app.state.service.store
    app.state.service = ManagementService(store, enabled_backends=backends)
    app.state.pdp = EnterprisePDP(store, store.engine, store.roles, enabled_backends=backends)


def test_enabled_backends(monkeypatch):
    monkeypatch.delenv("AUTHZ_ENABLED_BACKENDS", raising=False)
    settings = Settings(database_url="<redacted>", enterprise=False)
    assert settings.parsed_enabled_backends() == ("dap", "ojw")
    monkeypatch.setenv("AUTHZ_ENABLED_BACKENDS", " weknora, dap, ojw, weknora ")
    settings = Settings(database_url="<redacted>", enterprise=False)
    assert settings.parsed_enabled_backends() == ("weknora", "dap", "ojw")
    for value in ("", "  ", ",", "dap,,ojw", "wk", "dap,unknown"):
        with pytest.raises(ValueError, match="AUTHZ_ENABLED_BACKENDS"):
            Settings(database_url="<redacted>", enterprise=False, enabled_backends=value).parsed_enabled_backends()


@pytest.mark.parametrize("trigger", ["session", OVERVIEW])
async def test_incremental_defaults_and_disabled_backend(api, enterprise_app, trigger):
    post, db, fga = api
    await post("session", USER)
    await post("management/space", SPACE)
    assert (await post(OVERVIEW, ADMIN))["enabled_backends"] == ["dap", "ojw"]
    assert not await db.fetchval("SELECT 1 FROM enterprise_spaces WHERE backend_id='weknora'")
    await post("kbs", REGISTER, 403)
    await post("management/space", CUSTOM, 403)
    await post("management/space", {**SPACE, "space_id": "wk_default"}, 403)
    assert await post("spaces", {**USER, **WK}) == {"items": []}
    configure(enterprise_app)
    await post(OVERVIEW, {**ADMIN, "platform_admin": False}, 403)
    assert not await db.fetchval("SELECT 1 FROM enterprise_spaces WHERE backend_id='weknora'")
    await post(trigger, USER if trigger == "session" else ADMIN)
    assert await post("spaces", USER) == {"items": [DEFAULT]}
    await post("kbs", REGISTER)
    await post("documents/sync", SYNC)
    await post("management/space", {**SPACE, **WK, "space_id": "wk_default", "name": "Edited"})
    await post("session", USER)
    view = await post(OVERVIEW, ADMIN)
    assert view["enabled_backends"] == ["weknora", "dap", "ojw"]
    assert [(s["name"], s["create_all"]) for s in view["spaces"]] == [("Main", False), ("Edited", False)]
    configure(enterprise_app, ("dap", "ojw"))
    view = await post(OVERVIEW, ADMIN)
    assert [s["space_id"] for s in view["spaces"]] == ["dap_default"]
    assert not view["kbs"] and not view["documents"]
    await post("kbs", REGISTER, 403)
    await post("documents/check", {**QUERY, **USER}, 403)
    fga.allow = True
    fga.objects = ["kb:org_a|wk_a"]
    assert not (await post(SINGLE, {**CHECK, "resource": {"type": "kb", "id": "wk_a"}}))["decision"]
    assert not (await post(LIST, SEARCH))["results"]
    configure(enterprise_app, ("weknora",))
    assert (await post(OVERVIEW, ADMIN))["kbs"][0]["kb_id"] == "wk_a"
    assert not (await post("spaces", USER))["items"]
    await post("kbs", {**REGISTER, "kb_id": "wk_b"}, 403)


async def test_backend_prefix_lifecycle_and_scope(api, enterprise_app):
    post, _, fga = api
    configure(enterprise_app)
    for member in (USER, GUEST, {**OTHER, "user_id": USER["user_id"]}):
        await post("session", member)
    assert (await post("spaces", {**USER, **WK}))["items"] == [DEFAULT]
    assert (await post("spaces", {**USER, "backend_id": "dap"}))["items"][0]["backend_id"] == "dap"
    await post("spaces", {**USER, "backend_id": "ojw"}, 422)
    for invalid in ("weknora_1", "wk_", "dap_1", "ojw_demo"):
        error = await post("kbs", {**REGISTER, "kb_id": invalid}, 422)
        assert all(set(detail) == {"loc", "msg", "type"} for detail in error["detail"])
    await post("kbs", {**REGISTER, "space_id": "dap_default"}, 403)
    await post("kbs", {**CREATE, "space_id": "wk_default"}, 403)
    await post("kbs", CREATE)
    await post("kbs", REGISTER)
    lookup = await post("management/lookup", {**LOOK, **KB})
    assert {s["backend_id"] for s in lookup["creatable_spaces"]} == {"dap", "weknora"}
    assert "p_write" in {t["relation"] for t in fga.calls[-1][1]["writes"]["tuple_keys"]}
    await post("kbs", {**REGISTER, **OTHER}, 409)
    fga.allow = True
    check = {**CHECK, "resource": {"type": "kb", "id": "wk_a"}}
    assert (await post(SINGLE, check))["decision"]
    assert not (await post(SINGLE, {**check, "context": OTHER}))["decision"]
    await post("documents/sync", {**SYNC, **OTHER}, 403)
    for invalid in ("wk_", "dap_one", "weknora_1"):
        await post("documents/sync", {**SYNC, "items": [{"doc_id": invalid, "name": "Demo"}]}, 422)
        await post("documents/check", {**QUERY, "doc_ids": [invalid]}, 422)
    await post("documents/sync", {**SYNC, "remove_ids": ["dap_a"]}, 422)
    await post("documents/sync", {**SYNC, "kb_id": "dap_demo"}, 422)
    await post("documents/sync", SYNC)
    rename = {**USER, **KB, "name": "Updated"}
    await post("kbs/rename", {**rename, **GUEST}, 403)
    await post("kbs/rename", rename)
    assert (await post(OVERVIEW, ADMIN))["kbs"][-1]["name"] == "Updated"
    await post("management/space", CUSTOM)
    await post("management/space", {**CUSTOM, "backend_id": "dap"}, 409)
    await post("management/space", {**CUSTOM, "space_id": "ojw_default"}, 403)
    await post("kbs", {**REGISTER, "kb_id": "wk_b"}, 409)
    await post("kbs", {**REGISTER, "kb_id": "wk_b", "space_id": "second"})
    await post("kbs/remove", {**REF, **GUEST}, 403)
    await post("kbs/remove", REF)
    await post("kbs", {**REGISTER, "space_id": "wk_default"}, 409)
    view = await post(OVERVIEW, ADMIN)
    assert not view["documents"]
    assert {k["kb_id"] for k in view["kbs"]} == {"wk_b", "dap_demo"}
    ops = set()
    for event in view["events"]:
        if event["kb_id"] == "wk_a" and event["result"] == "success":
            ops.add(event["operation"])
    assert {"kb.register", "kb.rename", "kb.remove"} <= ops


async def test_managed_roles_groups_shares_and_documents(api, enterprise_app):
    post, db, _ = api
    configure(enterprise_app, ("weknora",))
    await post("session", USER)
    await post("session", GUEST)
    assert await db.fetchval("SELECT count(*) FROM enterprise_spaces") == 1
    await post("management/space", {**CUSTOM, "space_id": "dap_default"}, 403)
    await post("kbs", CREATE, 403)
    await post("management/group", GROUP)
    await post("management/space", {**CUSTOM, "create_all": False, "create_groups": ["team"],
                                    "create_users": [USER["user_id"]]})
    assert [s["space_id"] for s in (await post("spaces", GUEST))["items"]] == ["wk_default", "second"]
    await post("kbs", {**REGISTER, "space_id": "second"})
    await post("documents/sync", SYNC)
    limited = {**ADMIN, "actor_id": GUEST["user_id"], "platform_admin": False}
    await post("management/scope", {**ADMIN, "role": "space", "space_id": "second",
                                    "user_id": GUEST["user_id"], "remove": False})
    await post("management/space", {**SPACE, **DEFAULT, **limited}, 403)
    await post("management/document", {**limited, **KB, "doc_id": DOCS[0], "inherit": False})
    role = await create_role(post, ADMIN, ["read", "update"])
    assign = {**ASSIGN, **limited, **KB, "subject_type": "group", "subject_id": "team", "role_id": role["role_id"]}
    await post("management/assignment", assign)
    await post("shares/change", {**SHARE, **KB}, 409)
    await apply_policy(post, LIMIT)
    policy = {**LIMIT, **limited, "space_id": "second", "subjects": ["user"]}
    await apply_policy(post, policy)
    await post("shares/change", {**SHARE, **KB, "subject_type": "group", "subject_id": "team"}, 409)
    await post("shares/change", {**SHARE, **KB})
    assert (await post("shares/query", {**USER, **KB}))["assignments"][0]["source"] == "owner"
    look = {**LOOK, **limited, **KB}
    effective = await post("management/lookup", look)
    assert effective["actions"] == ["read", "download", "update"]
    assert effective["creatable_spaces"] == [
        {**WK, "space_id": "second", "name": "Main", "paths": [["Team", GUEST["user_id"]]]},
    ]
    assert (await post("documents/mutable", {**QUERY, "action": "update"}))["allowed"] == DOCS[1:]
    assert await post("documents/check", QUERY) == {"restricted": True, "read": DOCS[1:], "download": DOCS[1:]}
    await post("management/revoke-share", {**REVOKE, **KB, **limited})
    assert (await post("management/lookup", look))["actions"] == ["read", "update"]
    await post("management/grant", {**VIEWER, **limited, **KB, "doc_id": DOCS[0]})
    assert await post("documents/check", QUERY) == {**DENIED, "read": DOCS}
    await post("management/assignment", {**assign, "remove": True})
    assert await post("documents/check", QUERY) == {**DENIED, "read": DOCS[:1]}
    await post("documents/sync", {**SYNC, "items": [], "remove_ids": DOCS[:1]})
    assert await post("documents/check", QUERY) == DENIED
    view = await post(OVERVIEW, limited)
    assert [s["space_id"] for s in view["spaces"]] == ["second"]
    ops = set()
    for event in view["events"]:
        if event["space_id"] == "second":
            ops.add(event["operation"])
    assert {"owner.share", "management.revoke-share", "management.assignment", "documents.check"} <= ops
