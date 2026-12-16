"""Library-level knowledge roles, delegated administration and owner sharing."""

import pytest

from test_enterprise import (
    ADMIN, DETACH, DOCS, GROUP, GUEST, ORG, OTHER, OVERVIEW, PARENT, QUERY, SPACE, SYNC, USER, VIEWER,
    api, enterprise_app, setup_library,
)


KB = {"kb_id": "dap_demo"}
ASSIGN = {**ADMIN, **KB, "subject_type": "user", "subject_id": GUEST["user_id"],
          "role_id": "viewer", "version": 1, "remove": False}
SHARE = {**USER, **KB, "subject_type": "user", "subject_id": GUEST["user_id"],
         "role_id": "reader", "version": 1, "remove": False}
LIMIT = {**ADMIN, "subjects": ["user", "group", "all"], "actions": ["read", "download"], "enabled": True}
LOOK = {**ADMIN, **KB, "user_id": GUEST["user_id"]}
ROLE = {**ADMIN, "name": "Independent", "scope": "tenant", "actions": ["upload"], "enabled": True}
REVOKE = {**ADMIN, **KB, "subject_type": "user", "subject_id": GUEST["user_id"],
          "role_id": "reader", "version": 1, "shared_by": USER["user_id"], "actions": ["read", "download"]}


async def apply_policy(post, body):
    preview = await post("management/policy-preview", body)
    await post("management/policy", {**body, "revision": preview["revision"]})
    return preview["impacts"]


async def create_role(post, admin, actions, scope="tenant"):
    await post("management/role", {**ROLE, **admin, "scope": scope, "actions": actions, "copied_from": "viewer"})
    view = await post(OVERVIEW, admin)
    return next(r for r in view["roles"] if r["name"] == ROLE["name"] and r["scope"] == scope)


async def test_independent_grants_policy_shrink_and_stale_preview(api):
    post, _, _ = api
    await setup_library(post)
    await post("documents/sync", SYNC)
    await post("shares/change", SHARE, 409)
    await post("shares/query", {**GUEST, **KB}, 403)
    await post("shares/change", {**SHARE, **GUEST}, 403)
    await post("shares/change", SHARE, 403, admin=True)
    await post("management/assignment", ASSIGN, 403, admin=False)
    await apply_policy(post, LIMIT)
    tightened = {**LIMIT, "actions": ["read"]}
    stale = await post("management/policy-preview", tightened)
    await post("shares/change", SHARE)
    await post("management/policy", {**tightened, "revision": stale["revision"]}, 409)
    await post("management/assignment", ASSIGN)
    view = await post(OVERVIEW, ADMIN)
    assert [i["source"] for i in view["assignments"]] == ["admin", "owner"]
    options = await post("shares/query", {**USER, **KB})
    assert options["users"] == [{"user_id": GUEST["user_id"]}]
    assert [i["source"] for i in options["assignments"]] == ["owner"]
    assert (await post("documents/check", QUERY))["download"] == DOCS
    assert (await apply_policy(post, tightened))[0]["lost"] == ["download"]
    await post("shares/change", SHARE, 409)
    await apply_policy(post, LIMIT)
    assert not (await post("documents/check", QUERY))["download"]
    await post("shares/change", SHARE)
    await post("management/assignment", {**ASSIGN, "remove": True})
    assert (await post("documents/check", QUERY))["download"] == DOCS
    await post("management/assignment", ASSIGN)
    await post("shares/change", {**SHARE, "remove": True})
    assert (await post("management/lookup", LOOK))["actions"] == ["read"]
    await post("management/assignment", {**ASSIGN, "remove": True})
    assert not (await post("documents/check", QUERY))["read"]
    events = (await post(OVERVIEW, ADMIN))["events"]
    assert any(e["source"] == "owner" and "撤销" in (e["summary"] or "") for e in events)


@pytest.mark.parametrize("scope,kind,subject", [
    ("platform", "user", GUEST["user_id"]), ("tenant", "group", "parent"), ("space", "all", "all"),
])
async def test_revoke_share_in_scope_preserves_independent_access_and_exceptions(api, scope, kind, subject):
    post, _, _ = api
    await setup_library(post)
    await post("documents/sync", SYNC)
    await post("management/document", DETACH)
    await post("management/group", GROUP)
    await post("management/group", PARENT)
    await apply_policy(post, LIMIT)
    admin = ADMIN
    if scope != "platform":
        await post("session", {**ORG, "user_id": "delegate"})
        admin = {**ADMIN, "platform_admin": False, "actor_id": "delegate"}
        await post("management/scope", {**ADMIN, "user_id": "delegate", "role": scope, "remove": False,
                                        "space_id": SPACE["space_id"] if scope == "space" else None})
    target = {"subject_type": kind, "subject_id": subject}
    revoke = {**REVOKE, **admin, **target}
    await post("management/assignment", {**ASSIGN, **target})
    await post("shares/change", {**SHARE, **target})
    assert (await post("documents/check", QUERY))["download"] == DOCS[1:]
    await post("management/revoke-share", revoke)
    assert not (await post("shares/query", {**USER, **KB}))["assignments"]
    assert (await post("documents/check", QUERY)) == {"restricted": True, "read": DOCS[1:], "download": []}
    view = await post(OVERVIEW, admin)
    assert [a["source"] for a in view["assignments"]] == ["admin"]
    event, = [e for e in view["events"] if e["operation"] == "management.revoke-share"]
    assert event["user_id"] == admin["actor_id"] and event["remove"] and event["source"] == "owner"
    assert event["kb_id"] == KB["kb_id"] and USER["user_id"] in event["summary"]
    assert "下载原件" in event["summary"]
    await post("management/revoke-share", revoke, 409)
    await post("shares/change", {**SHARE, **target})
    assert (await post("documents/check", QUERY))["download"] == DOCS[1:]


async def test_revoke_share_checks_current_scope_and_confirmed_owner_snapshot(api):
    post, _, _ = api
    await setup_library(post)
    await apply_policy(post, LIMIT)
    await post("management/assignment", {**ASSIGN, "role_id": "reader"})
    await post("management/revoke-share", REVOKE, 409)
    await post("shares/change", SHARE)
    await post("management/revoke-share", REVOKE, 403, admin=False)
    await post("management/revoke-share", {**REVOKE, "remove": False}, 422)
    await post("management/revoke-share", {**REVOKE, "source": "admin"}, 422)
    limited = {**REVOKE, "actor_id": GUEST["user_id"], "platform_admin": False}
    await post("management/revoke-share", limited, 403)
    await post("management/space", {**SPACE, "space_id": "second", "name": "Second"})
    await post("management/scope", {**ADMIN, "user_id": GUEST["user_id"], "role": "space",
                                    "space_id": "second", "remove": False})
    await post("management/revoke-share", limited, 403)
    await post("management/revoke-share", {**limited, "tenant_id": "org_b"}, 403)
    for mismatch in ({"shared_by": "someone"}, {"role_id": "viewer"}, {"version": 2}):
        await post("management/revoke-share", {**REVOKE, **mismatch}, 409)
    await apply_policy(post, {**LIMIT, "actions": ["read"]})
    await post("management/revoke-share", REVOKE, 409)
    assert (await post("shares/query", {**USER, **KB}))["assignments"][0]["actions"] == ["read"]
    await post("management/revoke-share", {**REVOKE, "actions": ["read"]})
    assert (await post("management/lookup", LOOK))["actions"] == ["read", "download"]


async def test_scope_audit_retains_policy_reductions_under_heavy_access(api):
    post, db, _ = api
    await setup_library(post)
    await post("management/scope", {**ADMIN, "user_id": GUEST["user_id"], "role": "space",
                                    "space_id": "dap_default", "remove": False})
    await apply_policy(post, LIMIT)
    await post("shares/change", SHARE)
    await apply_policy(post, {**LIMIT, "actions": ["read"]})
    await db.executemany(
        """INSERT INTO access_log(tenant_id,subject_id,action,decision,endpoint,resource_type,resource_id)
           VALUES($1,$2,'kb.view',true,'evaluation','kb',$3)""",
        [(ORG["tenant_id"], GUEST["user_id"], KB["kb_id"])] * 120,
    )
    db.db.commit()
    scoped = {**ADMIN, "platform_admin": False, "actor_id": GUEST["user_id"]}
    events = (await post(OVERVIEW, scoped))["events"]
    assert sum(e["operation"].startswith("access.") for e in events) == 100
    assert all(e["operation"] != "management.policy" for e in events)
    reduction, = [e for e in events if e["operation"] == "management.reduction"]
    assert reduction["kb_id"] == KB["kb_id"] and reduction["source"] == "owner"
    assert "组织收紧共享" in reduction["summary"] and "下载原件" in reduction["summary"]


async def test_platform_template_retirement_is_audited_in_each_affected_organization(api):
    post, _, _ = api
    await setup_library(post)
    library = {**USER, **OTHER, "backend_id": "dap", "kb_id": "dap_other", "name": "South"}
    await post("session", {**USER, **OTHER})
    await post("session", {**GUEST, **OTHER})
    await post("kbs", library)
    await post("management/grant", VIEWER)
    await post("management/assignment", {**ASSIGN, "tenant_id": "org_b", "kb_id": "dap_other"})
    await post("management/role", {**ADMIN, "name": "阅览者", "scope": "platform", "actions": ["read"],
                                   "role_id": "viewer", "version": 1, "enabled": False})
    for tenant, kb in [("org_a", "dap_demo"), ("org_b", "dap_other")]:
        view = await post(OVERVIEW, {**ADMIN, "tenant_id": tenant})
        assert not view["assignments"]
        reduction, = [e for e in view["events"] if e["operation"] == "management.reduction"]
        assert reduction["kb_id"] == kb and "角色停用" in reduction["summary"]


async def test_role_identity_version_pinning_and_retirement(api):
    post, _, _ = api
    await setup_library(post)
    await post("session", {**USER, **OTHER})
    other = {**ADMIN, "tenant_id": "org_b"}
    one = await create_role(post, ADMIN, ["upload"])
    two = await create_role(post, other, ["read"])
    assert one["role_id"] != two["role_id"]
    await post("management/assignment", {**ASSIGN, "role_id": two["role_id"]}, 409)
    await post("management/assignment", {**ASSIGN, "role_id": one["role_id"]})
    new = {**ROLE, "role_id": one["role_id"], "version": 1, "actions": ["read", "update"]}
    await post("management/role", new)
    await post("management/role", new, 409)
    result = await post("management/lookup", LOOK)
    assert result["actions"] == ["upload"] and result["sources"][0]["version"] == 1
    await post("management/assignment", {**ASSIGN, "role_id": one["role_id"]}, 409)
    await post("management/assignment", {**ASSIGN, "role_id": one["role_id"], "version": 2})
    assert (await post("management/lookup", LOOK))["actions"] == ["read", "update"]
    await post("management/role", {**new, "enabled": False, "version": 2})
    await post("management/role", {**new, "version": 3})
    assert not (await post("management/lookup", LOOK))["actions"]
    assert two in (await post(OVERVIEW, other))["roles"]


@pytest.mark.parametrize("action", ["download", "update", "delete"])
async def test_required_read(api, action):
    post, _, _ = api
    await post("management/role", {**ROLE, "actions": [action]}, 422)
    await post("management/policy-preview", {**LIMIT, "actions": [action]}, 422)


async def test_space_limits_nested_groups_and_legacy_grants(api):
    post, _, _ = api
    await setup_library(post)
    await post("management/grant", VIEWER)
    await post("management/group", GROUP)
    await post("management/group", PARENT)
    await post("management/space", {**SPACE, "create_groups": ["parent"]})
    await apply_policy(post, LIMIT)
    restricted = {**LIMIT, "space_id": "dap_default", "role_ids": ["viewer"]}
    await apply_policy(post, restricted)
    await post("shares/change", SHARE, 409)
    group = {**SHARE, "subject_type": "group", "subject_id": "parent", "role_id": "viewer"}
    await post("shares/change", group)
    explanation = await post("management/lookup", LOOK)
    assert len(explanation["sources"]) == 2
    chain = [[PARENT["name"], GROUP["name"], GUEST["user_id"]]]
    assert explanation["creatable_spaces"][0]["paths"] == chain
    assert next(s for s in explanation["sources"] if s["source"] == "owner")["paths"] == chain
    await post("management/assignment", {**ASSIGN, "remove": True})
    await post("management/group", {**GROUP, "user_ids": []})
    assert not (await post("management/lookup", LOOK))["actions"]
    assert not (await post("management/lookup", LOOK))["creatable_spaces"]
    await post("management/group", GROUP)
    assert (await post("management/lookup", LOOK))["actions"] == ["read"]
    await post("management/group", {**PARENT, "remove": True})
    assert not (await post(OVERVIEW, ADMIN))["assignments"]


async def test_admin_is_bound_to_current_organization_and_space(api):
    post, _, _ = api
    await setup_library(post)
    await post("session", {**GUEST, **OTHER})
    tenant_admin = {**ADMIN, "user_id": GUEST["user_id"], "role": "tenant", "remove": False}
    await post("management/scope", tenant_admin)
    await post("management/scope", {**tenant_admin, "role": "space", "space_id": "dap_default", "tenant_id": "org_b"})
    actor = {"actor_id": GUEST["user_id"], "platform_admin": False, "tenant_id": "org_a"}
    limited = {**actor, "tenant_id": "org_b"}
    assert (await post(OVERVIEW, actor))["scope"] == "tenant"
    assert (await post(OVERVIEW, limited))["scope"] == "space"
    await post("management/role", {**ROLE, **actor, "scope": "platform"}, 403)
    await post("management/role", {**ROLE, **limited}, 403)
    await post("management/role", {**ROLE, **actor})
    await post("management/assignment", {**ASSIGN, **limited}, 403)
    await post("management/lookup", {**LOOK, **limited}, 403)
    await post("management/policy-preview", {**LIMIT, **limited}, 403)
    await post("management/scope", {**tenant_admin, **actor}, 403)
    await post("management/scope", {**tenant_admin, **limited}, 403)
    await apply_policy(post, {**LIMIT, "tenant_id": "org_b", "subjects": ["user"], "role_ids": ["viewer"]})
    for extra in ({"subjects": ["all"]}, {"actions": ["upload"]}, {"role_ids": None}):
        await post("management/policy-preview", {**LIMIT, **limited, "space_id": "dap_default",
                   "subjects": ["user"], "role_ids": ["viewer"], **extra}, 409)
    await post("management/group", {**GROUP, **limited}, 403)
    assert not (await post("management/lookup", LOOK))["actions"]
