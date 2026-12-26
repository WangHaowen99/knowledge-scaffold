"""Tenant ownership and OpenFGA projection for the dedicated enterprise deployment."""

import hashlib

from .config import DEFAULT_ENABLED_BACKENDS
from .engine import Edge, TupleKey, object_id, subject_id
from .enterprise_schemas import MANAGED_BACKENDS
from .knowledge_schemas import PERMISSIONS
from .manuals import reader_rows
from .pdp import PDP
from .store import Store


# Reuse the same transitive membership for the user's requests and FGA projection.
# UNION also deduplicates diamonds in the group graph.
MEMBERSHIPS = """
    WITH RECURSIVE memberships(tenant_id, group_id, user_id) AS (
        SELECT tenant_id, group_id, user_id FROM enterprise_group_users
         WHERE (CAST($1 AS text) IS NULL OR tenant_id=$1) AND (CAST($2 AS text) IS NULL OR user_id=$2)
        UNION
        SELECT c.tenant_id, c.group_id, m.user_id FROM enterprise_group_children c
          JOIN memberships m ON c.tenant_id=m.tenant_id AND c.child_id=m.group_id
    )
"""

# Expand current team membership, including users registered after an all-members grant.
# Multiple independent sources may contribute the same action to one user.
EFFECTIVE = MEMBERSHIPS + """, subjects AS (
    SELECT tenant_id, group_id AS subject_id, 'group' AS subject_type, user_id FROM memberships
    UNION ALL
    SELECT tenant_id, user_id, 'user', user_id FROM enterprise_active_members
    WHERE (CAST($1 AS text) IS NULL OR tenant_id=$1) AND (CAST($2 AS text) IS NULL OR user_id=$2)
    UNION ALL
    SELECT tenant_id, 'all', 'all', user_id FROM enterprise_active_members
    WHERE (CAST($1 AS text) IS NULL OR tenant_id=$1) AND (CAST($2 AS text) IS NULL OR user_id=$2)
)
SELECT a.tenant_id, a.kb_id, s.user_id, a.actions, k.space_id
  FROM knowledge_assignments a JOIN subjects s USING (tenant_id,subject_type,subject_id)
  JOIN enterprise_active_members m USING (tenant_id,user_id)
  JOIN enterprise_kbs k USING (tenant_id,kb_id)
 WHERE NOT k.removed AND k.backend_id IN ('dap', 'weknora') AND (CAST($3 AS text) IS NULL OR a.kb_id=$3)
"""


async def assigned_actions(conn, body):
    rows = await conn.fetch(EFFECTIVE, body.tenant_id, body.user_id, body.kb_id)
    return {action for row in rows for action in row["actions"]}


async def creatable_spaces(conn, body, *, backend_id=None, enabled_backends=MANAGED_BACKENDS):
    allowed = [b for b in MANAGED_BACKENDS if b in enabled_backends and backend_id in (None, b)]
    if not allowed:
        return []
    return await conn.fetch(
        MEMBERSHIPS + """
        SELECT space_id, name, backend_id FROM enterprise_spaces s
         WHERE tenant_id=$1 AND backend_id=ANY(CAST($3 AS text[])) AND (
             create_all OR EXISTS (
                 SELECT 1 FROM enterprise_space_users u
                  WHERE u.tenant_id=$1 AND u.space_id=s.space_id AND u.user_id=$2
             ) OR EXISTS (
                 SELECT 1 FROM enterprise_space_groups g JOIN memberships USING (tenant_id, group_id)
                  WHERE g.tenant_id=$1 AND g.space_id=s.space_id
             )
         ) ORDER BY space_id NOT IN ('dap_default', 'wk_default'), space_id""",
        body.tenant_id, body.user_id, allowed,
    )


def scoped_id(tenant_id: str, identifier: str) -> str:
    # The public Identifier grammar excludes '|'. Include the tenant in every FGA type.
    return f"{tenant_id}|{identifier}"


def assignment_id(tenant_id, kb_id, user_id, role):
    # Bound the length even when all three external identifiers are at their limit.
    return hashlib.sha256(f"{tenant_id}|{kb_id}|{user_id}|{role}".encode()).hexdigest()


class EnterpriseStore(Store):
    enterprise = True

    async def edges(self, connection, *, tenant_id=None, kb_id=None) -> set[Edge]:
        """Project live owners and managed grants. Role changes reconcile on Store.start."""
        # A document grant opens only the KB viewing/retrieval entry points. It never
        # projects export, and only grants with doc_id IS NULL can be inherited.
        rows = await connection.fetch(
            MEMBERSHIPS + """, kbs AS (
                   SELECT * FROM enterprise_kbs WHERE NOT removed
                     AND (CAST($1 AS text) IS NULL OR tenant_id=$1) AND (CAST($3 AS text) IS NULL OR kb_id=$3)
               ), assignments AS (
                   SELECT tenant_id, kb_id, owner AS user_id,
                          CASE WHEN backend_id IN ('dap', 'weknora') THEN 'owner' ELSE 'ojw_owner' END AS role
                     FROM kbs
                   UNION
                   SELECT g.tenant_id, g.kb_id, coalesce(g.user_id, m.user_id),
                          CASE WHEN g.doc_id IS NULL THEN g.role ELSE 'viewer' END
                     FROM enterprise_grants g JOIN kbs USING (tenant_id, kb_id)
                     LEFT JOIN memberships m USING (tenant_id, group_id)
                     WHERE kbs.backend_id IN ('dap', 'weknora')
               )
               SELECT k.tenant_id, k.kb_id, k.space_id, a.user_id, a.role, r.permissions
                 FROM kbs k JOIN assignments a USING (tenant_id, kb_id)
                 JOIN enterprise_active_members m USING (tenant_id, user_id)
                 JOIN roles r ON r.id=a.role""",
            tenant_id, None, kb_id,
        )
        custom = {}
        for row in await connection.fetch(EFFECTIVE, tenant_id, None, kb_id):
            key = (row["tenant_id"], row["kb_id"], row["user_id"], row["space_id"])
            allowed = custom.setdefault(key, {"kb.meta"})
            for action in row["actions"]:
                allowed.update(PERMISSIONS[action])
        rows = list(rows)
        for item in await reader_rows(connection, tenant_id, kb_id):
            rows.append(dict(item, space_id=None, role="system_reader",
                             permissions=("kb.meta", "kb.retrieve", "kb.view", "kb.export")))
        for (tenant, kb, user, space), actions in custom.items():
            rows.append(dict(
                tenant_id=tenant, kb_id=kb, user_id=user, space_id=space, permissions=actions, role="custom",
            ))
        edges = set()
        for row in rows:
            tenant = row["tenant_id"]
            resource = scoped_id(tenant, row["kb_id"])
            # System manuals have no parent space from which to inherit write permissions.
            if row["space_id"] is not None:
                space = scoped_id(tenant, row["space_id"])
                edges.add(Edge(TupleKey(object_id("space", space), "space", object_id("kb", resource))))
            grant = {
                "id": assignment_id(tenant, row["kb_id"], row["user_id"], row["role"]),
                "subject_type": "user",
                "subject_id": scoped_id(tenant, row["user_id"]),
                "resource_type": "kb",
                "resource_id": resource,
                "expires_at": None,
            }
            edges.update(self.roles.expand(grant, row["permissions"]))
        return edges


CATALOG = """(SELECT tenant_id,kb_id,backend_id FROM enterprise_kbs WHERE NOT removed
              UNION ALL SELECT tenant_id,kb_id,'dap' FROM enterprise_manuals WHERE active) AS catalog"""


class EnterprisePDP(PDP):
    def __init__(self, store, engine, roles, *, enabled_backends=DEFAULT_ENABLED_BACKENDS):
        super().__init__(store, engine, roles)
        self.enabled_backends = list(enabled_backends)

    async def expand(self, connection, principal, cache, context):
        if principal.type != "user":
            return set()
        key = (context.tenant_id, principal.id)
        if key not in cache:
            active = await connection.fetchval(
                "SELECT 1 FROM enterprise_active_members WHERE tenant_id=$1 AND user_id=$2", *key
            )
            cache[key] = {subject_id("user", scoped_id(*key))} if active else set()
        return cache[key]

    async def target(self, connection, resource, cache, context):
        if resource.type != "kb":
            return None
        key = (context.tenant_id, resource.id)
        if key not in cache:
            registered = await connection.fetchval(
                f"""SELECT 1 FROM {CATALOG} WHERE tenant_id=$1 AND kb_id=$2
                   AND backend_id=ANY(CAST($3 AS text[]))""", *key, self.enabled_backends,
            )
            cache[key] = object_id("kb", scoped_id(*key)) if registered else None
        return cache[key]

    async def registered(self, connection, request, results):
        tenant = request.context.tenant_id
        prefix = scoped_id(tenant, "")
        external = [item.removeprefix(prefix) for item in results if item.startswith(prefix)]
        rows = await connection.fetch(
            f"""SELECT kb_id FROM {CATALOG}
               WHERE tenant_id=$1 AND kb_id=ANY(CAST($2 AS text[]))
                 AND backend_id=ANY(CAST($3 AS text[])) ORDER BY kb_id""",
            tenant, external, self.enabled_backends,
        )
        return [row["kb_id"] for row in rows]
