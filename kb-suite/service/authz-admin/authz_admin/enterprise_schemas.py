"""Enterprise management wire models. Only declared response fields reach the browser."""

from __future__ import annotations

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_serializer, model_validator


Backend = Literal["dap", "weknora", "ojw"]
ManagedBackend = Literal["dap", "weknora"]
MANAGED_BACKENDS = frozenset({"dap", "weknora"})
BACKEND_PREFIX = {"dap": "dap_", "weknora": "wk_", "ojw": "ojw_"}

Identifier = Annotated[str, Field(min_length=1, max_length=220, pattern=r"^[A-Za-z0-9_./:@%~+-]+$")]
DocumentId = Annotated[str, Field(max_length=220, pattern=r"^(?:dap|wk)_[A-Za-z0-9_./:@%~+-]+$")]
Name = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^[^\x00-\x1f\x7f-\x9f]+$")]
AccessRole = Literal["viewer", "reader"]
Action = Literal["read", "download", "upload", "update", "delete", "config"]
RoleScope = Literal["platform", "tenant"]
SubjectType = Literal["user", "group", "all"]
Version = Annotated[int, Field(ge=1)]
Revision = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^\S+$")]


class OverviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tenant_id: Identifier | None = None


class Change(OverviewQuery):
    tenant_id: Identifier


class ScopeChange(Change):
    user_id: Identifier
    remove: bool
    role: Literal["tenant", "space"]
    space_id: Identifier | None = None

    @model_validator(mode="after")
    def check_target(self) -> ScopeChange:
        if (self.role == "space") != (self.space_id is not None):
            raise ValueError("空间角色必须指定空间，组织角色不能指定空间。")
        return self


class Grant(BaseModel):
    user_id: Identifier | None = None
    group_id: Identifier | None = None
    kb_id: Identifier
    doc_id: DocumentId | None = None
    role: AccessRole

    @model_validator(mode="after")
    def check_subject(self) -> Grant:
        if (self.user_id is None) == (self.group_id is None):
            raise ValueError("请选择一个成员或授权组。")
        return self


class GrantChange(Grant, Change):
    remove: bool


class NamedChange(Change):
    name: Name

    @model_validator(mode="after")
    def trim_name(self) -> NamedChange:
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("名称不能为空。")
        return self


class SpaceChange(NamedChange):
    backend_id: ManagedBackend = "dap"
    space_id: Identifier
    create_all: bool
    create_users: list[Identifier]
    create_groups: list[Identifier]


class GroupChange(NamedChange):
    group_id: Identifier
    user_ids: list[Identifier]
    group_ids: list[Identifier]
    remove: bool


class DocumentChange(Change):
    kb_id: Identifier
    doc_id: DocumentId
    inherit: bool


def _check_actions(actions: list[Action]) -> None:
    if "read" not in actions and {"download", "update", "delete"}.intersection(actions):
        raise ValueError("下载、更新和删除资料都需要阅读与检索权限。")


class RoleChange(NamedChange):
    scope: RoleScope
    role_id: Identifier | None = None
    version: Version | None = None
    description: str = Field(max_length=512)
    enabled: bool
    actions: list[Action] = Field(min_length=1, max_length=6)
    copied_from: Identifier | None = None

    @model_validator(mode="after")
    def check_role(self) -> RoleChange:
        if (self.role_id is None) != (self.version is None):
            raise ValueError("修改角色时须同时提供角色标识和版本。")
        _check_actions(self.actions)
        return self


class Subject(BaseModel):
    subject_type: SubjectType
    subject_id: Identifier

    @model_validator(mode="after")
    def check_all(self) -> Subject:
        if self.subject_type == "all" and self.subject_id != "all":
            raise ValueError("组织全员的对象标识无效。")
        return self


class AssignmentChange(Subject, Change):
    kb_id: Identifier
    role_id: Identifier | None = None
    version: Version | None = None
    remove: bool

    @model_validator(mode="after")
    def check_version(self) -> AssignmentChange:
        if not self.remove and (self.role_id is None or self.version is None):
            raise ValueError("授权时须提供角色标识和版本。")
        return self


class ShareRevocation(Subject, Change):
    kb_id: Identifier
    role_id: Identifier
    version: Version
    shared_by: Identifier
    actions: list[Action] = Field(min_length=1, max_length=6)


class Policy(BaseModel):
    space_id: Identifier | None = None
    enabled: bool
    subjects: list[SubjectType] = Field(max_length=3)
    actions: list[Action] = Field(max_length=6)
    role_ids: list[Identifier] | None = Field(default=None, max_length=1000)


class PolicyPreview(Policy, Change):
    inherit: bool = False
    revision: Revision | None = None

    @model_validator(mode="after")
    def check_policy(self) -> PolicyPreview:
        if self.inherit:
            if self.space_id is None:
                raise ValueError("只有空间可以继承组织策略。")
        else:
            _check_actions(self.actions)
            if self.enabled and (not self.subjects or not self.actions):
                raise ValueError("启用共享需要至少一种接收对象和一项操作。")
        return self


class PolicyChange(PolicyPreview):
    revision: Revision


class Lookup(Change):
    kb_id: Identifier
    user_id: Identifier


class Tenant(BaseModel):
    tenant_id: Identifier


class Member(BaseModel):
    user_id: Identifier


class Candidate(Member):
    name: str | None = None

    @model_serializer
    def compact(self) -> dict[str, str]:
        return {"user_id": self.user_id, **({"name": self.name} if self.name else {})}


class SpaceRef(BaseModel):
    space_id: Identifier
    backend_id: Identifier


class Space(SpaceRef):
    name: str | None = None
    create_all: bool = True
    create_users: list[Identifier] = Field(default_factory=list)
    create_groups: list[Identifier] = Field(default_factory=list)


class Group(BaseModel):
    group_id: Identifier
    name: str
    user_ids: list[Identifier]
    group_ids: list[Identifier]


class KnowledgeBase(SpaceRef):
    kb_id: Identifier
    name: str
    owner: Identifier


class Document(BaseModel):
    kb_id: Identifier
    doc_id: Identifier
    name: str
    inherit: bool


class Scope(Member):
    role: Literal["tenant", "space"]
    space_id: Identifier | None = None


class Event(Member):
    operation: str
    target_user_id: Identifier | None = None
    group_id: Identifier | None = None
    space_id: Identifier | None = None
    doc_id: Identifier | None = None
    role: str | None = None
    inherit: bool | None = None
    create_all: bool | None = None
    remove: bool | None = None
    status_code: int | None = None
    result: Literal["success", "denied", "error"]
    kb_id: str | None = None
    request_id: str | None = None
    trace: str | None = None
    created_at: str
    summary: str | None = None
    source: str | None = None


class Role(BaseModel):
    role_id: Identifier
    name: str
    description: str
    scope: RoleScope
    version: Version
    enabled: bool
    actions: list[Action]
    copied_from: Identifier | None = None
    usage_count: int = Field(ge=0)


class Assignment(Subject):
    kb_id: Identifier
    source: Literal["admin", "owner"]
    role_id: Identifier
    role_name: str
    version: Version
    actions: list[Action]
    actor_id: str  # Legacy library grants have no recorded actor.


class Impact(Subject):
    kb_id: Identifier
    role_name: str
    lost: list[Action]


class PreviewResult(BaseModel):
    revision: Revision
    impacts: list[Impact]


class CreatableSpace(BaseModel):
    backend_id: Backend = "dap"
    space_id: Identifier
    name: str
    paths: list[list[str]]


class Source(BaseModel):
    source: Literal["admin", "owner", "ownership"]
    role_name: str
    version: int
    actions: list[Action]
    paths: list[list[str]]


class LookupResult(BaseModel):
    actions: list[Action]
    owner: bool
    creatable_spaces: list[CreatableSpace]
    sources: list[Source]


ModelKind = Literal["chat", "embedding"]
Dimension = Annotated[int, Field(ge=1, le=65536)]


class WeKnoraModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=200)
    base_url: str = Field(min_length=1, max_length=512)
    provider: str = Field(default="generic", min_length=1, max_length=64)
    api_key: SecretStr = Field(max_length=1024, repr=False)
    model_id: str = Field(default="", max_length=200)

    @field_validator("name", "provider")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("模型名称和协议不能为空。")
        return value.strip()

    @field_validator("base_url")
    @classmethod
    def check_url(cls, value: str) -> str:
        value = value.strip()
        url = urlsplit(value)
        bad_origin = url.scheme not in ("http", "https") or not url.hostname or url.port == 0
        bad_chars = any(c.isspace() or c in "?#\\" or ord(c) < 32 for c in value)
        if bad_origin or url.username is not None or bad_chars:
            raise ValueError("请填写不含认证信息、查询参数或片段的 HTTP(S) 地址。")
        return value

    def payload(self) -> dict:
        return {**self.model_dump(exclude_unset=True), "api_key": self.api_key.get_secret_value()}


class WeKnoraEmbedding(WeKnoraModel):
    dimension: Dimension


class WeKnoraModelTestRequest(WeKnoraModel):
    kind: ModelKind
    dimension: Dimension | None = None

    @model_validator(mode="after")
    def check_dimension(self) -> WeKnoraModelTestRequest:
        if self.kind == "embedding" and self.dimension is None:
            raise ValueError("请填写向量维度。")
        if self.kind == "chat" and "dimension" in self.model_fields_set:
            raise ValueError("对话模型不支持向量维度。")
        return self


class WeKnoraModelPutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    chat: WeKnoraModel | None = None
    embedding: WeKnoraEmbedding | None = None

    @model_validator(mode="after")
    def check_entries(self) -> WeKnoraModelPutRequest:
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("请至少提供一种模型配置。")
        return self

    def payload(self) -> dict:
        return {key: model.payload() for key, model in self if model is not None}


class ModelView(BaseModel):
    configured: bool
    name: str
    model_id: str
    base_url: str
    provider: str
    api_key: str

    @field_validator("api_key")
    @classmethod
    def mask_key(cls, value: str) -> str:
        return "******" if value else ""


class EmbeddingView(ModelView):
    dimension: int


class ProbeResult(BaseModel):
    kind: ModelKind
    ok: bool
    error: str | None = None
    dimension: int | None = None
    observations: dict = Field(default_factory=dict)
    elapsed_ms: int


class ModelSettingsView(BaseModel):
    chat: ModelView
    embedding: EmbeddingView
    providers: list[str]
    test_results: dict[ModelKind, ProbeResult] = Field(default_factory=dict)
