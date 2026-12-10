"""Deployment-aware settings without making standalone agents depend on onto-hub."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

AGENTS = (("kb-modeling", "建模", "本体包构建"), ("kb-consumer", "消费", "本体包消费"),
          ("deepanalyze", "DeepAnalyze", "长程分析"))


def deployment() -> dict:
    from jiuwenswarm.common.config import get_config, get_default_models
    config = get_config() or {}
    models = get_default_models(config)
    default = next((m for m in models if m.get("is_default")), models[0] if models else {})
    model = (default.get("model_client_config") or {}).get("model_name") or os.getenv("SWARM_MODEL_NAME", "")
    versions = {}
    for agent_id, _, _ in AGENTS:
        path = Path("/opt/kb-suite/experts") / agent_id / "manifest.json"
        try:
            versions[agent_id] = str(json.loads(path.read_text())["version"])
        except (OSError, ValueError, KeyError):
            versions[agent_id] = ""
    return {"ontology": bool(os.getenv("ONTOHUB_AGENT_KEY")), "model": model, "versions": versions,
            "deepanalyze": bool(os.getenv("DA_BASE_URL"))}


class Settings:
    def __init__(self, forwarder: Any, host: Any, client: Any, *, environment=deployment, state_root=None):
        self.forwarder, self.host, self.client = forwarder, host, client
        self.environment = environment
        self.state_root = state_root
        self._lock = asyncio.Lock()

    async def _user(self, principal: str) -> str:
        # Identity is verified by the same delegation path as the existing plugin calls.
        me = await self.forwarder.whoami(principal)
        return str(me.get("user") or "local")

    def _path(self, user: str) -> Path:
        if self.state_root is None:
            from jiuwenswarm.common.paths import get_user_workspace_dir
            root = get_user_workspace_dir() / "kb-suite" / "agent-settings"
        else:
            root = Path(self.state_root)
        # Native expert installations belong to this Swarm instance, so their switches share its scope.
        return root / "deployment.json"

    def _read(self, user: str) -> dict:
        try:
            value = json.loads(self._path(user).read_text())
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    async def _get(self, principal: str, service: str, path: str) -> Any:
        result = await asyncio.wait_for(self.forwarder.request(principal, {
            "service": service, "method": "GET", "path": path}), 8)
        if result["status"] >= 400:
            raise RuntimeError("settings source unavailable")
        return result["body"]

    async def view(self, principal: str, *, agents_only: bool = False) -> dict:
        user = await self._user(principal)
        env, saved = self.environment(), self._read(user)
        hub_agents, hub_shared, kbs = None, None, None
        # The task switcher must not wait for unrelated knowledge and datasource statistics.
        requests = [] if agents_only else [("kbs", self._get(principal, "kb", "/v1/kbs"))]
        if env["ontology"]:
            requests.append(("agents", self._get(principal, "hub", "/v1/agents")))
            if not agents_only:
                requests.append(("shared", self._get(principal, "hub", "/v1/shared-settings")))
        answers = await asyncio.gather(*(r[1] for r in requests), return_exceptions=True)
        found = {name: None if isinstance(answer, BaseException) else answer
                 for (name, _), answer in zip(requests, answers)}
        kbs, hub_agents, hub_shared = found.get("kbs"), found.get("agents"), found.get("shared")
        by_id = {a["id"]: a for a in hub_agents or [] if isinstance(a, dict) and a.get("id")}
        agents = []
        for agent_id, name, description in AGENTS:
            remote = by_id.get(agent_id, {})
            available = env["deepanalyze"] if agent_id == "deepanalyze" else bool(
                env["ontology"] and remote and (remote.get("backend") or {}).get("healthy"))
            agents.append({"id": agent_id, "name": name, "description": description,
                           "version": remote.get("version") or env["versions"].get(agent_id, ""),
                           "available": available,
                           "enabled": available and saved.get(agent_id, remote.get("enabled", True)) is not False,
                           "status": "" if available else ("暂未启用" if not env["ontology"] else "服务暂不可用")})
        if agents_only:
            return {"agents": agents, "ontology_enabled": env["ontology"]}
        shared = hub_shared or {}
        knowledge = shared.get("knowledge") or {}
        return {"agents": agents, "model": {"name": env["model"], "deepanalyze": os.getenv("DA_MODEL_NAME", "")},
                "knowledge": {"kbs": len(kbs.get("items", [])) if isinstance(kbs, dict) else None,
                              "packages": knowledge.get("packages") if env["ontology"] else 0},
                "datasources": {"connectors": (shared.get("datasources") or {}).get("connectors"),
                                "available": env["ontology"]},
                "sandbox": {"enabled": (shared.get("sandbox") or {}).get("enabled") is True},
                "ontology_enabled": env["ontology"]}

    async def toggle(self, principal: str, params: dict) -> dict:
        async with self._lock:
            return await self._toggle(principal, params)

    async def _toggle(self, principal: str, params: dict) -> dict:
        agent_id, enabled = params.get("id"), params.get("enabled")
        if agent_id not in {a[0] for a in AGENTS} or not isinstance(enabled, bool):
            raise ValueError("智能体或开关值无效")
        current = await self.view(principal)
        agent = next(a for a in current["agents"] if a["id"] == agent_id)
        if not agent["available"]:
            raise ValueError("该智能体的服务尚未启用")
        if agent["enabled"] == enabled:
            return current
        user = await self._user(principal)
        if agent_id != "deepanalyze":
            result = await self.forwarder.request(principal, {"service": "hub", "method": "PUT",
                "path": f"/v1/agents/{agent_id}", "body": {"enabled": enabled}})
            if result["status"] >= 400:
                raise ValueError("没有权限修改该智能体，或服务暂不可用")
        # Native uninstall removes the local package. Restore the image's package before enabling again.
        if enabled:
            exists, payload = await self.host.call(self.client(), "agent_templates.show", {"id": agent_id},
                                                    session_id=None, user_id=None if user == "local" else user)
            if not exists or not payload.get("template"):
                package = Path(os.getenv("KB_SUITE_EXPERTS", "/opt/kb-suite/experts")) / agent_id
                ok, _ = await self.host.call(self.client(), "agent_templates.import_local", {"path": str(package)},
                                             session_id=None, user_id=None if user == "local" else user)
                if not ok:
                    raise ValueError("智能体安装包未能恢复，请重试")
        method = "agent_templates.install" if enabled else "agent_templates.uninstall"
        ok, _ = await self.host.call(self.client(), method, {"id": agent_id}, session_id=None,
                                     user_id=None if user == "local" else user)
        if not ok:
            raise ValueError("智能体状态未能保存，请重试")
        path = self._path(user)
        state = self._read(user)
        state[agent_id] = enabled
        path.parent.mkdir(parents=True, exist_ok=True)
        import tempfile
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as stream:
            json.dump(state, stream)
            temporary = Path(stream.name)
        temporary.replace(path)
        return await self.view(principal)
