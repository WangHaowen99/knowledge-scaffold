from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from ..deps import journal, pdp, require
from ..engine import EngineError
from ..schemas import Actor, Identifier, Input, ResourceRef, ResourceType, Subject, verified_tenant

access_caller = require("access")
router = APIRouter(prefix="/access/v1", tags=["access"], dependencies=[Depends(access_caller)])
personal = APIRouter(prefix="/access/v1", tags=["access"])
ContextText = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$")]


class Action(Input):
    name: str


class Context(Input):
    request_id: ContextText | None = None
    operation: ContextText | None = None
    mode: ContextText | None = None
    client: ContextText | None = None
    # swarm-trust/v1: the trace id and the participant acting for the user (delegation token ``act.sub``)
    trace: ContextText | None = None
    participant: ContextText | None = None
    group_id: Identifier | None = None
    tenant_id: Identifier | None = None


class EvaluationDefaults(Input):
    subject: Subject | None = None
    action: Action | None = None
    resource: ResourceRef | None = None
    actor: Actor | None = None


class Evaluation(EvaluationDefaults):
    subject: Subject
    action: Action
    resource: ResourceRef
    context: Context | None = None


class BatchEvaluation(EvaluationDefaults):
    evaluations: Annotated[list[EvaluationDefaults], Field(max_length=1000)]
    context: Context | None = None


class SearchResource(Input):
    type: Literal["kb"]


class Search(Input):
    subject: Subject
    action: Action
    resource: SearchResource
    actor: Actor | None = None
    context: Context | None = None


class UnauthenticatedResource(Input):
    type: ResourceType
    id: Identifier | None = None


class Unauthenticated(Input):
    action: Action
    resource: UnauthenticatedResource | None = None
    context: Context | None = None


class Recorded(Input):
    recorded: bool = True


class Decision(Input):
    decision: bool


class Decisions(Input):
    evaluations: list[Decision]


class Results(Input):
    results: list[ResourceRef]


async def check_context(request, body, caller, log):
    ctx = body.context
    if request.app.state.enterprise:
        if not ctx or not verified_tenant(ctx.tenant_id, ctx.group_id):
            await log.unresolved(caller.name, "access.invalid_context")
            raise HTTPException(403, "matching group and tenant required")
    elif ctx and (ctx.tenant_id or ctx.group_id):
        raise HTTPException(403, "enterprise authorization is not configured")


@asynccontextmanager
async def decision_audit(request, caller, log, endpoint, items):
    try:
        yield
    except EngineError:
        if request.app.state.enterprise:
            await log.engine_failure(caller.name, endpoint, items)
        raise


@router.post("/evaluation", response_model=Decision)
async def evaluate(
    request: Request, body: Evaluation, policy=Depends(pdp), caller=Depends(access_caller), log=Depends(journal)
):
    await check_context(request, body, caller, log)
    async with decision_audit(request, caller, log, "evaluation", [body]):
        (result,) = await policy.evaluate([body])
    await log.record(caller, "evaluation", [body], [result])
    return Decision(decision=result)


@router.post("/evaluations", response_model=Decisions)
async def evaluate_many(
    request: Request, body: BatchEvaluation, policy=Depends(pdp), caller=Depends(access_caller), log=Depends(journal)
):
    await check_context(request, body, caller, log)
    defaults = body.model_dump(exclude={"evaluations"})
    items = []
    for index, entry in enumerate(body.evaluations):
        values = defaults | entry.model_dump(exclude_unset=True)
        if any(values[field] is None for field in ("subject", "action", "resource")):
            raise HTTPException(
                422, {"message": "subject, action and resource are required for each evaluation", "index": index}
            )
        items.append(Evaluation.model_validate(values))
    async with decision_audit(request, caller, log, "evaluations", items):
        results = await policy.evaluate(items, batch=True)
    await log.record(caller, "evaluations", items, results)
    return Decisions(evaluations=[Decision(decision=result) for result in results])


@router.post("/search/resource", response_model=Results)
async def search(
    request: Request, body: Search, policy=Depends(pdp), caller=Depends(access_caller), log=Depends(journal)
):
    await check_context(request, body, caller, log)
    async with decision_audit(request, caller, log, "search", [body]):
        identifiers = await policy.search(body)
    await log.record(caller, "search", [body], result_ids=identifiers)
    return Results(results=[ResourceRef(type="kb", id=identifier) for identifier in identifiers])


@personal.post("/unauthenticated", response_model=Recorded)
async def unauthenticated(body: Unauthenticated, caller=Depends(access_caller), log=Depends(journal)):
    await log.record_unauthenticated(caller, body)
    return Recorded()
