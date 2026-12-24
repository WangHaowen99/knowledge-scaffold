"""Management API for the knowledge-base page: kb-service's ``/v1`` paths, routed to the owning backend."""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .. import da_documents, media, mineru, mineru_trial, notes, ops
from ..access import MANAGE, READ, WRITE as ACCESS_WRITE
from ..auth import CAP_INGEST, CAP_MANAGE, CAP_RETRIEVE, AuthError, Principal, default_scope
from ..authz import (CONFIGURE, CREATE, DELETE, ENTERPRISE_ID, EXPORT, META, REMOVE_DOCUMENT, RETRIEVE,
                     UPDATE, UPLOAD, VIEW, WRITE, AuthzNotFound)
from ..deps import (authorize, caller, governed, kb_of_document, known_kb, need, on_doc, on_kb, registry, remember,
                    state)
from ..personal_settings import PersonalSettings
from ..registry import Backend, UpstreamError, require
from ..request_context import RestRoute, record_targets
from ..upload_sessions import finish_ingest, normalize_folder

router = APIRouter(prefix="/v1", route_class=RestRoute)
# WeKnora extracts and describes frames before it can hand the Markdown to its indexer.
FILE_INGEST_TIMEOUT_S = 3600.0


def _relay(response) -> Response:
    if response.status_code == 204:
        return Response(status_code=204)
    return Response(
        content=response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type", "application/json"),
    )


async def _forward(backend: Backend, method: str, path: str, feature: str | None = None, **kwargs: Any) -> Response:
    require(backend, feature)
    return _relay(await backend.send(method, path, **kwargs))


def _guarded(response: Response) -> Response:
    """A document view or list whose summary repeats instructions embedded in the document gets a warning
    (``notes.guard_summary``); backends write their own summaries and some repeat such instructions."""

    if response.status_code != 200 or not response.body:
        return response
    media = response.media_type or ""
    if "json" in media:
        try:
            data = json.loads(response.body)
        except ValueError:
            return response
        return (
            Response(json.dumps(data, ensure_ascii=False), media_type=media)
            if notes.guard_summaries(data)
            else response
        )
    guarded = notes.guard_summary(response.body.decode("utf-8", "replace"))
    return response if guarded is None else Response(guarded, media_type=media)


def _kb(kb_id: str) -> Backend:
    return registry().route(kb_id)


@router.get("/me")
async def me(principal: Principal = Depends(need(CAP_RETRIEVE, with_allowlist=False))) -> dict:
    from ..config import get_settings

    out = {"key": principal.name, "tenant_id": get_settings().tenant, "capabilities": sorted(principal.capabilities)}
    if principal.user is not None:
        user = principal.user
        if state().authz.settings.enterprise:
            out.update(tenant_id=user.tenant, group_id=user.tenant)
        out["user"] = {"id": user.user, "name": user.name, "tenant": user.tenant, "groups": list(user.groups),
                       "roles": list(user.roles), "actor": user.actor, "trace": user.trace}
    return out


def _require_admin(principal: Principal) -> None:
    """Deployment-wide settings: with a user, only a kb-admin may change them; a scoped call without one never."""
    if principal.user is None and principal.restricted:
        raise AuthError(403, "这个调用没有代表任何用户，不能修改部署级设置")
    if principal.user is not None and not principal.user.is_admin():
        state().audit.write(principal.user, principal.name, MANAGE, "deployment settings", "denied")
        raise AuthError(403, "只有知识库管理员可以修改部署级设置")


@router.get("/backends")
async def backends(principal: Principal = Depends(need(CAP_RETRIEVE, with_allowlist=False))) -> dict:
    items = []
    for backend in registry().backends:
        if backend.visible:
            item = backend.summary()
            if backend.id == "dap" and principal.user and not principal.user.engine_binding:
                active = PersonalSettings(principal).parsers(backend)
                types = set(item["file_types"])
                if "mineru" in active:
                    personal_types = backend.capabilities.get("personal_mineru_file_types")
                    if isinstance(personal_types, list):
                        types.update(kind for kind in personal_types if isinstance(kind, str))
                    else:
                        types.update(("pdf", "jpg", "jpeg", "png", "bmp", "webp", "tiff"))
                if "asr" in active:
                    types.update(("mp3", "wav", "flac", "m4a", "ogg"))
                if "video" in active or "asr" in active:
                    types.update(("mp4", "mov", "mkv", "webm"))
                item["file_types"] = sorted(types)
            if backend.enterprise_managed:
                item["spaces"] = []
                if backend.has("kbs.write") and CAP_MANAGE in principal.capabilities:
                    item["spaces"] = await state().authz.spaces(principal, backend_id=backend.id)
            items.append(item)
    return {"items": items}


@router.get("/config/meta")
async def config_meta(
    backend: str | None = None,
    _: Principal = Depends(need(CAP_RETRIEVE, with_allowlist=False)),
) -> Response:
    return await _forward(registry().get(backend), "GET", "/v1/config/meta", "config.meta")


# ---- knowledge bases --------------------------------------------------------


def _visible_bases(principal: Principal, items: list[dict], unavailable: list[dict]) -> list[dict]:
    """Check each local library against the caller, including previously listed offline names."""
    offline = [kb for entry in unavailable for kb in entry["knowledge_bases"]]
    local = [kb["id"] for kb in [*items, *offline] if not governed(kb["id"])]
    access = state().access.get_many(local)
    for entry in unavailable:
        entry["knowledge_bases"] = [
            kb for kb in entry["knowledge_bases"]
            if governed(kb["id"]) or access[kb["id"]].allows(principal.user, READ)
        ]
    annotated = []
    for kb in items:
        if governed(kb["id"]):
            annotated.append({**kb, "access": {"role": None, "shared": None, "owner": None,
                                               "managed_by": "authz"}})
        elif kb["id"] in access:
            found = access[kb["id"]]
            if found.allows(principal.user, READ):
                annotated.append({**kb, "access": {"role": found.role_of(principal.user),
                                                   "shared": bool(found.members) or found.tenant_read,
                                                   "owner": found.owner or None}})
    return annotated


@router.get("/kbs")
async def list_kbs(principal: Principal = Depends(need(CAP_RETRIEVE, with_allowlist=False))) -> dict:
    items, unavailable = await ops.list_kbs(registry(), principal)
    if principal.user is None and principal.restricted:
        items = [kb for kb in items if kb["id"] in principal.kb_allowlist]
        for entry in unavailable:
            entry["knowledge_bases"] = [kb for kb in entry["knowledge_bases"] if kb["id"] in principal.kb_allowlist]
    if principal.user is not None and not state().authz.settings.enterprise:
        items = _visible_bases(principal, items, unavailable)
    return {"items": items, "unavailable_backends": unavailable}


def _validate_name(name: str) -> None:
    if not isinstance(name, str) or not name.strip() or not re.fullmatch(r"[^\x00-\x1f\x7f-\x9f]{1,512}", name):
        raise UpstreamError(400, "bad_request", "知识库名称须为 1 至 512 个字符，且不含控制字符")


def _weknora_config(config: dict) -> dict:
    if not isinstance(config, dict):
        raise UpstreamError(400, "bad_request", "知识库配置须为对象")
    return {key: config[key] for key in ("chunk_size", "chunk_overlap", "wiki_enabled") if key in config}


@router.post("/kbs", status_code=201)
async def create_kb(request: Request, principal: Principal = Depends(need(CAP_MANAGE, with_allowlist=False))) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise UpstreamError(400, "bad_request", "请求体必须是对象")
    backend = registry().get(body.pop("backend", None))
    await ops.require_end_user(principal, backend, CREATE)
    if backend.enterprise:
        if not backend.enterprise_managed:
            raise AuthzNotFound()
        require(backend, "kbs.write")
        _validate_name(body.get("name"))
        policy = state().authz
        spaces = [item["space_id"] for item in await policy.spaces(principal, backend_id=backend.id)]
        space_id = body.get("space_id")
        if space_id is None and len(spaces) == 1:
            space_id = spaces[0]
        if space_id is None and len(spaces) > 1:
            raise UpstreamError(400, "bad_request", "请选择知识空间")
        if space_id not in spaces:
            raise AuthError(403, "没有在该空间建库的权限")
        # Only the provider allocates IDs. Never register a caller-supplied ID or a list result.
        fields = ("name", "description")
        payload = {key: body[key] for key in fields if key in body}
        if backend.id == "weknora":
            # The adapter reads chunk settings from config. Explicit nested values take precedence.
            chunking = {key: body[key] for key in ("chunk_size", "chunk_overlap") if key in body}
            if chunking or "config" in body:
                payload["config"] = {**chunking, **_weknora_config(body.get("config", {}))}
        response = await backend.send("POST", "/v1/kbs", json=payload)
        if response.status_code != 201:
            raise UpstreamError(502, "backend_error", "expected a newly created knowledge base")
        kb = response.json()
        kb_id = ops.check_kb(backend, kb)
        record_targets(kb_id)
        await policy.enterprise_post("kbs", principal, backend_id=backend.id, kb_id=kb_id,
                                     name=kb.get("name") or payload.get("name"), space_id=space_id)
        policy.store.created(backend.id, kb_id, principal.user)
        kb["space_id"] = space_id
        access = (await ops.enterprise_roles(principal, {kb_id}))[kb_id]
        access["shared"] = False
        return await ops.with_enterprise_access(principal, ops.annotate_kb(kb, backend), access)
    if ops.protected(principal, backend):
        policy = state().authz
        if policy.enforcing:
            raise UpstreamError(403, "create_in_backend_ui", "请在 WeKnora 界面创建知识库")
        policy.removed(principal.end_user, "create_in_backend_ui", set(), "write", dropped=1)
    require(backend, "kbs.write")
    kb = await backend.json("POST", "/v1/kbs", json=body)
    if principal.user is not None and isinstance(kb, dict) and kb.get("id"):
        # the creator owns it; nobody else sees it until it is shared
        state().access.created(str(kb["id"]), principal.user)
        state().audit.write(principal.user, principal.name, "create", str(kb["id"]), "allowed")
    return ops.annotate_kb(kb, backend)


@router.get("/kbs/{kb_id}")
async def get_kb(kb_id: str, principal: Principal = Depends(on_kb(CAP_RETRIEVE))) -> dict:
    backend = _kb(kb_id)
    await ops.require_kb(registry(), principal, kb_id, META)
    require(backend)
    kb = await backend.json("GET", f"/v1/kbs/{kb_id}")
    if backend.enterprise:
        ops.check_kb(backend, kb, kb_id)
        access = (await ops.enterprise_roles(principal, {kb_id}))[kb_id]
        return await ops.with_enterprise_access(principal, ops.annotate_kb(kb, backend), access)
    return ops.annotate_kb(kb, backend)


@router.patch("/kbs/{kb_id}")
async def patch_kb(kb_id: str, request: Request, principal: Principal = Depends(on_kb(CAP_MANAGE))) -> dict:
    backend = _kb(kb_id)
    await ops.require_kb(registry(), principal, kb_id, CONFIGURE, owner=backend)
    require(backend, "kbs.write")
    body = await request.json()
    if backend.enterprise_managed:
        fields = {"name", "description"}
        if backend.id == "weknora":
            fields.add("config")
        if not isinstance(body, dict) or not body or body.keys() - fields:
            message = "DA 仅支持修改知识库名称和简介" if backend.enterprise_da else "仅支持修改知识库名称、简介和配置"
            raise UpstreamError(400, "bad_request", message)
        if "name" in body:
            _validate_name(body["name"])
            body["name"] = body["name"].strip()
        if "description" in body and not isinstance(body["description"], str):
            raise UpstreamError(400, "bad_request", "知识库简介须为文本")
        if "config" in body:
            body["config"] = _weknora_config(body["config"])
    kb = await backend.json("PATCH", f"/v1/kbs/{kb_id}", json=body)
    if backend.enterprise:
        ops.check_kb(backend, kb, kb_id)
        if "name" in body:
            if kb.get("name") != body["name"]:
                raise UpstreamError(502, "backend_error", "知识后端未确认新名称")
            await state().authz.enterprise_post("kbs/rename", principal, kb_id=kb_id, name=kb["name"])
        access = (await ops.enterprise_roles(principal, {kb_id}))[kb_id]
        return await ops.with_enterprise_access(principal, ops.annotate_kb(kb, backend), access)
    return ops.annotate_kb(kb, backend)


class ShareChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    subject_type: Literal["user", "group", "all"]
    subject_id: str = Field(pattern=f"^{ENTERPRISE_ID.pattern}$")
    role_id: str | None = Field(default=None, pattern=f"^{ENTERPRISE_ID.pattern}$")
    version: int | None = Field(default=None, gt=0)
    remove: bool

    @model_validator(mode="after")
    def validate_subject_and_role(self):
        if self.subject_type == "all" and self.subject_id != "all":
            raise ValueError("组织全员的标识必须为 all")
        if not self.remove and (self.role_id is None or self.version is None):
            raise ValueError("请选择角色和版本")
        return self


async def _share_owner(kb_id: str, principal: Principal) -> None:
    backend = _kb(kb_id)
    if not backend.enterprise_managed or backend.config.readonly or state().authz.settings.authz_mode != "enforce":
        raise AuthzNotFound()
    await ops.require_kb(registry(), principal, kb_id, DELETE)


@router.get("/kbs/{kb_id}/shares")
async def list_shares(kb_id: str, principal: Principal = Depends(on_kb(CAP_MANAGE))) -> dict:
    await _share_owner(kb_id, principal)
    return await state().authz.shares(principal, kb_id)


@router.post("/kbs/{kb_id}/shares")
async def change_share(kb_id: str, body: ShareChange, principal: Principal = Depends(on_kb(CAP_MANAGE))) -> dict:
    await _share_owner(kb_id, principal)
    return await state().authz.shares(principal, kb_id, body.model_dump(exclude_none=True))


@router.delete("/kbs/{kb_id}", status_code=204)
async def delete_kb(kb_id: str, principal: Principal = Depends(on_kb(CAP_MANAGE))) -> Response:
    await ops.require_kb(registry(), principal, kb_id, DELETE)
    backend = _kb(kb_id)

    async def remove() -> Response:
        response = await _forward(backend, "DELETE", f"/v1/kbs/{kb_id}", "kbs.write")
        if response.status_code < 300:
            if backend.enterprise:
                policy = state().authz
                policy.store.deleted(backend.id, kb_id, principal.user)
                await policy.enterprise_post("kbs/remove", principal, backend_id=backend.id, kb_id=kb_id)
            else:
                state().access.deleted(kb_id)
        return response

    async with state().uploads.delete(kb_id, ""):
        return await finish_ingest(remove())


@router.post("/kbs/{kb_id}/reprocess")
async def reprocess_kb(kb_id: str, request: Request, principal: Principal = Depends(on_kb(CAP_INGEST))) -> Response:
    await ops.require_kb(registry(), principal, kb_id, WRITE)
    return await _forward(_kb(kb_id), "POST", f"/v1/kbs/{kb_id}/reprocess", "kbs.reprocess", json=await request.json())


@router.post("/kbs/{kb_id}/profile/{action}")
async def profile(kb_id: str, action: str, principal: Principal = Depends(on_kb(CAP_MANAGE))) -> Response:
    if action not in {"generate", "apply"}:
        raise UpstreamError(404, "not_found", f"未知操作 {action}")
    await ops.require_kb(registry(), principal, kb_id, WRITE if _kb(kb_id).enterprise_managed else CONFIGURE)
    return await _forward(_kb(kb_id), "POST", f"/v1/kbs/{kb_id}/profile/{action}", "profile")


# ---- documents ----------------------------------------------------------------


@router.get("/kbs/{kb_id}/documents")
async def list_docs(
    kb_id: str,
    status: str | None = None,
    q: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    folder: str | None = None,
    recursive: bool | None = None,
    include_summary: bool | None = None,
    principal: Principal = Depends(on_kb(CAP_RETRIEVE)),
) -> Response:
    await ops.require_kb(registry(), principal, kb_id, VIEW)
    given = {
        "status": status,
        "q": q,
        "limit": limit,
        "offset": offset,
        "folder": folder,
        "recursive": None if recursive is None else str(recursive).lower(),
        "include_summary": None if include_summary is None else str(include_summary).lower(),
    }
    params = {k: v for k, v in given.items() if v is not None}
    backend = _kb(kb_id)
    if backend.enterprise_managed:
        page = await da_documents.page(backend, principal, kb_id, params)
        await da_documents.annotate_mutations(backend, principal, kb_id, page["items"])
        return _guarded(JSONResponse(page))
    response = await _forward(backend, "GET", f"/v1/kbs/{kb_id}/documents", params=params)
    if backend.enterprise:
        ops.check_documents(backend, kb_id, json.loads(response.body)["items"])
    return _guarded(response)


async def _require_upload_access(principal: Principal, kb_id: str | None, backend: Backend) -> None:
    await ops.require_kb(registry(), principal, kb_id, UPLOAD if backend.enterprise_managed else WRITE, owner=backend)


async def _ingest_document(principal: Principal, kb_id: str, path: str, feature: str, **kwargs: Any) -> Response:
    backend = _kb(kb_id)
    if backend.enterprise_managed:
        # Permissions may have changed while reading the body or waiting for the KB ingest lock.
        await _require_upload_access(principal, kb_id, backend)
    if backend.id == "dap" and principal.user and feature in {"ingest.file", "uploads"}:
        parsers = PersonalSettings(principal).parsers(backend)
        if parsers:
            kwargs.setdefault("data", {})["personal_parsers"] = json.dumps(parsers)
    response = await _forward(backend, "POST", path, feature, **kwargs)
    if backend.enterprise_managed:
        if response.status_code != 201:
            raise UpstreamError(502, "backend_error", "expected a newly created document")
        doc = json.loads(response.body)
        if not isinstance(doc, dict) or doc.get("deduplicated"):
            raise UpstreamError(502, "backend_error", "未能确认文档已新建")
        await da_documents.sync(backend, principal, kb_id, [doc])
    return response


@router.post("/kbs/{kb_id}/documents", status_code=201)
async def upload_doc(
    kb_id: str,
    file: UploadFile = File(...),
    folder_path: str = Form(""),
    process_overrides: str = Form(""),
    principal: Principal = Depends(on_kb(CAP_INGEST)),
) -> Response:
    await _require_upload_access(principal, kb_id, _kb(kb_id))
    admission = state().uploads.admit(kb_id, folder_path)
    async with state().uploads.ingest(admission):
        if _kb(kb_id).type == "ojw-knora":
            if file.size is not None and file.size > 500 * 1024**2:
                raise UpstreamError(413, "too_large", "单文件上限为 500 MB")
            data = file.file
        else:
            data = await file.read()
        state().uploads.check(admission)
        form = {"folder_path": folder_path}
        if not _kb(kb_id).enterprise_managed:
            form["process_overrides"] = process_overrides
        return await finish_ingest(_ingest_document(
            principal, kb_id, f"/v1/kbs/{kb_id}/documents", "ingest.file",
            files={"file": (file.filename or "upload", data, file.content_type or "application/octet-stream")},
            data=form,
            timeout=httpx.Timeout(FILE_INGEST_TIMEOUT_S, connect=10),
        ))


@router.post("/kbs/{kb_id}/documents/text", status_code=201)
async def text_doc(kb_id: str, request: Request, principal: Principal = Depends(on_kb(CAP_INGEST))) -> Response:
    await _require_upload_access(principal, kb_id, _kb(kb_id))
    body = await request.json()
    if _kb(kb_id).enterprise_managed:
        body = {k: body[k] for k in ("title", "text", "folder_path") if k in body}
    admission = state().uploads.admit(kb_id, str(body.get("folder_path") or ""))
    async with state().uploads.ingest(admission):
        return await finish_ingest(_ingest_document(
            principal, kb_id, f"/v1/kbs/{kb_id}/documents/text", "ingest.text", json=body,
            timeout=httpx.Timeout(None, connect=10),
        ))


@router.post("/kbs/{kb_id}/documents/url", status_code=201)
async def url_doc(kb_id: str, request: Request, principal: Principal = Depends(on_kb(CAP_INGEST))) -> Response:
    backend = _kb(kb_id)
    await _require_upload_access(principal, kb_id, backend)
    if backend.enterprise_da:
        raise UpstreamError(501, "unsupported", "DA 不支持通过网址上传")
    body = await request.json()
    if backend.enterprise_managed:
        if not isinstance(body, dict) or not isinstance(body.get("url"), str) or not body["url"].strip():
            raise UpstreamError(400, "bad_request", "网址不能为空")
        body = {"url": body["url"]}
    admission = state().uploads.admit(kb_id, str(body.get("folder_path") or ""))
    async with state().uploads.ingest(admission):
        return await finish_ingest(_ingest_document(
            principal, kb_id, f"/v1/kbs/{kb_id}/documents/url", "ingest.url", json=body,
            timeout=httpx.Timeout(None, connect=10),
        ))


@router.get("/documents/{doc_id}")
async def get_doc(doc_id: str, counts: bool = False, principal: Principal = Depends(on_doc(CAP_RETRIEVE))) -> Response:
    backend = _kb(doc_id)
    await ops.require_end_user(principal, backend, VIEW)
    require(backend)
    params = {"counts": "true"} if counts else None
    response = await backend.send("GET", f"/v1/documents/{doc_id}", params=params)
    if ops.protected(principal, backend):
        try:
            document = response.json()
        except ValueError:
            document = None
        if backend.enterprise and (not isinstance(document, dict) or document.get("id") != doc_id):
            raise AuthzNotFound()
        if backend.enterprise_managed:
            await ops.require_document(registry(), principal, doc_id, document=document)
            await da_documents.annotate_mutations(backend, principal, document["kb_id"], [document])
            return _guarded(JSONResponse(document))
        await ops.require_kb(registry(), principal, document.get("kb_id") if isinstance(document, dict) else None,
                             VIEW, owner=backend)
    return _guarded(_relay(response))


@router.get("/documents/{doc_id}/chunks")
async def get_chunks(
    doc_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=200),
    principal: Principal = Depends(on_doc(CAP_RETRIEVE)),
) -> Response:
    kb_id = await ops.require_document(registry(), principal, doc_id)
    backend = _kb(doc_id)
    if backend.enterprise_managed:
        response = JSONResponse(await ops.read_chunks(registry(), doc_id, offset, limit))
    else:
        response = await _forward(
            backend, "GET", f"/v1/documents/{doc_id}/chunks", params={"offset": offset, "limit": limit}
        )
    _remember_chunks(response, (kb_id or await kb_of_document(doc_id)) if state().trust.enabled else "")
    return response


def _remember_chunks(response: Response, kb_id: str) -> None:
    """The knowledge page edits questions of chunks it just listed: keep which knowledge base each belongs to."""
    if not kb_id or response.status_code != 200:
        return
    try:
        data = json.loads(response.body)
    except (ValueError, AttributeError):
        return
    for chunk in (data.get("items") or []) if isinstance(data, dict) else []:
        if isinstance(chunk, dict):
            remember("chunk", str(chunk.get("id") or ""), kb_id)


@router.get("/documents/{doc_id}/content")
async def get_content(
    doc_id: str, level: str = Query("L1", pattern="^L[012]$"), principal: Principal = Depends(on_doc(CAP_RETRIEVE))
) -> Response:
    await ops.require_document(registry(), principal, doc_id)
    feature = "content.L2" if level == "L2" else None
    response = await _forward(_kb(doc_id), "GET", f"/v1/documents/{doc_id}/content", feature, params={"level": level})
    return _guarded(response) if level == "L0" else response


@router.get("/documents/{doc_id}/structure")
async def get_structure(
    doc_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(30000, ge=0, le=200000),
    heading: str | None = None,
    principal: Principal = Depends(on_doc(CAP_RETRIEVE)),
) -> Response:
    await ops.require_document(registry(), principal, doc_id)
    if _kb(doc_id).enterprise_managed:
        page = await ops.structure(registry(), doc_id, offset=offset, limit=limit, heading=heading)
        if page is None:
            raise AuthzNotFound()
        return JSONResponse(page)
    params = {k: v for k, v in {"offset": offset, "limit": limit, "heading": heading}.items() if v is not None}
    return await _forward(_kb(doc_id), "GET", f"/v1/documents/{doc_id}/structure", "content.structure", params=params)


# headers relayed from the backend's file response; content-length and -encoding stay true because
# the body is relayed as received (no decoding)
_FILE_HEADERS = {"content-disposition", "content-length", "content-encoding", "content-range", "accept-ranges"}


async def _stream(
    backend: Backend, path: str, feature: str = "documents.file", headers: dict | None = None
) -> StreamingResponse:
    require(backend, feature)
    upstream = await backend.send("GET", path, stream=True, timeout=600, headers=headers)
    passed = {k: v for k, v in upstream.headers.items() if k.lower() in _FILE_HEADERS}

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, media_type=upstream.headers.get("content-type"),
                             headers=passed)


@router.get("/documents/{doc_id}/file")
async def get_file(
    doc_id: str,
    range_header: str | None = Header(None, alias="Range"),
    principal: Principal = Depends(on_doc(CAP_RETRIEVE)),
) -> StreamingResponse:
    await ops.require_document(registry(), principal, doc_id, EXPORT)
    backend = _kb(doc_id)
    # a backend without documents.file.range gets no Range and answers with the whole file (200)
    headers = {"Range": range_header} if range_header and backend.has("documents.file.range") else None
    return await _stream(backend, f"/v1/documents/{doc_id}/file", headers=headers)


@router.get("/documents/{doc_id}/assets/{name:path}")
async def get_asset(doc_id: str, name: str, principal: Principal = Depends(on_doc(CAP_RETRIEVE))) -> StreamingResponse:
    await ops.require_document(registry(), principal, doc_id, EXPORT if _kb(doc_id).enterprise_managed else VIEW)
    return await _stream(_kb(doc_id), f"/v1/documents/{doc_id}/assets/{name}")


@router.post("/documents/{doc_id}/reprocess")
async def reprocess_doc(doc_id: str, principal: Principal = Depends(on_doc(CAP_INGEST))) -> Response:
    await ops.require_document(registry(), principal, doc_id, UPDATE if _kb(doc_id).enterprise_managed else WRITE)
    return await _forward(_kb(doc_id), "POST", f"/v1/documents/{doc_id}/reprocess", "documents.reprocess")


@router.post("/documents/{doc_id}/cancel")
async def cancel_doc(doc_id: str, principal: Principal = Depends(on_doc(CAP_INGEST))) -> Response:
    await ops.require_document(registry(), principal, doc_id, WRITE)
    return await _forward(_kb(doc_id), "POST", f"/v1/documents/{doc_id}/cancel", "documents.cancel")


@router.delete("/documents/{doc_id}", status_code=204)
async def delete_doc(doc_id: str, principal: Principal = Depends(on_doc(CAP_INGEST))) -> Response:
    backend = _kb(doc_id)
    action = REMOVE_DOCUMENT if backend.enterprise_managed else WRITE
    kb_id = await ops.require_document(registry(), principal, doc_id, action)
    path = f"/v1/documents/{doc_id}"
    if not backend.enterprise_managed:
        return await _forward(backend, "DELETE", path, "documents.delete")

    async def remove() -> Response:
        response = await _forward(backend, "DELETE", path, "documents.delete")
        if response.status_code == 204:
            await state().authz.sync_documents(principal, kb_id, [], remove_ids=[doc_id])
        return response

    return await finish_ingest(remove())


@router.post("/documents/{doc_id}/questions/regenerate")
async def regenerate_questions(doc_id: str, principal: Principal = Depends(on_doc(CAP_INGEST))) -> Response:
    await ops.require_document(registry(), principal, doc_id, WRITE)
    return await _forward(_kb(doc_id), "POST", f"/v1/documents/{doc_id}/questions/regenerate", "questions")


@router.put("/chunks/{chunk_id}/questions")
async def put_chunk_questions(chunk_id: str, request: Request,
                              principal: Principal = Depends(need(CAP_MANAGE))) -> Response:
    backend = _kb(chunk_id)
    if principal.user is not None:
        kb_id = known_kb("chunk", chunk_id)
        if kb_id is None:
            raise AuthError(409, "请重新打开这份文档的分块，再编辑问题")
        authorize(principal, kb_id, MANAGE, request.url.path)
    await ops.require_end_user(principal, backend, WRITE)
    if ops.protected(principal, backend):
        require(backend, "questions")
        chunk = await ops.write_target(backend, f"/v1/chunks/{chunk_id}")
        await _require_write_target(backend, principal, chunk)
    return await _forward(
        backend, "PUT", f"/v1/chunks/{chunk_id}/questions", "questions", json=await request.json()
    )


# ---- uploads -------------------------------------------------------------------


# A session lives on the backend that owns the knowledge base; its upload_id carries that backend's prefix.
@router.post("/uploads", status_code=201)
async def init_upload(request: Request, principal: Principal = Depends(need(CAP_INGEST))) -> Response:
    body = await request.json()
    kb_id = body.get("kb_id")
    kb_id_str = str(kb_id or "")
    backend = _kb(kb_id_str)
    if backend.type == "ojw-knora":
        identity = [principal.name, getattr(principal.user, "tenant", None), getattr(principal.user, "user", None)]
        body["_owner"] = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    authorize(principal, kb_id_str, ACCESS_WRITE, request.url.path)
    await _require_upload_access(principal, kb_id, backend)
    admission = state().uploads.admit(
        kb_id_str, str(body.get("folder_path") or ""), str(body.pop("upload_batch_id", "") or ""),
    )
    async with state().uploads.ingest(admission):
        if backend.enterprise_managed:
            fields = ("kb_id", "file_name", "file_size", "folder_path", "sha256")
            body = {k: body[k] for k in fields if k in body}
        response = await finish_ingest(_forward(backend, "POST", "/v1/uploads", "uploads", json=body))
        if response.status_code < 300:
            try:
                upload = json.loads(response.body)
            except (ValueError, AttributeError):
                upload = None
            upload_id = upload.get("upload_id") if isinstance(upload, dict) else None
            if backend.enterprise and (not isinstance(upload_id, str) or not backend.owns(upload_id)):
                raise AuthzNotFound()
            if isinstance(upload_id, str) and upload_id:
                remember("upload", upload_id, kb_id_str)
                state().uploads.register(upload_id, admission)
                owned_kb = isinstance(kb_id, str) and backend.owns(kb_id)
                if backend.config.authz and owned_kb and _kb(upload_id) is backend:
                    state().upload_scopes.remember(upload_id, kb_id)
        state().uploads.check(admission)
    return response


def _upload_kb(principal: Principal, upload_id: str, path: str) -> None:
    if principal.user is None:
        return
    kb_id = known_kb("upload", upload_id)
    if kb_id is None and _kb(upload_id).type == "ojw-knora":
        raise UpstreamError(409, "upload_session_expired", "请重新登记上传会话")
    if kb_id is None:
        raise AuthError(409, "上传会话已失效，请重新上传")
    authorize(principal, kb_id, ACCESS_WRITE, path)


@router.put("/uploads/{upload_id}/parts/{index}")
async def put_part(upload_id: str, index: int, request: Request,
                   principal: Principal = Depends(need(CAP_INGEST))) -> Response:
    _upload_kb(principal, upload_id, request.url.path)
    await _require_upload(principal, upload_id)
    state().uploads.get(upload_id)
    data = bytearray()
    async for piece in request.stream():
        if _kb(upload_id).type == "ojw-knora" and len(data) + len(piece) > 8 * 1024**2:
            raise UpstreamError(413, "bad_part", "分片过大")
        data.extend(piece)
    data = bytes(data)
    state().uploads.get(upload_id)
    return await _forward(
        _kb(upload_id),
        "PUT",
        f"/v1/uploads/{upload_id}/parts/{index}",
        "uploads",
        content=data,
        headers={"Content-Type": "application/octet-stream"},
        timeout=300,
    )


@router.post("/uploads/{upload_id}/complete", status_code=201)
async def complete_upload(upload_id: str, request: Request,
                          principal: Principal = Depends(need(CAP_INGEST))) -> Response:
    _upload_kb(principal, upload_id, request.url.path)
    await _require_upload(principal, upload_id)
    admission = state().uploads.get(upload_id)
    async with state().uploads.ingest(admission):
        response = await finish_ingest(_ingest_document(
            principal, admission.kb_id, f"/v1/uploads/{upload_id}/complete", "uploads",
            timeout=httpx.Timeout(FILE_INGEST_TIMEOUT_S, connect=10),
        ))
        state().uploads.check(admission)
        state().upload_scopes.forget(upload_id)
        return response


async def _require_upload(principal: Principal, upload_id: str) -> None:
    backend = _kb(upload_id)
    kb_id = state().upload_scopes.lookup(upload_id)
    if backend.enterprise_managed and state().uploads.get(upload_id).kb_id != kb_id:
        raise AuthzNotFound()
    await ops.require_end_user(principal, backend, UPLOAD if backend.enterprise_managed else WRITE, resource_id=kb_id)
    if ops.protected(principal, backend):
        await _require_upload_access(principal, kb_id, backend)


# ---- search -------------------------------------------------------------------


@router.post("/search")
async def search(request: Request, principal: Principal = Depends(need(CAP_RETRIEVE))) -> dict:
    body = await request.json()
    query = str(body.get("query") or "").strip()
    if not query:
        raise UpstreamError(400, "bad_request", "query 不能为空")
    kb_ids = default_scope(principal, body.get("kb_ids"))
    top_k = max(1, min(int(body.get("top_k") or 8), 50))
    extra = {k: v for k, v in body.items() if k not in {"kb_ids", "top_k"}}
    hits, failed, traces, warnings = await ops.search(registry(), kb_ids, extra, top_k, principal=principal)
    out: dict = {"query": query, "items": hits}
    if failed:
        out["failed_backends"] = failed
    if warnings:
        out["warnings"] = warnings
    # a trace describes one backend's pipeline; several cannot be merged into one
    if len(traces) == 1:
        out["trace"] = traces[0]
    return out


@router.post("/grep")
async def grep(request: Request, principal: Principal = Depends(need(CAP_RETRIEVE))) -> dict:
    body = await request.json()
    kb_ids = default_scope(principal, body.get("kb_ids"))
    return await ops.grep(
        registry(),
        kb_ids,
        str(body.get("pattern") or ""),
        principal=principal,
        max_results=max(1, min(int(body.get("max_results") or 50), ops.GREP_MAX_RESULTS)),
        max_lines_per_doc=max(1, min(int(body.get("max_lines_per_doc") or 10), ops.GREP_MAX_LINES_PER_DOC)),
    )


# ---- wiki ---------------------------------------------------------------------


# the contract's wiki endpoints; anything else would reach other backend paths with the gateway's credential
WIKI_ENDPOINTS = {
    "GET": {"status", "pages", "page", "graph"},
    "PUT": {"page"},
    "DELETE": {"page"},
    "POST": {"rebuild", "finalize"},
}


@router.api_route("/kbs/{kb_id}/wiki/{rest}", methods=["GET", "POST", "PUT", "DELETE"])
async def wiki(kb_id: str, rest: str, request: Request) -> Response:
    if rest not in WIKI_ENDPOINTS[request.method]:
        raise UpstreamError(404, "not_found", f"没有这个 Wiki 接口：{request.method} {rest}")
    write = request.method != "GET"
    principal = await caller(request, CAP_MANAGE if write else CAP_RETRIEVE, with_allowlist=False)
    backend = _kb(kb_id)
    authorize(principal, kb_id, MANAGE if write else READ, request.url.path)
    await ops.require_kb(registry(), principal, kb_id, WRITE if write else VIEW)
    if not write and rest != "page" and await da_documents.restricted(backend, principal, kb_id):
        raise AuthzNotFound()
    body = await request.body()
    response = await _forward(
        backend,
        request.method,
        f"/v1/kbs/{kb_id}/wiki/{rest}",
        "wiki.write" if write else "wiki.read",
        params=dict(request.query_params),
        content=body or None,
        headers={"Content-Type": request.headers.get("content-type", "application/json")} if body else None,
    )
    if not write and rest == "page" and ops.protected(principal, backend):
        page = json.loads(response.body)
        await ops.require_wiki_sources(registry(), principal, backend, kb_id, page)
    return response


# ---- v1.1: actions, jobs, views, settings, evidence, export, folders (contract section 9) -------------

_DECLARED_ID = re.compile(r"^[a-z][a-z0-9_]*$")


def _declared(backend: Backend, key: str, entry_id: str, scope: str, feature: str) -> dict:
    """Only what the backend declared is forwarded, so no other backend path is reachable through here."""

    require(backend, feature)
    entry = backend.entry(key, entry_id, scope) if _DECLARED_ID.match(entry_id) else None
    if entry is None:
        kind = "操作" if key == "actions" else "视图"
        raise UpstreamError(501, "unsupported", f"{backend.config.label} 没有这个{kind}：{entry_id}", backend.id)
    return entry


async def _action(backend: Backend, scope: str, item_id: str, action: str, request: Request,
                  principal: Principal, kb_id: str | None) -> Response:
    _declared(backend, "actions", action, scope, "actions")
    body = await request.body()
    params = (await request.json() if body else {}).get("params") or {}
    if not isinstance(params, dict):
        raise UpstreamError(400, "bad_request", "params 必须是对象")
    path = f"/v1/{'kbs' if scope == 'kb' else 'documents'}/{item_id}/actions/{action}"
    response = await backend.send("POST", path, json={"params": params}, timeout=600)
    if backend.enterprise and response.content:
        job = response.json().get("job")
        if job is not None:
            job_id = job.get("id")
            if not kb_id or job.get("kb_id") != kb_id:
                raise AuthzNotFound()
            if not isinstance(job_id, str) or not backend.owns(job_id):
                raise AuthzNotFound()
            state().authz.store.start_job(backend.id, job_id, principal.user, kb_id)
    return _relay(response)


@router.post("/kbs/{kb_id}/actions/{action}")
async def kb_action(
    kb_id: str, action: str, request: Request, principal: Principal = Depends(on_kb(CAP_MANAGE))
) -> Response:
    await ops.require_kb(registry(), principal, kb_id, WRITE)
    return await _action(_kb(kb_id), "kb", kb_id, action, request, principal, kb_id)


@router.post("/documents/{doc_id}/actions/{action}")
async def document_action(
    doc_id: str, action: str, request: Request, principal: Principal = Depends(on_doc(CAP_MANAGE))
) -> Response:
    kb_id = await ops.require_document(registry(), principal, doc_id, WRITE)
    return await _action(_kb(doc_id), "document", doc_id, action, request, principal, kb_id)


async def _enterprise_job(principal: Principal, backend: Backend, job_id: str, action: str,
                          *, report: bool = False) -> Response:
    kb_id = state().authz.store.jobs(backend.id, principal.user).get(job_id)
    if not kb_id:
        raise AuthzNotFound()
    await ops.require_kb(registry(), principal, kb_id, WRITE if backend.enterprise_managed else action, owner=backend)
    response = await _forward(backend, "GET", f"/v1/jobs/{job_id}", "jobs", params={"report": str(report).lower()})
    job = json.loads(response.body)
    if job.get("id") != job_id or job.get("kb_id") != kb_id:
        raise AuthzNotFound()
    return response


async def _job_kb(principal: Principal, job_id: str, action: str, path: str) -> None:
    """A job names its knowledge base (contract 9.2); a job without one is a deployment job."""
    if principal.user is None:
        return
    job = await _kb(job_id).json("GET", f"/v1/jobs/{job_id}")
    kb_id = job.get("kb_id") if isinstance(job, dict) else None
    if kb_id:
        authorize(principal, str(kb_id), action, path)
    else:
        _require_admin(principal)


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, request: Request, report: bool = False,
                  principal: Principal = Depends(need(CAP_RETRIEVE))) -> Response:
    backend = _kb(job_id)
    if backend.enterprise:
        return await _enterprise_job(principal, backend, job_id, VIEW, report=report)
    await _job_kb(principal, job_id, READ, request.url.path)
    await ops.require_end_user(principal, backend, VIEW)
    response = await _forward(backend, "GET", f"/v1/jobs/{job_id}", "jobs", params={"report": str(report).lower()})
    if ops.protected(principal, backend):
        job = json.loads(response.body)
        if not job.get("kb_id") and job.get("doc_id") and _kb(job["doc_id"]) is backend:
            await ops.require_document(registry(), principal, job["doc_id"])
        else:
            await ops.require_kb(registry(), principal, job.get("kb_id"), VIEW, owner=backend)
    return response


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, request: Request, principal: Principal = Depends(need(CAP_MANAGE))) -> Response:
    backend = _kb(job_id)
    if backend.enterprise:
        await _enterprise_job(principal, backend, job_id, WRITE)
        return await _forward(backend, "POST", f"/v1/jobs/{job_id}/cancel", "jobs")
    await _job_kb(principal, job_id, MANAGE, request.url.path)
    await ops.require_end_user(principal, backend, WRITE)
    if ops.protected(principal, backend):
        require(backend, "jobs")
        job = await ops.write_target(backend, f"/v1/jobs/{job_id}")
        await _require_write_target(backend, principal, job)
    return await _forward(backend, "POST", f"/v1/jobs/{job_id}/cancel", "jobs")


async def _require_write_target(backend: Backend, principal: Principal, target: dict) -> None:
    doc_id = target.get("doc_id")
    kb_id = target.get("kb_id")
    owned_doc = isinstance(doc_id, str) and bool(doc_id) and _kb(doc_id) is backend
    if not kb_id and owned_doc:
        await ops.require_document(registry(), principal, doc_id, WRITE)
    else:
        await ops.require_kb(registry(), principal, kb_id, WRITE, owner=backend)


@router.get("/kbs/{kb_id}/jobs")
async def list_jobs(
    kb_id: str, status: str | None = None, principal: Principal = Depends(on_kb(CAP_RETRIEVE))
) -> Response:
    await ops.require_kb(registry(), principal, kb_id, VIEW)
    backend = _kb(kb_id)
    if backend.enterprise_managed and kb_id not in await state().authz.decisions(principal, WRITE, {kb_id}):
        return JSONResponse({"items": []})
    response = await _forward(
        backend, "GET", f"/v1/kbs/{kb_id}/jobs", "jobs", params={"status": status} if status else None
    )
    if backend.enterprise:
        jobs = state().authz.store.jobs(backend.id, principal.user)
        items = []
        for job in json.loads(response.body)["items"]:
            if job.get("kb_id") == kb_id and jobs.get(job.get("id")) == kb_id:
                items.append(job)
        return JSONResponse({"items": items})
    return response


async def _view(backend: Backend, scope: str, item_id: str, view: str) -> Response:
    _declared(backend, "views", view, scope, "views")
    # views are written by the backend from the documents, like summaries
    return _guarded(
        _relay(await backend.send("GET", f"/v1/{'kbs' if scope == 'kb' else 'documents'}/{item_id}/views/{view}"))
    )


@router.get("/kbs/{kb_id}/views/{view}")
async def kb_view(kb_id: str, view: str, principal: Principal = Depends(on_kb(CAP_RETRIEVE))) -> Response:
    await ops.require_kb(registry(), principal, kb_id, VIEW)
    if await da_documents.restricted(_kb(kb_id), principal, kb_id):
        raise AuthzNotFound()
    return await _view(_kb(kb_id), "kb", kb_id, view)


@router.get("/documents/{doc_id}/views/{view}")
async def document_view(doc_id: str, view: str, principal: Principal = Depends(on_doc(CAP_RETRIEVE))) -> Response:
    await ops.require_document(registry(), principal, doc_id)
    return await _view(_kb(doc_id), "document", doc_id, view)


# backend-wide settings: same capability as creating knowledge bases, the values may name endpoints and models
@router.get("/settings")
async def get_backend_settings(backend: str | None = None,
                               principal: Principal = Depends(need(CAP_MANAGE))) -> Response:
    if principal.user:
        return JSONResponse(PersonalSettings(principal).preferences(registry().get(backend)))
    _require_admin(principal)
    return await _forward(registry().get(backend), "GET", "/v1/settings", "settings")


@router.put("/settings")
async def put_backend_settings(
    request: Request, backend: str | None = None, principal: Principal = Depends(need(CAP_MANAGE))
) -> Response:
    values = await request.json()
    if not isinstance(values, dict):
        raise UpstreamError(400, "bad_request", "设置必须是对象")
    if principal.user:
        personal = PersonalSettings(principal)
        return JSONResponse(personal.preferences(registry().get(backend), values, save=True))
    _require_admin(principal)
    return await _forward(
        registry().get(backend), "PUT", "/v1/settings", "settings", json=values,
        timeout=httpx.Timeout(120.0, connect=10.0),
    )


@router.post("/settings/test")
async def test_backend_settings(
    request: Request, backend: str | None = None, principal: Principal = Depends(need(CAP_MANAGE))
) -> Response:
    values = await request.json()
    if not isinstance(values, dict):
        raise UpstreamError(400, "bad_request", "请求体必须是对象")
    if principal.user:
        personal = PersonalSettings(principal)
        return JSONResponse(personal.preferences(registry().get(backend), values, save=False))
    _require_admin(principal)
    return await _forward(
        registry().get(backend), "POST", "/v1/settings/test", "settings", json=values,
        timeout=httpx.Timeout(120.0, connect=10.0),
    )


def _parser_settings(principal: Principal = Depends(need(CAP_MANAGE, with_allowlist=False))):
    if principal.user:
        return PersonalSettings(principal)
    _require_admin(principal)
    return state()


def _parser_status(settings, kind: str):
    return settings.status(kind, registry().backends)


@router.get("/mineru")
async def get_mineru(settings=Depends(_parser_settings)) -> dict:
    """What the page opens on, without asking any backend or MinerU: the saved setting and the kept checks."""

    return {
        "saved": settings.mineru.load(),
        "modes": list(mineru.MODES),
        "checks": settings.mineru_checks.all(),
        "backends": settings.status("mineru", registry().backends) if isinstance(settings, PersonalSettings) else mineru.brief(registry()),
    }


@router.get("/mineru/status")
async def get_mineru_status(settings=Depends(_parser_settings)) -> dict:
    """Each backend's MinerU setting in effect and whether it reaches MinerU now (asks every backend)."""

    if isinstance(settings, PersonalSettings):
        return {"backends": _parser_status(settings, "mineru")}
    return {"backends": await mineru.current(registry())}


@router.put("/mineru")
async def put_mineru(request: Request, settings=Depends(_parser_settings)) -> dict:
    setting = mineru.check(await request.json())
    # a mode this MinerU was found unable to run is refused (until the user checks it again)
    found = settings.mineru_checks.mode(setting["api_url"], setting["mode"]) if setting["enabled"] else None
    if found is not None and found["supported"] is False:
        raise UpstreamError(400, "mode_unsupported", found["message"] or "这台 MinerU 不支持这个解析模式")
    settings.mineru.save(setting)
    backends = (_parser_status(settings, "mineru") if isinstance(settings, PersonalSettings)
                else await mineru.apply(registry(), setting))
    return {"saved": setting, "modes": list(mineru.MODES), "backends": backends}


@router.post("/mineru/test")
async def test_mineru(request: Request, settings=Depends(_parser_settings)) -> dict:
    body = await request.json()
    url = mineru.check_url(body.get("api_url") if isinstance(body, dict) else None)
    if not url:
        raise UpstreamError(400, "bad_request", "请填写 MinerU 访问地址")
    entry = {"tested_at": int(time.time()), "backends": await mineru.test(registry(), url)}
    settings.mineru_checks.put_connectivity(url, entry)
    return {"api_url": url, **entry}


@router.post("/mineru/check")
async def check_mineru_mode(request: Request, settings=Depends(_parser_settings)) -> dict:
    """Whether the MinerU at ``api_url`` can parse in ``mode``: a one-page synthetic PDF, parsed for real."""

    body = await request.json()
    if not isinstance(body, dict):
        raise UpstreamError(400, "bad_request", "请求体必须是对象")
    url = mineru.check_url(body.get("api_url"))
    if not url:
        raise UpstreamError(400, "bad_request", "请填写 MinerU 访问地址")
    mode = body.get("mode")
    if mode not in mineru.MODES:
        raise UpstreamError(400, "bad_request", f"解析模式只能是 {' / '.join(mineru.MODES)}")
    return {"api_url": url, **await mineru_trial.trial(url, mode, settings.mineru_checks, fresh=bool(body.get("fresh")))}


# the deployment's speech-to-text and video-understanding settings (contract 9.10), handed over like MinerU's
@router.get("/media/{kind}")
async def get_media(kind: str, settings=Depends(_parser_settings)) -> dict:
    """What the page opens on, without asking any backend: the saved setting (key masked)."""

    kind = media.check_kind(kind)
    backends = _parser_status(settings, kind) if isinstance(settings, PersonalSettings) else media.brief(registry())
    return {"kind": kind, "saved": media.masked(settings.media.load(kind)), "backends": backends}


@router.get("/media/{kind}/status")
async def get_media_status(kind: str, settings=Depends(_parser_settings)) -> dict:
    """Each backend's setting in effect and whether it reaches the service now (asks every backend)."""

    if isinstance(settings, PersonalSettings):
        return {"backends": _parser_status(settings, media.check_kind(kind))}
    return {"backends": await media.current(registry(), media.check_kind(kind))}


@router.put("/media/{kind}")
async def put_media(kind: str, request: Request, settings=Depends(_parser_settings)) -> dict:
    kind = media.check_kind(kind)
    setting = media.check(kind, await request.json(), settings.media.load(kind))
    if isinstance(settings, PersonalSettings) and setting["enabled"] and not setting["api_url"]:
        raise UpstreamError(400, "bad_request", "请填写个人服务地址")
    settings.media.save(kind, setting)
    if isinstance(settings, PersonalSettings):
        return {"kind": kind, "saved": media.masked(setting), "backends": _parser_status(settings, kind)}
    return {"kind": kind, "saved": media.masked(setting), "backends": await media.apply(registry(), kind, setting)}


@router.post("/media/{kind}/test")
async def test_media(kind: str, request: Request, settings=Depends(_parser_settings)) -> dict:
    kind = media.check_kind(kind)
    body = await request.json()
    if not isinstance(body, dict):
        raise UpstreamError(400, "bad_request", "请求体必须是对象")
    url = media.check_url(body.get("api_url"), media.KINDS[kind])
    if isinstance(settings, PersonalSettings) and not url:
        raise UpstreamError(400, "bad_request", "请填写个人服务地址")
    key = body.get("api_key") if isinstance(body.get("api_key"), str) else ""
    if key == media.MASK:
        key = (settings.media.load(kind) or {}).get("api_key") or ""
    model = str(body.get("model") or "").strip()[:media.MAX_MODEL_CHARS]
    return {"api_url": url, "tested_at": int(time.time()),
            "backends": await media.test(registry(), kind, url, key, model)}


@router.get("/evidence/{anchor_id}")
async def get_evidence(anchor_id: str, principal: Principal = Depends(need(CAP_RETRIEVE))) -> dict:
    # anchors are "{docId}:{type}:{index}": the document id decides the backend
    doc_id = anchor_id.split(":", 1)[0]
    backend = _kb(doc_id)
    await ops.require_end_user(principal, backend, RETRIEVE)
    require(backend, "evidence")
    if backend.enterprise:
        expected = await ops.require_document(registry(), principal, doc_id, RETRIEVE)
    evidence = await backend.json("GET", f"/v1/evidence/{anchor_id}")
    if not isinstance(evidence, dict):
        raise UpstreamError(502, "backend_error", f"{backend.config.label} 返回的证据格式不对", backend.id)
    if backend.enterprise:
        if evidence.get("doc_id") != doc_id or evidence.get("kb_id") != expected:
            raise AuthzNotFound()
        if backend.enterprise_managed and evidence.get("anchor_id", anchor_id) != anchor_id:
            raise AuthzNotFound()
    # a scoped connection only reads evidence from its own knowledge bases
    if principal.scoped and evidence.get("kb_id") not in principal.kb_allowlist:
        raise AuthError(403, "knowledge base outside this connection's scope")
    await ops.require_kb(registry(), principal, evidence.get("kb_id"), RETRIEVE, owner=backend)
    return evidence


@router.get("/documents/{doc_id}/export/{fmt}")
async def export_doc(doc_id: str, fmt: str, principal: Principal = Depends(on_doc(CAP_RETRIEVE))) -> StreamingResponse:
    backend = _kb(doc_id)
    await ops.require_document(registry(), principal, doc_id, EXPORT)
    require(backend, "documents.export")
    if fmt not in backend.declared("export_formats"):
        raise UpstreamError(501, "unsupported", f"{backend.config.label} 不能导出为 {fmt}", backend.id)
    return await _stream(backend, f"/v1/documents/{doc_id}/export/{fmt}", "documents.export")


@router.get("/kbs/{kb_id}/folders")
async def list_folders(kb_id: str, principal: Principal = Depends(on_kb(CAP_RETRIEVE))) -> Response:
    await ops.require_kb(registry(), principal, kb_id, VIEW)
    backend = _kb(kb_id)
    if await da_documents.restricted(backend, principal, kb_id):
        require(backend, "folders")
        overview, _ = await da_documents.overview(backend, principal, kb_id, folders=True)
        return JSONResponse(overview)
    return await _forward(backend, "GET", f"/v1/kbs/{kb_id}/folders", "folders")


@router.delete("/kbs/{kb_id}/folders", status_code=204)
async def delete_folder(
    kb_id: str, path: str = Query(..., min_length=1), principal: Principal = Depends(on_kb(CAP_INGEST))
) -> Response:
    await ops.require_kb(registry(), principal, kb_id, WRITE)
    path = normalize_folder(path)
    if not path:
        raise UpstreamError(400, "bad_request", "文件夹路径不能为空")
    backend = _kb(kb_id)
    require(backend, "folders.delete")

    async def remove() -> Response:
        removed = []
        if backend.enterprise_managed:
            params = {"folder": path, "recursive": "true", "include_summary": "false"}
            async for items in da_documents.pages(backend, kb_id, params):
                for doc in items:
                    folder = normalize_folder(doc.get("folder_path") or "")
                    if folder == path or folder.startswith(f"{path}/"):
                        removed.append(doc["id"])
        response = await _forward(
            backend, "DELETE", f"/v1/kbs/{kb_id}/folders", "folders.delete", params={"path": path}
        )
        if removed and response.status_code == 204:
            await state().authz.sync_documents(principal, kb_id, [], remove_ids=removed)
        return response

    async with state().uploads.delete(kb_id, path):
        return await finish_ingest(remove())
