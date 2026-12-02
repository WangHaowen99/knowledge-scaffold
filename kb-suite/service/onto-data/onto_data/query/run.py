"""Run an object's mapped query and log it (contract ontology-data/v1 §6.2, §7).

Trial queries and data gateway queries go through this same code, so what the data source page tests
is what the consumer gets.
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any

from onto_kit.errors import ApiError

from ..connectors.base import ConnectorFailure
from ..connectors.sensitive import MASK, is_sensitive
from ..connectors.sql import dialect_of
from ..deps import State
from ..mapping.model import find_object, primary_table
from .build import Args, Plan, build_cypher, render_cypher_for_log, sql_for

LOG_ROWS = 50
LOG_CELL = 200


@dataclass
class Executed:
    plan: Plan
    rows: list[dict[str, Any]]
    truncated: bool
    elapsed_ms: int
    query_id: str
    connector: dict[str, Any]
    masked: set[str]

    def visible_rows(self, *, mask: bool) -> list[dict[str, Any]]:
        names = [f.name for f in self.plan.visible]
        out = []
        for row in self.rows:
            item = {n: row.get(n) for n in names}
            if mask:
                item = {k: (MASK if k in self.masked and v is not None else v) for k, v in item.items()}
            out.append(item)
        return out


def new_query_id() -> str:
    return "q_" + secrets.token_hex(8)


def graph_item(mapping: dict[str, Any], key: str) -> tuple[str, dict[str, Any]] | None:
    for group in mapping.get("graph") or []:
        for item in group.get("items") or []:
            if item.get("object") == key and item.get("kind") == "node" and not item.get("part"):
                return group["connector_id"], item
    return None


async def plan_for(state: State, mapping: dict[str, Any], key: str, args: Args) -> tuple[Plan, dict[str, Any], Any]:
    obj = find_object(mapping, key)
    if obj is not None and primary_table(obj) is not None and not obj.get("removed"):
        item = state.connectors.get(obj["connector_id"])
        conn = state.connectors.connection(item)
        schema = await state.schema(item)
        types = {(t["name"], c["name"]): c.get("type") or "" for t in schema.get("tables") or []
                 for c in t.get("columns") or []}
        plan = sql_for(mapping, obj, args, dialect=dialect_of(conn.source.type), schema=_schema_of(conn),
                       column_types=types)
        return plan, item, conn
    found = graph_item(mapping, key)
    if found is None:
        raise ApiError("not_found", f"对象「{key}」没有映射")
    item = state.connectors.get(found[0])
    return build_cypher(key, found[1], args, found[0]), item, state.connectors.connection(item)


def _schema_of(conn: Any) -> str | None:
    schema = getattr(conn, "schema_name", None)
    return schema if getattr(conn.source, "type", "") != "sqlite" else None


def sensitive_fields(mapping: dict[str, Any], key: str, schema: dict[str, Any] | None) -> set[str]:
    obj = find_object(mapping, key)
    if obj is None or not schema:
        return set()
    comments = {(t["name"], c["name"]): c.get("comment") or "" for t in schema.get("tables") or []
                for c in t.get("columns") or []}
    out = set()
    for attr in obj.get("attributes") or []:
        if attr.get("column") and is_sensitive(attr["column"], comments.get((attr.get("table"), attr["column"]))):
            out.add(attr["key"])
    return out


async def execute(state: State, mapping: dict[str, Any], key: str, args: Args, *, kind: str,
                  user: str | None = None, request_id: str | None = None, profile: str | None = None,
                  operation: str = "query", extra: dict[str, Any] | None = None) -> Executed:
    plan, item, conn = await plan_for(state, mapping, key, args)
    query_id = new_query_id()
    started = time.monotonic()
    error = None
    try:
        if plan.language == "sql":
            result = await state.connectors.call(item["id"], lambda: conn.run(plan.statement, limit=args.limit))
        else:
            result = await state.connectors.call(item["id"], lambda: conn.run(plan.statement, plan.params,
                                                                                limit=args.limit))
    except ConnectorFailure as exc:
        error = exc
        result = None
    elapsed = int((time.monotonic() - started) * 1000)
    schema = state.cached_schema(item["id"])
    masked = sensitive_fields(mapping, key, schema)
    executed = Executed(plan, result.rows if result else [], bool(result and result.truncated), elapsed, query_id,
                        {"id": item["id"], "name": item["name"], "type": item["type"]}, masked)
    _log(state, executed, kind=kind, user=user, request_id=request_id, profile=profile, mapping=mapping,
         operation=operation, error=error, extra=extra)
    if error is not None:
        raise error
    return executed


def _cell(value: Any) -> Any:
    if isinstance(value, str) and len(value) > LOG_CELL:
        return value[:LOG_CELL] + "…"
    if isinstance(value, (list, dict)):
        text = json.dumps(value, ensure_ascii=False)
        return text if len(text) <= LOG_CELL else text[:LOG_CELL] + "…"
    return value


def _log(state: State, executed: Executed, *, kind: str, user: str | None, request_id: str | None,
         profile: str | None, mapping: dict[str, Any], operation: str, error: ConnectorFailure | None,
         extra: dict[str, Any] | None = None) -> None:
    plan = executed.plan
    text = plan.statement if plan.language == "sql" else render_cypher_for_log(plan)
    rows = [{k: _cell(v) for k, v in row.items()} for row in executed.visible_rows(mask=True)[:LOG_ROWS]]
    now = time.time()
    entry = {"query_id": executed.query_id, "request_id": request_id, "kind": kind, "profile": profile,
             "package_id": mapping.get("package_id"), "version": mapping.get("version"), "resource": plan.object,
             "operation": operation, "connector": executed.connector,
             "statements": [{"language": plan.language, "text": text}],
             "columns": [f.schema() for f in plan.visible], "rows": rows, "row_count": len(executed.rows),
             "elapsed_ms": executed.elapsed_ms, "account": "readonly",
             "at": dt.datetime.fromtimestamp(now, dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
             "at_ts": now, "user": user, "revision": f"r{mapping.get('rev', 0)}"}
    entry.update(extra or {})
    if error is not None:
        entry["error"] = error.message
    state.store.add_query(entry)


def public_log(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if k not in ("at_ts", "user", "kind")}
