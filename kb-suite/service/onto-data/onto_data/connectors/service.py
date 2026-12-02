"""Connector records and live connections.

Records live in the store with the secrets sealed; ``connection`` decrypts them only to hand them to a driver.
Drivers are blocking, so calls run in worker threads, at most ``connector_concurrency`` at a time per
connector (contract §8 「每个连接器并发 4」).
"""

from __future__ import annotations

import asyncio
import secrets as pysecrets
import string
import time
from typing import Any, Callable, TypeVar

from onto_kit.errors import ApiError, not_found

from ..crypto import SecretBox
from ..egress import EgressPolicy
from ..store import Store
from . import kinds
from .base import Check, ConnectorFailure, Limits, Source
from .graph import GraphConnector
from .sql import SqlConnector

T = TypeVar("T")
ID_ALPHABET = string.ascii_lowercase + string.digits
Opener = Callable[[Source], Any]


def new_id(prefix: str, length: int = 12) -> str:
    return prefix + "".join(pysecrets.choice(ID_ALPHABET) for _ in range(length))


class Connectors:
    def __init__(self, store: Store, box: SecretBox | None, policy: EgressPolicy, limits: Limits, *,
                 concurrency: int = 4, opener: Opener | None = None) -> None:
        self.store = store
        self.box = box
        self.policy = policy
        self.limits = limits
        self.concurrency = concurrency
        self._opener = opener
        self._live: dict[str, tuple[float, Any]] = {}
        self._gates: dict[str, asyncio.Semaphore] = {}

    # ---- records ----
    def get(self, connector_id: str, tenant: str | None = None) -> dict[str, Any]:
        item = self.store.get_connector(connector_id)
        if item is None or (tenant is not None and item["tenant"] != tenant):
            raise not_found("连接器")
        return item

    def source_of(self, item: dict[str, Any]) -> Source:
        secrets: dict[str, str] = {}
        if item.get("secret"):
            if self.box is None:
                raise ApiError("unavailable", "没有配置 ONTODATA_SECRET_KEY，解不开连接器密码")
            secrets = self.box.unseal(item["secret"], context=item["id"])
        return Source(id=item["id"], type=item["type"], config=dict(item["config"]), secrets=secrets,
                      name=item["name"])

    def seal(self, connector_id: str, secrets: dict[str, str]) -> str:
        if not secrets:
            return ""
        if self.box is None:
            raise ApiError("unavailable", "没有配置 ONTODATA_SECRET_KEY，不能保存密码")
        return self.box.seal(secrets, context=connector_id)

    @staticmethod
    def public(item: dict[str, Any], used_by: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        last = item.get("last_test") or None
        return {"id": item["id"], "name": item["name"], "type": item["type"], "config": item["config"],
                "status": item["status"], "created_by": item["created_by"], "used_by": used_by or [],
                "has_secret": bool(item.get("secret")), "last_test": last}

    # ---- live connections ----
    def open_source(self, source: Source) -> Any:
        if self._opener is not None:
            return self._opener(source)
        if kinds.type_of(source.type)["kind"] == kinds.GRAPH:
            return GraphConnector(source, limits=self.limits, policy=self.policy)
        return SqlConnector(source, limits=self.limits, policy=self.policy)

    def connection(self, item: dict[str, Any]) -> Any:
        cached = self._live.get(item["id"])
        if cached is not None and cached[0] == item["updated_at"]:
            return cached[1]
        if cached is not None:
            cached[1].close()
        conn = self.open_source(self.source_of(item))
        self._live[item["id"]] = (item["updated_at"], conn)
        return conn

    def forget(self, connector_id: str) -> None:
        cached = self._live.pop(connector_id, None)
        if cached is not None:
            cached[1].close()

    def close_all(self) -> None:
        for connector_id in list(self._live):
            self.forget(connector_id)

    async def call(self, connector_id: str, fn: Callable[[], T]) -> T:
        gate = self._gates.setdefault(connector_id, asyncio.Semaphore(self.concurrency))
        async with gate:
            return await asyncio.to_thread(fn)

    # ---- test ----
    async def test(self, source: Source, *, key: str) -> dict[str, Any]:
        started = time.monotonic()
        conn = None
        try:
            conn = self.open_source(source)
            checks = await self.call(key, conn.test)
        except ConnectorFailure as exc:
            checks = [Check(exc.check if exc.check != "error" else "reach", False, exc.message)]
        except ApiError as exc:
            checks = [Check("reach", False, exc.message)]
        finally:
            if conn is not None:
                await asyncio.to_thread(conn.close)
        elapsed = int((time.monotonic() - started) * 1000)
        ok = bool(checks) and all(c.ok for c in checks) and {c.id for c in checks} >= {"reach", "auth", "readonly"}
        return {"ok": ok, "elapsed_ms": elapsed, "checks": [c.as_dict() for c in checks],
                "summary": summarize(ok, checks)}


def summarize(ok: bool, checks: list[Check]) -> str:
    if ok:
        schema = next((c for c in checks if c.id == "schema"), None)
        return f"连接成功 · {schema.detail}" if schema else "连接成功"
    failed = next((c for c in checks if not c.ok), None)
    return failed.detail if failed else "连接失败"
