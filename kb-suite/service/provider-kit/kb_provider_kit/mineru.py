"""The deployment-wide MinerU setting as knowledge backends take it (contract section 9.9).

The knowledge-base page saves one MinerU setting in kb-gateway, which hands it to every backend that
declares ``mineru.settings``: ``{"enabled", "api_url", "mode"}``. ``mode`` is the parse mode the page
offers; each backend turns it into the MinerU 3.x backend name (``MINERU_BACKENDS``).
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import ProviderError

MODES = ("pipeline", "hybrid", "vlm")
MINERU_BACKENDS = {"pipeline": "pipeline", "hybrid": "hybrid-auto-engine", "vlm": "vlm-auto-engine"}
HEALTH_TIMEOUT_S = 5.0
RECOMMENDED_VERSION = "3.4.5"
MAX_URL_CHARS = 512
# names the address to use instead; a message for the user, not a request
LOOPBACK_HINT = "127.0.0.1 和 localhost 在容器里指的是服务自己：同一台机器上的 MinerU 请填 http://host.docker.internal:端口"  # NOSONAR(S5332)


def mode_of(backend: str | None) -> str:
    """The page's mode for a MinerU backend name (``hybrid-auto-engine`` -> ``hybrid``); unknown names are pipeline."""

    name = (backend or "").strip().lower()
    return next((mode for mode in ("hybrid", "vlm") if name.startswith(mode)), "pipeline")


def check_url(value: Any) -> str:
    """An http(s) MinerU address without credentials, query or fragment, trailing ``/`` removed; "" when empty."""

    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if len(url) > MAX_URL_CHARS:
        raise ProviderError(400, "bad_request", "MinerU 地址太长")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 -- raises on a port that is not a number
    except ValueError as exc:
        raise ProviderError(400, "bad_request", "MinerU 地址不是合法的网址") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ProviderError(400, "bad_request", "MinerU 地址要以 http:// 或 https:// 开头，并带上主机名")
    if _loopback(parts.hostname):
        raise ProviderError(400, "bad_request", LOOPBACK_HINT)
    if any((parts.username, parts.password, parts.query, parts.fragment)):
        raise ProviderError(400, "bad_request", "MinerU 地址不能带用户名、密码、查询参数或锚点")
    return url


def check_setting(body: Any) -> dict:
    """The setting the gateway hands over, checked: an enabled setting needs an address."""

    if not isinstance(body, dict):
        raise ProviderError(400, "bad_request", "MinerU 设置必须是对象")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise ProviderError(400, "bad_request", "enabled 必须是 true 或 false")
    mode = body.get("mode") or "pipeline"
    if mode not in MODES:
        raise ProviderError(400, "bad_request", f"解析模式只能是 {' / '.join(MODES)}")
    url = check_url(body.get("api_url"))
    if enabled and not url:
        raise ProviderError(400, "bad_request", "开启 MinerU 时要填写访问地址")
    return {"enabled": enabled, "api_url": url, "mode": mode}


def view(setting: dict, source: str, status: dict) -> dict:
    """The body of ``GET`` / ``PUT /v1/mineru``: the setting in effect, where it comes from and whether MinerU answers."""

    return {**setting, "source": source, "status": status}


async def probe(url: str, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """``{"available", "version", "message"}`` from MinerU's ``/health``, asked from this service's own network."""

    if not url:
        return {"available": False, "version": None, "message": "没有配置 MinerU 地址"}
    async with httpx.AsyncClient(base_url=url, transport=transport, trust_env=False, timeout=HEALTH_TIMEOUT_S) as client:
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
