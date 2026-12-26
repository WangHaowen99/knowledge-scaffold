"""Reconcile enterprise organization membership with Identity, independently of KB visits."""

import asyncio
import logging

from .engine import EngineError
from .membership import MembershipUnavailable
from .store import DB_ERRORS

logger = logging.getLogger(__name__)


async def apply_members(service, conn, tenant, joined, left, *, rejoined=False):
    """Keep manual removals and disabled accounts separate from reversible directory changes."""
    store = service.store
    await conn.execute(
        "INSERT INTO enterprise_tenants(tenant_id, group_id) VALUES($1,$1) ON CONFLICT DO NOTHING", tenant,
    )
    await service.ensure_defaults(conn, tenant)
    project = left or rejoined or await conn.fetchval(
        """SELECT 1 FROM knowledge_assignments WHERE tenant_id=$1 AND subject_type='all'
           UNION ALL SELECT 1 FROM enterprise_manuals WHERE tenant_id=$1 AND active LIMIT 1""", tenant,
    )
    if project:
        before = await store.edges(conn, tenant_id=tenant)
    if joined:
        await conn.executemany(
            """INSERT INTO enterprise_members(tenant_id, user_id) VALUES($1,$2)
               ON CONFLICT(tenant_id,user_id) DO UPDATE SET directory_active=TRUE
               WHERE NOT enterprise_members.directory_active""",
            [(tenant, user) for user in sorted(joined)],
        )
    if left:
        await conn.execute(
            """UPDATE enterprise_members SET directory_active=FALSE
               WHERE tenant_id=$1 AND user_id=ANY(CAST($2 AS text[]))""", tenant, sorted(left),
        )
    if project:
        await store.stage(conn, before, tenant_id=tenant)


class DirectorySync:
    def __init__(self, service, membership):
        self.service = service
        self.membership = membership
        self.requested = asyncio.Event()

    async def sync(self):
        # Capture local state first so a concurrent first visit cannot look like a departure.
        async with self.service.store.read() as (conn, _):
            rows = await conn.fetch("SELECT tenant_id, user_id, directory_active FROM enterprise_members")
        current, inactive = {}, {}
        for row in rows:
            target = current if row["directory_active"] else inactive
            target.setdefault(row["tenant_id"], set()).add(row["user_id"])
        desired = await self.membership.directory()
        for tenant in sorted(current.keys() | desired.keys()):
            users = desired.get(tenant, set())
            existing = current.get(tenant, set())
            joined, left = users - existing, existing - users
            if left:
                # A concurrent directory edit may have shifted a page boundary.
                left -= await self.membership.active_ids(tenant, sorted(left))
            if not joined and not left:
                continue
            async with self.service.store.write(sync_edges=False) as conn:
                await apply_members(self.service, conn, tenant, joined, left,
                                    rejoined=bool(joined & inactive.get(tenant, set())))
                await conn.execute(
                    """INSERT INTO audit_log(caller,actor,operation,object,tenant_id,group_id,result,detail)
                       VALUES('identity','system:identity','directory.sync',$1,$1,$1,'success',$2)""",
                    tenant, {"joined": len(joined), "left": len(left)},
                )

    async def run(self, seconds):
        # One worker coalesces notifications. A change during a scan requests another pass.
        while True:
            self.requested.clear()
            delay = seconds
            try:
                await self.sync()
            except DB_ERRORS + (MembershipUnavailable, EngineError):
                logger.warning("Organization synchronization failed, retry pending")
                delay = min(30, seconds)
            try:
                await asyncio.wait_for(self.requested.wait(), timeout=delay)
            except TimeoutError:
                pass
