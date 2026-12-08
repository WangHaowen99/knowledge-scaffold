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

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import __version__
from .directory import AuthServer, LoginRefused, Unavailable, User
from .jws import SigningKey, b64url, b64url_decode

logger = logging.getLogger("kb_auth")

COOKIE = "kbs_session"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KBAUTH_")

    # the platform's auth-server (ks-auth): who may log in, with which password and role
    auth_server_url: str = "http://ks-auth:5056"  # NOSONAR(S5332) deployment-internal address
    auth_server_timeout_s: float = 5.0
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


def create_app(settings: Settings | None = None, *, clock=time.time, directory: AuthServer | None = None) -> FastAPI:
    settings = settings or Settings()
    state = Path(settings.state_dir)
    signing = SigningKey.load_or_create(state / "assertion-signing.pem")
    sessions = Sessions(_secret(state / "cookie.key"), settings.session_ttl_s)
    admin_roles = tuple(role.strip() for role in settings.admin_roles.split(",") if role.strip())
    directory = directory or AuthServer(settings.auth_server_url, tenant=settings.tenant, admin_roles=admin_roles,
                                        timeout_s=settings.auth_server_timeout_s)
    checked = Checked()
    failures = _Failures(settings.max_failures, settings.failure_window_s)
    page = resources.files("kb_auth").joinpath("login.html").read_text(encoding="utf-8")

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await directory.close()

    app = FastAPI(title="kb-auth", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)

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

    def login_page(next_path: str, error: str = "", status: int = 200) -> HTMLResponse:
        body = (page.replace("{{next}}", html.escape(next_path, quote=True))
                    .replace("{{error}}", html.escape(error)))
        return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok", "version": __version__, "auth_server": settings.auth_server_url}

    @app.get("/.well-known/jwks.json")
    async def jwks() -> dict:
        return signing.jwks()

    @app.get("/auth/login")
    async def login_form(next: str = "/") -> HTMLResponse:  # noqa: A002  (query parameter name)
        return login_page(_safe_next(next))

    @app.post("/auth/login")
    async def login(
        username: str = Form(""), password: str = Form(""), next: str = Form("/"),  # noqa: A002
    ) -> Response:
        now = clock()
        name = username.strip()
        target = _safe_next(next)
        if failures.blocked(name.lower(), now):
            return login_page(target, "尝试次数过多，请稍后再试", 429)
        try:
            user, refresh_token = await directory.login(name, password)
        except LoginRefused as exc:
            failures.add(name.lower(), now)
            logger.info("login refused for %r", name)
            return login_page(target, str(exc), 401)
        except Unavailable as exc:
            logger.warning("auth-server unavailable at login: %s", exc)
            return login_page(target, "登录服务暂时不可用，请稍后再试", 503)
        failures.clear(name.lower())
        logger.info("login %s (%s)", user.id, user.tenant)
        cookie = sessions.issue(user.id, refresh_token, now)
        checked.put(str(sessions.read(cookie, now)["n"]), now, user)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(COOKIE, cookie, max_age=settings.session_ttl_s, httponly=True,
                            secure=settings.secure_cookie, samesite="lax", path="/")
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
