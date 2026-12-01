"""Mapping routes (contract ontology-data/v1 §4, §5)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from onto_kit.caller import Caller
from onto_kit.errors import ApiError
from onto_kit.sse import resume_point, stream

from ..deps import MANAGE, READ, caller_of, require_package, state_of
from ..mapping import auto, model
from ..mapping.service import Mappings, now_iso, package_file
from ..query.trial import run_trials

router = APIRouter()
VERSION_PATH = "/v1/packages/{pid}/versions/{ver}/mapping"
AUTO_PATH = f"{VERSION_PATH}/auto"
TEST_PATH = f"{VERSION_PATH}/test"
NEEDS_PATH = f"{VERSION_PATH}/needs"
SUMMARY_PATH = f"{VERSION_PATH}/summary"
PACKAGE_FILE_PATH = f"{VERSION_PATH}/object-data-mappings.json"


@router.get(VERSION_PATH)
async def get_mapping(pid: str, ver: str, request: Request, caller: Caller = Depends(caller_of)) -> JSONResponse:
    caller.require(READ)
    state = state_of(request)
    await require_package(state, caller, pid, "asker")
    view = await Mappings(state).view(pid, ver, caller)
    return JSONResponse(view, headers={"ETag": f'"{view["rev"]}"'})


@router.patch(VERSION_PATH)
async def patch_mapping(pid: str, ver: str, request: Request, body: dict[str, Any] = Body(...),
                        if_match: str | None = Header(None), caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(MANAGE)
    return await Mappings(state_of(request)).patch(pid, ver, body.get("ops"), if_match, caller)


@router.post(AUTO_PATH, status_code=202)
async def auto_mapping(pid: str, ver: str, request: Request, body: dict[str, Any] = Body(default={}),
                       caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(MANAGE)
    state = state_of(request)
    await require_package(state, caller, pid, "builder")
    objects = body.get("objects")
    if objects is not None and not isinstance(objects, list):
        raise ApiError("bad_request", "objects 要是列表")
    job = await auto.start(state, pid, ver, body, caller)
    return {"job_id": job.id}


@router.get("/v1/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request, after: int | None = Query(None),
                     last_event_id: str | None = Header(None),
                     caller: Caller = Depends(caller_of)) -> StreamingResponse:
    caller.require(READ)
    job = state_of(request).jobs.get(job_id)
    if job is None or not auto.job_visible_to(job, caller):
        raise ApiError("not_found", "任务不存在")
    return StreamingResponse(stream(job.events, resume_point(after, last_event_id)), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.delete("/v1/packages/{pid}/mapping", status_code=204)
async def drop_package_mapping(pid: str, request: Request, caller: Caller = Depends(caller_of)) -> Response:
    """Every version's mapping set and the draft of a package onto-hub has deleted (onto-hub calls it)."""
    caller.require(MANAGE)
    await Mappings(state_of(request)).drop(pid)
    return Response(status_code=204)


@router.delete("/v1/packages/{pid}/mapping/draft", status_code=204)
async def discard_draft(pid: str, request: Request, caller: Caller = Depends(caller_of)) -> Response:
    caller.require(MANAGE)
    await Mappings(state_of(request)).discard(pid, caller)
    return Response(status_code=204)


@router.post("/v1/packages/{pid}/mapping/draft/publish")
async def publish_draft(pid: str, request: Request, caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(MANAGE)
    return await Mappings(state_of(request)).publish(pid, caller)


@router.post(TEST_PATH)
async def test_mapping(pid: str, ver: str, request: Request, body: dict[str, Any] = Body(default={}),
                       caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(READ)
    state = state_of(request)
    await require_package(state, caller, pid, "asker")
    service = Mappings(state)
    mapping = await service.load(pid, ver, caller)
    draft = state.store.get_draft(pid)
    if body.get("use_draft") and draft is not None and draft["base_version"] == ver:
        mapping = model.merged(mapping, draft["ops"], now=now_iso())
    keys = [str(body["object"])] if body.get("object") else [
        o["key"] for o in mapping.get("objects") or [] if model.configured(o) and not o.get("removed")]
    sample = body.get("sample") if isinstance(body.get("sample"), dict) else {}
    return await run_trials(state, mapping, keys, sample, user=caller.user)


@router.get(NEEDS_PATH)
async def mapping_needs(pid: str, ver: str, request: Request, objects: str = Query(""),
                        caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(READ)
    state = state_of(request)
    await require_package(state, caller, pid, "asker")
    keys = [k.strip() for k in objects.split(",") if k.strip()]
    return await Mappings(state).needs(pid, ver, keys, caller, caller.tenant)


@router.get(SUMMARY_PATH)
async def mapping_summary(pid: str, ver: str, request: Request, caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    caller.require(READ)
    state = state_of(request)
    await require_package(state, caller, pid, "asker")
    return await Mappings(state).summary(pid, ver, caller)


@router.get(PACKAGE_FILE_PATH)
async def mapping_package_file(pid: str, ver: str, request: Request,
                               caller: Caller = Depends(caller_of)) -> dict[str, Any]:
    """``mappings/object-data-mappings.json`` for the version's package file (ontology-package/v1 §3.2)."""
    caller.require(READ)
    state = state_of(request)
    await require_package(state, caller, pid, "asker")
    return package_file(await Mappings(state).load(pid, ver, caller))
