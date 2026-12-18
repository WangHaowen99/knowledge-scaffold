"""Trusted enterprise operations. All authorization and changes share the store lock."""

from contextlib import asynccontextmanager

from fastapi import HTTPException

from .config import BACKEND_PREFIX, DEFAULT_ENABLED_BACKENDS
from .engine import EngineError
from .enterprise_documents import document_access, managed_library, sync_metadata
from .enterprise_schemas import (
    DEFAULT_SPACE, MANAGED_BACKENDS, CreatableSpaces, DocumentCheck, Event, Management, MemberChange, Session,
)
from .enterprise_store import creatable_spaces
from .membership import MembershipUnavailable, MembershipVerifier
from .schemas import NO_GROUP, verified_tenant


async def require_member(connection, tenant, user):
    active = await connection.fetchval(
        "SELECT 1 FROM enterprise_active_members WHERE tenant_id=$1 AND user_id=$2", tenant, user
    )
    if not active:
        raise HTTPException(403, "active tenant membership required")


async def audit(connection, caller, body, operation, *, space_id=None, kb_id=None, result="success", extra=None):
    management = isinstance(body, Management)
    actor = body.actor_id if management else body.user_id
    group_id = body.tenant_id if management else body.group_id
    tenant = body.tenant_id if verified_tenant(body.tenant_id, group_id) else None
    kb = kb_id or getattr(body, "kb_id", None)
    event = isinstance(body, Event)
    target = kb or space_id or tenant or "unresolved"
    fields = {"user_id", "role", "remove", "platform_admin", "backend_id", "action", "doc_ids"}
    if management:
        fields.update({"group_id", "doc_id", "inherit", "create_all", "create_users", "create_groups",
                       "user_ids", "group_ids"})
    detail = body.model_dump(include=fields, exclude_none=True)
    if extra:
        detail.update(extra)
    await connection.execute(
        """INSERT INTO audit_log(caller, actor, operation, object, tenant_id, group_id, space_id, kb_id,
                                 result, request_id, trace, status_code, detail)
           VALUES($1,$2,$3,$4,$5,$5,$6,$7,$8,$9,$10,$11,$12)""",
        caller.name, actor, operation, target, tenant, space_id, kb,
        result,
        body.request_id if event else None, body.trace if event else None,
        body.status_code if event else None, detail,
    )


class Enterprise:
    def __init__(self, store, membership: MembershipVerifier | None = None,
                 enabled_backends=DEFAULT_ENABLED_BACKENDS):
        self.store = store
        self.membership = membership
        self.enabled_backends = tuple(enabled_backends)

    async def missing_defaults(self, conn, tenant):
        ids = [DEFAULT_SPACE[b][0] for b in self.enabled_backends if b in MANAGED_BACKENDS]
        if not ids:
            return False
        return bool(await conn.fetchval(
            """SELECT 1 FROM enterprise_tenants WHERE tenant_id=$1 AND (
                   SELECT count(*) FROM enterprise_spaces WHERE tenant_id=$1 AND space_id=ANY(CAST($2 AS text[]))
               ) < $3""", tenant, ids, len(ids),
        ))

    async def ensure_defaults(self, conn, tenant):
        for backend in self.enabled_backends:
            if backend in MANAGED_BACKENDS:
                space, name = DEFAULT_SPACE[backend]
                await conn.execute(
                    """INSERT INTO enterprise_spaces(tenant_id, space_id, backend_id, name)
                       VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""", tenant, space, backend, name,
                )

    def validate_context(self, body, operation):
        if isinstance(body, Management):
            if body.tenant_id == NO_GROUP or (not body.tenant_id and operation != "management.overview"):
                raise HTTPException(403, "target tenant required")
        elif not verified_tenant(body.tenant_id, body.group_id):
            raise HTTPException(403, "matching group and tenant required")

        # Events may report a denial after the backend has been disabled.
        kb_id = getattr(body, "kb_id", None)
        if kb_id and not isinstance(body, Event):
            if not any(kb_id.startswith(BACKEND_PREFIX[b]) for b in self.enabled_backends):
                raise HTTPException(403, "enabled backend required")

    @asynccontextmanager
    async def operation(self, caller, body, operation, *, write=False, sync_edges=False, verify_member=False,
                        recipients=None, all_tenants=False):
        """Rollback rejected changes before recording the denial. Never infer a tenant."""
        try:
            self.validate_context(body, operation)
            # Never hold a database connection or lock during a directory request.
            if verify_member and self.membership is not None:
                if not await self.membership.active(body.group_id, body.user_id):
                    raise HTTPException(403, "active organization membership required")
            verified = None
            if recipients and self.membership is not None:
                async with self.store.read() as (conn, _):
                    verified = await recipients(conn, body)
                if verified and not await self.membership.all_active(body.tenant_id, sorted(verified)):
                    raise HTTPException(403, "active organization members required")
            if write:
                global_change = all_tenants or (isinstance(body, MemberChange) and body.action == "disable")
                async with self.store.write(
                    sync_edges=sync_edges, tenant_id=None if global_change else body.tenant_id,
                    kb_id=getattr(body, "kb_id", None),
                ) as connection:
                    if recipients:
                        current = await recipients(connection, body)
                        if verified is not None and not current.issubset(verified):
                            raise HTTPException(409, "membership changed during verification")
                    yield connection
            else:
                decision = isinstance(body, (Management, DocumentCheck)) or operation == "spaces"
                async with self.store.read(decision=decision) as (connection, _):
                    yield connection
        except MembershipUnavailable:
            await audit(self.store.pool, caller, body, operation + ".identity", result="error")
            raise HTTPException(503, "identity membership verification unavailable") from None
        except HTTPException:
            await audit(self.store.pool, caller, body, operation, result="denied")
            raise
        except EngineError:
            await audit(self.store.pool, caller, body, operation + ".sync", result="error")
            raise

    async def session(self, caller, body):
        async with self.operation(caller, body, "session", verify_member=True) as conn:
            if await conn.fetchval(
                "SELECT 1 FROM enterprise_active_members WHERE tenant_id=$1 AND user_id=$2",
                body.tenant_id, body.user_id,
            ) and not await self.missing_defaults(conn, body.tenant_id):
                await audit(conn, caller, body, "session")
                return
        async with self.operation(caller, body, "session", write=True) as conn:
            if await conn.fetchval("SELECT 1 FROM enterprise_disabled_users WHERE user_id=$1", body.user_id):
                raise HTTPException(403, "account disabled")
            await conn.execute(
                "INSERT INTO enterprise_tenants(tenant_id, group_id) VALUES($1,$2) ON CONFLICT DO NOTHING",
                body.tenant_id, body.group_id,
            )
            # A first visit may acquire dynamic organization-wide assignments. Re-project only
            # when a new membership actually changes the set of users in the organization.
            first = not await conn.fetchval(
                "SELECT 1 FROM enterprise_members WHERE tenant_id=$1 AND user_id=$2", body.tenant_id, body.user_id)
            if first:
                dynamic = await conn.fetchval(
                    "SELECT 1 FROM knowledge_assignments WHERE tenant_id=$1 AND subject_type='all' LIMIT 1",
                    body.tenant_id,
                )
                if dynamic:
                    before = await self.store.edges(conn, tenant_id=body.tenant_id)
                await conn.execute(
                    "INSERT INTO enterprise_members(tenant_id, user_id) VALUES($1,$2)",
                    body.tenant_id, body.user_id,
                )
                if dynamic:
                    await self.store.stage(conn, before, tenant_id=body.tenant_id)
            await require_member(conn, body.tenant_id, body.user_id)
            await self.ensure_defaults(conn, body.tenant_id)
            await audit(conn, caller, body, "session")

    async def spaces(self, caller, body: Session):
        async with self.operation(caller, body, "spaces") as conn:
            await require_member(conn, body.tenant_id, body.user_id)
            backend = getattr(body, "backend_id", None)
            rows = await creatable_spaces(conn, body, backend_id=backend, enabled_backends=self.enabled_backends)
            await audit(conn, caller, body, "spaces", extra={"space_ids": [row["space_id"] for row in rows]})
            items = [dict(row) for row in rows]
            # Preserve the original wire format for unfiltered calls on legacy deployments.
            if backend is None and self.enabled_backends == DEFAULT_ENABLED_BACKENDS:
                for item in items:
                    item.pop("backend_id")
            return CreatableSpaces(items=items)

    async def sync_documents(self, caller, body):
        async with self.operation(
            caller, body, "documents.sync", write=True, sync_edges=bool(body.remove_ids),
        ) as conn:
            await require_member(conn, body.tenant_id, body.user_id)
            kb = await managed_library(conn, body)
            await sync_metadata(conn, body, kb["owner"] == body.user_id)
            await audit(conn, caller, body, "documents.sync", space_id=kb["space_id"],
                        extra={"upserted": len(body.items), "remove_ids": body.remove_ids})

    async def check_documents(self, caller, body):
        async with self.operation(caller, body, "documents.check") as conn:
            await require_member(conn, body.tenant_id, body.user_id)
            kb = await managed_library(conn, body)
            access = await document_access(conn, body, kb["owner"] == body.user_id)
            result = "denied" if body.doc_ids and not access.read else "success"
            await audit(conn, caller, body, "documents.check", space_id=kb["space_id"],
                        result=result, extra=access.model_dump())
            return access

    async def register(self, caller, body):
        async with self.operation(caller, body, "kb.register", write=True, sync_edges=True) as conn:
            await require_member(conn, body.tenant_id, body.user_id)
            if body.backend_id not in self.enabled_backends:
                raise HTTPException(403, "enabled backend required")
            if body.backend_id in MANAGED_BACKENDS:
                await self.ensure_defaults(conn, body.tenant_id)
                options = [row["space_id"] for row in await creatable_spaces(conn, body, backend_id=body.backend_id)]
                if body.space_id is None and len(options) > 1:
                    raise HTTPException(409, "select a managed space")
                space = body.space_id or (options[0] if options else None)
                if space not in options:
                    raise HTTPException(403, "space creation permission required")
            else:
                space = "ojw_default"
                if body.space_id not in (None, space):
                    raise HTTPException(403, "invalid OJW space")
                await conn.execute(
                    """INSERT INTO enterprise_spaces(tenant_id, space_id, backend_id, name, create_all)
                       VALUES($1,$2,'ojw',$2,FALSE) ON CONFLICT DO NOTHING""", body.tenant_id, space,
                )
            # Only an exact retry of a live registration can reuse an instance's ID.
            registered = await conn.fetchval(
                """INSERT INTO enterprise_kbs AS k(tenant_id, kb_id, backend_id, space_id, name, owner)
                   VALUES($1,$2,$3,$4,$5,$6)
                   ON CONFLICT (backend_id, kb_id) DO UPDATE SET name=EXCLUDED.name
                   WHERE NOT k.removed AND k.tenant_id=$1 AND k.owner=$6 AND k.name=$5 AND k.space_id=$4
                   RETURNING kb_id""",
                body.tenant_id, body.kb_id, body.backend_id, space, body.name, body.user_id,
            )
            if not registered:
                raise HTTPException(409, "KB ownership conflict")
            await audit(conn, caller, body, "kb.register", space_id=space)

    async def remove(self, caller, body):
        async with self.operation(caller, body, "kb.remove", write=True, sync_edges=True) as conn:
            await require_member(conn, body.tenant_id, body.user_id)
            space = await conn.fetchval(
                """UPDATE enterprise_kbs SET removed=TRUE
                   WHERE tenant_id=$1 AND kb_id=$2 AND backend_id=$3 AND owner=$4 RETURNING space_id""",
                body.tenant_id, body.kb_id, body.backend_id, body.user_id,
            )
            if not space:
                raise HTTPException(403, "registered owner required")
            await conn.execute(
                "DELETE FROM enterprise_grants WHERE tenant_id=$1 AND kb_id=$2", body.tenant_id, body.kb_id
            )
            await conn.execute(
                "DELETE FROM knowledge_assignments WHERE tenant_id=$1 AND kb_id=$2", body.tenant_id, body.kb_id
            )
            await conn.execute(
                "DELETE FROM enterprise_documents WHERE tenant_id=$1 AND kb_id=$2", body.tenant_id, body.kb_id
            )
            await audit(conn, caller, body, "kb.remove", space_id=space)

    async def event(self, caller, body):
        # Execution failures and denials can arrive after revocation or KB deletion.
        async with self.operation(caller, body, "gateway.event") as conn:
            space = None
            if body.kb_id:
                space = await conn.fetchval(
                    "SELECT space_id FROM enterprise_kbs WHERE tenant_id=$1 AND kb_id=$2",
                    body.tenant_id, body.kb_id,
                )
            await audit(conn, caller, body, body.operation, space_id=space, result=body.result)
