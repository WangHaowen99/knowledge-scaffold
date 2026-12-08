"""The MinerU setting in effect for kb-service (contract section 9.9).

kb-gateway hands every backend the setting saved on the knowledge-base page; kb-service keeps it in the
``parser_settings`` table, where the API and the workers read it. Until one is saved the deployment's
``KBS_MINERU_*`` variables apply. A saved setting is re-read at most every ``TTL_S`` seconds, so a change
reaches running workers without a restart.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .config import Settings, get_settings

logger = logging.getLogger(__name__)

KEY = "mineru"
TTL_S = 10.0
MODES = ("pipeline", "hybrid", "vlm")
# the page's parse mode -> the mineru-api 3.x backend name
BACKENDS = {"pipeline": "pipeline", "hybrid": "hybrid-auto-engine", "vlm": "vlm-auto-engine"}
HEALTH_TIMEOUT_S = 5.0
RECOMMENDED_VERSION = "3.4.5"
MAX_URL_CHARS = 512
# names the address to use instead; a message for the user, not a request
LOOPBACK_HINT = "127.0.0.1 和 localhost 在容器里指的是服务自己：同一台机器上的 MinerU 请填 http://host.docker.internal:端口"  # NOSONAR(S5332)
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None
_cache: tuple[float, dict | None] | None = None


class SettingError(ValueError):
    pass


@dataclass(frozen=True)
class Mineru:
    enabled: bool
    api_url: str
    mode: str
    # the mineru-api backend sent with each task
    backend: str
    # "settings" (saved on the page) or "deployment" (KBS_MINERU_*)
    source: str

    def setting(self) -> dict:
        return {"enabled": self.enabled, "api_url": self.api_url, "mode": self.mode}


def mode_of(backend: str | None) -> str:
    name = (backend or "").strip().lower()
    return next((mode for mode in ("hybrid", "vlm") if name.startswith(mode)), "pipeline")


def from_deployment(settings: Settings | None = None) -> Mineru:
    settings = settings or get_settings()
    backend = settings.mineru_backend.strip() or "pipeline"
    return Mineru(settings.mineru_enabled, settings.mineru_api_url.strip().rstrip("/"), mode_of(backend), backend,
                  "deployment")


def from_saved(value: dict) -> Mineru:
    mode = value.get("mode") if value.get("mode") in MODES else "pipeline"
    return Mineru(bool(value.get("enabled")), str(value.get("api_url") or ""), mode, BACKENDS[mode], "settings")


async def _saved(fresh: bool) -> dict | None:
    import asyncpg

    from . import db

    global _cache
    now = time.monotonic()
    if not fresh and _cache is not None and now - _cache[0] < TTL_S:
        return _cache[1]
    try:
        pool = db.pool()
    except RuntimeError:  # no database (command-line tools, unit tests): the deployment's variables apply
        return None
    try:
        async with pool.acquire() as conn:
            value = await conn.fetchval("SELECT value FROM parser_settings WHERE key = $1", KEY)
    except (asyncpg.PostgresError, OSError) as exc:  # a missing table or a database hiccup must not stop parsing
        logger.warning("saved MinerU setting unreadable, using KBS_MINERU_*: %s", exc)
        return None
    value = value if isinstance(value, dict) else None
    _cache = (now, value)
    return value


async def current(*, fresh: bool = False) -> Mineru:
    saved = await _saved(fresh)
    return from_saved(saved) if saved is not None else from_deployment()


async def save(setting: dict) -> Mineru:
    from . import db

    global _cache
    async with db.pool().acquire() as conn:
        await conn.execute(
            "INSERT INTO parser_settings (key, value, updated_at) VALUES ($1, $2, now()) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            KEY, setting,
        )
    _cache = (time.monotonic(), setting)
    return from_saved(setting)


def check_url(value: object) -> str:
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if len(url) > MAX_URL_CHARS:
        raise SettingError("MinerU 地址太长")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 -- raises on a port that is not a number
    except ValueError as exc:
        raise SettingError("MinerU 地址不是合法的网址") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SettingError("MinerU 地址要以 http:// 或 https:// 开头，并带上主机名")
    if _loopback(parts.hostname):
        raise SettingError(LOOPBACK_HINT)
    if any((parts.username, parts.password, parts.query, parts.fragment)):
        raise SettingError("MinerU 地址不能带用户名、密码、查询参数或锚点")
    return url


def check_setting(body: object) -> dict:
    if not isinstance(body, dict):
        raise SettingError("MinerU 设置必须是对象")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise SettingError("enabled 必须是 true 或 false")
    mode = body.get("mode") or "pipeline"
    if mode not in MODES:
        raise SettingError(f"解析模式只能是 {' / '.join(MODES)}")
    url = check_url(body.get("api_url"))
    if enabled and not url:
        raise SettingError("开启 MinerU 时要填写访问地址")
    return {"enabled": enabled, "api_url": url, "mode": mode}


async def probe(url: str) -> dict:
    """``{"available", "version", "message"}`` from MinerU's ``/health``; kb-service reads only mineru-api 3.x."""

    if not url:
        return {"available": False, "version": None, "message": "没有配置 MinerU 地址"}
    async with httpx.AsyncClient(
        base_url=url, transport=_transport, trust_env=False, timeout=HEALTH_TIMEOUT_S,
    ) as client:
        try:
            response = await client.get("/health")
        except httpx.HTTPError as exc:
            return {"available": False, "version": None, "message": f"连不上 MinerU：{type(exc).__name__}"}
        body = _json(response)
        if response.status_code == 200 and str(body.get("status") or "healthy").lower() in ("healthy", "ok"):
            version = body.get("version") if isinstance(body.get("version"), str) else None
            return {"available": True, "version": version, "message": None}
        try:
            v1 = await client.get("/v1/health")
        except httpx.HTTPError:
            v1 = None
    if v1 is not None and v1.status_code == 200:
        return {"available": False, "version": _json(v1).get("version"),
                "message": f"这是 MinerU 4.x（/v1 接口），只支持 3.x，建议 {RECOMMENDED_VERSION}"}
    detail = body.get("error") or body.get("status") or f"HTTP {response.status_code}"
    return {"available": False, "version": None, "message": f"MinerU 没有就绪：{detail}"}


async def view(mineru: Mineru) -> dict:
    status = await probe(mineru.api_url) if mineru.enabled else {"available": False, "version": None, "message": "未开启"}
    return {**mineru.setting(), "source": mineru.source, "status": status}


def _json(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _loopback(host: str) -> bool:
    """An address that, inside a container, is the container itself."""

    name = host.lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False
