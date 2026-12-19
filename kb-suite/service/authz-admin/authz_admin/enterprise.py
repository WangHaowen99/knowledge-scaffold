"""Knowledge management APIs for the enterprise deployment."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from typing import TYPE_CHECKING, Annotated, Literal, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError

from .enterprise_models import settings_router
from .enterprise_schemas import (
    BACKEND_PREFIX, MANAGED_BACKENDS, Backend,
    Assignment, AssignmentChange, Candidate, Change, Document, DocumentChange, Event, Grant, GrantChange,
    Group, GroupChange, Identifier, KnowledgeBase, Lookup, LookupResult, OverviewQuery,
    Policy, PolicyChange, PolicyPreview, PreviewResult, Role, RoleChange, Scope, ScopeChange,
    ShareRevocation, Space, SpaceChange, Tenant,
)
from .manager import Actor, active_members, require_actor

if TYPE_CHECKING:
    from .app import AdminRuntime


enterprise_router = APIRouter(prefix="/api/enterprise")
enterprise_router.include_router(settings_router)
CurrentActor = Annotated[Actor, Depends(require_actor)]
Result = TypeVar("Result", bound=BaseModel)


class Overview(BaseModel):
    enabled_backends: list[Backend] = Field(default_factory=list)
    weknora_settings_enabled: bool = False
    tenants: list[Tenant]
    tenant_id: Identifier | None
    scope: Literal["platform", "tenant", "space"]
    users: list[Candidate]
    spaces: list[Space]
    groups: list[Group] = Field(default_factory=list)
    kbs: list[KnowledgeBase]
    documents: list[Document] = Field(default_factory=list)
    scopes: list[Scope]
    grants: list[Grant]
    roles: list[Role] = Field(default_factory=list)
    assignments: list[Assignment] = Field(default_factory=list)
    policies: list[Policy] = Field(default_factory=list)
    events: list[Event]
    directory_warning: str | None = None

    def restrict(self, actor: Actor, tenant_id: str | None) -> None:
        self.directory_warning = None
        self.tenants = [t for t in self.tenants if actor.can_target(t.tenant_id)]
        if self.scope == "platform" and not actor.platform_admin:
            raise HTTPException(403, "当前账号没有平台知识管理权限。")
        if not actor.platform_admin and not self.tenants:
            raise HTTPException(403, "当前账号没有可管理的组织或空间。")
        if not tenant_id:
            # Enumeration never selects a tenant or returns its records implicitly.
            self.tenant_id = None
            self.users, self.spaces, self.kbs = [], [], []
            self.groups, self.documents = [], []
            self.scopes, self.grants, self.events = [], [], []
            self.roles, self.assignments, self.policies = [], [], []
            return
        if self.tenant_id != tenant_id or not any(t.tenant_id == tenant_id for t in self.tenants):
            raise HTTPException(403, "目标组织超出管理范围。")

        if self.scope == "space":
            assigned = {s.space_id for s in self.scopes if s.role == "space" and s.user_id == actor.actor_id}
            self.spaces = [s for s in self.spaces if s.space_id in assigned and s.backend_id in MANAGED_BACKENDS]
            if not self.spaces:
                raise HTTPException(403, "当前账号没有可管理的知识空间。")
            self.roles = [r for r in self.roles if r.enabled and r.actions]
        self.spaces = [s for s in self.spaces if s.backend_id in BACKEND_PREFIX]
        backend_by_space = {s.space_id: s.backend_id for s in self.spaces}
        kbs = []
        for kb in self.kbs:
            if backend_by_space.get(kb.space_id) != kb.backend_id:
                continue
            prefix = BACKEND_PREFIX[kb.backend_id]
            if kb.kb_id.startswith(prefix) and len(kb.kb_id) > len(prefix):
                kbs.append(kb)
        self.kbs = kbs
        scopes = []
        for scope in self.scopes:
            space_role = scope.role == "space" and scope.space_id in backend_by_space
            if space_role or (scope.role == "tenant" and self.scope != "space"):
                scopes.append(scope)
        self.scopes = scopes
        visible = {kb.kb_id: kb.space_id for kb in self.kbs}
        managed = {}
        for kb in self.kbs:
            if kb.backend_id in MANAGED_BACKENDS:
                managed[kb.kb_id] = BACKEND_PREFIX[kb.backend_id]
        docs = []
        for doc in self.documents:
            prefix = managed.get(doc.kb_id)
            if prefix and doc.doc_id.startswith(prefix) and len(doc.doc_id) > len(prefix):
                docs.append(doc)
        self.documents = docs
        document_keys = {(d.kb_id, d.doc_id) for d in self.documents}
        group_ids = {g.group_id for g in self.groups}
        assignments = []
        for assignment in self.assignments:
            if assignment.kb_id not in managed or not assignment.actions:
                continue
            if assignment.subject_type != "group" or assignment.subject_id in group_ids:
                assignments.append(assignment)
        self.assignments = assignments
        policies = []
        for policy in self.policies:
            if policy.space_id is None or backend_by_space.get(policy.space_id) in MANAGED_BACKENDS:
                policies.append(policy)
        self.policies = policies
        grants = []
        for grant in self.grants:
            if grant.kb_id not in managed:
                continue
            if grant.doc_id is not None and (grant.kb_id, grant.doc_id) not in document_keys:
                continue
            if grant.group_id is None or grant.group_id in group_ids:
                grants.append(grant)
        self.grants = grants
        if self.scope == "space":
            events = []
            for event in self.events:
                in_scope = event.kb_id in visible or (event.kb_id is None and event.space_id in backend_by_space)
                if not in_scope:
                    continue
                if event.space_id and event.kb_id and visible[event.kb_id] != event.space_id:
                    continue
                if not event.doc_id or (event.kb_id, event.doc_id) in document_keys:
                    events.append(event)
            self.events = events

    def check_role(self, change: RoleChange) -> None:
        if self.scope == "space" or (change.scope == "platform" and self.scope != "platform"):
            raise HTTPException(403, "无权管理该范围的知识角色。")
        roles = {r.role_id: r for r in self.roles}
        if change.role_id:
            role = roles.get(change.role_id)
            if not role or role.scope != change.scope:
                raise HTTPException(403, "请选择当前范围的知识角色。")
            if change.version != role.version:
                raise HTTPException(409, "角色版本已变化，请刷新后重试。")
        elif change.copied_from and change.copied_from not in roles:
            raise HTTPException(403, "请选择当前范围内可复制的知识角色。")

    def check_policy(self, change: PolicyPreview) -> None:
        if change.space_id is None:
            if self.scope == "space":
                raise HTTPException(403, "空间管理员不能修改组织共享上限。")
        elif not any(s.space_id == change.space_id and s.backend_id in MANAGED_BACKENDS for s in self.spaces):
            raise HTTPException(403, "请选择管理范围内的知识空间。")
        if change.inherit:
            return
        if change.role_ids and set(change.role_ids).difference(r.role_id for r in self.roles):
            raise HTTPException(403, "请选择当前组织可用的共享角色。")
        if change.space_id and change.enabled:
            top = next((p for p in self.policies if p.space_id is None), None)
            if not top or not top.enabled:
                raise HTTPException(409, "组织尚未开启所有者共享。")
            if set(change.subjects).difference(top.subjects) or set(change.actions).difference(top.actions):
                raise HTTPException(409, "空间不能扩大组织允许的共享对象或操作。")
            if top.role_ids is not None and (
                change.role_ids is None or set(change.role_ids).difference(top.role_ids)
            ):
                raise HTTPException(409, "空间不能扩大组织允许的角色范围。")

    def check_assignment(self, change: AssignmentChange, kb: KnowledgeBase) -> set[str]:
        kind, subject = change.subject_type, change.subject_id
        if kind == "user" and subject == kb.owner:
            raise HTTPException(409, "不能通过角色授权变更所有者权限。")
        if change.remove:
            # Revoke the admin snapshot, even when the member left or the role has since changed.
            for existing in self.assignments:
                if existing.source != "admin" or existing.kb_id != kb.kb_id:
                    continue
                if existing.subject_type != kind or existing.subject_id != subject:
                    continue
                role_changed = change.role_id is not None and existing.role_id != change.role_id
                version_changed = change.version is not None and existing.version != change.version
                if role_changed or version_changed:
                    raise HTTPException(409, "授权已发生变化，请刷新后重试。")
                return set()
            raise HTTPException(403, "请选择该知识库已有的管理员授权。")

        role = next((r for r in self.roles if r.role_id == change.role_id), None)
        if not role:
            raise HTTPException(403, "请选择当前组织可分配的知识角色。")
        if not role.enabled or not role.actions:
            raise HTTPException(409, "知识角色已停用或没有可用权限。")
        if role.version != change.version:
            raise HTTPException(409, "角色版本已变化，请刷新后重试。")
        if kind == "user":
            return self.check_members([subject], [])
        if kind == "group":
            return self.check_members([], [subject])
        return set()  # Dynamic organization membership is evaluated by authz at access time.

    def check_change(self, change: Change) -> set[str]:
        """Validate scope before returning the member IDs that need a fresh directory check."""
        if isinstance(change, RoleChange):
            self.check_role(change)
            return set()
        if isinstance(change, PolicyPreview):
            self.check_policy(change)
            return set()
        if isinstance(change, SpaceChange):
            space = next((s for s in self.spaces if s.space_id == change.space_id), None)
            reserved = {"dap_default": "dap", "wk_default": "weknora", "ojw_default": "ojw"}
            if space and space.backend_id != change.backend_id:
                raise HTTPException(403, "不能更改知识空间所属的后端。")
            if reserved.get(change.space_id, change.backend_id) != change.backend_id:
                raise HTTPException(403, "默认空间与知识后端不匹配。")
            enabled = not self.enabled_backends or change.backend_id in self.enabled_backends
            if not space and (self.scope == "space" or not enabled):
                raise HTTPException(403, "只能在已启用且有权管理的知识后端新建空间。")
            if self.scope == "space" and space and space.name != change.name:
                raise HTTPException(403, "空间管理员只能调整建库权限，不能修改空间名称。")
            return self.check_members(
                change.create_users, change.create_groups,
                space.create_users if space and not space.create_all else [],
                space.create_groups if space and not space.create_all else [],
            )
        if isinstance(change, GroupChange):
            if self.scope == "space":
                raise HTTPException(403, "无权管理组织知识授权组。")
            group = next((g for g in self.groups if g.group_id == change.group_id), None)
            if change.remove:
                if not group:
                    raise HTTPException(403, "请选择当前组织的知识授权组。")
                return set()
            graph = {g.group_id: g.group_ids for g in self.groups}
            graph[change.group_id] = change.group_ids
            try:
                TopologicalSorter(graph).prepare()
            except CycleError:
                raise HTTPException(409, "知识授权组不能直接或间接包含自身。") from None
            return self.check_members(
                change.user_ids, change.group_ids,
                group.user_ids if group else [], group.group_ids if group else [],
            )
        if isinstance(change, ScopeChange):
            if self.scope == "space" or (change.role == "tenant" and self.scope != "platform"):
                raise HTTPException(403, "无权变更该管理角色。")
            if change.role == "space":
                if not any(s.space_id == change.space_id and s.backend_id in MANAGED_BACKENDS for s in self.spaces):
                    raise HTTPException(403, "只能指派或移除可管理的知识空间角色。")
            if change.remove:
                for scope in self.scopes:
                    if scope.user_id != change.user_id or scope.role != change.role:
                        continue
                    if scope.space_id == change.space_id:
                        return set()
            self.check_registered({change.user_id})
            return set() if change.remove else {change.user_id}
        if not isinstance(change, (DocumentChange, GrantChange, AssignmentChange, ShareRevocation, Lookup)):
            raise HTTPException(403, "无权执行此操作。")
        kb = next((kb for kb in self.kbs if kb.kb_id == change.kb_id), None)
        if not kb or kb.backend_id not in MANAGED_BACKENDS:
            raise HTTPException(403, "请选择管理范围内的知识库。")
        if isinstance(change, Lookup):
            return self.check_members([change.user_id], [])
        if isinstance(change, AssignmentChange):
            return self.check_assignment(change, kb)
        if isinstance(change, ShareRevocation):
            for share in self.assignments:
                if share.source != "owner" or share.kb_id != kb.kb_id or share.actor_id != change.shared_by:
                    continue
                if share.subject_type != change.subject_type or share.subject_id != change.subject_id:
                    continue
                same_role = share.role_id == change.role_id and share.version == change.version
                if same_role and share.actions == change.actions:
                    return set()
            raise HTTPException(409, "共享记录已变化，请刷新后重试。")
        if change.doc_id and not any(d.kb_id == kb.kb_id and d.doc_id == change.doc_id for d in self.documents):
            raise HTTPException(403, "请选择该知识库已登记的文档。")
        if isinstance(change, DocumentChange):
            return set()
        if kb.owner == change.user_id:
            raise HTTPException(409, "不能通过阅读授权变更所有者权限。")
        if change.remove:
            for grant in self.grants:
                if grant.kb_id != kb.kb_id or grant.doc_id != change.doc_id or grant.role != change.role:
                    continue
                if grant.user_id == change.user_id and grant.group_id == change.group_id:
                    return set()
            raise HTTPException(403, "请选择当前资源上已有的授权。")
        if change.group_id:
            return self.check_members([], [change.group_id])
        if change.user_id is None:  # Grant.check_subject requires exactly one recipient.
            raise HTTPException(403, "请选择当前组织已登记的成员。")
        self.check_registered({change.user_id})
        return {change.user_id}

    def check_registered(self, users: set[str]) -> None:
        if users.difference(m.user_id for m in self.users):
            raise HTTPException(403, "请选择当前组织已登记的成员。")

    def check_members(
        self, users: list[str], groups: list[str], old_users: list[str] | None = None,
        old_groups: list[str] | None = None,
    ) -> set[str]:
        # A replacement that only drops recipients must still work during directory outages.
        if not set(users).difference(old_users or []) and not set(groups).difference(old_groups or []):
            return set()
        by_id = {g.group_id: g for g in self.groups}
        pending = set(groups)
        seen = set()
        members = set(users)
        while pending:
            group_id = pending.pop()
            group = by_id.get(group_id)
            if not group:
                raise HTTPException(403, "请选择当前组织的知识授权组。")
            seen.add(group_id)
            members.update(group.user_ids)
            pending.update(set(group.group_ids) - seen)
        self.check_registered(members)
        return members


# Only fixed, reviewed business reasons may cross the service boundary. Even a short
# Chinese diagnostic can contain a private name or a value echoed from the request.
PUBLIC_REASONS = frozenset({
    "只有平台知识管理员可以维护平台模板",
    "空间管理员不能编辑角色",
    "角色不在当前管理范围内",
    "角色版本已变化，请刷新后再编辑",
    "找不到本组织可复制的角色",
    "同一范围内已有同名角色",
    "请通过知识库授权选择当前角色版本",
    "此授权使用新版角色，请刷新后再修改",
    "所有者已拥有本库全部权限",
    "请选择本组织的授权组",
    "授权记录已变化，请刷新后重试",
    "共享记录已变化，请刷新后重试",
    "角色已变更或停用，请重新选择",
    "请选择有效的角色和版本",
    "共享角色超出当前组织范围",
    "空间不能扩大组织允许的共享对象或操作",
    "空间不能扩大组织允许的角色范围",
    "空间管理员不能修改组织共享上限",
    "请选用当前组织的可管理知识空间",
    "space backend cannot be changed",
    "策略或共享记录已变化，请重新预览后保存",
    "成员已离开组织",
})


async def _management(
    runtime: AdminRuntime, actor: Actor, action: str, body: OverviewQuery
) -> object:
    payload = body.model_dump(exclude_none=True, exclude_unset=True)
    if isinstance(body, PolicyPreview):
        # Null allows all eligible roles, whereas an empty list allows none.
        payload["role_ids"] = body.role_ids
    payload.update(actor_id=actor.actor_id, platform_admin=actor.platform_admin)
    status, data, _, detail = await runtime.call_authz(
        "POST", f"/enterprise/v1/management/{action}",
        json_body=payload, ignore_success_body=action not in {"overview", "policy-preview", "lookup"},
    )
    if 200 <= status < 300:
        return data
    if status in (400, 403, 409, 422) and detail and detail.removesuffix("。") in PUBLIC_REASONS:
        if detail.removesuffix("。") == "space backend cannot be changed":
            detail = "不能更改知识空间所属的后端。"
        raise HTTPException(status, detail)
    if status in (403, 404):
        raise HTTPException(403, "当前账号无权管理该范围，或目标已不可用。")
    if status in (400, 409, 422):
        raise HTTPException(status, "所选成员、角色或资源不可用，请刷新后重试。")
    if status == 504:
        raise HTTPException(504, "权限服务响应超时，请刷新后核对结果。")
    raise HTTPException(503 if status == 503 else 502, "权限服务暂时不可用。")


def _validated(model: type[Result], data: object) -> Result:
    try:
        return model.model_validate(data, strict=True)
    except ValidationError:
        raise HTTPException(502, "权限服务返回的数据不完整。") from None


async def _overview(runtime: AdminRuntime, actor: Actor, query: OverviewQuery) -> Overview:
    if query.tenant_id is not None and not actor.can_target(query.tenant_id):
        raise HTTPException(403, "当前账号不属于目标组织。")
    data = await _management(runtime, actor, "overview", query)
    overview = _validated(Overview, data)
    overview.restrict(actor, query.tenant_id)
    return overview


@enterprise_router.post("/overview")
async def overview(request: Request, actor: CurrentActor, body: OverviewQuery) -> Overview:
    runtime = request.app.state.runtime
    view = await _overview(runtime, actor, body)
    view.weknora_settings_enabled = bool(
        actor.platform_admin and runtime.weknora_settings_ready()
        and (not view.enabled_backends or "weknora" in view.enabled_backends)
    )
    if view.tenant_id and view.users:
        try:
            active = await active_members(request, view.tenant_id, [member.user_id for member in view.users])
        except HTTPException as exc:
            # Keep existing assignments visible for revocation, never offer unverified candidates.
            view.users = []
            view.directory_warning = (
                "当前账号无权查询组织成员。" if exc.status_code == 403 else "暂时无法核实组织成员。"
            )
        else:
            view.users = []
            for uid, display in active.items():
                # The immutable subject remains the assignment key, including for namesakes.
                name = (display or "").strip()
                label = None
                if name and name != uid and name.isprintable():
                    label = f"{name[:128]} · {uid[-8:]}"
                view.users.append(Candidate(user_id=uid, name=label))
    return view


async def _checked_overview(request: Request, actor: Actor, body: Change) -> Overview:
    runtime = request.app.state.runtime
    current = await _overview(runtime, actor, OverviewQuery(tenant_id=body.tenant_id))
    members = current.check_change(body)
    if members:
        active = await active_members(request, body.tenant_id, sorted(members))
        if members != set(active):
            raise HTTPException(403, "目标成员已离组或账号不可用，请刷新后重试。")
    return current


async def _change(request: Request, actor: Actor, action: str, body: Change) -> Response:
    await _checked_overview(request, actor, body)
    # authz rechecks the target and the actor's current scope in the write transaction.
    await _management(request.app.state.runtime, actor, action, body)
    return Response(status_code=204)


@enterprise_router.post("/role")
async def role(request: Request, actor: CurrentActor, body: RoleChange) -> Response:
    return await _change(request, actor, "role", body)


@enterprise_router.post("/assignment")
async def assignment(request: Request, actor: CurrentActor, body: AssignmentChange) -> Response:
    return await _change(request, actor, "assignment", body)


@enterprise_router.post("/revoke-share")
async def revoke_share(request: Request, actor: CurrentActor, body: ShareRevocation) -> Response:
    return await _change(request, actor, "revoke-share", body)


@enterprise_router.post("/policy")
async def policy(request: Request, actor: CurrentActor, body: PolicyChange) -> Response:
    return await _change(request, actor, "policy", body)


@enterprise_router.post("/policy-preview")
async def policy_preview(request: Request, actor: CurrentActor, body: PolicyPreview) -> PreviewResult:
    current = await _checked_overview(request, actor, body)
    data = await _management(request.app.state.runtime, actor, "policy-preview", body)
    preview = _validated(PreviewResult, data)
    visible = set()
    for kb in current.kbs:
        if kb.backend_id in MANAGED_BACKENDS and (body.space_id is None or kb.space_id == body.space_id):
            visible.add(kb.kb_id)
    if any(impact.kb_id not in visible for impact in preview.impacts):
        # Never let an operator confirm an incomplete list of changes.
        raise HTTPException(409, "受影响的知识库范围已变化，请刷新后重新预览。")
    return preview


@enterprise_router.post("/lookup", response_model_exclude_unset=True)
async def lookup(request: Request, actor: CurrentActor, body: Lookup) -> LookupResult:
    current = await _checked_overview(request, actor, body)
    data = await _management(request.app.state.runtime, actor, "lookup", body)
    result = _validated(LookupResult, data)
    visible = {s.space_id: s.backend_id for s in current.spaces if s.backend_id in MANAGED_BACKENDS}
    result.creatable_spaces = [s for s in result.creatable_spaces if visible.get(s.space_id) == s.backend_id]
    return result


@enterprise_router.post("/scope")
async def scope(request: Request, actor: CurrentActor, body: ScopeChange) -> Response:
    return await _change(request, actor, "scope", body)


@enterprise_router.post("/grant")
async def grant(request: Request, actor: CurrentActor, body: GrantChange) -> Response:
    return await _change(request, actor, "grant", body)


@enterprise_router.post("/space")
async def space(request: Request, actor: CurrentActor, body: SpaceChange) -> Response:
    return await _change(request, actor, "space", body)


@enterprise_router.post("/group")
async def group(request: Request, actor: CurrentActor, body: GroupChange) -> Response:
    return await _change(request, actor, "group", body)


@enterprise_router.post("/document")
async def document(request: Request, actor: CurrentActor, body: DocumentChange) -> Response:
    return await _change(request, actor, "document", body)
