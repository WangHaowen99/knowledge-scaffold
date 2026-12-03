from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from ..deps import journal, pdp, require
from ..schemas import Actor, Identifier, Input, ResourceRef, ResourceType, Subject

access_caller = require("access")
router = APIRouter(prefix="/access/v1", tags=["access"], dependencies=[Depends(access_caller)])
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


@router.post("/evaluation", response_model=Decision)
async def evaluate(body: Evaluation, policy=Depends(pdp), caller=Depends(access_caller), log=Depends(journal)):
    (result,) = await policy.evaluate([body])
    await log.record(caller, "evaluation", [body], [result])
    return Decision(decision=result)


@router.post("/evaluations", response_model=Decisions)
async def evaluate_many(body: BatchEvaluation, policy=Depends(pdp), caller=Depends(access_caller), log=Depends(journal)):
    defaults = body.model_dump(exclude={"evaluations"})
    items = []
    for index, entry in enumerate(body.evaluations):
        values = defaults | entry.model_dump(exclude_unset=True)
        if any(values[field] is None for field in ("subject", "action", "resource")):
            raise HTTPException(
                422, {"message": "subject, action and resource are required for each evaluation", "index": index}
            )
        items.append(Evaluation.model_validate(values))
    results = await policy.evaluate(items, batch=True)
    await log.record(caller, "evaluations", items, results)
    return Decisions(evaluations=[Decision(decision=result) for result in results])


@router.post("/search/resource", response_model=Results)
async def search(body: Search, policy=Depends(pdp), caller=Depends(access_caller), log=Depends(journal)):
    identifiers = await policy.search(body)
    await log.record(caller, "search", [body], result_ids=identifiers)
    return Results(results=[ResourceRef(type="kb", id=identifier) for identifier in identifiers])


@router.post("/unauthenticated", response_model=Recorded)
async def unauthenticated(body: Unauthenticated, caller=Depends(access_caller), log=Depends(journal)):
    await log.record_unauthenticated(caller, body)
    return Recorded()
