"""Contracts shared by the Manager and real library owners. Only the service supplies provenance."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from .enterprise_schemas import DocumentCheck, DocumentId, Management, Name, Session, SpaceOption, User
from .schemas import Identifier, Input


Action = Literal["read", "download", "upload", "update", "delete", "config"]
Kind = Literal["user", "group", "all"]
Version = Annotated[int, Field(strict=True, ge=1)]
ACTIONS = ("read", "download", "upload", "update", "delete", "config")
NEEDS_READ = {"download", "update", "delete"}
PERMISSIONS = {
    "read": ("kb.view", "kb.retrieve"), "download": ("kb.export",), "upload": ("kb.upload",),
    "update": ("kb.update",), "delete": ("kb.remove_document",), "config": ("kb.configure",),
}


def ordered(actions):
    return [a for a in ACTIONS if a in actions and (a not in NEEDS_READ or "read" in actions)]


def check_actions(actions):
    if set(actions).intersection(NEEDS_READ) and "read" not in actions:
        raise ValueError("下载、更新和删除必须同时授予阅读与检索")
    return ordered(actions)


class RoleFields(Input):
    scope: Literal["platform", "tenant"]
    name: Name
    description: str = Field(default="", max_length=512)
    actions: list[Action] = Field(min_length=1, max_length=6)
    enabled: StrictBool
    copied_from: Identifier | None = None


class Role(RoleFields):
    role_id: Identifier
    version: int
    usage_count: int = 0


class RoleChange(Management, RoleFields):
    tenant_id: Identifier
    role_id: Identifier | None = None
    version: Version | None = None

    @model_validator(mode="after")
    def valid_role(self):
        if bool(self.role_id) != bool(self.version) or not self.name.strip():
            raise ValueError("请提供有效的角色名称和版本")
        self.name = self.name.strip()  # NOSONAR(G.CLS.08) Field inherited from RoleFields.
        self.actions = check_actions(self.actions)  # NOSONAR(G.CLS.08) Field inherited from RoleFields.
        return self


class Subject(Input):
    kb_id: Identifier
    subject_type: Kind
    subject_id: Identifier

    @model_validator(mode="after")
    def valid_subject(self):
        if self.subject_type == "all" and self.subject_id != "all":
            raise ValueError("组织全员的标识应为 all")
        return self


class ShareRevocation(Management, Subject):
    tenant_id: Identifier
    role_id: Identifier
    version: Version
    shared_by: Identifier
    actions: list[Action] = Field(min_length=1, max_length=6)


class Target(Subject):
    remove: StrictBool
    role_id: Identifier | None = None
    version: Version | None = None

    @model_validator(mode="after")
    def valid_target(self):
        if not self.remove and not (self.role_id and self.version):
            raise ValueError("请选择有效的角色和版本")
        return self


class AssignmentChange(Management, Target):
    tenant_id: Identifier


class OwnerChange(Session, Target):
    pass


class OwnerQuery(Session):
    kb_id: Identifier


class Rename(OwnerQuery):
    name: Name


class Mutable(DocumentCheck):
    action: Literal["update", "delete"]
    doc_ids: list[DocumentId] = Field(min_length=1, max_length=200)


class MutableResult(Input):
    allowed: list[DocumentId]


class Assignment(Input):
    source: Literal["admin", "owner"]
    kb_id: Identifier
    subject_type: Kind
    subject_id: Identifier
    role_id: Identifier
    role_name: str
    version: int
    actions: list[Action]
    actor_id: str


class Policy(Input):
    space_id: Identifier | None = None
    enabled: StrictBool = False
    subjects: list[Kind] = Field(default_factory=list, max_length=3)
    actions: list[Action] = Field(default_factory=list, max_length=6)
    role_ids: list[Identifier] | None = Field(default=None, max_length=1000)


class PolicyChange(Management, Policy):
    tenant_id: Identifier
    revision: str | None = Field(default=None, max_length=64)
    inherit: StrictBool = False

    @model_validator(mode="after")
    def valid_policy(self):
        if self.inherit and not self.space_id:
            raise ValueError("组织策略不能继承")
        if not self.inherit:
            self.actions = check_actions(self.actions)  # NOSONAR(G.CLS.08) Field inherited from Policy.
            if self.enabled and (not self.actions or not self.subjects):
                raise ValueError("启用共享需要至少一种接收对象和一项操作")
        return self


class Impact(Input):
    kb_id: Identifier
    subject_type: Kind
    subject_id: Identifier
    role_name: str
    lost: list[Action]


class Preview(Input):
    revision: str
    impacts: list[Impact]


class ShareGroup(Input):
    group_id: Identifier
    name: str


class ShareOptions(Input):
    users: list[User]
    groups: list[ShareGroup]
    roles: list[Role]
    policy: Policy
    assignments: list[Assignment]


class Lookup(Management, User):
    tenant_id: Identifier
    kb_id: Identifier


class PermissionSource(Input):
    source: Literal["admin", "owner", "ownership"]
    role_name: str
    version: int
    actions: list[Action]
    paths: list[list[str]]


class CreatePath(SpaceOption):
    paths: list[list[str]]


class Effective(Input):
    actions: list[Action]
    owner: bool
    creatable_spaces: list[CreatePath]
    sources: list[PermissionSource]


class KnowledgeOverview(Input):
    roles: list[Role] = []
    assignments: list[Assignment] = []
    policies: list[Policy] = []
