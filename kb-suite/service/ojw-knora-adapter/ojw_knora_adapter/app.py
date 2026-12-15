"""knowledge-provider/v1 routes backed by OJW-Knora."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse

from kb_provider_kit import CONTRACT, Ids, ProviderError, check_bearer, install_error_handler, not_found, segment
from kb_provider_kit import mineru as kit
from kb_provider_kit import reading, textfiles
from .resumable import FileBody, ResumableStore, atomic, lock_for

from . import __version__, mapping
from .client import Ojw, get_settings, idempotency_key
from .media import TRANSCRIPT_SUFFIX, Media, Mineru, is_media
from .originals import Originals, Requeue
from .media_worker import media_server

logger = logging.getLogger(__name__)

FEATURES = [
    "kbs.write", "ingest.file", "ingest.text", "uploads", "documents.delete", "documents.reprocess",
    "documents.file", "documents.file.range", "content.structure", "grep", "evidence", "search.options",
    "folders", "folders.delete", "mineru.settings", "media.settings",
]
# used until OJW's /v1/me answers
FALLBACK_TYPES = ["pdf", "docx", "pptx", "xlsx", "txt", "md", "csv", "json"]
FORMATS_TTL_S = 60.0
# OJW takes at most 30 knowledge bases per search and returns at most 100 results
SEARCH_KB_BATCH = 30
MAX_TOP_K = 50
# documents whose content is read to give search hits their line and chunk seq, at a time
HIT_DOCS = 20
HIT_CONCURRENCY = 8
# contents kept per build (a build's content never changes), and build recipes
CONTENT_CACHE = 16
RECIPE_CACHE = 4096
MAX_NAME_CHARS = 200
# documents deleted at a time when a folder is deleted, and looked up at a time for the folders of search hits
DOC_CONCURRENCY = 8

_client: Ojw | None = None
_originals: Originals | None = None
_requeue: Requeue | None = None
_mineru: Mineru | None = None
_media: Media | None = None
_formats: tuple[float, list[str]] | None = None
_contents: OrderedDict[tuple[str, str], dict] = OrderedDict()
_recipes: dict[str, tuple[int, int]] = {}
# one folder creation at a time per knowledge base, so parallel uploads into a new folder share it
_folder_locks: dict[str, asyncio.Lock] = {}


def oj() -> Ojw:
    if _client is None:
        raise RuntimeError("adapter not started")
    return _client


def originals() -> Originals:
    if _originals is None:
        raise RuntimeError("adapter not started")
    return _originals


def requeue() -> Requeue:
    if _requeue is None:
        raise RuntimeError("adapter not started")
    return _requeue


def mineru() -> Mineru:
    if _mineru is None:
        raise RuntimeError("adapter not started")
    return _mineru


def media() -> Media:
    if _media is None:
        raise RuntimeError("adapter not started")
    return _media


def _doc_view(raw: dict, folders: dict[str, str] | None = None, stored: dict | None = None,
              requeued: bool = False) -> dict:
    view = mapping.doc_view(raw, ids(), folders, stored, requeued)
    return media().overlay(view, str(raw.get("id") or "")) if _media is not None else view


def ids() -> Ids:
    return Ids(get_settings().id_prefix)


def authorized(request: Request) -> None:
    check_bearer(request, get_settings().adapter_key)


def create_app(client: Ojw | None = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        global _client, _originals, _requeue, _mineru, _media, _formats
        _client = client or Ojw.from_settings()
        _originals = Originals()
        _requeue = Requeue()
        _mineru = Mineru(get_settings().state_dir)
        _media = Media(get_settings().state_dir)
        _formats = None
        _contents.clear()
        _recipes.clear()
        _folder_locks.clear()
        watcher = asyncio.create_task(_requeue_loop(get_settings().requeue_interval_s), name="ojw-requeue")
        async with media_server(_media, _mineru):
            yield
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        await _client.aclose()
        _client = _originals = _requeue = _mineru = _media = None

    app = FastAPI(title="ojw-knora-adapter", version=__version__, lifespan=lifespan)
    install_error_handler(app)

    @app.get("/healthz")
    async def healthz() -> dict:
        if not await oj().health():
            raise ProviderError(503, "backend_unavailable", "OJW-Knora 不可用")
        return {"status": "ok"}

    app.include_router(_router())
    return app


# ---- OJW reads shared by the routes -------------------------------------------------------

async def file_types() -> list[str]:
    global _formats
    now = time.monotonic()
    if not (_formats and _formats[0] > now):
        try:
            me = await oj().data("GET", "/v1/me") or {}
            found = [str(f).lower().lstrip(".") for f in me.get("supported_formats") or []]
            _formats = (now + FORMATS_TTL_S, found or FALLBACK_TYPES)
        except ProviderError:
            pass
    base = list(_formats[1] if _formats else FALLBACK_TYPES)
    extra = (mineru().image_types() if _mineru is not None else []) + (media().file_types() if _media is not None else [])
    for ext in extra:
        if ext not in base:
            base.append(ext)
    return base


async def kb_raws() -> list[dict]:
    return [k for k in await oj().data("GET", "/v1/kbs") or [] if mapping.is_listed(k)]


async def kb_raw(raw_kb: str) -> dict:
    raw = await oj().data("GET", f"/v1/kbs/{segment(raw_kb, '知识库')}")
    if not raw or not mapping.is_listed(raw):
        raise not_found("知识库")
    return raw


async def folder_rows(raw_kb: str, *, fresh: bool = False) -> list[dict]:
    return await oj().data("GET", f"/v1/kbs/{segment(raw_kb)}/folders", fresh=fresh) or []


async def folder_map(raw_kb: str, *, fresh: bool = False) -> dict[str, str]:
    try:
        return mapping.folder_paths(await folder_rows(raw_kb, fresh=fresh))
    except ProviderError:
        return {}


async def ensure_folder(raw_kb: str, path: str) -> str | None:
    """OJW's folder id for a contract folder path, creating the folders missing along it; None for the root."""

    try:
        parts = mapping.folder_parts(path)
    except ValueError:
        raise ProviderError(400, "bad_request", "文件夹路径不合法") from None
    if not parts:
        return None
    async with _folder_locks.setdefault(raw_kb, asyncio.Lock()):
        children: dict[tuple[str, str], str] = {}
        for row in await folder_rows(raw_kb, fresh=True):
            children.setdefault((str(row.get("parent_id") or ""), str(row.get("name") or "")), str(row["id"]))
        parent = ""
        for name in parts:
            found = children.get((parent, name))
            if not found:
                created = await oj().data("POST", f"/v1/kbs/{segment(raw_kb)}/folders",
                                          json={"name": name, **({"parent_id": parent} if parent else {})})
                found = children[(parent, name)] = str(created["id"])
            parent = found
        return parent


async def doc_views(raw_kb: str, *, fresh: bool = False) -> list[dict]:
    listed = await oj().data("GET", f"/v1/kbs/{segment(raw_kb, '知识库')}/documents", fresh=fresh) or []
    folders = await folder_map(raw_kb, fresh=fresh) if any(doc.get("folder_id") for doc in listed) else {}
    stored, waiting = await asyncio.gather(asyncio.to_thread(originals().all_meta), asyncio.to_thread(requeue().all))
    return [_doc_view(d, folders, stored.get(str(d["id"])), str(d["id"]) in waiting)
            for d in listed]


async def doc_raw(raw_doc: str) -> dict:
    raw = await oj().data("GET", f"/v1/documents/{segment(raw_doc, '文档')}")
    if not raw or raw.get("state", "active") != "active":
        raise not_found("文档")
    return raw


async def content_of(raw_doc: str, version_id: str | None, build_id: str | None) -> dict:
    """OJW's content of one build (``text``, ``layout``, ``build_id``); an empty text before the first build."""

    if not build_id:
        return {"text": "", "layout": {"kind": "text", "segments": []}, "build_id": None, "version_id": None}
    key = (raw_doc, build_id)
    if key in _contents:
        _contents.move_to_end(key)
        return _contents[key]
    params = {"build_id": build_id, **({"version_id": version_id} if version_id else {})}
    content = await oj().data("GET", f"/v1/documents/{segment(raw_doc, '文档')}/content", params=params)
    content = {
        "text": str(content.get("text") or ""), "layout": content.get("layout") or {"kind": "text", "segments": []},
        "build_id": content.get("build_id"), "version_id": content.get("version_id"),
    }
    if len(content["text"]) > 4 * 1024**2:
        return content
    _contents[key] = content
    while len(_contents) > CONTENT_CACHE:
        _contents.popitem(last=False)
    return content


async def spans_of(raw_doc: str, content: dict) -> list[tuple[int, int]]:
    build_id = content.get("build_id")
    if not build_id:
        return []
    if build_id not in _recipes:
        size, overlap = mapping.DEFAULT_CHUNK_SIZE, mapping.DEFAULT_CHUNK_OVERLAP
        try:
            recipe = await oj().data(
                "GET", f"/v1/documents/{segment(raw_doc)}/builds/{segment(build_id)}/recipe",
                params={"version_id": content.get("version_id") or ""},
            )
            config = (recipe or {}).get("config") or {}
            size = int(config.get("chunk_size") or size)
            overlap = int(config.get("chunk_overlap") if config.get("chunk_overlap") is not None else overlap)
        except ProviderError:
            logger.warning("build recipe unreadable; default chunk windows used")
        if len(_recipes) >= RECIPE_CACHE:
            _recipes.clear()
        _recipes[build_id] = (size, overlap)
    size, overlap = _recipes[build_id]
    return mapping.windows(len(content["text"]), size, overlap)


async def active_content(doc_id: str) -> tuple[dict, dict]:
    """(OJW document, content of its active build) for a contract document id."""

    raw = await doc_raw(ids().inp(doc_id, "文档"))
    return raw, await content_of(str(raw["id"]), raw.get("active_version_id"), raw.get("active_build_id"))


async def retry_job(raw: dict, job: dict) -> None:
    """OJW's retry of a document's failed build (its rebuild needs a published version first)."""

    await oj().data("POST", f"/v1/jobs/{segment(str(job['id']))}/retry", json={"document_revision": raw["revision"]},
                    headers={"If-Match": f'"{job.get("fence") or 0}"'})


async def retry_moved() -> None:
    """Retry the builds that a folder move made stale, once OJW has failed them; forget settled documents."""

    settled: list[str] = []
    for raw_doc, build in (await asyncio.to_thread(requeue().all)).items():
        try:
            raw = await oj().data("GET", f"/v1/documents/{segment(raw_doc)}") or {}
        except ProviderError as exc:
            if exc.status == 404:
                settled.append(raw_doc)
            continue
        job = raw.get("processing") or {}
        stale = raw.get("state", "active") != "active" or raw.get("desired_build_id") != build
        if stale or job.get("build_id") != build or job.get("state") in ("succeeded", "cancelled"):
            settled.append(raw_doc)
        elif job.get("state") == "failed":
            settled.append(raw_doc)
            if job.get("error_code") == mapping.POLICY_CHANGED:
                try:
                    await retry_job(raw, job)
                except ProviderError as exc:
                    logger.warning("retry of a moved document's build refused: %s", exc.code)
    if settled:
        await asyncio.to_thread(requeue().drop, settled)


async def _requeue_loop(interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await retry_moved()
        except Exception:  # noqa: BLE001 - the loop must outlive one bad round
            logger.exception("requeue round failed")


# ---- routes ---------------------------------------------------------------------------------

def _router() -> APIRouter:
    router = APIRouter(prefix="/v1", dependencies=[Depends(authorized)])

    @router.get("/capabilities")
    async def capabilities() -> dict:
        s = get_settings()
        return {
            "contract": CONTRACT, "role": "base",
            "provider": {"type": "ojw-knora", "version": __version__, "label": s.label},
            "features": FEATURES, "file_types": await file_types(),
            "limits": {"max_upload_mb": s.max_file_mb, "max_top_k": MAX_TOP_K},
            "config_schema": mapping.CONFIG_SCHEMA,
            "search_options_schema": mapping.search_options_schema(s.search_mode),
        }

    # ---- the deployment's MinerU setting (contract 9.9), handed over by kb-gateway ----

    @router.get("/mineru")
    async def get_mineru() -> dict:
        return await mineru().view()

    @router.put("/mineru")
    async def put_mineru(request: Request) -> dict:
        return await mineru().take(kit.check_setting(await request.json()))

    @router.post("/mineru/test")
    async def test_mineru(request: Request) -> dict:
        body = await request.json()
        url = kit.check_url(body.get("api_url") if isinstance(body, dict) else None)
        if not url:
            raise ProviderError(400, "bad_request", "请填写 MinerU 访问地址")
        return await mineru().test(url)

    # ---- the deployment's speech-to-text and video-understanding settings (contract 9.10) ----

    def _kind(kind: str) -> str:
        if kind not in ("asr", "video"):
            raise ProviderError(404, "not_found", f"没有这种媒体解析设置：{kind}")
        return kind

    @router.get("/media/{kind}")
    async def get_media(kind: str) -> dict:
        return await media().view(_kind(kind))

    @router.put("/media/{kind}")
    async def put_media(kind: str, request: Request) -> dict:
        return await media().take(_kind(kind), await request.json())

    @router.post("/media/{kind}/test")
    async def test_media(kind: str, request: Request) -> dict:
        from kb_provider_kit import media_settings

        kind = _kind(kind)
        body = await request.json()
        if not isinstance(body, dict):
            raise ProviderError(400, "bad_request", "请求体必须是对象")
        try:
            url = media_settings.check_url(body.get("api_url"), media_settings.KINDS[kind])
        except media_settings.SettingError as exc:
            raise ProviderError(400, "bad_request", str(exc)) from exc
        key = body.get("api_key") if isinstance(body.get("api_key"), str) else ""
        model = str(body.get("model") or "").strip()[:media_settings.MAX_MODEL_CHARS]
        return await media().test(kind, url, key, model)

    # ---- knowledge bases ----

    async def kb_view(raw: dict) -> dict:
        return mapping.kb_view(raw, ids(), await doc_views(str(raw["id"])))

    @router.get("/kbs")
    async def list_kbs() -> dict:
        return {"items": list(await asyncio.gather(*(kb_view(k) for k in await kb_raws())))}

    @router.get("/kbs/{kb_id}")
    async def get_kb(kb_id: str) -> dict:
        return await kb_view(await kb_raw(ids().inp(kb_id, "知识库")))

    async def workspace() -> str:
        configured = get_settings().workspace_id
        if configured:
            return configured
        spaces = await oj().data("GET", "/v1/workspaces") or []
        admin = [w for w in spaces if w.get("role") == "admin"] or spaces
        if not admin:
            raise ProviderError(500, "misconfigured", "OJW-Knora 里没有可用的工作空间")
        return str(admin[0]["id"])

    async def patch(raw_kb: str, changes: dict) -> dict:
        current = await kb_raw(raw_kb)
        if changes:
            await oj().data("PATCH", f"/v1/kbs/{segment(raw_kb)}", json=changes,
                            headers={"If-Match": f'"{current.get("revision")}"'})
            current = await kb_raw(raw_kb)
        return current

    @router.post("/kbs", status_code=201)
    async def create_kb(request: Request) -> dict:
        body = await request.json()
        name = str(body.get("name") or "").strip()
        if not name:
            raise ProviderError(400, "bad_request", "知识库名称不能为空")
        created = await oj().data("POST", "/v1/kbs", json={"workspace_id": await workspace(), "name": name})
        changes = {k: v for k, v in mapping.kb_changes(body).items() if k != "name"}
        return await kb_view(await patch(str(created["id"]), changes))

    @router.patch("/kbs/{kb_id}")
    async def patch_kb(kb_id: str, request: Request) -> dict:
        return await kb_view(await patch(ids().inp(kb_id, "知识库"), mapping.kb_changes(await request.json())))

    @router.delete("/kbs/{kb_id}", status_code=204)
    async def delete_kb(kb_id: str) -> Response:
        raw_kb = ids().inp(kb_id, "知识库")
        current = await kb_raw(raw_kb)
        docs = await oj().data("GET", f"/v1/kbs/{segment(raw_kb)}/documents", fresh=True) or []
        # OJW asks for the knowledge base's name as confirmation and deletes it in the background
        await oj().data("POST", f"/v1/kbs/{segment(raw_kb)}/deletion", json={"confirmation": current["name"]},
                        headers={"If-Match": f'"{current.get("revision")}"'})
        await asyncio.to_thread(originals().drop, [str(d["id"]) for d in docs])
        await asyncio.to_thread(media().drop_kb, raw_kb)
        return Response(status_code=204)

    # ---- documents ----

    @router.get("/kbs/{kb_id}/documents")
    async def list_docs(
        kb_id: str,
        status: str | None = None,
        q: str | None = None,
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
        folder: str | None = None,
        recursive: bool = True,
    ) -> dict:
        raw_kb = ids().inp(kb_id, "知识库")
        await kb_raw(raw_kb)
        docs = await doc_views(raw_kb)
        folder = mapping.norm_folder(folder)
        if folder or not recursive:
            docs = [d for d in docs if mapping.in_folder(d, folder, recursive)]
        if status:
            docs = [d for d in docs if d["parse_status"] == status]
        if q and q.strip():
            needle = q.strip().lower()
            docs = [d for d in docs if needle in d["title"].lower()]
        return {"items": docs[offset:offset + limit], "total": len(docs)}

    @router.get("/documents/{doc_id}")
    async def get_doc(doc_id: str, counts: bool = False) -> dict:
        raw = await doc_raw(ids().inp(doc_id, "文档"))
        raw_doc = str(raw["id"])
        folders, stored, waiting = await asyncio.gather(
            folder_map(str(raw.get("kb_id"))), asyncio.to_thread(originals().meta, raw_doc),
            asyncio.to_thread(requeue().all),
        )
        view = _doc_view(raw, folders, stored, raw_doc in waiting)
        if counts and view["parse_status"] == "completed":
            content = await content_of(raw_doc, raw.get("active_version_id"), raw.get("active_build_id"))
            view["l1_chars"] = len(content["text"])
            view["chunk_count"] = len(await spans_of(raw_doc, content))
            if not view["created_at"]:
                versions = await oj().data("GET", f"/v1/documents/{segment(raw_doc)}/versions") or []
                active = next((v for v in versions if v.get("id") == raw.get("active_version_id")), None)
                view["created_at"] = mapping.iso((active or {}).get("created_at"))
        return view

    @router.get("/documents/{doc_id}/content")
    async def get_content(doc_id: str, level: str = Query("L1", pattern="^L[012]$")) -> PlainTextResponse:
        if level == "L2":
            raise ProviderError(501, "unsupported", "OJW-Knora 不提供 L2 解析数据")
        _, content = await active_content(doc_id)
        text = "" if level == "L0" else content["text"]
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")

    @router.get("/documents/{doc_id}/chunks")
    async def get_chunks(doc_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=200)) -> dict:
        raw, content = await active_content(doc_id)
        spans = await spans_of(str(raw["id"]), content)
        doc = ids().out(raw["id"])
        items = [
            mapping.chunk_view(doc, content["text"], seq, spans[seq], content["layout"])
            for seq in range(offset, min(offset + limit, len(spans)))
        ]
        return {"items": items, "total": len(spans), "offset": offset}

    @router.get("/documents/{doc_id}/structure")
    async def get_structure(
        doc_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(30000, ge=0, le=200000),
        heading: str | None = None,
    ) -> dict:
        _, content = await active_content(doc_id)
        return await reading.structure(content["text"], doc_id, offset=offset, limit=limit, heading=heading)

    async def wanted_kbs(kb_ids: list[Any] | None) -> list[str]:
        wanted = [ids().inp(str(k), "知识库") for k in kb_ids or []]
        return wanted or [str(k["id"]) for k in await kb_raws()]

    @router.post("/grep")
    async def grep(request: Request) -> dict:
        body = await request.json()
        docs = [d for kb in await wanted_kbs(body.get("kb_ids")) for d in await doc_views(kb)]

        async def read(doc: dict) -> str:
            return (await active_content(doc["id"]))[1]["text"]

        return await reading.grep(
            docs, read, str(body.get("pattern") or ""),
            max_results=int(body.get("max_results") or 50),
            max_lines_per_doc=int(body.get("max_lines_per_doc") or 10),
        )

    async def find_original(raw: dict) -> str | None:
        """The original's artifact: recorded at upload, else from the evidence of one of the document's chunks."""

        raw_doc, version = str(raw["id"]), raw.get("active_version_id")
        found = await asyncio.to_thread(originals().artifact, raw_doc, version)
        if found:
            return found
        content = await content_of(raw_doc, version, raw.get("active_build_id"))
        query = " ".join(content["text"].split())[:200]
        if not query:
            return None
        hits = await oj().data("POST", "/v1/search", json={
            "query": query, "kb_ids": [raw["kb_id"]], "document_ids": [raw_doc], "top_k": 1,
        }) or []
        if not hits:
            return None
        source = await oj().data("GET", f"/v1/evidence/{segment(hits[0]['evidence_id'])}/source") or {}
        found = source.get("original_artifact_id")
        if found and source.get("document_version_id") == version:
            await asyncio.to_thread(originals().record, raw_doc, str(version), str(found), None)
        return found

    @router.get("/documents/{doc_id}/file")
    async def get_file(doc_id: str, request: Request) -> Response:
        raw = await doc_raw(ids().inp(doc_id, "文档"))
        kept = await asyncio.to_thread(media().original, str(raw["id"]))
        if kept is not None:
            path, meta = kept
            return FileResponse(path, filename=meta["name"], media_type=meta["content_type"],
                                content_disposition_type="inline")
        artifact = await find_original(raw)
        if not artifact:
            raise not_found("原件")
        wanted = {"Range": request.headers["range"]} if request.headers.get("range") else None
        upstream = await oj().send("GET", f"/v1/artifacts/{segment(artifact)}/original", stream=True, headers=wanted)
        passed = {"content-range", "accept-ranges"}
        if "content-encoding" not in upstream.headers:
            passed.add("content-length")
        headers = {k.lower(): v for k, v in upstream.headers.items() if k.lower() in passed}
        headers["content-disposition"] = f"attachment; filename*=UTF-8''{quote(str(raw.get('name') or 'file'))}"

        async def body():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(body(), status_code=upstream.status_code, headers=headers,
                                 media_type=upstream.headers.get("content-type"))

    # ---- ingest ----

    async def ingest_transcript(raw_kb: str, name: str, original_data: bytes, text: str, folder_path: str = "") -> dict:
        """Upload extracted Markdown to OJW-Knora while storing the original file locally for preview."""

        clean_name = name.replace("\\", "/").rsplit("/", 1)[-1]
        upload_name = textfiles.fit_file_name(clean_name, max_chars=MAX_NAME_CHARS - len(TRANSCRIPT_SUFFIX))
        upload_name += TRANSCRIPT_SUFFIX
        encoded = text.encode("utf-8")
        limit = get_settings().max_file_mb * 1024 * 1024
        if len(encoded) > limit:
            raise ProviderError(413, "too_large", f"解析结果超过 {get_settings().max_file_mb}MB 上限")
        folder = await ensure_folder(raw_kb, folder_path)
        staged = await asyncio.to_thread(media().stage, raw_kb, clean_name, original_data)
        try:
            session = await oj().data("POST", f"/v1/kbs/{segment(raw_kb)}/uploads",
                                      json={"name": upload_name, "size": len(encoded)}, headers=idempotency_key())
            upload = segment(session["id"])
            await oj().data("PUT", f"/v1/uploads/{upload}/content", content=encoded)
            done = await oj().data("POST", f"/v1/uploads/{upload}/complete", headers=idempotency_key(),
                                   params={"folder_id": folder} if folder else {})
            raw_doc = str(done["document_id"])
            try:
                await asyncio.to_thread(media().keep, staged, raw_doc)
            except OSError:
                with contextlib.suppress(ProviderError):
                    await oj().send("DELETE", f"/v1/documents/{segment(raw_doc)}")
                raise
            return await ingested(done, len(original_data))
        finally:
            await asyncio.to_thread(shutil.rmtree, staged, True)

    def uploads() -> ResumableStore:
        return ResumableStore(get_settings().upload_dir, ids())

    async def submit_file(raw_kb, name, path, folder_path, upload_id, checksum=None):
        await kb_raw(raw_kb)
        kind = textfiles.file_type(name)
        if kind not in await file_types():
            if is_media(name):
                raise ProviderError(415, "unsupported_type", "请在解析组件中启用对应的媒体服务")
            raise ProviderError(400, "unsupported_file_type", f"OJW-Knora 不支持 .{kind or '无扩展名'} 文件")
        if is_media(name) and not os.getenv("OJW_MEDIA_SOCKET"):
            if path.stat().st_size > 20 * 1024**2:
                raise ProviderError(503, "media_worker_required", "大文件转写需要启用后台媒体处理服务")
            data = await asyncio.to_thread(path.read_bytes)
            ocr = mineru().current() if kind in mineru().image_types() else None
            text = await media().markdown(name, data, ocr)
            return await ingest_transcript(raw_kb, name, data, text, folder_path)
        size = path.stat().st_size
        store = uploads()
        folder = await ensure_folder(raw_kb, folder_path)
        session = store.receipt(upload_id, "session.json")
        if session is None:
            session = await oj().data("POST", f"/v1/kbs/{segment(raw_kb)}/uploads",
                json={"name": textfiles.fit_file_name(name, max_chars=MAX_NAME_CHARS), "size": size},
                headers={"Idempotency-Key": upload_id + "-begin"})
            atomic(store._dir(upload_id) / "session.json", session)
        upload = segment(session["id"])
        status = await oj().data("GET", f"/v1/uploads/{upload}")
        if status["stage"] == "expired":
            session = await oj().data("POST", f"/v1/kbs/{segment(raw_kb)}/uploads",
                json={"name": textfiles.fit_file_name(name, max_chars=MAX_NAME_CHARS), "size": size},
                headers={"Idempotency-Key": upload_id + "-" + upload})
            atomic(store._dir(upload_id) / "session.json", session)
            upload = segment(session["id"])
        if status["stage"] not in {"accepted", "awaiting_completion"}:
            await oj().data("PUT", f"/v1/uploads/{upload}/content", content=FileBody(path),
                            headers={"Content-Length": str(size)}, timeout=900)
        params = {"folder_id": folder} if folder else {}
        if checksum:
            params["sha256"] = checksum
        done = await oj().data("POST", f"/v1/uploads/{upload}/complete", params=params,
                              headers={"Idempotency-Key": upload_id + "-complete"}, timeout=600)
        return await ingested(done, size)

    async def ingested(done: dict, size: int) -> dict:
        raw_doc = str(done["document_id"])
        if done.get("artifact_id") and done.get("version_id"):
            await asyncio.to_thread(originals().record, raw_doc, str(done["version_id"]), str(done["artifact_id"]), size)
        raw = await doc_raw(raw_doc)
        return _doc_view(raw, await folder_map(str(raw.get("kb_id"))),
                         await asyncio.to_thread(originals().meta, raw_doc),
                         raw_doc in await asyncio.to_thread(requeue().all))

    @router.post("/kbs/{kb_id}/documents", status_code=201)
    async def upload(kb_id: str, file: UploadFile = File(...), folder_path: str = Form(""),
                     process_overrides: str = Form("")) -> dict:
        await kb_raw(ids().inp(kb_id, "知识库"))
        store = uploads()
        receipt = await asyncio.to_thread(store.begin, {"kb_id": kb_id, "file_name": file.filename or "upload",
            "file_size": file.size, "folder_path": folder_path}, get_settings().max_file_mb * 1024**2)
        upload_id = receipt["upload_id"]
        try:
            for index in range(receipt["part_count"]):
                await asyncio.to_thread(store.put, upload_id, index, await file.read(store.part_size))
            return await upload_complete(upload_id)
        finally:
            await asyncio.to_thread(store.drop, upload_id)

    @router.post("/uploads", status_code=201)
    async def upload_begin(request: Request) -> dict:
        body = await request.json()
        await kb_raw(ids().inp(str(body.get("kb_id") or ""), "知识库"))
        store = uploads()
        async with lock_for(store.resume_key(body) or "begin"):
            return await asyncio.to_thread(store.begin, body, get_settings().max_file_mb * 1024**2)

    @router.put("/uploads/{upload_id}/parts/{index}")
    async def upload_part(upload_id: str, index: int, request: Request) -> dict:
        store = uploads()
        data = bytearray()
        async for part in request.stream():
            if len(data) + len(part) > store.part_size:
                raise ProviderError(413, "bad_part", "分片过大")
            data.extend(part)
        async with lock_for(upload_id):
            return await asyncio.to_thread(store.put, upload_id, index, data)

    @router.post("/uploads/{upload_id}/complete", status_code=201)
    async def upload_complete(upload_id: str) -> dict:
        async with lock_for(upload_id):
            store = uploads()
            done = store.receipt(upload_id, "done.json")
            if done:
                raw = await doc_raw(ids().inp(done["id"], "文档"))
                return await ingested({"document_id": raw["id"]}, done["size"])
            meta, path = await asyncio.to_thread(store.assemble_file, upload_id)
            doc = await submit_file(ids().inp(meta["kb_id"], "知识库"), meta["file_name"], path,
                                    meta["folder_path"], upload_id, meta["sha256"])
            await asyncio.to_thread(store.finish, upload_id, {"id": doc["id"], "size": meta["file_size"]})
            return doc

    @router.post("/kbs/{kb_id}/documents/text", status_code=201)
    async def text_doc(kb_id: str, request: Request) -> dict:
        raw_kb = ids().inp(kb_id, "知识库")
        await kb_raw(raw_kb)
        body = await request.json()
        text = str(body.get("text") or "")
        if not text.strip():
            raise ProviderError(400, "bad_request", "正文不能为空")
        title = str(body.get("title") or "").strip() or text.strip().split("\n", 1)[0][:60]
        # OJW picks the parser by the name's suffix
        if textfiles.file_type(title) not in ("md", "txt"):
            title = textfiles.fit_text(title, max_chars=MAX_NAME_CHARS - 3) + ".md"
        folder = await ensure_folder(raw_kb, str(body.get("folder_path") or ""))
        done = await oj().data("POST", f"/v1/kbs/{segment(raw_kb)}/documents", headers=idempotency_key(), json={
            "source": {"kind": "text", "name": textfiles.fit_file_name(title, max_chars=MAX_NAME_CHARS), "text": text},
            **({"folder_id": folder} if folder else {}),
        })
        return await ingested(done, len(text.encode()))

    @router.delete("/documents/{doc_id}", status_code=204)
    async def delete_doc(doc_id: str) -> Response:
        raw = await doc_raw(ids().inp(doc_id, "文档"))
        await oj().send("DELETE", f"/v1/documents/{segment(raw['id'])}")
        await asyncio.to_thread(originals().drop, [str(raw["id"])])
        await asyncio.to_thread(media().drop, [str(raw["id"])])
        await asyncio.to_thread(requeue().drop, [str(raw["id"])])
        return Response(status_code=204)

    # ---- folders (contract 9.8) ----

    @router.get("/kbs/{kb_id}/folders")
    async def list_folders(kb_id: str) -> dict:
        raw_kb = ids().inp(kb_id, "知识库")
        await kb_raw(raw_kb)
        docs = await doc_views(raw_kb)
        return {"items": mapping.folders(docs), "stats": mapping.document_stats(docs)}

    @router.delete("/kbs/{kb_id}/folders", status_code=204)
    async def delete_folder(kb_id: str, path: str = "") -> Response:
        folder = mapping.norm_folder(path)
        if not folder:
            raise ProviderError(400, "bad_request", "需要文件夹路径")
        raw_kb = ids().inp(kb_id, "知识库")
        await kb_raw(raw_kb)
        inside = [ids().inp(d["id"]) for d in await doc_views(raw_kb, fresh=True) if mapping.in_folder(d, folder)]
        if not inside:
            raise not_found("文件夹")
        gate = asyncio.Semaphore(DOC_CONCURRENCY)

        async def drop(raw_doc: str) -> None:
            async with gate:
                await oj().send("DELETE", f"/v1/documents/{segment(raw_doc)}")

        # OJW keeps the emptied folders; a folder is listed only while it holds documents
        await asyncio.gather(*(drop(d) for d in inside))
        await asyncio.to_thread(originals().drop, inside)
        await asyncio.to_thread(media().drop, inside)
        return Response(status_code=204)

    @router.post("/documents/{doc_id}/reprocess")
    async def reprocess(doc_id: str) -> dict:
        raw = await doc_raw(ids().inp(doc_id, "文档"))
        job = raw.get("processing") or {}
        if job.get("state") == "failed" and (job.get("recovery") or {}).get("can_retry"):
            await retry_job(raw, job)
        elif raw.get("active_version_id"):
            await oj().data("POST", f"/v1/documents/{segment(raw['id'])}/rebuild", json={"recipe": "text-v1"})
        else:
            raise ProviderError(409, "conflict", "这篇文档还没有处理完成过，OJW-Knora 不能重新处理它；请删除后重新上传")
        raw = await doc_raw(str(raw["id"]))
        return _doc_view(raw, await folder_map(str(raw.get("kb_id"))))

    # ---- search and evidence ----

    @router.post("/search")
    async def search(request: Request) -> dict:
        body = await request.json()
        query = str(body.get("query") or "").strip()
        if not query:
            raise ProviderError(400, "bad_request", "检索词不能为空")
        top_k = max(1, min(int(body.get("top_k") or 8), MAX_TOP_K))
        options = body.get("options") if isinstance(body.get("options"), dict) else {}
        mode = options.get("mode") if options.get("mode") in mapping.SEARCH_MODES else get_settings().search_mode
        raw_kbs = await wanted_kbs(body.get("kb_ids"))
        batches = [raw_kbs[i:i + SEARCH_KB_BATCH] for i in range(0, len(raw_kbs), SEARCH_KB_BATCH)]
        found = await asyncio.gather(*(
            oj().data("POST", "/v1/search", json={"query": query, "kb_ids": batch, "mode": mode, "top_k": top_k})
            for batch in batches
        ))
        results = sorted((r for part in found for r in part or []), key=lambda r: r.get("score") or 0, reverse=True)
        results = results[:top_k]
        places, folders = await asyncio.gather(hit_places(results), hit_folders(results))
        items = [
            mapping.hit_view(r, ids(), *places.get((str(r["document_id"]), str(r.get("build_id"))), (None, None)),
                             folders.get(str(r["document_id"])))
            for r in results
        ]
        for hit in items:
            if hit.get("doc_id") and (hit.get("file_name") or hit.get("title") or "").endswith(TRANSCRIPT_SUFFIX):
                original = media().overlay(hit, ids().inp(hit["doc_id"], "文档"))
                hit.update(title=original["title"], file_name=original["file_name"])
        return {"query": query, "items": items}

    async def hit_folders(results: list[dict]) -> dict[str, str]:
        """``{OJW document id: folder path}`` for the documents of the hits (OJW's results name no folder)."""

        docs = list(dict.fromkeys(str(r["document_id"]) for r in results))
        kbs = list(dict.fromkeys(str(r.get("kb_id")) for r in results if r.get("kb_id")))
        gate = asyncio.Semaphore(DOC_CONCURRENCY)

        async def folder_of(raw_doc: str) -> tuple[str, str | None]:
            async with gate:
                try:
                    return raw_doc, (await doc_raw(raw_doc)).get("folder_id")
                except ProviderError:
                    return raw_doc, None

        found, maps = await asyncio.gather(
            asyncio.gather(*(folder_of(d) for d in docs)), asyncio.gather(*(folder_map(k) for k in kbs))
        )
        paths = {folder: path for m in maps for folder, path in m.items()}
        return {doc: paths.get(str(folder or ""), "") for doc, folder in found}

    async def hit_places(results: list[dict]) -> dict[tuple[str, str], tuple[dict, list]]:
        """Content and chunk windows of the builds the hits come from, for their line and seq."""

        builds = list(dict.fromkeys(
            (str(r["document_id"]), str(r.get("document_version_id")), str(r.get("build_id"))) for r in results
        ))[:HIT_DOCS]
        gate = asyncio.Semaphore(HIT_CONCURRENCY)
        stored = await asyncio.to_thread(originals().all_meta)

        async def one(doc: str, version: str, build: str):
            if (stored.get(doc, {}).get("size") or 0) > 20 * 1024**2:
                return (doc, build), None
            async with gate:
                try:
                    content = await content_of(doc, version, build)
                    return (doc, build), (content, await spans_of(doc, content))
                except ProviderError:
                    return (doc, build), None

        done = await asyncio.gather(*(one(*b) for b in builds))
        return {key: value for key, value in done if value is not None}

    @router.get("/evidence/{anchor_id}")
    async def evidence(anchor_id: str) -> dict:
        parts = anchor_id.split(":")
        if len(parts) != 3 or parts[1] != "ev":
            raise not_found("出处")
        raw_doc = ids().inp(parts[0], "出处")
        source = await oj().data("GET", f"/v1/evidence/{segment(parts[2], '出处')}/source") or {}
        if str(source.get("document_id")) != raw_doc:
            raise not_found("出处")
        try:
            content = await content_of(raw_doc, source.get("document_version_id"), source.get("build_id"))
            text = content["text"]
        except ProviderError:
            text = None
        return mapping.evidence_view(source, anchor_id, ids(), text)

    return router
