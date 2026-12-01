"""modeling-agent/v1 routes (contract ``kb-suite/contracts/modeling-agent/v1``).

Callers: onto-hub only, with a service key (``MODELING_ADAPTER_KEYS``, capabilities ``read`` and ``write``) and
the user's delegation token (``X-Delegation-Token``, ``aud=onto-hub``). onto-hub decides who may build a package;
the adapter needs the user only to act as them at the engine. Each engine project has a single owner (PR 555):
a builder other than the one who created the workspace is refused by the engine (``forbidden``).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import posixpath
import re
from pathlib import Path, PurePosixPath
from typing import Any, AsyncIterator, Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import httpx
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from onto_kit import sse
from onto_kit.caller import Access, Caller
from onto_kit.delegation import Verifier
from onto_kit.errors import ApiError, install_error_handlers, not_found
from onto_kit.keys import KeyRing, parse_keys

from . import CONTRACT, __version__
from . import translate as tr
from .config import Settings
from .engine import Auth, EngineClient
from .identity import Identity, Principal, build_identity, principal_of
from .runs import RunLog, RunManager, compute_check
from .store import Store

logger = logging.getLogger(__name__)

CAPABILITIES = ("read", "write")
SCOPE_FOR = {"read": frozenset({"onto:read", "onto:write"}), "write": frozenset({"onto:write"})}
FEATURES = ["materials.map", "questions", "auto_build", "check", "release.zip", "anchors.file"]
MAX_MATERIAL_MB = 20
MAX_MATERIALS = 500
# onto-hub serves version zips up to this size (ontology-package/v1 §3)
MAX_BASE_ZIP_BYTES = 64 * 1024 * 1024
DEFAULT_GOAL = "用上传的资料构建「{name}」本体包：整理业务对象、操作、规则和指标。"
MODES = ("guided", "auto")
# The engine's report checker reads a source location up to whitespace or 「|，。；、」, so a material whose name
# holds one of them can never be cited and the research report never passes; ``#`` starts the place in an anchor
# (``file:<path>#p:3``) for the engine and for onto-hub alike.
ENGINE_NAME_BREAKS = re.compile(r"[\s|，。；、#]+")


def _engine_factory(settings: Settings, identity: Identity,
                    transport: httpx.AsyncBaseTransport | None) -> Callable[[Principal], EngineClient]:
    def engine_for(principal: Principal) -> EngineClient:
        async def token() -> str | None:
            return await identity.token(principal)

        return EngineClient(settings.engine_url, Auth(token, lambda: identity.invalidate(principal)),
                            timeout_s=settings.engine_timeout_s, transport=transport)

    return engine_for


def _access(settings: Settings, verifier: Verifier | None) -> Access:
    parsed = parse_keys(settings.keys, CAPABILITIES)
    if settings.trust_mode != "off" and verifier is None:
        verifier = Verifier(settings.jwks_url, settings.trust_issuer, settings.delegation_audience)
    # in required mode every key must come with a delegation token
    names = frozenset(key.name for key in parsed)
    return Access(keys=KeyRing(parsed), mode=settings.trust_mode, verifier=verifier, required_keys=names,
                  tenant=settings.tenant, scope_for=SCOPE_FOR)


async def _frames(log: RunLog, after: int, heartbeat_s: float = sse.HEARTBEAT_S) -> AsyncIterator[str]:
    """``onto_kit.sse.stream``, except that a run whose driver let go ends the stream at a heartbeat."""
    yield "retry: 3000\n\n"
    async for event in log.events.follow(after, heartbeat_s=heartbeat_s):
        if event is not None:
            yield sse.frame(event)
            continue
        if log.detached:
            return
        yield ": heartbeat\n\n"


def _under(base: str, url: str) -> bool:
    """``url`` is on the ``base`` host, inside its path."""
    if not base or not url:
        return False
    outer, inner = urlsplit(base), urlsplit(url)
    if (inner.scheme, inner.netloc) != (outer.scheme, outer.netloc):
        return False
    path = PurePosixPath(posixpath.normpath(inner.path or "/"))
    return path.is_relative_to(PurePosixPath(outer.path or "/"))


def _safe_filename(name: str) -> str:
    """The material's file name in the engine. Characters the engine cannot read back in a source location become
    ``_`` (see ``ENGINE_NAME_BREAKS``); the original title stays in ``meta.source``."""
    base = PurePosixPath(str(name or "").replace("\\", "/")).name.lstrip(".").strip()
    base = ENGINE_NAME_BREAKS.sub("_", base)
    if not base:
        raise ApiError("bad_request", "文件名不合法")
    return base


def _source(meta: str) -> dict:
    try:
        data = json.loads(meta or "{}")
    except ValueError as exc:
        raise ApiError("bad_request", "meta 要是 JSON") from exc
    source = data.get("source") if isinstance(data, dict) else None
    if not isinstance(source, dict) or source.get("kind") not in ("kb", "upload"):
        raise ApiError("bad_request", "meta.source.kind 要是 kb 或 upload")
    keys = ("kind", "kb_id", "doc_id", "folder", "title")
    return {key: str(source[key]) for key in keys if source.get(key) not in (None, "")}


def _identity_of(source: dict) -> str:
    return "\n".join(str(source.get(key) or "") for key in ("kind", "kb_id", "doc_id", "title"))


def _unique_filename(filename: str, source: dict, known: dict[str, dict]) -> str:
    """Two different source documents with one file name would replace each other in the engine: suffix one."""
    clash = [path for path, other in known.items()
             if PurePosixPath(path).name == filename and _identity_of(other) != _identity_of(source)]
    if not clash:
        return filename
    tag = hashlib.sha256(_identity_of(source).encode()).hexdigest()[:6]
    stem, suffix = Path(filename).stem, Path(filename).suffix
    return f"{stem}-{tag}{suffix}"


def create_app(settings: Settings | None = None, *, engine_transport: httpx.AsyncBaseTransport | None = None,
               identity_transport: httpx.AsyncBaseTransport | None = None,
               hub_transport: httpx.AsyncBaseTransport | None = None, verifier: Verifier | None = None,
               identity: Identity | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.check()
    access = _access(settings, verifier)
    identity = identity or build_identity(settings, transport=identity_transport, verifier=access.verifier)
    store = Store(Path(settings.data_dir) / "modeling-adapter.db")
    store.prune(settings.retention_s)
    engine_for = _engine_factory(settings, identity, engine_transport)
    manager = RunManager(store, engine_for, poll_s=settings.poll_s)
    idem_locks: dict[str, asyncio.Lock] = {}

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await manager.shutdown()
        store.close()

    app = FastAPI(title="modeling-adapter", version=__version__, lifespan=lifespan)
    install_error_handlers(app)
    app.state.store = store
    app.state.manager = manager
    app.state.identity = identity

    async def caller_of(request: Request, capability: str) -> Caller:
        caller = await access.from_request(request)
        caller.require(capability)
        caller.require_user()
        identity.remember(caller)
        return caller

    def workspace_of(caller: Caller, wid: str) -> dict:
        workspace = store.workspace(wid)
        if workspace is None or workspace["tenant"] != caller.tenant:
            raise not_found("工作区")
        return workspace

    def run_of(workspace: dict, rid: str) -> dict:
        run = store.run(rid)
        if run is None or run["workspace_id"] != workspace["id"]:
            raise not_found("构建")
        return run

    async def idempotent(request: Request, caller: Caller,
                         work: Callable[[], Awaitable[tuple[int, Any]]]) -> JSONResponse:
        key = request.headers.get("idempotency-key", "").strip()
        if not key:
            status, body = await work()
            return JSONResponse(body, status_code=status)
        scope = f"{caller.key}|{caller.tenant}|{caller.user}|{request.method}|{request.url.path}"
        lock = idem_locks.setdefault(f"{scope}|{key}", asyncio.Lock())
        async with lock:
            hit = store.idempotent(scope, key)
            if hit is not None:
                return JSONResponse(hit[1], status_code=hit[0])
            status, body = await work()
            store.remember_idempotent(scope, key, status, body)
        return JSONResponse(body, status_code=status)

    # ---- §3 capabilities, health ----

    @app.get("/v1/capabilities")
    async def capabilities():
        version = ""
        with contextlib.suppress(ApiError):  # capabilities still answer while the engine is down
            version = str((await engine_for(("", "")).client_config()).get("server_version") or "")
        return {"contract": CONTRACT, "provider": {"type": "onto-modeling", "version": version, "label": "建模"},
                "features": FEATURES, "limits": {"max_material_mb": MAX_MATERIAL_MB, "max_materials": MAX_MATERIALS},
                "identity": identity.mode}

    @app.get("/v1/health")
    async def health():
        try:
            config = await engine_for(("", "")).client_config()
        except ApiError:
            return {"ok": False, "engine": {"reachable": False, "version": None}}
        return {"ok": True, "engine": {"reachable": True, "version": config.get("server_version")}}

    # ---- §4 workspaces ----

    async def fetch_base(caller: Caller, zip_url: str) -> bytes:
        hub = settings.ontohub_url
        url = urljoin(hub, zip_url) if hub else ""
        if not _under(hub, url):
            raise ApiError("bad_request", "base.zip_url 要指向 onto-hub")
        headers = {}
        if settings.ontohub_key:
            headers["Authorization"] = f"Bearer {settings.ontohub_key}"
        if caller.delegation is not None:
            headers["X-Delegation-Token"] = caller.delegation.token
        try:
            async with httpx.AsyncClient(timeout=60, trust_env=False, transport=hub_transport) as client:
                async with client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code >= 400:
                        raise ApiError("unavailable", f"取不到基础版本的包（HTTP {resp.status_code}）")
                    chunks, size = [], 0
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_BASE_ZIP_BYTES:
                            raise ApiError("payload_too_large", "基础版本的包超过 64 MB")
                        chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "onto-hub 不可用，取不到基础版本的包") from exc
        return b"".join(chunks)

    async def make_project(caller: Caller, engine: EngineClient, name: str, goal: str, base: dict | None) -> dict:
        if base:
            content = await fetch_base(caller, str(base.get("zip_url") or ""))
            staged = await engine.upload(f"{name}-{base.get('version') or 'base'}.zip", content, "project_import",
                                         "application/zip")
            project = await engine.import_project(str(staged.get("upload_id")), name)
            await engine.set_goal(str(project["id"]), goal)
            return project
        return await engine.create_project(await engine.name_for(name), goal)

    @app.post("/v1/workspaces")
    async def create_workspace(request: Request):
        caller = await caller_of(request, "write")
        body = await request.json()
        if not isinstance(body, dict):
            raise ApiError("bad_request", "请求体要是对象")
        package_id = str(body.get("package_id") or "").strip()
        name = str(body.get("name") or "").strip()
        if not package_id or not name:
            raise ApiError("bad_request", "要给 package_id 和 name")
        base = body.get("base") if isinstance(body.get("base"), dict) else None
        goal = str(body.get("goal") or "").strip() or DEFAULT_GOAL.format(name=name)

        async def work() -> tuple[int, dict]:
            engine = engine_for(principal_of(caller))
            known = store.workspace_for_package(caller.tenant, package_id)
            if known is not None and await project_exists(engine, known["project_id"]):
                return 200, {"workspace_id": known["id"], "created": False}
            project = await make_project(caller, engine, name, goal, base)
            pid = str(project["id"])
            baseline = tr.counts_of(await engine.stats(pid)) if base else None
            version = str(base.get("version") or "") if base else None
            if known is not None:
                store.update_workspace(known["id"], project_id=pid, name=name, goal=goal, base_version=version,
                                       baseline=baseline)
                return 201, {"workspace_id": known["id"], "created": True}
            workspace = store.add_workspace(tenant=caller.tenant, package_id=package_id, name=name, goal=goal,
                                            project_id=pid, created_by=caller.require_user(), base_version=version,
                                            baseline=baseline)
            logger.info("workspace %s -> project %s for %s", workspace["id"], pid, caller.user)
            return 201, {"workspace_id": workspace["id"], "created": True}

        return await idempotent(request, caller, work)

    async def project_exists(engine: EngineClient, pid: str) -> bool:
        try:
            await engine.get_project(pid)
        except ApiError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    @app.get("/v1/workspaces/{wid}")
    async def get_workspace(wid: str, request: Request):
        caller = await caller_of(request, "read")
        workspace = workspace_of(caller, wid)
        engine = engine_for(principal_of(caller))
        counts = tr.counts_of(await engine.stats(workspace["project_id"]))
        active = store.active_run(wid)
        last = store.last_run(wid)
        if active is not None:
            state = "waiting_user" if active["state"] == "waiting_user" else "building"
            manager.ensure_driver(active, workspace)
        elif last is not None and last["state"] == "failed":
            state = "error"
        else:
            state = "idle"
        return {"workspace_id": wid, "package_id": workspace["package_id"], "name": workspace["name"], "state": state,
                "current_run": active["id"] if active else None, "counts": counts,
                "base_version": workspace["base_version"]}

    # ---- materials ----

    @app.post("/v1/workspaces/{wid}/materials")
    async def upload_material(wid: str, request: Request, file: UploadFile = File(...), meta: str = Form("{}")):
        caller = await caller_of(request, "write")
        workspace = workspace_of(caller, wid)
        source = _source(meta)
        content = await file.read(MAX_MATERIAL_MB * 1024 * 1024 + 1)
        if len(content) > MAX_MATERIAL_MB * 1024 * 1024:
            raise ApiError("payload_too_large", f"资料不能超过 {MAX_MATERIAL_MB} MB")
        known = store.material_sources(wid)
        filename = _unique_filename(_safe_filename(file.filename or source.get("title", "")), source, known)

        async def work() -> tuple[int, dict]:
            if len(known) >= MAX_MATERIALS:
                raise ApiError("conflict", f"一个工作区最多 {MAX_MATERIALS} 份资料")
            engine = engine_for(principal_of(caller))
            saved = await engine.upload_resource(workspace["project_id"], filename, content, file.content_type or "")
            path = str((saved.get("material") or {}).get("path") or "")
            if not path:
                raise ApiError("unavailable", "建模没有返回资料路径")
            store.put_material(wid, path, source, caller.require_user())
            return 201, {"material_id": tr.material_id(wid, path), "path": path}

        return await idempotent(request, caller, work)

    @app.get("/v1/workspaces/{wid}/materials")
    async def list_materials(wid: str, request: Request):
        caller = await caller_of(request, "read")
        workspace = workspace_of(caller, wid)
        engine = engine_for(principal_of(caller))
        resources, map_data = await asyncio.gather(engine.resources(workspace["project_id"]),
                                                   engine.material_map(workspace["project_id"]))
        by_path = {str(item.get("path")): item for item in map_data.get("items") or []}
        sources = store.material_sources(wid)
        return [tr.material_row(wid, item, by_path.get(str(item.get("path"))), sources.get(str(item.get("path"))))
                for item in resources]

    # ---- §5 runs ----

    @app.post("/v1/workspaces/{wid}/runs")
    async def create_run(wid: str, request: Request):
        caller = await caller_of(request, "write")
        workspace = workspace_of(caller, wid)
        body = await request.json()
        mode = str((body or {}).get("mode") or "guided")
        if mode not in MODES:
            raise ApiError("bad_request", "mode 要是 guided 或 auto")
        instruction = str((body or {}).get("instruction") or "").strip()

        async def work() -> tuple[int, dict]:
            run = await manager.start(workspace, principal_of(caller), mode, instruction)
            return 201, {"run_id": run["id"]}

        return await idempotent(request, caller, work)

    @app.get("/v1/workspaces/{wid}/runs/{rid}")
    async def get_run(wid: str, rid: str, request: Request):
        caller = await caller_of(request, "read")
        workspace = workspace_of(caller, wid)
        run = run_of(workspace, rid)
        manager.ensure_driver(run, workspace)
        return {"run_id": rid, "mode": run["mode"], "state": run["state"], "error": run["error"]}

    @app.get("/v1/workspaces/{wid}/runs/{rid}/events")
    async def run_events(wid: str, rid: str, request: Request, after: int | None = None):
        caller = await caller_of(request, "read")
        workspace = workspace_of(caller, wid)
        run = run_of(workspace, rid)
        manager.ensure_driver(run, workspace)
        log = manager.log(run)
        start = sse.resume_point(after, request.headers.get("last-event-id"))
        return StreamingResponse(_frames(log, start), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/v1/workspaces/{wid}/runs/{rid}/steer")
    async def steer(wid: str, rid: str, request: Request):
        caller = await caller_of(request, "write")
        workspace = workspace_of(caller, wid)
        run = run_of(workspace, rid)
        text = str(((await request.json()) or {}).get("text") or "").strip()
        if not text:
            raise ApiError("bad_request", "text 不能为空")
        manager.ensure_driver(run, workspace)

        async def work() -> tuple[int, dict]:
            return 200, await manager.steer(run, workspace, principal_of(caller), text)

        return await idempotent(request, caller, work)

    @app.post("/v1/workspaces/{wid}/runs/{rid}/cancel")
    async def cancel(wid: str, rid: str, request: Request):
        caller = await caller_of(request, "write")
        workspace = workspace_of(caller, wid)
        run = run_of(workspace, rid)

        async def work() -> tuple[int, dict]:
            await manager.cancel(run, workspace, principal_of(caller))
            return 200, {"run_id": rid, "state": (store.run(rid) or run)["state"]}

        return await idempotent(request, caller, work)

    @app.post("/v1/workspaces/{wid}/questions/{qid}/answer")
    async def answer(wid: str, qid: str, request: Request):
        caller = await caller_of(request, "write")
        workspace = workspace_of(caller, wid)
        question = store.question(qid)
        if question is None or question["workspace_id"] != wid:
            raise not_found("问题")
        body = await request.json()
        if not isinstance(body, dict):
            raise ApiError("bad_request", "请求体要是对象")
        run = store.run(question["run_id"])
        if run is not None:
            manager.ensure_driver(run, workspace)

        async def work() -> tuple[int, dict]:
            return 200, await manager.answer(question, workspace, principal_of(caller), body)

        return await idempotent(request, caller, work)

    # ---- §7 publish ----

    @app.get("/v1/workspaces/{wid}/publish/check")
    async def publish_check(wid: str, request: Request):
        caller = await caller_of(request, "read")
        workspace = workspace_of(caller, wid)
        return await compute_check(engine_for(principal_of(caller)), workspace["project_id"])

    @app.post("/v1/workspaces/{wid}/releases")
    async def release(wid: str, request: Request):
        caller = await caller_of(request, "write")
        workspace = workspace_of(caller, wid)
        request_id = str(((await request.json()) or {}).get("request_id") or "").strip()
        if not request_id:
            raise ApiError("bad_request", "要给 request_id")
        active = store.active_run(wid)
        if active is not None:
            raise ApiError("conflict", "构建还没结束，结束后再发布")

        async def work() -> tuple[int, dict]:
            engine = engine_for(principal_of(caller))
            engine_request = "kbs-" + hashlib.sha256(f"{wid}\n{request_id}".encode()).hexdigest()[:40]
            record = await engine.release(workspace["project_id"], engine_request)
            ref = str(record.get("version") or "")
            digest = f"sha256:{record.get('sha256')}" if record.get("sha256") else ""
            counts = tr.counts_of(await engine.stats(workspace["project_id"]))
            store.add_release(wid, ref, digest, request_id, counts)
            store.update_workspace(wid, baseline=counts, base_version=None)
            body = {"release_ref": ref, "digest": digest, "created_at": record.get("at")}
            hub = record.get("hub") if isinstance(record.get("hub"), dict) else None
            if hub:
                body["hub_ref"] = {key: hub.get(key) for key in ("ontology_id", "release_id", "package_digest")}
            return 201, body

        return await idempotent(request, caller, work)

    @app.get("/v1/workspaces/{wid}/releases/{ref}/package.zip")
    async def package_zip(wid: str, ref: str, request: Request):
        caller = await caller_of(request, "read")
        workspace = workspace_of(caller, wid)
        body, headers = await engine_for(principal_of(caller)).download(workspace["project_id"], ref)
        out = {"Content-Disposition": f'attachment; filename="{ref}.zip"'}
        sha = headers.get("x-package-sha256")
        if sha:
            out["X-Package-Digest"] = f"sha256:{sha}"
        return StreamingResponse(body, media_type="application/zip", headers=out)

    # ---- §9 evaluation: not offered (no "evaluation" in features) ----

    @app.api_route("/v1/evaluations{rest:path}", methods=["GET", "POST"])
    async def evaluations(rest: str, request: Request):
        await caller_of(request, "read")
        raise ApiError("unsupported", "这个适配服务不提供评测（capabilities 里没有 evaluation）")

    return app
