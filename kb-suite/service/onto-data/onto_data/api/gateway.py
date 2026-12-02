"""The data gateway routes (consumer ``api_gateway`` 1.0) and the query log (contract §6, §7)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import JSONResponse

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from .. import gateway
from ..deps import QUERY, READ, State, caller_of, package_role, state_of
from ..mapping.service import Mappings
from ..query.run import public_log

router = APIRouter()


@router.get("/v1/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "status": "ok", "protocol_version": gateway.PROTOCOL, "protocol_versions": [gateway.PROTOCOL]}


@router.get("/v1/catalog")
async def catalog(request: Request, profile: str = Query(...), caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(QUERY)
    package_id, version = gateway.split_profile(profile)
    mapping = await Mappings(state_of(request)).load(package_id, version, None)
    return gateway.catalog(profile, mapping)


@router.post("/v1/query")
async def query(request: Request, body: dict[str, Any] = Body(...),
                caller: Caller = Depends(caller_of)) -> JSONResponse:
    caller.require(QUERY)
    try:
        return JSONResponse(await gateway.query(state_of(request), body))
    except ApiError as exc:
        payload = getattr(exc, "gateway_body", None)
        if payload is None:
            payload = {"protocol_version": gateway.PROTOCOL, "request_id": str(body.get("request_id") or ""),
                       "status": "failed", "error": {"code": exc.code, "message": exc.message, "retryable": False}}
        return JSONResponse(payload, status_code=exc.status)


async def _may_read(state: State, caller: Caller, entry: dict[str, Any]) -> bool:
    """onto-hub (which judged the session's user) reads all; otherwise the user who ran it or the owner."""
    if caller.key == state.settings.hub_key_name:
        return True
    if not caller.user:
        return False
    if entry.get("user") and entry.get("user") == caller.user:
        return True
    role = await package_role(state, caller, str(entry.get("package_id") or ""))
    return role == "owner"


@router.get("/v1/queries")
async def list_queries(request: Request, request_id: str = Query(...),
                       caller: Caller = Depends(caller_of)) -> list[dict[str, Any]]:
    caller.require(READ)
    state = state_of(request)
    out = []
    for entry in state.store.queries_by_request(request_id):
        if await _may_read(state, caller, entry):
            out.append(public_log(entry))
    return out


@router.get("/v1/queries/{query_id}")
async def get_query(query_id: str, request: Request, caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(READ)
    state = state_of(request)
    entry = state.store.get_query(query_id)
    if entry is None or not await _may_read(state, caller, entry):
        raise ApiError("not_found", "查询记录不存在")
    return public_log(entry)
