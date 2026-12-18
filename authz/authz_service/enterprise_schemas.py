"""Wire contracts for trusted gateway and management calls."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from .api.access import ContextText
from .config import BACKEND_PREFIX
from .schemas import Identifier, Input

Backend = Literal["dap", "weknora", "ojw"]
ManagedBackend = Literal["dap", "weknora"]
MANAGED_BACKENDS = ("dap", "weknora")
DEFAULT_SPACE = {"dap": ("dap_default", "默认空间"), "weknora": ("wk_default", "WeKnora 默认空间")}
Result = Literal["success", "denied", "error"]
Name = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$")]
DocumentId = Annotated[str, Field(max_length=220, pattern=r"^(?:dap|wk)_[A-Za-z0-9_./:@%~+-]+$")]


class Tenant(Input):
    tenant_id: Identifier


class User(Input):
    user_id: Identifier


class Session(Tenant, User):
    group_id: Identifier


class SpaceQuery(Session):
    backend_id: ManagedBackend | None = None


class LibraryRef(Session):
    backend_id: Backend
    kb_id: Identifier

    @model_validator(mode="after")
    def check_backend(self):
        prefix = BACKEND_PREFIX[self.backend_id]
        if not self.kb_id.startswith(prefix) or self.kb_id == prefix:
            raise ValueError("KB must have the registered backend prefix")
        return self


class Registration(LibraryRef):
    name: Name
    space_id: Identifier | None = None


class Named(Input):
    name: Name

    @field_validator("name")
    @classmethod
    def nonblank(cls, name):
        if not name.strip():
            raise ValueError("name must not be blank")
        return name.strip()


class SpaceOption(Named):
    backend_id: Backend = "dap"
    space_id: Identifier


class CreatableSpaces(Input):
    items: list[SpaceOption]


class DocumentItem(Input):
    doc_id: DocumentId
    name: Name


def check_document_prefix(kb_id, ids):
    for backend in MANAGED_BACKENDS:
        prefix = BACKEND_PREFIX[backend]
        if kb_id.startswith(prefix) and any(not doc.startswith(prefix) for doc in ids):
            raise ValueError("documents must belong to the library backend")


class DocumentSync(Session):
    kb_id: Identifier
    items: list[DocumentItem]
    remove_ids: list[DocumentId] = []

    @model_validator(mode="after")
    def distinct_documents(self):
        ids = [item.doc_id for item in self.items] + self.remove_ids
        check_document_prefix(self.kb_id, ids)
        if len(ids) != len(set(ids)):
            raise ValueError("specify each document only once")
        return self


class DocumentCheck(Session):
    kb_id: Identifier
    doc_ids: list[DocumentId] = Field(max_length=200)

    @model_validator(mode="after")
    def matching_backend(self):
        check_document_prefix(self.kb_id, self.doc_ids)
        return self


class DocumentAccess(Input):
    restricted: bool
    read: list[DocumentId]
    download: list[DocumentId]


class Event(Session):
    request_id: ContextText
    trace: ContextText | None = None
    operation: ContextText
    result: Result
    kb_id: Identifier | None = None
    status_code: Annotated[int, Field(strict=True, ge=100, le=599)]


class Management(Input):
    actor_id: Identifier
    platform_admin: StrictBool
    tenant_id: Identifier | None = None


class Change(Management, User):
    tenant_id: Identifier
    remove: StrictBool


class Scope(User):
    role: Literal["tenant", "space"]
    space_id: Identifier | None = None


class ScopeChange(Change, Scope):
    @model_validator(mode="after")
    def check_space(self):
        if (self.role == "space") != (self.space_id is not None):
            raise ValueError("space_id required only for space administrators")
        return self


class Grant(Input):
    kb_id: Identifier
    doc_id: DocumentId | None = None
    user_id: Identifier | None = None
    group_id: Identifier | None = None
    role: Literal["viewer", "reader"]

    @model_validator(mode="after")
    def check_subject(self):
        if (self.user_id is None) == (self.group_id is None):
            raise ValueError("exactly one of user_id and group_id is required")
        return self


class GrantChange(Management, Grant):
    tenant_id: Identifier
    remove: StrictBool


class MemberChange(Management, User):
    tenant_id: Identifier
    action: Literal["remove", "disable"]


class SpacePolicy(SpaceOption):
    create_all: StrictBool
    create_users: list[Identifier]
    create_groups: list[Identifier]


class SpaceChange(Management, SpacePolicy):
    backend_id: ManagedBackend = "dap"
    tenant_id: Identifier


class Space(SpacePolicy):
    backend_id: Backend


class Group(Named):
    group_id: Identifier
    user_ids: list[Identifier]
    group_ids: list[Identifier]


class GroupChange(Management, Group):
    tenant_id: Identifier
    remove: StrictBool


class DocumentChange(Management):
    tenant_id: Identifier
    kb_id: Identifier
    doc_id: DocumentId
    inherit: StrictBool


class Document(DocumentItem):
    kb_id: Identifier
    inherit: bool


class Library(Input):
    space_id: Identifier
    backend_id: Backend
    kb_id: Identifier
    name: str
    owner: Identifier


class Activity(User):
    operation: str
    summary: str | None = None
    source: str | None = None
    target_user_id: str | None = None
    group_id: Identifier | None = None
    space_id: Identifier | None = None
    doc_id: DocumentId | None = None
    role: str | None = None
    inherit: bool | None = None
    create_all: bool | None = None
    remove: bool | None = None
    status_code: int | None = None
    result: Result
    kb_id: str | None = None
    request_id: str | None = None
    trace: str | None = None
    created_at: datetime


class Overview(Input):
    enabled_backends: list[Backend] = []
    tenants: list[Tenant]
    tenant_id: Identifier | None
    scope: Literal["platform", "tenant", "space"]
    users: list[User] = []
    spaces: list[Space] = []
    groups: list[Group] = []
    documents: list[Document] = []
    kbs: list[Library] = []
    scopes: list[Scope] = []
    grants: list[Grant] = []
    events: list[Activity] = []
