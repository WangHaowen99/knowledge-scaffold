"""The onto-hub application: ``create_app`` wires settings, callers, storage and the routes.

The routes are the registry's, the runs', the evaluations' and the Hub-compatible API the evaluation service
fetches packages from.
"""

from __future__ import annotations

import contextlib
import logging

from fastapi import FastAPI
from onto_kit.caller import Access
from onto_kit.errors import install_error_handlers

from . import __version__
from .clients.data import DataClient
from .clients.kbgw import KbgwClient
from .config import Settings, get_settings
from .deps import build_access
from .evaluation import api as evaluation_api
from .hubcompat import api as hubcompat_api
from .registry import api as registry_api
from .registry.events import EventHub
from .registry.port import Registry
from .registry.seed import seed
from .registry.store import Store
from .runs import api as runs_api
from .runs.settings import RunsSettings

logger = logging.getLogger(__name__)


def build_registry(settings: Settings) -> Registry:
    timeout = settings.upstream_timeout_s
    return Registry(
        Store(settings.state_dir), tenant=settings.tenant,
        data=DataClient(settings.data_url, settings.data_key, timeout_s=timeout),
        kbgw=KbgwClient(settings.kbgw_url, settings.kbgw_key, timeout_s=timeout),
        events=EventHub(settings.event_buffer_s),
        max_package_bytes=settings.max_package_mb * 1024 * 1024,
    )


def runs_settings(settings: Settings, access: Access) -> RunsSettings:
    return RunsSettings(
        access=access, data_dir=settings.state_dir,
        modeling_url=settings.modeling_url, modeling_key=settings.modeling_key,
        consumer_url=settings.consumer_url, consumer_key=settings.consumer_key,
        data_url=settings.data_url, data_key=settings.data_key,
        data_gateway_url=settings.data_gateway_url, data_gateway_token_env=settings.data_gateway_token_env,
        kbgw_url=settings.kbgw_url, kbgw_key=settings.kbgw_key, public_url=settings.public_url,
        swarm_token_url=settings.swarm_token_url, llm_base_url=settings.llm_base_url,
        llm_model=settings.llm_model, llm_api_key=settings.llm_api_key, llm_timeout_s=settings.llm_timeout_s,
        model_name=settings.model_name, package_link=settings.package_link, document_link=settings.document_link,
    )


def create_app(settings: Settings | None = None, *, registry: Registry | None = None,
               access: Access | None = None) -> FastAPI:
    """``registry`` and ``access`` are injected by tests; production builds them from settings."""
    settings = settings or get_settings()
    registry = registry or build_registry(settings)
    access = access or build_access(settings)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        await app.state.onto_runs.release_orphans()
        if settings.seed_dir:
            created = await seed(registry, settings.seed_dir)
            if created:
                logger.info("seeded %d package(s) from %s", len(created), settings.seed_dir)
        yield
        await app.state.evaluations.aclose()
        for client in (registry.data, registry.kbgw):
            if client is not None:
                await client.aclose()
        registry.store.close()

    app = FastAPI(title="onto-hub", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.registry = registry
    app.state.access = access
    install_error_handlers(app)
    app.include_router(registry_api.router)
    runs_api.install(app, registry=registry, settings=runs_settings(settings, access))
    releases = hubcompat_api.install(app, registry=registry, settings=settings)
    evaluation_api.install(app, registry=registry, settings=settings, packages=releases)
    registry.evaluations = app.state.evaluations

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok", "version": __version__, "trust_mode": settings.trust_mode,
                "data": registry.data is not None and registry.data.configured,
                "kbgw": registry.kbgw is not None and registry.kbgw.configured}

    return app
