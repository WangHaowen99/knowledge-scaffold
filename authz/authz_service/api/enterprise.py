import secrets

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import manuals
from ..deps import require
from ..membership import MembershipUnavailable
from ..enterprise_schemas import (
    CreatableSpaces,
    DocumentAccess,
    DocumentChange,
    DocumentCheck,
    DocumentSync,
    Event,
    GrantChange,
    GroupChange,
    LibraryRef,
    Management,
    MemberChange,
    Registration,
    ScopeChange,
    Session,
    SpaceChange,
    SpaceQuery,
)
from ..management import FullOverview
from .access import Recorded

router = APIRouter(prefix="/enterprise/v1", tags=["enterprise"])
gateway = require("access")
manager = require("admin")


@router.post("/directory/refresh", status_code=202, include_in_schema=False)
async def refresh_directory(request: Request) -> Recorded:
    """Accept a wake-up signal only. All member data comes from Identity."""
    sync = request.app.state.directory
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not secrets.compare_digest(
        headers[0].encode(), f"Bearer {sync.membership.key}".encode()
    ):
        raise HTTPException(403, "directory service required")
    sync.requested.set()
    return Recorded()


class SessionResult(Recorded):
    manual_id: manuals.DaId | None = None


@router.post("/session", response_model_exclude_none=True)
async def session(request: Request, body: Session, caller=Depends(gateway)) -> SessionResult:
    return SessionResult(manual_id=await request.app.state.service.session(caller, body))


def manual_service(request):
    service = request.app.state.service
    if "dap" not in service.enabled_backends or not getattr(request.app.state, "manual_enabled", False):
        raise HTTPException(403, "system manual disabled")
    return service


@router.post("/manual/inventory", include_in_schema=False)
async def manual_inventory(request: Request, body: manuals.Inventory, caller=Depends(gateway)):
    service = manual_service(request)
    if body.refresh:
        try:
            groups = await service.membership.organizations()
        except MembershipUnavailable:
            raise HTTPException(503, "organization directory unavailable") from None
        await manuals.add_organizations(service, groups)
    async with service.store.read(decision=True) as (conn, _):
        return await manuals.inventory(conn, body.digest)


@router.post("/manual/publish", include_in_schema=False)
async def publish_manual(request: Request, body: manuals.Publication, caller=Depends(gateway)) -> Recorded:
    await manuals.publish(manual_service(request).store, body)
    return Recorded()


@router.post("/spaces", response_model_exclude_unset=True)
async def spaces(request: Request, body: SpaceQuery, caller=Depends(gateway)) -> CreatableSpaces:
    return await request.app.state.service.spaces(caller, body)


@router.post("/documents/sync")
async def sync_documents(request: Request, body: DocumentSync, caller=Depends(gateway)) -> Recorded:
    await request.app.state.service.sync_documents(caller, body)
    return Recorded()


@router.post("/documents/check")
async def check_documents(request: Request, body: DocumentCheck, caller=Depends(gateway)) -> DocumentAccess:
    return await request.app.state.service.check_documents(caller, body)


@router.post("/kbs")
async def register(request: Request, body: Registration, caller=Depends(gateway)) -> Recorded:
    await request.app.state.service.register(caller, body)
    return Recorded()


@router.post("/kbs/remove")
async def remove(request: Request, body: LibraryRef, caller=Depends(gateway)) -> Recorded:
    await request.app.state.service.remove(caller, body)
    return Recorded()


@router.post("/events")
async def event(request: Request, body: Event, caller=Depends(gateway)) -> Recorded:
    await request.app.state.service.event(caller, body)
    return Recorded()


@router.post("/management/overview")
async def overview(request: Request, body: Management, caller=Depends(manager)) -> FullOverview:
    return await request.app.state.service.overview(caller, body)


@router.post("/management/scope")
async def scope(request: Request, body: ScopeChange, caller=Depends(manager)) -> Recorded:
    await request.app.state.service.scope(caller, body)
    return Recorded()


@router.post("/management/grant")
async def grant(request: Request, body: GrantChange, caller=Depends(manager)) -> Recorded:
    await request.app.state.service.grant(caller, body)
    return Recorded()


@router.post("/management/space")
async def space(request: Request, body: SpaceChange, caller=Depends(manager)) -> Recorded:
    await request.app.state.service.space(caller, body)
    return Recorded()


@router.post("/management/group")
async def group(request: Request, body: GroupChange, caller=Depends(manager)) -> Recorded:
    await request.app.state.service.group(caller, body)
    return Recorded()


@router.post("/management/document")
async def document(request: Request, body: DocumentChange, caller=Depends(manager)) -> Recorded:
    await request.app.state.service.document(caller, body)
    return Recorded()


@router.post("/management/member")
async def member(request: Request, body: MemberChange, caller=Depends(manager)) -> Recorded:
    await request.app.state.service.member(caller, body)
    return Recorded()
