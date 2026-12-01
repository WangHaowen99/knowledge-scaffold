import asyncio
import json
import os
import secrets
import stat
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import monotonic

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from scenario import LIBRARIES, expected_libraries
from starlette.middleware.trustedhost import TrustedHostMiddleware

AUTH = "http://e2e-auth-server:5056"
GATEWAY = "http://kb-gateway:8080"
ADAPTER = "http://weknora-adapter:8080"
FIXTURE = "/run/acceptance/fixture.json"
SESSION_COOKIE = "acceptance_session"
SESSION_TTL = 1800
MAX_SESSIONS = 32
ACCOUNTS = {
    "u_chen": "小陈（L 编辑）",
    "u_li": "小李（L 访客）",
    "u_wang": "小王（S 管理员）",
    "u_qian": "小钱（F 编辑）",
    "unlinked": "未关联账号",
}
UPSTREAM_FAILURES = (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, RuntimeError)


@dataclass(frozen=True)
class Session:
    account: str
    token: str
    until: float


def load_fixture():
    with os.fdopen(os.open(FIXTURE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
            raise ValueError
        fixture = json.load(stream)
    if fixture["phase"] not in {"baseline", "all"}:
        raise ValueError
    if not all(fixture["libraries"].get(name) for name in LIBRARIES):
        raise ValueError
    return fixture


@asynccontextmanager
async def lifespan(app):
    try:
        app.state.fixture = load_fixture()
        app.state.mode = os.environ.get("KBGW_AUTHZ_MODE", "shadow")
        if app.state.mode not in {"off", "shadow", "enforce"}:
            raise ValueError
        for name in (
            "WEKNORA_API_BASE",
            "E2E_GATEWAY_KEY",
            "WEKNORA_ADAPTER_KEY",
            "AUTHZ_CONNECTOR_TOKEN",
            *(f"E2E_PASSWORD_{account.upper()}" for account in ACCOUNTS),
        ):
            if not os.environ.get(name):
                raise ValueError
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise RuntimeError("验收配置不完整，或场景文件的权限、所有者或格式不正确。") from None
    app.state.sessions = {}
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.exception_handler(RequestValidationError)
async def invalid_request(request, error):
    return JSONResponse({"detail": "请求参数无效。"}, status_code=422)


@app.middleware("http")
async def browser_policy(request, call_next):
    if request.method == "POST" and request.headers.get("X-Acceptance-Request") != "1":
        response = JSONResponse({"detail": "不允许此请求。"}, status_code=403)
    else:
        response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
        "form-action 'none'; frame-ancestors 'none'; base-uri 'none'"
    )
    return response


def client():
    return httpx.AsyncClient(trust_env=False, timeout=15)


async def payload(http, method, url, **kwargs):
    response = await http.request(method, url, **kwargs)
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError
    return body


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


def gateway_headers(session=None):
    headers = bearer(os.environ["E2E_GATEWAY_KEY"])
    if session:
        headers["X-End-User-Token"] = f"Bearer {session.token}"
    return headers


def session_for(request):
    session = app.state.sessions.get(request.cookies.get(SESSION_COOKIE))
    if session is None or session.until <= monotonic():
        raise HTTPException(401, "会话已过期，请重新登录。")
    return session


def kb_lookup(prefix=""):
    return {f"{prefix}{app.state.fixture['libraries'][name]}": name for name in LIBRARIES}


def rows(value):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError
    return value


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/api/status")
async def status():
    sync = None
    try:
        async with client() as http:
            body = await payload(
                http, "GET", f"{ADAPTER}/v1/authz-sync/status", headers=bearer(os.environ["WEKNORA_ADAPTER_KEY"])
            )
        latest = body.get("latest") or {}
        comparison = latest.get("comparison") or {}
        finished = latest.get("finished_at")
        sync = {
            "enabled": body.get("enabled") is True,
            "failed": bool(latest.get("error")),
            "finished": datetime.fromisoformat(finished).isoformat() if finished else None,
            **{
                name: comparison.get(name) if type(comparison.get(name)) is int else None
                for name in ("total", "matched", "differences")
            },
        }
    except UPSTREAM_FAILURES:
        pass
    return {"mode": app.state.mode, "phase": app.state.fixture["phase"], "sync": sync, "accounts": ACCOUNTS}


class Login(BaseModel):
    account: str = Field(max_length=32)


@app.post("/api/login")
async def login(body: Login, request: Request, response: Response):
    if body.account not in ACCOUNTS:
        raise HTTPException(400, "请选择预设的测试账号。")
    try:
        async with client() as http:
            result = await payload(
                http,
                "POST",
                f"{AUTH}/token",
                data={
                    "grant_type": "password",
                    "username": body.account,
                    "password": os.environ[f"E2E_PASSWORD_{body.account.upper()}"],
                },
            )
        token = result["access_token"]
        ttl = min(SESSION_TTL, int(result.get("expires_in", SESSION_TTL)))
        if not isinstance(token, str) or not token or ttl <= 0:
            raise ValueError
    except UPSTREAM_FAILURES:
        raise HTTPException(502, "无法获取平台测试账号令牌。") from None
    sessions = app.state.sessions
    now = monotonic()
    for expired in [sid for sid, session in sessions.items() if session.until <= now]:
        del sessions[expired]
    sessions.pop(request.cookies.get(SESSION_COOKIE), None)
    if len(sessions) >= MAX_SESSIONS:
        del sessions[next(iter(sessions))]
    sid = secrets.token_urlsafe(32)
    sessions[sid] = Session(body.account, token, now + ttl)
    response.set_cookie(SESSION_COOKIE, sid, max_age=ttl, httponly=True, samesite="strict")
    return {"account": body.account}


def normalized_email(value):
    return value.strip().casefold() if isinstance(value, str) else ""


async def weknora_account(http, username):
    users = rows(
        (
            await payload(
                http,
                "GET",
                f"{AUTH}/admin/users",
                headers={
                    "X-Admin-Token": os.environ["AUTHZ_CONNECTOR_TOKEN"],
                },
            )
        )["users"]
    )
    platform_user = next((user for user in users if user.get("username") == username), None)
    if platform_user is None:
        raise ValueError
    email = normalized_email(platform_user.get("email"))
    matches = [
        user for user in app.state.fixture["users"].values() if email and normalized_email(user.get("email")) == email
    ]
    if len(matches) > 1:
        raise ValueError
    return next(iter(matches), None)


async def weknora(http, method, path, **kwargs):
    body = await payload(http, method, os.environ["WEKNORA_API_BASE"].rstrip("/") + path, **kwargs)
    if body.get("success") is not True:
        raise ValueError
    return body


async def weknora_rows(http, path, headers, params=None):
    result = (await weknora(http, "GET", path, headers=headers, params=params))["data"]
    return rows(result) if result is not None else []


async def native_libraries(http, username):
    account = await weknora_account(http, username)
    if account is None:
        return {"linked": False, "libraries": []}
    fixture = app.state.fixture
    login_result = await weknora(
        http,
        "POST",
        "/auth/login",
        json={
            "email": account["email"],
            "password": account["password"],
        },
    )
    upstream = login_result.get("data", login_result)
    memberships = rows(upstream["memberships"])
    contexts = {membership["tenant_id"] for membership in memberships}
    if not contexts or not contexts <= {*fixture["spaces"].values(), account["home"]}:
        raise ValueError
    known_libraries = kb_lookup()
    known_agents = set(fixture["agents"].values())
    visible = set()
    for tenant in contexts:
        headers = bearer(upstream["token"]) | {"X-Tenant-ID": str(tenant)}
        own, shared, agents = await asyncio.gather(
            *(
                weknora_rows(http, path, headers)
                for path in ("/knowledge-bases", "/shared-knowledge-bases", "/shared-agents")
            )
        )
        agent_ids = {row.get("agent", {}).get("id") for row in agents} & known_agents
        scoped_lists = await asyncio.gather(
            *(
                weknora_rows(
                    http,
                    "/knowledge-bases",
                    headers,
                    {
                        "agent_id": agent_id,
                        "agent_source_tenant_id": fixture["spaces"]["F"],
                    },
                )
                for agent_id in agent_ids
            )
        )
        for listing in (own, shared, *scoped_lists):
            for row in listing:
                library = known_libraries.get(row.get("knowledge_base", row).get("id"))
                if library:
                    visible.add(library)
    return {"linked": True, "libraries": sorted(visible)}


async def gateway_libraries(http, session=None):
    body = await payload(http, "GET", f"{GATEWAY}/v1/kbs", headers=gateway_headers(session))
    lookup = kb_lookup("wk_")
    return sorted({lookup[row["id"]] for row in rows(body["items"]) if row["id"] in lookup})


async def available(operation):
    try:
        return await operation
    except UPSTREAM_FAILURES:
        return None


@app.get("/api/compare")
async def compare(request: Request):
    session = session_for(request)
    async with client() as http:
        native, platform, legacy = await asyncio.gather(
            available(native_libraries(http, session.account)),
            available(gateway_libraries(http, session)),
            available(gateway_libraries(http)),
        )
    expected = expected_libraries(session.account, app.state.fixture["phase"])
    return {
        "account": session.account,
        "libraries": LIBRARIES,
        "expected": sorted(expected),
        "native": native,
        "platform": platform,
        "legacy": legacy,
    }


class Search(BaseModel):
    query: str = Field(min_length=1, max_length=200)


@app.post("/api/search")
async def search(body: Search, request: Request):
    session = session_for(request)
    query = body.query.strip()
    if not query:
        raise HTTPException(400, "请输入关键词。")
    lookup = kb_lookup("wk_")
    try:
        async with client() as http:
            result = await payload(
                http,
                "POST",
                f"{GATEWAY}/v1/search",
                headers=gateway_headers(session),
                json={"query": query, "kb_ids": list(lookup), "include_wiki": False},
            )
        hits = [lookup.get(item.get("kb_id"), "未识别的库") for item in rows(result["items"])]
    except UPSTREAM_FAILURES:
        raise HTTPException(502, "网关检索失败。") from None
    return {"hits": hits, "partial": bool(result.get("failed_backends"))}
