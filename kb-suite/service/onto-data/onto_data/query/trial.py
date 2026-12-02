"""Trial queries (contract ontology-data/v1 §4.3 ``mapping/test``) and the problems they reveal.

- ``fanout``: one row of the primary table came back as several rows at the same point in time — a join
  key that is not the object's key (all pumps of a station matched by station number);
- ``empty``: nothing came back;
- ``type``: a number attribute got values that are not numbers;
- ``error``: the statement failed.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from onto_kit.errors import ApiError

from ..connectors.base import ConnectorFailure
from ..deps import State
from ..mapping.model import find_object, find_table, is_mapped
from .build import parse_args
from .run import Executed, execute

TRIAL_ROWS = 50
ROWS_SHOWN = 20


def fanout(executed: Executed) -> tuple[int, int, int] | None:
    """(objects, rows, worst repeat) when some object has more than one row per point in time."""
    keys = executed.plan.keys
    if not keys or not executed.rows:
        return None
    time_field = executed.plan.time_field
    groups = Counter(tuple(row.get(k) for k in [*keys, *([time_field] if time_field else [])])
                     for row in executed.rows)
    worst = max(groups.values())
    if worst <= 1:
        return None
    objects = len({tuple(row.get(k) for k in keys) for row in executed.rows})
    return objects, len(executed.rows), worst


def _suspects(mapping: dict[str, Any], key: str, executed: Executed) -> str:
    obj = find_object(mapping, key) or {}
    labels = []
    for name, join in executed.plan.joins.items():
        table = find_table(obj, name) or {}
        if table.get("pick") == "series" or not table.get("order_by"):
            labels.append(f"{table.get('label') or name}按{join.get('label') or '、'.join(join.get('to') or [])}连")
    return "；可能是" + "、".join(labels) if labels else ""


def _not_a_number(value: Any) -> bool:
    return value is not None and not isinstance(value, (int, float))


def problems_of(mapping: dict[str, Any], key: str, executed: Executed) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []
    if not executed.rows:
        problems.append({"kind": "empty", "detail": "没有查到数据"})
    spread = fanout(executed)
    if spread is not None:
        objects, rows, worst = spread
        suspects = _suspects(mapping, key, executed)
        problems.append({"kind": "fanout", "detail": f"{objects} 个{key}对出 {rows} 行，每个重复 {worst} 次{suspects}"})
    for out in executed.plan.visible:
        if out.type != "number":
            continue
        bad = [r.get(out.name) for r in executed.rows if _not_a_number(r.get(out.name))]
        if bad:
            problems.append({"kind": "type", "detail": f"{out.name} 应是数值，查到「{str(bad[0])[:40]}」"})
    return problems


@dataclass
class Sample:
    """One sample for a round of trial queries: per-object filters, a time window, how to say it."""

    filters: dict[str, dict[str, Any]] = field(default_factory=dict)
    time_range: dict[str, str] = field(default_factory=dict)
    label: str = ""
    at: str | None = None


def _summary(key: str, executed: Executed | None, problems: list[dict[str, str]]) -> str:
    if executed is None or not executed.rows:
        return problems[0]["detail"] if problems else "没有查到数据"
    spread = fanout(executed)
    if spread is not None:
        objects, rows, worst = spread
        return f"{objects} 个{key}对出 {rows} 行，每个重复 {worst} 次"
    keys = executed.plan.keys
    objects = len({tuple(r.get(k) for k in keys) for r in executed.rows}) if keys else len(executed.rows)
    tables = 1 + len(executed.plan.joins)
    if objects == len(executed.rows):
        joined = f"，{tables} 张表拼进同一行" if tables > 1 else ""
        return f"{objects} 个{key}各 1 行{joined}"
    return f"{objects} 个{key}，共 {len(executed.rows)} 行"


async def trial(state: State, mapping: dict[str, Any], key: str, sample: dict[str, Any] | None, *,
                user: str | None) -> dict[str, Any]:
    raw = dict(sample or {})
    try:
        args = parse_args({"filters": raw.get("filters") or {}, "time_range": raw.get("time_range") or {}},
                          limit=min(int(raw.get("limit") or TRIAL_ROWS), TRIAL_ROWS))
    except (TypeError, ValueError) as exc:
        raise ApiError("bad_request", "sample 不合法") from exc
    base = {"object": key, "ok": False, "rows": [], "row_count": 0, "columns": [], "elapsed_ms": 0, "query_id": None}
    try:
        executed = await execute(state, mapping, key, args, kind="test", user=user, operation="test")
    except ConnectorFailure as exc:
        problems = [{"kind": "error", "detail": exc.message}]
        return {**base, "summary": exc.message, "problems": problems}
    except ApiError as exc:
        if exc.code == "not_found":
            raise
        problems = [{"kind": "error", "detail": exc.message}]
        return {**base, "summary": exc.message, "problems": problems}
    problems = problems_of(mapping, key, executed)
    columns = [{"name": f.name, "table": f.table} for f in executed.plan.visible]
    rows = executed.visible_rows(mask=True)[:ROWS_SHOWN]
    return {"object": key, "ok": not problems, "rows": rows, "row_count": len(executed.rows),
            "truncated": executed.truncated, "columns": columns, "elapsed_ms": executed.elapsed_ms,
            "query_id": executed.query_id, "statement": executed.plan.statement,
            "summary": _summary(key, executed, problems), "problems": problems}


def applicable(mapping: dict[str, Any], key: str, filters: dict[str, Any]) -> dict[str, Any]:
    """The part of a shared sample's filters that this object can use."""
    obj = find_object(mapping, key) or {}
    own = {a["key"] for a in obj.get("attributes") or [] if is_mapped(a)}
    related = {r["target"] for r in mapping.get("relations") or []
               if r.get("source") == key and (r.get("join") or {}).get("from")}
    out = {}
    for name, value in filters.items():
        target, _, _attr = name.partition(".")
        if name in own or (_attr and target in related):
            out[name] = value
    return out


async def run_trials(state: State, mapping: dict[str, Any], keys: list[str], sample: dict[str, Any] | None, *,
                     user: str | None) -> dict[str, Any]:
    """Trial queries for several objects on one sample (picked here when none is given)."""
    given = dict(sample or {})
    if given.get("filters") or given.get("time_range"):
        shared = given.get("filters") or {}
        per_object = {keys[0]: shared} if len(keys) == 1 else {k: applicable(mapping, k, shared) for k in keys}
        chosen = Sample(filters=per_object,
                        time_range=dict(given.get("time_range") or {}),
                        label="，".join(f"{k} = {v}" for k, v in (given.get("filters") or {}).items()),
                        at=(given.get("time_range") or {}).get("from"))
    else:
        chosen = await pick_sample(state, mapping, keys)
    results = []
    for key in keys:
        one = {"filters": chosen.filters.get(key) or {}, "time_range": chosen.time_range,
               "limit": given.get("limit") or TRIAL_ROWS}
        results.append(await trial(state, mapping, key, one, user=user))
    label = chosen.label
    if len(keys) == 1 and label:
        label = f"{label}的{keys[0]}"
    return {"sample_label": label or None, "sample_at": chosen.at, "results": results}


async def _scalar(state: State, connector_id: str, sql: str) -> dict[str, Any]:
    item = state.store.get_connector(connector_id)
    if item is None:
        return {}
    conn = state.connectors.connection(item)
    try:
        result = await state.connectors.call(connector_id, lambda: conn.run(sql, limit=1))
    except ConnectorFailure:
        return {}
    return result.rows[0] if result.rows else {}


def _sql_literal(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


async def pick_sample(state: State, mapping: dict[str, Any], keys: list[str]) -> Sample:
    """A sample with data for these objects.

    The related object most of them point to (换热站), the value of it the first relation uses most (the
    station with most pumps), and the latest hour of their time series.
    """
    sample = Sample()
    targets: dict[str, list[dict[str, Any]]] = {}
    for rel in mapping.get("relations") or []:
        if rel.get("source") in keys and (rel.get("join") or {}).get("from"):
            targets.setdefault(rel["target"], []).append(rel)
    for target, rels in sorted(targets.items(), key=lambda pair: -len(pair[1])):
        found = await _related_value(state, mapping, target, rels[0])
        if found is not None:
            ident, value, label = found
            for key in keys:
                if key == target:
                    sample.filters[key] = {ident: value}
                elif key in {r.get("source") for r in rels}:
                    sample.filters[key] = {f"{target}.{ident}": value}
            sample.label = label
            break
    at = await _latest_time(state, mapping, keys)
    if at is not None:
        start = dt.datetime.fromisoformat(str(at)).replace(minute=0, second=0, microsecond=0)
        sample.time_range = {"from": start.isoformat(sep=" "), "to": (start + dt.timedelta(hours=1)).isoformat(sep=" ")}
        sample.at = start.isoformat(sep=" ")
    return sample


async def _related_value(state: State, mapping: dict[str, Any], target_key: str,
                         relation: dict[str, Any]) -> tuple[str, Any, str] | None:
    target = find_object(mapping, target_key)
    source = find_object(mapping, relation["source"])
    ident = (target or {}).get("identity")
    if target is None or source is None or not ident:
        return None
    table, column = relation["join"]["from"][0].split(".", 1)
    item = state.store.get_connector(source.get("connector_id") or "")
    if item is None:
        return None
    conn = state.connectors.connection(item)
    col = conn.quote(column)
    row = await _scalar(state, item["id"], f"SELECT {col} AS v, COUNT(*) AS n FROM {conn.qualified(table)} "
                                           f"WHERE {col} IS NOT NULL GROUP BY {col} ORDER BY COUNT(*) DESC, {col}")
    if row.get("v") is None:
        return None
    value = row["v"]
    label = str(value)
    name_attr = next((a for a in target.get("attributes") or [] if is_mapped(a) and "名" in a["key"]), None)
    ident_attr = next((a for a in target.get("attributes") or [] if a["key"] == ident and is_mapped(a)), None)
    if name_attr and ident_attr and name_attr["table"] == ident_attr["table"]:
        target_conn = state.connectors.connection(state.store.get_connector(target["connector_id"]))
        named = await _scalar(state, target["connector_id"],
                              f"SELECT {target_conn.quote(name_attr['column'])} AS v "
                              f"FROM {target_conn.qualified(name_attr['table'])} "
                              f"WHERE {target_conn.quote(ident_attr['column'])} = {_sql_literal(value)}")
        label = str(named.get("v") or label)
    return ident, value, label


async def _latest_time(state: State, mapping: dict[str, Any], keys: list[str]) -> Any:
    latest = None
    for key in keys:
        obj = find_object(mapping, key) or {}
        item = state.store.get_connector(obj.get("connector_id") or "")
        if item is None:
            continue
        conn = state.connectors.connection(item)
        for table in obj.get("tables") or []:
            series = table.get("role") == "primary" or table.get("pick") == "series"
            if not table.get("order_by") or not series:
                continue
            col = conn.quote(table["order_by"])
            row = await _scalar(state, item["id"], f"SELECT MAX({col}) AS t FROM {conn.qualified(table['name'])}")
            value = row.get("t")
            if value is not None and (latest is None or str(value) > str(latest)):
                latest = value
    return latest
