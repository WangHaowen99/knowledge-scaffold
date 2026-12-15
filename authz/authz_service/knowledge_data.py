"""Versioned library roles and source-specific grants. Called under the enterprise store lock."""

from collections import Counter
from uuid import uuid4

from fastapi import HTTPException

from .enterprise import audit
from .knowledge_schemas import Assignment, Policy, Role


async def audit_reduction(conn, caller, body, space, grant, lost, reason, *, operation="management.reduction"):
    labels = {"read": "阅读与检索", "download": "下载原件", "upload": "上传资料",
              "update": "更新资料", "delete": "删除资料", "config": "配置知识库"}
    target = "组织全员" if grant.subject_type == "all" else grant.subject_id
    if grant.subject_type == "group":
        target = await conn.fetchval("SELECT name FROM enterprise_groups WHERE tenant_id=$1 AND group_id=$2",
                                     body.tenant_id, target) or target
    action_names = []
    for action in lost:
        label = labels.get(action)
        if label is None:
            raise KeyError(action)
        action_names.append(label)
    actions = "、".join(action_names)
    await audit(conn, caller, body, operation, space_id=space, kb_id=grant.kb_id, extra={
        "source": grant.source, "before": grant.model_dump(), "lost": lost,
        "remove": lost == grant.actions,
        "summary": f"{reason} · {target} · {grant.role_name} v{grant.version} · 收回{actions}",
    })


async def roles(conn, tenant, *, global_counts=False, spaces=None, counts=True):
    rows = await conn.fetch(
        """SELECT r.* FROM knowledge_roles r
             WHERE (tenant_id IS NULL OR tenant_id=$1)
               AND version=(SELECT max(version) FROM knowledge_roles WHERE role_id=r.role_id)
             ORDER BY tenant_id IS NOT NULL, name, role_id""", tenant,
    )
    usage = Counter()
    if counts:
        for table, column in (("knowledge_assignments", "role_id"), ("enterprise_grants", "role")):
            extra = "AND doc_id IS NULL" if table == "enterprise_grants" else ""
            refs = await conn.fetch(
                f"""SELECT {column} AS role_id, count(*) AS total FROM {table}
                    JOIN enterprise_kbs USING (tenant_id,kb_id)
                    WHERE NOT removed AND (CAST($1 AS text) IS NULL OR tenant_id=$1)
                      AND (CAST($2 AS text[]) IS NULL OR space_id=ANY($2)) {extra} GROUP BY {column}""",
                None if global_counts else tenant, spaces,
            )
            for ref in refs:
                usage[ref["role_id"]] += ref["total"]
    result = {}
    for row in rows:
        values = dict(row)
        scope = "platform" if values.pop("tenant_id") is None else "tenant"
        role = Role(**values, scope=scope, usage_count=usage[row["role_id"]])
        result[role.role_id] = role
    return result


async def publish(conn, body, caller):
    platform = body.platform_admin
    if body.scope == "platform" and not platform:
        raise HTTPException(403, "只有平台知识管理员可以维护平台模板")
    directory = await roles(conn, body.tenant_id, global_counts=platform)
    current = directory.get(body.role_id)
    if body.role_id:
        if not current or current.scope != body.scope:
            raise HTTPException(403, "角色不在当前管理范围内")
        if current.version != body.version:
            raise HTTPException(409, "角色版本已变化，请刷新后再编辑")
    if body.copied_from and not current and body.copied_from not in directory:
        raise HTTPException(403, "找不到本组织可复制的角色")
    if any(r.scope == body.scope and r.name == body.name and r.role_id != body.role_id for r in directory.values()):
        raise HTTPException(409, "同一范围内已有同名角色")
    role_id = body.role_id or "role_" + uuid4().hex
    version = current.version + 1 if current else 1
    tenant = None if body.scope == "platform" else body.tenant_id
    await conn.execute(
        """INSERT INTO knowledge_roles (role_id,version,tenant_id,name,description,enabled,actions,copied_from)
           VALUES($1,$2,$3,$4,$5,$6,$7,$8)""", role_id, version, tenant, body.name,
        body.description, body.enabled, body.actions, current.copied_from if current else body.copied_from,
    )
    if not body.enabled:
        # A platform template may also have been used in other organizations.
        # Attach the audit entry to the affected library, never to a sibling tenant.
        targets = await conn.fetch(
            """SELECT DISTINCT tenant_id, kb_id, space_id FROM enterprise_kbs
               JOIN (SELECT tenant_id,kb_id FROM knowledge_assignments WHERE role_id=$1
                     UNION SELECT tenant_id,kb_id FROM enterprise_grants WHERE role=$1 AND doc_id IS NULL)
               AS usage USING (tenant_id,kb_id) WHERE NOT removed""", role_id)
        for target in targets:
            affected = body.model_copy(update={"tenant_id": target["tenant_id"]})
            for grant in await assignments(conn, affected.tenant_id, kb_id=target["kb_id"]):
                if grant.role_id == role_id:
                    await audit_reduction(conn, caller, affected, target["space_id"], grant, grant.actions, "角色停用")
        await conn.execute("DELETE FROM knowledge_assignments WHERE role_id=$1", role_id)
        # Existing document exceptions are independent of the library templates.
        await conn.execute("DELETE FROM enterprise_grants WHERE doc_id IS NULL AND role=$1", role_id)
    return current, role_id, version


async def assignments(conn, tenant, spaces=None, kb_id=None, *, owner_only=False):
    rows = await conn.fetch(
        """SELECT a.source, a.kb_id, a.subject_type, a.subject_id, a.role_id, a.version, a.actions,
                  a.actor_id, r.name AS role_name
             FROM knowledge_assignments a JOIN knowledge_roles r USING(role_id,version)
             JOIN enterprise_kbs k ON k.tenant_id=a.tenant_id AND k.kb_id=a.kb_id
            WHERE a.tenant_id=$1 AND NOT k.removed AND (CAST($2 AS text[]) IS NULL OR k.space_id=ANY($2))
              AND (CAST($3 AS text) IS NULL OR a.kb_id=$3) AND (NOT $4 OR a.source='owner')
            ORDER BY a.kb_id,a.source,a.subject_type,a.subject_id""", tenant, spaces, kb_id, owner_only,
    )
    grants = [Assignment(**dict(row)) for row in rows]
    if not owner_only:
        legacy = await conn.fetch(
            """SELECT g.kb_id, g.user_id, g.group_id, g.role, r.name, r.actions
                 FROM enterprise_grants g JOIN enterprise_kbs k USING(tenant_id,kb_id)
                 JOIN knowledge_roles r ON g.role=r.role_id AND r.version=1
                WHERE g.tenant_id=$1 AND NOT k.removed AND g.doc_id IS NULL
                  AND (CAST($2 AS text[]) IS NULL OR k.space_id=ANY($2)) AND (CAST($3 AS text) IS NULL OR g.kb_id=$3)
                ORDER BY g.kb_id,g.user_id,g.group_id""", tenant, spaces, kb_id,
        )
        for row in legacy:
            grants.append(Assignment(
                source="admin", kb_id=row["kb_id"], subject_type="user" if row["user_id"] else "group",
                subject_id=row["user_id"] or row["group_id"], role_id=row["role"], version=1,
                role_name=row["name"], actor_id="", actions=row["actions"],
            ))
    return grants


async def save_assignment(conn, tenant, item, actions):
    key = (tenant, item.kb_id, item.source, item.subject_type, item.subject_id)
    if item.source == "admin" and item.subject_type != "all":
        column = "user_id" if item.subject_type == "user" else "group_id"
        await conn.execute(
            f"DELETE FROM enterprise_grants WHERE tenant_id=$1 AND kb_id=$2 AND doc_id IS NULL AND {column}=$3",
            tenant, item.kb_id, item.subject_id,
        )
    if not actions:
        await conn.execute(
            """DELETE FROM knowledge_assignments WHERE tenant_id=$1 AND kb_id=$2 AND source=$3
               AND subject_type=$4 AND subject_id=$5""", *key,
        )
        return
    await conn.execute(
        """INSERT INTO knowledge_assignments
             (tenant_id,kb_id,source,subject_type,subject_id,role_id,version,actor_id,actions)
             VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)
             ON CONFLICT (tenant_id,kb_id,source,subject_type,subject_id)
             DO UPDATE SET role_id=EXCLUDED.role_id, version=EXCLUDED.version, actor_id=EXCLUDED.actor_id,
                           actions=EXCLUDED.actions""", *key, item.role_id, item.version, item.actor_id, actions,
    )


async def policies(conn, tenant, spaces=None):
    rows = await conn.fetch(
        """SELECT settings FROM knowledge_policies WHERE tenant_id=$1
             AND (space_key='' OR CAST($2 AS text[]) IS NULL OR space_key=ANY($2)) ORDER BY space_key""",
        tenant, spaces,
    )
    result = {None: Policy()}
    for row in rows:
        policy = Policy(**row["settings"])
        result[policy.space_id] = policy
    return result
