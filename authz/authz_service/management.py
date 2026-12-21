"""Resolve management scope independently of content permissions."""

from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import HTTPException

from .config import DEFAULT_ENABLED_BACKENDS
from .enterprise import Enterprise, audit
from .enterprise_documents import managed_library
from .enterprise_groups import groups, recipients, save_group, save_space, spaces
from .enterprise_schemas import (
    DEFAULT_SPACE, MANAGED_BACKENDS, GrantChange, GroupChange, Overview, ScopeChange, SpaceChange,
)
from .knowledge_data import assignments, policies, roles
from .knowledge_schemas import KnowledgeOverview
from .schemas import NO_GROUP


@dataclass(frozen=True)
class Authority:
    tenants: list
    role: str
    spaces: list[str] | None

    def check_space(self, space_id):
        if self.spaces is not None and space_id not in self.spaces:
            raise HTTPException(403, "outside management scope")


async def authority(conn, body):
    if await conn.fetchval("SELECT 1 FROM enterprise_disabled_users WHERE user_id=$1", body.actor_id):
        raise HTTPException(403, "account disabled")
    if body.platform_admin:
        rows = await conn.fetch("SELECT tenant_id FROM enterprise_tenants ORDER BY tenant_id")
    else:
        rows = await conn.fetch(
            """SELECT tenant_id, role, space_id FROM enterprise_scopes
               JOIN enterprise_active_members USING (tenant_id, user_id)
               WHERE user_id=$1 ORDER BY tenant_id""", body.actor_id,
        )
    rows = [row for row in rows if row["tenant_id"] != NO_GROUP]
    tenants = sorted({row["tenant_id"] for row in rows})
    if body.tenant_id and body.tenant_id not in tenants:
        raise HTTPException(403, "outside management scope")
    listed = [{"tenant_id": tenant} for tenant in tenants]
    if body.platform_admin:
        return Authority(listed, "platform", None)
    selected = [row for row in rows if body.tenant_id is None or row["tenant_id"] == body.tenant_id]
    if not selected:
        raise HTTPException(403, "no management scope")
    if any(row["role"] == "tenant" for row in selected):
        return Authority(listed, "tenant", None)
    return Authority(listed, "space", [row["space_id"] for row in selected])


async def scoped_library(conn, actor, body):
    kb = await managed_library(conn, body)
    actor.check_space(kb["space_id"])
    if body.doc_id and not await conn.fetchval(
        "SELECT 1 FROM enterprise_documents WHERE tenant_id=$1 AND kb_id=$2 AND doc_id=$3",
        body.tenant_id, body.kb_id, body.doc_id,
    ):
        raise HTTPException(403, "registered managed document required")
    return kb


async def authorized_recipients(conn, body, *, enabled_backends=DEFAULT_ENABLED_BACKENDS):
    """Check scope before the directory call and again inside the write transaction."""
    actor = await authority(conn, body)
    if isinstance(body, GroupChange):
        if actor.role == "space":
            raise HTTPException(403, "tenant administration required")
    elif isinstance(body, GrantChange):
        kb = await scoped_library(conn, actor, body)
        if kb["owner"] == body.user_id:
            raise HTTPException(409, "owner access cannot be changed by an assignment")
    elif isinstance(body, (SpaceChange, ScopeChange)):
        if isinstance(body, ScopeChange):
            if actor.role == "space" or body.role == "tenant" and actor.role != "platform":
                raise HTTPException(403, "cannot assign this scope")
        else:
            actor.check_space(body.space_id)
            if actor.role == "space":
                current = await conn.fetchval(
                    "SELECT name FROM enterprise_spaces WHERE tenant_id=$1 AND space_id=$2",
                    body.tenant_id, body.space_id,
                )
                if current != body.name:
                    raise HTTPException(403, "空间名称已变化，空间管理员只能设置建库范围")
        if body.space_id:
            backend = await conn.fetchval(
                "SELECT backend_id FROM enterprise_spaces WHERE tenant_id=$1 AND space_id=$2",
                body.tenant_id, body.space_id,
            )
            new = backend is None and isinstance(body, SpaceChange) and actor.role != "space"
            if new:
                backend = body.backend_id
            if backend not in MANAGED_BACKENDS or backend not in enabled_backends or body.space_id == "ojw_default":
                raise HTTPException(403, "enabled managed space required")
            if isinstance(body, SpaceChange):
                if backend != body.backend_id:
                    raise HTTPException(409, "space backend cannot be changed")
                if any(body.space_id == default and backend != key for key, (default, _) in DEFAULT_SPACE.items()):
                    raise HTTPException(403, "reserved default space")
    return await recipients(conn, body)


class FullOverview(Overview, KnowledgeOverview):
    pass


class ManagementService(Enterprise):
    async def recipients(self, conn, body):
        return await authorized_recipients(conn, body, enabled_backends=self.enabled_backends)

    @asynccontextmanager
    async def overview_context(self, caller, body):
        operation = "management.overview"
        async with self.operation(caller, body, operation) as conn:
            actor = await authority(conn, body)
            if not body.tenant_id or not await self.missing_defaults(conn, body.tenant_id):
                yield conn, actor
                return
        # Release the shared lock before acquiring a write lock. Recheck scope after each transition.
        async with self.operation(caller, body, operation, write=True) as conn:
            await authority(conn, body)
            await self.ensure_defaults(conn, body.tenant_id)
        async with self.operation(caller, body, operation) as conn:
            yield conn, await authority(conn, body)

    async def overview(self, caller, body):
        async with self.overview_context(caller, body) as (conn, actor):
            tenant = body.tenant_id
            scope = (tenant, actor.spaces)
            result = dict(tenants=actor.tenants, tenant_id=tenant, scope=actor.role)
            if tenant:
                result["users"] = await conn.fetch(
                    "SELECT user_id FROM enterprise_active_members WHERE tenant_id=$1 ORDER BY user_id", tenant
                )
                result["spaces"] = [s for s in await spaces(conn, *scope) if s["backend_id"] in self.enabled_backends]
                visible = (tenant, [s["space_id"] for s in result["spaces"]])
                result["groups"] = await groups(conn, tenant)
                result["kbs"] = await conn.fetch(
                    """SELECT kb_id, name, space_id, backend_id, owner FROM enterprise_kbs
                       WHERE tenant_id=$1 AND NOT removed AND space_id=ANY(CAST($2 AS text[]))
                       ORDER BY kb_id""", *visible,
                )
                result["scopes"] = await conn.fetch(
                    """SELECT user_id, role, space_id FROM enterprise_scopes
                       JOIN enterprise_active_members USING (tenant_id, user_id)
                       WHERE tenant_id=$1 AND (space_id=ANY(CAST($2 AS text[])) OR (space_id IS NULL AND $3))
                       ORDER BY user_id, space_id""", *visible, actor.spaces is None,
                )
                result["documents"] = await conn.fetch(
                    """SELECT d.doc_id, d.kb_id, d.name, d.inherit FROM enterprise_documents d
                       JOIN enterprise_kbs USING (tenant_id, kb_id)
                       WHERE tenant_id=$1 AND NOT removed AND space_id=ANY(CAST($2 AS text[]))
                       ORDER BY kb_id, doc_id""", *visible,
                )
                result["grants"] = await conn.fetch(
                    """SELECT g.user_id, g.group_id, g.doc_id, kb_id, role FROM enterprise_grants g
                       JOIN enterprise_kbs USING (tenant_id, kb_id)
                       LEFT JOIN enterprise_active_members m USING (tenant_id, user_id)
                       WHERE tenant_id=$1 AND NOT removed AND space_id=ANY(CAST($2 AS text[]))
                         AND (g.group_id IS NOT NULL OR m.user_id IS NOT NULL)
                       ORDER BY kb_id, doc_id, g.user_id, g.group_id""", *visible,
                )
                result["events"] = await activity(conn, *scope)
                for key, rows in result.items():
                    if isinstance(rows, list):
                        result[key] = [dict(row) for row in rows]
                result["roles"] = list((await roles(conn, tenant, global_counts=body.platform_admin,
                                                    spaces=actor.spaces)).values())
                result["assignments"] = await assignments(conn, *visible)
                result["policies"] = list((await policies(conn, *visible)).values())
            await audit(conn, caller, body, "management.overview")
            return FullOverview(**result, enabled_backends=list(self.enabled_backends))

    async def scope(self, caller, body):
        async with self.operation(
            caller, body, "management.scope", write=True, recipients=self.recipients,
        ) as conn:
            if body.remove:
                await conn.execute(
                    """DELETE FROM enterprise_scopes WHERE tenant_id=$1 AND user_id=$2 AND role=$3
                       AND space_id IS NOT DISTINCT FROM $4""",
                    body.tenant_id, body.user_id, body.role, body.space_id,
                )
            else:
                await conn.execute(
                    """INSERT INTO enterprise_scopes(tenant_id, user_id, role, space_id)
                       VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""",
                    body.tenant_id, body.user_id, body.role, body.space_id,
                )
            await audit(conn, caller, body, "management.scope", space_id=body.space_id)

    async def grant(self, caller, body):
        async with self.operation(
            caller, body, "management.grant", write=True, sync_edges=True, recipients=self.recipients,
        ) as conn:
            kb = await managed_library(conn, body)
            args = (body.tenant_id, body.kb_id, body.doc_id, body.user_id, body.group_id, body.role)
            if not body.doc_id and not body.remove:
                # Legacy clients may still write the initial read-only templates. They must
                # never replace a versioned assignment or re-enable a retired template.
                template = (await roles(conn, body.tenant_id, counts=False))[body.role]
                if not template.enabled or template.version != 1:
                    raise HTTPException(409, "请通过知识库授权选择当前角色版本")
                if await conn.fetchval(
                    """SELECT 1 FROM knowledge_assignments WHERE tenant_id=$1 AND kb_id=$2
                       AND source='admin' AND subject_type=$3 AND subject_id=$4""",
                    body.tenant_id, body.kb_id, "user" if body.user_id else "group", body.user_id or body.group_id,
                ):
                    raise HTTPException(409, "此授权使用新版角色，请刷新后再修改")
            if body.remove:
                await conn.execute(
                    """DELETE FROM enterprise_grants WHERE tenant_id=$1 AND kb_id=$2
                       AND doc_id IS NOT DISTINCT FROM $3 AND user_id IS NOT DISTINCT FROM $4
                       AND group_id IS NOT DISTINCT FROM $5 AND role=$6""", *args,
                )
            else:
                await conn.execute(
                    """INSERT INTO enterprise_grants(tenant_id, kb_id, doc_id, user_id, group_id, role)
                       VALUES($1,$2,$3,$4,$5,$6)
                       ON CONFLICT (tenant_id, kb_id, coalesce(doc_id,''), coalesce(user_id,''), coalesce(group_id,''))
                       DO UPDATE SET role=EXCLUDED.role""", *args,
                )
            await audit(conn, caller, body, "management.grant", space_id=kb["space_id"])

    async def space(self, caller, body):
        async with self.operation(
            caller, body, "management.space", write=True, recipients=self.recipients,
        ) as conn:
            await save_space(conn, body)
            await audit(conn, caller, body, "management.space", space_id=body.space_id)

    async def group(self, caller, body):
        async with self.operation(
            caller, body, "management.group", write=True, sync_edges=True, recipients=self.recipients,
        ) as conn:
            if body.remove:
                await conn.execute(
                    """DELETE FROM knowledge_assignments WHERE tenant_id=$1 AND subject_type='group'
                       AND subject_id=$2""", body.tenant_id, body.group_id)
            await save_group(conn, body)
            await audit(conn, caller, body, "management.group")

    async def document(self, caller, body):
        async with self.operation(caller, body, "management.document", write=True) as conn:
            actor = await authority(conn, body)
            kb = await scoped_library(conn, actor, body)
            await conn.execute(
                """UPDATE enterprise_documents SET inherit=$4
                   WHERE tenant_id=$1 AND kb_id=$2 AND doc_id=$3""",
                body.tenant_id, body.kb_id, body.doc_id, body.inherit,
            )
            await audit(conn, caller, body, "management.document", space_id=kb["space_id"])

    async def member(self, caller, body):
        async with self.operation(caller, body, "management.member", write=True, sync_edges=True) as conn:
            actor = await authority(conn, body)
            disable = body.action == "disable"
            if actor.role == "space" or disable and actor.role != "platform":
                raise HTTPException(403, "cannot change membership")
            if actor.role == "tenant" and await conn.fetchval(
                """SELECT 1 FROM enterprise_scopes
                   WHERE tenant_id=$1 AND user_id=$2 AND role='tenant'""", body.tenant_id, body.user_id,
            ):
                raise HTTPException(403, "only the platform can remove a tenant administrator")
            if not await conn.fetchval(
                "SELECT 1 FROM enterprise_members WHERE tenant_id=$1 AND user_id=$2",
                body.tenant_id, body.user_id,
            ):
                raise HTTPException(403, "registered member required")
            if disable:
                await conn.execute(
                    "INSERT INTO enterprise_disabled_users(user_id) VALUES($1) ON CONFLICT DO NOTHING",
                    body.user_id,
                )
            else:
                await conn.execute(
                    "UPDATE enterprise_members SET removed=TRUE WHERE tenant_id=$1 AND user_id=$2",
                    body.tenant_id, body.user_id,
                )
            for table in ("enterprise_grants", "enterprise_scopes", "enterprise_group_users", "enterprise_space_users"):
                await conn.execute(
                    f"DELETE FROM {table} WHERE user_id=$1 AND (CAST($2 AS text) IS NULL OR tenant_id=$2)",
                    body.user_id, None if disable else body.tenant_id,
                )
            await conn.execute(
                """DELETE FROM knowledge_assignments WHERE subject_type='user' AND subject_id=$1
                   AND (CAST($2 AS text) IS NULL OR tenant_id=$2)""",
                body.user_id, None if disable else body.tenant_id,
            )
            await audit(conn, caller, body, "management.member")


async def activity(conn, tenant, spaces):
    # Take separate windows after checking scope. Polling and batch decisions must
    # not displace the most recent permission changes from the management page.
    visible = """SELECT a.id FROM audit_log a
                 WHERE a.tenant_id=$1 AND a.result IS NOT NULL
                   AND (CAST($2 AS text[]) IS NULL OR (a.space_id=ANY($2) AND (a.kb_id IS NULL OR EXISTS (
                        SELECT 1 FROM enterprise_kbs k WHERE k.tenant_id=a.tenant_id
                          AND k.kb_id=a.kb_id AND k.space_id=a.space_id))))"""
    change = """((a.operation LIKE 'management.%' OR a.operation='owner.share')
                  AND a.operation NOT IN ('management.overview','management.lookup','management.policy-preview'))"""
    return await conn.fetch(
        f"""WITH changes AS (
           {visible} AND {change} ORDER BY a.created_at DESC, a.id DESC LIMIT 100
        ), recent AS (
           {visible} AND NOT {change} ORDER BY a.created_at DESC, a.id DESC LIMIT 100
        ), checks AS (
           SELECT l.id FROM access_log l
            WHERE l.tenant_id=$1 AND (CAST($2 AS text[]) IS NULL OR (l.resource_type='kb' AND EXISTS (
                   SELECT 1 FROM enterprise_kbs k WHERE k.tenant_id=l.tenant_id
                     AND k.kb_id=l.resource_id AND k.space_id=ANY($2))))
            ORDER BY l.created_at DESC, l.id DESC LIMIT 100
        )
           SELECT a.actor AS user_id, a.operation, a.result, k.kb_id, a.request_id, a.trace, a.created_at,
                  a.status_code,
                  CASE WHEN a.result='success'
                            AND a.operation IN ('management.scope','management.grant','management.member')
                       THEN a.detail->>'user_id' END AS target_user_id,
                  CASE WHEN a.operation IN ('management.scope','management.grant','management.group',
                                             'management.assignment','management.revoke-share','owner.share')
                       THEN a.detail->>'remove' END AS remove,
                  a.space_id,
                  CASE WHEN a.result='success' THEN a.detail->>'group_id' END AS group_id,
                  CASE WHEN a.result='success' THEN a.detail->>'doc_id' END AS doc_id,
                  a.detail->>'role' AS role, a.detail->>'inherit' AS inherit, a.detail->>'create_all' AS create_all,
                  a.detail->>'summary' AS summary, a.detail->>'source' AS source
             FROM audit_log a LEFT JOIN enterprise_kbs k ON k.tenant_id=a.tenant_id AND k.kb_id=a.kb_id
            WHERE a.id IN (SELECT id FROM changes UNION ALL SELECT id FROM recent)
           UNION ALL
           SELECT l.subject_id, 'access.' || l.endpoint || '.' || l.action,
                  CASE WHEN l.decision IS FALSE THEN 'denied' ELSE 'success' END,
                  k.kb_id, l.request_id, l.trace, l.created_at, NULL, NULL, NULL,
                  k.space_id, NULL, NULL, NULL, NULL, NULL, NULL, NULL
             FROM access_log l LEFT JOIN enterprise_kbs k
               ON l.resource_type='kb' AND k.tenant_id=l.tenant_id AND k.kb_id=l.resource_id
            WHERE l.id IN (SELECT id FROM checks)
            ORDER BY created_at DESC""",
        tenant, spaces,
    )
