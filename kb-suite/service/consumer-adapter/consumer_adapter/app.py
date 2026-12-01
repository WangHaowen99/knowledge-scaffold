"""The FastAPI application: wiring of settings, store, engine client, identity, relay and runs."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Mapping

import httpx
from fastapi import FastAPI

from onto_kit.caller import Access
from onto_kit.delegation import Verifier
from onto_kit.errors import install_error_handlers
from onto_kit.keys import KeyRing, parse_keys

from . import __version__
from .api import build_router
from .config import Settings
from .engine import EngineClient
from .identity import EngineAuth
from .packages import Workspaces
from .relay import Relay, RelayLog
from .runs import Runs
from .store import Store

CAPABILITIES = ("read", "write", "manage")
logger = logging.getLogger(__name__)


@dataclass
class AppState:
    settings: Settings
    store: Store
    engine: EngineClient
    auth: EngineAuth
    workspaces: Workspaces
    relay_log: RelayLog
    runs: Runs
    access: Access


def build_access(settings: Settings, env: Mapping[str, str] | None = None,
                 verifier: Verifier | None = None) -> Access:
    keys = parse_keys(settings.keys_spec, CAPABILITIES, env)
    if not keys:
        raise ValueError("CONSUMER_ADAPTER_KEYS is required, e.g. hub=CONSUMER_ADAPTER_HUB_KEY:read,write,manage")
    if verifier is None and settings.trust_mode != "off":
        if not settings.jwks_url:
            raise ValueError("CONSUMER_ADAPTER_JWKS_URL is required when the trust mode is not off")
        verifier = Verifier(settings.jwks_url, settings.trust_issuer, settings.trust_audience)
    required = frozenset(key.name for key in keys) if settings.trust_mode == "required" else frozenset()
    return Access(keys=KeyRing(keys), mode=settings.trust_mode, verifier=verifier, required_keys=required,
                  tenant=settings.tenant)


def build_state(settings: Settings, *, access: Access | None = None,
                transport: httpx.AsyncBaseTransport | None = None) -> AppState:
    """``transport`` replaces the network for every outgoing call (tests)."""
    store = Store(Path(settings.data_dir) / "consumer-adapter.db")
    engine = EngineClient(settings.engine_url, transport=transport)
    auth = EngineAuth(settings, engine, transport=transport)
    workspaces = Workspaces(settings, store, engine, auth, transport=transport)
    relay_log = RelayLog()
    runs = Runs(settings, store, engine, auth, workspaces, relay_log)
    return AppState(settings, store, engine, auth, workspaces, relay_log, runs, access or build_access(settings))


def create_app(settings: Settings | None = None, *, state: AppState | None = None,
               transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    if state is None:
        state = build_state(settings or Settings.from_env(), transport=transport)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await state.runs.shutdown()
        await state.engine.aclose()
        state.store.close()

    app = FastAPI(title="consumer-adapter", version=__version__, lifespan=lifespan)
    app.state.adapter = state
    install_error_handlers(app)
    app.include_router(build_router(state))
    relay = Relay(state.settings, state.store, state.relay_log, transport=transport)
    app.include_router(relay.router())
    return app
