"""Control-plane routes for inspecting and mutating WeKnora authorization state."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from kb_provider_kit import ProviderError, not_found, segment

from .authz_sync.identifiers import library_id, space_id, user_id as authz_user_id
from .authz_sync.reader import Reader, Snapshot
from .client import Settings, _message, get_settings

logger = logging.getLogger(__name__)

VALID_MEMBER_ROLES = {"admin", "contributor", "viewer"}
VALID_SHARE_PERMISSIONS = {"viewer", "editor", "admin"}
SYNC_TIMEOUT_S = 60.0


def parse_admin_tenant_keys(setting: str) -> dict[str, str]:
    """Parse ``WEKNORA_ADMIN_TENANT_KEYS`` (``workspace_id=ENV_VAR,...``)."""

    if not setting or not setting.strip():
        return {}
    keys: dict[str, str] = {}
    for entry in setting.split(","):
        tenant, _, env = (part.strip() for part in entry.partition("="))
        invalid_tenant = not tenant or tenant == "default" or tenant in keys
        invalid_env = not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env)
        if invalid_tenant or invalid_env:
            raise ValueError("WEKNORA_ADMIN_TENANT_KEYS 格式错误或工作空间重复")
        key = os.environ.get(env, "").strip()
        if not key:
            raise ValueError(f"缺少 WeKnora 管理通道密钥环境变量：{env}")
        if key in keys.values():
            raise ValueError("不同 WeKnora 工作空间不能使用同一管理通道密钥")
        keys[tenant] = key
    return keys


class AdminWeKnora:
    """Per-workspace WeKnora HTTP client backed by ``WEKNORA_ADMIN_TENANT_KEYS``."""

    def __init__(self, channels: dict[str, httpx.AsyncClient]) -> None:
        self.channels = channels

    @classmethod
    def from_settings(
        cls, settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
    ) -> "AdminWeKnora":
        cfg = settings or get_settings()
        keys = parse_admin_tenant_keys(cfg.admin_tenant_keys)
        base = cfg.api_base.rstrip("/")
        channels = {
            tenant: httpx.AsyncClient(
                base_url=base,
                headers={"X-API-Key": key},
                timeout=cfg.timeout_s,
                transport=transport,
                trust_env=False,
            )
            for tenant, key in keys.items()
        }
        return cls(channels)

    def has_workspace(self, workspace_id: str) -> bool:
        return workspace_id in self.channels

    async def request(self, workspace_id: str, method: str, path: str, **kwargs: Any) -> Any:
        client = self.channels.get(workspace_id)
        if client is None:
            raise ProviderError(
                501,
                "admin_channel_not_configured",
                f"工作空间 {workspace_id} 未配置管理密钥",
            )
        try:
            response = await client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError(502, "backend_unavailable", f"WeKnora 不可用：{exc}") from exc
        if response.status_code >= 400:
            code, message = _message(response)
            status = response.status_code
            if status == 409:
                raise ProviderError(409, "conflict", message or "对象已存在")
            if status in (400, 403, 404, 422):
                raise ProviderError(status, code, message or f"WeKnora 返回 {status}")
            if status == 401:
                raise ProviderError(502, "admin_key_rejected", f"WeKnora 拒绝管理密钥：{message}")
            raise ProviderError(502 if status >= 500 else status, code, f"WeKnora：{message}")
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    async def aclose(self) -> None:
        if self.channels:
            await asyncio.gather(*(client.aclose() for client in self.channels.values()))


def _parse_workspace_id(raw: str) -> tuple[int, str]:
    """Accept either numeric ``10000`` or prefixed ``wk_t10000``."""

    text = raw.strip()
    if text.startswith("wk_t"):
        text = text[4:]
    if not text.isdigit():
        raise ProviderError(400, "bad_request", "无效的工作空间 ID")
    return int(text), text


def _parse_kb_id(raw: str) -> str:
    """Accept either raw UUID or ``wk_<uuid>``."""

    prefix = get_settings().id_prefix
    text = raw[len(prefix):] if prefix and raw.startswith(prefix) else raw
    if not text or text in (".", "..") or any(c in text for c in ":,/?#%\\ \t\r\n"):
        raise ProviderError(400, "bad_request", "无效的知识库 ID")
    return text


def _parse_user_id(raw: str) -> str:
    """Accept either raw user UUID or ``ext:wk/<uuid>``."""

    text = raw.strip()
    if text.startswith("ext:wk/"):
        text = text[len("ext:wk/"):]
    if not text or text in (".", "..") or any(c in text for c in ":,/?#%\\ \t\r\n"):
        raise ProviderError(400, "bad_request", "无效的用户 ID")
    return text


def _state_payload(snapshot: Snapshot) -> dict[str, Any]:
    tenants = set(snapshot.tenants)
    users_by_id = {user.id: user for user in snapshot.users}
    members_by_tenant: dict[int, list[dict[str, Any]]] = {tenant: [] for tenant in tenants}
    for member in snapshot.memberships:
        if member.tenant not in tenants:
            continue
        user = users_by_id.get(member.user)
        members_by_tenant[member.tenant].append(
            {
                "user_id": member.user,
                "authz_user_id": authz_user_id(member.user),
                "email": user.email if user else None,
                "username": user.username if user else None,
                "active": user.active if user else False,
                "role": member.role,
                "status": member.status,
            }
        )

    workspaces = [
        {
            "id": str(tenant),
            "authz_id": space_id(tenant),
            "name": snapshot.tenant_names.get(tenant),
            "members": members_by_tenant[tenant],
        }
        for tenant in sorted(tenants)
    ]

    users = [
        {
            "id": user.id,
            "authz_id": authz_user_id(user.id),
            "email": user.email,
            "username": user.username,
            "active": user.active,
        }
        for user in sorted(snapshot.users, key=lambda item: item.id)
    ]

    kbs = [
        {
            "id": kb.id,
            "authz_id": library_id(kb.id),
            "name": kb.name,
            "workspace_id": str(kb.tenant),
            "creator_id": kb.creator,
            "is_temporary": kb.temporary,
        }
        for kb in sorted(snapshot.libraries, key=lambda item: item.id)
        if kb.tenant in tenants
    ]

    orgs = set(snapshot.organizations)
    org_members: dict[str, list[dict[str, Any]]] = {org: [] for org in orgs}
    for row in snapshot.org_members:
        if row.org in orgs and row.tenant in tenants:
            org_members[row.org].append({"workspace_id": str(row.tenant), "role": row.role})

    shared_spaces = [
        {
            "id": org,
            "name": snapshot.organization_names.get(org),
            "workspaces": org_members[org],
        }
        for org in sorted(orgs)
    ]

    kb_shares = [
        {
            "id": share.id,
            "kb_id": share.item,
            "kb_authz_id": library_id(share.item),
            "space_id": share.org,
            "source_workspace_id": str(share.source),
            "permission": share.permission,
        }
        for share in sorted(snapshot.shares, key=lambda item: item.id)
    ]

    agents_by_key = {(agent.tenant, agent.id): agent for agent in snapshot.agents}
    agent_shares = []
    for share in sorted(snapshot.agent_shares, key=lambda item: item.id):
        agent = agents_by_key.get((share.source, share.item))
        agent_shares.append(
            {
                "id": share.id,
                "agent_id": share.item,
                "agent_name": agent.name if agent else None,
                "space_id": share.org,
                "source_workspace_id": str(share.source),
                "permission": share.permission,
                "kb_selection_mode": agent.mode if agent else None,
                "knowledge_bases": list(agent.libraries) if agent else [],
            }
        )

    return {
        "at": snapshot.at.isoformat(),
        "workspaces": workspaces,
        "users": users,
        "kbs": kbs,
        "shared_spaces": shared_spaces,
        "kb_shares": kb_shares,
        "agent_shares": agent_shares,
    }


def _check_admin_auth(request: Request) -> None:
    expected = get_settings().authz_admin_key.strip()
    if not expected:
        raise ProviderError(404, "not_found", "未开启权限管理接口")
    auth = request.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token or not hmac.compare_digest(
        hashlib.sha256(token.encode()).digest(), hashlib.sha256(expected.encode()).digest()
    ):
        raise ProviderError(401, "auth", "invalid key")


def _require_operator(request: Request) -> str:
    operator = (request.headers.get("x-operator") or "").strip()
    if not operator:
        raise ProviderError(400, "missing_operator", "缺少 X-Operator 请求头")
    return operator


def _require_runner(request: Request):
    runner = getattr(request.app.state, "authz_sync", None)
    if runner is None:
        raise ProviderError(503, "sync_disabled", "权限同步未启用")
    return runner


def _require_reader(request: Request) -> Reader:
    reader = getattr(request.app.state, "authz_reader", None)
    if reader is not None:
        return reader
    runner = getattr(request.app.state, "authz_sync", None)
    if runner is not None:
        return runner.reader
    raise ProviderError(503, "sync_disabled", "权限同步未启用，无法读取状态")


def _require_admin_client(request: Request) -> AdminWeKnora:
    client = getattr(request.app.state, "authz_admin", None)
    if client is None:
        raise ProviderError(501, "admin_channel_not_configured", "未配置 WeKnora 管理通道密钥")
    return client


async def _trigger_sync(request: Request, operator: str, action: str) -> dict[str, Any]:
    runner = _require_runner(request)
    timeout = getattr(request.app.state, "authz_sync_timeout_s", SYNC_TIMEOUT_S)
    try:
        result = await runner.sync_now(timeout=timeout)
    except TimeoutError as exc:
        logger.warning("authz_admin action=%s operator=%s sync=timeout timeout_s=%s", action, operator, timeout)
        raise ProviderError(504, "sync_timeout", "权限同步等待超时") from exc
    return result


class AddMemberBody(BaseModel):
    user_id: str
    role: str


class UpdateMemberRoleBody(BaseModel):
    role: str


class CreateKBShareBody(BaseModel):
    space_id: str
    permission: str


class UpdateKBShareBody(BaseModel):
    permission: str


def _validate_member_role(role: str) -> str:
    value = role.strip()
    if value == "owner":
        raise ProviderError(422, "invalid_role", "不能通过管理接口授予 owner 角色")
    if value not in VALID_MEMBER_ROLES:
        raise ProviderError(422, "invalid_role", f"不支持的成员角色：{value}")
    return value


def _validate_share_permission(permission: str) -> str:
    value = permission.strip()
    if value not in VALID_SHARE_PERMISSIONS:
        raise ProviderError(422, "invalid_permission", f"不支持的共享权限：{value}")
    return value


def authz_admin_router() -> APIRouter:
    router = APIRouter(prefix="/v1/authz-admin", dependencies=[Depends(_check_admin_auth)])

    @router.get("/state")
    async def get_state(request: Request, operator: str = Depends(_require_operator)) -> dict[str, Any]:
        reader = _require_reader(request)
        try:
            snapshot = await reader.read()
        except Exception as exc:
            logger.error("authz_admin action=get_state operator=%s error=%s", operator, type(exc).__name__)
            raise ProviderError(502, "reader_unavailable", "读取 WeKnora 状态失败") from exc
        logger.info("authz_admin action=get_state operator=%s", operator)
        return _state_payload(snapshot)

    @router.get("/sync")
    async def get_sync_status(request: Request, operator: str = Depends(_require_operator)) -> dict[str, Any]:
        runner = getattr(request.app.state, "authz_sync", None)
        logger.info("authz_admin action=get_sync_status operator=%s", operator)
        return {"enabled": runner is not None, "latest": runner.latest if runner else None}

    @router.post("/sync")
    async def trigger_sync(request: Request, operator: str = Depends(_require_operator)) -> dict[str, Any]:
        logger.info("authz_admin action=sync operator=%s", operator)
        result = await _trigger_sync(request, operator, "sync")
        logger.info(
            "authz_admin action=sync operator=%s ok=%s duration_ms=%s",
            operator,
            result.get("error") is None,
            result.get("duration_ms"),
        )
        return {"sync": result}

    @router.post("/workspaces/{workspace_id}/members")
    async def add_member(
        workspace_id: str,
        body: AddMemberBody,
        request: Request,
        operator: str = Depends(_require_operator),
    ) -> dict[str, Any]:
        _, ws_str = _parse_workspace_id(workspace_id)
        role = _validate_member_role(body.role)
        target_user = _parse_user_id(body.user_id)

        admin = _require_admin_client(request)
        if not admin.has_workspace(ws_str):
            raise ProviderError(501, "admin_channel_not_configured", f"工作空间 {ws_str} 未配置管理密钥")

        reader = _require_reader(request)
        try:
            snapshot = await reader.read()
        except Exception as exc:
            raise ProviderError(502, "reader_unavailable", "读取 WeKnora 用户信息失败") from exc

        user = next((item for item in snapshot.users if item.id == target_user), None)
        if user is None:
            raise not_found("用户")
        if not user.email:
            raise ProviderError(422, "missing_user_email", "目标用户缺少邮箱，无法通过 WeKnora 接口加入工作空间")

        logger.info(
            "authz_admin action=add_member operator=%s workspace_id=%s user_id=%s role=%s",
            operator,
            ws_str,
            target_user,
            role,
        )
        result = await admin.request(
            ws_str,
            "POST",
            f"/tenants/{segment(ws_str, '工作空间')}/members",
            json={"email": user.email, "role": role},
        )
        sync = await _trigger_sync(request, operator, "add_member")
        return {
            "workspace_id": ws_str,
            "user_id": target_user,
            "role": role,
            "weknora": result.get("data") if isinstance(result, dict) else result,
            "sync": sync,
        }

    @router.put("/workspaces/{workspace_id}/members/{user_id:path}")
    async def update_member_role(
        workspace_id: str,
        user_id: str,
        body: UpdateMemberRoleBody,
        request: Request,
        operator: str = Depends(_require_operator),
    ) -> dict[str, Any]:
        _, ws_str = _parse_workspace_id(workspace_id)
        role = _validate_member_role(body.role)
        target_user = _parse_user_id(user_id)

        admin = _require_admin_client(request)
        logger.info(
            "authz_admin action=update_member_role operator=%s workspace_id=%s user_id=%s role=%s",
            operator,
            ws_str,
            target_user,
            role,
        )
        await admin.request(
            ws_str,
            "PUT",
            f"/tenants/{segment(ws_str, '工作空间')}/members/{segment(target_user, '用户')}",
            json={"role": role},
        )
        sync = await _trigger_sync(request, operator, "update_member_role")
        return {
            "workspace_id": ws_str,
            "user_id": target_user,
            "role": role,
            "sync": sync,
        }

    @router.delete("/workspaces/{workspace_id}/members/{user_id:path}")
    async def remove_member(
        workspace_id: str,
        user_id: str,
        request: Request,
        operator: str = Depends(_require_operator),
    ) -> dict[str, Any]:
        _, ws_str = _parse_workspace_id(workspace_id)
        target_user = _parse_user_id(user_id)

        admin = _require_admin_client(request)
        logger.info(
            "authz_admin action=remove_member operator=%s workspace_id=%s user_id=%s",
            operator,
            ws_str,
            target_user,
        )
        await admin.request(
            ws_str,
            "DELETE",
            f"/tenants/{segment(ws_str, '工作空间')}/members/{segment(target_user, '用户')}",
        )
        sync = await _trigger_sync(request, operator, "remove_member")
        return {
            "workspace_id": ws_str,
            "user_id": target_user,
            "sync": sync,
        }

    async def _resolve_kb_workspace(request: Request, raw_kb: str) -> str:
        reader = _require_reader(request)
        try:
            snapshot = await reader.read()
        except Exception as exc:
            raise ProviderError(502, "reader_unavailable", "读取 WeKnora 知识库归属失败") from exc
        kb = next((item for item in snapshot.libraries if item.id == raw_kb), None)
        if kb is None:
            raise not_found("知识库")
        return str(kb.tenant)

    @router.post("/kbs/{kb_id}/shares")
    async def create_kb_share(
        kb_id: str,
        body: CreateKBShareBody,
        request: Request,
        operator: str = Depends(_require_operator),
    ) -> dict[str, Any]:
        raw_kb = _parse_kb_id(kb_id)
        permission = _validate_share_permission(body.permission)
        space = body.space_id.strip()
        if not space:
            raise ProviderError(400, "bad_request", "space_id 不能为空")

        ws_str = await _resolve_kb_workspace(request, raw_kb)
        admin = _require_admin_client(request)
        logger.info(
            "authz_admin action=create_kb_share operator=%s kb_id=%s workspace_id=%s space_id=%s permission=%s",
            operator,
            raw_kb,
            ws_str,
            space,
            permission,
        )
        result = await admin.request(
            ws_str,
            "POST",
            f"/knowledge-bases/{segment(raw_kb, '知识库')}/shares",
            json={"organization_id": space, "permission": permission},
        )
        sync = await _trigger_sync(request, operator, "create_kb_share")
        share = result.get("data") if isinstance(result, dict) else result
        return {
            "kb_id": raw_kb,
            "workspace_id": ws_str,
            "space_id": space,
            "permission": permission,
            "share": share,
            "sync": sync,
        }

    @router.put("/kbs/{kb_id}/shares/{share_id}")
    async def update_kb_share(
        kb_id: str,
        share_id: str,
        body: UpdateKBShareBody,
        request: Request,
        operator: str = Depends(_require_operator),
    ) -> dict[str, Any]:
        raw_kb = _parse_kb_id(kb_id)
        permission = _validate_share_permission(body.permission)

        ws_str = await _resolve_kb_workspace(request, raw_kb)
        admin = _require_admin_client(request)
        logger.info(
            "authz_admin action=update_kb_share operator=%s kb_id=%s workspace_id=%s share_id=%s permission=%s",
            operator,
            raw_kb,
            ws_str,
            share_id,
            permission,
        )
        await admin.request(
            ws_str,
            "PUT",
            f"/knowledge-bases/{segment(raw_kb, '知识库')}/shares/{segment(share_id, '共享')}",
            json={"permission": permission},
        )
        sync = await _trigger_sync(request, operator, "update_kb_share")
        return {
            "kb_id": raw_kb,
            "workspace_id": ws_str,
            "share_id": share_id,
            "permission": permission,
            "sync": sync,
        }

    @router.delete("/kbs/{kb_id}/shares/{share_id}")
    async def delete_kb_share(
        kb_id: str,
        share_id: str,
        request: Request,
        operator: str = Depends(_require_operator),
    ) -> dict[str, Any]:
        raw_kb = _parse_kb_id(kb_id)

        ws_str = await _resolve_kb_workspace(request, raw_kb)
        admin = _require_admin_client(request)
        logger.info(
            "authz_admin action=delete_kb_share operator=%s kb_id=%s workspace_id=%s share_id=%s",
            operator,
            raw_kb,
            ws_str,
            share_id,
        )
        await admin.request(
            ws_str,
            "DELETE",
            f"/knowledge-bases/{segment(raw_kb, '知识库')}/shares/{segment(share_id, '共享')}",
        )
        sync = await _trigger_sync(request, operator, "delete_kb_share")
        return {
            "kb_id": raw_kb,
            "workspace_id": ws_str,
            "share_id": share_id,
            "sync": sync,
        }

    return router
