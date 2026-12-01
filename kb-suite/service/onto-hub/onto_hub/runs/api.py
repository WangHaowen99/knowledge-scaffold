"""HTTP routes of contract ontology-agent/v1.

Sessions (§3), runs (§4), run events (§5), cards (§6), evidence (§6.4), agents and shared settings (§7).
``install`` builds the services and mounts ``router``.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from onto_kit.caller import Caller
from onto_kit.sse import resume_point, stream

from ..cards.store import CardStore
from ..clients.consumer import ConsumerClient
from ..clients.kbsearch import KbSearch
from ..clients.modeling import ModelingClient
from ..evidence.store import EvidenceStore
from .agents import AgentInfo
from .context import Services
from .datasvc import DataService
from .db import Db
from .llm import StructuredModel
from .manager import Runs
from .ports import RegistryPort
from .settings import RunsSettings

router = APIRouter(prefix="/v1")

ID_MAX = 200
TEXT_MAX = 20000
INSTRUCTIONS_MAX = 8000
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class Folder(BaseModel):
    path: str = Field(max_length=1000)
    name: str | None = Field(None, max_length=200)
    documents: int | None = None


class KbRef(BaseModel):
    kb_id: str = Field(max_length=ID_MAX)
    name: str = Field("", max_length=200)
    folder: Folder | None = None


class PackageRef(BaseModel):
    id: str = Field(max_length=ID_MAX)
    name: str = Field("", max_length=200)
    version: str | None = Field(None, max_length=40)
    mode: Literal["base", "locked"] = "locked"


class ConnectorRef(BaseModel):
    id: str = Field(max_length=ID_MAX)
    name: str = Field("", max_length=200)


class ContextBody(BaseModel):
    agent: Literal["modeling", "consumer"] | None = None
    kbs: list[KbRef] = Field(default_factory=list, max_length=20)
    package: PackageRef | None = None
    connectors: list[ConnectorRef] = Field(default_factory=list, max_length=20)


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=TEXT_MAX)
    message_id: str = Field(min_length=1, max_length=ID_MAX)


class RunBody(BaseModel):
    session_id: str = Field(min_length=1, max_length=ID_MAX)
    agent: Literal["modeling", "consumer"]
    message: Message
    turn: int = Field(1, ge=1)
    instructions: str | None = Field(None, max_length=INSTRUCTIONS_MAX)


class SteerBody(BaseModel):
    text: str = Field(min_length=1, max_length=TEXT_MAX)


class ActionBody(BaseModel):
    args: dict[str, Any] | None = None


class AgentPatch(BaseModel):
    enabled: bool


class ModelName(BaseModel):
    name: str = Field(max_length=200)


class SandboxSwitch(BaseModel):
    enabled: bool


class SharedPatch(BaseModel):
    model: ModelName | None = None
    sandbox: SandboxSwitch | None = None


def _runs(request: Request) -> Runs:
    return request.app.state.onto_runs


def _agents(request: Request) -> AgentInfo:
    return request.app.state.onto_agents


async def caller(request: Request) -> Caller:
    settings: RunsSettings = request.app.state.onto_runs_settings
    return await settings.access.from_request(request)


def _sse(log, after: int | None, last_event_id: str | None) -> StreamingResponse:
    return StreamingResponse(stream(log, resume_point(after, last_event_id)), media_type="text/event-stream",
                             headers=SSE_HEADERS)


# ---- §3 session context ----------------------------------------------------------------------


@router.get("/sessions/{session_id}/context")
async def get_context(session_id: str, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _runs(request).get_context(who, session_id)


@router.put("/sessions/{session_id}/context")
async def put_context(session_id: str, body: ContextBody, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _runs(request).put_context(who, session_id, body.model_dump())


# ---- §4 runs, §5 events ------------------------------------------------------------------------


@router.post("/runs", status_code=201)
async def create_run(body: RunBody, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _runs(request).create(who, body.model_dump())


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request, who: Caller = Depends(caller)) -> dict:
    return _runs(request).get(who, run_id)


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, request: Request, after: int | None = Query(None, ge=0),
                     last_event_id: str | None = Header(None, alias="Last-Event-ID"),
                     who: Caller = Depends(caller)) -> StreamingResponse:
    return _sse(_runs(request).events(who, run_id), after, last_event_id)


@router.post("/runs/{run_id}/steer")
async def steer(run_id: str, body: SteerBody, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _runs(request).steer(who, run_id, body.text)


@router.post("/runs/{run_id}/cancel")
async def cancel(run_id: str, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _runs(request).cancel(who, run_id)


# ---- §6 cards, §6.4 evidence ---------------------------------------------------------------------


@router.get("/cards/{card_id}")
async def get_card(card_id: str, request: Request, who: Caller = Depends(caller)) -> dict:
    return _runs(request).card(who, card_id)


@router.get("/runs/{run_id}/cards/events")
async def card_events(run_id: str, request: Request, after: int | None = Query(None, ge=0),
                      last_event_id: str | None = Header(None, alias="Last-Event-ID"),
                      who: Caller = Depends(caller)) -> StreamingResponse:
    return _sse(_runs(request).card_feed(who, run_id), after, last_event_id)


@router.post("/cards/{card_id}/actions/{action_id}")
async def card_action(card_id: str, action_id: str, request: Request, body: ActionBody | None = None,
                      who: Caller = Depends(caller)) -> dict:
    return await _runs(request).act(who, card_id, action_id, (body.args if body else None) or {})


@router.get("/evidence/{evidence_id}")
async def get_evidence(evidence_id: str, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _runs(request).evidence(who, evidence_id)


# ---- §7 agents and shared settings -----------------------------------------------------------------


@router.get("/agents")
async def list_agents(request: Request, who: Caller = Depends(caller)) -> list[dict]:
    return await _agents(request).list(who)


@router.put("/agents/{agent_id}")
async def put_agent(agent_id: str, body: AgentPatch, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _agents(request).set_enabled(who, agent_id, body.enabled)


@router.get("/shared-settings")
async def get_shared(request: Request, who: Caller = Depends(caller)) -> dict:
    return await _agents(request).shared(who, _runs(request).identity(who))


@router.put("/shared-settings")
async def put_shared(body: SharedPatch, request: Request, who: Caller = Depends(caller)) -> dict:
    return await _agents(request).put_shared(who, _runs(request).identity(who), body.model_dump(exclude_none=True))


def build_services(*, registry: RegistryPort, settings: RunsSettings) -> Services:
    transport = settings.transport
    db = Db(settings.data_dir)
    kb = KbSearch(settings.kbgw_url, settings.kbgw_key, transport=transport)
    return Services(
        registry=registry, settings=settings, db=db, cards=CardStore(db),
        evidence=EvidenceStore(db, kb, settings.document_link),
        modeling=ModelingClient(settings.modeling_url, settings.modeling_key, transport=transport),
        consumer=ConsumerClient(settings.consumer_url, settings.consumer_key, transport=transport),
        data=DataService(settings.data_url, settings.data_key, transport=transport), kb=kb,
        model=StructuredModel(settings.llm_base_url, settings.llm_model, settings.llm_api_key,
                              timeout_s=settings.llm_timeout_s, transport=transport),
    )


def install(app: FastAPI, *, registry: RegistryPort, settings: RunsSettings) -> None:
    """Mount the routes. The app must already have onto-kit's error handlers (``install_error_handlers``)."""
    if not isinstance(settings, RunsSettings):
        raise TypeError("settings must be RunsSettings")
    services = build_services(registry=registry, settings=settings)
    app.state.onto_runs_settings = settings
    app.state.onto_runs = Runs(services)
    app.state.onto_agents = AgentInfo(services)
    app.include_router(router)
