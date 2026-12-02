"""The FastAPI application: ``create_app()`` wires settings, storage, keys, onto-hub and the model."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI

from onto_kit.caller import Access
from onto_kit.delegation import Verifier
from onto_kit.errors import install_error_handlers
from onto_kit.keys import KeyRing, parse_keys

from . import __version__
from .api import connectors as connector_routes
from .api import gateway as gateway_routes
from .api import mapping as mapping_routes
from .config import Settings, get_settings, split_list
from .connectors.base import Limits
from .connectors.service import Connectors, Opener
from .crypto import SecretBox, SecretError, parse_master_key
from .deps import CAPABILITIES, SCOPE_FOR, State
from .egress import EgressPolicy
from .hub import Hub
from .llm import Llm
from .store import Store

logger = logging.getLogger(__name__)
PURGE_EVERY_S = 3600.0


def _box(settings: Settings) -> SecretBox | None:
    if not settings.secret_key:
        logger.warning("ONTODATA_SECRET_KEY is not set: connectors with passwords cannot be saved")
        return None
    try:
        return SecretBox(parse_master_key(settings.secret_key))
    except SecretError as exc:
        raise RuntimeError(str(exc)) from exc


def build_state(settings: Settings, *, store: Store | None = None, verifier: Verifier | None = None,
                hub_transport: httpx.AsyncBaseTransport | None = None,
                llm_transport: httpx.AsyncBaseTransport | None = None,
                swarm_transport: httpx.AsyncBaseTransport | None = None, opener: Opener | None = None,
                env: dict[str, str] | None = None) -> State:
    keys = KeyRing(parse_keys(settings.keys, CAPABILITIES, env))
    if settings.trust_mode != "off" and verifier is None:
        verifier = Verifier(settings.trust_jwks_url, settings.trust_issuer, settings.trust_audience)
    access = Access(keys=keys, mode=settings.trust_mode, verifier=verifier,
                    required_keys=frozenset(split_list(settings.trust_required_keys)), tenant=settings.tenant,
                    scope_for=SCOPE_FOR)
    store = store or Store(Path(settings.state_dir) / "onto-data.db")
    limits = Limits(connect_timeout_s=settings.connect_timeout_s, statement_timeout_s=settings.statement_timeout_s,
                    max_rows=settings.max_rows)
    policy = EgressPolicy.from_settings(settings.egress_deny, settings.egress_allow)
    connectors = Connectors(store, _box(settings), policy, limits, concurrency=settings.connector_concurrency,
                            opener=opener)
    hub = Hub(settings.hub_url, settings.hub_key, token_url=settings.swarm_token_url, timeout_s=settings.hub_timeout_s,
              transport=hub_transport, swarm_transport=swarm_transport)
    llm = Llm(settings.llm_base_url, settings.llm_model, settings.llm_api_key, timeout_s=settings.llm_timeout_s,
              transport=llm_transport)
    return State(settings=settings, store=store, access=access, connectors=connectors, hub=hub, llm=llm)


async def _purge_loop(state: State) -> None:
    while True:
        cutoff = time.time() - state.settings.query_log_days * 86400
        removed = await asyncio.to_thread(state.store.purge_queries, cutoff)
        if removed:
            logger.info("query log: removed %d entries older than %d days", removed, state.settings.query_log_days)
        await asyncio.sleep(PURGE_EVERY_S)


def create_app(settings: Settings | None = None, **overrides: Any) -> FastAPI:
    settings = settings or get_settings()
    state = build_state(settings, **overrides)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        purger = asyncio.create_task(_purge_loop(state))
        try:
            yield
        finally:
            purger.cancel()
            for job in state.jobs.values():
                if job.task is not None:
                    job.task.cancel()
            await asyncio.to_thread(state.connectors.close_all)

    app = FastAPI(title="onto-data", version=__version__, lifespan=lifespan)
    app.state.onto_data = state
    install_error_handlers(app)
    app.include_router(connector_routes.router)
    app.include_router(mapping_routes.router)
    app.include_router(gateway_routes.router)
    return app
