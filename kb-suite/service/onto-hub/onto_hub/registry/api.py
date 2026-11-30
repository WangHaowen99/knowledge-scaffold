"""HTTP API of the package registry (contract ontology-package/v1 §3–§10).

Every route checks two things: the capability of the call (service key ∩ token scopes, ``deps.need``) and
the user's role on the package (``access.check``). A package the user cannot see answers 404.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Body, Depends, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from onto_kit.caller import Caller
from onto_kit.errors import ApiError
from onto_kit.sse import Event, resume_point

from ..deps import MANAGE, READ, WRITE, need
from . import access as acl
from .port import Registry, page
from .versioning import KINDS, REVISION, is_version
from .views import file_tree, graph, is_text_file, search, types_param

router = APIRouter(prefix="/v1")
MAX_FILE_BYTES = 1024 * 1024
LINEAGE_FILTERS = ("all", "no_provenance")


def _registry(request: Request) -> Registry:
    return request.app.state.registry


def _authorize(request: Request, caller: Caller, package_id: str, capability: str) -> tuple[dict, str]:
    row = _registry(request).need_package(package_id)
    return row, acl.check(caller, row, capability)


def _version(request: Request, caller: Caller, package_id: str, version: str) -> dict:
    _authorize(request, caller, package_id, READ)
    if not is_version(version):
        raise ApiError("not_found", f"版本 {version} 不存在")
    return _registry(request).need_version(package_id, version)


def _who(caller: Caller) -> dict[str, str]:
    ident = caller.user or f"service:{caller.key}"
    return {"id": ident, "name": caller.name or ident}


# ---------- packages ----------

@router.get("/packages")
async def list_packages(request: Request, limit: int | None = None, offset: int | None = None,
                        caller: Caller = Depends(need(READ))) -> dict:
    limit, offset = page(limit, offset)
    registry = _registry(request)
    visible = registry.list_packages(caller)
    items = [registry.package_public(row, role) for row, role in visible[offset:offset + limit]]
    return {"items": items, "total": len(visible)}


@router.post("/packages", status_code=201)
async def create_package(request: Request, body: dict = Body(...), caller: Caller = Depends(need(WRITE))) -> dict:
    who = _who(caller)
    extends = body.get("extends")
    if extends is not None:
        if not isinstance(extends, dict):
            raise ApiError("bad_request", "extends 要是 {package_id, version}")
        _version(request, caller, str(extends.get("package_id") or ""), str(extends.get("version") or ""))
    created = await _registry(request).create_package(
        name=str(body.get("name") or ""), description=str(body.get("description") or ""), owner=who["id"],
        owner_name=who["name"], extends=extends, tenant=caller.tenant)
    return {**created, "access": {"role": acl.OWNER}}


def _detail(registry: Registry, row: dict, role: str) -> dict:
    return {**registry.package_public(row, role), "settings": registry.settings_public(row)}


@router.get("/packages/{package_id}")
async def get_package(request: Request, response: Response, package_id: str,
                      caller: Caller = Depends(need(READ))) -> dict:
    row, role = _authorize(request, caller, package_id, READ)
    response.headers["ETag"] = f'"{row["revision"]}"'
    return _detail(_registry(request), row, role)


@router.patch("/packages/{package_id}")
async def patch_package(request: Request, response: Response, package_id: str, body: dict = Body(...),
                        caller: Caller = Depends(need(MANAGE))) -> dict:
    _, role = _authorize(request, caller, package_id, MANAGE)
    row = await _registry(request).patch_package(package_id, body, request.headers.get("if-match"))
    response.headers["ETag"] = f'"{row["revision"]}"'
    return _detail(_registry(request), row, role)


@router.delete("/packages/{package_id}", status_code=204)
async def delete_package(request: Request, package_id: str, caller: Caller = Depends(need(MANAGE))) -> Response:
    _authorize(request, caller, package_id, MANAGE)
    await _registry(request).delete_package(package_id)
    return Response(status_code=204)


# ---------- versions ----------

@router.get("/packages/{package_id}/versions")
async def list_versions(request: Request, package_id: str, limit: int | None = None, offset: int | None = None,
                        caller: Caller = Depends(need(READ))) -> dict:
    row, _ = _authorize(request, caller, package_id, READ)
    limit, offset = page(limit, offset)
    registry = _registry(request)
    rows = registry.version_rows(package_id)
    items = [await registry.version_public(r, row["current_version"]) for r in rows[offset:offset + limit]]
    return {"items": items, "total": len(rows)}


async def _download(url: str, limit: int) -> bytes:
    if not url.startswith(("http://", "https://")):
        raise ApiError("bad_request", "zip_url 只能是 http(s) 地址")
    chunks, size = [], 0
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False, follow_redirects=False) as client:
            async with client.stream("GET", url) as response:
                if response.status_code >= 400:
                    raise ApiError("unavailable", f"取包文件失败（HTTP {response.status_code}）")
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise ApiError("payload_too_large", "包文件超过上限")
                    chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise ApiError("unavailable", "取包文件失败") from exc
    return b"".join(chunks)


async def _registration(request: Request) -> tuple[dict[str, Any], bytes | None]:
    registry = _registry(request)
    if request.headers.get("content-type", "").startswith("multipart/form-data"):
        form = await request.form()
        try:
            meta = json.loads(str(form.get("meta") or "{}"))
        except ValueError as exc:
            raise ApiError("bad_request", "meta 不是 JSON") from exc
        upload = form.get("file")
        data = await upload.read() if upload is not None and hasattr(upload, "read") else None
        return (meta if isinstance(meta, dict) else {}), data
    try:
        meta = await request.json()
    except ValueError as exc:
        raise ApiError("bad_request", "请求体不是 JSON") from exc
    if not isinstance(meta, dict):
        raise ApiError("bad_request", "请求体要是对象")
    if meta.get("upload_id"):
        raise ApiError("bad_request", "upload_id 还不支持，请用 zip_url 或 multipart 上传")
    data = await _download(str(meta["zip_url"]), registry.max_package_bytes) if meta.get("zip_url") else None
    return meta, data


@router.post("/packages/{package_id}/versions", status_code=201)
async def register_version(request: Request, package_id: str, caller: Caller = Depends(need(MANAGE))) -> dict:
    _authorize(request, caller, package_id, MANAGE)
    meta, data = await _registration(request)
    kind = meta.get("kind")
    if kind not in KINDS:
        raise ApiError("bad_request", f"kind 只能取 {', '.join(KINDS)}")
    origin = meta.get("origin") if isinstance(meta.get("origin"), dict) else {}
    registry = _registry(request)
    if kind == REVISION:
        return await registry.register_revision(package_id, parent=str(meta.get("parent") or ""), origin=origin,
                                                created_by=_who(caller), zip_bytes=data)
    if data is None:
        raise ApiError("bad_request", "发布版本要带 zip_url 或上传 file")
    return await registry.register_release(package_id, zip_bytes=data, origin=origin, created_by=_who(caller))


@router.get("/packages/{package_id}/versions/{version}")
async def get_version(request: Request, package_id: str, version: str,
                      caller: Caller = Depends(need(READ))) -> dict:
    row = _version(request, caller, package_id, version)
    registry = _registry(request)
    return await registry.version_public(row, registry.need_package(package_id)["current_version"])


@router.get("/packages/{package_id}/versions/{version}/package.zip")
async def download(request: Request, package_id: str, version: str,
                   caller: Caller = Depends(need(READ))) -> FileResponse:
    row = _version(request, caller, package_id, version)
    path = _registry(request).zip_path(package_id, version)
    return FileResponse(path, media_type="application/zip", filename=f"{package_id}-{version}.zip",
                        headers={"X-Package-Digest": row["digest"], "ETag": f'"{row["digest"]}"'})


# ---------- views ----------

@router.get("/packages/{package_id}/versions/{version}/overview")
async def overview(request: Request, package_id: str, version: str, caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    return await _registry(request).overview(package_id, version)


@router.get("/packages/{package_id}/versions/{version}/graph")
async def get_graph(request: Request, package_id: str, version: str, center: str | None = None,
                    mode: str = "two_hop", types: str | None = None, caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    if mode not in ("two_hop", "all"):
        raise ApiError("bad_request", "mode 只能取 two_hop 或 all")
    package = await _registry(request).parsed(package_id, version)
    return graph(package, center=center, mode=mode, types=types_param(types))


@router.get("/packages/{package_id}/versions/{version}/entries/{entry_id}")
async def get_entry(request: Request, package_id: str, version: str, entry_id: str,
                    caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    return await _registry(request).entry_detail(package_id, version, entry_id)


@router.get("/packages/{package_id}/versions/{version}/files")
async def list_files(request: Request, package_id: str, version: str, caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    items = file_tree(await _registry(request).parsed(package_id, version))
    return {"items": items, "total": len(items)}


@router.get("/packages/{package_id}/versions/{version}/files/{path:path}")
async def get_file(request: Request, package_id: str, version: str, path: str,
                   caller: Caller = Depends(need(READ))) -> Response:
    _version(request, caller, package_id, version)
    data, entry_id = await _registry(request).file(package_id, version, path)
    if len(data) > MAX_FILE_BYTES:
        raise ApiError("payload_too_large", "文件超过 1 MB，请下载整个包查看")
    headers = {"X-Entry-Id": quote(entry_id, safe=":")} if entry_id else {}
    media = "text/plain; charset=utf-8" if is_text_file(path) else "application/octet-stream"
    return Response(content=data, media_type=media, headers=headers)


@router.get("/packages/{package_id}/versions/{version}/search")
async def search_package(request: Request, package_id: str, version: str, q: str = Query(..., max_length=200),
                         caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    return search(await _registry(request).parsed(package_id, version), q)


@router.get("/packages/{package_id}/versions/{version}/lineage")
async def lineage(request: Request, package_id: str, version: str, filter_: str = Query("all", alias="filter"),
                  source: str | None = None, caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    if filter_ not in LINEAGE_FILTERS:
        raise ApiError("bad_request", "filter 只能取 all 或 no_provenance")
    return await _registry(request).lineage(package_id, version, filter_=filter_, source=source)


@router.get("/packages/{package_id}/versions/{version}/lineage/entries/{entry_id}")
async def lineage_entry(request: Request, package_id: str, version: str, entry_id: str,
                        caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    return await _registry(request).lineage_entry(package_id, version, entry_id)


@router.get("/packages/{package_id}/versions/{version}/diff")
async def get_diff(request: Request, package_id: str, version: str, against: str | None = None,
                   caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    if against is not None:
        _version(request, caller, package_id, against)
    return await _registry(request).diff(package_id, version, against)


@router.post("/packages/{package_id}/requests", status_code=201)
async def create_request(request: Request, package_id: str, body: dict = Body(...),
                         caller: Caller = Depends(need(WRITE))) -> dict:
    _authorize(request, caller, package_id, WRITE)
    return await _registry(request).create_request(package_id, body, caller)


# ---------- settings and access ----------

@router.get("/packages/{package_id}/access")
async def get_access(request: Request, package_id: str, caller: Caller = Depends(need(READ))) -> dict:
    row, role = _authorize(request, caller, package_id, READ)
    return {**acl.public(row["access"] or {}), "role": role}


@router.put("/packages/{package_id}/access")
async def put_access(request: Request, package_id: str, body: dict = Body(...),
                     caller: Caller = Depends(need(MANAGE))) -> dict:
    _authorize(request, caller, package_id, MANAGE)
    return await _registry(request).put_access(package_id, body)


@router.get("/packages/{package_id}/settings")
async def get_settings(request: Request, package_id: str, caller: Caller = Depends(need(READ))) -> dict:
    row, _ = _authorize(request, caller, package_id, READ)
    return _registry(request).settings_public(row)


@router.put("/packages/{package_id}/settings")
async def put_settings(request: Request, package_id: str, body: dict = Body(...),
                       caller: Caller = Depends(need(MANAGE))) -> dict:
    _authorize(request, caller, package_id, MANAGE)
    return await _registry(request).put_settings(package_id, body)


# ---------- evaluations ----------

@router.get("/packages/{package_id}/versions/{version}/evaluations")
async def list_evaluations(request: Request, package_id: str, version: str,
                           caller: Caller = Depends(need(READ))) -> dict:
    _version(request, caller, package_id, version)
    items = _registry(request).list_evaluations(package_id, version)
    return {"items": items, "total": len(items)}


@router.post("/packages/{package_id}/versions/{version}/evaluations", status_code=201)
async def start_evaluation(request: Request, package_id: str, version: str, body: dict = Body(default={}),
                           caller: Caller = Depends(need(WRITE))) -> dict:
    _authorize(request, caller, package_id, WRITE)
    _version(request, caller, package_id, version)
    set_id = body.get("set_id") if isinstance(body.get("set_id"), str) else None
    return await _registry(request).start_evaluation(package_id, version, set_id, caller)


@router.get("/evaluations/{evaluation_id}/failures")
async def failures(request: Request, evaluation_id: str, caller: Caller = Depends(need(READ))) -> dict:
    row = _registry(request).evaluation_row(evaluation_id)
    _authorize(request, caller, row["package_id"], READ)
    items = row["failures"] or []
    return {"items": items, "total": len(items)}


@router.post("/packages/{package_id}/optimizations", status_code=201)
async def optimize(request: Request, package_id: str, body: dict = Body(...),
                   caller: Caller = Depends(need(WRITE))) -> dict:
    _authorize(request, caller, package_id, WRITE)
    return await _registry(request).optimize(package_id, str(body.get("version") or ""),
                                             str(body.get("evaluation_id") or ""))


# ---------- events ----------

@router.get("/events")
async def events(request: Request, package: str | None = None, after: int | None = None,
                 caller: Caller = Depends(need(READ))) -> StreamingResponse:
    registry = _registry(request)
    if package:
        _authorize(request, caller, package, READ)
    visible: dict[str, bool] = {}

    async def accept(event: Event) -> bool:
        package_id = event.data.get("package_id")
        if package:
            return package_id == package
        if package_id not in visible:
            role = await registry.role_of(caller, package_id)
            visible[package_id] = role is not None
        return visible[package_id]

    start = resume_point(after, request.headers.get("last-event-id"))
    return StreamingResponse(registry.events.stream(start, accept), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
