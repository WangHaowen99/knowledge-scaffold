"""The consumer's ``api_gateway`` 1.0 protocol (contract ontology-data/v1 §6).

How the consumer uses it (agent-solution ``api_gateway/operation_planner.py``, ``mapping_resolver.py``,
``entity_preflight.py``, ``business_data_search.py`` and ``providers/api_gateway.py``), and what follows for
this module:
- it plans from the user's latest message, not from the ``query`` the model writes for ``business_data_search``
  (the model's text is used only when there is no user message). For kb-suite that message is
  consumer-adapter's rendered request: the host's instructions, the question, then the knowledge-base passages;
- the fields asked for are the field names found in that message (none → ``ENTITY_FIELD_MISMATCH``); the
  operation is the one whose ``output_fields`` (field names, as strings) contain them all, and it must be the
  only one — so each resource has exactly one operation, ``query``, listing every mapped attribute;
- only ``input_schema.required`` parameters are filled, each by its ``x-extractor`` pattern with exactly one
  candidate — so the one required parameter ``q`` is the question cut out of that message (``Q_PATTERN``),
  and onto-data turns it into conditions itself (``query/understand.py``);
- the catalog needs ``protocol_version == "1.0"``, the ``profile`` echoed, a non-empty ``revision``, unique
  resource and operation ids, ``input_schema`` an object with ``required`` a list and ``properties`` an
  object, and a non-empty ``output_fields`` list;
- a query answer needs ``protocol_version == "1.0"``, ``status == "succeeded"``, ``request_id`` echoed,
  ``data.schema`` a list of unique named fields, every row's keys within the schema,
  ``metadata.config_revision`` equal to the request's ``catalog_revision``, ``metadata.row_count`` equal to
  the number of rows, ``page.truncated`` a bool and ``page.next_cursor`` a string or null. Failures keep
  ``protocol_version`` and carry ``status: "failed"`` and ``error.code`` (``revision_mismatch``, HTTP 409,
  makes the consumer refresh the catalog and retry);
- every field asked for must be in ``data.schema`` — and passages name fields the question doesn't — so the
  schema always lists every attribute, a total included (``query/build.py``).
"""

from __future__ import annotations

import json
import time
from typing import Any

from onto_kit.errors import ApiError

from .connectors.base import ConnectorFailure
from .connectors.sensitive import is_sensitive
from .connectors.sql import dialect_of
from .deps import State
from .mapping.model import configured, find_object, is_mapped
from .mapping.service import Mappings
from .query.build import Args
from .query.run import execute, graph_item
from .query.understand import Field_, now_local, understand
from .vendor.dataswarm.dialect_registry import OTHER, TEXT, logical_type

PROTOCOL = "1.0"
OPERATION = "query"
MAX_Q = 2000
# consumer-adapter's request layout (consumer-agent/v1 §5): ``【回答要求】\n<instructions>\n\n【问题】\n<question>``,
# then ``\n\n---\n以下是从知识库检索到的参考资料…`` and the passages. ``q`` is the question alone: what follows the
# first 「【问题】」 line ahead of the passages, up to the passages or the end; a message without that line
# (a question typed straight into the consumer) counts from the start. Instructions and passages stay out of
# ``q`` (passages name other stations and dates), and a long request still yields exactly one candidate.
_PASSAGES = r"\n\n---\n以下是从知识库检索到的参考资料"
Q_PATTERN = (rf"\A(?:(?:(?!{_PASSAGES})[\s\S])*?(?:\A|\n)【问题】\n)?"
             rf"(?P<value>[\s\S]{{1,{MAX_Q}}}?)(?={_PASSAGES}|\Z)")
Q_SCHEMA = {"type": "object", "required": ["q"], "additionalProperties": False,
            "properties": {"q": {"type": "string", "maxLength": MAX_Q,
                                 "description": "用户问题原文，含对象标识、相关对象、时间范围",
                                 "x-extractor": {"pattern": Q_PATTERN, "group": "value"}}}}
VALUES_TTL_S = 300.0
MAX_VALUES = 1000


def split_profile(profile: str) -> tuple[str, str]:
    package_id, sep, version = (profile or "").partition("@")
    if not sep or not package_id or not version:
        raise ApiError("bad_request", "profile 要写成 <包 ID>@<版本>")
    return package_id, version


def revision_of(mapping: dict[str, Any]) -> str:
    return f"r{int(mapping.get('rev') or 0)}"


def _operation(key: str, fields: list[str]) -> dict[str, Any]:
    return {"id": OPERATION, "title": f"按问题查询{key}", "input_schema": json.loads(json.dumps(Q_SCHEMA)),
            "output_fields": fields}


def _resource(mapping: dict[str, Any], obj: dict[str, Any]) -> dict[str, Any] | None:
    fields = [a["key"] for a in obj.get("attributes") or [] if is_mapped(a)]
    if not fields:
        return None
    defn = (mapping.get("defs") or {}).get(obj["key"]) or {}
    return {"id": obj["key"], "title": defn.get("title") or obj["key"], "description": defn.get("summary") or "",
            "operations": [_operation(obj["key"], fields)]}


def _graph_resource(key: str, item: dict[str, Any]) -> dict[str, Any] | None:
    props = item.get("properties") or {name: name for name in item.get("fields") or []}
    if not props:
        return None
    return {"id": key, "title": key, "description": f"图数据库节点 {item.get('target')}",
            "operations": [_operation(key, list(props))]}


def catalog(profile: str, mapping: dict[str, Any]) -> dict[str, Any]:
    resources = []
    seen: set[str] = set()
    for obj in mapping.get("objects") or []:
        if obj.get("removed") or not configured(obj):
            continue
        resource = _resource(mapping, obj)
        if resource is not None:
            resources.append(resource)
            seen.add(obj["key"])
    for group in mapping.get("graph") or []:
        for item in group.get("items") or []:
            usable = item.get("kind") == "node" and not item.get("part") and item.get("object") not in seen
            resource = _graph_resource(item["object"], item) if usable else None
            if resource is not None:
                resources.append(resource)
                seen.add(item["object"])
    return {"protocol_version": PROTOCOL, "profile": profile, "revision": revision_of(mapping),
            "resources": resources}


def failure(request_id: str, code: str, message: str, *, retryable: bool = False, status: int = 400) -> ApiError:
    error = ApiError(code, message, status=status)
    error.gateway_body = {"protocol_version": PROTOCOL, "status": "failed", "request_id": request_id,
                          "error": {"code": code, "message": message, "retryable": retryable}}
    return error


def _cursor(value: Any) -> int:
    if value in (None, ""):
        return 0
    try:
        return max(0, int(str(value).removeprefix("o:")))
    except ValueError:
        return 0


def value_loader(state: State) -> Any:
    """Distinct values of a text column, cached five minutes; ``None`` for other or sensitive columns."""

    async def load(f: Field_) -> list[str] | None:
        item = state.store.get_connector(f.connector_id)
        if item is None:
            return None
        cache_key = (f.connector_id, f.table, f.column)
        cached = state.values.get(cache_key)
        if cached is not None and time.monotonic() - cached[0] < VALUES_TTL_S:
            return cached[1]
        schema = await state.schema(item)
        table = next((t for t in schema.get("tables") or [] if t["name"] == f.table), None)
        column = next((c for c in (table or {}).get("columns") or [] if c["name"] == f.column), None)
        conn = state.connectors.connection(item)
        if column is None or is_sensitive(column["name"], column.get("comment")):
            return None
        try:
            kind = logical_type(dialect_of(conn.source.type), column.get("type") or "")
        except ValueError:
            kind = OTHER
        if kind not in (TEXT, OTHER):
            return None
        col = conn.quote(f.column)
        sql = f"SELECT DISTINCT {col} AS v FROM {conn.qualified(f.table)} WHERE {col} IS NOT NULL ORDER BY {col}"
        try:
            result = await state.connectors.call(item["id"], lambda: conn.run(sql, limit=MAX_VALUES))
        except ConnectorFailure:
            return None
        values = [str(r["v"]) for r in result.rows if r.get("v") not in (None, "")]
        state.values[cache_key] = (time.monotonic(), values)
        return values

    return load


async def query(state: State, body: dict[str, Any]) -> dict[str, Any]:
    request_id = str(body.get("request_id") or "")
    if body.get("protocol_version") != PROTOCOL:
        raise failure(request_id, "unsupported_protocol", "只支持协议 1.0")
    if not request_id:
        raise failure(request_id, "bad_request", "缺少 request_id")
    profile = str(body.get("profile") or "")
    try:
        package_id, version = split_profile(profile)
    except ApiError as exc:
        raise failure(request_id, "bad_request", exc.message) from exc
    mapping = await Mappings(state).load(package_id, version, None)
    current = revision_of(mapping)
    if str(body.get("catalog_revision") or "") != current:
        raise failure(request_id, "revision_mismatch", f"目录已更新到 {current}", status=409)
    resource = str(body.get("resource") or "")
    if str(body.get("operation") or "") != OPERATION:
        raise failure(request_id, "unknown_operation", f"资源只有操作 {OPERATION}")
    obj = find_object(mapping, resource)
    known = (obj is not None and configured(obj) and not obj.get("removed")) or graph_item(mapping, resource)
    if not known:
        raise failure(request_id, "unknown_resource", f"没有资源「{resource}」", status=404)
    arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
    q = arguments.get("q")
    if not isinstance(q, str) or not q.strip() or len(q) > MAX_Q:
        raise failure(request_id, "invalid_arguments", "arguments.q 要是 1 到 2000 字的查询原文")
    page = body.get("page") if isinstance(body.get("page"), dict) else {}
    try:
        limit = max(1, min(int(page.get("limit") or 100), state.settings.max_rows))
    except (TypeError, ValueError) as exc:
        raise failure(request_id, "invalid_arguments", "page.limit 要是正整数") from exc
    parsed = await understand(q, mapping, resource, load_values=value_loader(state), llm=state.llm, now=now_local(),
                              model_timeout_s=state.settings.llm_query_timeout_s)
    if parsed.unresolved:
        # rather than drop the condition and answer for everything
        blocked = unreachable(mapping, resource, parsed.unresolved)
        if blocked:
            names = "、".join(f"「{key}」" for key in blocked)
            raise failure(request_id, "no_match", f"按{'、'.join(parsed.unresolved)}查「{resource}」要经过{names}，"
                          f"{names}还没配好数据；先在本体包的数据源里配上再查", status=404)
        raise failure(request_id, "no_match", f"「{resource}」的数据里没有找到{'、'.join(parsed.unresolved)}对应的记录；"
                      "请用库里的名称或编号再查", status=404)
    args = Args(filters=parsed.filters, time_from=parsed.time_from, time_to=parsed.time_to,
                aggregate=parsed.aggregate, group_by=parsed.group_by, measures=tuple(parsed.measures), limit=limit,
                offset=_cursor(page.get("cursor")))
    try:
        executed = await execute(state, mapping, resource, args, kind="gateway", request_id=request_id,
                                 profile=profile, operation=OPERATION,
                                 extra={"q": q, "parsed": parsed.as_dict(), "filters": parsed.summary()})
    except ConnectorFailure as exc:
        raise failure(request_id, "query_failed", exc.message, retryable=True, status=502) from exc
    except ApiError as exc:
        raise failure(request_id, "invalid_arguments", exc.message) from exc
    rows, truncated = _fit(executed.visible_rows(mask=False), executed.truncated, state.settings.max_response_bytes)
    next_cursor = f"o:{args.offset + len(rows)}" if truncated else None
    return {"protocol_version": PROTOCOL, "status": "succeeded", "request_id": request_id,
            "data": {"schema": [f.schema() for f in executed.plan.visible], "rows": rows},
            "metadata": {"config_revision": current, "row_count": len(rows), "query_id": executed.query_id,
                         "filters": parsed.summary(), "connector": executed.connector["name"],
                         "elapsed_ms": executed.elapsed_ms},
            "page": {"truncated": truncated, "next_cursor": next_cursor}}


def unreachable(mapping: dict[str, Any], resource: str, refs: list[str]) -> list[str]:
    """The objects numbered references name (「3 号站」 → the object whose name ends in 站) that ``resource`` cannot
    be filtered by yet: the object has no mapping, or the relation to it has no join. Then the reference was not
    「not in the data」 but 「not reachable」, and the user can fix that."""
    joined = {rel.get("target") for rel in mapping.get("relations") or []
              if rel.get("source") == resource and (rel.get("join") or {}).get("to")}
    found: list[str] = []
    for ref in refs:
        noun = ref[-1:]
        for key, defn in (mapping.get("defs") or {}).items():
            names = [key, defn.get("title"), *(defn.get("aliases") or [])]
            if key == resource or not noun or not any(str(name or "").endswith(noun) for name in names):
                continue
            obj = find_object(mapping, key)
            ready = obj is not None and configured(obj) and not obj.get("removed") and key in joined
            if not ready and key not in found:
                found.append(key)
    return found


def _fit(rows: list[dict[str, Any]], truncated: bool, max_bytes: int) -> tuple[list[dict[str, Any]], bool]:
    """Drop rows from the end until the response stays under ``max_bytes`` (4 MB) with room for the envelope."""
    budget = max_bytes - 16 * 1024
    size = 0
    for index, row in enumerate(rows):
        size += len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 1
        if size > budget:
            return rows[:index], True
    return rows, truncated
