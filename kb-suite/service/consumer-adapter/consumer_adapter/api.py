"""HTTP API: contract consumer-agent/v1 (``/v1/*``)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from onto_kit import sse
from onto_kit.caller import Access, Caller

from . import __version__
from .normalize import MAX_INSTRUCTIONS_CHARS
from .packages import Workspaces, user_key
from .runs import Runs
from .runtime import runtime_view, set_model

CAPABILITIES_FEATURES = ["interaction", "evidence.lookup", "tool_outputs", "data_gateway"]


class DataGateway(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    profile: str = Field(default="", max_length=300)
    token_env: str = Field(default="", max_length=128)


class PackagePut(BaseModel):
    zip_url: str = Field(min_length=1, max_length=4000)
    digest: str = Field(min_length=1, max_length=100)
    data_gateway: DataGateway


class SessionCreate(BaseModel):
    # both empty: a session without a package
    package_id: str = Field(default="", max_length=200)
    version: str = Field(default="", max_length=100)
    title: str = Field(default="", max_length=500)


class EvaluationWorkspaceCreate(BaseModel):
    package_id: str = Field(min_length=1, max_length=200)


class ContextItem(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    text: str = Field(default="", max_length=20000)
    source: Any = None


class RunCreate(BaseModel):
    question: str = Field(min_length=1, max_length=20000)
    context: list[ContextItem] = Field(default_factory=list, max_length=50)
    instructions: str = Field(default="", max_length=MAX_INSTRUCTIONS_CHARS)


class InteractionAnswer(BaseModel):
    option_id: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=20000)


class ModelPut(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    base_url_env: str | None = Field(default=None, max_length=128)


def build_router(app_state: Any) -> APIRouter:
    router = APIRouter(prefix="/v1")

    async def caller_for(request: Request, capability: str) -> Caller:
        access: Access = app_state.access
        caller = await access.from_request(request)
        caller.require(capability)
        return caller

    def workspaces() -> Workspaces:
        return app_state.workspaces

    def runs() -> Runs:
        return app_state.runs

    @router.get("/health")
    async def health() -> dict:
        engine = await app_state.engine.health()
        return {"ok": engine["reachable"], "engine": engine}

    @router.get("/capabilities")
    async def capabilities(request: Request) -> dict:
        await caller_for(request, "read")
        return {"contract": "consumer-agent/v1",
                "provider": {"type": "agent-solution-consumer", "version": __version__, "label": "消费"},
                "features": CAPABILITIES_FEATURES,
                "limits": {"max_package_mb": app_state.settings.max_package_mb}}

    @router.put("/packages/{package_id}/versions/{version}")
    async def put_package(package_id: str, version: str, body: PackagePut, request: Request) -> dict:
        caller = await caller_for(request, "write")
        return await workspaces().put_version(caller, package_id, version, body.model_dump())

    @router.post("/sessions", status_code=201)
    async def create_session(body: SessionCreate, request: Request,
                             idempotency_key: str = Header(default="", alias="Idempotency-Key")) -> dict:
        caller = await caller_for(request, "write")
        scope = "session:" + ":".join(user_key(caller))
        remembered = app_state.store.remembered(scope, idempotency_key)
        if remembered is not None:
            return remembered
        reply = await workspaces().create_session(caller, body.package_id, body.version, body.title)
        app_state.store.remember(scope, idempotency_key, reply)
        return reply

    @router.delete("/sessions/{session_id}")
    async def delete_session(session_id: str, request: Request) -> dict:
        caller = await caller_for(request, "write")
        await workspaces().delete_session(caller, session_id)
        return {"deleted": True}

    @router.post("/evaluation-workspaces")
    async def evaluation_workspace(body: EvaluationWorkspaceCreate, request: Request) -> dict:
        caller = await caller_for(request, "write")
        return {"workspace_id": await workspaces().evaluation_workspace(caller, body.package_id)}

    @router.post("/sessions/{session_id}/runs", status_code=201)
    async def create_run(session_id: str, body: RunCreate, request: Request,
                         idempotency_key: str = Header(default="", alias="Idempotency-Key")) -> dict:
        caller = await caller_for(request, "write")
        context = [item.model_dump() for item in body.context]
        return await runs().start(caller, session_id, body.question, context, idempotency_key,
                                  instructions=body.instructions)

    @router.get("/runs/{run_id}/events")
    async def run_events(run_id: str, request: Request, after: int | None = Query(default=None, ge=0)):
        caller = await caller_for(request, "read")
        run = runs().get(caller, run_id)
        start = sse.resume_point(after, request.headers.get("last-event-id"))
        return StreamingResponse(sse.stream(run.log, start), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @router.post("/runs/{run_id}/cancel")
    async def cancel_run(run_id: str, request: Request) -> dict:
        caller = await caller_for(request, "write")
        return await runs().cancel(caller, run_id)

    @router.post("/runs/{run_id}/interactions/{interaction_id}")
    async def answer(run_id: str, interaction_id: str, body: InteractionAnswer, request: Request) -> dict:
        caller = await caller_for(request, "write")
        return await runs().answer(caller, run_id, interaction_id, body.model_dump())

    @router.get("/runs/{run_id}/tool-outputs/{call_id}")
    async def tool_output(run_id: str, call_id: str, request: Request) -> PlainTextResponse:
        caller = await caller_for(request, "read")
        text = await runs().tool_output(caller, run_id, call_id)
        return PlainTextResponse(text, headers={"Cache-Control": "no-store"})

    @router.get("/evidence/{evidence_id}")
    async def evidence(evidence_id: str, request: Request) -> dict:
        caller = await caller_for(request, "read")
        return await runs().evidence(caller, evidence_id)

    @router.get("/runtime")
    async def runtime(request: Request) -> dict:
        caller = await caller_for(request, "read")
        return await runtime_view(app_state.settings, app_state.engine, app_state.auth, caller)

    @router.put("/runtime/model")
    async def runtime_model(body: ModelPut, request: Request) -> JSONResponse:
        await caller_for(request, "manage")
        view = await set_model(app_state.settings, app_state.engine, app_state.auth, body.name, body.base_url_env)
        return JSONResponse(view)

    return router
