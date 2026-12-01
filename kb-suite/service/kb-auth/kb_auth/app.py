"""kb-auth: who the person in the browser is.

The edge (nginx) asks ``/auth/verify`` before it forwards any request to Swarm
(``auth_request``). A logged-in browser gets back a short-lived *identity
assertion*: a JWT signed with this service's Ed25519 key, audience ``swarm``.
The edge forwards it to Swarm in ``X-Identity-Assertion`` and drops whatever
the client sent under that name; Swarm verifies it against
``/.well-known/jwks.json``. Nothing downstream trusts a plain header.

The login itself is a user list file (``users.py``) and an HMAC-signed,
HttpOnly session cookie. Replacing this service with an enterprise identity
provider only has to keep the assertion: issuer, audience and claims (see
``contracts/swarm-trust/v1``).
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
from collections import defaultdict, deque
from importlib import resources
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import __version__
from .jws import SigningKey, b64url, b64url_decode
from .users import User, UserFile, check_password

logger = logging.getLogger("kb_auth")

COOKIE = "kbs_session"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KBAUTH_")

    users_file: str = "/etc/kb-auth/users.yaml"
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

    def issue(self, user_id: str, now: float) -> str:
        body = b64url(json.dumps({"u": user_id, "iat": int(now), "exp": int(now) + self.ttl_s,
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


def create_app(settings: Settings | None = None, *, clock=time.time) -> FastAPI:
    settings = settings or Settings()
    state = Path(settings.state_dir)
    signing = SigningKey.load_or_create(state / "assertion-signing.pem")
    sessions = Sessions(_secret(state / "cookie.key"), settings.session_ttl_s)
    users = UserFile(Path(settings.users_file))
    failures = _Failures(settings.max_failures, settings.failure_window_s)
    page = resources.files("kb_auth").joinpath("login.html").read_text(encoding="utf-8")

    app = FastAPI(title="kb-auth", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)

    def current(request: Request) -> tuple[User, dict] | None:
        data = sessions.read(request.cookies.get(COOKIE), clock())
        user = users.get(str(data.get("u"))) if data else None
        return (user, data) if user else None

    def login_page(next_path: str, error: str = "", status: int = 200) -> HTMLResponse:
        body = (page.replace("{{next}}", html.escape(next_path, quote=True))
                    .replace("{{error}}", html.escape(error)))
        return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok", "version": __version__, "users": users.count(), "users_error": users.last_error}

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
        name = username.strip().lower()
        target = _safe_next(next)
        if failures.blocked(name, now):
            return login_page(target, "尝试次数过多，请稍后再试", 429)
        user = users.get(name)
        if user is None or not check_password(password, user.password):
            failures.add(name, now)
            logger.info("login failed for %r", name)
            return login_page(target, "用户名或密码不对", 401)
        failures.clear(name)
        logger.info("login %s (%s)", user.id, user.tenant)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(COOKIE, sessions.issue(user.id, now), max_age=settings.session_ttl_s, httponly=True,
                            secure=settings.secure_cookie, samesite="lax", path="/")
        return response

    @app.post("/auth/logout")
    async def logout(request: Request) -> Response:
        found = current(request)
        if found:
            sessions.revoke(found[1], clock())
        response = RedirectResponse("/auth/login", status_code=303)
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.get("/auth/verify")
    async def verify(request: Request) -> Response:
        """Called by the edge for every request; 401 makes the edge send the browser to the login page."""
        found = current(request)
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
        found = current(request)
        if found is None:
            return JSONResponse({"error": "not logged in"}, status_code=401)
        user = found[0]
        return JSONResponse({"id": user.id, "name": user.name, "tenant": user.tenant,
                             "groups": list(user.groups), "roles": list(user.roles)})

    return app
