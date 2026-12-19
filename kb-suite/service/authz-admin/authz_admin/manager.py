"""Resolve the current management principal from Identity and Manager on every request."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, ValidationError

if TYPE_CHECKING:
    from .app import AdminRuntime

MEMBERSHIP_BATCH_SIZE = 128
ENTRY_ONLY = frozenset({"knowledge:read", "knowledge_entry", "manager_access", "is_platform_admin"})


@dataclass(frozen=True)
class Actor:
    actor_id: str
    platform_admin: bool
    organizations: frozenset[str]

    def can_target(self, tenant_id: str) -> bool:
        return tenant_id != "__none__" and (self.platform_admin or tenant_id in self.organizations)


class Identity(BaseModel):
    model_config = ConfigDict(strict=True)

    user_id: str
    status: str
    display_name: str | None = None


class Organization(BaseModel):
    group_id: str
    status: str = "active"


class Organizations(BaseModel):
    orgs: list[Organization]


class Members(BaseModel):
    users: list[Identity]

    def active_ids(self) -> set[str]:
        active = {m.user_id for m in self.users if m.status == "active"}
        return active.difference(m.user_id for m in self.users if m.status != "active")

    def labels(self, requested: list[str]) -> dict[str, str | None]:
        allowed = self.active_ids().intersection(requested)
        labels = {m.user_id: m.display_name for m in self.users if m.user_id in allowed}
        return {uid: labels[uid] for uid in requested if uid in labels}


class ManagerAccess(BaseModel):
    model_config = ConfigDict(strict=True)

    user_id: str
    manager_access: bool
    role_ids: list[str]
    permissions: list[str]


class ManagerResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    code: int
    data: ManagerAccess


async def _get(runtime: AdminRuntime, url: str, authorization: str) -> httpx.Response:
    # Identity validates the signed login surface against this server-supplied header.
    headers = {"Authorization": authorization, "X-Jiuwen-Web-Surface": "manager"}
    try:
        async with runtime.http() as client:
            response = await client.get(url, headers=headers)
    except httpx.TimeoutException:
        raise HTTPException(504, "核验管理会话超时。") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise HTTPException(502, "无法连接管理会话服务。") from None
    if response.status_code == 401:
        raise HTTPException(401, "管理会话已失效，请返回管理后台重新登录。")
    if response.status_code == 403:
        raise HTTPException(403, "当前会话没有管理入口权限。")
    if response.status_code != 200:
        raise HTTPException(502, "管理会话服务响应异常。")
    return response


def _matches(configured: str, actual: list[str]) -> bool:
    allowed = {item.strip() for item in configured.split(",") if item.strip()}
    # Entry permissions and the example entry role must never grant platform scope.
    return not (allowed - ENTRY_ONLY).isdisjoint(actual)


def _bearer(request: Request) -> str:
    values = request.headers.getlist("authorization")
    parts = values[0].split() if len(values) == 1 else []
    is_bearer = len(parts) == 2 and parts[0].lower() == "bearer"
    if not is_bearer or not parts[1].isascii() or "," in parts[1]:
        raise HTTPException(401, "请从管理后台登录后进入。")
    return f"Bearer {parts[1]}"


async def require_actor(request: Request) -> Actor:
    runtime: AdminRuntime = request.app.state.runtime
    cfg = runtime.settings
    bearer = _bearer(request)
    if not cfg.identity_url or not cfg.manager_url:
        raise HTTPException(503, "未配置企业身份或管理服务。")
    try:
        response = await _get(runtime, f"{cfg.identity_url.rstrip('/')}/v1/auth/me", bearer)
        identity = Identity.model_validate_json(response.content)
        if identity.status != "active" or not identity.user_id.strip():
            raise HTTPException(403, "当前账号不可用。")
        response = await _get(runtime, f"{cfg.manager_url.rstrip('/')}/api/v1/authz/me", bearer)
        result = ManagerResponse.model_validate_json(response.content)
    except ValidationError:
        raise HTTPException(502, "管理会话信息不完整。") from None

    access = result.data
    if result.code != 200 or identity.user_id != access.user_id or not access.manager_access:
        raise HTTPException(403, "当前账号没有管理入口权限。")
    # Manager's is_platform_admin also matches unrelated admin-scope roles.
    platform = _matches(cfg.platform_role_ids, access.role_ids) or _matches(
        cfg.platform_permissions, access.permissions
    )
    organizations = set()
    if not platform:
        response = await _get(runtime, f"{cfg.identity_url.rstrip('/')}/v1/auth/me/orgs", bearer)
        try:
            groups = Organizations.model_validate_json(response.content, strict=True).orgs
        except ValidationError:
            raise HTTPException(502, "无法核实当前账号的组织归属。") from None
        # Identity returns a placeholder for accounts without a real organization.
        for group in groups:
            if group.status == "active" and group.group_id.strip() and group.group_id != "__none__":
                organizations.add(group.group_id)
        if not organizations:
            raise HTTPException(403, "当前账号未加入有效组织。")
    return Actor(identity.user_id, platform, frozenset(organizations))


async def _verify_members(runtime: AdminRuntime, tenant_id: str, user_ids: list[str]) -> dict[str, str | None]:
    """Only accept IDs confirmed in their own batch. A failed batch invalidates the entire lookup."""
    url = f"{runtime.settings.identity_url.rstrip('/')}/v1/internal/knowledge/members"
    key = runtime.settings.membership_key.get_secret_value()
    headers = {"Authorization": f"Bearer {key}", "X-Knowledge-Member-Labels": "1"}
    active: dict[str, str | None] = {}
    try:
        async with runtime.http() as client:
            for start in range(0, len(user_ids), MEMBERSHIP_BATCH_SIZE):
                batch = user_ids[start:start + MEMBERSHIP_BATCH_SIZE]
                response = await client.post(
                    url, headers=headers, json={"group_id": tenant_id, "user_ids": batch},
                )
                if response.status_code != 200:
                    raise HTTPException(502, "组织成员核验服务暂时不可用。")
                members = Members.model_validate_json(response.content, strict=True)
                active.update(members.labels(batch))
    except httpx.TimeoutException:
        raise HTTPException(504, "组织成员核验超时。") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise HTTPException(502, "无法核实组织成员，请稍后重试。") from None
    return active


async def active_members(request: Request, tenant_id: str, user_ids: list[str]) -> dict[str, str | None]:
    """Read the selected directory only after authz has confirmed the operator's scope."""
    runtime: AdminRuntime = request.app.state.runtime
    if runtime.settings.membership_key.get_secret_value():
        return await _verify_members(runtime, tenant_id, list(dict.fromkeys(user_ids)))
    if tenant_id in {".", "..", "__none__"} or "/" in tenant_id:
        raise HTTPException(403, "无法核实目标组织。")
    url = runtime.settings.identity_url.rstrip("/") + f"/v1/orgs/{quote(tenant_id, safe='')}/members"
    try:
        response = await _get(runtime, url, _bearer(request))
        members = Members.model_validate_json(response.content, strict=True)
    except HTTPException as exc:
        if exc.status_code == 401:
            raise
        if exc.status_code == 403:
            raise HTTPException(403, "当前账号无权查询组织成员，无法新增授权。") from None
        raise HTTPException(exc.status_code, "无法核实组织成员，请稍后重试。") from None
    except ValidationError:
        raise HTTPException(502, "组织成员信息不完整。") from None
    # Only the verified membership endpoint provides federated account labels.
    return dict.fromkeys(members.labels(user_ids))
