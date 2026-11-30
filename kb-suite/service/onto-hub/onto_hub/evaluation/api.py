"""Routes of contract ontology-package/v1 §9 (evaluations and optimization), mounted with ``install``.

Besides the contract's routes (including the RSI task records of §9) there are two read routes over the
stored snapshot, so every package member can see a finished evaluation, not only the user who started it at
the evaluation service: ``GET /v1/evaluations/{eid}`` (summary) and ``GET /v1/evaluations/{eid}/results``.

Who may do what: the service key's capability (narrowed by the delegation's scopes) and the caller's role on
the package — ``asker`` reads, ``builder`` also starts evaluations and optimizations.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Body, FastAPI, Query, Request
from onto_kit.caller import Caller
from onto_kit.errors import ApiError
from onto_kit.exchange import TokenExchanger
from pydantic import BaseModel, ConfigDict, Field

from .client import EvalServiceClient
from .config import EvalConfig
from .credentials import Credentials
from .ports import EvaluationRegistry, EvaluationWorkspaces, PackageRefs
from .service import Evaluations
from .store import EvalStore
from .workspaces import ConsumerWorkspaces

READ, WRITE, MANAGE = "read", "write", "manage"
ROLE_CAPABILITIES = {"asker": {READ}, "builder": {READ, WRITE}, "owner": {READ, WRITE, MANAGE}}
CATEGORIES = ("knowledge", "usage", "data")
DEFAULT_LIMIT, MAX_LIMIT = 50, 200

router = APIRouter(prefix="/v1", tags=["evaluations"])


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    set_id: str | None = Field(default=None, max_length=64)


class RsiTaskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")


class OptimizeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=64)
    evaluation_id: str = Field(min_length=1, max_length=64)


def _service(request: Request) -> Evaluations:
    return request.app.state.evaluations


async def _caller(request: Request) -> Caller:
    """The caller of this request, resolved once per request (the same scope key as the registry routes)."""
    found = request.scope.get("ontohub.caller")
    if found is None:
        found = await request.app.state.access.from_request(request)
        request.scope["ontohub.caller"] = found
    return found


async def _authorize(request: Request, package_id: str, capability: str) -> Caller:
    caller = await _caller(request)
    caller.require(capability)
    role = await _service(request).registry.role_of(caller, package_id)
    if role is None:
        raise ApiError("not_found", "本体包不存在")
    if capability not in ROLE_CAPABILITIES.get(role, set()):
        raise ApiError("forbidden", "你在这个包上没有这个权限")
    return caller


def _page(items: list[Any], limit: int, offset: int) -> dict[str, Any]:
    return {"items": items[offset:offset + limit], "total": len(items)}


async def _version(request: Request, package_id: str, version: str) -> None:
    if await _service(request).registry.get_version(package_id, version) is None:
        raise ApiError("not_found", "版本不存在")


@router.get("/packages/{package_id}/versions/{version}/evaluations")
async def list_evaluations(request: Request, package_id: str, version: str,
                           limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                           offset: int = Query(0, ge=0)) -> dict[str, Any]:
    caller = await _authorize(request, package_id, READ)
    await _version(request, package_id, version)
    service = _service(request)
    service.resume_for(caller)
    return _page(service.listing(package_id, version), limit, offset)


@router.post("/packages/{package_id}/versions/{version}/evaluations", status_code=202)
async def start_evaluation(request: Request, package_id: str, version: str,
                           body: StartBody | None = Body(default=None)) -> dict[str, Any]:
    caller = await _authorize(request, package_id, WRITE)
    set_id = body.set_id if body else None
    return await _service(request).start(package_id, version, set_id=set_id, caller=caller)


async def _readable(request: Request, evaluation_id: str) -> dict[str, Any]:
    row = _service(request).evaluation(evaluation_id)
    await _authorize(request, row["package_id"], READ)
    return row


@router.get("/evaluations/{evaluation_id}")
async def get_evaluation(request: Request, evaluation_id: str) -> dict[str, Any]:
    return _service(request).detail(await _readable(request, evaluation_id))


@router.get("/evaluations/{evaluation_id}/failures")
async def get_failures(request: Request, evaluation_id: str, category: str | None = Query(None),
                       limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                       offset: int = Query(0, ge=0)) -> dict[str, Any]:
    if category is not None and category not in CATEGORIES:
        raise ApiError("bad_request", f"category 只能取 {'、'.join(CATEGORIES)}")
    row = await _readable(request, evaluation_id)
    return _page(_service(request).failures(row, category), limit, offset)


@router.get("/evaluations/{evaluation_id}/results")
async def get_results(request: Request, evaluation_id: str, limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                      offset: int = Query(0, ge=0)) -> dict[str, Any]:
    row = await _readable(request, evaluation_id)
    return _page(row.get("results") or [], limit, offset)


@router.post("/packages/{package_id}/optimizations")
async def optimize(request: Request, package_id: str, body: OptimizeBody) -> dict[str, Any]:
    caller = await _authorize(request, package_id, WRITE)
    return await _service(request).optimize(package_id, body.version, body.evaluation_id, caller)


@router.get("/packages/{package_id}/optimizations")
async def list_optimizations(request: Request, package_id: str, version: str | None = Query(None, max_length=64),
                             limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                             offset: int = Query(0, ge=0)) -> dict[str, Any]:
    await _authorize(request, package_id, READ)
    return _page(_service(request).optimizations(package_id, version), limit, offset)


@router.post("/packages/{package_id}/optimizations/{optimization_id}/rsi-task")
async def record_rsi_task(request: Request, package_id: str, optimization_id: str, body: RsiTaskBody) -> dict:
    await _authorize(request, package_id, WRITE)
    return _service(request).record_rsi_task(package_id, optimization_id, body.task_id)


def install(app: FastAPI, *, registry: EvaluationRegistry, settings: Any, packages: PackageRefs | None = None,
            config: EvalConfig | None = None, workspaces: EvaluationWorkspaces | None = None,
            transport: httpx.AsyncBaseTransport | None = None, clock: Callable[[], float] = time.time,
            sleep=asyncio.sleep) -> None:
    """Mount the routes and put ``Evaluations`` on ``app.state.evaluations``.

    ``settings`` is onto-hub's settings object (``state_dir``, ``swarm_token_url``, ``data_gateway_url``,
    ``data_gateway_token_env``, ``consumer_url``, ``consumer_key``). ``packages`` is the Hub-compatible API's
    ``Releases`` (what the evaluation service fetches for a version); without it evaluations answer 503. The
    other arguments are for tests. The delegation verifier is ``app.state.access.verifier``, read when needed.
    Call ``await app.state.evaluations.aclose()`` when the app shuts down."""
    config = config or EvalConfig.from_env(settings=settings)
    client = None
    if config.service_url:
        client = EvalServiceClient(config.service_url, timeout_s=config.timeout_s,
                                   prepare_timeout_s=config.prepare_timeout_s, transport=transport)
    exchanger = TokenExchanger(token_url=config.auth_token_url, client_id=config.auth_client_id,
                               client_secret=config.auth_client_secret, audience=config.auth_audience,
                               clock=clock, transport=transport)
    credentials = Credentials(swarm_token_url=config.swarm_token_url, swarm_audience=config.swarm_audience,
                              swarm_scope=config.swarm_scope, exchanger=exchanger,
                              verifier=lambda: getattr(getattr(app.state, "access", None), "verifier", None),
                              clock=clock, transport=transport)
    if workspaces is None:
        workspaces = ConsumerWorkspaces(config.consumer_url, config.consumer_key, timeout_s=config.timeout_s,
                                        transport=transport)
    app.state.evaluations = Evaluations(registry=registry, store=EvalStore(config.state_dir), config=config,
                                        client=client, credentials=credentials, workspaces=workspaces,
                                        packages=packages, clock=clock, sleep=sleep)
    app.include_router(router)
