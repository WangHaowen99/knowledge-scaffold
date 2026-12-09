"""kb-auth: who the person in the browser is.

The edge (nginx) asks ``/auth/verify`` before it forwards any request to Swarm
(``auth_request``). A logged-in browser gets back a short-lived *identity
assertion*: a JWT signed with this service's Ed25519 key, audience ``swarm``.
The edge forwards it to Swarm in ``X-Identity-Assertion`` and drops whatever
the client sent under that name; Swarm verifies it against
``/.well-known/jwks.json``. Nothing downstream trusts a plain header.

The user name and password are checked by the platform's auth-server
(``directory.py``); kb-auth keeps no user list. The browser gets an
HMAC-signed, HttpOnly session cookie that also carries auth-server's refresh
token, which is traded in again every ``recheck_s`` so a deleted user or a
changed password ends the session. Replacing this service with an enterprise
identity provider only has to keep the assertion: issuer, audience and claims
(see ``contracts/swarm-trust/v1``).
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import __version__
from .directory import ActionRefused, AuthServer, Capabilities, LoginRefused, Unavailable, User
from .jws import SigningKey, b64url, b64url_decode

logger = logging.getLogger("kb_auth")

COOKIE = "kbs_session"
CREDENTIAL_POLICY_HINT = "至少 8 位，需同时包含大写字母、小写字母、数字、特殊字符中的至少 3 类，且不能包含用户名。"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KBAUTH_")

    # the platform's auth-server (ks-auth): who may log in, with which password and role
    auth_server_url: str = "http://ks-auth:5056"  # NOSONAR(S5332) deployment-internal address
    auth_server_admin_token: str = ""
    auth_server_timeout_s: float = 5.0
    # optional: notify ks-authz to sync platform users right after registration/setup
    authz_url: str = ""
    authz_sync_key: str = ""
    # auth-server has no tenants: every user belongs to this one
    tenant: str = "default"
    # the roles an auth-server admin gets in the assertion (comma separated)
    admin_roles: str = "kb-admin,swarm-admin"
    # how often a session is checked again at auth-server, and how long a checked session outlives an outage
    recheck_s: int = 60
    outage_grace_s: int = 300
    state_dir: str = "/data"
    issuer: str = "kb-auth"
    audience: str = "swarm"
    session_ttl_s: int = 12 * 3600
    assertion_ttl_s: int = 300
    # Secure cookies need https at the edge; plain-http test stacks turn it off
    secure_cookie: bool = True
    max_failures: int = 5
    failure_window_s: int = 300


class _Failures:
    """Failed logins per user name in a sliding window (in memory: a restart forgets them)."""

    def __init__(self, limit: int, window_s: int) -> None:
        self.limit, self.window_s = limit, window_s
        self._seen: dict[str, deque[float]] = defaultdict(deque)

    def blocked(self, name: str, now: float) -> bool:
        seen = self._seen[name]
        while seen and seen[0] < now - self.window_s:
            seen.popleft()
        return len(seen) >= self.limit

    def add(self, name: str, now: float) -> None:
        self._seen[name].append(now)

    def clear(self, name: str) -> None:
        self._seen.pop(name, None)


class Sessions:
    """Stateless session cookies: ``b64(json).b64(hmac)``; logout revokes the cookie's nonce."""

    def __init__(self, key: bytes, ttl_s: int) -> None:
        self.key, self.ttl_s = key, ttl_s
        self._revoked: dict[str, float] = {}

    def issue(self, user_id: str, refresh_token: str, now: float) -> str:
        body = b64url(json.dumps({"u": user_id, "rt": refresh_token, "iat": int(now), "exp": int(now) + self.ttl_s,
                                  "n": secrets.token_urlsafe(12)}, separators=(",", ":")).encode())
        return body + "." + b64url(hmac.new(self.key, body.encode(), hashlib.sha256).digest())

    def read(self, cookie: str | None, now: float) -> dict | None:
        body, _, sig = (cookie or "").partition(".")
        if not body or not sig:
            return None
        expected = b64url(hmac.new(self.key, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        try:
            data = json.loads(b64url_decode(body))
        except ValueError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("exp"), int) or data["exp"] < now:
            return None
        if data.get("n") in self._revoked:
            return None
        return data

    def revoke(self, data: dict, now: float) -> None:
        self._revoked = {n: exp for n, exp in self._revoked.items() if exp >= now}
        self._revoked[str(data.get("n"))] = float(data.get("exp") or now)


class Checked:
    """The last answer auth-server gave for each session (by cookie nonce), in memory and bounded."""

    LIMIT = 10000

    def __init__(self) -> None:
        self._items: OrderedDict[str, tuple[float, User]] = OrderedDict()

    def get(self, nonce: str) -> tuple[float, User] | None:
        return self._items.get(nonce)

    def put(self, nonce: str, at: float, user: User) -> None:
        self._items[nonce] = (at, user)
        self._items.move_to_end(nonce)
        while len(self._items) > self.LIMIT:
            self._items.popitem(last=False)

    def drop(self, nonce: str) -> None:
        self._items.pop(nonce, None)


def _secret(path: Path) -> bytes:
    if path.exists():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(value)
    return value


def _safe_next(target: str | None) -> str:
    """Only same-site paths: an open redirect would hand the session to another site."""
    if not target or "\\" in target:
        return "/"
    same_site = target.startswith("/") and not target.startswith("//")
    return target if same_site else "/"


def assertion_claims(user: User, settings: Settings, now: float) -> dict:
    return {
        "iss": settings.issuer, "aud": settings.audience, "sub": user.id, "name": user.name,
        "tenant": user.tenant, "groups": list(user.groups), "roles": list(user.roles),
        "iat": int(now), "exp": int(now) + settings.assertion_ttl_s, "jti": uuid.uuid4().hex,
    }


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else "unknown"


def _pw_input(name: str, placeholder: str, autocomplete: str, *, required: bool = True) -> str:
    req = " required" if required else ""
    return (
        '<div class="pw-wrap">'
        f'<input name="{name}" type="password" autocomplete="{autocomplete}" '
        f'placeholder="{html.escape(placeholder, quote=True)}"{req}>'
        '<button type="button" class="pw-toggle" data-toggle-pw>显示</button>'
        "</div>"
    )


def _render_card(
    template: str,
    *,
    title: str,
    heading: str,
    form_html: str,
    subtitle: str = "",
    notice: str = "",
    error: str = "",
    footer_html: str = "",
    status: int = 200,
) -> HTMLResponse:
    subtitle_html = f'<p class="subtitle">{html.escape(subtitle)}</p>' if subtitle else ""
    notice_html = f'<p class="alert notice">{html.escape(notice)}</p>' if notice else ""
    error_html = f'<p class="alert error">{html.escape(error)}</p>' if error else ""
    body = (
        template.replace("{{title}}", html.escape(title))
        .replace("{{heading}}", html.escape(heading))
        .replace("{{subtitle_html}}", subtitle_html)
        .replace("{{notice_html}}", notice_html)
        .replace("{{error_html}}", error_html)
        .replace("{{form_html}}", form_html)
        .replace("{{footer_html}}", footer_html)
    )
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def create_app(
    settings: Settings | None = None,
    *,
    clock=time.time,
    directory: AuthServer | None = None,
    sync_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = settings or Settings()
    authz_url = (settings.authz_url or os.environ.get("AUTHZ_ADMIN_AUTHZ_URL", "")).strip()
    authz_sync_key = (settings.authz_sync_key or os.environ.get("AUTHZ_ADMIN_AUTHZ_ADMIN_KEY", "")).strip()
    state = Path(settings.state_dir)
    signing = SigningKey.load_or_create(state / "assertion-signing.pem")
    sessions = Sessions(_secret(state / "cookie.key"), settings.session_ttl_s)
    admin_roles = tuple(role.strip() for role in settings.admin_roles.split(",") if role.strip())
    directory = directory or AuthServer(
        settings.auth_server_url,
        tenant=settings.tenant,
        admin_roles=admin_roles,
        admin_token=settings.auth_server_admin_token,
        timeout_s=settings.auth_server_timeout_s,
    )
    authz_sync_client = (
        httpx.AsyncClient(
            base_url=authz_url.rstrip("/"),
            timeout=3.0,
            transport=sync_transport,
            trust_env=False,
        )
        if authz_url and authz_sync_key
        else None
    )
    checked = Checked()
    failures = _Failures(settings.max_failures, settings.failure_window_s)
    page = resources.files("kb_auth").joinpath("login.html").read_text(encoding="utf-8")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await directory.close()
        if authz_sync_client is not None:
            await authz_sync_client.aclose()

    app = FastAPI(title="kb-auth", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)

    async def trigger_platform_sync() -> None:
        if authz_sync_client is None:
            return
        try:
            await authz_sync_client.post(
                "/admin/v1/sync/platform-users",
                headers={"Authorization": f"Bearer {authz_sync_key}"},
            )
        except httpx.HTTPError as exc:
            logger.debug("authz platform-user sync trigger failed: %s", exc)

    async def read_capabilities() -> Capabilities:
        try:
            return await directory.capabilities()
        except Unavailable:
            return Capabilities(registration_enabled=False, needs_setup=False)

    async def current(request: Request) -> tuple[User, dict] | None:
        now = clock()
        data = sessions.read(request.cookies.get(COOKIE), now)
        if not data or not isinstance(data.get("rt"), str):
            return None
        nonce = str(data.get("n"))
        last = checked.get(nonce)
        if last is not None and now - last[0] < settings.recheck_s:
            return last[1], data
        try:
            user = await directory.refresh(data["rt"])
        except Unavailable as exc:
            if last is not None and now - last[0] < settings.outage_grace_s:
                return last[1], data
            logger.warning("auth-server unavailable while checking a session: %s", exc)
            return None
        if user is None or user.id != data.get("u"):
            checked.drop(nonce)
            return None
        checked.put(nonce, now, user)
        return user, data

    def issue_session_redirect(user: User, refresh_token: str, target: str, now: float) -> RedirectResponse:
        cookie = sessions.issue(user.id, refresh_token, now)
        checked.put(str(sessions.read(cookie, now)["n"]), now, user)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(COOKIE, cookie, max_age=settings.session_ttl_s, httponly=True,
                            secure=settings.secure_cookie, samesite="lax", path="/")
        return response

    def login_page(
        next_path: str,
        error: str = "",
        status: int = 200,
        *,
        notice: str = "",
        username: str = "",
        registration_enabled: bool = False,
    ) -> HTMLResponse:
        next_esc = html.escape(next_path, quote=True)
        user_esc = html.escape(username, quote=True)
        form_html = (
            '<form method="post" action="/auth/login">'
            '<div class="field"><label>用户名</label>'
            f'<input name="username" type="text" autocomplete="username" placeholder="请输入用户名" '
            f'value="{user_esc}" required autofocus></div>'
            '<div class="field"><label>密码</label>'
            + _pw_input("password", "请输入密码", "current-password")
            + "</div>"
            f'<input type="hidden" name="next" value="{next_esc}">'
            '<button class="primary" type="submit">登录</button>'
            "</form>"
        )
        links = []
        if registration_enabled:
            reg_href = f"/auth/register?next={quote(next_path, safe='/')}"
            links.append(f'<a href="{html.escape(reg_href, quote=True)}">注册新账号</a>')
        footer_parts = []
        if links:
            links_joined = "".join(links)
            footer_parts.append(f'<div class="links">{links_joined}</div>')
        footer_parts.append('<p class="hint">忘记密码请联系平台管理员在“用户管理”中重置。</p>')
        footer_joined = "".join(footer_parts)
        footer_html = f'<div class="footer">{footer_joined}</div>'
        return _render_card(
            page,
            title="登录",
            heading="登录",
            form_html=form_html,
            notice=notice,
            error=error,
            footer_html=footer_html,
            status=status,
        )

    def register_page(
        next_path: str,
        error: str = "",
        status: int = 200,
        *,
        username: str = "",
        email: str = "",
        disabled: bool = False,
    ) -> HTMLResponse:
        next_esc = html.escape(next_path, quote=True)
        login_href = html.escape(f"/auth/login?next={quote(next_path, safe='/')}", quote=True)
        if disabled:
            form_html = ""
            footer_html = f'<div class="footer"><a href="{login_href}">返回登录</a></div>'
            return _render_card(
                page,
                title="注册账号",
                heading="注册新账号",
                subtitle="当前站点未开放自主注册，请联系管理员创建账号。",
                form_html=form_html,
                error=error,
                footer_html=footer_html,
                status=status,
            )
        user_esc = html.escape(username, quote=True)
        email_esc = html.escape(email, quote=True)
        pw_field = _pw_input("password", "设置登录密码", "new-password")
        confirm_field = _pw_input("confirm_password", "再次输入密码", "new-password")
        form_html = (
            '<form method="post" action="/auth/register">'
            '<div class="field"><label>用户名</label>'
            f'<input name="username" type="text" autocomplete="username" placeholder="3-32 位字母、数字、_ . -" '
            f'value="{user_esc}" required autofocus></div>'
            '<div class="field"><label>邮箱 <span class="optional">（选填，填写与 WeKnora 一致的邮箱可自动关联知识库权限）</span></label>'
            f'<input name="email" type="email" autocomplete="email" placeholder="name@example.com（可留空）" '
            f'value="{email_esc}"></div>'
            f'<div class="field"><label>密码</label>{pw_field}'
            f'<p class="hint">{CREDENTIAL_POLICY_HINT}</p></div>'
            f'<div class="field"><label>确认密码</label>{confirm_field}</div>'
            f'<input type="hidden" name="next" value="{next_esc}">'
            '<button class="primary" type="submit">注册并登录</button>'
            "</form>"
        )
        footer_html = (
            f'<div class="footer"><div class="links"><span>已有账号？</span>'
            f'<a href="{login_href}">直接登录</a></div></div>'
        )
        return _render_card(
            page,
            title="注册新账号",
            heading="注册新账号",
            subtitle="注册后将自动登录平台。",
            form_html=form_html,
            error=error,
            footer_html=footer_html,
            status=status,
        )

    def setup_page(
        error: str = "",
        status: int = 200,
        *,
        username: str = "admin",
        email: str = "",
    ) -> HTMLResponse:
        user_esc = html.escape(username, quote=True)
        email_esc = html.escape(email, quote=True)
        pw_field = _pw_input("password", "设置管理员密码", "new-password")
        confirm_field = _pw_input("confirm_password", "再次输入密码", "new-password")
        form_html = (
            '<form method="post" action="/auth/setup">'
            '<div class="field"><label>管理员用户名</label>'
            f'<input name="username" type="text" autocomplete="username" placeholder="admin" '
            f'value="{user_esc}" required autofocus></div>'
            '<div class="field"><label>邮箱 <span class="optional">（选填）</span></label>'
            f'<input name="email" type="email" autocomplete="email" placeholder="admin@example.com（可留空）" '
            f'value="{email_esc}"></div>'
            f'<div class="field"><label>管理员密码</label>{pw_field}'
            f'<p class="hint">{CREDENTIAL_POLICY_HINT}</p></div>'
            f'<div class="field"><label>确认密码</label>{confirm_field}</div>'
            '<button class="primary" type="submit">创建管理员并登录</button>'
            "</form>"
        )
        footer_html = '<div class="footer"><p class="hint">此页面仅在首次部署且尚未创建管理员时可用，创建完成后自动关闭。</p></div>'
        return _render_card(
            page,
            title="初始化管理员",
            heading="初始化平台管理员",
            subtitle="首次部署尚未创建管理员账号，请设置首个管理员后进入平台。",
            form_html=form_html,
            error=error,
            footer_html=footer_html,
            status=status,
        )

    def password_page(
        username: str,
        *,
        error: str = "",
        notice: str = "",
        status: int = 200,
    ) -> HTMLResponse:
        old_field = _pw_input("old_password", "请输入当前密码", "current-password")
        new_field = _pw_input("new_password", "设置新密码", "new-password")
        confirm_field = _pw_input("confirm_password", "再次输入新密码", "new-password")
        form_html = (
            '<form method="post" action="/auth/password">'
            f'<div class="field"><label>当前密码</label>{old_field}</div>'
            f'<div class="field"><label>新密码</label>{new_field}'
            f'<p class="hint">{CREDENTIAL_POLICY_HINT}</p></div>'
            f'<div class="field"><label>确认新密码</label>{confirm_field}</div>'
            '<button class="primary" type="submit">修改密码</button>'
            "</form>"
        )
        footer_html = '<div class="footer"><a href="/">返回工作台</a></div>'
        return _render_card(
            page,
            title="修改密码",
            heading="修改密码",
            subtitle=f"当前账号：{username}。修改成功后需使用新密码重新登录。",
            form_html=form_html,
            notice=notice,
            error=error,
            footer_html=footer_html,
            status=status,
        )

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok", "version": __version__, "auth_server": settings.auth_server_url}

    @app.get("/.well-known/jwks.json")
    async def jwks() -> dict:
        return signing.jwks()

    @app.get("/auth/capabilities")
    async def auth_capabilities() -> JSONResponse:
        caps = await read_capabilities()
        return JSONResponse(
            {"registration_enabled": caps.registration_enabled, "needs_setup": caps.needs_setup},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/auth/setup")
    async def setup_form() -> Response:
        caps = await read_capabilities()
        if not caps.needs_setup:
            return RedirectResponse("/auth/login", status_code=303)
        return setup_page()

    @app.post("/auth/setup")
    async def setup_submit(
        username: str = Form(""),
        email: str = Form(""),
        password: str = Form(""),
        confirm_password: str = Form(""),
    ) -> Response:
        name = username.strip()
        mail = email.strip()
        if password != confirm_password:
            return setup_page("两次输入的密码不一致", 400, username=name or "admin", email=mail)
        try:
            await directory.setup_admin(name, password, email=mail)
        except ActionRefused as exc:
            if exc.status_code == 409:
                return RedirectResponse("/auth/login", status_code=303)
            return setup_page(str(exc), exc.status_code, username=name or "admin", email=mail)
        except Unavailable as exc:
            logger.warning("auth-server unavailable at setup: %s", exc)
            return setup_page("认证服务暂时不可用，请稍后再试", 503, username=name or "admin", email=mail)
        await trigger_platform_sync()
        try:
            user, refresh_token = await directory.login(name, password)
        except (LoginRefused, Unavailable):
            return RedirectResponse("/auth/login?notice=setup", status_code=303)
        logger.info("initial admin %s created and logged in", user.id)
        return issue_session_redirect(user, refresh_token, "/", clock())

    @app.get("/auth/register")
    async def register_form(next: str = "/") -> Response:  # noqa: A002
        target = _safe_next(next)
        caps = await read_capabilities()
        if caps.needs_setup:
            return RedirectResponse("/auth/setup", status_code=303)
        if not caps.registration_enabled:
            return register_page(target, status=403, disabled=True)
        return register_page(target)

    @app.post("/auth/register")
    async def register_submit(
        request: Request,
        username: str = Form(""),
        email: str = Form(""),
        password: str = Form(""),
        confirm_password: str = Form(""),
        next: str = Form("/"),  # noqa: A002
    ) -> Response:
        target = _safe_next(next)
        name = username.strip()
        mail = email.strip()
        if password != confirm_password:
            return register_page(target, "两次输入的密码不一致", 400, username=name, email=mail)
        try:
            await directory.register(name, password, email=mail, client_ip=_client_ip(request))
        except ActionRefused as exc:
            if exc.status_code == 503:
                return register_page(target, str(exc), 403, disabled=True)
            return register_page(target, str(exc), exc.status_code, username=name, email=mail)
        except Unavailable as exc:
            logger.warning("auth-server unavailable at register: %s", exc)
            return register_page(target, "注册服务暂时不可用，请稍后再试", 503, username=name, email=mail)
        await trigger_platform_sync()
        try:
            user, refresh_token = await directory.login(name, password)
        except (LoginRefused, Unavailable):
            return RedirectResponse(f"/auth/login?next={quote(target, safe='/')}&notice=registered", status_code=303)
        logger.info("registered and logged in %s", user.id)
        return issue_session_redirect(user, refresh_token, target, clock())

    @app.get("/auth/login")
    async def login_form(next: str = "/", notice: str = "") -> Response:  # noqa: A002
        target = _safe_next(next)
        caps = await read_capabilities()
        if caps.needs_setup:
            return RedirectResponse("/auth/setup", status_code=303)
        notice_text = {
            "updated": "密码已修改，请使用新密码重新登录。",
            "registered": "注册成功，请登录。",
            "setup": "管理员已创建，请登录。",
        }.get(notice, "")
        return login_page(target, notice=notice_text, registration_enabled=caps.registration_enabled)

    @app.post("/auth/login")
    async def login(
        username: str = Form(""), password: str = Form(""), next: str = Form("/"),  # noqa: A002
    ) -> Response:
        now = clock()
        name = username.strip()
        target = _safe_next(next)
        caps = await read_capabilities()
        if failures.blocked(name.lower(), now):
            return login_page(
                target, "尝试次数过多，请稍后再试", 429,
                username=name, registration_enabled=caps.registration_enabled,
            )
        try:
            user, refresh_token = await directory.login(name, password)
        except LoginRefused as exc:
            failures.add(name.lower(), now)
            logger.info("login refused for %r", name)
            return login_page(
                target, str(exc), 401,
                username=name, registration_enabled=caps.registration_enabled,
            )
        except Unavailable as exc:
            logger.warning("auth-server unavailable at login: %s", exc)
            return login_page(
                target, "登录服务暂时不可用，请稍后再试", 503,
                username=name, registration_enabled=caps.registration_enabled,
            )
        failures.clear(name.lower())
        logger.info("login %s (%s)", user.id, user.tenant)
        return issue_session_redirect(user, refresh_token, target, now)

    @app.get("/auth/password")
    async def password_form(request: Request) -> Response:
        found = await current(request)
        if found is None:
            return RedirectResponse("/auth/login?next=/auth/password", status_code=303)
        return password_page(found[0].id)

    @app.post("/auth/password")
    async def password_submit(
        request: Request,
        old_password: str = Form(""),
        new_password: str = Form(""),
        confirm_password: str = Form(""),
    ) -> Response:
        found = await current(request)
        if found is None:
            return RedirectResponse("/auth/login?next=/auth/password", status_code=303)
        user, data = found
        if new_password != confirm_password:
            return password_page(user.id, error="两次输入的新密码不一致", status=400)
        try:
            await directory.change_password(user.id, old_password, new_password)
        except ActionRefused as exc:
            return password_page(user.id, error=str(exc), status=exc.status_code)
        except Unavailable as exc:
            logger.warning("auth-server unavailable at change_password: %s", exc)
            return password_page(user.id, error="修改密码服务暂时不可用，请稍后再试", status=503)
        sessions.revoke(data, clock())
        checked.drop(str(data.get("n")))
        response = RedirectResponse("/auth/login?notice=updated", status_code=303)
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.post("/auth/logout")
    async def logout(request: Request) -> Response:
        data = sessions.read(request.cookies.get(COOKIE), clock())
        if data:
            sessions.revoke(data, clock())
            checked.drop(str(data.get("n")))
        response = RedirectResponse("/auth/login", status_code=303)
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/auth/verify")
    async def verify(request: Request) -> Response:
        """Called by the edge for every request; 401 makes the edge send the browser to the login page."""
        found = await current(request)
        if found is None:
            return Response(status_code=401, headers={"Cache-Control": "no-store"})
        user = found[0]
        token = signing.sign(assertion_claims(user, settings, clock()))
        return Response(status_code=204, headers={
            "X-Identity-Assertion": token,
            # for the edge's access log only; Swarm reads the signed assertion
            "X-Auth-User": quote(user.id),
            "Cache-Control": "no-store",
        })

    @app.get("/auth/me")
    async def me(request: Request) -> JSONResponse:
        found = await current(request)
        if found is None:
            return JSONResponse({"error": "not logged in"}, status_code=401)
        user = found[0]
        return JSONResponse({"id": user.id, "name": user.name, "tenant": user.tenant,
                             "groups": list(user.groups), "roles": list(user.roles)})

    return app
