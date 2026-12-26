"""System-owned DA manuals. They never enter the editable library or grant tables."""

from typing import Annotated

from fastapi import HTTPException
from pydantic import Field, model_validator

from .enterprise_schemas import DocumentAccess, Name
from .schemas import Identifier, Input


# This registry belongs to the enterprise store only. A previous version remains
# registered for rollback, but is never returned by the live projection.
async def initialize(conn):
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS enterprise_manuals (
            tenant_id text NOT NULL REFERENCES enterprise_tenants,
            digest text NOT NULL, kb_id text PRIMARY KEY CHECK (starts_with(kb_id,'dap_')),
            active boolean NOT NULL DEFAULT FALSE,
            UNIQUE (tenant_id,digest)
        )""")
    await conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS enterprise_one_active_manual
        ON enterprise_manuals(tenant_id) WHERE active""")
    await conn.execute("""
        CREATE TABLE IF NOT EXISTS enterprise_manual_documents (
            kb_id text NOT NULL REFERENCES enterprise_manuals,
            doc_id text PRIMARY KEY CHECK (starts_with(doc_id,'dap_')),
            name text NOT NULL, UNIQUE (kb_id,name)
        )""")


Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
DaId = Annotated[str, Field(max_length=200, pattern=r"^dap_[A-Za-z0-9._:-]+$")]


class Inventory(Input):
    digest: Digest
    refresh: bool = False


class Manual(Input):
    tenant_id: Identifier
    kb_id: DaId
    documents: dict[DaId, Name] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def distinct_files(self):
        names = set(self.documents.values())
        if len(names) != len(self.documents) or any(not name.endswith(".md") for name in names):
            raise ValueError("Expected distinct Markdown chapters")
        return self


class Publication(Input):
    digest: Digest
    previous: Digest | None
    items: list[Manual] = Field(min_length=1)


async def add_organizations(service, groups):
    async with service.store.read() as (conn, _):
        existing = await conn.fetch("SELECT tenant_id FROM enterprise_tenants")
    missing = groups.difference(row["tenant_id"] for row in existing)
    if not missing:
        return
    async with service.store.write(sync_edges=False) as conn:
        for tenant in sorted(missing):
            await conn.execute(
                "INSERT INTO enterprise_tenants(tenant_id,group_id) VALUES($1,$1) ON CONFLICT DO NOTHING",
                tenant,
            )
            await service.ensure_defaults(conn, tenant)


async def active_id(conn, tenant):
    return await conn.fetchval(
        "SELECT kb_id FROM enterprise_manuals WHERE tenant_id=$1 AND active", tenant,
    )


async def inventory(conn, digest):
    previous = await conn.fetchval("SELECT digest FROM enterprise_manuals WHERE active LIMIT 1")
    rows = await conn.fetch(
        """SELECT t.tenant_id, m.kb_id, m.active FROM enterprise_tenants t LEFT JOIN enterprise_manuals m
           ON t.tenant_id=m.tenant_id AND m.digest=$1 ORDER BY t.tenant_id""", digest,
    )
    return {"previous": previous, "items": [dict(row) for row in rows]}


async def documents(conn, kb_id):
    rows = await conn.fetch("SELECT doc_id,name FROM enterprise_manual_documents WHERE kb_id=$1", kb_id)
    return {row["doc_id"]: row["name"] for row in rows}


async def check_documents(conn, body):
    known = await documents(conn, body.kb_id)
    allowed = [doc for doc in dict.fromkeys(body.doc_ids) if doc in known]
    return DocumentAccess(read=allowed, download=allowed, restricted=len(allowed) != len(set(body.doc_ids)))


async def verify_metadata(conn, body):
    known = await documents(conn, body.kb_id)
    if body.remove_ids or any(known.get(item.doc_id) != item.name for item in body.items):
        raise HTTPException(403, "manual inventory is immutable")


async def reserve(conn, digest, item):
    existing = await conn.fetchrow(
        "SELECT tenant_id,digest FROM enterprise_manuals WHERE kb_id=$1", item.kb_id,
    )
    if existing:
        if (existing["tenant_id"] != item.tenant_id or existing["digest"] != digest
                or await documents(conn, item.kb_id) != item.documents):
            raise HTTPException(409, "manual ownership or content conflict")
        return
    if (await conn.fetchval("SELECT 1 FROM enterprise_kbs WHERE kb_id=$1", item.kb_id)
            or await conn.fetchval("SELECT 1 FROM enterprise_documents WHERE doc_id=ANY($1::text[])",
                                   list(item.documents))
            or await conn.fetchval("SELECT 1 FROM enterprise_manual_documents WHERE doc_id=ANY($1::text[])",
                                   list(item.documents))):
        raise HTTPException(409, "manual resource already registered")
    await conn.execute(
        "INSERT INTO enterprise_manuals(tenant_id,digest,kb_id) VALUES($1,$2,$3)",
        item.tenant_id, digest, item.kb_id,
    )
    await conn.executemany(
        "INSERT INTO enterprise_manual_documents(kb_id,doc_id,name) VALUES($1,$2,$3)",
        [(item.kb_id, doc, name) for doc, name in item.documents.items()],
    )


async def extend_release(store, digest, item):
    """Add one organization to a live release without rebuilding other tenants' grants."""
    async with store.write(tenant_id=item.tenant_id) as conn:
        reference = await conn.fetchval(
            "SELECT kb_id FROM enterprise_manuals WHERE digest=$1 AND active LIMIT 1", digest,
        )
        known = await conn.fetchval("SELECT 1 FROM enterprise_tenants WHERE tenant_id=$1", item.tenant_id)
        if not reference or not known or await active_id(conn, item.tenant_id) not in (None, item.kb_id):
            raise HTTPException(409, "manual deployment changed")
        if set(item.documents.values()) != set((await documents(conn, reference)).values()):
            raise HTTPException(409, "inconsistent manual release")
        await reserve(conn, digest, item)
        await conn.execute("UPDATE enterprise_manuals SET active=TRUE WHERE kb_id=$1", item.kb_id)


async def publish(store, body):
    """Only additions to the current release may be published independently."""
    if body.previous == body.digest and len(body.items) == 1:
        await extend_release(store, body.digest, body.items[0])
        return
    async with store.write() as conn:
        current = await inventory(conn, body.digest)
        expected = {item["tenant_id"]: item["kb_id"] for item in current["items"]}
        if (current["previous"] != body.previous or len(expected) != len(body.items)
                or set(expected) != {item.tenant_id for item in body.items}):
            raise HTTPException(409, "manual deployment changed")
        names = set(body.items[0].documents.values())
        for item in body.items:
            if expected[item.tenant_id] not in (None, item.kb_id) or set(item.documents.values()) != names:
                raise HTTPException(409, "inconsistent manual release")
            await reserve(conn, body.digest, item)
        await conn.execute("UPDATE enterprise_manuals SET active=FALSE WHERE active AND digest<>$1", body.digest)
        await conn.execute("UPDATE enterprise_manuals SET active=TRUE WHERE NOT active AND digest=$1", body.digest)


async def reader_rows(conn, tenant_id, kb_id):
    return await conn.fetch(
        """SELECT m.tenant_id,m.kb_id,a.user_id FROM enterprise_manuals m
           JOIN enterprise_active_members a USING (tenant_id)
           WHERE m.active AND (CAST($1 AS text) IS NULL OR m.tenant_id=$1)
             AND (CAST($2 AS text) IS NULL OR m.kb_id=$2)""", tenant_id, kb_id,
    )
