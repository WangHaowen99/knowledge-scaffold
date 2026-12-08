"""Agent information and the shared settings of the settings page (contract ontology-agent/v1 §7)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from .context import Services
from .identity import Identity

logger = logging.getLogger(__name__)

ADMIN_ROLE = "onto-admin"
BACKEND_CACHE_S = 30.0
BACKEND_TIMEOUT_S = 5.0
AGENTS = (
    ("kb-modeling", "建模", "本体包构建", "modeling-agent/v1"),
    ("kb-consumer", "消费", "本体包消费", "consumer-agent/v1"),
)
# third-party agents Swarm runs without onto-hub (their own harness provider); listed for the settings page,
# their switch is kept here and honoured by the agent switcher, onto-hub cannot check their backend
LISTED_AGENTS = (
    ("deepanalyze", "DeepAnalyze", "长程分析", "harness:deepanalyze"),
)


class AgentInfo:
    def __init__(self, services: Services) -> None:
        self.s = services
        self._backends: dict[str, tuple[float, dict]] = {}

    def _client(self, agent_id: str):
        return self.s.modeling if agent_id == "kb-modeling" else self.s.consumer

    async def _backend(self, agent_id: str, contract: str) -> dict:
        cached = self._backends.get(agent_id)
        if cached and time.monotonic() - cached[0] < BACKEND_CACHE_S:
            return cached[1]
        client = self._client(agent_id)
        out = {"contract": contract, "provider": "", "version": "", "healthy": False}
        try:
            caps, health = await asyncio.wait_for(asyncio.gather(client.capabilities(), client.health()),
                                                  BACKEND_TIMEOUT_S)
            provider = caps.get("provider") or {}
            out.update(contract=caps.get("contract") or contract,
                       provider=provider.get("label") or provider.get("type") or "",
                       version=provider.get("version") or "", healthy=bool(health.get("ok")))
        except (ApiError, asyncio.TimeoutError) as exc:
            logger.info("agent backend %s unavailable: %s", agent_id, type(exc).__name__)
        self._backends[agent_id] = (time.monotonic(), out)
        return out

    def _enabled(self) -> dict:
        return self.s.db.get_kv("agents", {}) or {}

    async def list(self, caller: Caller) -> list[dict]:
        caller.require("read")
        enabled = self._enabled()
        out = []
        for agent_id, name, description, contract in AGENTS:
            backend = await self._backend(agent_id, contract)
            out.append({"id": agent_id, "name": name, "description": description, "version": backend["version"],
                        "enabled": bool(enabled.get(agent_id, True)), "backend": backend})
        for agent_id, name, description, contract in LISTED_AGENTS:
            backend = {"contract": contract, "provider": name, "version": "", "healthy": None}
            out.append({"id": agent_id, "name": name, "description": description, "version": "",
                        "enabled": bool(enabled.get(agent_id, True)), "backend": backend})
        return out

    async def set_enabled(self, caller: Caller, agent_id: str, enabled: bool) -> dict:
        _require_admin(caller)
        if agent_id not in {a[0] for a in (*AGENTS, *LISTED_AGENTS)}:
            raise ApiError("not_found", "没有这个智能体")
        state = self._enabled()
        state[agent_id] = bool(enabled)
        self.s.db.set_kv("agents", state)
        return next(a for a in await self.list(caller) if a["id"] == agent_id)

    # ---- shared settings ------------------------------------------------------------------

    async def _runtime(self) -> dict:
        try:
            return await asyncio.wait_for(self.s.consumer.runtime(), BACKEND_TIMEOUT_S)
        except (ApiError, asyncio.TimeoutError):
            return {}

    async def _count(self, coro: Any) -> int | None:
        try:
            return len(await asyncio.wait_for(coro, BACKEND_TIMEOUT_S))
        except (ApiError, asyncio.TimeoutError) as exc:
            logger.info("count for the shared settings unavailable: %s", type(exc).__name__)
            return None

    async def shared(self, caller: Caller, identity: Identity) -> dict:
        caller.require("read")
        stored = self.s.db.get_kv("shared", {}) or {}
        runtime = await self._runtime()
        model = stored.get("model") or (runtime.get("model") or {}).get("name") or self.s.settings.model_name
        sandbox = stored.get("sandbox")
        if sandbox is None:
            sandbox = (runtime.get("sandbox") or {}).get("mode") == "jiuwenbox"
        kbs = await self._count(self._kbs(identity))
        connectors = await self._count(self._connectors(identity))
        return {"model": {"name": model or ""}, "knowledge": {"kbs": kbs, "packages": await self._packages(caller)},
                "datasources": {"connectors": connectors}, "sandbox": {"enabled": bool(sandbox)}}

    async def _kbs(self, identity: Identity) -> list:
        return await self.s.kb.kbs(await identity.for_audience("kb-gateway", "kb:read"))

    async def _connectors(self, identity: Identity) -> list:
        return await self.s.data.connectors(await identity.for_audience("onto-data", "data:read"))

    async def _packages(self, caller: Caller) -> int | None:
        """Packages the caller can use: visible to them and with a current version (drafts are not counted)."""
        # not in RegistryPort: used when the registry offers it
        listing = getattr(self.s.registry, "list_packages", None)
        if listing is None:
            return None
        try:
            return sum(1 for row, _role in listing(caller) if row.get("current_version"))
        except ApiError:
            return None

    async def put_shared(self, caller: Caller, identity: Identity, body: dict) -> dict:
        _require_admin(caller)
        stored = self.s.db.get_kv("shared", {}) or {}
        name = ((body.get("model") or {}).get("name") or "").strip()
        if name:
            stored["model"] = name
            try:
                await self.s.consumer.set_model(name)
            except ApiError as exc:
                raise ApiError("unavailable", f"模型没能下发给消费适配服务：{exc.message}") from exc
        sandbox = (body.get("sandbox") or {}).get("enabled")
        if isinstance(sandbox, bool):
            stored["sandbox"] = sandbox
        self.s.db.set_kv("shared", stored)
        return await self.shared(caller, identity)


def _require_admin(caller: Caller) -> None:
    caller.require("read")
    if not caller.has_role(ADMIN_ROLE):
        raise ApiError("forbidden", "只有本体包管理员（onto-admin）能改这项设置")
