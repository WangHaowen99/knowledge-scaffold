"""The deployment-wide MinerU setting (contract section 9.9).

The knowledge-base page saves one setting here: ``{"enabled", "api_url", "mode"}``. kb-gateway keeps it
in its state directory and hands it to every backend that declares ``mineru.settings``: when it is saved,
and whenever such a backend becomes reachable (a backend restarted, or a deployment step that reset its
copy). Before anything is saved the backends keep the MinerU configuration of their deployment.

The page's connection tests and mode checks are kept there too, per MinerU address, until the user runs
them again (``Checks``): a MinerU that changed later is checked again on request, never behind the user's back.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .registry import Backend, Registry, UpstreamError

logger = logging.getLogger(__name__)

FEATURE = "mineru.settings"
MODES = ("pipeline", "hybrid", "vlm")
FILE_NAME = "mineru.json"
CHECKS_FILE_NAME = "mineru-checks.json"
# addresses whose tests are kept; the least recently tested one goes first
MAX_CHECKED_ADDRESSES = 20
MAX_URL_CHARS = 512
# names the address to use instead; a message for the user, not a request
LOOPBACK_HINT = "127.0.0.1 和 localhost 在容器里指的是服务自己：同一台机器上的 MinerU 请填 http://host.docker.internal:端口"  # NOSONAR(S5332)
PUSH_TIMEOUT_S = 30.0
TEST_TIMEOUT_S = 15.0


def check(body: Any) -> dict:
    """The setting as the page sends it, checked; the backends check it again when they take it."""

    if not isinstance(body, dict):
        raise UpstreamError(400, "bad_request", "MinerU 设置必须是对象")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise UpstreamError(400, "bad_request", "enabled 必须是 true 或 false")
    mode = body.get("mode") or "pipeline"
    if mode not in MODES:
        raise UpstreamError(400, "bad_request", f"解析模式只能是 {' / '.join(MODES)}")
    url = check_url(body.get("api_url"))
    if enabled and not url:
        raise UpstreamError(400, "bad_request", "开启 MinerU 时要填写访问地址")
    return {"enabled": enabled, "api_url": url, "mode": mode}


def check_url(value: Any) -> str:
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if len(url) > MAX_URL_CHARS:
        raise UpstreamError(400, "bad_request", "MinerU 地址太长")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 -- raises on a port that is not a number
    except ValueError as exc:
        raise UpstreamError(400, "bad_request", "MinerU 地址不是合法的网址") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UpstreamError(400, "bad_request", "MinerU 地址要以 http:// 或 https:// 开头，并带上主机名")
    if _loopback(parts.hostname):
        raise UpstreamError(400, "bad_request", LOOPBACK_HINT)
    if any((parts.username, parts.password, parts.query, parts.fragment)):
        raise UpstreamError(400, "bad_request", "MinerU 地址不能带用户名、密码、查询参数或锚点")
    return url


class Store:
    """The saved setting, one JSON file in the gateway's state directory."""

    def __init__(self, directory: str) -> None:
        self.path = Path(directory) / FILE_NAME

    def load(self) -> dict | None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            logger.error("saved MinerU setting unreadable (%s): %s", self.path, exc)
            return None
        try:
            return check(raw)
        except UpstreamError as exc:
            logger.error("saved MinerU setting rejected (%s): %s", self.path, exc.message)
            return None

    def save(self, setting: dict) -> None:
        _write_json(self.path, setting)


class Checks:
    """The page's connection tests and mode checks, per MinerU address, kept until they are run again.

    One JSON file: ``{address: {"connectivity": {...}, "modes": {mode: {...}}, "updated_at": ...}}``.
    """

    def __init__(self, directory: str) -> None:
        self.path = Path(directory) / CHECKS_FILE_NAME

    def all(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            logger.error("MinerU checks unreadable (%s): %s", self.path, exc)
            return {}
        return raw if isinstance(raw, dict) else {}

    def mode(self, url: str, mode: str) -> dict | None:
        found = ((self.all().get(url) or {}).get("modes") or {}).get(mode)
        return found if isinstance(found, dict) else None

    def put_mode(self, url: str, result: dict) -> None:
        self._update(url, lambda record: record.setdefault("modes", {}).update({result["mode"]: result}))

    def put_connectivity(self, url: str, entry: dict) -> None:
        def apply(record: dict) -> None:
            record["connectivity"] = entry
            used = [b for b in entry.get("backends") or [] if b.get("supported")]
            if used and all(b.get("error") or not (b.get("status") or {}).get("available") for b in used):
                reason = "连不上 MinerU"
                for backend in used:
                    msg = backend.get("error") or (backend.get("status") or {}).get("message")
                    if msg:
                        reason = msg
                        break
                checked_at = entry.get("tested_at") or int(time.time())
                modes = record.setdefault("modes", {})
                for mode in MODES:
                    modes[mode] = {
                        "mode": mode,
                        "supported": False,
                        "slow": False,
                        "seconds": None,
                        "message": reason,
                        "checked_at": checked_at,
                    }

        self._update(url, apply)

    def _update(self, url: str, change) -> None:
        records = self.all()
        record = records.get(url) if isinstance(records.get(url), dict) else {}
        change(record)
        record["updated_at"] = int(time.time())
        records[url] = record
        kept = sorted(records.items(), key=lambda item: item[1].get("updated_at") or 0, reverse=True)
        _write_json(self.path, dict(kept[:MAX_CHECKED_ADDRESSES]))


def _write_json(path: Path, value: object) -> None:
    """Replace a state file whole (a reader never sees half of it): written beside it, then moved over it."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as partial:
        temp_path = Path(partial.name)
    try:
        temp_path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _entry(backend: Backend, **extra: Any) -> dict:
    return {"id": backend.id, "label": backend.config.label, "healthy": backend.healthy,
            "supported": backend.has(FEATURE), **extra}


def _listed(registry: Registry) -> list[Backend]:
    return [b for b in registry.backends if b.visible]


def brief(registry: Registry) -> list[dict]:
    """The backends without asking them anything: the page opens on this, their states follow (``current``)."""

    return [_entry(b) for b in _listed(registry)]


async def _each(registry: Registry, call, *, probe: bool = False) -> list[dict]:
    """``call(backend)`` on every listed backend that declares the feature and is reachable, side by side."""

    async def one(backend: Backend) -> dict:
        if not backend.healthy:
            return _entry(backend, error=f"当前不可用：{backend.last_error}")
        if not backend.has(FEATURE) and not (probe and backend.enterprise_da):
            return _entry(backend, error="这个后端不使用 MinerU 设置")
        try:
            return {**_entry(backend, **await call(backend)), "supported": True}
        except UpstreamError as exc:
            return _entry(backend, error=exc.message)

    return list(await asyncio.gather(*(one(b) for b in _listed(registry))))


async def current(registry: Registry) -> list[dict]:
    async def read(backend: Backend) -> dict:
        return {"current": await backend.json("GET", "/v1/mineru", timeout=PUSH_TIMEOUT_S)}

    return await _each(registry, read)


async def apply(registry: Registry, setting: dict) -> list[dict]:
    async def put(backend: Backend) -> dict:
        current = await backend.json("PUT", "/v1/mineru", json=setting, timeout=PUSH_TIMEOUT_S)
        # the file types it takes follow the setting (PDF, Office and images once MinerU is on)
        await backend.refresh()
        return {"current": current}

    return await _each(registry, put)


async def test(registry: Registry, url: str) -> list[dict]:
    async def probe(backend: Backend) -> dict:
        return {"status": await backend.json("POST", "/v1/mineru/test", json={"api_url": url}, timeout=TEST_TIMEOUT_S)}

    return await _each(registry, probe, probe=True)


async def hand_over(store: Store, backend: Backend) -> bool:
    """Give a backend that just became reachable the saved setting (nothing saved: it keeps its own)."""

    setting = store.load()
    if setting is None or not backend.has(FEATURE):
        return False
    try:
        await backend.json("PUT", "/v1/mineru", json=setting, timeout=PUSH_TIMEOUT_S)
        logger.info("MinerU setting handed to backend %s", backend.id)
        return True
    except UpstreamError as exc:
        logger.warning("MinerU setting not taken by backend %s: %s", backend.id, exc.message)
        return False


def _loopback(host: str) -> bool:
    """An address that, inside a container, is the container itself."""

    name = host.lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False
