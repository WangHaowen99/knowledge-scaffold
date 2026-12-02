"""Connector routes (contract ontology-data/v1 §3)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import Response

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from ..autofill import autofill
from ..connectors import kinds
from ..connectors.base import ConnectorFailure, Source
from ..connectors.sensitive import MASK, sensitive_columns
from ..connectors.service import new_id
from ..deps import MANAGE, READ, State, actor, caller_of, is_admin, state_of
from ..mapping.model import connectors_used
from ..mapping.service import Mappings

router = APIRouter()


def _used_by(state: State) -> dict[str, list[dict[str, Any]]]:
    latest: dict[str, dict[str, Any]] = {}
    for mapping in state.store.iter_mappings():
        latest[mapping["package_id"]] = mapping
    out: dict[str, list[dict[str, Any]]] = {}
    for package_id, mapping in latest.items():
        for cid, _tables in connectors_used(mapping).items():
            objects = {o["key"] for o in mapping.get("objects") or [] if o.get("connector_id") == cid}
            for group in mapping.get("graph") or []:
                if group.get("connector_id") == cid:
                    objects.update(i["object"] for i in group.get("items") or [])
            out.setdefault(cid, []).append({"package_id": package_id, "name": state.store.package_name(package_id),
                                            "version": mapping["version"], "objects_mapped": len(objects)})
    return out


async def _orphans_using(state: State, cid: str) -> list[str]:
    """The packages whose mappings use the connector, when onto-hub has deleted every one of them.

    Mappings of a deleted package are left over (onto-hub could not reach onto-data when it deleted it); they
    must not keep the connector. Any package onto-hub still has, or cannot vouch for, refuses with 409.
    """
    blocking: dict[str, str] = {}
    for mapping in state.store.iter_mappings():
        if cid in connectors_used(mapping):
            blocking.setdefault(mapping["package_id"], mapping["version"])
    for package_id, version in blocking.items():
        try:
            gone = await state.hub.package_gone(package_id)
        except ApiError as exc:
            raise ApiError("conflict", "用到这个连接器的本体包暂时无法向 onto-hub 确认是否已删除，稍后再试",
                           package_id=package_id, version=version) from exc
        if not gone:
            raise ApiError("conflict", "有本体包的映射用到这个连接器，先改掉映射再删除",
                           package_id=package_id, version=version)
    return list(blocking)


def _may_change(caller: Caller, item: dict[str, Any]) -> None:
    owner = (item.get("created_by") or {}).get("id")
    if not is_admin(caller) and (not caller.user or caller.user != owner):
        raise ApiError("forbidden", "只有连接器的创建者或租户管理员能改它")


@router.get("/v1/connector-types")
async def connector_types(caller: Caller = Depends(caller_of)) -> list[dict[str, Any]]:
    caller.require(READ)
    return kinds.public_types()


@router.get("/v1/connectors")
async def list_connectors(request: Request, caller: Caller = Depends(caller_of)) -> list[dict[str, Any]]:
    caller.require(READ)
    state = state_of(request)
    used = _used_by(state)
    return [state.connectors.public(i, used.get(i["id"])) for i in state.store.list_connectors(caller.tenant)]


@router.get("/v1/connectors/{cid}")
async def get_connector(cid: str, request: Request, caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(READ)
    state = state_of(request)
    return state.connectors.public(state.connectors.get(cid, caller.tenant), _used_by(state).get(cid))


@router.post("/v1/connectors", status_code=201)
async def create_connector(request: Request, body: dict[str, Any] = Body(...),
                           caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(MANAGE)
    caller.require_user()
    state = state_of(request)
    type_name = str(body.get("type") or "")
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 100:
        raise ApiError("bad_request", "名称要填，最多 100 字")
    config = kinds.clean_config(type_name, body.get("config"))
    secrets = kinds.clean_secrets(type_name, body.get("secrets"))
    kinds.check_required(type_name, config, secrets)
    cid = new_id("con_")
    item = {"id": cid, "tenant": caller.tenant, "name": name, "type": type_name, "config": config,
            "secret": state.connectors.seal(cid, secrets), "status": "untested", "last_test": None,
            "created_by": actor(caller), "created_at": time.time()}
    state.store.put_connector(item)
    return state.connectors.public(state.store.get_connector(cid))


@router.patch("/v1/connectors/{cid}")
async def update_connector(cid: str, request: Request, body: dict[str, Any] = Body(...),
                           caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(MANAGE)
    state = state_of(request)
    item = state.connectors.get(cid, caller.tenant)
    _may_change(caller, item)
    if "name" in body:
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 100:
            raise ApiError("bad_request", "名称要填，最多 100 字")
        item["name"] = name
    if "config" in body:
        item["config"] = kinds.clean_config(item["type"], {**item["config"], **(body.get("config") or {})})
        item["status"] = "untested"
    if body.get("secrets"):
        secrets = kinds.clean_secrets(item["type"], body["secrets"])
        if secrets:
            item["secret"] = state.connectors.seal(cid, secrets)
            item["status"] = "untested"
    state.store.put_connector(item)
    state.connectors.forget(cid)
    state.forget_schema(cid)
    return state.connectors.public(state.store.get_connector(cid), _used_by(state).get(cid))


@router.delete("/v1/connectors/{cid}", status_code=204)
async def delete_connector(cid: str, request: Request, caller: Caller = Depends(caller_of)) -> Response:
    caller.require(MANAGE)
    state = state_of(request)
    item = state.connectors.get(cid, caller.tenant)
    _may_change(caller, item)
    orphans = await _orphans_using(state, cid)
    mappings = Mappings(state)
    for package_id in orphans:
        mappings.purge(package_id)
    state.connectors.forget(cid)
    state.forget_schema(cid)
    state.store.delete_connector(cid)
    return Response(status_code=204)


@router.post("/v1/connectors/test")
async def test_connector(request: Request, body: dict[str, Any] = Body(...),
                         caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(MANAGE)
    state = state_of(request)
    existing = None
    if body.get("connector_id"):
        existing = state.connectors.get(str(body["connector_id"]), caller.tenant)
    type_name = str(body.get("type") or (existing or {}).get("type") or "")
    base_config = dict((existing or {}).get("config") or {}) if existing and existing["type"] == type_name else {}
    config = kinds.clean_config(type_name, {**base_config, **(body.get("config") or {})})
    secrets = kinds.clean_secrets(type_name, body.get("secrets"))
    if existing is not None and not secrets:
        secrets = state.connectors.source_of(existing).secrets
    kinds.check_required(type_name, config, secrets)
    key = existing["id"] if existing else f"test:{caller.user or caller.key}"
    result = await state.connectors.test(Source(id=key, type=type_name, config=config, secrets=secrets), key=key)
    if existing is not None:
        status = "connected" if result["ok"] else "error"
        state.store.set_connector_status(existing["id"], status, {"ok": result["ok"], "summary": result["summary"],
                                                                 "at": time.time()})
    return result


@router.get("/v1/connectors/{cid}/schema")
async def connector_schema(cid: str, request: Request, refresh: bool = Query(False),
                           caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(READ)
    state = state_of(request)
    item = state.connectors.get(cid, caller.tenant)
    try:
        return await state.schema(item, refresh=refresh)
    except ConnectorFailure as exc:
        raise ApiError("unavailable", exc.message) from exc


@router.get("/v1/connectors/{cid}/tables/{table}/sample")
async def table_sample(cid: str, table: str, request: Request, columns: str = Query(""),
                       limit: int = Query(5, ge=1, le=50), caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(READ)
    state = state_of(request)
    item = state.connectors.get(cid, caller.tenant)
    schema = await state.schema(item)
    if kinds.type_of(item["type"])["kind"] == kinds.GRAPH:
        label = next((lab for lab in schema.get("labels") or [] if lab["name"] == table), None)
        if label is None:
            raise ApiError("not_found", f"没有节点标签 {table}")
        cols = [{"name": p, "comment": ""} for p in label.get("properties") or []]
    else:
        found = next((t for t in schema.get("tables") or [] if t["name"] == table), None)
        if found is None:
            raise ApiError("not_found", f"没有表 {table}")
        cols = found["columns"]
    known = [c["name"] for c in cols]
    wanted = [c for c in columns.split(",") if c] if columns else known
    unknown = [c for c in wanted if c not in known]
    if unknown:
        raise ApiError("bad_request", "没有这些字段：" + "、".join(unknown))
    masked = sensitive_columns([c for c in cols if c["name"] in wanted])
    readable = [c for c in wanted if c not in masked]
    conn = state.connectors.connection(item)
    try:
        result = await state.connectors.call(cid, lambda: conn.sample(table, readable, limit)) if readable else None
    except ConnectorFailure as exc:
        raise ApiError("unavailable", exc.message) from exc
    rows = []
    for row in (result.rows if result else [])[:limit]:
        rows.append({c: (MASK if c in masked else row.get(c)) for c in wanted})
    return {"table": table, "columns": wanted, "rows": rows, "masked": sorted(masked)}


@router.post("/v1/connectors/autofill")
async def connector_autofill(request: Request, body: dict[str, Any] = Body(...),
                             caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(MANAGE)
    attachment = body.get("attachment") if isinstance(body.get("attachment"), dict) else None
    return await autofill(state_of(request).llm, type_hint=body.get("type"), text=str(body.get("text") or ""),
                          attachment=attachment)
