from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime

from ..deps import journal, require
from ..schemas import Identifier, Input
from .access import ContextText

admin_caller = require("admin")


async def unbound_admin(caller=Depends(admin_caller)):
    if caller.source is not None:
        raise HTTPException(403, "source-bound callers cannot query logs")


router = APIRouter(prefix="/admin/v1", tags=["admin"], dependencies=[Depends(unbound_admin)])


class PageQuery(Input):
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    cursor: str | None = Query(default=None, max_length=80)
    limit: int = Query(default=100, ge=1, le=500)


class AccessQuery(PageQuery):
    subject: Identifier | None = None
    resource: Identifier | None = None
    action: str | None = Query(default=None, max_length=256, pattern=r"^[^\x00]*$")
    decision: bool | None = None
    endpoint: Literal["evaluation", "evaluations", "search", "unauthenticated"] | None = None
    request_id: ContextText | None = None
    operation: ContextText | None = None
    exclude_operation: ContextText | None = None


class AuditQuery(PageQuery):
    caller: ContextText | None = None
    operation: ContextText | None = None
    object: str | None = Query(default=None, max_length=512, pattern=r"^[^\x00]*$")


class AuditItem(Input):
    id: int
    created_at: AwareDatetime
    caller: str
    operation: str
    object: str


class AccessItem(Input):
    id: int
    created_at: AwareDatetime
    caller: str
    subject_type: str
    subject_id: str
    actor_type: str | None
    actor_id: str | None
    action: str
    endpoint: str
    resource_type: str
    resource_id: str | None
    decision: bool | None
    result_count: int | None
    result_ids: list[str] | None
    request_id: str | None
    operation: str | None
    mode: str | None
    client: str | None


class AuditPage(Input):
    items: list[AuditItem]
    next_cursor: str | None


class AccessPage(Input):
    items: list[AccessItem]
    next_cursor: str | None


@router.get("/access-log", response_model=AccessPage)
async def access_log(query: Annotated[AccessQuery, Query()], log=Depends(journal)):
    return await log.access_page(**query.model_dump())


@router.get("/audit-log", response_model=AuditPage)
async def audit_log(query: Annotated[AuditQuery, Query()], log=Depends(journal)):
    return await log.audit_page(**query.model_dump())
