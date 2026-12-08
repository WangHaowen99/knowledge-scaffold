"""FastAPI application for authz-console."""

from __future__ import annotations

import asyncio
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
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import (
    BackendManifestEntry,
    PresetAccount,
    Settings,
    load_backends_manifest,
    load_preset_accounts,
    resolve_backend_service_name,
)
from .summary import summarize_account_from_explains
from .trace import build_gateway_trace, build_login_trace, merge_traces

SESSION_COOKIE = "authz_console_session"
MATRIX_ACTIONS: tuple[tuple[str, str], ...] = (
    ("kb.view", "查看"),
    ("kb.retrieve", "检索"),
    ("kb.export", "下载"),
    ("kb.write", "写"),
    ("kb.configure", "改配置"),
    ("kb.delete", "删除"),
)
ERROR_EXPLANATIONS: dict[str, str] = {
    "end_user_token_required": "当前请求没有携带用户令牌，而网关处于 enforce 模式且该后端启用了用户权限，被拒绝。",
    "not_found": "资源不存在，或当前用户在 enforce 模式下没有该资源的对应权限（无权统一返回 404）。",
    "authz_unavailable": "权限服务不可用、超时或返回异常，网关在 enforce 模式下拒绝了请求。",
    "create_in_backend_ui": "enforce 模式下禁止经网关在受保护后端建库，请在后端原界面创建。",
    "auth": "认证失败：服务密钥无效、权限不足，或用户令牌签名/过期时间/签发方校验未通过。",
    "bad_request": "请求参数不合法。",
    "unsupported": "当前后端不支持这个操作。",
    "backend_error": "上游知识后端返回错误或暂时不可达。",
    "upstream_unavailable": "上游服务连接失败或超时。",
}
MODE_EXPLANATIONS: dict[str, str] = {
    "off": "当前网关为 off 模式：忽略用户令牌，所有请求只按服务密钥处理，不做权限判定。",
    "shadow": "当前网关为 shadow 模式：网关不会按用户过滤知识库或拦截请求，只记录日志与访问记录；查看不同身份的权限差别请看下方权限服务判定矩阵。",
    "enforce": "当前网关为 enforce 模式：对启用用户权限的后端强制按用户令牌鉴权，无权返回 404，缺令牌访问受保护后端返回 401。",
}
PRESET_SUMMARY_TTL_SECONDS = 60.0
UPSTREAM_ERRORS = (httpx.HTTPError, ValueError, TypeError, KeyError, RuntimeError)


@dataclass(frozen=True)
class Session:
    mode: str  # "user" or "anonymous"
    username: str | None
    label: str
    token: str | None
    expires_at: int | None  # unix epoch seconds
    until: float  # monotonic deadline


def _endpoint(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}{path}"


def _extract_jwt_exp(token: str) -> int | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1]
    padding = "=" * (-len(payload) % 4)
    try:
        decoded = json.loads(base64.urlsafe_b64decode(payload + padding).decode("utf-8"))
    except ValueError:
        return None
    exp = decoded.get("exp")
    return int(exp) if isinstance(exp, (int, float)) else None


def _iso_utc(epoch: int | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _explain_error(status_code: int, code: str | None) -> str:
    if code and code in ERROR_EXPLANATIONS:
        return ERROR_EXPLANATIONS[code]
    if 200 <= status_code < 300:
        return "请求成功。"
    if status_code == 401:
        return "认证失败（HTTP 401）：请检查服务密钥或用户令牌是否有效。"
    if status_code == 403:
        return "请求被拒绝（HTTP 403）：当前身份或服务密钥缺少所需权限。"
    if status_code == 404:
        return "未找到资源（HTTP 404）：资源不存在，或当前用户无权限访问。"
    if status_code == 503:
        return "服务暂时不可用（HTTP 503）：权限服务或知识后端异常。"
    return f"请求返回 HTTP {status_code}。"


def _parse_gateway_error(response: httpx.Response) -> tuple[str | None, str | None, Any]:
    try:
        body = response.json()
    except ValueError:
        return None, response.text[:300] if response.text else None, None
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err = body["error"]
        return (
            str(err.get("code")) if err.get("code") is not None else None,
            str(err.get("message")) if err.get("message") is not None else None,
            body,
        )
    return None, None, body


def _build_curl(
    gateway_url: str,
    method: str,
    path: str,
    *,
    with_user_token: bool,
    user_token_header: str,
    json_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base = (gateway_url or "http://kb-gateway:8080").rstrip("/")  # NOSONAR(S5332) deployment-internal address
    url = f"{base}{path}"
    parts = [f"curl -X {method} '{url}'"]
    parts.append("  -H 'Authorization: Bearer ****'")
    headers_doc = [
        {"name": "Authorization", "value": "Bearer <SERVICE_KEY>", "note": "调用方服务密钥（仅保留在服务端）"}
    ]
    if with_user_token:
        parts.append(f"  -H '{user_token_header}: Bearer ****'")
        headers_doc.append(
            {
                "name": user_token_header,
                "value": "Bearer <USER_ACCESS_TOKEN>",
                "note": "平台 auth-server 签发的终端用户 access JWT",
            }
        )
    if json_body is not None:
        parts.append("  -H 'Content-Type: application/json'")
        encoded = json.dumps(json_body, ensure_ascii=False).replace("'", "'\"'\"'")
        parts.append(f"  -d '{encoded}'")
    command = " \\\n".join(parts)
    return {
        "command": command,
        "headers": headers_doc,
        "note": (
            f"已附加 {user_token_header} 请求头，按当前登录用户身份调用 kb-gateway。"
            if with_user_token
            else f"当前未附加 {user_token_header}，模拟尚未改造的调用方；改造时需加上该请求头。"
        ),
    }


def _session_view(session: Session | None) -> dict[str, Any]:
    if session is None:
        return {
            "authenticated": False,
            "mode": "anonymous",
            "username": None,
            "label": "不带用户令牌",
            "expires_at": None,
        }
    return {
        "authenticated": session.mode == "user",
        "mode": session.mode,
        "username": session.username,
        "label": session.label,
        "expires_at": _iso_utc(session.expires_at),
    }


def _format_access_log_decision(row: dict[str, Any]) -> str:
    decision = row.get("decision")
    if decision is True:
        return "允许"
    if decision is False:
        return "拒绝"
    result_count = row.get("result_count")
    if isinstance(result_count, int):
        return f"结果 {result_count} 个库"
    return "-"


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


class ConsoleRuntime:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self.transport = transport
        self.backends_manifest: dict[str, BackendManifestEntry] = load_backends_manifest(settings.backends_file)
        accounts, accounts_error = load_preset_accounts(settings.preset_accounts_file)
        self.preset_accounts: dict[str, PresetAccount] = {acc.username: acc for acc in accounts}
        self.preset_accounts_error: str | None = accounts_error
        self.sessions: dict[str, Session] = {}
        self.last_gateway_mode: str | None = None
        self.backend_types: dict[str, str | None] = {}
        self._preset_summary_cache: tuple[float, dict[str, Any]] | None = None

    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self.transport,
            trust_env=False,
            timeout=self.settings.request_timeout,
        )

    def admin_configured(self) -> bool:
        return bool(self.settings.authz_url and self.settings.authz_admin_key.get_secret_value())

    def authz_admin_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.settings.authz_admin_key.get_secret_value()}"}

    def gateway_headers(self, session: Session | None, *, request_id: str | None = None) -> dict[str, str]:
        key = self.settings.gateway_key.get_secret_value()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if session and session.mode == "user" and session.token:
            headers[self.settings.user_token_header] = f"Bearer {session.token}"
        if request_id:
            headers["X-Request-Id"] = request_id
        return headers

    def get_session(self, request: Request) -> Session | None:
        sid = request.cookies.get(SESSION_COOKIE)
        if not sid:
            return None
        session = self.sessions.get(sid)
        if session is None:
            return None
        if session.until <= monotonic():
            self.sessions.pop(sid, None)
            return None
        return session

    def set_session(self, request: Request, response: Response, session: Session, ttl: int) -> None:
        now = monotonic()
        for expired in [sid for sid, item in self.sessions.items() if item.until <= now]:
            self.sessions.pop(expired, None)
        old_sid = request.cookies.get(SESSION_COOKIE)
        if old_sid:
            self.sessions.pop(old_sid, None)
        if len(self.sessions) >= self.settings.max_sessions:
            self.sessions.pop(next(iter(self.sessions)), None)
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = session
        response.set_cookie(SESSION_COOKIE, sid, max_age=ttl, httponly=True, samesite="strict")

    def require_gateway_configured(self) -> None:
        if not self.settings.gateway_url or not self.settings.gateway_key.get_secret_value():
            raise HTTPException(503, "未配置 kb-gateway 地址或服务密钥。")

    async def current_gateway_mode(self) -> str | None:
        if self.last_gateway_mode:
            return self.last_gateway_mode
        if not self.settings.gateway_url:
            return None
        try:
            async with self.http() as client:
                resp = await client.get(_endpoint(self.settings.gateway_url, "/healthz"))
            if resp.status_code == 200:
                mode = resp.json().get("authz_mode")
                if isinstance(mode, str) and mode:
                    self.last_gateway_mode = mode
                    return mode
        except UPSTREAM_ERRORS:
            return None
        return None

    def infer_backend_for_kb(self, kb_id: str | None) -> tuple[str | None, str | None, str | None, bool]:
        if not kb_id:
            return None, None, None, False
        for bid, entry in self.backends_manifest.items():
            if entry.id_prefix and kb_id.startswith(entry.id_prefix):
                btype = self.backend_types.get(bid)
                if btype is None and (bid == "weknora" or entry.id_prefix == "wk_"):
                    btype = "weknora"
                return bid, entry.label, btype, entry.authz
        if kb_id.startswith("wk_"):
            return "weknora", "WeKnora", "weknora", True
        return None, None, None, False

    def backend_info(self, backend_id: str | None) -> tuple[str | None, str | None, bool]:
        if not backend_id:
            return None, None, False
        manifest = self.backends_manifest.get(backend_id)
        label = manifest.label if manifest else backend_id
        btype = self.backend_types.get(backend_id)
        is_weknora = backend_id == "weknora" or (manifest is not None and manifest.id_prefix == "wk_")
        if btype is None and is_weknora:
            btype = "weknora"
        is_authz = manifest.authz if manifest is not None else (btype == "weknora")
        return label, btype, is_authz

    async def fetch_access_logs_by_request_id(self, request_id: str) -> list[dict[str, Any]]:
        if not self.admin_configured() or not request_id:
            return []
        try:
            async with self.http() as client:
                resp = await client.get(
                    _endpoint(self.settings.authz_url, "/admin/v1/access-log"),
                    headers=self.authz_admin_headers(),
                    params={"request_id": request_id, "limit": 50},
                )
            if resp.status_code != 200:
                return []
            data = resp.json()
            raw_items = data.get("items") if isinstance(data, dict) and isinstance(data.get("items"), list) else []
            # access-log is returned newest-first; sort chronologically by id ascending for trace order
            items = [row for row in raw_items if isinstance(row, dict)]
            items.sort(key=lambda row: int(row.get("id") or 0))
            return items
        except UPSTREAM_ERRORS:
            return []

    async def fetch_weknora_kb_catalog(self) -> list[dict[str, str]]:
        """Get full KB list (id + display name) independent of gateway authz mode."""
        kbs_by_id: dict[str, str] = {}

        # 1. Preferred: weknora-adapter /v1/kbs (uses adapter key, unaffected by gateway enforce mode)
        if self.settings.weknora_adapter_url:
            headers = {}
            adapter_key = self.settings.weknora_adapter_key.get_secret_value()
            if adapter_key:
                headers["Authorization"] = f"Bearer {adapter_key}"
            try:
                async with self.http() as client:
                    resp = await client.get(
                        _endpoint(self.settings.weknora_adapter_url, "/v1/kbs"),
                        headers=headers,
                    )
                if resp.status_code == 200:
                    data = resp.json()
                    for item in (data.get("items") or []) if isinstance(data, dict) else []:
                        if isinstance(item, dict) and item.get("id"):
                            kid = str(item["id"])
                            kbs_by_id[kid] = str(item.get("name") or kid)
            except UPSTREAM_ERRORS:
                pass

        # 2. Supplement any KBs seen in authz grants (in case adapter is not configured)
        if not kbs_by_id and self.admin_configured():
            try:
                async with self.http() as client:
                    resp = await client.get(
                        _endpoint(self.settings.authz_url, "/admin/v1/grants"),
                        headers=self.authz_admin_headers(),
                    )
                if resp.status_code == 200 and isinstance(resp.json(), list):
                    for grant in resp.json():
                        if isinstance(grant, dict) and grant.get("resource_type") == "kb" and grant.get("resource_id"):
                            kid = str(grant["resource_id"])
                            kbs_by_id.setdefault(kid, kid)
            except UPSTREAM_ERRORS:
                pass

        return [{"id": kid, "name": kbs_by_id[kid]} for kid in sorted(kbs_by_id.keys())]

    async def get_preset_summaries(self, *, force_refresh: bool = False) -> dict[str, Any]:
        if not self.admin_configured():
            return {
                "configured": False,
                "error": None,
                "kbs": [],
                "accounts": {
                    username: {
                        "username": username,
                        "linked": None,
                        "summary": "未配置，无法预先查看",
                        "accessible_count": None,
                        "total_count": None,
                        "kbs": [],
                    }
                    for username in self.preset_accounts
                },
            }

        now = monotonic()
        if not force_refresh and self._preset_summary_cache is not None:
            expires_at, cached = self._preset_summary_cache
            if now < expires_at:
                return cached

        usernames = list(self.preset_accounts.keys())
        if not usernames:
            result = {"configured": True, "error": None, "kbs": [], "accounts": {}}
            self._preset_summary_cache = (now + PRESET_SUMMARY_TTL_SECONDS, result)
            return result

        kb_catalog = await self.fetch_weknora_kb_catalog()
        linked_users: set[str] = set()
        try:
            async with self.http() as client:
                links_resp = await client.get(
                    _endpoint(self.settings.authz_url, "/admin/v1/links"),
                    headers=self.authz_admin_headers(),
                )
                if links_resp.status_code == 200 and isinstance(links_resp.json(), list):
                    for link in links_resp.json():
                        if isinstance(link, dict) and link.get("platform_user"):
                            linked_users.add(str(link["platform_user"]))

                semaphore = asyncio.Semaphore(12)

                async def explain_one(username: str, kb_id: str) -> tuple[str, str, dict[str, Any]]:
                    async with semaphore:
                        try:
                            resp = await client.get(
                                _endpoint(self.settings.authz_url, "/admin/v1/explain"),
                                headers=self.authz_admin_headers(),
                                params={
                                    "subject": f"user:{username}",
                                    "resource": f"kb:{kb_id}",
                                },
                            )
                            if resp.status_code == 200 and isinstance(resp.json(), dict):
                                return username, kb_id, resp.json()
                        except UPSTREAM_ERRORS:
                            pass
                        return username, kb_id, {}

                tasks = [
                    explain_one(username, kb["id"])
                    for username in usernames
                    for kb in kb_catalog
                ]
                results = await asyncio.gather(*tasks) if tasks else []
        except UPSTREAM_ERRORS:
            return {
                "configured": True,
                "error": "查询权限服务预设账号摘要失败。",
                "kbs": kb_catalog,
                "accounts": {
                    username: {
                        "username": username,
                        "linked": None,
                        "summary": "权限服务暂时不可达，无法预先查看",
                        "accessible_count": None,
                        "total_count": len(kb_catalog),
                        "kbs": [],
                    }
                    for username in usernames
                },
            }

        explains_by_user: dict[str, dict[str, dict[str, Any]]] = {u: {} for u in usernames}
        for username, kb_id, payload in results:
            explains_by_user[username][kb_id] = payload

        accounts_out = {
            username: summarize_account_from_explains(
                username,
                linked=username in linked_users,
                kb_catalog=kb_catalog,
                explain_by_kb=explains_by_user[username],
            )
            for username in usernames
        }
        payload_out = {
            "configured": True,
            "error": None,
            "kbs": kb_catalog,
            "accounts": accounts_out,
        }
        self._preset_summary_cache = (monotonic() + PRESET_SUMMARY_TTL_SECONDS, payload_out)
        return payload_out

    async def gateway_call(
        self,
        method: str,
        path: str,
        *,
        session: Session | None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.require_gateway_configured()
        with_user = bool(session and session.mode == "user" and session.token)
        request_id = f"console-{uuid4().hex[:16]}"
        curl_info = _build_curl(
            self.settings.gateway_url,
            method,
            path,
            with_user_token=with_user,
            user_token_header=self.settings.user_token_header,
            json_body=json_body,
        )
        url = self.settings.gateway_url.rstrip("/") + path
        try:
            async with self.http() as client:
                resp = await client.request(
                    method,
                    url,
                    headers=self.gateway_headers(session, request_id=request_id),
                    params=params,
                    json=json_body,
                )
        except httpx.HTTPError:
            return {
                "ok": False,
                "status": 502,
                "request_id": request_id,
                "error_code": "upstream_unavailable",
                "error_message": "无法连接 kb-gateway",
                "explanation": _explain_error(502, "upstream_unavailable"),
                "data": None,
                "curl": curl_info,
            }
        code, message, body = _parse_gateway_error(resp)
        ok = 200 <= resp.status_code < 300
        return {
            "ok": ok,
            "status": resp.status_code,
            "request_id": resp.headers.get("x-request-id") or request_id,
            "error_code": None if ok else code,
            "error_message": None if ok else message,
            "explanation": _explain_error(resp.status_code, None if ok else code),
            "data": body if ok else None,
            "curl": curl_info,
        }


class LoginBody(BaseModel):
    preset: str | None = Field(default=None, max_length=128)
    username: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, max_length=256)
    anonymous: bool = False


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=300)
    kb_id: str | None = Field(default=None, max_length=256)
    top_k: int = Field(default=8, ge=1, le=50)


class WriteTestBody(BaseModel):
    confirm: bool = False


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    cfg = settings or Settings()
    runtime = ConsoleRuntime(cfg, transport=transport)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.runtime = runtime
        yield

    app = FastAPI(title="authz-console", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=cfg.normalized_allowed_hosts())

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "请求参数无效。"}, status_code=422)

    @app.middleware("http")
    async def _browser_security(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.headers.get("X-Console-Request") != "1":
            response: Response = JSONResponse({"detail": "不允许此请求。"}, status_code=403)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; "
            "connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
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
        index_file = static_dir / "index.html"
        if not index_file.is_file():
            raise HTTPException(503, "前端静态产物不存在，请先构建前端或设置 CONSOLE_STATIC_DIR。")
        return FileResponse(index_file)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/identity")
    async def get_identity(request: Request) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        session = rt.get_session(request)
        return {
            "current": _session_view(session),
            "auth_configured": bool(rt.settings.auth_server_url),
            "presets": [
                {"username": acc.username, "label": acc.label}
                for acc in rt.preset_accounts.values()
            ],
            "presets_error": rt.preset_accounts_error,
            "presets_summary_configured": rt.admin_configured(),
        }

    @app.get("/api/identity/presets-summary")
    async def get_presets_summary(request: Request, refresh: bool = False) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        return await rt.get_preset_summaries(force_refresh=refresh)

    @app.post("/api/identity/login")
    async def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        gw_mode = await rt.current_gateway_mode()
        if body.anonymous:
            ttl = rt.settings.session_ttl_seconds
            session = Session(
                mode="anonymous",
                username=None,
                label="不带用户令牌",
                token=None,
                expires_at=None,
                until=monotonic() + ttl,
            )
            rt.set_session(request, response, session, ttl)
            return {
                "current": _session_view(session),
                "trace": build_login_trace(mode="anonymous", username=None, ok=True, gateway_mode=gw_mode),
            }

        if not rt.settings.auth_server_url:
            raise HTTPException(503, "未配置 auth-server 地址，无法登录。")

        if body.preset:
            account = rt.preset_accounts.get(body.preset)
            if account is None:
                raise HTTPException(400, "所选预设账号不存在。")
            username = account.username
            password = account.password
            label = account.label
        else:
            username = (body.username or "").strip()
            password = body.password or ""
            if not username or not password:
                raise HTTPException(400, "请输入用户名和密码。")
            label = username

        try:
            async with rt.http() as client:
                token_resp = await client.post(
                    _endpoint(rt.settings.auth_server_url, "/token"),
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
            expires_in = int(payload.get("expires_in", rt.settings.session_ttl_seconds))
        except (ValueError, KeyError, TypeError):
            raise HTTPException(502, "认证服务返回的令牌格式无效。") from None

        ttl = max(1, min(rt.settings.session_ttl_seconds, expires_in))
        exp = _extract_jwt_exp(token) or int(time()) + expires_in
        session = Session(
            mode="user",
            username=username,
            label=label,
            token=token,
            expires_at=exp,
            until=monotonic() + ttl,
        )
        rt.set_session(request, response, session, ttl)
        return {
            "current": _session_view(session),
            "trace": build_login_trace(mode="user", username=username, ok=True, gateway_mode=gw_mode),
        }

    @app.get("/api/status")
    async def status(request: Request) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime

        gateway_info: dict[str, Any] = {
            "configured": bool(rt.settings.gateway_url),
            "healthy": False,
            "authz_mode": None,
            "mode_explanation": "未配置 kb-gateway 地址。",
            "backends": {},
        }
        if rt.settings.gateway_url:
            try:
                async with rt.http() as client:
                    resp = await client.get(_endpoint(rt.settings.gateway_url, "/healthz"))
                if resp.status_code == 200:
                    data = resp.json()
                    mode = data.get("authz_mode")
                    if isinstance(mode, str) and mode:
                        rt.last_gateway_mode = mode
                    gateway_info = {
                        "configured": True,
                        "healthy": data.get("status") == "ok",
                        "authz_mode": mode,
                        "mode_explanation": MODE_EXPLANATIONS.get(
                            str(mode),
                            "无法识别网关的 authz_mode（请确认 kb-gateway 版本已输出该字段）。",
                        ),
                        "backends": data.get("backends") if isinstance(data.get("backends"), dict) else {},
                    }
                else:
                    gateway_info["mode_explanation"] = f"kb-gateway 健康检查返回 HTTP {resp.status_code}。"
            except UPSTREAM_ERRORS:
                gateway_info["mode_explanation"] = "无法连接 kb-gateway。"

        authz_info: dict[str, Any] = {
            "configured": bool(rt.settings.authz_url),
            "access_key_configured": bool(rt.settings.authz_access_key.get_secret_value()),
            "admin_key_configured": bool(rt.settings.authz_admin_key.get_secret_value()),
            "healthy": False,
        }
        if rt.settings.authz_url:
            try:
                async with rt.http() as client:
                    resp = await client.get(_endpoint(rt.settings.authz_url, "/healthz"))
                authz_info["healthy"] = resp.status_code == 200 and resp.json().get("status") == "ok"
            except UPSTREAM_ERRORS:
                authz_info["healthy"] = False

        sync_info: dict[str, Any] = {
            "configured": bool(rt.settings.weknora_adapter_url),
            "available": False,
            "enabled": None,
            "finished_at": None,
            "differences": None,
            "total": None,
            "matched": None,
            "error": None,
        }
        if rt.settings.weknora_adapter_url:
            headers = {}
            adapter_key = rt.settings.weknora_adapter_key.get_secret_value()
            if adapter_key:
                headers["Authorization"] = f"Bearer {adapter_key}"
            try:
                async with rt.http() as client:
                    resp = await client.get(
                        _endpoint(rt.settings.weknora_adapter_url, "/v1/authz-sync/status"),
                        headers=headers,
                    )
                if resp.status_code == 200:
                    data = resp.json()
                    latest = data.get("latest") or {}
                    comparison = latest.get("comparison") or {}
                    sync_info = {
                        "configured": True,
                        "available": True,
                        "enabled": data.get("enabled") is True,
                        "finished_at": latest.get("finished_at"),
                        "differences": comparison.get("differences"),
                        "total": comparison.get("total"),
                        "matched": comparison.get("matched"),
                        "error": latest.get("error"),
                    }
            except UPSTREAM_ERRORS:
                sync_info["available"] = False

        return {
            "gateway": gateway_info,
            "authz": authz_info,
            "sync": sync_info,
            "manifest_configured": bool(rt.settings.backends_file),
            "access_log_configured": bool(rt.settings.authz_url and rt.settings.authz_admin_key.get_secret_value()),
        }

    @app.get("/api/backends")
    async def list_backends(request: Request) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        session = rt.get_session(request)
        call = await rt.gateway_call("GET", "/v1/backends", session=session)
        items: list[dict[str, Any]] = []
        if call["ok"] and isinstance(call["data"], dict):
            for row in call["data"].get("items") or []:
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                bid = str(row["id"])
                manifest = rt.backends_manifest.get(bid)
                btype = str(row["type"]) if row.get("type") else None
                rt.backend_types[bid] = btype
                items.append(
                    {
                        "id": bid,
                        "label": str(row.get("label") or (manifest.label if manifest else bid)),
                        "service_name": (
                            manifest.service_name
                            if manifest is not None
                            else resolve_backend_service_name(bid)
                        ),
                        "type": row.get("type"),
                        "healthy": bool(row.get("healthy")),
                        "error": row.get("error"),
                        "authz": manifest.authz if manifest is not None else False,
                        "authz_known": manifest is not None,
                        "id_prefix": manifest.id_prefix if manifest is not None else "",
                    }
                )
        elif rt.backends_manifest:
            for manifest in rt.backends_manifest.values():
                items.append(
                    {
                        "id": manifest.id,
                        "label": manifest.label,
                        "service_name": manifest.service_name,
                        "type": None,
                        "healthy": False,
                        "error": call["error_message"],
                        "authz": manifest.authz,
                        "authz_known": True,
                        "id_prefix": manifest.id_prefix,
                    }
                )
        return {
            "items": items,
            "call": {k: v for k, v in call.items() if k not in {"data", "curl"}},
        }

    @app.get("/api/backends/{backend_id}/overview")
    async def backend_overview(backend_id: str, request: Request) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        session = rt.get_session(request)
        manifest = rt.backends_manifest.get(backend_id)
        is_authz = manifest.authz if manifest is not None else False

        def belongs(kb: dict[str, Any]) -> bool:
            backend_ref = kb.get("backend")
            if isinstance(backend_ref, dict) and backend_ref.get("id"):
                return str(backend_ref["id"]) == backend_id
            if manifest and manifest.id_prefix:
                return str(kb.get("id") or "").startswith(manifest.id_prefix)
            return False

        user_call = await rt.gateway_call("GET", "/v1/kbs", session=session)
        visible_kbs: list[dict[str, Any]] = []
        unavailable_info: dict[str, Any] | None = None
        if user_call["ok"] and isinstance(user_call["data"], dict):
            visible_kbs = [
                kb for kb in (user_call["data"].get("items") or []) if isinstance(kb, dict) and belongs(kb)
            ]
            for entry in user_call["data"].get("unavailable_backends") or []:
                if isinstance(entry, dict) and str(entry.get("id")) == backend_id:
                    unavailable_info = entry
                    break

        matrix: dict[str, Any] = {
            "applicable": is_authz,
            "configured": bool(rt.settings.authz_url and rt.settings.authz_access_key.get_secret_value()),
            "actions": [{"id": action_id, "label": action_label} for action_id, action_label in MATRIX_ACTIONS],
            "rows": [],
            "note": None,
            "error": None,
        }

        if not is_authz:
            matrix["note"] = "这个后端没有接入用户权限，所有身份看到的都一样。"
        elif not matrix["configured"]:
            matrix["note"] = "未配置权限服务地址或 access 密钥，无法查询判定矩阵。"
        elif not (session and session.mode == "user" and session.username):
            matrix["note"] = "当前为“不带用户令牌”身份；登录后可查看该用户在权限服务中的判定矩阵。"
        else:
            # Fetch full KB list on the server side without end-user token for matrix rows.
            # Under enforce mode, GET /v1/kbs without user token skips authz:true backends;
            # fall back to the current user's visible KBs and explain the scope.
            all_call = await rt.gateway_call("GET", "/v1/kbs", session=None)
            all_kbs: list[dict[str, Any]] = []
            if all_call["ok"] and isinstance(all_call["data"], dict):
                all_kbs = [
                    kb for kb in (all_call["data"].get("items") or []) if isinstance(kb, dict) and belongs(kb)
                ]
            if not all_kbs and is_authz:
                catalog = await rt.fetch_weknora_kb_catalog()
                if catalog:
                    all_kbs = [{"id": item["id"], "name": item["name"]} for item in catalog]
            if not all_kbs and visible_kbs:
                all_kbs = list(visible_kbs)
                matrix["note"] = (
                    "网关处于 enforce 模式，不带用户令牌无法从网关拉取全集；以下矩阵仅覆盖当前用户可见的库。"
                )
            elif not all_kbs:
                matrix["note"] = (
                    "未能拿到该后端的知识库列表（enforce 模式下不带令牌会被跳过，且当前用户未看到任何库）。"
                )

            if all_kbs:
                evaluations = [
                    {
                        "action": {"name": action_id},
                        "resource": {"type": "kb", "id": str(kb["id"])},
                    }
                    for kb in all_kbs
                    for action_id, _ in MATRIX_ACTIONS
                ]
                try:
                    async with rt.http() as client:
                        authz_resp = await client.post(
                            _endpoint(rt.settings.authz_url, "/access/v1/evaluations"),
                            headers={
                                "Authorization": f"Bearer {rt.settings.authz_access_key.get_secret_value()}"
                            },
                            json={
                                "subject": {"type": "user", "id": session.username},
                                "evaluations": evaluations,
                                "context": {
                                    "operation": "console:matrix",
                                    "client": "authz-console",
                                },
                            },
                        )
                    if authz_resp.status_code != 200:
                        matrix["error"] = f"权限服务判定失败（HTTP {authz_resp.status_code}）。"
                    else:
                        decisions = authz_resp.json().get("evaluations") or []
                        if len(decisions) != len(evaluations):
                            matrix["error"] = "权限服务返回的判定数量不匹配。"
                        else:
                            action_count = len(MATRIX_ACTIONS)
                            rows = []
                            for idx, kb in enumerate(all_kbs):
                                slice_decisions = decisions[idx * action_count : (idx + 1) * action_count]
                                perms = {
                                    MATRIX_ACTIONS[i][0]: bool(slice_decisions[i].get("decision"))
                                    for i in range(action_count)
                                }
                                rows.append(
                                    {
                                        "kb_id": str(kb["id"]),
                                        "kb_name": str(kb.get("name") or kb["id"]),
                                        "decisions": perms,
                                    }
                                )
                            matrix["rows"] = rows
                except UPSTREAM_ERRORS:
                    matrix["error"] = "调用权限服务失败或超时。"

        gw_mode = await rt.current_gateway_mode()
        b_label, b_type, b_authz = rt.backend_info(backend_id)
        access_logs = await rt.fetch_access_logs_by_request_id(user_call.get("request_id") or "")
        trace = build_gateway_trace(
            action_title=f"查看后端 {b_label or backend_id} 的知识库",
            method="GET",
            path="/v1/kbs",
            gateway_mode=gw_mode,
            identity=_session_view(session),
            backend_id=backend_id,
            backend_label=b_label,
            backend_type=b_type,
            backend_authz=b_authz,
            http_status=user_call["status"],
            error_code=user_call.get("error_code"),
            unavailable_code=str(unavailable_info.get("code")) if unavailable_info and unavailable_info.get("code") else None,
            access_logs=access_logs,
            admin_configured=rt.admin_configured(),
            request_id=user_call.get("request_id"),
        )

        return {
            "backend_id": backend_id,
            "authz": is_authz,
            "kbs": visible_kbs,
            "unavailable": unavailable_info,
            "call": {k: v for k, v in user_call.items() if k != "data"},
            "matrix": matrix,
            "trace": trace,
        }

    @app.get("/api/kbs/{kb_id}/read")
    async def read_kb(kb_id: str, request: Request) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        session = rt.get_session(request)
        encoded_id = quote(kb_id, safe="")
        detail = await rt.gateway_call("GET", f"/v1/kbs/{encoded_id}", session=session)
        docs = await rt.gateway_call("GET", f"/v1/kbs/{encoded_id}/documents", session=session, params={"limit": 50})
        gw_mode = await rt.current_gateway_mode()
        bid, b_label, b_type, b_authz = rt.infer_backend_for_kb(kb_id)
        identity_view = _session_view(session)
        detail_logs, docs_logs = await asyncio.gather(
            rt.fetch_access_logs_by_request_id(detail.get("request_id") or ""),
            rt.fetch_access_logs_by_request_id(docs.get("request_id") or ""),
        )
        detail_trace = build_gateway_trace(
            action_title="请求 1：库详情",
            request_title="请求 1：库详情",
            method="GET",
            path=f"/v1/kbs/{encoded_id}",
            gateway_mode=gw_mode,
            identity=identity_view,
            backend_id=bid,
            backend_label=b_label,
            backend_type=b_type,
            backend_authz=b_authz,
            http_status=detail["status"],
            error_code=detail.get("error_code"),
            access_logs=detail_logs,
            admin_configured=rt.admin_configured(),
            request_id=detail.get("request_id"),
        )
        docs_trace = build_gateway_trace(
            action_title="请求 2：文档列表",
            request_title="请求 2：文档列表",
            method="GET",
            path=f"/v1/kbs/{encoded_id}/documents",
            gateway_mode=gw_mode,
            identity=identity_view,
            backend_id=bid,
            backend_label=b_label,
            backend_type=b_type,
            backend_authz=b_authz,
            http_status=docs["status"],
            error_code=docs.get("error_code"),
            access_logs=docs_logs,
            admin_configured=rt.admin_configured(),
            request_id=docs.get("request_id"),
            start_from_gateway=True,
        )
        trace = merge_traces(
            action_title=f"读取知识库 {kb_id}",
            traces=[detail_trace, docs_trace],
        )
        return {
            "kb_id": kb_id,
            "identity": identity_view,
            "executed_at": datetime.now(timezone.utc).isoformat(),
            "detail": detail,
            "documents": docs,
            "trace": trace,
        }

    @app.post("/api/search")
    async def search_kbs(body: SearchBody, request: Request) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        session = rt.get_session(request)
        query = body.query.strip()
        if not query:
            raise HTTPException(400, "请输入检索问题。")
        payload: dict[str, Any] = {"query": query, "top_k": body.top_k}
        if body.kb_id:
            payload["kb_ids"] = [body.kb_id]
        result = await rt.gateway_call("POST", "/v1/search", session=session, json_body=payload)
        identity_view = _session_view(session)
        gw_mode = await rt.current_gateway_mode()
        bid, b_label, b_type, b_authz = rt.infer_backend_for_kb(body.kb_id)
        logs = await rt.fetch_access_logs_by_request_id(result.get("request_id") or "")
        unavail_code = None
        if result["ok"] and isinstance(result.get("data"), dict):
            unavail = result["data"].get("unavailable_backends") or []
            if bid:
                for entry in unavail:
                    if isinstance(entry, dict) and str(entry.get("id")) == bid and entry.get("code"):
                        unavail_code = str(entry["code"])
                        break
        result["identity"] = identity_view
        result["executed_at"] = datetime.now(timezone.utc).isoformat()
        result["trace"] = build_gateway_trace(
            action_title=f"检索知识库 {body.kb_id}" if body.kb_id else "全库检索",
            method="POST",
            path="/v1/search",
            gateway_mode=gw_mode,
            identity=identity_view,
            backend_id=bid,
            backend_label=b_label,
            backend_type=b_type,
            backend_authz=b_authz,
            http_status=result["status"],
            error_code=result.get("error_code"),
            unavailable_code=unavail_code,
            access_logs=logs,
            admin_configured=rt.admin_configured(),
            request_id=result.get("request_id"),
        )
        return result

    @app.post("/api/kbs/{kb_id}/write-test")
    async def write_test(kb_id: str, body: WriteTestBody, request: Request) -> dict[str, Any]:
        if not body.confirm:
            raise HTTPException(400, "请先确认后再执行写入测试。")
        rt: ConsoleRuntime = request.app.state.runtime
        session = rt.get_session(request)
        encoded_id = quote(kb_id, safe="")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        upload_payload = {
            "title": f"authz-console-test-{stamp}",
            "text": f"权限验收测试文档（{stamp}），创建后会立刻删除。",
        }
        upload = await rt.gateway_call(
            "POST",
            f"/v1/kbs/{encoded_id}/documents/text",
            session=session,
            json_body=upload_payload,
        )
        doc_id = None
        if upload["ok"] and isinstance(upload["data"], dict):
            raw_id = upload["data"].get("id") or upload["data"].get("doc_id")
            if raw_id:
                doc_id = str(raw_id)

        delete_result: dict[str, Any] | None = None
        if upload["ok"] and doc_id:
            delete_result = await rt.gateway_call(
                "DELETE",
                f"/v1/documents/{quote(doc_id, safe='')}",
                session=session,
            )
        elif upload["ok"]:
            delete_result = {
                "ok": False,
                "status": 500,
                "error_code": "missing_doc_id",
                "error_message": "上传成功但返回体未包含文档 ID，无法自动删除。",
                "explanation": "上传成功但响应里没有文档 ID，请手动检查该知识库。",
                "data": None,
                "curl": None,
            }

        identity_view = _session_view(session)
        gw_mode = await rt.current_gateway_mode()
        bid, b_label, b_type, b_authz = rt.infer_backend_for_kb(kb_id)
        upload_logs = await rt.fetch_access_logs_by_request_id(upload.get("request_id") or "")
        traces = [
            build_gateway_trace(
                action_title="请求 1：上传测试文档",
                request_title="请求 1：上传测试文档",
                method="POST",
                path=f"/v1/kbs/{encoded_id}/documents/text",
                gateway_mode=gw_mode,
                identity=identity_view,
                backend_id=bid,
                backend_label=b_label,
                backend_type=b_type,
                backend_authz=b_authz,
                http_status=upload["status"],
                error_code=upload.get("error_code"),
                access_logs=upload_logs,
                admin_configured=rt.admin_configured(),
                request_id=upload.get("request_id"),
            )
        ]
        delete_req_id = delete_result.get("request_id") if delete_result else None
        if delete_result and delete_req_id:
            delete_logs = await rt.fetch_access_logs_by_request_id(delete_req_id)
            traces.append(
                build_gateway_trace(
                    action_title="请求 2：删除测试文档",
                    request_title="请求 2：删除测试文档",
                    method="DELETE",
                    path=f"/v1/documents/{quote(doc_id or '', safe='')}",
                    gateway_mode=gw_mode,
                    identity=identity_view,
                    backend_id=bid,
                    backend_label=b_label,
                    backend_type=b_type,
                    backend_authz=b_authz,
                    http_status=delete_result["status"],
                    error_code=delete_result.get("error_code"),
                    access_logs=delete_logs,
                    admin_configured=rt.admin_configured(),
                    request_id=delete_result.get("request_id"),
                    start_from_gateway=True,
                )
            )
        trace = merge_traces(action_title=f"写入并删除测试文档（{kb_id}）", traces=traces)

        return {
            "kb_id": kb_id,
            "doc_id": doc_id,
            "identity": identity_view,
            "executed_at": datetime.now(timezone.utc).isoformat(),
            "upload": upload,
            "delete": delete_result,
            "trace": trace,
        }

    @app.get("/api/access-log")
    async def access_log(
        request: Request,
        only_current_user: bool = False,
        only_unauthenticated: bool = False,
        limit: int = Query(default=20, ge=1, le=50),
    ) -> dict[str, Any]:
        rt: ConsoleRuntime = request.app.state.runtime
        if not rt.settings.authz_url or not rt.settings.authz_admin_key.get_secret_value():
            return {"configured": False, "items": [], "note": "未配置权限服务地址或 admin 密钥。"}

        params: dict[str, Any] = {"limit": limit, "exclude_operation": "sync:compare"}
        if only_unauthenticated:
            params["endpoint"] = "unauthenticated"
        elif only_current_user:
            session = rt.get_session(request)
            if not (session and session.mode == "user" and session.username):
                return {"configured": True, "items": [], "note": "当前未登录用户，无法按当前用户过滤。"}
            params["subject"] = session.username

        try:
            async with rt.http() as client:
                resp = await client.get(
                    _endpoint(rt.settings.authz_url, "/admin/v1/access-log"),
                    headers={"Authorization": f"Bearer {rt.settings.authz_admin_key.get_secret_value()}"},
                    params=params,
                )
        except httpx.HTTPError:
            return {"configured": True, "items": [], "error": "无法连接权限服务。"}

        if resp.status_code != 200:
            return {"configured": True, "items": [], "error": f"查询访问记录失败（HTTP {resp.status_code}）。"}
        data = resp.json()
        raw_items = data.get("items") if isinstance(data, dict) and isinstance(data.get("items"), list) else []
        items = [
            {
                **row,
                "decision_label": _format_access_log_decision(row),
                "created_at_local": _format_local_timestamp(row.get("created_at")),
            }
            for row in raw_items
            if isinstance(row, dict)
        ]
        return {
            "configured": True,
            "items": items,
            "note": None,
            "error": None,
        }

    return app
