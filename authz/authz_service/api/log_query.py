import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field, ValidationError, field_validator

from ..deps import inspector, journal, require
from ..schemas import Identifier, Input, PrincipalType, ResourceRef, ResourceType, Subject
from .access import ContextText

admin_caller = require("admin")
MAX_DETAIL_BYTES = 8192


async def unbound_admin(caller=Depends(admin_caller)):
    if caller.source is not None:
        raise HTTPException(403, "source-bound callers cannot access this endpoint")
    return caller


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
    trace: ContextText | None = None


class AuditQuery(PageQuery):
    caller: ContextText | None = None
    actor: ContextText | None = None
    actor_only: bool = False
    operation: ContextText | None = None
    object: str | None = Query(default=None, max_length=512, pattern=r"^[^\x00]*$")


class AuditEventInput(Input):
    actor: ContextText
    operation: ContextText
    object: ContextText
    detail: dict[str, Any] | None = None

    @field_validator("detail")
    @classmethod
    def check_detail_size(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None:
            encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(encoded) > MAX_DETAIL_BYTES:
                raise ValueError(f"detail exceeds maximum serialized size of {MAX_DETAIL_BYTES} bytes")
        return value


class AuditItem(Input):
    id: int
    created_at: AwareDatetime
    caller: str
    actor: str | None = None
    operation: str
    object: str
    detail: dict[str, Any] | None = None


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
    trace: str | None = None
    participant: str | None = None


class AuditPage(Input):
    items: list[AuditItem]
    next_cursor: str | None


class AccessPage(Input):
    items: list[AccessItem]
    next_cursor: str | None


class ExplainSubjectInfo(BaseModel):
    type: PrincipalType
    id: str
    display_name: str | None = None


class ExplainResourceInfo(BaseModel):
    type: ResourceType
    id: str


class ExplainStep(BaseModel):
    kind: Literal["subject", "link", "group", "grant", "target"]
    type: str | None = None
    id: str | None = None
    display_name: str | None = None
    method: str | None = None
    grant_id: str | None = None
    role: str | None = None
    role_name: str | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    source: str | None = None
    expires_at: AwareDatetime | None = None
    via: Literal["direct", "space_inherited"] | None = None


class ExplainPath(BaseModel):
    steps: list[ExplainStep]
    permissions: list[str]
    grant_id: str
    role: str
    role_name: str
    via: Literal["direct", "space_inherited"]
    expires_at: AwareDatetime | None = None


class ExplainResponse(BaseModel):
    subject: ExplainSubjectInfo
    resource: ExplainResourceInfo
    action: str | None = None
    allowed: bool | None = None
    paths: list[ExplainPath]
    notes: list[str] = Field(default_factory=list)


class AccessGrantInfo(BaseModel):
    grant_id: str
    subject_type: PrincipalType
    subject_id: str
    role: str
    role_name: str
    resource_type: ResourceType
    resource_id: str
    via: Literal["direct", "space_inherited"]
    source: str
    permissions: list[str]
    expires_at: AwareDatetime | None = None


class AccessPrincipal(BaseModel):
    type: Literal["user", "agent"]
    id: str
    display_name: str | None = None
    source: str
    grants: list[AccessGrantInfo]


class AccessResponse(BaseModel):
    resource: ExplainResourceInfo
    action: str | None = None
    principals: list[AccessPrincipal]
    notes: list[str] = Field(default_factory=list)


def _parse_typed_ref(raw: str, model_cls, field_name: str):
    if ":" not in raw:
        raise HTTPException(422, f"{field_name} must be in '<type>:<id>' format")
    kind, identifier = raw.split(":", 1)
    try:
        return model_cls(type=kind, id=identifier)
    except ValidationError:
        raise HTTPException(422, f"invalid {field_name}: must be '<type>:<id>' with a valid type and id") from None


@router.get("/access-log", response_model=AccessPage)
async def access_log(query: Annotated[AccessQuery, Query()], log=Depends(journal)):
    return await log.access_page(**query.model_dump())


@router.get("/audit-log", response_model=AuditPage)
async def audit_log(query: Annotated[AuditQuery, Query()], log=Depends(journal)):
    return await log.audit_page(**query.model_dump())


@router.post("/audit-events", status_code=201, response_model=AuditItem)
async def record_audit_event(
    body: AuditEventInput,
    caller=Depends(unbound_admin),
    log=Depends(journal),
):
    return await log.record_audit_event(
        caller,
        actor=body.actor,
        operation=body.operation,
        object=body.object,
        detail=body.detail,
    )


@router.get("/explain", response_model=ExplainResponse)
async def explain_access(
    subject: str = Query(..., min_length=3, max_length=240, description="主体，格式 <type>:<id>，如 user:alice 或 user:ext:wk/u1"),
    resource: str = Query(..., min_length=3, max_length=240, description="资源，格式 <type>:<id>，如 kb:wk_1 或 space:wk_t1"),
    action: str | None = Query(default=None, min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$"),
    inspect=Depends(inspector),
):
    parsed_subject = _parse_typed_ref(subject, Subject, "subject")
    parsed_resource = _parse_typed_ref(resource, ResourceRef, "resource")
    return await inspect.explain(parsed_subject, parsed_resource, action=action)


@router.get("/access", response_model=AccessResponse)
async def list_resource_access(
    resource: str = Query(..., min_length=3, max_length=240, description="资源，格式 <type>:<id>，如 kb:wk_1 或 space:wk_t1"),
    action: str | None = Query(default=None, min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$"),
    inspect=Depends(inspector),
):
    parsed_resource = _parse_typed_ref(resource, ResourceRef, "resource")
    return await inspect.access(parsed_resource, action=action)
