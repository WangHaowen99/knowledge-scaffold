from fastapi import APIRouter, Depends, Response

from ..deps import require, service
from ..schemas import Delta, GroupInput, Identifier, IdentitySnapshot, PlatformUser, PrincipalInput, Unqualified

router = APIRouter(prefix="/identity/v1", tags=["identity"])
caller_required = require("identity")


@router.put("/sources/{source}/snapshot", response_model=Delta)
async def snapshot(source: str, body: IdentitySnapshot, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.identity(caller, source, body)


@router.get("/Users/{id:path}", response_model=PrincipalInput, response_model_exclude_unset=True)
async def user(id: Identifier, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.get_principal(caller, "user", id)


@router.get("/Groups/{id:path}", response_model=GroupInput)
async def group(id: Identifier, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.get_principal(caller, "group", id)


@router.put("/platform-users/{id:path}", status_code=204)
async def platform_user(id: Unqualified, body: PlatformUser, caller=Depends(caller_required), sync=Depends(service)):
    await sync.platform_users(caller, {id: body})
    return Response(status_code=204)
