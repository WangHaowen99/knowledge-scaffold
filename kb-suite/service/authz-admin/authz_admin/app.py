"""FastAPI application for authz-admin."""

from __future__ import annotations

import base64
import json
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, time
from typing import Any
from urllib.parse import quote

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Settings
from .enterprise import enterprise_router

SESSION_COOKIE = "authz_admin_session"
CSRF_HEADER = "X-Admin-Request"
ASSERTION_HEADER = "X-Identity-Assertion"
NON_ADMIN_MESSAGE = "只有平台管理员可以使用权限控制面。"
VALID_MEMBER_ROLES = {"admin", "contributor", "viewer"}
VALID_SHARE_PERMISSIONS = {"viewer", "editor", "admin"}
MATRIX_ACTIONS: tuple[tuple[str, str], ...] = (
    ("kb.view", "查看"),
    ("kb.retrieve", "检索"),
    ("kb.export", "下载"),
    ("kb.write", "写"),
    ("kb.configure", "改配置"),
    ("kb.delete", "删除"),
)
ADAPTER_ERROR_EXPLANATIONS: dict[str, str] = {
    "admin_channel_not_configured": "该工作空间尚未配置 WeKnora 管理密钥，无法通过控制面修改；请在适配器环境变量中补充该空间的管理密钥。",
    "admin_key_rejected": "WeKnora 拒绝了该工作空间的管理密钥，请检查密钥是否有效或过期。",
    "invalid_role": "角色不合法（不允许授予 owner 角色，仅支持 admin / contributor / viewer）。",
    "invalid_permission": "共享权限不合法（仅支持 viewer / editor / admin）。",
    "conflict": "目标对象已存在或与当前状态冲突。",
    "sync_disabled": "适配器未启用权限同步，无法读取状态或触发同步。",
    "sync_timeout": "等待权限同步完成超时，请稍后刷新同步状态。",
    "backend_unavailable": "WeKnora 服务暂时不可达或响应超时。",
    "not_found": "未找到目标对象，或适配器未开放权限管理接口。",
    "auth": "适配器拒绝了控制面密钥，请检查 WEKNORA_AUTHZ_ADMIN_KEY 配置。",
}
UPSTREAM_ERRORS = (httpx.HTTPError, ValueError, TypeError, KeyError, RuntimeError)


@dataclass
class AdminSession:
    username: str
    email: str | None
    role: str
    token: str
    refresh_token: str | None
    expires_at: int | None
    until: float
    verified_at: float
    auth_mode: str = "cookie"


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _extract_jwt_exp(token: str) -> int | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        decoded = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
    except ValueError:
        return None
    exp = decoded.get("exp")
    return int(exp) if isinstance(exp, (int, float)) else None


def _iso_utc(epoch: int | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _format_local_timestamp(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return "-"
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _session_view(session: AdminSession | None) -> dict[str, Any]:
    if session is None:
        return {
            "authenticated": False,
            "username": None,
            "email": None,
            "role": None,
            "expires_at": None,
            "auth_mode": None,
        }
    return {
        "authenticated": True,
        "username": session.username,
        "email": session.email,
        "role": session.role,
        "expires_at": _iso_utc(session.expires_at),
        "auth_mode": session.auth_mode,
    }


def _parse_upstream_error(
    response: httpx.Response, *, structured_only: bool = False,
) -> tuple[str | None, str | None]:
    try:
        body = response.json()
    except ValueError:
        if structured_only:
            return None, None
        return None, response.text[:300] if response.text else None
    if isinstance(body, dict):
        if isinstance(body.get("error"), dict):
            err = body["error"]
            code = str(err.get("code")) if err.get("code") is not None else None
            msg = str(err.get("message")) if err.get("message") is not None else None
            return code, msg
        detail = body.get("detail")
        if isinstance(detail, str):
            return None, detail
        if isinstance(detail, dict) and isinstance(detail.get("message"), str):
            return None, detail["message"]
    return None, None


def _explain_adapter_error(status_code: int, code: str | None, message: str | None) -> str:
    if code and code in ADAPTER_ERROR_EXPLANATIONS:
        return ADAPTER_ERROR_EXPLANATIONS[code]
    if message:
        return message
    if status_code == 401:
        return "适配器认证失败（HTTP 401），请检查管理密钥配置。"
    if status_code == 404:
        return "未找到对应对象，或适配器未开启管理接口（HTTP 404）。"
    if status_code == 409:
        return "操作冲突（HTTP 409），目标记录可能已存在。"
    if status_code == 501:
        return "该工作空间未配置 WeKnora 管理密钥（HTTP 501）。"
    if status_code == 504:
        return "等待权限同步完成超时（HTTP 504）。"
    return f"适配器请求失败（HTTP {status_code}）。"


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"detail": message, "error": {"code": code, "message": message}}, status_code=status_code)


def _summarize_sync(sync_payload: Any) -> dict[str, Any] | None:
    if isinstance(sync_payload, dict) and isinstance(sync_payload.get("sync"), dict):
        sync_payload = sync_payload["sync"]
    if not isinstance(sync_payload, dict):
        return None
    summary: dict[str, Any] = {}
    for key in ("started_at", "finished_at", "duration_ms", "last_comparison_at", "error", "skipped"):
        if key in sync_payload:
            summary[key] = sync_payload[key]
    summary["ok"] = sync_payload.get("error") is None
    raw_deltas = sync_payload.get("deltas")
    if isinstance(raw_deltas, dict):
        deltas: dict[str, Any] = {}
        for delta_key in ("resources", "identity", "grants"):
            val = raw_deltas.get(delta_key)
            if isinstance(val, dict):
                deltas[delta_key] = {k: val.get(k, 0) for k in ("added", "updated", "deleted")}
        if deltas:
            summary["deltas"] = deltas
    comp = sync_payload.get("comparison")
    if isinstance(comp, dict):
        diffs = comp.get("differences")
        summary["comparison"] = {
            "total": comp.get("total"),
            "matched": comp.get("matched"),
            "differences": len(diffs) if isinstance(diffs, list) else diffs,
        }
    return summary


def _summarize_weknora(payload: Any) -> Any:
    if payload is None:
        return None
    if isinstance(payload, dict):
        out: dict[str, Any] = {}
        for key in ("id", "share_id", "user_id", "role", "permission", "space_id", "kb_id", "status", "success", "message"):
            if key in payload:
                out[key] = payload[key]
        if not out and isinstance(payload.get("data"), dict):
            data = payload["data"]
            for key in ("id", "share_id", "user_id", "role", "permission", "space_id", "kb_id", "status"):
                if key in data:
                    out[key] = data[key]
        return out or {"ok": True}
    return {"ok": True}


class AdminRuntime:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.transport = transport
        self.sessions: dict[str, AdminSession] = {}
        self._jwks_keys: dict[str, Ed25519PublicKey] = {}
        self._jwks_fetched_at: float = 0.0

    def sso_configured(self) -> bool:
        return bool(self.settings.kb_auth_jwks_url)

    async def _load_jwks(self, *, force: bool = False) -> dict[str, Ed25519PublicKey]:
        now = monotonic()
        if (
            not force
            and self._jwks_keys
            and (now - self._jwks_fetched_at) < self.settings.jwks_cache_seconds
        ):
            return self._jwks_keys
        try:
            async with self.http() as client:
                resp = await client.get(self.settings.kb_auth_jwks_url)
        except httpx.HTTPError:
            if self._jwks_keys:
                return self._jwks_keys
            raise HTTPException(502, "无法连接认证网关获取身份验签公钥。") from None
        if resp.status_code != 200:
            raise HTTPException(502, f"获取身份验签公钥失败（HTTP {resp.status_code}）。")
        try:
            payload = resp.json()
        except ValueError:
            raise HTTPException(502, "身份验签公钥格式无效。") from None
        keys: dict[str, Ed25519PublicKey] = {}
        for item in payload.get("keys") or []:
            if not isinstance(item, dict):
                continue
            if item.get("kty") != "OKP" or item.get("crv") != "Ed25519":
                continue
            kid = str(item.get("kid") or "")
            raw_x = item.get("x")
            if not kid or not isinstance(raw_x, str):
                continue
            try:
                keys[kid] = Ed25519PublicKey.from_public_bytes(_b64url_decode(raw_x))
            except (ValueError, TypeError):
                continue
        if not keys:
            raise HTTPException(502, "未找到可用的身份验签公钥。")
        self._jwks_keys = keys
        self._jwks_fetched_at = now
        return keys

    async def verify_assertion(self, token: str) -> AdminSession:
        parts = token.split(".")
        if len(parts) != 3:
            raise HTTPException(401, "身份断言格式无效。")
        header_b64, payload_b64, sig_b64 = parts
        try:
            header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
            claims = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
            signature = _b64url_decode(sig_b64)
        except ValueError:
            raise HTTPException(401, "身份断言解码失败。") from None
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise HTTPException(401, "身份断言内容无效。")
        if header.get("alg") != "EdDSA":
            raise HTTPException(401, "不支持的身份断言签名算法。")
        kid = str(header.get("kid") or "")
        keys = await self._load_jwks()
        pub = keys.get(kid)
        if pub is None:
            keys = await self._load_jwks(force=True)
            pub = keys.get(kid)
        if pub is None:
            raise HTTPException(401, "无法识别的身份断言签名密钥。")
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        try:
            pub.verify(signature, signing_input)
        except InvalidSignature:
            raise HTTPException(401, "身份断言验签失败。") from None

        now_epoch = int(time())
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or int(exp) <= now_epoch:
            raise HTTPException(401, "身份断言已过期，请刷新页面。")
        if self.settings.kb_auth_issuer and claims.get("iss") != self.settings.kb_auth_issuer:
            raise HTTPException(401, "身份断言签发方不匹配。")
        aud = claims.get("aud")
        expected_aud = self.settings.kb_auth_audience
        if expected_aud:
            aud_ok = aud == expected_aud or (isinstance(aud, list) and expected_aud in aud)
            if not aud_ok:
                raise HTTPException(401, "身份断言受众不匹配。")

        raw_roles = claims.get("roles")
        roles = {str(r) for r in raw_roles} if isinstance(raw_roles, list) else set()
        if not (roles & self.settings.normalized_admin_roles()):
            raise HTTPException(403, NON_ADMIN_MESSAGE)

        username = str(claims.get("sub") or claims.get("name") or "").strip()
        if not username:
            raise HTTPException(401, "身份断言缺少用户标识。")
        email = claims.get("email") if isinstance(claims.get("email"), str) else None
        now = monotonic()
        return AdminSession(
            username=username,
            email=email,
            role="admin",
            token="",
            refresh_token=None,
            expires_at=int(exp),
            until=now + max(1, int(exp) - now_epoch),
            verified_at=now,
            auth_mode="sso",
        )

    def http(self, *, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=timeout if timeout is not None else self.settings.request_timeout,
            transport=self.transport,
            trust_env=False,
        )

    def _prune_sessions(self) -> None:
        now = monotonic()
        expired = [sid for sid, sess in self.sessions.items() if sess.until <= now]
        for sid in expired:
            self.sessions.pop(sid, None)

    def get_session(self, request: Request) -> tuple[str | None, AdminSession | None]:
        self._prune_sessions()
        sid = request.cookies.get(SESSION_COOKIE)
        if not sid:
            return None, None
        session = self.sessions.get(sid)
        if session is None or session.until <= monotonic():
            self.sessions.pop(sid, None)
            return None, None
        return sid, session

    def set_session(self, request: Request, response: Response, session: AdminSession, ttl: int) -> None:
        self._prune_sessions()
        old_sid = request.cookies.get(SESSION_COOKIE)
        if old_sid:
            self.sessions.pop(old_sid, None)
        while len(self.sessions) >= self.settings.max_sessions:
            oldest = min(self.sessions, key=lambda key: self.sessions[key].until)
            self.sessions.pop(oldest, None)
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = session
        response.set_cookie(
            SESSION_COOKIE,
            sid,
            max_age=ttl,
            httponly=True,
            samesite="strict",
            path="/",
        )

    def clear_session(self, request: Request, response: Response) -> None:
        sid = request.cookies.get(SESSION_COOKIE)
        if sid:
            self.sessions.pop(sid, None)
        response.delete_cookie(SESSION_COOKIE, path="/")

    def _auth_server_endpoint(self, path: str) -> str:
        return f"{self.settings.auth_server_url.rstrip('/')}{path}"

    async def verify_userinfo(self, token: str) -> dict[str, Any]:
        if not self.settings.auth_server_url:
            raise HTTPException(503, "未配置 auth-server 地址，无法校验管理员身份。")
        try:
            async with self.http() as client:
                resp = await client.get(
                    self._auth_server_endpoint("/userinfo"),
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError:
            raise HTTPException(502, "无法连接认证服务校验管理员身份。") from None

        if resp.status_code in {401, 403}:
            raise HTTPException(401, "登录已失效，请重新登录。")
        if resp.status_code >= 400:
            raise HTTPException(502, f"认证服务校验失败（HTTP {resp.status_code}）。")
        try:
            data = resp.json()
        except ValueError:
            raise HTTPException(502, "认证服务返回的用户信息格式无效。") from None
        if not isinstance(data, dict):
            raise HTTPException(502, "认证服务返回的用户信息格式无效。")
        return data

    async def refresh_access_token(self, refresh_token: str) -> tuple[str, str | None]:
        if not self.settings.auth_server_url:
            raise HTTPException(503, "未配置 auth-server 地址，无法续期登录。")
        try:
            async with self.http() as client:
                resp = await client.post(
                    self._auth_server_endpoint("/token"),
                    data={"grant_type": "refresh_token", "refresh_token": refresh_token},
                )
        except httpx.HTTPError:
            raise HTTPException(502, "无法连接认证服务续期登录。") from None

        if resp.status_code in {400, 401, 403}:
            raise HTTPException(401, "登录已失效，请重新登录。")
        if resp.status_code >= 400:
            raise HTTPException(502, f"认证服务续期失败（HTTP {resp.status_code}）。")
        try:
            payload = resp.json()
            token = payload["access_token"]
            if not isinstance(token, str) or not token:
                raise ValueError
            new_refresh = payload.get("refresh_token")
            if not isinstance(new_refresh, str) or not new_refresh:
                new_refresh = refresh_token
            return token, new_refresh
        except (ValueError, KeyError, TypeError):
            raise HTTPException(502, "认证服务返回的续期令牌格式无效。") from None

    async def require_admin(self, request: Request, *, force_recheck: bool = False) -> AdminSession:
        assertion = request.headers.get(ASSERTION_HEADER, "").strip()
        if assertion and self.sso_configured():
            return await self.verify_assertion(assertion)

        sid, session = self.get_session(request)
        if session is None:
            raise HTTPException(401, "请先使用平台管理员账号登录。")

        now = monotonic()
        if force_recheck or (now - session.verified_at) >= self.settings.admin_recheck_seconds:
            try:
                info = await self.verify_userinfo(session.token)
            except HTTPException as exc:
                if exc.status_code == 401 and session.refresh_token:
                    try:
                        new_token, new_refresh = await self.refresh_access_token(session.refresh_token)
                        info = await self.verify_userinfo(new_token)
                    except HTTPException as refresh_exc:
                        if refresh_exc.status_code == 401 and sid:
                            self.sessions.pop(sid, None)
                        raise
                    session.token = new_token
                    session.refresh_token = new_refresh
                else:
                    if exc.status_code == 401 and sid:
                        self.sessions.pop(sid, None)
                    raise
            role = str(info.get("role") or "")
            if role != "admin":
                if sid:
                    self.sessions.pop(sid, None)
                raise HTTPException(403, NON_ADMIN_MESSAGE)
            username = str(info.get("username") or info.get("sub") or session.username)
            email = info.get("email") if isinstance(info.get("email"), str) else session.email
            session.username = username
            session.email = email
            session.role = role
            session.verified_at = now
        return session

    def weknora_settings_ready(self) -> bool:
        return bool(
            self.settings.enterprise and self.settings.weknora_adapter_url.strip()
            and self.settings.weknora_adapter_key.get_secret_value().strip()
        )

    async def call_weknora_settings(
        self, method: str, path: str, json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if not self.weknora_settings_ready():
            raise HTTPException(503, "当前部署未启用 WeKnora 模型配置。")
        url = self.settings.weknora_adapter_url.strip().rstrip("/") + path
        headers = {"Authorization": f"Bearer {self.settings.weknora_adapter_key.get_secret_value().strip()}"}
        try:
            async with self.http(timeout=max(150, self.settings.request_timeout)) as client:
                return await client.request(method, url, headers=headers, json=json_body)
        except httpx.TimeoutException:
            raise HTTPException(504, "WeKnora 模型服务响应超时，请刷新后核对配置。") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            raise HTTPException(502, "无法连接 WeKnora 模型服务。") from None

    def adapter_configured(self) -> bool:
        return bool(self.settings.weknora_adapter_url and self.settings.weknora_adapter_admin_key.get_secret_value())

    def authz_admin_configured(self) -> bool:
        return bool(self.settings.authz_url and self.settings.authz_admin_key.get_secret_value())

    def authz_access_configured(self) -> bool:
        return bool(self.settings.authz_url and self.settings.authz_access_key.get_secret_value())

    def auth_server_admin_configured(self) -> bool:
        return bool(self.settings.auth_server_url and self.settings.auth_server_admin_token.get_secret_value())

    async def call_adapter(
        self,
        method: str,
        path: str,
        *,
        operator: str,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, Any, str | None, str | None]:
        if not self.adapter_configured():
            return 503, None, "adapter_not_configured", "未配置 WeKnora 适配器地址或控制面密钥。"
        url = self.settings.weknora_adapter_url.rstrip("/") + path
        headers = {
            "Authorization": f"Bearer {self.settings.weknora_adapter_admin_key.get_secret_value()}",
            "X-Operator": operator,
        }
        try:
            async with self.http(timeout=timeout) as client:
                resp = await client.request(method, url, headers=headers, json=json_body)
        except httpx.TimeoutException:
            return 504, None, "sync_timeout", "调用适配器超时，请稍后刷新状态确认结果。"
        except httpx.HTTPError:
            return 502, None, "backend_unavailable", "无法连接 WeKnora 适配器。"

        if resp.status_code >= 400:
            code, msg = _parse_upstream_error(resp)
            return resp.status_code, None, code or f"http_{resp.status_code}", _explain_adapter_error(resp.status_code, code, msg)

        if not resp.content:
            return resp.status_code, None, None, None
        try:
            return resp.status_code, resp.json(), None, None
        except ValueError:
            return 502, None, "invalid_response", "适配器返回了无法解析的响应。"

    async def call_authz(
        self,
        method: str,
        path: str,
        *,
        use_access_key: bool = False,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        ignore_success_body: bool = False,
    ) -> tuple[int, Any, str | None, str | None]:
        key = (
            self.settings.authz_access_key.get_secret_value()
            if use_access_key
            else self.settings.authz_admin_key.get_secret_value()
        )
        if not self.settings.authz_url or not key:
            label = "access" if use_access_key else "admin"
            return 503, None, "authz_not_configured", f"未配置权限服务地址或 {label} 密钥。"
        url = self.settings.authz_url.rstrip("/") + path
        headers = {"Authorization": f"Bearer {key}"}
        try:
            async with self.http() as client:
                resp = await client.request(method, url, headers=headers, params=params, json=json_body)
        except httpx.TimeoutException:
            return 504, None, "authz_timeout", "调用权限服务超时。"
        except httpx.HTTPError:
            return 502, None, "authz_unavailable", "无法连接权限服务。"

        if resp.status_code >= 400:
            code, msg = _parse_upstream_error(resp, structured_only=self.settings.enterprise)
            return resp.status_code, None, code or f"http_{resp.status_code}", msg or f"权限服务返回 HTTP {resp.status_code}。"
        if ignore_success_body or resp.status_code == 204 or not resp.content:
            return resp.status_code, None, None, None
        try:
            return resp.status_code, resp.json(), None, None
        except ValueError:
            return 502, None, "invalid_response", "权限服务返回了无法解析的响应。"

    async def record_audit(
        self,
        *,
        actor: str,
        operation: str,
        obj: str,
        detail: dict[str, Any] | None = None,
    ) -> tuple[bool, str | None]:
        if not self.authz_admin_configured():
            return False, "未配置权限服务 admin 密钥，本次操作未能写入审计日志。"
        status_code, _, _, err_msg = await self.call_authz(
            "POST",
            "/admin/v1/audit-events",
            json_body={
                "actor": actor,
                "operation": operation,
                "object": obj,
                "detail": detail or {},
            },
        )
        if status_code in {200, 201}:
            return True, None
        return False, f"操作已生效，但写入审计日志失败：{err_msg or f'HTTP {status_code}'}"

    async def call_auth_server_admin(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> tuple[int, Any, str | None, str | None]:
        if not self.auth_server_admin_configured():
            return 503, None, "auth_server_admin_not_configured", "未配置认证服务管理令牌，无法管理平台用户。"
        url = self._auth_server_endpoint(path)
        headers = {"X-Admin-Token": self.settings.auth_server_admin_token.get_secret_value()}
        try:
            async with self.http() as client:
                resp = await client.request(method, url, headers=headers, json=json_body)
        except httpx.TimeoutException:
            return 504, None, "auth_server_timeout", "调用认证服务超时。"
        except httpx.HTTPError:
            return 502, None, "auth_server_unavailable", "无法连接认证服务。"

        if resp.status_code >= 400:
            code, msg = _parse_upstream_error(resp)
            if msg is None:
                try:
                    raw_body = resp.json()
                    if isinstance(raw_body, dict) and isinstance(raw_body.get("error"), str):
                        msg = raw_body["error"]
                except ValueError:
                    pass
            return resp.status_code, None, code or f"http_{resp.status_code}", msg or f"认证服务返回 HTTP {resp.status_code}。"
        if resp.status_code == 204 or not resp.content:
            return resp.status_code, None, None, None
        try:
            return resp.status_code, resp.json(), None, None
        except ValueError:
            return 502, None, "invalid_response", "认证服务返回了无法解析的响应。"

    async def trigger_platform_sync(self) -> tuple[bool, dict[str, Any] | None, str | None]:
        if not self.authz_admin_configured():
            return False, None, "未配置权限服务 admin 密钥，无法触发平台账号同步。"
        status_code, data, _, err_msg = await self.call_authz("POST", "/admin/v1/sync/platform-users")
        if status_code == 200 and isinstance(data, dict):
            return True, data, None
        return False, None, err_msg or f"同步平台账号失败（HTTP {status_code}）。"

    async def fetch_platform_users(self) -> dict[str, Any]:
        if not self.auth_server_admin_configured():
            return {
                "configured": False,
                "items": [],
                "error": None,
                "note": "未配置认证服务管理令牌（AUTHZ_ADMIN_AUTH_SERVER_ADMIN_TOKEN），无法拉取全量平台用户；可手动输入用户名或从已关联账号中选择。",
            }
        try:
            async with self.http() as client:
                resp = await client.get(
                    self._auth_server_endpoint("/admin/users"),
                    headers={"X-Admin-Token": self.settings.auth_server_admin_token.get_secret_value()},
                )
        except httpx.HTTPError:
            return {"configured": True, "items": [], "error": "无法连接认证服务拉取平台用户列表。", "note": None}
        if resp.status_code != 200:
            return {"configured": True, "items": [], "error": f"拉取平台用户列表失败（HTTP {resp.status_code}）。", "note": None}
        try:
            data = resp.json()
        except ValueError:
            return {"configured": True, "items": [], "error": "认证服务返回的平台用户格式无效。", "note": None}
        raw_users = data.get("users") if isinstance(data, dict) else None
        items = [
            {
                "username": str(u.get("username") or ""),
                "email": u.get("email"),
                "role": u.get("role") or "user",
                "is_active": bool(u.get("is_active", True)),
                "created_at": u.get("created_at"),
            }
            for u in (raw_users or [])
            if isinstance(u, dict) and u.get("username")
        ]
        return {"configured": True, "items": items, "error": None, "note": None}

    async def fetch_state(self, operator: str) -> tuple[dict[str, Any] | None, str | None]:
        status_code, data, _, err_msg = await self.call_adapter("GET", "/v1/authz-admin/state", operator=operator)
        if status_code == 200 and isinstance(data, dict):
            return data, None
        return None, err_msg

    async def fetch_sync(self, operator: str) -> tuple[dict[str, Any] | None, str | None]:
        status_code, data, _, err_msg = await self.call_adapter("GET", "/v1/authz-admin/sync", operator=operator)
        if status_code == 200 and isinstance(data, dict):
            return data, None
        return None, err_msg


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


class AddMemberBody(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    role: str = Field(min_length=1, max_length=32)


class UpdateMemberRoleBody(BaseModel):
    role: str = Field(min_length=1, max_length=32)


class CreateKBShareBody(BaseModel):
    space_id: str = Field(min_length=1, max_length=128)
    permission: str = Field(min_length=1, max_length=32)


class UpdateKBShareBody(BaseModel):
    permission: str = Field(min_length=1, max_length=32)


class CreateLinkBody(BaseModel):
    platform_user: str = Field(min_length=1, max_length=128)
    external_user: str = Field(min_length=1, max_length=220)


class CreatePlatformUserBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    role: str = Field(default="user", min_length=1, max_length=32)
    email: str | None = Field(default=None, max_length=254)


class UpdatePlatformUserBody(BaseModel):
    password: str | None = Field(default=None, max_length=256)
    role: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=254)


def _normalize_external_user_id(raw: str) -> str:
    text = raw.strip()
    if text.startswith("ext:wk/"):
        return text
    return f"ext:wk/{text}"


def _build_name_maps(state: dict[str, Any] | None) -> dict[str, dict[str, str]]:
    workspaces: dict[str, str] = {}
    users: dict[str, str] = {}
    kbs: dict[str, str] = {}
    spaces: dict[str, str] = {}
    if not isinstance(state, dict):
        return {"workspaces": workspaces, "users": users, "kbs": kbs, "spaces": spaces}
    for ws in state.get("workspaces") or []:
        if isinstance(ws, dict):
            label = ws.get("name") or f"工作空间 {ws.get('id')}"
            if ws.get("id"):
                workspaces[str(ws["id"])] = str(label)
            if ws.get("authz_id"):
                workspaces[str(ws["authz_id"])] = str(label)
    for u in state.get("users") or []:
        if isinstance(u, dict):
            label = u.get("username") or u.get("email") or str(u.get("id") or "")
            if u.get("email") and u.get("username"):
                label = f"{u['username']} ({u['email']})"
            if u.get("id"):
                users[str(u["id"])] = str(label)
            if u.get("authz_id"):
                users[str(u["authz_id"])] = str(label)
    for kb in state.get("kbs") or []:
        if isinstance(kb, dict):
            label = kb.get("name") or str(kb.get("id") or "")
            if kb.get("id"):
                kbs[str(kb["id"])] = str(label)
            if kb.get("authz_id"):
                kbs[str(kb["authz_id"])] = str(label)
    for sp in state.get("shared_spaces") or []:
        if isinstance(sp, dict) and sp.get("id"):
            spaces[str(sp["id"])] = str(sp.get("name") or sp["id"])
    return {"workspaces": workspaces, "users": users, "kbs": kbs, "spaces": spaces}


_MEMBER_ROLE_PRIORITY = {"owner": 0, "admin": 1, "contributor": 2, "viewer": 3}


def _resolve_user_workspace_roles(
    username: str,
    state: dict[str, Any] | None,
    links: list[dict[str, Any]] | None,
) -> dict[str, str]:
    """根据平台用户的邮箱或手动关联，解析其在各个工作空间的成员角色。"""
    if not isinstance(state, dict) or not links:
        return {}
    external_ids = {
        str(link.get("external_user") or "")
        for link in links
        if isinstance(link, dict) and str(link.get("platform_user") or "") == username and link.get("external_user")
    }
    if not external_ids:
        return {}
    raw_user_ids = {eid[len("ext:wk/") :] for eid in external_ids if eid.startswith("ext:wk/")}
    roles: dict[str, str] = {}
    for ws in state.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        ws_id = str(ws.get("id") or "")
        if not ws_id:
            continue
        best_role: str | None = None
        best_rank = 999
        for member in ws.get("members") or []:
            if not isinstance(member, dict):
                continue
            authz_uid = str(member.get("authz_user_id") or "")
            raw_uid = str(member.get("user_id") or "")
            if authz_uid not in external_ids and raw_uid not in raw_user_ids:
                continue
            role = str(member.get("role") or "")
            if not role:
                continue
            rank = _MEMBER_ROLE_PRIORITY.get(role, 100)
            if rank < best_rank:
                best_rank = rank
                best_role = role
        if best_role:
            roles[ws_id] = best_role
    return roles


def _lookup_state_names(state: dict[str, Any] | None) -> dict[str, dict[str, str]]:
    """Build clean name lookup maps (without email suffix) for audit detail records."""
    workspaces: dict[str, str] = {}
    users: dict[str, str] = {}
    kbs: dict[str, str] = {}
    spaces: dict[str, str] = {}
    if not isinstance(state, dict):
        return {"workspaces": workspaces, "users": users, "kbs": kbs, "spaces": spaces}
    for ws in state.get("workspaces") or []:
        if isinstance(ws, dict) and ws.get("name"):
            name = str(ws["name"])
            if ws.get("id") is not None:
                workspaces[str(ws["id"])] = name
            if ws.get("authz_id"):
                workspaces[str(ws["authz_id"])] = name
    for u in state.get("users") or []:
        if isinstance(u, dict):
            name = u.get("username") or u.get("email")
            if name:
                name_str = str(name)
                if u.get("id") is not None:
                    users[str(u["id"])] = name_str
                if u.get("authz_id"):
                    users[str(u["authz_id"])] = name_str
    for kb in state.get("kbs") or []:
        if isinstance(kb, dict) and kb.get("name"):
            name = str(kb["name"])
            if kb.get("id") is not None:
                kbs[str(kb["id"])] = name
            if kb.get("authz_id"):
                kbs[str(kb["authz_id"])] = name
    for sp in state.get("shared_spaces") or []:
        if isinstance(sp, dict) and sp.get("id") is not None and sp.get("name"):
            spaces[str(sp["id"])] = str(sp["name"])
    return {"workspaces": workspaces, "users": users, "kbs": kbs, "spaces": spaces}


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = settings or Settings()
    runtime = AdminRuntime(cfg, transport=transport)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.runtime = runtime
        yield

    app = FastAPI(title="authz-admin", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=cfg.normalized_allowed_hosts())

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
        return _error_response(422, "validation_error", "请求参数无效。")

    @app.middleware("http")
    async def _browser_security(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.headers.get(CSRF_HEADER) != "1":
            response: Response = _error_response(403, "csrf_rejected", "不允许此请求。")
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        ancestors = "'self'" if cfg.enterprise else "'none'"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; "
            f"connect-src 'self'; form-action 'none'; frame-ancestors {ancestors}; base-uri 'none'"
        )
        return response

    def _resolve_static_dir() -> Path:
        if cfg.static_dir:
            return Path(cfg.static_dir)
        packaged = Path(__file__).parent / "static"
        if (packaged / "index.html").is_file():
            return packaged
        return Path(__file__).resolve().parent.parent / "frontend" / "dist"

    static_dir = _resolve_static_dir()
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/")
    def index():
        index_file = static_dir / ("enterprise.html" if cfg.enterprise else "index.html")
        if not index_file.is_file():
            raise HTTPException(503, "前端静态产物不存在，请先构建前端或设置 AUTHZ_ADMIN_STATIC_DIR。")
        return FileResponse(index_file)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    if cfg.enterprise:
        @app.exception_handler(HTTPException)
        async def _management_error(_: Request, exc: HTTPException) -> JSONResponse:
            code = {
                400: "validation_error", 401: "unauthorized", 403: "forbidden",
                409: "conflict", 422: "validation_error",
            }.get(exc.status_code, "service_unavailable")
            return _error_response(exc.status_code, code, exc.detail)

        app.include_router(enterprise_router)
        return app

    @app.get("/api/session")
    async def get_session(request: Request) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        assertion = request.headers.get(ASSERTION_HEADER, "").strip()
        sso_error: str | None = None
        session: AdminSession | None = None
        if assertion and rt.sso_configured():
            try:
                session = await rt.verify_assertion(assertion)
            except HTTPException as exc:
                sso_error = str(exc.detail) if exc.detail else NON_ADMIN_MESSAGE
                session = None
        else:
            sid, session = rt.get_session(request)
            if session is not None and (monotonic() - session.verified_at) >= rt.settings.admin_recheck_seconds:
                try:
                    await rt.require_admin(request, force_recheck=True)
                except HTTPException:
                    if sid:
                        rt.sessions.pop(sid, None)
                    session = None
        return {
            "current": _session_view(session),
            "sso_error": sso_error,
            "config": {
                "auth_server": bool(rt.settings.auth_server_url),
                "auth_server_admin": rt.auth_server_admin_configured(),
                "authz_admin": rt.authz_admin_configured(),
                "authz_access": rt.authz_access_configured(),
                "weknora_adapter": rt.adapter_configured(),
                "sso": rt.sso_configured(),
            },
        }

    @app.post("/api/auth/login")
    async def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        if not rt.settings.auth_server_url:
            raise HTTPException(503, "未配置 auth-server 地址，无法登录。")

        username = body.username.strip()
        password = body.password
        if not username or not password:
            raise HTTPException(400, "请输入用户名和密码。")

        try:
            async with rt.http() as client:
                token_resp = await client.post(
                    rt._auth_server_endpoint("/token"),
                    data={"grant_type": "password", "username": username, "password": password},
                )
        except httpx.HTTPError:
            raise HTTPException(502, "无法连接认证服务。") from None

        if token_resp.status_code in {400, 401, 403}:
            raise HTTPException(401, "用户名或密码不正确。")
        if token_resp.status_code >= 400:
            raise HTTPException(502, "认证服务返回异常。")

        try:
            payload = token_resp.json()
            token = payload["access_token"]
            if not isinstance(token, str) or not token:
                raise ValueError
            refresh_token = payload.get("refresh_token")
            if not isinstance(refresh_token, str) or not refresh_token:
                refresh_token = None
            expires_in = int(payload.get("expires_in", rt.settings.session_ttl_seconds))
        except (ValueError, KeyError, TypeError):
            raise HTTPException(502, "认证服务返回的令牌格式无效。") from None

        # Always verify role via GET /userinfo rather than trusting JWT claims.
        userinfo = await rt.verify_userinfo(token)
        role = str(userinfo.get("role") or "")
        if role != "admin":
            raise HTTPException(403, NON_ADMIN_MESSAGE)

        if refresh_token:
            ttl = max(1, rt.settings.session_ttl_seconds)
            exp = int(time()) + ttl
        else:
            ttl = max(1, min(rt.settings.session_ttl_seconds, expires_in))
            exp = _extract_jwt_exp(token) or int(time()) + ttl
        now = monotonic()
        session = AdminSession(
            username=str(userinfo.get("username") or userinfo.get("sub") or username),
            email=userinfo.get("email") if isinstance(userinfo.get("email"), str) else None,
            role=role,
            token=token,
            refresh_token=refresh_token,
            expires_at=exp,
            until=now + ttl,
            verified_at=now,
        )
        rt.set_session(request, response, session, ttl)
        return {"current": _session_view(session)}

    @app.post("/api/auth/logout")
    async def logout(request: Request, response: Response) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        rt.clear_session(request, response)
        return {"current": _session_view(None)}

    @app.get("/api/overview")
    async def get_overview(request: Request) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)

        state, state_error = (
            await rt.fetch_state(session.username)
            if rt.adapter_configured()
            else (None, "未配置 WeKnora 适配器地址或控制面密钥。")
        )
        sync_status, sync_error = (
            await rt.fetch_sync(session.username)
            if rt.adapter_configured()
            else (None, "未配置 WeKnora 适配器地址或控制面密钥。")
        )

        links_items: list[dict[str, Any]] = []
        links_error: str | None = None
        if rt.authz_admin_configured():
            l_code, l_data, _, l_err = await rt.call_authz("GET", "/admin/v1/links")
            if l_code == 200 and isinstance(l_data, list):
                links_items = l_data
            else:
                links_error = l_err

        platform_users = await rt.fetch_platform_users()

        counts = {
            "workspaces": len(state.get("workspaces") or []) if isinstance(state, dict) else 0,
            "kbs": len(state.get("kbs") or []) if isinstance(state, dict) else 0,
            "weknora_users": len(state.get("users") or []) if isinstance(state, dict) else 0,
            "shared_spaces": len(state.get("shared_spaces") or []) if isinstance(state, dict) else 0,
            "kb_shares": len(state.get("kb_shares") or []) if isinstance(state, dict) else 0,
            "agent_shares": len(state.get("agent_shares") or []) if isinstance(state, dict) else 0,
            "links": len(links_items),
            "platform_users": len(platform_users.get("items") or []),
        }

        return {
            "operator": session.username,
            "config": {
                "auth_server_admin": rt.auth_server_admin_configured(),
                "authz_admin": rt.authz_admin_configured(),
                "authz_access": rt.authz_access_configured(),
                "weknora_adapter": rt.adapter_configured(),
            },
            "counts": counts,
            "sync": {
                "configured": rt.adapter_configured(),
                "enabled": sync_status.get("enabled") if isinstance(sync_status, dict) else None,
                "latest": sync_status.get("latest") if isinstance(sync_status, dict) else None,
                "error": sync_error,
            },
            "state_at": state.get("at") if isinstance(state, dict) else None,
            "state_error": state_error,
            "links_error": links_error,
            "platform_users_note": platform_users.get("note"),
            "platform_users_error": platform_users.get("error"),
        }

    @app.get("/api/state")
    async def get_state(request: Request) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)
        if not rt.adapter_configured():
            return {"configured": False, "state": None, "error": "未配置 WeKnora 适配器地址或控制面密钥。"}
        state, err = await rt.fetch_state(session.username)
        return {"configured": True, "state": state, "error": err}

    @app.get("/api/sync")
    async def get_sync(request: Request) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)
        if not rt.adapter_configured():
            return {"configured": False, "enabled": None, "latest": None, "error": "未配置 WeKnora 适配器地址或控制面密钥。"}
        data, err = await rt.fetch_sync(session.username)
        return {
            "configured": True,
            "enabled": data.get("enabled") if isinstance(data, dict) else None,
            "latest": data.get("latest") if isinstance(data, dict) else None,
            "error": err,
        }

    @app.post("/api/sync")
    async def run_sync(request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        status_code, data, err_code, err_msg = await rt.call_adapter(
            "POST",
            "/v1/authz-admin/sync",
            operator=session.username,
            timeout=rt.settings.sync_timeout,
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "sync_failed", err_msg or "立即同步失败。")

        sync_payload = data.get("sync") if isinstance(data, dict) and isinstance(data.get("sync"), dict) else data
        sync_summary = _summarize_sync(sync_payload)
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="sync.run",
            obj="weknora:sync",
            detail={"sync": sync_summary},
        )
        return JSONResponse(
            {
                "ok": True,
                "sync": sync_payload,
                "sync_summary": sync_summary,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.post("/api/sync/platform-users")
    async def sync_platform_users(request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)
        ok, delta, err_msg = await rt.trigger_platform_sync()
        if not ok:
            return _error_response(502, "platform_sync_failed", err_msg or "同步平台账号失败。")
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="platform_users.sync",
            obj="platform:users",
            detail={"delta": delta},
        )
        return JSONResponse(
            {
                "ok": True,
                "delta": delta,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.post("/api/users")
    async def create_platform_user(body: CreatePlatformUserBody, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        username = body.username.strip()
        role = body.role.strip()
        if role not in {"admin", "user"}:
            return _error_response(400, "invalid_role", "角色必须是 admin 或 user。")
        payload: dict[str, Any] = {"username": username, "password": body.password, "role": role}
        if body.email is not None and body.email.strip():
            payload["email"] = body.email.strip()
        status_code, data, err_code, err_msg = await rt.call_auth_server_admin(
            "POST", "/admin/users", json_body=payload
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "create_user_failed", err_msg or "创建平台用户失败。")
        sync_ok, sync_delta, sync_warning = await rt.trigger_platform_sync()
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="platform_user.create",
            obj=f"user:{username}",
            detail={"username": username, "role": role, "has_email": bool(payload.get("email"))},
        )
        return JSONResponse(
            {
                "ok": True,
                "user": data.get("user") if isinstance(data, dict) else data,
                "sync_ok": sync_ok,
                "sync_delta": sync_delta,
                "sync_warning": sync_warning,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            },
            status_code=201,
        )

    @app.put("/api/users/{username}")
    async def update_platform_user(username: str, body: UpdatePlatformUserBody, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        target = username.strip()
        payload: dict[str, Any] = {}
        if body.role is not None:
            role = body.role.strip()
            if role not in {"admin", "user"}:
                return _error_response(400, "invalid_role", "角色必须是 admin 或 user。")
            payload["role"] = role
        if body.email is not None:
            payload["email"] = body.email.strip()
        if body.password is not None:
            if not body.password:
                return _error_response(400, "invalid_password", "新密码不能为空。")
            payload["password"] = body.password
        if not payload:
            return _error_response(400, "empty_update", "请至少提供一项要修改的内容。")
        status_code, data, err_code, err_msg = await rt.call_auth_server_admin(
            "PUT", f"/admin/users/{quote(target, safe='')}", json_body=payload
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "update_user_failed", err_msg or "修改平台用户失败。")
        sync_ok, sync_delta, sync_warning = await rt.trigger_platform_sync()
        changed_fields = [k for k in payload if k != "password"] + (["password"] if "password" in payload else [])
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="platform_user.update",
            obj=f"user:{target}",
            detail={"username": target, "fields": changed_fields},
        )
        return JSONResponse(
            {
                "ok": True,
                "user": data.get("user") if isinstance(data, dict) else data,
                "sync_ok": sync_ok,
                "sync_delta": sync_delta,
                "sync_warning": sync_warning,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.delete("/api/users/{username}")
    async def delete_platform_user(username: str, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        target = username.strip()
        if target == session.username:
            return _error_response(400, "cannot_delete_self", "不能删除当前正在登录的管理员账号。")
        status_code, _, err_code, err_msg = await rt.call_auth_server_admin(
            "DELETE", f"/admin/users/{quote(target, safe='')}"
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "delete_user_failed", err_msg or "删除平台用户失败。")
        sync_ok, sync_delta, sync_warning = await rt.trigger_platform_sync()
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="platform_user.delete",
            obj=f"user:{target}",
            detail={"username": target},
        )
        return JSONResponse(
            {
                "ok": True,
                "deleted": target,
                "sync_ok": sync_ok,
                "sync_delta": sync_delta,
                "sync_warning": sync_warning,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.get("/api/users")
    async def list_users(request: Request) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)

        platform = await rt.fetch_platform_users()
        state, state_error = (
            await rt.fetch_state(session.username)
            if rt.adapter_configured()
            else (None, "未配置 WeKnora 适配器地址或控制面密钥。")
        )
        links_items: list[dict[str, Any]] = []
        links_error: str | None = None
        if rt.authz_admin_configured():
            l_code, l_data, _, l_err = await rt.call_authz("GET", "/admin/v1/links")
            if l_code == 200 and isinstance(l_data, list):
                links_items = l_data
            else:
                links_error = l_err

        links_by_platform: dict[str, list[dict[str, Any]]] = {}
        links_by_external: dict[str, list[dict[str, Any]]] = {}
        for link in links_items:
            if not isinstance(link, dict):
                continue
            p_user = str(link.get("platform_user") or "")
            e_user = str(link.get("external_user") or "")
            if p_user:
                links_by_platform.setdefault(p_user, []).append(link)
            if e_user:
                links_by_external.setdefault(e_user, []).append(link)

        seen_platform: set[str] = set()
        platform_rows: list[dict[str, Any]] = []
        for item in platform.get("items") or []:
            uname = item["username"]
            seen_platform.add(uname)
            platform_rows.append({**item, "links": links_by_platform.get(uname, [])})
        for p_user, p_links in sorted(links_by_platform.items()):
            if p_user not in seen_platform:
                platform_rows.append(
                    {
                        "username": p_user,
                        "email": None,
                        "role": None,
                        "is_active": True,
                        "created_at": None,
                        "links": p_links,
                        "from_links_only": True,
                    }
                )

        wk_users = []
        for u in (state.get("users") or []) if isinstance(state, dict) else []:
            if not isinstance(u, dict):
                continue
            authz_id = str(u.get("authz_id") or "")
            wk_users.append({**u, "links": links_by_external.get(authz_id, [])})

        return {
            "platform_users": platform_rows,
            "platform_users_configured": platform.get("configured", False),
            "platform_users_note": platform.get("note"),
            "platform_users_error": platform.get("error"),
            "weknora_users": wk_users,
            "state_error": state_error,
            "links": links_items,
            "links_configured": rt.authz_admin_configured(),
            "links_error": links_error,
        }

    @app.get("/api/users/{username}/matrix")
    async def user_kb_matrix(username: str, request: Request) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)
        if not rt.authz_access_configured():
            return {
                "configured": False,
                "username": username,
                "actions": [{"id": a, "label": label} for a, label in MATRIX_ACTIONS],
                "rows": [],
                "error": "未配置权限服务地址或 access 密钥，无法查询权限矩阵。",
            }
        state, state_error = await rt.fetch_state(session.username)
        if state is None:
            return {
                "configured": True,
                "username": username,
                "actions": [{"id": a, "label": label} for a, label in MATRIX_ACTIONS],
                "rows": [],
                "error": state_error or "无法获取知识库列表。",
            }
        kbs = [kb for kb in (state.get("kbs") or []) if isinstance(kb, dict)]
        ws_names = _build_name_maps(state)["workspaces"]
        links_items: list[dict[str, Any]] = []
        if rt.authz_admin_configured():
            l_code, l_data, _, _ = await rt.call_authz("GET", "/admin/v1/links")
            if l_code == 200 and isinstance(l_data, list):
                links_items = [item for item in l_data if isinstance(item, dict)]
        workspace_roles = _resolve_user_workspace_roles(username, state, links_items)
        if not kbs:
            return {
                "configured": True,
                "username": username,
                "actions": [{"id": a, "label": label} for a, label in MATRIX_ACTIONS],
                "rows": [],
                "workspace_roles": workspace_roles,
                "error": None,
            }

        action_count = len(MATRIX_ACTIONS)
        max_kbs_per_batch = max(1, 1000 // action_count)
        rows: list[dict[str, Any]] = []
        for start in range(0, len(kbs), max_kbs_per_batch):
            batch = kbs[start : start + max_kbs_per_batch]
            evaluations = [
                {
                    "action": {"name": action_id},
                    "resource": {"type": "kb", "id": str(kb.get("authz_id") or kb.get("id"))},
                }
                for kb in batch
                for action_id, _ in MATRIX_ACTIONS
            ]
            status_code, data, _, err_msg = await rt.call_authz(
                "POST",
                "/access/v1/evaluations",
                use_access_key=True,
                json_body={
                    "subject": {"type": "user", "id": username},
                    "evaluations": evaluations,
                    "context": {"operation": "admin:matrix", "client": "authz-admin"},
                },
            )
            if status_code != 200 or not isinstance(data, dict):
                return {
                    "configured": True,
                    "username": username,
                    "actions": [{"id": a, "label": label} for a, label in MATRIX_ACTIONS],
                    "rows": [],
                    "error": err_msg or "权限服务判定失败。",
                }
            decisions = data.get("evaluations") or []
            if len(decisions) != len(evaluations):
                return {
                    "configured": True,
                    "username": username,
                    "actions": [{"id": a, "label": label} for a, label in MATRIX_ACTIONS],
                    "rows": [],
                    "error": "权限服务返回的判定数量不匹配。",
                }
            for idx, kb in enumerate(batch):
                slice_decisions = decisions[idx * action_count : (idx + 1) * action_count]
                ws_id = str(kb.get("workspace_id") or "")
                rows.append(
                    {
                        "kb_id": str(kb.get("id") or ""),
                        "kb_authz_id": str(kb.get("authz_id") or kb.get("id") or ""),
                        "kb_name": str(kb.get("name") or kb.get("id") or ""),
                        "workspace_id": ws_id,
                        "workspace_name": ws_names.get(ws_id, ws_id),
                        "decisions": {
                            MATRIX_ACTIONS[i][0]: bool(slice_decisions[i].get("decision"))
                            for i in range(action_count)
                        },
                    }
                )
        return {
            "configured": True,
            "username": username,
            "actions": [{"id": a, "label": label} for a, label in MATRIX_ACTIONS],
            "rows": rows,
            "workspace_roles": workspace_roles,
            "error": None,
        }

    @app.get("/api/explain")
    async def explain_permission(
        request: Request,
        subject: str = Query(..., min_length=3, max_length=240),
        resource: str = Query(..., min_length=3, max_length=240),
        action: str | None = Query(default=None, max_length=128),
    ) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)
        if not rt.authz_admin_configured():
            return _error_response(503, "authz_not_configured", "未配置权限服务 admin 密钥，无法查询推导路径。")
        params: dict[str, Any] = {"subject": subject, "resource": resource}
        if action:
            params["action"] = action
        status_code, data, err_code, err_msg = await rt.call_authz("GET", "/admin/v1/explain", params=params)
        if status_code >= 400 or not isinstance(data, dict):
            return _error_response(status_code, err_code or "explain_failed", err_msg or "查询权限推导路径失败。")

        state, _ = await rt.fetch_state(session.username) if rt.adapter_configured() else (None, None)
        names = _build_name_maps(state)
        return JSONResponse({"explain": data, "names": names})

    @app.get("/api/kbs/{kb_authz_id}/access")
    async def kb_access(
        kb_authz_id: str,
        request: Request,
        action: str | None = Query(default=None, max_length=128),
    ) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request)
        if not rt.authz_admin_configured():
            return _error_response(503, "authz_not_configured", "未配置权限服务 admin 密钥，无法查询知识库访问者。")
        params: dict[str, Any] = {"resource": f"kb:{kb_authz_id}"}
        if action:
            params["action"] = action
        status_code, data, err_code, err_msg = await rt.call_authz("GET", "/admin/v1/access", params=params)
        if status_code >= 400 or not isinstance(data, dict):
            return _error_response(status_code, err_code or "access_failed", err_msg or "查询知识库访问者失败。")

        state, _ = await rt.fetch_state(session.username) if rt.adapter_configured() else (None, None)
        names = _build_name_maps(state)
        links: list[dict[str, Any]] = []
        l_code, l_data, _, _ = await rt.call_authz("GET", "/admin/v1/links")
        if l_code == 200 and isinstance(l_data, list):
            links = [item for item in l_data if isinstance(item, dict)]
        return JSONResponse({"access": data, "names": names, "links": links})

    @app.post("/api/workspaces/{workspace_id}/members")
    async def add_workspace_member(workspace_id: str, body: AddMemberBody, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        role = body.role.strip()
        if role == "owner":
            return _error_response(422, "invalid_role", "不允许通过控制面授予 owner 角色。")
        if role not in VALID_MEMBER_ROLES:
            return _error_response(422, "invalid_role", f"不支持的成员角色：{role}。")
        user_id = body.user_id.strip()
        if not user_id:
            return _error_response(422, "invalid_user", "请选择要添加的用户。")

        state, _ = await rt.fetch_state(session.username)
        names = _lookup_state_names(state)
        workspace_name = names["workspaces"].get(str(workspace_id))
        user_name = names["users"].get(str(user_id))

        encoded_ws = quote(workspace_id.strip(), safe="")
        status_code, data, err_code, err_msg = await rt.call_adapter(
            "POST",
            f"/v1/authz-admin/workspaces/{encoded_ws}/members",
            operator=session.username,
            json_body={"user_id": user_id, "role": role},
            timeout=rt.settings.sync_timeout,
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "member_add_failed", err_msg or "添加工作空间成员失败。")

        weknora_summary = _summarize_weknora(data.get("weknora") if isinstance(data, dict) else None)
        sync_summary = _summarize_sync(data.get("sync") if isinstance(data, dict) else None)
        detail: dict[str, Any] = {
            "workspace_id": workspace_id,
            "user_id": user_id,
            "before": None,
            "after": {"role": role},
            "weknora": weknora_summary,
            "sync": sync_summary,
        }
        if workspace_name:
            detail["workspace_name"] = workspace_name
        if user_name:
            detail["user_name"] = user_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="weknora.member.add",
            obj=f"workspace:{workspace_id}/user:{user_id}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "weknora": weknora_summary,
                "sync": sync_summary,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            },
            status_code=201,
        )

    @app.put("/api/workspaces/{workspace_id}/members/{user_id}")
    async def update_workspace_member(
        workspace_id: str,
        user_id: str,
        body: UpdateMemberRoleBody,
        request: Request,
    ) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        role = body.role.strip()
        if role == "owner":
            return _error_response(422, "invalid_role", "不允许通过控制面授予 owner 角色。")
        if role not in VALID_MEMBER_ROLES:
            return _error_response(422, "invalid_role", f"不支持的成员角色：{role}。")

        before_role: str | None = None
        state, _ = await rt.fetch_state(session.username)
        names = _lookup_state_names(state)
        workspace_name = names["workspaces"].get(str(workspace_id))
        user_name = names["users"].get(str(user_id))
        if isinstance(state, dict):
            for ws in state.get("workspaces") or []:
                if str(ws.get("id")) == str(workspace_id):
                    for member in ws.get("members") or []:
                        if str(member.get("user_id")) == str(user_id):
                            before_role = str(member.get("role") or "")
                            break

        encoded_ws = quote(workspace_id.strip(), safe="")
        encoded_user = quote(user_id.strip(), safe="")
        status_code, data, err_code, err_msg = await rt.call_adapter(
            "PUT",
            f"/v1/authz-admin/workspaces/{encoded_ws}/members/{encoded_user}",
            operator=session.username,
            json_body={"role": role},
            timeout=rt.settings.sync_timeout,
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "member_role_failed", err_msg or "修改成员角色失败。")

        weknora_summary = _summarize_weknora(data.get("weknora") if isinstance(data, dict) else None)
        sync_summary = _summarize_sync(data.get("sync") if isinstance(data, dict) else None)
        detail: dict[str, Any] = {
            "workspace_id": workspace_id,
            "user_id": user_id,
            "before": {"role": before_role} if before_role is not None else None,
            "after": {"role": role},
            "weknora": weknora_summary,
            "sync": sync_summary,
        }
        if workspace_name:
            detail["workspace_name"] = workspace_name
        if user_name:
            detail["user_name"] = user_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="weknora.member.role",
            obj=f"workspace:{workspace_id}/user:{user_id}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "weknora": weknora_summary,
                "sync": sync_summary,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.delete("/api/workspaces/{workspace_id}/members/{user_id}")
    async def remove_workspace_member(workspace_id: str, user_id: str, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)

        before_role: str | None = None
        state, _ = await rt.fetch_state(session.username)
        names = _lookup_state_names(state)
        workspace_name = names["workspaces"].get(str(workspace_id))
        user_name = names["users"].get(str(user_id))
        if isinstance(state, dict):
            for ws in state.get("workspaces") or []:
                if str(ws.get("id")) == str(workspace_id):
                    for member in ws.get("members") or []:
                        if str(member.get("user_id")) == str(user_id):
                            before_role = str(member.get("role") or "")
                            break

        encoded_ws = quote(workspace_id.strip(), safe="")
        encoded_user = quote(user_id.strip(), safe="")
        status_code, data, err_code, err_msg = await rt.call_adapter(
            "DELETE",
            f"/v1/authz-admin/workspaces/{encoded_ws}/members/{encoded_user}",
            operator=session.username,
            timeout=rt.settings.sync_timeout,
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "member_remove_failed", err_msg or "移出工作空间成员失败。")

        weknora_summary = _summarize_weknora(data.get("weknora") if isinstance(data, dict) else None)
        sync_summary = _summarize_sync(data.get("sync") if isinstance(data, dict) else None)
        detail: dict[str, Any] = {
            "workspace_id": workspace_id,
            "user_id": user_id,
            "before": {"role": before_role} if before_role is not None else None,
            "after": None,
            "weknora": weknora_summary,
            "sync": sync_summary,
        }
        if workspace_name:
            detail["workspace_name"] = workspace_name
        if user_name:
            detail["user_name"] = user_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="weknora.member.remove",
            obj=f"workspace:{workspace_id}/user:{user_id}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "weknora": weknora_summary,
                "sync": sync_summary,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.post("/api/kbs/{kb_id}/shares")
    async def add_kb_share(kb_id: str, body: CreateKBShareBody, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        permission = body.permission.strip()
        if permission not in VALID_SHARE_PERMISSIONS:
            return _error_response(422, "invalid_permission", f"不支持的共享权限：{permission}。")
        space_id = body.space_id.strip()
        if not space_id:
            return _error_response(422, "invalid_space", "请选择目标共享空间。")

        state, _ = await rt.fetch_state(session.username)
        names = _lookup_state_names(state)
        kb_name = names["kbs"].get(str(kb_id))
        space_name = names["spaces"].get(str(space_id))

        encoded_kb = quote(kb_id.strip(), safe="")
        status_code, data, err_code, err_msg = await rt.call_adapter(
            "POST",
            f"/v1/authz-admin/kbs/{encoded_kb}/shares",
            operator=session.username,
            json_body={"space_id": space_id, "permission": permission},
            timeout=rt.settings.sync_timeout,
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "kb_share_add_failed", err_msg or "添加知识库共享失败。")

        weknora_summary = _summarize_weknora(data.get("weknora") if isinstance(data, dict) else None)
        sync_summary = _summarize_sync(data.get("sync") if isinstance(data, dict) else None)
        detail: dict[str, Any] = {
            "kb_id": kb_id,
            "space_id": space_id,
            "before": None,
            "after": {"space_id": space_id, "permission": permission},
            "weknora": weknora_summary,
            "sync": sync_summary,
        }
        if kb_name:
            detail["kb_name"] = kb_name
        if space_name:
            detail["space_name"] = space_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="weknora.kb_share.add",
            obj=f"kb:{kb_id}/space:{space_id}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "weknora": weknora_summary,
                "sync": sync_summary,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            },
            status_code=201,
        )

    @app.put("/api/kbs/{kb_id}/shares/{share_id}")
    async def update_kb_share(kb_id: str, share_id: str, body: UpdateKBShareBody, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        permission = body.permission.strip()
        if permission not in VALID_SHARE_PERMISSIONS:
            return _error_response(422, "invalid_permission", f"不支持的共享权限：{permission}。")

        before_share: dict[str, Any] | None = None
        state, _ = await rt.fetch_state(session.username)
        names = _lookup_state_names(state)
        kb_name = names["kbs"].get(str(kb_id))
        if isinstance(state, dict):
            for sh in state.get("kb_shares") or []:
                if str(sh.get("id")) == str(share_id):
                    before_share = {"space_id": sh.get("space_id"), "permission": sh.get("permission")}
                    break
        space_id = str(before_share.get("space_id")) if before_share and before_share.get("space_id") else None
        space_name = names["spaces"].get(space_id) if space_id else None

        encoded_kb = quote(kb_id.strip(), safe="")
        encoded_share = quote(share_id.strip(), safe="")
        status_code, data, err_code, err_msg = await rt.call_adapter(
            "PUT",
            f"/v1/authz-admin/kbs/{encoded_kb}/shares/{encoded_share}",
            operator=session.username,
            json_body={"permission": permission},
            timeout=rt.settings.sync_timeout,
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "kb_share_update_failed", err_msg or "修改共享权限失败。")

        weknora_summary = _summarize_weknora(data.get("weknora") if isinstance(data, dict) else None)
        sync_summary = _summarize_sync(data.get("sync") if isinstance(data, dict) else None)
        detail: dict[str, Any] = {
            "kb_id": kb_id,
            "share_id": share_id,
            "before": before_share,
            "after": {"permission": permission},
            "weknora": weknora_summary,
            "sync": sync_summary,
        }
        if kb_name:
            detail["kb_name"] = kb_name
        if space_id:
            detail["space_id"] = space_id
        if space_name:
            detail["space_name"] = space_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="weknora.kb_share.update",
            obj=f"kb:{kb_id}/share:{share_id}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "weknora": weknora_summary,
                "sync": sync_summary,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.delete("/api/kbs/{kb_id}/shares/{share_id}")
    async def delete_kb_share(kb_id: str, share_id: str, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)

        before_share: dict[str, Any] | None = None
        state, _ = await rt.fetch_state(session.username)
        names = _lookup_state_names(state)
        kb_name = names["kbs"].get(str(kb_id))
        if isinstance(state, dict):
            for sh in state.get("kb_shares") or []:
                if str(sh.get("id")) == str(share_id):
                    before_share = {"space_id": sh.get("space_id"), "permission": sh.get("permission")}
                    break
        space_id = str(before_share.get("space_id")) if before_share and before_share.get("space_id") else None
        space_name = names["spaces"].get(space_id) if space_id else None

        encoded_kb = quote(kb_id.strip(), safe="")
        encoded_share = quote(share_id.strip(), safe="")
        status_code, data, err_code, err_msg = await rt.call_adapter(
            "DELETE",
            f"/v1/authz-admin/kbs/{encoded_kb}/shares/{encoded_share}",
            operator=session.username,
            timeout=rt.settings.sync_timeout,
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "kb_share_remove_failed", err_msg or "取消知识库共享失败。")

        weknora_summary = _summarize_weknora(data.get("weknora") if isinstance(data, dict) else None)
        sync_summary = _summarize_sync(data.get("sync") if isinstance(data, dict) else None)
        detail: dict[str, Any] = {
            "kb_id": kb_id,
            "share_id": share_id,
            "before": before_share,
            "after": None,
            "weknora": weknora_summary,
            "sync": sync_summary,
        }
        if kb_name:
            detail["kb_name"] = kb_name
        if space_id:
            detail["space_id"] = space_id
        if space_name:
            detail["space_name"] = space_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="weknora.kb_share.remove",
            obj=f"kb:{kb_id}/share:{share_id}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "weknora": weknora_summary,
                "sync": sync_summary,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.get("/api/links")
    async def list_links(request: Request) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        await rt.require_admin(request)
        if not rt.authz_admin_configured():
            return {"configured": False, "items": [], "error": "未配置权限服务 admin 密钥，无法查看账号关联。"}
        status_code, data, _, err_msg = await rt.call_authz("GET", "/admin/v1/links")
        if status_code != 200 or not isinstance(data, list):
            return {"configured": True, "items": [], "error": err_msg or "查询账号关联失败。"}
        return {"configured": True, "items": data, "error": None}

    @app.post("/api/links")
    async def create_link(body: CreateLinkBody, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)
        platform_user = body.platform_user.strip()
        external_user = _normalize_external_user_id(body.external_user)
        if not platform_user or not external_user:
            return _error_response(422, "invalid_link", "请填写平台用户与外部用户 ID。")

        external_user_name: str | None = None
        if rt.adapter_configured():
            state, _ = await rt.fetch_state(session.username)
            names = _lookup_state_names(state)
            external_user_name = names["users"].get(external_user) or names["users"].get(body.external_user.strip())

        status_code, data, err_code, err_msg = await rt.call_authz(
            "POST",
            "/admin/v1/links",
            json_body={"platform_user": platform_user, "external_user": external_user},
        )
        if status_code >= 400:
            return _error_response(status_code, err_code or "link_add_failed", err_msg or "创建账号关联失败。")

        link_id = data.get("id") if isinstance(data, dict) else None
        detail: dict[str, Any] = {
            "before": None,
            "after": {"id": link_id, "platform_user": platform_user, "external_user": external_user},
        }
        if external_user_name:
            detail["external_user_name"] = external_user_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="authz.link.add",
            obj=f"link:{link_id or platform_user}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "link": data,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            },
            status_code=201,
        )

    @app.delete("/api/links/{link_id}")
    async def delete_link(link_id: str, request: Request) -> Response:
        rt: AdminRuntime = request.app.state.runtime
        session = await rt.require_admin(request, force_recheck=True)

        before_link: dict[str, Any] | None = None
        l_code, l_data, _, _ = await rt.call_authz("GET", "/admin/v1/links")
        if l_code == 200 and isinstance(l_data, list):
            for item in l_data:
                if isinstance(item, dict) and str(item.get("id")) == str(link_id):
                    before_link = {
                        "id": item.get("id"),
                        "platform_user": item.get("platform_user"),
                        "external_user": item.get("external_user"),
                        "method": item.get("method"),
                    }
                    break

        external_user_name: str | None = None
        if before_link and before_link.get("external_user") and rt.adapter_configured():
            state, _ = await rt.fetch_state(session.username)
            names = _lookup_state_names(state)
            external_user_name = names["users"].get(str(before_link["external_user"]))

        encoded_id = quote(link_id.strip(), safe="")
        status_code, _, err_code, err_msg = await rt.call_authz("DELETE", f"/admin/v1/links/{encoded_id}")
        if status_code >= 400:
            return _error_response(status_code, err_code or "link_remove_failed", err_msg or "解除账号关联失败。")

        detail: dict[str, Any] = {"before": before_link, "after": None}
        if external_user_name:
            detail["external_user_name"] = external_user_name
        audit_ok, audit_warning = await rt.record_audit(
            actor=session.username,
            operation="authz.link.remove",
            obj=f"link:{link_id}",
            detail=detail,
        )
        return JSONResponse(
            {
                "ok": True,
                "audit_recorded": audit_ok,
                "audit_warning": audit_warning,
            }
        )

    @app.get("/api/access-log")
    async def get_access_log(
        request: Request,
        subject: str | None = Query(default=None, max_length=240),
        resource: str | None = Query(default=None, max_length=240),
        action: str | None = Query(default=None, max_length=128),
        decision: bool | None = Query(default=None),
        trace: str | None = Query(default=None, max_length=128),
        start: str | None = Query(default=None, max_length=64),
        end: str | None = Query(default=None, max_length=64),
        cursor: str | None = Query(default=None, max_length=80),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        await rt.require_admin(request)
        if not rt.authz_admin_configured():
            return {"configured": False, "items": [], "next_cursor": None, "error": "未配置权限服务 admin 密钥，无法查看访问记录。"}

        params: dict[str, Any] = {"limit": limit, "exclude_operation": "sync:compare"}
        if subject:
            params["subject"] = subject.strip()
        if resource:
            params["resource"] = resource.strip()
        if action:
            params["action"] = action.strip()
        if decision is not None:
            params["decision"] = str(decision).lower()
        if trace:
            params["trace"] = trace.strip()
        if start:
            params["start"] = start.strip()
        if end:
            params["end"] = end.strip()
        if cursor:
            params["cursor"] = cursor.strip()

        status_code, data, _, err_msg = await rt.call_authz("GET", "/admin/v1/access-log", params=params)
        if status_code != 200 or not isinstance(data, dict):
            return {"configured": True, "items": [], "next_cursor": None, "error": err_msg or "查询访问记录失败。"}

        items = [
            {
                **row,
                "created_at_local": _format_local_timestamp(row.get("created_at")),
            }
            for row in (data.get("items") or [])
            if isinstance(row, dict)
        ]
        return {
            "configured": True,
            "items": items,
            "next_cursor": data.get("next_cursor"),
            "error": None,
        }

    @app.get("/api/audit-log")
    async def get_audit_log(
        request: Request,
        actor: str | None = Query(default=None, max_length=128),
        actor_only: bool = Query(default=False),
        operation: str | None = Query(default=None, max_length=128),
        object_filter: str | None = Query(default=None, alias="object", max_length=256),
        start: str | None = Query(default=None, max_length=64),
        end: str | None = Query(default=None, max_length=64),
        cursor: str | None = Query(default=None, max_length=80),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        rt: AdminRuntime = request.app.state.runtime
        await rt.require_admin(request)
        if not rt.authz_admin_configured():
            return {"configured": False, "items": [], "next_cursor": None, "error": "未配置权限服务 admin 密钥，无法查看操作审计。"}

        params: dict[str, Any] = {"limit": limit}
        if actor:
            params["actor"] = actor.strip()
        if actor_only:
            params["actor_only"] = "true"
        if operation:
            params["operation"] = operation.strip()
        if object_filter:
            params["object"] = object_filter.strip()
        if start:
            params["start"] = start.strip()
        if end:
            params["end"] = end.strip()
        if cursor:
            params["cursor"] = cursor.strip()

        status_code, data, _, err_msg = await rt.call_authz("GET", "/admin/v1/audit-log", params=params)
        if status_code != 200 or not isinstance(data, dict):
            return {"configured": True, "items": [], "next_cursor": None, "error": err_msg or "查询操作审计失败。"}

        items = [
            {
                **row,
                "created_at_local": _format_local_timestamp(row.get("created_at")),
            }
            for row in (data.get("items") or [])
            if isinstance(row, dict)
        ]
        return {
            "configured": True,
            "items": items,
            "next_cursor": data.get("next_cursor"),
            "error": None,
        }

    return app
