from fastapi import APIRouter, Depends

from ..deps import require, service
from ..schemas import Delta, Resources, Unregister

router = APIRouter(prefix="/resources/v1", tags=["resources"])
caller_required = require("resources")


@router.post("/register", response_model=Delta)
async def register(body: Resources, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.resources(caller, body.resources, "register")


@router.post("/unregister", response_model=Delta)
async def unregister(body: Unregister, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.resources(caller, body.resources, "unregister")


@router.put("/sources/{source}/snapshot", response_model=Delta)
async def snapshot(source: str, body: Resources, caller=Depends(caller_required), sync=Depends(service)):
    return await sync.resources(caller, body.resources, "snapshot", source)
