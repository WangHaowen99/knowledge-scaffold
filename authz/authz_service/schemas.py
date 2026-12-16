from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(min_length=1, max_length=220, pattern=r"^[A-Za-z0-9_./:@%~+-]+$")]
Unqualified = Annotated[str, Field(min_length=1, max_length=220, pattern=r"^[A-Za-z0-9_./@%~+-]+$")]
PrincipalType = Literal["user", "agent", "group"]
ResourceType = Literal["space", "kb", "agent"]

# User.groups emits this sentinel for users without an organization.
NO_GROUP = "__none__"


def verified_tenant(tenant_id: str | None, group_id: str | None) -> bool:
    return bool(tenant_id and tenant_id != NO_GROUP and tenant_id == group_id)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Subject(Input):
    type: PrincipalType
    id: Identifier


class Actor(Subject):
    type: Literal["agent"]


class ResourceRef(Input):
    type: ResourceType
    id: Identifier


class Resource(ResourceRef):
    type: Literal["space", "kb"]
    id: Unqualified
    parent: Unqualified | None = None


class ResourceDelete(Input):
    type: Literal["space", "kb"]
    id: Unqualified


class Resources(Input):
    resources: list[Resource]


class Unregister(Input):
    resources: list[ResourceDelete]


class Email(Input):
    value: str = Field(max_length=512)
    primary: bool = False
    type: str | None = None


class PrincipalInput(Input):
    id: Identifier
    userName: str | None = None
    emails: list[Email] = Field(default_factory=list)
    active: bool = True
    displayName: str | None = None


class Member(Input):
    type: Literal["user", "agent", "group", "User", "Agent", "Group"]
    value: Identifier


class GroupInput(Input):
    id: Identifier
    displayName: str | None = None
    members: list[Member] = Field(default_factory=list)


class IdentitySnapshot(Input):
    users: list[PrincipalInput]
    agents: list[PrincipalInput]
    groups: list[GroupInput]


class PlatformUser(Input):
    email: str | None = Field(default=None, max_length=512)
    active: bool = True


class RoleInput(Input):
    resource_type: ResourceType
    permissions: list[str] = Field(min_length=1)


class GrantInput(Input):
    subject: Subject
    role: Unqualified
    resource: ResourceRef
    external_key: str | None = Field(default=None, min_length=1, max_length=250)
    expires_at: AwareDatetime | None = Field(default=None, description="只有 agent 主体支持 expires_at")
    note: str | None = None


class SingleGrant(GrantInput):
    source: str | None = None


class SnapshotGrant(GrantInput):
    external_key: str = Field(min_length=1, max_length=250)


class GrantSnapshot(Input):
    grants: list[SnapshotGrant]


class LinkInput(Input):
    platform_user: Unqualified
    external_user: Identifier


class AgentPatch(Input):
    enabled: bool


class Delta(BaseModel):
    added: int = 0
    updated: int = 0
    deleted: int = 0


class RoleOutput(BaseModel):
    id: Unqualified
    name: str
    resource_type: ResourceType | None
    permissions: list[str]
    source: str | None
    preset: bool


class GrantOutput(GrantInput):
    id: Unqualified
    source: str
    role_name: str


class LinkOutput(LinkInput):
    id: Unqualified
    method: Literal["email_auto", "manual"]
    created_at: AwareDatetime


class AgentOutput(AgentPatch):
    id: Identifier


class ModelOutput(BaseModel):
    store_id: str
    model_id: str
    model_hash: str
