"""The deployment's media parsing settings in the DA platform knowledge service (contract 9.10, ``media.settings``).

The platform transcribes audio (and the sound track of videos) with the provider its ``audio_transcribe`` model
role points at, but only while ``module_states`` row ``asr`` is in mode ``remote``; it describes video keyframes
with the ``video_understand`` role, else ``vlm``. It reads both from its database on every call and has no route
to change them. The adapter writes them when kb-gateway hands over a setting saved on the page: one provider per
kind in ``settings.providers`` (``kb-suite-asr``, ``kb-suite-video``, marked ``"source": "kb-suite"``), the
role pointing at it, and for speech the ``asr`` mode.

``kbsuite.sh up-dap`` rewrites ``settings.providers``; kb-gateway hands the saved settings over again when the
adapter comes back, as it does for MinerU.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

import asyncpg
import httpx

from kb_provider_kit import ProviderError
from kb_provider_kit import media as kit

from .mineru import Rows

PROVIDER_IDS = {"asr": "kb-suite-asr", "video": "kb-suite-video"}
ROLES = {"asr": "audio_transcribe", "video": "video_understand"}
SOURCE = "kb-suite"
STATE_TTL_S = 10.0
# the platform's AudioProcessor and VideoProcessor
AUDIO_TYPES = ["mp3", "wav", "flac", "aac", "ogg", "m4a", "wma"]
VIDEO_TYPES = ["mp4", "avi", "mov", "mkv", "webm", "flv", "wmv"]
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None


class MediaRows:
    """``settings.providers`` and ``module_states`` row ``asr`` in the platform database."""

    def __init__(self, rows: Rows) -> None:
        self.rows = rows

    async def read(self) -> tuple[dict, str | None]:
        pool = await self.rows.pool()
        value = await pool.fetchval("SELECT value::text FROM settings WHERE key = 'providers'")
        mode = await pool.fetchval("SELECT mode FROM module_states WHERE module_id = 'asr'")
        return (json.loads(value) if value else {}), mode

    async def update(self, change: Callable[[dict], dict], asr_mode: str | None) -> None:
        """``change`` the providers row (read and written in one transaction) and set the ``asr`` mode if given."""

        pool = await self.rows.pool()
        async with pool.acquire() as conn, conn.transaction():
            value = await conn.fetchval("SELECT value::text FROM settings WHERE key = 'providers' FOR UPDATE")
            providers = change(json.loads(value) if value else {})
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ('providers', $1::jsonb) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                json.dumps(providers, ensure_ascii=False),
            )
            if asr_mode is not None:
                await conn.execute(
                    "INSERT INTO module_states (module_id, mode) VALUES ('asr', $1) "
                    "ON CONFLICT (module_id) DO UPDATE SET mode = EXCLUDED.mode",
                    asr_mode,
                )

    async def aclose(self) -> None:
        return None  # the pool belongs to the MinerU rows


def _providers(value: dict) -> list[dict]:
    return [p for p in value.get("providers") or [] if isinstance(p, dict) and p.get("id")]


def _find(value: dict, provider_id: str | None) -> dict | None:
    return next((p for p in _providers(value) if p["id"] == provider_id), None) if provider_id else None


def effective(kind: str, value: dict, asr_mode: str | None) -> tuple[dict, str, dict | None]:
    """(setting in effect, its source, the provider the platform calls) from the stored rows."""

    role_id = (value.get("defaults") or {}).get(ROLES[kind]) or ""
    active = _find(value, role_id)
    active = active if active and active.get("enabled") else None
    switched_on = kind != "asr" or (asr_mode or "disabled") != "disabled"
    ours = _find(value, PROVIDER_IDS[kind])
    if ours is not None and ours.get("source") == SOURCE and role_id in ("", ours["id"]):
        entered = ours.get("kbSuite") if isinstance(ours.get("kbSuite"), dict) else {}
        setting = {"enabled": active is ours and switched_on, "api_url": str(entered.get("api_url") or ""),
                   "model": str(ours.get("model") or ""), "api_key": str(entered.get("api_key") or "")}
        return setting, "settings", active
    if active is not None:
        setting = {"enabled": switched_on, "api_url": str(active.get("endpoint") or ""),
                   "model": str(active.get("model") or ""), "api_key": str(active.get("apiKey") or "")}
        return setting, "deployment", active
    return {"enabled": False, "api_url": "", "model": "", "api_key": ""}, "deployment", None


class Media:
    def __init__(self, rows: MediaRows) -> None:
        self.rows = rows
        self._state: tuple[float, tuple[dict, str | None]] | None = None

    async def _read(self) -> tuple[dict, str | None]:
        now = time.monotonic()
        if self._state is not None and now - self._state[0] < STATE_TTL_S:
            return self._state[1]
        try:
            found = await self.rows.read()
        except (OSError, asyncpg.PostgresError) as exc:
            raise ProviderError(502, "backend_unavailable", f"读不到平台数据库里的模型配置：{exc}") from exc
        self._state = (now, found)
        return found

    async def view(self, kind: str) -> dict:
        value, mode = await self._read()
        setting, source, active = effective(kind, value, mode)
        if setting["enabled"] and active is not None:
            status = await kit.probe(str(active.get("endpoint") or ""), str(active.get("apiKey") or ""), _transport)
        else:
            status = {"available": False, "message": "未开启"}
        return {**kit.masked(setting), "source": source, "status": status}

    async def take(self, kind: str, setting: dict) -> dict:
        provider_id, role, label = PROVIDER_IDS[kind], ROLES[kind], kit.KINDS[kind]

        def change(value: dict) -> dict:
            defaults = dict(value.get("defaults") or {})
            ours = _find(value, provider_id)
            entered_key = setting["api_key"]
            if entered_key == kit.MASK:
                kept = ours.get("kbSuite") if ours and isinstance(ours.get("kbSuite"), dict) else {}
                entered_key = str(kept.get("api_key") or "")
            main = _find(value, defaults.get("main"))
            endpoint = setting["api_url"] or str((main or {}).get("endpoint") or "")
            api_key = entered_key or ("" if setting["api_url"] else str((main or {}).get("apiKey") or ""))
            if setting["enabled"] and not endpoint:
                raise ProviderError(400, "bad_request", f"{label}的服务地址留空时沿用主模型服务，但平台没有配置主模型")
            entry = {
                "id": provider_id, "name": f"kb-suite {label}", "type": "openai-compatible", "endpoint": endpoint,
                "apiKey": api_key, "model": setting["model"], "supportsToolUse": False,
                "enabled": setting["enabled"], "source": SOURCE,
                "kbSuite": {"api_url": setting["api_url"], "api_key": entered_key},
            }
            defaults[role] = provider_id if setting["enabled"] else ""
            others = [p for p in _providers(value) if p["id"] != provider_id]
            return {**value, "providers": [*others, entry], "defaults": defaults}

        asr_mode = ("remote" if setting["enabled"] else "disabled") if kind == "asr" else None
        try:
            await self.rows.update(change, asr_mode)
        except (OSError, asyncpg.PostgresError) as exc:
            raise ProviderError(502, "backend_unavailable", f"{label}设置没有写进平台数据库：{exc}") from exc
        self._state = None
        return await self.view(kind)

    async def test(self, kind: str, url: str, api_key: str, model: str) -> dict:
        """Call the service once the way the platform will (empty ``url``: its main model service), from here."""

        value, mode = await self._read()
        if api_key == kit.MASK:
            setting, _, _ = effective(kind, value, mode)
            api_key = setting["api_key"]
        if not url:
            main = _find(value, (value.get("defaults") or {}).get("main"))
            if main is None:
                return {"available": False, "message": "地址留空时沿用主模型服务，但平台没有配置主模型"}
            url, api_key = str(main.get("endpoint") or ""), api_key or str(main.get("apiKey") or "")
        return await kit.check(kind, url, api_key, model, _transport)

    async def file_types(self) -> list[str]:
        """Audio while speech to text is on; video while either service is on."""

        try:
            value, mode = await self._read()
        except ProviderError:
            return []
        asr = effective("asr", value, mode)[0]["enabled"]
        video = effective("video", value, mode)[0]["enabled"]
        return [*(AUDIO_TYPES if asr else []), *(VIDEO_TYPES if asr or video else [])]

    async def aclose(self) -> None:
        await self.rows.aclose()
