"""The onto-hub application: ``create_app`` wires settings, callers, storage and the registry routes."""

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
from .registry import api as registry_api
from .registry.evaluation import EvaluationPort
from .registry.events import EventHub
from .registry.port import Registry
from .registry.seed import seed
from .registry.store import Store

logger = logging.getLogger(__name__)


def build_registry(settings: Settings, *, evaluation: EvaluationPort | None = None) -> Registry:
    timeout = settings.upstream_timeout_s
    return Registry(
        Store(settings.state_dir), tenant=settings.tenant,
        data=DataClient(settings.data_url, settings.data_key, timeout_s=timeout),
        kbgw=KbgwClient(settings.kbgw_url, settings.kbgw_key, timeout_s=timeout),
        events=EventHub(settings.event_buffer_s), evaluation=evaluation,
        max_package_bytes=settings.max_package_mb * 1024 * 1024,
    )


def create_app(settings: Settings | None = None, *, registry: Registry | None = None,
               access: Access | None = None) -> FastAPI:
    """``registry`` and ``access`` are injected by tests; production builds them from settings."""
    settings = settings or get_settings()
    registry = registry or build_registry(settings)
    access = access or build_access(settings)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.seed_dir:
            created = await seed(registry, settings.seed_dir)
            if created:
                logger.info("seeded %d package(s) from %s", len(created), settings.seed_dir)
        yield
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
    # The runs part (contract ontology-agent/v1) is mounted here at integration:
    #   from .runs import api as runs_api
    #   runs_api.install(app, registry=registry, settings=settings)

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok", "version": __version__, "trust_mode": settings.trust_mode,
                "data": registry.data is not None and registry.data.configured,
                "kbgw": registry.kbgw is not None and registry.kbgw.configured}

    return app
