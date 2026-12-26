"""Managed document metadata and decisions under the enterprise store lock."""

from fastapi import HTTPException

from .enterprise_schemas import DocumentAccess
from .enterprise_store import MEMBERSHIPS, assigned_actions


async def managed_library(conn, body):
    kb = await conn.fetchrow(
        """SELECT space_id, owner FROM enterprise_kbs
           WHERE tenant_id=$1 AND kb_id=$2 AND backend_id IN ('dap', 'weknora') AND NOT removed""",
        body.tenant_id, body.kb_id,
    )
    if not kb:
        raise HTTPException(403, "registered managed library required")
    return kb


da_library = managed_library


USER_GRANTS = MEMBERSHIPS + """
    SELECT doc_id, role FROM enterprise_grants g
     WHERE tenant_id=$1 AND kb_id=$3 AND
           (user_id=$2 OR group_id IN (SELECT group_id FROM memberships))
"""


async def sync_metadata(conn, body, owner):
    # The gateway can list on behalf of a document reader. Only a writer may
    # propagate deletion, which also removes that document's grants.
    if not owner:
        actions = await assigned_actions(conn, body)
        if body.remove_ids:
            permitted = await mutable_ids(conn, body, owner, body.remove_ids, "delete", actions)
            if set(body.remove_ids) != set(permitted):
                raise HTTPException(403, "insufficient document access")
        if not actions and not await conn.fetchrow(
            USER_GRANTS + " LIMIT 1", body.tenant_id, body.user_id, body.kb_id,
        ):
            raise HTTPException(403, "insufficient library access")

    target = (body.tenant_id, body.kb_id)
    if body.items:
        conflict = await conn.fetchval(
            """SELECT 1 FROM enterprise_documents
               WHERE (tenant_id<>$1 OR kb_id<>$2) AND doc_id=ANY(CAST($3 AS text[])) LIMIT 1""",
            *target, [item.doc_id for item in body.items],
        )
        if conflict or await conn.fetchval(
            "SELECT 1 FROM enterprise_manual_documents WHERE doc_id=ANY($1::text[])",
            [item.doc_id for item in body.items],
        ):
            raise HTTPException(409, "document ownership conflict")
        await conn.executemany(
            """INSERT INTO enterprise_documents(tenant_id, kb_id, doc_id, name) VALUES($1,$2,$3,$4)
               ON CONFLICT (tenant_id, kb_id, doc_id) DO UPDATE SET name=EXCLUDED.name
               WHERE enterprise_documents.name<>EXCLUDED.name""",
            [(*target, item.doc_id, item.name) for item in body.items],
        )
    if body.remove_ids:
        await conn.execute(
            """DELETE FROM enterprise_documents WHERE tenant_id=$1 AND kb_id=$2
               AND doc_id=ANY(CAST($3 AS text[]))""", *target, body.remove_ids,
        )


async def mutable_ids(conn, body, owner, ids, action, actions=None):
    if not owner and action not in (actions if actions is not None else await assigned_actions(conn, body)):
        return []
    rows = await conn.fetch(
        """SELECT doc_id, inherit FROM enterprise_documents WHERE tenant_id=$1 AND kb_id=$2
           AND doc_id=ANY(CAST($3 AS text[]))""", body.tenant_id, body.kb_id, ids,
    )
    return [r["doc_id"] for r in rows if owner or r["inherit"]]


async def document_access(conn, body, owner):
    # Only actual KB grants can be inherited. The FGA viewer projected for a
    # document reader lets the gateway enter this KB, but grants no other document.
    ids = list(dict.fromkeys(body.doc_ids))
    target = (body.tenant_id, body.kb_id)
    read, download = set(), set()
    if not owner:
        actions = await assigned_actions(conn, body)
        if "read" in actions:
            read.add(None)
        if "download" in actions:
            download.add(None)
        grants = await conn.fetch(
            USER_GRANTS + " AND (doc_id IS NULL OR doc_id=ANY(CAST($4 AS text[])))",
            body.tenant_id, body.user_id, body.kb_id, ids,
        )
        for grant in grants:
            read.add(grant["doc_id"])
            if grant["role"] == "reader":
                download.add(grant["doc_id"])
    full = owner or None in read
    restricted = not full or await conn.fetchval(
        """SELECT EXISTS(SELECT 1 FROM enterprise_documents
                          WHERE tenant_id=$1 AND kb_id=$2 AND NOT inherit)
               OR EXISTS(SELECT 1 FROM enterprise_grants
                          WHERE tenant_id=$1 AND kb_id=$2 AND doc_id IS NOT NULL)""",
        *target,
    )
    known = {}
    if ids:
        rows = await conn.fetch(
            """SELECT doc_id, inherit FROM enterprise_documents
               WHERE tenant_id=$1 AND kb_id=$2 AND doc_id=ANY(CAST($3 AS text[]))""", *target, ids,
        )
        known = {row["doc_id"]: row["inherit"] for row in rows}

    def allowed(granted):
        result = []
        for doc in ids:
            if doc not in known:
                continue
            direct = owner or doc in granted
            if direct or (known[doc] and None in granted):
                result.append(doc)
        return result

    return DocumentAccess(
        restricted=bool(restricted or len(known) != len(ids)),
        read=allowed(read), download=allowed(download),
    )
