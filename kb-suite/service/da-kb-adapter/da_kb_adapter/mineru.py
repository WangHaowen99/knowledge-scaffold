"""The deployment's MinerU setting in the DA platform knowledge service (contract section 9.9, ``mineru.settings``).

The platform reads its MinerU configuration from ``settings.mineru_config`` in its database before every
parse (a row there outranks its ``MINERU_*`` variables) and has no route to change it. The adapter
writes that row when kb-gateway hands over the setting saved on the page, marked ``"source": "kb-suite"``
so that ``kbsuite.sh up-dap`` keeps it. Without such a row the platform's deployment configuration
(``DAP_MINERU_*``, given to the adapter as ``DA_KB_MINERU_*``) applies.

Only declared when the adapter is given the platform database (``DA_KB_PG_HOST``).
"""

from __future__ import annotations

import json
import logging
import time

import asyncpg
import httpx

from kb_provider_kit import ProviderError
from kb_provider_kit import mineru as kit

logger = logging.getLogger(__name__)

KEY = "mineru_config"
SOURCE = "kb-suite"
ROW_TTL_S = 10.0
# what the platform hands to MinerU (pdf, Office through LibreOffice, images by OCR)
FILE_TYPES = ["pdf", "docx", "pptx", "doc", "ppt", "png", "jpg", "jpeg"]
# Tests put an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None


def row_of(setting: dict) -> dict:
    """The ``settings.mineru_config`` value the platform reads (models/src/mineru.ts)."""

    row = {"mode": "remote" if setting["enabled"] else "disabled", "enabled": setting["enabled"],
           "defaultBackend": kit.MINERU_BACKENDS[setting["mode"]], "source": SOURCE, "kbSuiteMode": setting["mode"]}
    if setting["api_url"]:
        row["apiUrl"] = setting["api_url"]
    return row


def setting_of(row: dict) -> dict:
    mode = row.get("kbSuiteMode") if row.get("kbSuiteMode") in kit.MODES else kit.mode_of(row.get("defaultBackend"))
    return {"enabled": bool(row.get("enabled")) and row.get("mode") != "disabled",
            "api_url": str(row.get("apiUrl") or ""), "mode": mode}


class Rows:
    """``settings.mineru_config`` in the platform database."""

    def __init__(self, dsn: dict) -> None:
        self.dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def _conn(self) -> asyncpg.Pool:
        if self._pool is None:
            self._pool = await asyncpg.create_pool(min_size=0, max_size=2, timeout=10, **self.dsn)
        return self._pool

    async def pool(self) -> asyncpg.Pool:
        """The connection pool, shared with the media settings (``media.MediaRows``)."""

        return await self._conn()

    async def get(self) -> dict | None:
        pool = await self._conn()
        value = await pool.fetchval("SELECT value::text FROM settings WHERE key = $1", KEY)
        return json.loads(value) if value else None

    async def put(self, row: dict) -> None:
        pool = await self._conn()
        await pool.execute(
            "INSERT INTO settings (key, value) VALUES ($1, $2::jsonb) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            KEY, json.dumps(row, ensure_ascii=False),
        )

    async def aclose(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None


class Mineru:
    def __init__(self, rows: Rows, deployment: dict) -> None:
        self.rows = rows
        self.deployment = deployment
        self._row: tuple[float, dict | None] | None = None

    async def _saved(self) -> dict | None:
        now = time.monotonic()
        if self._row is not None and now - self._row[0] < ROW_TTL_S:
            return self._row[1]
        try:
            row = await self.rows.get()
        except (OSError, asyncpg.PostgresError) as exc:
            raise ProviderError(502, "backend_unavailable", f"读不到平台数据库里的 MinerU 设置：{exc}") from exc
        row = row if isinstance(row, dict) and row.get("source") == SOURCE else None
        self._row = (now, row)
        return row

    async def effective(self) -> tuple[dict, str]:
        row = await self._saved()
        return (setting_of(row), "settings") if row is not None else (self.deployment, "deployment")

    async def file_types(self, extra: list[str]) -> list[str]:
        """MinerU's file types while it is on; the deployment's DAP_EXTRA_FILE_TYPES until a setting is saved."""

        try:
            setting, source = await self.effective()
        except ProviderError:
            return extra
        if source == "deployment":
            return extra
        return FILE_TYPES if setting["enabled"] else [t for t in extra if t not in FILE_TYPES]

    async def take(self, setting: dict) -> dict:
        try:
            await self.rows.put(row_of(setting))
        except (OSError, asyncpg.PostgresError) as exc:
            raise ProviderError(502, "backend_unavailable", f"MinerU 设置没有写进平台数据库：{exc}") from exc
        self._row = None
        return await self.view()

    async def view(self) -> dict:
        setting, source = await self.effective()
        status = (await kit.probe(setting["api_url"], _transport) if setting["enabled"]
                  else {"available": False, "version": None, "message": "未开启"})
        return kit.view(setting, source, status)

    async def test(self, url: str) -> dict:
        return await kit.probe(url, _transport)

    async def aclose(self) -> None:
        await self.rows.aclose()
