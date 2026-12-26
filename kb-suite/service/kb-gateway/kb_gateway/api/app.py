from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .. import __version__, manuals, media, mineru
from ..auth import AuthError, KeyRing, parse_keys
from ..authz import END_USER_TOKEN_REQUIRED_CODE, AuthzNotFound, AuthzUnavailable, EndUserTokenRequired
from ..config import get_settings, load_backends
from ..deps import State, set_state, state
from ..trust import Trust, Verifier
from ..registry import Registry, UpstreamError
from ..request_context import REQUEST_ID, RequestIdMiddleware
from . import da_tools, knowledge_context, management, revisions, trust_api
from .mcp_server import AuthenticatedMcpApp, mcp

logger = logging.getLogger(__name__)


def _error(code: str, message: str, **extra) -> dict:
    return {"error": {"code": code, "message": message, **extra}}


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if app.state.gateway is None:
        registry = Registry.from_configs(load_backends())
        set_state(State(registry=registry, keys=KeyRing(parse_keys(settings.keys)), trust=trust_from(settings)))
    else:
        set_state(app.state.gateway)
    registry = state().registry
    store = state().mineru
    media_store = state().media

    async def hand_over(backend):
        if backend.enterprise:
            return
        ocr_applied = await mineru.hand_over(store, backend)
        media_applied = await media.hand_over(media_store, backend)
        if ocr_applied or media_applied:
            await backend.refresh()

    registry.on_ready.append(hand_over)
    await registry.refresh()
    for backend in registry.backends:
        logger.info("backend %s (%s): %s", backend.id, backend.type, "ok" if backend.healthy else backend.last_error)
    registry.start(settings.refresh_interval_s)
    worker = None
    managed = settings.enterprise and settings.authz_mode == "enforce"
    if settings.manual_enabled and managed and "dap" in registry.by_id:
        worker = asyncio.create_task(manuals.follow_organizations())
    try:
        async with mcp.session_manager.run():
            yield
    finally:
        if worker:
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
        registry.on_ready.remove(hand_over)
        await state().authz.close()
        await registry.close()
        set_state(None)


def trust_from(settings) -> Trust:
    verifier = None
    mode = "required" if settings.enterprise else settings.trust_mode
    if settings.enterprise and not all((settings.trust_jwks_url, settings.trust_issuer, settings.trust_audience,
                                        settings.authz_url, settings.authz_key.get_secret_value())):
        raise ValueError("enterprise requires delegation verification and the authorization access service")
    if mode != "off":
        verifier = Verifier(settings.trust_jwks_url, settings.trust_issuer, settings.trust_audience)
    required = frozenset(k.strip() for k in settings.trust_required_keys.split(",") if k.strip())
    return Trust(mode=mode, verifier=verifier, required_keys=required,
                 require_qualified_binding=settings.enterprise or settings.trust_require_qualified_binding)


def create_app(gateway: State | None = None) -> FastAPI:
    """``gateway`` is injected by tests; production builds it from settings."""

    app = FastAPI(title="kb-gateway", version=__version__, lifespan=lifespan)
    app.state.gateway = gateway
    app.add_middleware(RequestIdMiddleware, gateway_state=state)

    @app.exception_handler(Exception)
    async def _internal_error(request: Request, exc: Exception) -> PlainTextResponse:
        identifier = getattr(request.state, "request_id", None)
        headers = {REQUEST_ID: identifier} if identifier else None
        return PlainTextResponse("Internal Server Error", status_code=500, headers=headers)

    @app.exception_handler(AuthError)
    async def _auth_error(_: Request, exc: AuthError) -> JSONResponse:
        return JSONResponse(_error("auth", exc.message), status_code=exc.status)

    @app.exception_handler(UpstreamError)
    async def _upstream_error(_: Request, exc: UpstreamError) -> JSONResponse:
        extra = {**exc.details, **({"backend": exc.backend} if exc.backend else {})}
        return JSONResponse(_error(exc.code, exc.message, **extra), status_code=exc.status)

    @app.exception_handler(AuthzUnavailable)
    async def _authz_error(_: Request, exc: AuthzUnavailable) -> JSONResponse:
        return JSONResponse(_error("authz_unavailable", str(exc)), status_code=503)

    @app.exception_handler(AuthzNotFound)
    async def _authz_not_found(_: Request, exc: AuthzNotFound) -> JSONResponse:
        return JSONResponse(_error("not_found", str(exc)), status_code=404)

    @app.exception_handler(EndUserTokenRequired)
    async def _end_user_token_required(_: Request, exc: EndUserTokenRequired) -> JSONResponse:
        return JSONResponse(_error(END_USER_TOKEN_REQUIRED_CODE, str(exc)), status_code=401)

    @app.get("/healthz")
    async def healthz() -> dict:
        gateway = state()
        registry = gateway.registry
        return {
            "status": "ok",
            "version": __version__,
            "authz_mode": gateway.authz.settings.authz_mode,
            "backends": {b.id: "ok" if b.healthy else "unavailable" for b in registry.backends if b.visible},
        }

    app.include_router(trust_api.router)
    app.include_router(knowledge_context.router)
    app.include_router(revisions.router)
    app.include_router(management.router)
    app.include_router(da_tools.router)
    # a session manager runs once; each app (tests build several) needs its own
    mcp._session_manager = None  # pylint: disable=protected-access  # noqa: SLF001
    app.mount("/mcp", AuthenticatedMcpApp(mcp.streamable_http_app()))
    return app
