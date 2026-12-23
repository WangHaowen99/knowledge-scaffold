"""The deployment-wide speech-to-text and video-understanding settings (contract section 9.10).

Audio and video need two model services besides MinerU: speech to text (``asr``) for audio files and the sound
track of videos, and a vision model that describes video keyframes (``video``). The knowledge-base page saves
one setting per kind here, ``{"enabled", "api_url", "model", "api_key"}``, and kb-gateway hands it to every
backend that declares ``media.settings``: when it is saved, and whenever such a backend becomes reachable
(as for MinerU, ``mineru.py``). Before anything is saved the backends keep their deployment's configuration.

``api_key`` is kept in the gateway's state directory (owner-only file) and never shown back: views carry
``"******"`` while one is kept. The page sends ``"******"`` back to keep it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .mineru import LOOPBACK_HINT, PUSH_TIMEOUT_S, _loopback, _write_json
from .registry import Backend, Registry, UpstreamError

logger = logging.getLogger(__name__)

FEATURE = "media.settings"
KINDS = {"asr": "语音转写", "video": "视频理解"}
MASK = "******"
MAX_URL_CHARS = 512
MAX_MODEL_CHARS = 200
MAX_KEY_CHARS = 1024
# 测试 makes one real model call on every backend (a reasoning model thinks first)
TEST_TIMEOUT_S = 120.0


def check_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise UpstreamError(404, "not_found", f"没有这种媒体解析设置：{kind}")
    return kind


def check_url(value: Any, label: str) -> str:
    url = str(value or "").strip().rstrip("/")
    if not url:
        return ""
    if len(url) > MAX_URL_CHARS:
        raise UpstreamError(400, "bad_request", f"{label}地址太长")
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 -- raises on a port that is not a number
    except ValueError as exc:
        raise UpstreamError(400, "bad_request", f"{label}地址不是合法的网址") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UpstreamError(400, "bad_request", f"{label}地址要以 http:// 或 https:// 开头，并带上主机名")
    if _loopback(parts.hostname):
        raise UpstreamError(400, "bad_request", LOOPBACK_HINT.replace("MinerU", "服务"))
    if any((parts.username, parts.password, parts.query, parts.fragment)):
        raise UpstreamError(400, "bad_request", f"{label}地址不能带用户名、密码、查询参数或锚点")
    return url


def check(kind: str, body: Any, saved: dict | None = None) -> dict:
    """The setting as the page sends it, checked; ``"******"`` stands for the saved key."""

    label = KINDS[kind]
    if not isinstance(body, dict):
        raise UpstreamError(400, "bad_request", f"{label}设置必须是对象")
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        raise UpstreamError(400, "bad_request", "enabled 必须是 true 或 false")
    model = body.get("model") or ""
    key = body.get("api_key") or ""
    if not isinstance(model, str) or len(model.strip()) > MAX_MODEL_CHARS:
        raise UpstreamError(400, "bad_request", "模型名必须是不超过 200 个字符的字符串")
    if not isinstance(key, str) or len(key) > MAX_KEY_CHARS:
        raise UpstreamError(400, "bad_request", "密钥必须是不超过 1024 个字符的字符串")
    if enabled and not model.strip():
        raise UpstreamError(400, "bad_request", f"开启{label}时要填写模型名")
    key = key.strip()
    if key == MASK:
        key = (saved or {}).get("api_key") or ""
    return {"enabled": enabled, "api_url": check_url(body.get("api_url"), label), "model": model.strip(), "api_key": key}


def masked(setting: dict | None) -> dict | None:
    return None if setting is None else {**setting, "api_key": MASK if setting.get("api_key") else ""}


class Store:
    """The saved settings, one owner-only JSON file per kind in the gateway's state directory."""

    def __init__(self, directory: str) -> None:
        self.directory = Path(directory)

    def path(self, kind: str) -> Path:
        return self.directory / f"media-{kind}.json"

    def load(self, kind: str) -> dict | None:
        try:
            raw = json.loads(self.path(kind).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            logger.error("saved %s setting unreadable (%s): %s", kind, self.path(kind), exc)
            return None
        try:
            return check(kind, raw)
        except UpstreamError as exc:
            logger.error("saved %s setting rejected (%s): %s", kind, self.path(kind), exc.message)
            return None

    def save(self, kind: str, setting: dict) -> None:
        _write_json(self.path(kind), setting)


def _entry(backend: Backend, **extra: Any) -> dict:
    return {"id": backend.id, "label": backend.config.label, "healthy": backend.healthy,
            "supported": backend.has(FEATURE), **extra}


def _listed(registry: Registry) -> list[Backend]:
    return [b for b in registry.backends if b.visible]


def brief(registry: Registry) -> list[dict]:
    return [_entry(b) for b in _listed(registry)]


async def _each(registry: Registry, call, *, probe: bool = False) -> list[dict]:
    async def one(backend: Backend) -> dict:
        if not backend.healthy:
            return _entry(backend, error=f"当前不可用：{backend.last_error}")
        if not backend.has(FEATURE) and not (probe and backend.enterprise_da):
            return _entry(backend, error="这个后端不使用语音转写和视频理解设置")
        try:
            return {**_entry(backend, **await call(backend)), "supported": True}
        except UpstreamError as exc:
            return _entry(backend, error=exc.message)

    return list(await asyncio.gather(*(one(b) for b in _listed(registry))))


async def current(registry: Registry, kind: str) -> list[dict]:
    async def read(backend: Backend) -> dict:
        return {"current": await backend.json("GET", f"/v1/media/{kind}", timeout=PUSH_TIMEOUT_S)}

    return await _each(registry, read)


async def apply(registry: Registry, kind: str, setting: dict) -> list[dict]:
    async def put(backend: Backend) -> dict:
        current = await backend.json("PUT", f"/v1/media/{kind}", json=setting, timeout=PUSH_TIMEOUT_S)
        # the file types it takes follow the setting (audio and video once speech to text is on)
        await backend.refresh()
        return {"current": current}

    return await _each(registry, put)


async def test(registry: Registry, kind: str, url: str, api_key: str, model: str) -> list[dict]:
    async def probe(backend: Backend) -> dict:
        body = {"api_url": url, "api_key": api_key, "model": model}
        return {"status": await backend.json("POST", f"/v1/media/{kind}/test", json=body, timeout=TEST_TIMEOUT_S)}

    return await _each(registry, probe, probe=True)


async def hand_over(store: Store, backend: Backend) -> bool:
    """Give a backend that just became reachable the saved settings (nothing saved: it keeps its own)."""

    if not backend.has(FEATURE):
        return False
    applied = False
    for kind in KINDS:
        setting = store.load(kind)
        if setting is None:
            continue
        try:
            await backend.json("PUT", f"/v1/media/{kind}", json=setting, timeout=PUSH_TIMEOUT_S)
            applied = True
            logger.info("%s setting handed to backend %s", kind, backend.id)
        except UpstreamError as exc:
            logger.warning("%s setting not taken by backend %s: %s", kind, backend.id, exc.message)
    return applied
