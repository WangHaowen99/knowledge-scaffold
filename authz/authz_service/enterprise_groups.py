"""Tenant-local group and creation policies. Call under the store lock."""

from fastapi import HTTPException

from .enterprise_schemas import MANAGED_BACKENDS, GroupChange, SpaceChange


async def groups(conn, tenant):
    rows = await conn.fetch(
        "SELECT group_id, name FROM enterprise_groups WHERE tenant_id=$1 ORDER BY group_id", tenant,
    )
    by_id = {r["group_id"]: dict(r, user_ids=[], group_ids=[]) for r in rows}
    for row in await conn.fetch(
        """SELECT group_id, user_id FROM enterprise_group_users JOIN enterprise_active_members
           USING (tenant_id, user_id) WHERE tenant_id=$1 ORDER BY user_id""", tenant,
    ):
        by_id[row["group_id"]]["user_ids"].append(row["user_id"])
    for row in await conn.fetch(
        "SELECT group_id, child_id FROM enterprise_group_children WHERE tenant_id=$1 ORDER BY child_id", tenant,
    ):
        by_id[row["group_id"]]["group_ids"].append(row["child_id"])
    return list(by_id.values())


async def spaces(conn, tenant, allowed):
    rows = await conn.fetch(
        """SELECT space_id, backend_id, name, create_all FROM enterprise_spaces
           WHERE tenant_id=$1 AND (CAST($2 AS text[]) IS NULL OR space_id=ANY($2)) ORDER BY space_id""",
        tenant, allowed,
    )
    by_id = {r["space_id"]: dict(r, create_users=[], create_groups=[]) for r in rows}
    for space in by_id.values():
        space["create_all"] = bool(space["create_all"]) and space["backend_id"] in MANAGED_BACKENDS
    for row in await conn.fetch(
        """SELECT space_id, user_id FROM enterprise_space_users JOIN enterprise_active_members
           USING (tenant_id, user_id)
           WHERE tenant_id=$1 AND (CAST($2 AS text[]) IS NULL OR space_id=ANY($2)) ORDER BY user_id""",
        tenant, allowed,
    ):
        by_id[row["space_id"]]["create_users"].append(row["user_id"])
    for row in await conn.fetch(
        """SELECT space_id, group_id FROM enterprise_space_groups
           WHERE tenant_id=$1 AND (CAST($2 AS text[]) IS NULL OR space_id=ANY($2)) ORDER BY group_id""",
        tenant, allowed,
    ):
        by_id[row["space_id"]]["create_groups"].append(row["group_id"])
    return list(by_id.values())


async def recipients(conn, body):
    """Verify references, resolve children and collect the users receiving new rights."""
    tenant = body.tenant_id
    if getattr(body, "remove", False):
        return set()
    previous_users, previous_groups = set(), set()
    if isinstance(body, GroupChange):
        users, children = set(body.user_ids), set(body.group_ids)
        members = await conn.fetch(
            "SELECT user_id FROM enterprise_group_users WHERE tenant_id=$1 AND group_id=$2",
            tenant, body.group_id,
        )
        previous_users = {r["user_id"] for r in members}
        subgroups = await conn.fetch(
            "SELECT child_id FROM enterprise_group_children WHERE tenant_id=$1 AND group_id=$2",
            tenant, body.group_id,
        )
        previous_groups = {r["child_id"] for r in subgroups}
    elif isinstance(body, SpaceChange):
        users, children = set(body.create_users), set(body.create_groups)
        current = await spaces(conn, tenant, [body.space_id])
        if current and not current[0]["create_all"]:
            previous_users = set(current[0]["create_users"])
            previous_groups = set(current[0]["create_groups"])
    else:
        users = {body.user_id} if body.user_id else set()
        children = {body.group_id} if not body.user_id else set()

    added = users - previous_users or children - previous_groups
    if children:
        tree = {group["group_id"]: group for group in await groups(conn, tenant)}
        pending, seen = children.copy(), set()
        while pending:
            child = pending.pop()
            if isinstance(body, GroupChange) and child == body.group_id:
                raise HTTPException(409, "cyclic group membership")
            if child not in tree:
                raise HTTPException(403, "tenant group required")
            seen.add(child)
            users.update(tree[child]["user_ids"])
            pending.update(set(tree[child]["group_ids"]) - seen)
    if users:
        count = await conn.fetchval(
            """SELECT count(*) FROM enterprise_active_members
               WHERE tenant_id=$1 AND user_id=ANY(CAST($2 AS text[]))""", tenant, sorted(users),
        )
        if count != len(users):
            raise HTTPException(403, "active tenant members required")
    return users if added else set()


async def save_group(conn, body):
    key = (body.tenant_id, body.group_id)
    if body.remove:
        if not await conn.fetchval(
            "DELETE FROM enterprise_groups WHERE tenant_id=$1 AND group_id=$2 RETURNING group_id", *key,
        ):
            raise HTTPException(403, "tenant group required")
        return
    await conn.execute(
        """INSERT INTO enterprise_groups(tenant_id, group_id, name) VALUES($1,$2,$3)
           ON CONFLICT (tenant_id, group_id) DO UPDATE SET name=EXCLUDED.name""", *key, body.name,
    )
    await conn.execute("DELETE FROM enterprise_group_users WHERE tenant_id=$1 AND group_id=$2", *key)
    await conn.execute("DELETE FROM enterprise_group_children WHERE tenant_id=$1 AND group_id=$2", *key)
    await conn.executemany(
        "INSERT INTO enterprise_group_users(tenant_id, group_id, user_id) VALUES($1,$2,$3)",
        [(*key, uid) for uid in set(body.user_ids)],
    )
    await conn.executemany(
        "INSERT INTO enterprise_group_children(tenant_id, group_id, child_id) VALUES($1,$2,$3)",
        [(*key, gid) for gid in set(body.group_ids)],
    )


async def save_space(conn, body):
    key = (body.tenant_id, body.space_id)
    await conn.execute(
        """INSERT INTO enterprise_spaces(tenant_id, space_id, backend_id, name, create_all)
           VALUES($1,$2,$3,$4,$5) ON CONFLICT (tenant_id, space_id)
           DO UPDATE SET name=EXCLUDED.name, create_all=EXCLUDED.create_all""",
        *key, body.backend_id, body.name, body.create_all,
    )
    await conn.execute("DELETE FROM enterprise_space_users WHERE tenant_id=$1 AND space_id=$2", *key)
    await conn.execute("DELETE FROM enterprise_space_groups WHERE tenant_id=$1 AND space_id=$2", *key)
    await conn.executemany(
        "INSERT INTO enterprise_space_users(tenant_id, space_id, user_id) VALUES($1,$2,$3)",
        [(*key, uid) for uid in set(body.create_users)],
    )
    await conn.executemany(
        "INSERT INTO enterprise_space_groups(tenant_id, space_id, group_id) VALUES($1,$2,$3)",
        [(*key, gid) for gid in set(body.create_groups)],
    )
