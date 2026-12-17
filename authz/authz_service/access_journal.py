import logging
from datetime import datetime, timedelta

from fastapi import HTTPException
from pydantic import AwareDatetime, TypeAdapter, ValidationError

from .store import DB_ERRORS

logger = logging.getLogger(__name__)
CURSOR_TIME = TypeAdapter(AwareDatetime)
PAGE_COLUMNS = {
    "access_log": """id, created_at, caller, subject_type, subject_id, actor_type, actor_id, action,
                     endpoint, resource_type, resource_id, decision, result_count, result_ids, request_id,
                     operation, mode, client, trace, participant""",
    "audit_log": "id, created_at, caller, actor, operation, object, detail",
}


class Logs:
    def __init__(self, pool, *, required: bool, days: int):
        self.pool = pool
        self.required = required
        self.days = days

    async def record(self, caller, endpoint, items, decisions=(), *, result_ids=None):
        rows = []
        for index, item in enumerate(items):
            context = item.context
            rows.append({
                "caller": caller.name,
                "subject_type": item.subject.type,
                "subject_id": item.subject.id,
                "actor_type": item.actor.type if item.actor else None,
                "actor_id": item.actor.id if item.actor else None,
                "action": item.action.name.replace("\x00", "\ufffd"),
                "endpoint": endpoint,
                "resource_type": item.resource.type,
                "resource_id": item.resource.id if result_ids is None else None,
                "decision": decisions[index] if result_ids is None else None,
                "result_count": len(result_ids) if result_ids is not None else None,
                "result_ids": result_ids,
                "request_id": context.request_id if context else None,
                "operation": context.operation if context else None,
                "mode": context.mode if context else None,
                "client": context.client if context else caller.name,
                "trace": context.trace if context else None,
                "participant": context.participant if context else None,
            })
            if context and context.tenant_id:
                rows[-1].update(tenant_id=context.tenant_id, group_id=context.group_id)
        if not rows:
            return
        await self._insert(rows)

    async def record_unauthenticated(self, caller, item):
        context = item.context
        client = context.client if context and context.client else caller.name
        row = {
            "caller": caller.name,
            "subject_type": "client",
            "subject_id": client,
            "actor_type": None,
            "actor_id": None,
            "action": item.action.name.replace("\x00", "�"),
            "endpoint": "unauthenticated",
            "resource_type": item.resource.type if item.resource else "kb",
            "resource_id": item.resource.id if item.resource else None,
            "decision": False,
            "result_count": None,
            "result_ids": None,
            "request_id": context.request_id if context else None,
            "operation": context.operation if context else None,
            "mode": context.mode if context else None,
            "client": client,
            "trace": context.trace if context else None,
            "participant": context.participant if context else None,
        }
        await self._insert([row])

    async def _insert(self, rows):
        try:
            await self.pool.execute(
                """INSERT INTO access_log (
                       caller, subject_type, subject_id, actor_type, actor_id, action, endpoint,
                       resource_type, resource_id, decision, result_count, result_ids,
                       request_id, operation, mode, client, trace, participant, tenant_id, group_id
                   ) SELECT * FROM jsonb_to_recordset(CAST($1 AS jsonb)) AS row (
                       caller text, subject_type text, subject_id text, actor_type text, actor_id text,
                       action text, endpoint text, resource_type text, resource_id text, decision boolean,
                       result_count integer, result_ids text[], request_id text, operation text, mode text, client text,
                       trace text, participant text, tenant_id text, group_id text
                   )""",
                rows,
            )
        except DB_ERRORS:
            logger.warning("access log write failed")
            if self.required:
                raise HTTPException(503, "access log unavailable") from None

    async def unresolved(self, caller, reason):
        await self.pool.execute(
            """INSERT INTO audit_log(caller, operation, object, result)
               VALUES($1, $2, 'unresolved', 'denied')""", caller, reason,
        )

    async def engine_failure(self, caller, endpoint, items):
        rows = []
        for item in items:
            rows.append((
                caller, item.subject.id, f"access.{endpoint}.{item.action.name}".replace("\x00", "�"),
                item.context.tenant_id, getattr(item.resource, "id", None) if item.resource.type == "kb" else None,
                item.context.request_id, item.context.trace,
            ))
        await self.pool.executemany(
            """INSERT INTO audit_log(caller, actor, operation, object, tenant_id, group_id,
                                     kb_id, request_id, trace, result, status_code)
               VALUES($1,$2,$3,COALESCE($5,$4),$4,$4,$5,$6,$7,'error',503)""",
            rows,
        )

    async def prune(self):
        await self.pool.execute("DELETE FROM access_log WHERE created_at < now() - $1::interval", timedelta(days=self.days))

    async def access_page(
        self, *, subject, resource, action, decision, endpoint, request_id, operation, exclude_operation, trace=None,
        **page
    ):
        return await self._page("access_log", (
            ("subject_id = {}", subject),
            ("(resource_id = {} OR result_ids @> ARRAY[{}]::text[])", resource),
            ("action = {}", action),
            ("decision = {}", decision),
            ("endpoint = {}", endpoint),
            ("request_id = {}", request_id),
            ("operation = {}", operation),
            ("operation IS DISTINCT FROM {}", exclude_operation),
            ("trace = {}", trace),
        ), **page)

    async def audit_page(self, *, caller, actor, actor_only=False, operation, object, **page):
        filters = [
            ("caller = {}", caller),
            ("actor = {}", actor),
            ("operation = {}", operation),
            ("object = {}", object),
        ]
        if actor_only:
            filters.append(("actor IS NOT NULL", True))
        return await self._page("audit_log", filters, **page)

    async def record_audit_event(self, caller, *, actor: str, operation: str, object: str, detail: dict | None = None):
        row = await self.pool.fetchrow(
            """INSERT INTO audit_log(caller, actor, operation, object, detail)
               VALUES($1, $2, $3, $4, $5)
               RETURNING id, created_at, caller, actor, operation, object, detail""",
            caller.name,
            actor,
            operation,
            object,
            detail,
        )
        return dict(row)

    async def _page(self, table, filters, *, start, end, cursor, limit):
        if start is not None and end is not None and start >= end:
            raise HTTPException(422, "start must be before end")
        conditions, values = [], []
        for condition, value in (*filters, ("created_at >= {}", start), ("created_at < {}", end)):
            if value is not None:
                if "{}" in condition:
                    values.append(value)
                    parameter = f"${len(values)}"
                    conditions.append(condition.replace("{}", parameter))
                elif value:
                    conditions.append(condition)
        if cursor is not None:
            cursor_date, row_id = decode_cursor(cursor)
            conditions.append(f"(created_at, id) < (${len(values) + 1}, ${len(values) + 2})")
            values.extend((cursor_date, row_id))
        where = " AND ".join(conditions) or "TRUE"
        values.append(limit + 1)
        rows = await self.pool.fetch(
            f"SELECT {PAGE_COLUMNS[table]} FROM {table} WHERE {where} "
            f"ORDER BY created_at DESC, id DESC LIMIT ${len(values)}",
            *values,
        )
        items = [dict(row) for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = f"{last['created_at'].isoformat()}_{last['id']}"
        return {"items": items, "next_cursor": next_cursor}


def decode_cursor(value: str) -> tuple[datetime, int]:
    try:
        date, row_id = value.rsplit("_", 1)
        parsed = datetime.fromisoformat(date)
        identifier = int(row_id)
        if 0 < identifier < 2**63:
            return CURSOR_TIME.validate_python(parsed), identifier
    except (ValueError, ValidationError):
        pass
    raise HTTPException(422, "invalid log cursor")
