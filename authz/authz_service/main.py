import asyncio
import hashlib
import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .access_journal import Logs
from .api import access, admin, enterprise, identity, knowledge, log_query, resources
from .config import ROOT, Deployment, Settings, load_sources, read_secret
from .connector import ConnectorError, connector_caller, fetch_users
from .deps import KeyRing
from .directory import DirectorySync
from .engine import Engine, EngineError
from .enterprise_store import EnterprisePDP, EnterpriseStore
from .explain import Inspector
from .management import ManagementService
from .membership import MembershipVerifier
from .pdp import PDP
from .roles import Roles
from .store import DB_ERRORS, Store
from .sync import Sync

logger = logging.getLogger(__name__)


async def periodic(seconds, operation, errors, message, *, immediate=False):
    if not immediate:
        await asyncio.sleep(seconds)
    while True:
        try:
            await operation()
        except errors:
            logger.warning(message)
        await asyncio.sleep(seconds)


async def cancel_task(task):
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def lifespan(app):
    settings = Settings()
    if settings.enterprise != app.state.enterprise:
        raise ValueError("deployment mode changed after route configuration")
    enabled_backends = settings.parsed_enabled_backends() if settings.enterprise else ()
    sources = {} if settings.enterprise else load_sources(settings.sources_file)
    keys = KeyRing(settings.keys, sources, enterprise=settings.enterprise)
    roles = Roles(ROOT / "model/roles.yaml", enterprise=settings.enterprise)
    model = json.loads((ROOT / "model/model.json").read_text())
    model_hash = hashlib.sha256((ROOT / "model/model.fga").read_bytes()).hexdigest()
    if not settings.enterprise and bool(settings.authserver_url) != bool(settings.authserver_token_env):
        raise ValueError("connector requires both URL and token environment variable name")
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(
            httpx.AsyncClient(base_url=settings.openfga_url, timeout=8, trust_env=False)
        )
        engine = Engine(client, consistent_lists=settings.enterprise)
        store_type = EnterpriseStore if settings.enterprise else Store
        store = await store_type.connect(settings.database_url.get_secret_value(), engine, roles)
        stack.push_async_callback(store.pool.close)
        await store.start(sources, [caller for _, caller in keys.entries], model, model_hash)
        app.state.keys = keys
        app.state.store = store
        app.state.manual_enabled = settings.manual_enabled
        if settings.enterprise:
            app.state.pdp = EnterprisePDP(store, engine, roles, enabled_backends=enabled_backends)
            identity_client = await stack.enter_async_context(httpx.AsyncClient(timeout=5, trust_env=False))
            membership = MembershipVerifier(
                identity_client, settings.identity_url, settings.membership_key.get_secret_value()
            )
            app.state.service = ManagementService(store, membership, enabled_backends=enabled_backends)
            directory = DirectorySync(app.state.service, membership)
            app.state.directory = directory
            task = asyncio.create_task(directory.run(settings.directory_sync_seconds))
            stack.push_async_callback(cancel_task, task)
        else:
            app.state.sync = sync = Sync(store, roles, sources)
            app.state.pdp = PDP(store, engine, roles)
            app.state.inspector = Inspector(store, app.state.pdp, roles)
        logs = Logs(
            store.pool, required=settings.enterprise or settings.access_log_required, days=settings.access_log_days,
        )
        app.state.logs = logs
        retention = asyncio.create_task(
            periodic(86400, logs.prune, DB_ERRORS, "access log retention cleanup failed", immediate=True)
        )
        stack.push_async_callback(cancel_task, retention)
        recovery = asyncio.create_task(
            periodic(5, store.recover, DB_ERRORS + (EngineError,), "authorization tuple synchronization pending")
        )
        stack.push_async_callback(cancel_task, recovery)
        app.state.platform_sync = None
        if not settings.enterprise and settings.authserver_url:
            token = read_secret(settings.authserver_token_env)
            connector = await stack.enter_async_context(
                httpx.AsyncClient(base_url=settings.authserver_url, timeout=10, trust_env=False)
            )
            sync_lock = asyncio.Lock()

            async def poll():
                async with sync_lock:
                    users = await fetch_users(connector, token)
                    return await sync.platform_users(connector_caller, users)

            app.state.platform_sync = poll
            task = asyncio.create_task(
                periodic(
                    settings.authserver_sync_seconds,
                    poll,
                    DB_ERRORS + (httpx.HTTPError, ConnectorError, EngineError),
                    "platform account synchronization failed",
                    immediate=True,
                )
            )
            stack.push_async_callback(cancel_task, task)
        yield


class ErrorResponse(access.Input):
    detail: str


class AuthorizationApp(FastAPI):
    def openapi(self):
        schema = super().openapi()
        # Older FastAPI releases omit these optional fields from the published validation error contract.
        # The response handler below still strips input and context from every error.
        properties = schema["components"]["schemas"]["ValidationError"]["properties"]
        properties.setdefault("input", {"title": "Input"})
        properties.setdefault("ctx", {"type": "object", "title": "Context"})
        return schema


def create_app():
    enterprise_mode = Deployment().enterprise
    app = AuthorizationApp(
        title="Authorization Service",
        version="1.0",
        lifespan=lifespan,
        responses={
            503: {"model": ErrorResponse, "description": "Dependency unavailable. Treat this response as a denial."},
        },
    )

    async def database_error(request: Request, exc: Exception):
        return JSONResponse(status_code=503, content={"detail": "authorization database unavailable"})

    for error in DB_ERRORS:
        app.add_exception_handler(error, database_error)

    @app.exception_handler(EngineError)
    async def engine_error(request: Request, exc: EngineError):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = [{field: error[field] for field in ("loc", "msg", "type")} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": details})

    app.state.enterprise = enterprise_mode
    app.include_router(access.router)
    if enterprise_mode:
        app.include_router(enterprise.router)
        app.include_router(knowledge.router)
    else:
        for router in (access.personal, resources.router, identity.router, admin.router, log_query.router):
            app.include_router(router)

    @app.get("/healthz", tags=["health"])
    async def health(request: Request):
        await request.app.state.store.health()
        return {"status": "ok"}

    return app


app = create_app()
