"""The deployment's MinerU setting in WeKnora (contract section 9.9, ``mineru.settings``).

WeKnora reads PDF, Office and image files with MinerU when a knowledge base's parser rules name the
``mineru`` engine and the tenant's parser engine config holds the MinerU endpoint. The adapter keeps the
setting kb-gateway hands over in its state directory and puts it into WeKnora: endpoint and backend into
the tenant config, the MinerU rule into every document knowledge base (and into new ones while MinerU is
on). Until a setting is handed over, ``WEKNORA_MINERU_*`` (the deployment's ``KBS_MINERU_*``) apply.

WeKnora's SSRF check refuses internal addresses unless its allow-list (``SSRF_WHITELIST_EXTRA``, set at
deployment from ``KBS_MINERU_SSRF_ALLOW``) names them; the adapter can only tell, not change that.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from kb_provider_kit import ProviderError, segment
from kb_provider_kit import mineru as kit

from . import mapping
from .client import WeKnora, get_settings

logger = logging.getLogger(__name__)

# the file types WeKnora's mineru engine takes (infrastructure/docparser/engines.go)
FILE_TYPES = ["pdf", "docx", "pptx", "doc", "ppt", "jpg", "jpeg", "png", "bmp", "tiff"]
IMAGE_TYPES = ["jpg", "jpeg", "png", "bmp", "tiff"]
STATUS_TTL_S = 30.0
TENANT_CONFIG = "/tenants/kv/parser-engine-config"
# tenant config fields for a self-hosted mineru-api 3.x, kept when already set
SELF_HOSTED = {"mineru_parse_method": "auto", "mineru_language": "ch"}
BLOCKED = ("WeKnora 的安全策略不允许访问这个内网地址：把它的主机名或网段写进部署配置 KBS_MINERU_SSRF_ALLOW，"
           "再执行 ./kbsuite.sh up（host.docker.internal 默认已放行）")
# Tests put an httpx.MockTransport here (MinerU's /health is asked without WeKnora's API key).
_transport: httpx.AsyncBaseTransport | None = None


def allowed_hosts() -> list[str]:
    return [e.strip() for e in get_settings().parse_only_hosts.split(",") if e.strip()]


def blocked(url: str) -> bool:
    """Whether WeKnora's SSRF check would refuse this MinerU address."""

    host = mapping.host_of(url)
    return mapping.internal_host(host) and not mapping.listed_host(host, allowed_hosts())


class Store:
    def __init__(self, directory: str) -> None:
        self.path = Path(directory) / "mineru.json"

    def load(self) -> dict | None:
        try:
            return kit.check_setting(json.loads(self.path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, ProviderError) as exc:
            logger.error("saved MinerU setting unreadable (%s): %s", self.path, exc)
            return None

    def save(self, setting: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".mineru-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(setting, fh, ensure_ascii=False)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


class Mineru:
    def __init__(self, client: WeKnora, store: Store) -> None:
        self.client = client
        self.store = store
        self._status: tuple[float, dict] | None = None

    def effective(self) -> tuple[dict, str]:
        saved = self.store.load()
        if saved is not None:
            return saved, "settings"
        s = get_settings()
        mode = s.mineru_mode if s.mineru_mode in kit.MODES else kit.mode_of(s.mineru_mode)
        try:
            url = kit.check_url(s.mineru_url)
        except ProviderError:
            url = ""
        return {"enabled": bool(s.mineru_enabled and url), "api_url": url, "mode": mode}, "deployment"

    def file_types(self) -> list[str]:
        """The file types MinerU reads while it is on (declared as taken; images reach no other parser)."""

        return FILE_TYPES if self.effective()[0]["enabled"] else []

    async def take(self, setting: dict) -> dict:
        """Save a setting kb-gateway hands over and put it into WeKnora."""

        await self.apply(setting)
        self.store.save(setting)
        return await self.view()

    async def apply(self, setting: dict) -> None:
        if setting["enabled"]:
            await self._tenant(setting)
        await self._rules(FILE_TYPES if setting["enabled"] else None)
        self._status = None

    async def ensure(self) -> None:
        """At start: put a saved (or deployment) setting that turns MinerU on into WeKnora again."""

        setting, _ = self.effective()
        if not setting["enabled"]:
            return
        try:
            await self.apply(setting)
        except ProviderError as exc:
            logger.warning("MinerU setting not put into WeKnora at start: %s", exc.message)

    async def _tenant(self, setting: dict) -> None:
        current: dict[str, Any] = await self.client.data("GET", TENANT_CONFIG) or {}
        wanted = {**current, **{k: current.get(k) or v for k, v in SELF_HOSTED.items()},
                  "mineru_endpoint": setting["api_url"], "mineru_model": kit.MINERU_BACKENDS[setting["mode"]]}
        if wanted != current:
            # PUT replaces the tenant config whole
            await self.client.data("PUT", TENANT_CONFIG, json=wanted)

    async def _rules(self, file_types: list[str] | None) -> None:
        listed = await self.client.data("GET", "/knowledge-bases") or []
        chat_model_id = get_settings().chat_model_id
        for item in listed:
            if item.get("type", "document") != "document":
                continue
            path = f"/knowledge-bases/{segment(item.get('id'), '知识库')}"
            current = await self.client.data("GET", path) or {}
            body = mapping.mineru_update_body(current, file_types, chat_model_id=chat_model_id)
            if body is not None:
                await self.client.data("PUT", path, json=body)

    async def status(self) -> dict:
        now = time.monotonic()
        if self._status is not None and now - self._status[0] < STATUS_TTL_S:
            return self._status[1]
        status = await self._read()
        self._status = (now, status)
        return status

    async def _read(self) -> dict:
        setting, _ = self.effective()
        if not setting["enabled"]:
            return {"available": False, "version": None, "message": "未开启"}
        health = await kit.probe(setting["api_url"], _transport)
        try:
            # this route answers {code, msg, data, ...} without the usual "success" envelope
            body = await self.client.data("GET", "/system/parser-engines")
        except ProviderError as exc:
            return {**health, "available": False, "message": f"读不到 WeKnora 的解析引擎状态：{exc.message}"}
        engines = (body.get("data") if isinstance(body, dict) else body) or []
        entry = next((e for e in engines if isinstance(e, dict) and str(e.get("Name")).lower() == "mineru"), None)
        if entry is None:
            return {**health, "available": False, "message": "这个 WeKnora 版本没有 MinerU 解析引擎"}
        if entry.get("Available"):
            return {"available": True, "version": health.get("version"), "message": None}
        if not health["available"]:
            return health
        reason = str(entry.get("UnavailableReason") or "").strip()
        logger.info("WeKnora reports MinerU unavailable: %s", reason or "(no reason)")
        refused = await asyncio.to_thread(blocked, setting["api_url"])
        message = BLOCKED if refused else f"WeKnora 连不上 MinerU：{reason or '原因未知'}"
        return {**health, "available": False, "message": message}

    async def view(self) -> dict:
        setting, source = self.effective()
        return kit.view(setting, source, await self.status())

    async def test(self, url: str) -> dict:
        """Asked from the adapter's network; an address WeKnora's SSRF check refuses is named as such."""

        health = await kit.probe(url, _transport)
        if await asyncio.to_thread(blocked, url):
            return {**health, "available": False, "message": BLOCKED}
        return health
