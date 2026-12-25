"""knowledge-provider/v1 routes backed by WeKnora."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import time
from typing import Any, Awaitable, Callable

from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse

from kb_provider_kit import (
    CONTRACT, Ids, ProviderError, check_bearer, install_error_handler, not_found, page_span, segment, segments,
)
from kb_provider_kit import mineru as kit
from kb_provider_kit import reading, textfiles
from kb_provider_kit.uploads import UploadStore
from kb_provider_kit import mineru_settings
from kb_provider_kit.identifiers import identifier_terms
from kb_provider_kit.parsing import MINERU_IMAGE_TYPES

from . import __version__, legacy_images, mapping, models_settings
from .authz_admin import AdminWeKnora, authz_admin_router
from .authz_sync.runner import background_sync
from .chunk_stats import ChunkStats
from .client import TenantWeKnora, UpstreamError, WeKnora, get_settings, is_model_failure
from .media import TRANSCRIPT_SUFFIX, Media, is_media
from .mineru import Mineru, Store, allowed_hosts
from .deletions import Deletions

logger = logging.getLogger(__name__)

CHUNK_PAGE = 100
MAX_L1_CHUNKS = 5000
FILE_TYPES = ["pdf", "docx", "doc", "txt", "md", "markdown", "xlsx", "xls", "csv", "pptx", "ppt", "html", "htm", "json"]
FEATURES = [
    "kbs.write", "ingest.file", "ingest.text", "ingest.url", "documents.delete", "documents.reprocess",
    "documents.cancel", "documents.file", "wiki.read", "content.structure", "grep", "uploads", "mineru.settings",
    "folders", "folders.delete", "search.options", "media.settings", "settings",
]
# WeKnora's largest page_size for knowledge lists
DOC_PAGE = 1000
DOC_PAGE_CONCURRENCY = 8
KB_DOCS_CONCURRENCY = 8
# exact identifier recall on search: documents scanned, parallel reads, time budget
EXACT_MAX_DOCS = 300
EXACT_CONCURRENCY = 8
EXACT_BUDGET_S = 8.0
# documents deleted at a time for a folder, and looked up at a time for the folders of search hits
FOLDER_DELETE_CONCURRENCY = 4
DELETE_BATCH_SIZE = 200
FOLDER_LOOKUP_CONCURRENCY = 8
# a knowledge base's chunk total is recomputed in the background once it is this old,
# or as soon as its document or processing count changes (outside the write cooldown)
CHUNK_TTL_S = 180.0
# longest a knowledge-base view waits for a chunk total being computed; without one
# the view leaves "chunks" out and the next view has it
CHUNK_WAIT_S = 2.0
# the tenant's retrieval settings (the search options' defaults): read again once this old,
# a failed read sooner; each read waits this long at most
RETRIEVAL_TTL_S = 60.0
RETRIEVAL_RETRY_S = 10.0
RETRIEVAL_TIMEOUT_S = 3.0
# documents whose L1 is read to give search hits without a page their line, at a time, time budget
LINE_MAX_DOCS = 20
LINE_CONCURRENCY = 8
LINE_BUDGET_S = 3.0
# a wiki page's sources are looked up one by one up to this many, else from the document list
WIKI_SOURCE_LOOKUPS = 20
# longest a wiki page waits for the titles and types of the pages it links with
WIKI_LINKS_WAIT_S = 3.0
WIKI_LINKS_LIMIT = 2000
# WeKnora breaks link-count ties by its own order (familiar pages, page type, update time): this many of
# its most linked pages are read and ranked again by link count and slug
WIKI_GRAPH_POOL = 2000

_client: WeKnora | None = None
_chunks: ChunkStats | None = None
_mineru: Mineru | None = None
_media: Media | None = None
_deletions: Deletions | None = None
# (expires at, retrieval defaults)
_retrieval: tuple[float, dict] | None = None
_retrieval_lock: asyncio.Lock | None = None
_retrieval_task: asyncio.Task | None = None
# (expires at, listed kb summaries) and generation counter for single-flight /v1/kbs cache
_kb_list_cache: tuple[float, list[dict]] | None = None
_kb_list_lock: asyncio.Lock | None = None
_kb_list_gen: int = 0
# raw kb id -> (expires at, docs) and per-kb lock/generation for short single-flight _list_knowledge cache
_kb_docs_cache: dict[str, tuple[float, list[dict]]] = {}
_kb_docs_locks: dict[str, asyncio.Lock] = {}
_kb_docs_gen: dict[str, int] = {}


class WikiDisabled(ProviderError):
    """WeKnora's answer for a knowledge base without a wiki (a 404 ``not_found`` to the gateway)."""

    def __init__(self) -> None:
        super().__init__(404, "not_found", "这个知识库没有开启 Wiki")


# (upstream filter value, page, page_size) -> (items, total)
Fetch = Callable[[str | None, int, int], Awaitable[tuple[list[dict], int]]]


async def _pages(fetch: Fetch, value: str | None, offset: int, limit: int, page_size: int) -> tuple[list[dict], int]:
    items: list[dict] = []
    total = 0
    for page, start, stop in page_span(offset, limit, page_size):
        got, total = await fetch(value, page, page_size)
        items.extend(got[start:stop])
        if len(got) < page_size:
            break
    return items, total


async def window(
    fetch: Fetch, values: list[str | None], offset: int, limit: int, *, key: Callable[[dict], Any], reverse: bool,
) -> tuple[list[dict], int]:
    """``offset``/``limit`` over WeKnora's page/page_size lists.

    WeKnora filters on one exact value; a contract value that stands for several
    WeKnora values (status "completed" is completed + finalizing) reads the head
    of each list and merges them in WeKnora's own sort order.
    """

    if len(values) == 1:
        return await _pages(fetch, values[0], offset, limit, limit)
    parts = await asyncio.gather(*(_pages(fetch, v, 0, offset + limit, DOC_PAGE) for v in values))
    merged = sorted((item for items, _ in parts for item in items), key=key, reverse=reverse)
    return merged[offset:offset + limit], sum(total for _, total in parts)


def wk() -> WeKnora:
    if _client is None:
        raise RuntimeError("adapter not started")
    return _client


def mineru() -> Mineru:
    if _mineru is None:
        raise RuntimeError("adapter not started")
    return _mineru


def media() -> Media:
    if _media is None:
        raise RuntimeError("adapter not started")
    return _media


def _view(k: dict, chunk_count: int | None = None) -> dict:
    """A document view; a recording shows under its own name and type, not its transcript's (``media``)."""

    view = mapping.doc_view(k, ids(), chunk_count)
    return media().overlay(view, str(k.get("id") or "")) if _media is not None else view


def chunk_stats() -> ChunkStats:
    if _chunks is None:
        raise RuntimeError("adapter not started")
    return _chunks


def _reset_caches() -> None:
    global _retrieval, _retrieval_lock, _retrieval_task, _kb_list_cache, _kb_list_lock, _kb_list_gen
    _retrieval = None
    _retrieval_lock = asyncio.Lock()
    _retrieval_task = None
    _kb_list_cache = None
    _kb_list_lock = asyncio.Lock()
    _kb_list_gen = 0
    _kb_docs_cache.clear()
    _kb_docs_locks.clear()
    _kb_docs_gen.clear()


def _invalidate_kb_cache(raw_kb: str | None = None) -> None:
    global _kb_list_cache, _kb_list_gen
    _kb_list_cache = None
    _kb_list_gen += 1
    if raw_kb is not None:
        key = str(raw_kb)
        _kb_docs_cache.pop(key, None)
        _kb_docs_gen[key] = _kb_docs_gen.get(key, 0) + 1


async def _list_kbs_raw() -> list[dict]:
    """Fetch document/all KB summaries with short single-flight caching."""

    global _kb_list_cache
    if isinstance(wk(), TenantWeKnora):
        # TenantWeKnora maintains its own catalog TTL and channel health tracking.
        # Refreshing the catalog here ensures revoked channels are detected on list
        # without fanning out per-KB detail requests.
        return await wk().list_catalog(refresh=True)

    ttl = max(0.0, float(get_settings().kb_list_ttl_s))
    if ttl <= 0:
        return list(await wk().data("GET", "/knowledge-bases") or [])
    now = time.monotonic()
    if _kb_list_cache and _kb_list_cache[0] > now:
        return list(_kb_list_cache[1])
    lock = _kb_list_lock or asyncio.Lock()
    async with lock:
        now = time.monotonic()
        if _kb_list_cache and _kb_list_cache[0] > now:
            return list(_kb_list_cache[1])
        gen = _kb_list_gen
        listed = list(await wk().data("GET", "/knowledge-bases") or [])
        if gen == _kb_list_gen:
            _kb_list_cache = (time.monotonic() + ttl, listed)
        return list(listed)


async def _fetch_knowledge_pages(raw_kb: str) -> list[dict]:
    """Read every page of a knowledge base's document list with bounded pagination concurrency."""

    path = f"/knowledge-bases/{segment(raw_kb, '知识库')}/knowledge"
    first = await wk().call("GET", path, params={"page": 1, "page_size": DOC_PAGE}) or {}
    docs = list(first.get("data") or [])
    pages = -(-int(first.get("total") or 0) // DOC_PAGE)
    if pages > 1:
        gate = asyncio.Semaphore(DOC_PAGE_CONCURRENCY)

        async def fetch_page(page: int) -> Any:
            async with gate:
                return await wk().call("GET", path, params={"page": page, "page_size": DOC_PAGE})

        rest = await asyncio.gather(*(fetch_page(p) for p in range(2, pages + 1)))
        for body in rest:
            docs.extend((body or {}).get("data") or [])
    if _deletions is not None and _deletions.has_kb(raw_kb):
        return await asyncio.to_thread(_deletions.visible, raw_kb, docs)
    return docs


async def _list_knowledge(raw_kb: str) -> list[dict]:
    """Every document of a knowledge base, page by page, with short per-KB single-flight caching."""

    key = str(raw_kb)
    ttl = max(0.0, float(get_settings().kb_docs_ttl_s))
    if ttl <= 0:
        return await _fetch_knowledge_pages(key)
    now = time.monotonic()
    cached = _kb_docs_cache.get(key)
    if cached and cached[0] > now:
        return list(cached[1])
    lock = _kb_docs_locks.setdefault(key, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        cached = _kb_docs_cache.get(key)
        if cached and cached[0] > now:
            return list(cached[1])
        gen = _kb_docs_gen.get(key, 0)
        docs = await _fetch_knowledge_pages(key)
        if gen == _kb_docs_gen.get(key, 0):
            _kb_docs_cache[key] = (time.monotonic() + ttl, docs)
        return list(docs)


async def _cancel_for_delete(raw_doc: str, status: str) -> None:
    """Stop queued and active parsing through WeKnora's own cancellation endpoint."""
    if status not in {"pending", "draft", "processing", "finalizing"}:
        return
    try:
        await wk().call("POST", f"/knowledge/{segment(raw_doc)}/cancel-parse")
    except ProviderError as exc:
        # Parsing can finish, or a concurrent deletion can win, between list and cancel.
        if exc.status not in {400, 404, 409}:
            raise


async def _cancel_many_for_delete(docs: list[dict]) -> None:
    gate = asyncio.Semaphore(FOLDER_DELETE_CONCURRENCY)

    async def stop(doc: dict) -> None:
        async with gate:
            await _cancel_for_delete(str(doc["id"]), str(doc.get("parse_status") or ""))

    await asyncio.gather(*(stop(doc) for doc in docs))


def _delete_originals(raw_docs: list[str]) -> None:
    originals = legacy_images.Originals(get_settings().state_dir)
    for raw_doc in raw_docs:
        originals.delete(raw_doc)


async def _originals_for_kb(raw_kb: str) -> list[str]:
    entries = await asyncio.to_thread(legacy_images.Originals(get_settings().state_dir).entries)
    gate = asyncio.Semaphore(FOLDER_LOOKUP_CONCURRENCY)

    async def matches(entry: tuple[str, str]) -> str | None:
        doc_id, kb_id = entry
        if kb_id:
            return doc_id if kb_id == raw_kb else None
        async with gate:
            try:
                doc = await wk().data("GET", f"/knowledge/{segment(doc_id)}")
                return doc_id if (doc or {}).get("knowledge_base_id") == raw_kb else None
            except ProviderError as exc:
                if exc.status != 404:
                    raise
                return None

    return [doc_id for doc_id in await asyncio.gather(*(matches(entry) for entry in entries)) if doc_id]


async def _count_chunks(raw_doc: str) -> int:
    """The total of a document's chunk list (text chunks, as the document's chunks page shows)."""

    body = await wk().call(
        "GET", f"/chunks/{segment(raw_doc, '文档')}", pool="bg", params={"page": 1, "page_size": 1}
    ) or {}
    return int(body.get("total") or 0)


async def _fetch_retrieval_defaults() -> dict:
    global _retrieval
    now = time.monotonic()
    answers = await asyncio.gather(
        wk().data("GET", "/tenants/kv/retrieval-config", pool="probe", timeout=RETRIEVAL_TIMEOUT_S),
        wk().data("GET", "/models", pool="probe", timeout=RETRIEVAL_TIMEOUT_S),
        return_exceptions=True,
    )
    failed = [a for a in answers if isinstance(a, Exception)]
    for exc in failed:
        logger.warning("WeKnora retrieval settings not read: %s", exc)
    config, models = (None if isinstance(a, Exception) else a for a in answers)
    defaults = mapping.retrieval_defaults(config, models)
    _retrieval = (now + (RETRIEVAL_RETRY_S if failed else RETRIEVAL_TTL_S), defaults)
    return defaults


async def _refresh_retrieval_bg() -> None:
    global _retrieval_task
    lock = _retrieval_lock or asyncio.Lock()
    try:
        async with lock:
            if _retrieval and _retrieval[0] > time.monotonic():
                return
            await _fetch_retrieval_defaults()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - background refresh never crashes capabilities
        logger.warning("WeKnora retrieval settings background refresh failed", exc_info=True)
    finally:
        _retrieval_task = None


async def _retrieval_defaults() -> dict:
    """Return the tenant's retrieval settings as search option defaults, cached briefly.

    Falls back to WeKnora's own defaults while they cannot be read so capabilities always answers.
    """

    global _retrieval_task
    now = time.monotonic()
    if _retrieval:
        if _retrieval[0] > now:
            return _retrieval[1]
        # Stale-while-revalidate: answer immediately with the cached defaults and refresh once in background.
        if _retrieval_task is None or _retrieval_task.done():
            _retrieval_task = asyncio.create_task(_refresh_retrieval_bg(), name="weknora-retrieval-refresh")
        return _retrieval[1]
    lock = _retrieval_lock or asyncio.Lock()
    async with lock:
        if _retrieval and _retrieval[0] > time.monotonic():
            return _retrieval[1]
        return await _fetch_retrieval_defaults()


def ids() -> Ids:
    return Ids(get_settings().id_prefix)


def file_types() -> list[str]:
    return FILE_TYPES + (sorted(MINERU_IMAGE_TYPES) if mineru().file_types() else []) + media().file_types()


def authorized(request: Request) -> None:
    check_bearer(request, get_settings().adapter_key)


_GENERIC_ERROR = re.compile(
    r"(?:(?:batch|document) )?(?:index(?:ing)?|pars(?:e|ing)|embed(?:ding)?|chunk(?:ing)?|summary) failed"
    r"|(?:文档|批量)?(?:解析|索引|向量化|嵌入|分块|摘要|生成摘要)失败", re.IGNORECASE,
)
_SUMMARY_STAGE = re.compile(r"summar(?:y|iz|is)|description|摘要", re.IGNORECASE)
_PARSE_STAGE = re.compile(r"embed|index|pars|chunk|vector|向量|解析|索引|分块", re.IGNORECASE)


def _placeholder(error: str | None) -> bool:
    text = (error or "").strip().rstrip(".。!！")
    return not text or bool(_GENERIC_ERROR.fullmatch(text))


def _needs_parse_error(doc: dict) -> bool:
    return doc.get("parse_status") == "failed" and _placeholder(doc.get("error_message"))


def _needs_summary_error(doc: dict) -> bool:
    return doc.get("summary_status") == "failed" and _placeholder(doc.get("summary_error"))


def _error_nodes(value: object, parent: str = ""):
    if isinstance(value, list):
        for child in value:
            yield from _error_nodes(child, parent)
    elif isinstance(value, dict):
        path = f"{parent} {value.get('name', '')} {value.get('stage', '')}"
        yield value, path
        for field in ("stages", "spans", "trace", "children", "last_error"):
            yield from _error_nodes(value.get(field), path)


def _stage_error(data: object, *, summary: bool) -> str | None:
    matches = []
    for node, name in _error_nodes(data):
        if bool(_SUMMARY_STAGE.search(name)) != summary:
            continue
        if str(node.get("status", "failed")).lower() not in ("failed", "error", "failure"):
            continue
        for field in ("error_message", "message", "error", "detail", "reason"):
            error = node.get(field)
            if isinstance(error, str) and not _placeholder(error):
                code = node.get("error_code") or node.get("code") or ""
                priority = bool(_PARSE_STAGE.search(name)) and not summary
                matches.append((priority, str(node.get("finished_at") or ""), f"{code} {error}".strip()))
                break
    if not matches:
        return None
    return models_settings.sanitize_model_error(max(matches, key=lambda item: item[:2])[2])


async def _doc_error_details(doc: dict) -> None:
    path = f"/knowledge/{segment(ids().inp(doc['id'], '文档'))}"
    fallback = None
    for endpoint in ("stages", "spans"):
        try:
            data = await wk().data("GET", f"{path}/{endpoint}", timeout=3.0)
            if _needs_summary_error(doc):
                doc["summary_error"] = _stage_error(data, summary=True) or doc.get("summary_error")
            if _needs_parse_error(doc):
                doc["error_message"] = _stage_error(data, summary=False) or doc.get("error_message")
                if doc.get("summary_status") == "pending":
                    # Older responses report a single processing error before summary starts.
                    fallback = fallback or _stage_error(data, summary=True)
        except (ProviderError, TimeoutError, ValueError, TypeError, AttributeError):
            continue
        if not _needs_summary_error(doc) and not _needs_parse_error(doc):
            break
    if fallback and _needs_parse_error(doc):
        doc["error_message"] = fallback


async def _enrich_doc_errors(docs: list[dict]) -> None:
    needed = [doc for doc in docs if _needs_summary_error(doc) or _needs_parse_error(doc)][:20]
    gate = asyncio.Semaphore(8)

    async def enrich(doc: dict) -> None:
        async with gate:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(_doc_error_details(doc), timeout=6.0)

    await asyncio.gather(*(enrich(doc) for doc in needed))


@contextlib.contextmanager
def _model_errors(*, search: bool = False):
    try:
        yield
    except ProviderError as exc:
        if not is_model_failure(exc, search=search):
            raise
        status = getattr(exc, "upstream_status", exc.status)
        label = "向量检索模型调用失败：" if search else "文档处理模型调用失败："
        message = exc.message.removeprefix("WeKnora：").removeprefix(label)
        cleaned = models_settings.sanitize_model_error(f"{status} {exc.code}: {message}")
        raise ProviderError(exc.status, "model_error", label + cleaned) from None


async def _submit_document(path: str, **kwargs: Any) -> dict:
    with _model_errors():
        return await wk().data("POST", path, **kwargs)


def create_app(
    client: WeKnora | None = None,
    *,
    admin_client: AdminWeKnora | None = None,
) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        global _client, _chunks, _mineru, _media, _deletions
        settings = get_settings()
        _reset_caches()
        _client = client or WeKnora.from_settings()
        _media = Media(settings.state_dir)
        _deletions = Deletions(settings.state_dir)
        _chunks = ChunkStats(
            _list_knowledge,
            _count_chunks,
            ttl_s=settings.chunk_ttl_s,
            max_kbs=settings.chunk_max_kbs,
            cooldown_s=settings.chunk_cooldown_s,
            max_docs=settings.chunk_max_docs,
            budget_s=settings.chunk_budget_s,
        )
        mineru_client = (_client.default or _client) if isinstance(_client, TenantWeKnora) else _client
        _mineru = Mineru(mineru_client, Store(settings.state_dir))
        owns_admin = admin_client is None
        admin = admin_client if admin_client is not None else AdminWeKnora.from_settings()
        app.state.authz_admin = admin
        # WeKnora may still be starting: put the MinerU setting into it in the background
        ensure = asyncio.create_task(_mineru.ensure(), name="weknora-mineru-ensure")
        try:
            async with background_sync() as runner:
                app.state.authz_sync = runner
                yield
        finally:
            ensure.cancel()
            if _retrieval_task is not None and not _retrieval_task.done():
                _retrieval_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await _retrieval_task
            if owns_admin:
                await admin.aclose()
            await _chunks.aclose()
            await _client.aclose()
            _reset_caches()
            _client = _chunks = _mineru = _media = _deletions = None

    app = FastAPI(title="weknora-adapter", version=__version__, lifespan=lifespan)
    install_error_handler(app)

    @app.exception_handler(models_settings.ModelSettingsError)
    async def model_settings_error(_: Request, exc: models_settings.ModelSettingsError) -> JSONResponse:
        return JSONResponse({"error": {"code": exc.code, "message": exc.message, **exc.details}},
                            status_code=exc.status)

    @app.get("/healthz")
    async def healthz():
        if isinstance(wk(), TenantWeKnora):
            status, report = await wk().health_report()
            return JSONResponse(report, status_code=status)
        if not await wk().health():
            raise ProviderError(503, "backend_unavailable", "WeKnora 不可用")
        return {"status": "ok"}

    app.include_router(_router())
    app.include_router(authz_admin_router())
    return app


def _router():
    from fastapi import APIRouter

    router = APIRouter(prefix="/v1", dependencies=[Depends(authorized)])

    @router.get("/authz-sync/status")
    async def authz_sync_status(request: Request) -> dict:
        runner = request.app.state.authz_sync
        return {"enabled": runner is not None, "latest": runner.latest if runner else None}

    @router.get("/capabilities")
    async def capabilities() -> dict:
        s = get_settings()
        return {
            "contract": CONTRACT, "role": "base",
            "provider": {"type": "weknora", "version": __version__, "label": s.label},
            # images reach no parser but MinerU; audio and video become a transcript here (``media``)
            "features": FEATURES, "file_types": file_types(),
            "limits": {"max_upload_mb": s.max_file_mb, "max_top_k": 50},
            "config_schema": mapping.CONFIG_SCHEMA,
            "settings_schema": models_settings.SETTINGS_SCHEMA,
            "search_options_schema": mapping.search_options_schema(await _retrieval_defaults()),
        }

    @router.get("/settings")
    async def get_model_settings() -> dict:
        try:
            return await models_settings.get_settings_view(wk())
        except ProviderError as exc:
            raise models_settings.settings_failure(exc) from None

    async def _model_settings_body(request: Request) -> dict:
        try:
            body = await request.json()
        except ValueError as exc:
            raise ProviderError(400, "bad_request", "请求体必须是 JSON 对象") from exc
        if not isinstance(body, dict):
            raise ProviderError(400, "bad_request", "请求体必须是对象")
        return body

    @router.put("/settings")
    async def put_model_settings(request: Request) -> dict:
        return await models_settings.update_settings(wk(), await _model_settings_body(request))

    @router.post("/settings/test")
    async def test_model_settings(request: Request) -> dict:
        body = await _model_settings_body(request)
        return await models_settings.test_model(wk(), body.get("kind"), body)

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

    # ---- knowledge bases ------------------------------------------------

    async def _kb(kb_id: str) -> dict:
        raw = await wk().data("GET", f"/knowledge-bases/{segment(kb_id, '知识库')}")
        if not raw:
            raise not_found("知识库")
        return raw

    async def _kb_view(raw: dict) -> dict:
        # the document total comes from the document list: WeKnora's knowledge_count lags behind a
        # background delete by minutes
        docs = await _list_knowledge(raw["id"])
        # reuse the already-fetched docs so ChunkStats never lists the knowledge base a second time
        chunk_stats().peek(raw, docs=docs)
        await chunk_stats().settle([raw["id"]], CHUNK_WAIT_S)
        stats = mapping.document_stats([mapping.doc_view(doc, ids(), chunk_stats().doc_count(doc)) for doc in docs])
        view = mapping.kb_view(raw, ids(), chunks=chunk_stats().cached(raw))
        view["stats"].update(stats)
        return view

    @router.get("/kbs")
    async def list_kbs() -> dict:
        listed = await _list_kbs_raw()
        items: list[dict] = []
        for kb in listed:
            if kb.get("type", "document") == "document":
                items.append(mapping.kb_view(kb, ids(), chunks=chunk_stats().cached(kb)))
        return {"items": items}

    @router.get("/kbs/{kb_id}")
    async def get_kb(kb_id: str) -> dict:
        return await _kb_view(await _kb(ids().inp(kb_id, "知识库")))

    @router.post("/kbs", status_code=201)
    async def create_kb(request: Request) -> dict:
        s = get_settings()
        body = await request.json()
        if not str(body.get("name") or "").strip():
            raise ProviderError(400, "bad_request", "知识库名称不能为空")
        if not s.embedding_model_id:
            raise ProviderError(500, "misconfigured", "适配器未配置 WEKNORA_EMBEDDING_MODEL_ID")
        created = await wk().data("POST", "/knowledge-bases", json=mapping.create_body(
            body, embedding_model_id=s.embedding_model_id, chat_model_id=s.chat_model_id,
            mineru_types=mineru().file_types()))
        _invalidate_kb_cache(created["id"])
        return await _kb_view(await _kb(created["id"]))

    @router.patch("/kbs/{kb_id}")
    async def patch_kb(kb_id: str, request: Request) -> dict:
        raw_id = ids().inp(kb_id, "知识库")
        current = await _kb(raw_id)
        body = mapping.update_body(current, await request.json(), chat_model_id=get_settings().chat_model_id)
        await wk().data("PUT", f"/knowledge-bases/{segment(raw_id)}", json=body)
        _invalidate_kb_cache(raw_id)
        return await _kb_view(await _kb(raw_id))

    @router.delete("/kbs/{kb_id}", status_code=204)
    async def delete_kb(kb_id: str) -> Response:
        raw_kb = ids().inp(kb_id, '知识库')
        originals = await _originals_for_kb(raw_kb)
        # Native KB deletion fences the whole base and cancels its queue in one pass.
        # Per-document cancellation would scan that same queue once for every file.
        await wk().call("DELETE", f"/knowledge-bases/{segment(raw_kb)}")
        _invalidate_kb_cache(raw_kb)
        chunk_stats().forget(raw_kb)
        await asyncio.to_thread(_delete_originals, originals)
        await asyncio.to_thread(media().drop_kb, raw_kb)
        await asyncio.to_thread(_deletions.drop_kb, raw_kb)
        return Response(status_code=204)

    # ---- documents --------------------------------------------------------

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
        folder = mapping.norm_folder(folder)
        if folder or not recursive or _deletions.has_kb(ids().inp(kb_id, "知识库")):
            # WeKnora lists by knowledge base only: the folder is filtered here, over the whole list
            docs = await _views(ids().inp(kb_id, "知识库"))
            if folder or not recursive:
                docs = [d for d in docs if mapping.in_folder(d, folder, recursive)]
            if status:
                docs = [d for d in docs if d["parse_status"] == status]
            if q:
                needle = q.lower()
                docs = [
                    d for d in docs if needle in (d["title"] or "").lower() or needle in (d["file_name"] or "").lower()
                ]
            docs.sort(key=lambda d: str(d.get("created_at") or ""), reverse=True)
            page = docs[offset : offset + limit]
            await _enrich_doc_errors(page)
            return {"items": page, "total": len(docs)}
        path = f"/knowledge-bases/{segment(ids().inp(kb_id, '知识库'))}/knowledge"
        statuses: list[str | None] = mapping.upstream_values(mapping.PARSE_STATUS, status) if status else [None]
        if not statuses:
            return {"items": [], "total": 0}

        async def fetch(value: str | None, page: int, page_size: int) -> tuple[list[dict], int]:
            params: dict[str, Any] = {"page": page, "page_size": page_size}
            if q:
                params["keyword"] = q
            if value:
                params["parse_status"] = value
            body = await wk().call("GET", path, params=params) or {}
            return body.get("data") or [], int(body.get("total") or 0)

        # WeKnora lists newest first
        items, total = await window(
            fetch, statuses, offset, limit, key=lambda k: str(k.get("created_at") or ""), reverse=True
        )
        views = [_view(k, chunk_stats().doc_count(k)) for k in items]
        await _enrich_doc_errors(views)
        return {"items": views, "total": total}

    async def _doc(doc_id: str) -> dict:
        raw = await wk().data("GET", f"/knowledge/{segment(ids().inp(doc_id, '文档'))}")
        if not raw or _deletions.contains(str(raw["id"])):
            raise not_found("文档")
        return raw

    @router.get("/documents/{doc_id}")
    async def get_doc(doc_id: str, counts: bool = False) -> dict:
        raw = await _doc(doc_id)
        view = _view(raw, chunk_stats().doc_count(raw))
        await _enrich_doc_errors([view])
        original = await asyncio.to_thread(legacy_images.Originals(get_settings().state_dir).metadata, str(raw["id"]))
        if original:
            view["file_size"] = original["size"]
        if counts and view["parse_status"] == "completed":
            # both come from reading every chunk, so only a caller that shows them asks
            chunks, total = await _all_chunks(str(raw["id"]))
            view["chunk_count"] = total
            if len(chunks) == total:
                view["l1_chars"] = len(await asyncio.to_thread(mapping.stitch, chunks))
        return view

    async def _chunk_page(raw_id: str, page: int) -> dict:
        if _deletions.contains(raw_id):
            raise not_found("文档")
        params = {"page": page, "page_size": CHUNK_PAGE}
        return await wk().call("GET", f"/chunks/{segment(raw_id)}", params=params) or {}

    @router.get("/documents/{doc_id}/chunks")
    async def get_chunks(doc_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=200)) -> dict:
        raw_id = ids().inp(doc_id, "文档")
        items: list[dict] = []
        total = 0
        for page, start, stop in page_span(offset, limit, CHUNK_PAGE):
            body = await _chunk_page(raw_id, page)
            total = int(body.get("total") or 0)
            items.extend((body.get("data") or [])[start:stop])
        return {"items": [mapping.chunk_view(c, ids()) for c in items], "total": total, "offset": offset}

    async def _all_chunks(raw_id: str) -> tuple[list[dict], int]:
        """The document's chunks (at most ``MAX_L1_CHUNKS``) and how many it has."""

        first = await _chunk_page(raw_id, 1)
        chunks = list(first.get("data") or [])
        total = int(first.get("total") or 0)
        pages = min(-(-total // CHUNK_PAGE), MAX_L1_CHUNKS // CHUNK_PAGE)
        rest = await asyncio.gather(*(_chunk_page(raw_id, p) for p in range(2, pages + 1)))
        for body in rest:
            chunks.extend(body.get("data") or [])
        return chunks, total

    @router.get("/documents/{doc_id}/content")
    async def get_content(doc_id: str, level: str = Query("L1", pattern="^L[012]$")) -> PlainTextResponse:
        if level == "L2":
            raise ProviderError(501, "unsupported", "WeKnora 不提供 L2 解析数据")
        if level == "L0":
            return PlainTextResponse(
                (await _doc(doc_id)).get("description") or "", media_type="text/markdown; charset=utf-8"
            )
        return PlainTextResponse(await _l1(doc_id), media_type="text/markdown; charset=utf-8")

    async def _l1(doc_id: str) -> str:
        chunks, _ = await _all_chunks(ids().inp(doc_id, "文档"))
        return await asyncio.to_thread(mapping.stitch, chunks)

    @router.get("/documents/{doc_id}/structure")
    async def get_structure(
        doc_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(30000, ge=0, le=200000),
        heading: str | None = None,
    ) -> dict:
        return await reading.structure(await _l1(doc_id), doc_id, offset=offset, limit=limit, heading=heading)

    async def _kb_docs(raw_kb: str) -> list[dict]:
        try:
            body = await wk().call("GET", f"/knowledge-bases/{segment(raw_kb)}/knowledge",
                                   params={"page": 1, "page_size": DOC_PAGE}) or {}
        except UpstreamError as error:
            if not isinstance(wk(), TenantWeKnora) or error.upstream_status != 401:
                raise
            return []
        return [_view(k) for k in body.get("data") or []]

    async def _many_kb_docs(kb_ids: list[str]) -> list[dict]:
        gate = asyncio.Semaphore(KB_DOCS_CONCURRENCY)

        async def fetch(kb: str) -> list[dict]:
            async with gate:
                return await _kb_docs(kb)

        batches = await asyncio.gather(*(fetch(kb) for kb in kb_ids))
        return [doc for batch in batches for doc in batch]

    @router.post("/grep")
    async def grep(request: Request) -> dict:
        body = await request.json()
        wanted = [ids().inp(k, "知识库") for k in body.get("kb_ids") or []]
        if not wanted:
            wanted = [k["id"] for k in await _list_kbs_raw() if k.get("type", "document") == "document"]
        elif isinstance(wk(), TenantWeKnora):
            wanted = [kb["id"] for kb in await wk().list_catalog(wanted)]
        docs = await _many_kb_docs(wanted)

        async def read(doc: dict) -> str:
            try:
                return await _l1(doc["id"])
            except UpstreamError as error:
                if not isinstance(wk(), TenantWeKnora) or error.upstream_status != 401:
                    raise
                return ""

        return await reading.grep(docs, read, str(body.get("pattern") or ""),
                                  max_results=int(body.get("max_results") or 50),
                                  max_lines_per_doc=int(body.get("max_lines_per_doc") or 10))

    @router.get("/documents/{doc_id}/file")
    async def get_file(doc_id: str) -> Response:
        raw_id = ids().inp(doc_id, '文档')
        if _deletions.contains(raw_id):
            raise not_found("文档")
        kept = await asyncio.to_thread(media().original, raw_id)
        if kept is not None:
            await _doc(doc_id)
            path, meta = kept
            return FileResponse(path, filename=meta["name"], media_type=meta["content_type"],
                                content_disposition_type="inline")
        originals = legacy_images.Originals(get_settings().state_dir)
        meta = await asyncio.to_thread(originals.metadata, raw_id)
        if meta:
            await _doc(doc_id)
            from urllib.parse import quote
            data = await asyncio.to_thread(originals.read, raw_id)
            return Response(data, media_type=meta["content_type"], headers={
                "content-disposition": f"attachment; filename*=UTF-8''{quote(meta['name'])}",
                "content-length": str(len(data)),
            })
        upstream = await wk().send("GET", f"/knowledge/{segment(ids().inp(doc_id, '文档'))}/download", stream=True)
        # the body is relayed decoded, so a compressed upstream's content-length would be wrong
        passed = (
            {"content-disposition"}
            if "content-encoding" in upstream.headers
            else {"content-disposition", "content-length"}
        )
        headers = {k.lower(): v for k, v in upstream.headers.items() if k.lower() in passed}
        if "content-disposition" in headers:
            headers["content-disposition"] = mapping.display_name(headers["content-disposition"])

        async def body():
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await upstream.aclose()

        return StreamingResponse(body(), media_type=upstream.headers.get("content-type"), headers=headers)

    @router.post("/kbs/{kb_id}/documents", status_code=201)
    async def upload(
        kb_id: str,
        file: UploadFile = File(...),
        folder_path: str = Form(""),
        process_overrides: str = Form(""),
    ) -> dict:
        return await _ingest_file(
            ids().inp(kb_id, "知识库"),
            file.filename or "upload",
            await file.read(),
            folder_path,
            file.content_type or "application/octet-stream",
        )

    async def _ingest_file(raw_kb: str, name: str, data: bytes, folder_path: str, content_type: str) -> dict:
        if is_media(name):
            return await _ingest_media(raw_kb, name, data, folder_path)
        file_type = textfiles.file_type(name)
        supported = file_types()
        if file_type not in supported:
            raise ProviderError(400, "unsupported_file_type", f"当前知识后端不支持 .{file_type or '无扩展名'} 文件")
        # WeKnora reads UTF-16 without a byte order mark byte by byte and marks the result parsed
        data = await asyncio.to_thread(textfiles.to_utf8, name, data)
        as_text = get_settings().json_as_text and textfiles.file_type(name) == "json"
        name = mapping.upload_name(name, as_text=as_text)
        if as_text:
            content_type = "text/plain; charset=utf-8"
        display = f"{folder_path.strip('/')}/{name}" if folder_path.strip("/") else name
        doc = await _submit_document(
            f"/knowledge-bases/{segment(raw_kb)}/knowledge/file",
            files={"file": (name, data, content_type)},
            data={"fileName": display, "channel": "api"},
            timeout=600,
        )
        _invalidate_kb_cache(raw_kb)
        return _view(doc)

    async def _ingest_media(raw_kb: str, name: str, data: bytes, folder_path: str) -> dict:
        if not data:
            raise ProviderError(400, "empty_file", "文件为空")
        if len(data) > get_settings().max_file_mb * 1024 * 1024:
            raise ProviderError(413, "file_too_large", f"文件超过 {get_settings().max_file_mb} MB")
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        ocr = None
        if textfiles.file_type(name) in MINERU_IMAGE_TYPES:
            setting, _ = mineru().effective()
            ocr = mineru_settings.from_saved(setting)
        text = await media().markdown(name, data, ocr)
        upload = textfiles.fit_file_name(name, max_chars=mapping.MAX_NAME_CHARS - len(TRANSCRIPT_SUFFIX))
        upload += TRANSCRIPT_SUFFIX
        display = f"{folder_path.strip('/')}/{upload}" if folder_path.strip("/") else upload
        staged = await asyncio.to_thread(media().stage, raw_kb, name, data)
        try:
            doc = await _submit_document(
                f"/knowledge-bases/{segment(raw_kb)}/knowledge/file",
                files={"file": (upload, text.encode("utf-8"), "text/markdown; charset=utf-8")},
                data={"fileName": display, "channel": "api"}, timeout=600,
            )
            try:
                await asyncio.to_thread(media().keep, staged, str(doc["id"]))
            except OSError:
                await wk().call("DELETE", f"/knowledge/{segment(doc['id'])}")
                raise
        finally:
            await asyncio.to_thread(shutil.rmtree, staged, True)
        _invalidate_kb_cache(raw_kb)
        return _view(doc)

    def _uploads() -> UploadStore:
        return UploadStore(get_settings().upload_dir, ids())

    @router.post("/uploads", status_code=201)
    async def upload_begin(request: Request) -> dict:
        body = await request.json()
        ids().inp(str(body.get("kb_id") or ""), "知识库")
        return await asyncio.to_thread(_uploads().begin, body, get_settings().max_file_mb * 1024 * 1024)

    @router.put("/uploads/{upload_id}/parts/{index}")
    async def upload_part(upload_id: str, index: int, request: Request) -> dict:
        return await asyncio.to_thread(_uploads().put, upload_id, index, await request.body())

    @router.post("/uploads/{upload_id}/complete", status_code=201)
    async def upload_complete(upload_id: str) -> dict:
        store = _uploads()
        meta, data = await asyncio.to_thread(store.assemble, upload_id)
        doc = await _ingest_file(
            ids().inp(meta["kb_id"], "知识库"), meta["file_name"], data, meta["folder_path"], "application/octet-stream"
        )
        await asyncio.to_thread(store.drop, upload_id)
        return doc

    @router.post("/kbs/{kb_id}/documents/text", status_code=201)
    async def text_doc(kb_id: str, request: Request) -> dict:
        body = await request.json()
        text = str(body.get("text") or "")
        if not text.strip():
            raise ProviderError(400, "bad_request", "正文不能为空")
        title = str(body.get("title") or "").strip() or text.strip().split("\n", 1)[0][:60]
        # a title over WeKnora's column would only come back as a raw database error
        title = textfiles.fit_text(title, max_chars=mapping.MAX_TITLE_CHARS)
        raw_kb = ids().inp(kb_id, "知识库")
        doc = await _submit_document(
            f"/knowledge-bases/{segment(raw_kb)}/knowledge/manual",
            json={"title": title, "content": text, "status": "publish", "channel": "api"},
        )
        _invalidate_kb_cache(raw_kb)
        return mapping.doc_view(doc, ids())

    @router.post("/kbs/{kb_id}/documents/url", status_code=201)
    async def url_doc(kb_id: str, request: Request) -> dict:
        body = await request.json()
        url = str(body.get("url") or "").strip()
        if await asyncio.to_thread(mapping.parse_only_host, url, allowed_hosts()):
            raise ProviderError(400, "url_not_allowed", mapping.URL_REFUSED)
        raw_kb = ids().inp(kb_id, "知识库")
        try:
            doc = await _submit_document(
                f"/knowledge-bases/{segment(raw_kb)}/knowledge/url",
                json={"url": url, "channel": "api"},
            )
        except ProviderError as exc:
            raise mapping.url_import_error(exc) from exc
        _invalidate_kb_cache(raw_kb)
        return mapping.doc_view(doc, ids())

    async def _views(raw_kb: str) -> list[dict]:
        """Every document of a knowledge base as a document view (chunk counts as far as counted)."""

        return [_view(k, chunk_stats().doc_count(k)) for k in await _list_knowledge(raw_kb)]

    @router.get("/kbs/{kb_id}/folders")
    async def list_folders(kb_id: str) -> dict:
        docs = await _views(ids().inp(kb_id, "知识库"))
        return {"items": mapping.folders(docs), "stats": mapping.document_stats(docs)}

    @router.delete("/kbs/{kb_id}/folders", status_code=204)
    async def delete_folder(kb_id: str, path: str = "") -> Response:
        folder = mapping.norm_folder(path)
        if not folder or any(part in (".", "..") for part in folder.split("/")):
            raise ProviderError(400, "bad_request", "需要文件夹路径")
        raw_kb = ids().inp(kb_id, "知识库")
        inside = [d for d in await _list_knowledge(raw_kb)
                  if mapping.in_folder(mapping.doc_view(d, ids()), folder)]
        if not inside:
            raise not_found("文件夹")
        await _cancel_many_for_delete(inside)
        # One maintenance task per batch rather than one queue task and queue scan per file.
        for start in range(0, len(inside), DELETE_BATCH_SIZE):
            batch = [str(doc["id"]) for doc in inside[start:start + DELETE_BATCH_SIZE]]
            await wk().call("POST", "/knowledge/batch-delete", json={
                "kb_id": raw_kb, "ids": batch})
            await asyncio.to_thread(_deletions.accept, raw_kb, batch)
        _invalidate_kb_cache(raw_kb)
        await asyncio.to_thread(_delete_originals, [str(doc["id"]) for doc in inside])
        for doc in inside:
            await asyncio.to_thread(media().drop, str(doc["id"]))
        return Response(status_code=204)

    @router.delete("/documents/{doc_id}", status_code=204)
    async def delete_doc(doc_id: str) -> Response:
        raw_doc = ids().inp(doc_id, '文档')
        doc = await _doc(doc_id)
        raw_kb = str(doc["knowledge_base_id"])
        await _cancel_for_delete(raw_doc, str(doc.get("parse_status") or ""))
        await wk().call("DELETE", f"/knowledge/{segment(raw_doc)}")
        await asyncio.to_thread(_deletions.accept, raw_kb, [raw_doc])
        _invalidate_kb_cache(raw_kb)
        await asyncio.to_thread(_delete_originals, [raw_doc])
        await asyncio.to_thread(media().drop, raw_doc)
        return Response(status_code=204)

    @router.post("/documents/{doc_id}/reprocess")
    async def reprocess(doc_id: str) -> dict:
        doc = await _doc(doc_id)
        with _model_errors():
            await wk().call("POST", f"/knowledge/{segment(ids().inp(doc_id, '文档'))}/reparse", json={})
        _invalidate_kb_cache(doc.get("knowledge_base_id"))
        return _view(await _doc(doc_id))

    @router.post("/documents/{doc_id}/cancel")
    async def cancel(doc_id: str) -> dict:
        doc = await _doc(doc_id)
        await wk().call("POST", f"/knowledge/{segment(ids().inp(doc_id, '文档'))}/cancel-parse")
        _invalidate_kb_cache(doc.get("knowledge_base_id"))
        return _view(await _doc(doc_id))

    # ---- search ------------------------------------------------------------

    @router.post("/search")
    async def search(request: Request) -> dict:
        started = time.perf_counter()
        body = await request.json()
        query = str(body.get("query") or "").strip()
        if not query:
            raise ProviderError(400, "bad_request", "query 不能为空")
        top_k = max(1, min(int(body.get("top_k") or 8), 50))
        overrides = mapping.search_overrides(body.get("options"), body.get("rerank"))
        requested = [ids().inp(k, "知识库") for k in body.get("kb_ids") or []]
        if isinstance(wk(), TenantWeKnora):
            kbs = await wk().list_catalog(requested)
        else:
            kbs = await _list_kbs_raw()
        by_id = {k["id"]: k for k in kbs if k.get("type", "document") == "document"}
        wanted = requested or list(by_id)
        wanted = [k for k in wanted if k in by_id]
        if not wanted:
            return {"query": query, "items": []}
        with _model_errors(search=True):
            answer = await wk().call(
                "POST",
                "/knowledge-search",
                json={"query": query, "knowledge_base_ids": wanted, "match_count": top_k, **overrides},
            )
        results = (answer or {}).get("data") or []
        # WeKnora's score mixes vector, keyword and rerank scales: it is not a 0-1 relevance,
        # so relevance stays null and min_score (defined on relevance) is not applied
        results = [r for r in results if not _deletions.contains(str(r.get("knowledge_id") or ""))]
        hits = sorted((mapping.hit_view(r, ids()) for r in results), key=lambda h: -h["score"])
        spans = {ids().out(r.get("id")): (r.get("start_at"), r.get("end_at")) for r in results}
        terms = identifier_terms(query)
        if terms:
            hits = await _with_exact(wanted, terms, hits)
        wiki_kbs = [k for k in wanted if (by_id[k].get("indexing_strategy") or {}).get("wiki_enabled")]
        pages: list[dict] | None = None
        if body.get("include_wiki", True) and wiki_kbs:
            pages = (
                await wk().data(
                    "POST", "/wiki-search", json={"query": query, "knowledge_base_ids": wiki_kbs, "limit": 3}
                )
                or []
            )
        if pages:
            items = mapping.fuse(hits, [mapping.wiki_hit_view(p, ids()) for p in pages], top_k)
        else:
            items = hits[:top_k]
        for hit in items:
            if hit.get("doc_id") and (hit.get("file_name") or hit.get("title") or "").endswith(TRANSCRIPT_SUFFIX):
                original = media().overlay(hit, ids().inp(hit["doc_id"], "文档"))
                hit.update(title=original["title"], file_name=original["file_name"])
        await asyncio.gather(_with_folders(items), _with_lines(items, spans))
        out: dict[str, Any] = {"query": query, "items": items}
        if body.get("trace") is True:
            out["trace"] = mapping.search_trace(
                (answer or {}).get("meta"),
                selected=len(results),
                returned=len(items),
                wiki=None if pages is None else len(pages),
                exact=sum("exact" in (h.get("matched_by") or []) for h in hits) if terms else None,
                elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
            )
        return out

    async def _docs_by_id(doc_ids: list[str]) -> dict[str, dict | None]:
        """WeKnora's document for each id (as issued); None for one not found or not read."""

        gate = asyncio.Semaphore(FOLDER_LOOKUP_CONCURRENCY)

        async def one(doc_id: str) -> tuple[str, dict | None]:
            async with gate:
                try:
                    return doc_id, await wk().data("GET", f"/knowledge/{segment(ids().inp(doc_id, '文档'))}") or None
                except ProviderError:
                    return doc_id, None

        return dict(await asyncio.gather(*(one(d) for d in dict.fromkeys(doc_ids))))

    async def _with_folders(hits: list[dict]) -> None:
        """``folder_path`` on document hits: WeKnora's search result names the document, not its folder."""

        found = await _docs_by_id([h["doc_id"] for h in hits if h.get("doc_id") and "folder_path" not in h])
        for h in hits:
            if found.get(h.get("doc_id")) is not None:
                h["folder_path"] = mapping.norm_folder(found[h["doc_id"]].get("folder_path"))

    async def _with_lines(hits: list[dict], spans: dict[str, tuple[Any, Any]]) -> None:
        """``line_start`` on document hits without a page locator (PDF hits are located by page).

        WeKnora gives a hit's offsets in the parsed text; the document's L1 is read to turn
        them into a line (at most LINE_MAX_DOCS documents within LINE_BUDGET_S; others stay null).
        """

        def wants(h: dict) -> bool:
            start, end = spans.get(h.get("chunk_id")) or (None, None)
            # a summary chunk is not part of the parsed text: its offsets are 0, 0
            return (
                bool(h.get("doc_id"))
                and h.get("line_start") is None
                and isinstance(start, int)
                and isinstance(end, int)
                and start < end
                and not any("page" in loc for loc in h.get("locators") or [])
            )

        docs = list(dict.fromkeys(h["doc_id"] for h in hits if wants(h)))[:LINE_MAX_DOCS]
        if not docs:
            return
        gate = asyncio.Semaphore(LINE_CONCURRENCY)

        async def read(doc_id: str) -> tuple[str, str]:
            async with gate:
                return doc_id, await _l1(doc_id)

        tasks = [asyncio.create_task(read(d)) for d in docs]
        done, pending = await asyncio.wait(tasks, timeout=LINE_BUDGET_S)
        for task in pending:
            task.cancel()
        texts = dict(t.result() for t in done if not t.exception())
        for h in hits:
            if wants(h) and h["doc_id"] in texts:
                h["line_start"] = mapping.line_of(texts[h["doc_id"]], h.get("content") or "", *spans[h["chunk_id"]])

    async def _with_exact(wanted: list[str], terms: list[str], hits: list[dict]) -> list[dict]:
        """Put passages that contain an identifier of the query (E-0x1F3A, v3.2.1-rc4) first.

        WeKnora's keyword leg rejects such tokens ("Unsupported query shape") and the vector
        leg does not match them literally. The parsed text of the knowledge bases' documents
        is scanned for the identifier (at most EXACT_MAX_DOCS documents, EXACT_BUDGET_S seconds;
        documents not read in time are left out).
        """

        lowered = [t.lower() for t in terms]
        containing = [h for h in hits if any(t in (h.get("content") or "").lower() for t in lowered)]
        covered = {h["doc_id"] for h in containing}
        gate = asyncio.Semaphore(EXACT_CONCURRENCY)

        async def scan(doc: dict) -> dict | None:
            async with gate:
                text = await _l1(doc["id"])
            low = text.lower()
            pos = min((p for p in (low.find(t) for t in lowered) if p >= 0), default=-1)
            return None if pos < 0 else mapping.exact_hit(doc, text, pos)

        docs: list[dict] = []
        try:
            all_docs = await _many_kb_docs(wanted)
            docs = [d for d in all_docs if d.get("parse_status") == "completed" and d["id"] not in covered]
        except ProviderError as exc:
            logger.warning("exact identifier scan skipped: %s", exc)
            docs = []
        docs = docs[:EXACT_MAX_DOCS]
        tasks = [asyncio.create_task(scan(d)) for d in docs]
        extra: list[dict] = []
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=EXACT_BUDGET_S)
            for task in pending:
                task.cancel()
            if pending:
                logger.warning("exact identifier scan: %d of %d documents not read in time", len(pending), len(tasks))
            # documents keep their listing order, so the result does not depend on read timing
            extra = [t.result() for t in tasks if t in done and not t.exception() and t.result() is not None]
        for h in containing:
            h["matched_by"] = sorted({*(h.get("matched_by") or []), "exact"})
        rest = [h for h in hits if h not in containing]
        # the exact matches go first: give them the top score, so the list still reads best-first
        top = max((float(h.get("score") or 0.0) for h in hits), default=1.0) or 1.0
        for h in containing + extra:
            h["score"] = top
        return containing + extra + rest

    # ---- wiki ----------------------------------------------------------------

    async def _wiki(raw_kb: str, path: str, **kwargs: Any) -> Any:
        """``path`` is already made of safe segments."""

        try:
            return await wk().call("GET", f"/knowledgebase/{segment(raw_kb, '知识库')}/wiki/{path}", **kwargs)
        except ProviderError as exc:
            # WeKnora answers 400 when the knowledge base has no wiki
            if exc.status == 400:
                raise WikiDisabled() from exc
            raise

    @router.get("/kbs/{kb_id}/wiki/status")
    async def wiki_status(kb_id: str) -> dict:
        raw_kb = ids().inp(kb_id, "知识库")
        try:
            stats = await _wiki(raw_kb, "stats")
        except WikiDisabled:
            return {"enabled": False, "pages": {}, "updated_at": None, "documents": {}, "pending_jobs": 0, "errors": []}
        pages: dict[str, int] = {}
        for page_type, n in (stats.get("pages_by_type") or {}).items():
            key = mapping.WIKI_TYPE.get(page_type, "concept")
            pages[key] = pages.get(key, 0) + int(n)
        docs = await _list_knowledge(raw_kb)
        pending = [d for d in docs if d.get("parse_status") == "finalizing" and int(d.get("pending_subtasks_count") or 0) > 0]
        errors = [{"id": ids().out(d["id"]), "title": d.get("title") or d.get("file_name") or "文档",
                   "wiki_error": d.get("error_message") or "文档解析失败，未生成 Wiki"}
                  for d in docs if d.get("parse_status") == "failed"]
        return {
            "enabled": True,
            "pages": pages,
            "updated_at": None,
            "documents": {"processing": len(pending), "failed": len(errors)},
            "pending_jobs": int(stats.get("pending_tasks") or 0),
            "errors": errors,
            "tasks": [{"id": ids().out(d["id"]), "title": d.get("title") or d.get("file_name") or "文档",
                       "message": "文档已可检索，Wiki 或其他增强任务尚未完成"} for d in pending],
        }

    @router.get("/kbs/{kb_id}/wiki/pages")
    async def wiki_pages(
        kb_id: str,
        page_type: str | None = Query(None, alias="type"),
        q: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> dict:
        raw_kb = ids().inp(kb_id, "知识库")
        types: list[str | None] = mapping.upstream_values(mapping.WIKI_TYPE, page_type) if page_type else [None]
        if not types:
            return {"items": [], "total": 0}

        async def fetch(value: str | None, page: int, page_size: int) -> tuple[list[dict], int]:
            params: dict[str, Any] = {"page": page, "page_size": page_size, "sort_by": "title", "sort_order": "asc"}
            if value:
                params["page_type"] = value
            if q:
                params["query"] = q
            body = await _wiki(raw_kb, "pages", params=params) or {}
            return body.get("pages") or [], int(body.get("total") or 0)

        try:
            pages, total = await window(
                fetch, types, offset, limit, key=lambda p: str(p.get("title") or ""), reverse=False
            )
        except WikiDisabled:
            # the knowledge-base page shows its own "Wiki is off" state from wiki/status
            return {"items": [], "total": 0}
        return {"items": [mapping.wiki_item(p, ids()) for p in pages], "total": total}

    @router.get("/kbs/{kb_id}/wiki/page")
    async def wiki_page(kb_id: str, slug: str) -> dict:
        raw_kb = ids().inp(kb_id, "知识库")
        # slugs may hold '/' (entity/pump); each part is encoded and '..' is refused
        path = "pages/" + segments(slug, "Wiki 页面")
        neighbours = asyncio.create_task(_wiki_neighbours(raw_kb, slug))
        try:
            page = await _wiki(raw_kb, path)
        except BaseException:
            neighbours.cancel()
            raise
        docs, nodes = await asyncio.gather(
            _wiki_sources(raw_kb, [raw for raw, _ in mapping.source_refs(page.get("source_refs"))]), neighbours
        )
        return mapping.wiki_page(page, ids(), nodes=nodes, docs=docs)

    async def _wiki_neighbours(raw_kb: str, slug: str) -> dict[str, dict]:
        """slug -> graph node (title, page_type) of the pages a wiki page links with, as far as found in time.

        The page detail names its links by slug only (and titles its backlinks); one ego graph
        request around the page names them all. WeKnora leaves index pages out of the graph
        unless asked for, so every page type is listed.
        """

        params = {
            "mode": "ego",
            "center": slug,
            "depth": 1,
            "limit": WIKI_LINKS_LIMIT,
            "types": ",".join(mapping.WIKI_TYPE),
        }
        try:
            body = await asyncio.wait_for(_wiki(raw_kb, "graph", params=params), WIKI_LINKS_WAIT_S) or {}
        except (ProviderError, asyncio.TimeoutError) as exc:
            logger.info("titles of the pages linked with %s not read: %r", slug, exc)
            return {}
        return {n["slug"]: n for n in body.get("nodes") or [] if isinstance(n, dict) and n.get("slug")}

    async def _wiki_sources(raw_kb: str, raw_ids: list[str]) -> dict[str, dict | None]:
        """knowledge id -> WeKnora document of a wiki page's sources; None for one not found."""

        if len(raw_ids) <= WIKI_SOURCE_LOOKUPS:
            found = await _docs_by_id([ids().out(r) for r in raw_ids])
            return {r: found.get(ids().out(r)) for r in raw_ids}
        try:
            listed = {k["id"]: k for k in await _list_knowledge(raw_kb)}
        except ProviderError as exc:
            logger.warning("wiki sources not looked up: %s", exc)
            return {}
        return {r: listed.get(r) for r in raw_ids}

    @router.get("/kbs/{kb_id}/wiki/graph")
    async def wiki_graph(kb_id: str, center: str | None = None, limit: int = Query(300, ge=1, le=2000)) -> dict:
        raw_kb = ids().inp(kb_id, "知识库")
        pool = _wiki(raw_kb, "graph", params={"mode": "overview", "limit": WIKI_GRAPH_POOL})
        try:
            if center:
                overview, ego = await asyncio.gather(pool, _wiki_ego(raw_kb, center))
            else:
                overview, ego = await pool, None
        except WikiDisabled:
            return {"nodes": [], "edges": []}
        return mapping.graph_view(overview or {}, ego, center, limit)

    async def _wiki_ego(raw_kb: str, center: str) -> dict | None:
        """WeKnora's graph of ``center`` and its neighbours; None when WeKnora cannot place the centre.

        Every page type is listed, so an index page can be the centre.
        """

        params = {
            "mode": "ego",
            "center": center,
            "depth": 1,
            "limit": WIKI_LINKS_LIMIT,
            "types": ",".join(mapping.WIKI_TYPE),
        }
        try:
            return await _wiki(raw_kb, "graph", params=params) or {}
        except WikiDisabled:
            raise
        except ProviderError as exc:
            # WeKnora answers a centre it does not have with a 500; show the overview in that case
            logger.info("wiki graph around %s not read: %s", center, exc)
            return None

    return router
