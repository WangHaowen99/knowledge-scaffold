"""Resolve per-source assignments and explain only library-level access."""

from fastapi import HTTPException

from .enterprise import audit, require_member
from .enterprise_documents import managed_library
from .enterprise_groups import groups, spaces
from .enterprise_schemas import MANAGED_BACKENDS, Management
from .knowledge_data import assignments, audit_reduction, policies, roles, save_assignment
from .knowledge_policy import effective, retained
from .knowledge_schemas import ACTIONS, Assignment, Effective, ShareOptions, ordered


async def library(conn, body, actor=None):
    kb = await managed_library(conn, body)
    if isinstance(body, Management):
        actor.check_space(kb["space_id"])
    else:
        await require_member(conn, body.tenant_id, body.user_id)
        if kb["owner"] != body.user_id:
            raise HTTPException(403, "只有当前库所有者可以共享")
    return kb


async def targets(conn, body, actor):
    kb = await library(conn, body, actor)
    if body.remove or body.subject_type == "all":
        return set()
    if body.subject_type == "user":
        if body.subject_id == kb["owner"]:
            raise HTTPException(409, "所有者已拥有本库全部权限")
        await require_member(conn, body.tenant_id, body.subject_id)
        return {body.subject_id}
    graph = {g["group_id"]: g for g in await groups(conn, body.tenant_id)}
    if body.subject_id not in graph:
        raise HTTPException(403, "请选择本组织的授权组")
    users, visited, pending = set(), set(), {body.subject_id}
    while pending:
        group = pending.pop()
        visited.add(group)
        users.update(graph[group]["user_ids"])
        pending.update(set(graph[group]["group_ids"]) - visited)
    return users


async def change(conn, caller, body, actor):
    kb = await library(conn, body, actor)
    source = "admin" if isinstance(body, Management) else "owner"
    tenant, space = body.tenant_id, kb["space_id"]
    grants = await assignments(conn, tenant, kb_id=body.kb_id, owner_only=source == "owner")
    key = (source, body.subject_type, body.subject_id)
    previous = next((g for g in grants if (g.source, g.subject_type, g.subject_id) == key), None)
    if body.remove:
        missing_or_changed_role = not previous or (body.role_id and previous.role_id != body.role_id)
        if missing_or_changed_role or (body.version and previous.version != body.version):
            raise HTTPException(409, "授权记录已变化，请刷新后重试")
        item = previous
    else:
        role = (await roles(conn, tenant, counts=False)).get(body.role_id)
        if not role or not role.enabled or role.version != body.version:
            raise HTTPException(409, "角色已变更或停用，请重新选择")
        item = Assignment(source=source, kb_id=body.kb_id, subject_type=body.subject_type,
                          subject_id=body.subject_id, role_id=role.role_id, role_name=role.name,
                          version=role.version, actions=role.actions,
                          actor_id=body.actor_id if source == "admin" else body.user_id)
        if source == "owner":
            limits = effective(await policies(conn, tenant, [space]), space)
            if retained(limits, item) != item.actions:
                raise HTTPException(409, "共享对象、角色或操作超出组织或空间允许范围，请重新选择")
    await save_assignment(conn, tenant, item, [] if body.remove else item.actions)
    target = "组织全员" if item.subject_type == "all" else item.subject_id
    if item.subject_type == "group":
        target = await conn.fetchval("SELECT name FROM enterprise_groups WHERE tenant_id=$1 AND group_id=$2",
                                     tenant, target) or target
    verb = "撤销" if body.remove else "更改" if previous else "分配"
    await audit(conn, caller, body, "management.assignment" if source == "admin" else "owner.share", space_id=space,
                extra={"source": source, "before": previous.model_dump() if previous else None,
                       "after": None if body.remove else item.model_dump(),
                       "summary": f"{verb} · {target} · {item.role_name} v{item.version}"})


async def revoke_share(conn, caller, body, actor):
    kb = await library(conn, body, actor)
    shares = await assignments(conn, body.tenant_id, kb_id=body.kb_id, owner_only=True)
    item = next((g for g in shares if g.subject_type == body.subject_type and g.subject_id == body.subject_id), None)
    different_share = not item or item.actor_id != body.shared_by or item.role_id != body.role_id
    if different_share or item.version != body.version or item.actions != body.actions:
        raise HTTPException(409, "共享记录已变化，请刷新后重试")
    await save_assignment(conn, body.tenant_id, item, [])
    await audit_reduction(conn, caller, body, kb["space_id"], item, item.actions,
                          f"共享人 {item.actor_id}", operation="management.revoke-share")


async def share_options(conn, body):
    tenant = body.tenant_id
    kb = await library(conn, body)
    space = kb["space_id"]
    rule = effective(await policies(conn, tenant, [space]), space)
    recipients = rule.subjects if rule.enabled else []
    members = []
    teams = []
    if "user" in recipients:
        members = await conn.fetch(
            """SELECT user_id FROM enterprise_active_members WHERE tenant_id=$1 AND user_id<>$2
               ORDER BY user_id""", tenant, body.user_id)
    if "group" in recipients:
        teams = await conn.fetch("SELECT group_id, name FROM enterprise_groups WHERE tenant_id=$1 ORDER BY name",
                                 tenant)
    entries = await assignments(conn, tenant, kb_id=body.kb_id, owner_only=True)
    catalog = await roles(conn, tenant, counts=False)
    return ShareOptions(users=[dict(m) for m in members], groups=[dict(g) for g in teams], policy=rule,
                        roles=[r for r in catalog.values() if r.enabled], assignments=entries)


def membership_paths(graph, subject_type, subject_id, user):
    if subject_type == "all":
        return [["组织全员", user]]
    if subject_type == "user":
        return [[user]] if subject_id == user else []
    # One path per group is enough to show a direct cause without expanding diamond graphs exponentially.
    paths, pending, seen = [], [(subject_id, [])], set()
    while pending:
        key, chain = pending.pop()
        if key in seen or key not in graph:
            continue
        seen.add(key)
        group = graph[key]
        path = [*chain, group["name"]]
        if user in group["user_ids"]:
            paths.append([*path, user])
        pending.extend((child, path) for child in group["group_ids"])
    return paths


async def lookup(conn, body, actor, *, enabled_backends=MANAGED_BACKENDS):
    kb = await library(conn, body, actor)
    tenant, user = body.tenant_id, body.user_id
    await require_member(conn, tenant, user)
    graph = {g["group_id"]: g for g in await groups(conn, tenant)}
    sources, creation = [], []
    owner = kb["owner"] == user
    if owner:
        sources.append(dict(source="ownership", role_name="知识库所有者", version=1, actions=list(ACTIONS),
                            paths=[[user]]))
    for grant in await assignments(conn, tenant, kb_id=body.kb_id):
        paths = membership_paths(graph, grant.subject_type, grant.subject_id, user)
        if paths:
            sources.append(dict(source=grant.source, role_name=grant.role_name, actions=grant.actions,
                                version=grant.version, paths=paths))
    for space in await spaces(conn, tenant, actor.spaces):
        if space["backend_id"] not in MANAGED_BACKENDS or space["backend_id"] not in enabled_backends:
            continue
        paths = []
        if space["create_all"]:
            paths = [["组织全员", user]]
        else:
            if user in space["create_users"]:
                paths.append([user])
            for group_id in space["create_groups"]:
                paths += membership_paths(graph, "group", group_id, user)
        if paths:
            creation.append(dict(space_id=space["space_id"], name=space["name"],
                                 backend_id=space["backend_id"], paths=paths))
    return Effective(owner=owner, actions=ordered({a for s in sources for a in s["actions"]}),
                     sources=sources, creatable_spaces=creation)
