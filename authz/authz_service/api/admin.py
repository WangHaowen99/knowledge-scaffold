import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..connector import ConnectorError
from ..deps import require, service
from ..schemas import (
    AgentOutput,
    AgentPatch,
    Delta,
    GrantOutput,
    GrantSnapshot,
    Identifier,
    LinkInput,
    LinkOutput,
    ModelOutput,
    RoleInput,
    RoleOutput,
    SingleGrant,
    Unqualified,
)

router = APIRouter(prefix="/admin/v1", tags=["admin"])
caller_required = require("admin")
EXPIRY_RESPONSE = {422: {"description": "只有 agent 主体支持 expires_at"}}
EXPIRY_SNAPSHOT_RESPONSE = {
    422: {
        "description": "只有 agent 主体支持 expires_at。任一条不合格时整批拒绝，不写入任何内容。",
        "content": {
            "application/json": {
                "example": {
                    "detail": {
                        "message": "只有 agent 主体支持 expires_at",
                        "external_keys": ["grant_demo"],
                    }
                }
            }
        },
    }
}


@router.get("/roles", response_model=list[RoleOutput])
async def roles(caller=Depends(caller_required), sync=Depends(service)):
    return await sync.list_roles(caller)


@router.put("/roles/{id}", response_model=RoleOutput)
async def put_role(id: Unqualified, body: RoleInput, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.put_role(caller, id, body)


@router.post("/grants", status_code=201, response_model=GrantOutput, responses=EXPIRY_RESPONSE)
async def add_grant(body: SingleGrant, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.add_grant(caller, body)


@router.delete("/grants/{id}", status_code=204)
async def delete_grant(id: Unqualified, caller=Depends(caller_required), sync=Depends(service)):
    await sync.delete_grant(caller, id)
    return Response(status_code=204)


@router.get("/grants", response_model=list[GrantOutput])
async def grants(
    source: str | None = None,
    subject: str | None = None,
    resource: str | None = None,
    caller=Depends(caller_required),
    sync=Depends(service),
):
    return await sync.list_grants(caller, source, subject, resource)


@router.put("/sources/{source}/grants", response_model=Delta, responses=EXPIRY_SNAPSHOT_RESPONSE)
async def grant_snapshot(source: str, body: GrantSnapshot, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.grant_snapshot(caller, source, body.grants)


@router.patch("/agents/{id:path}", response_model=AgentOutput)
async def patch_agent(id: Identifier, body: AgentPatch, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.patch_agent(caller, id, body.enabled)


@router.get("/links", response_model=list[LinkOutput])
async def links(caller=Depends(caller_required), sync=Depends(service)):
    return await sync.links(caller)


@router.post("/links", status_code=201, response_model=LinkOutput)
async def add_link(body: LinkInput, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.add_link(caller, body)


@router.delete("/links/{id}", status_code=204)
async def delete_link(id: Unqualified, caller=Depends(caller_required), sync=Depends(service)):
    await sync.delete_link(caller, id)
    return Response(status_code=204)


@router.get("/model", response_model=ModelOutput, dependencies=[Depends(caller_required)])
async def model(sync=Depends(service)):
    async with sync.store.read() as (_, state):
        return {key: state[key] for key in ("store_id", "model_id", "model_hash")}


@router.post("/sync/platform-users", response_model=Delta, dependencies=[Depends(caller_required)])
async def sync_platform_users(request: Request):
    trigger = getattr(request.app.state, "platform_sync", None)
    if trigger is None:
        raise HTTPException(503, "platform account connector is not configured")
    try:
        return await trigger()
    except (httpx.HTTPError, ConnectorError) as exc:
        raise HTTPException(502, f"platform account synchronization failed: {exc}") from None
