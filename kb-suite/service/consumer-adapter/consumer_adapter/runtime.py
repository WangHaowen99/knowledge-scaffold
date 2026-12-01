"""Where the consumer runs scripts and which model it answers with (contract consumer-agent/v1 §7).

The consumer chooses the script sandbox from its cold-start environment (``SANDBOX_EXECUTION_MODE``:
``legacy`` = local subprocess, ``prefer`` = jiuwenbox) and exposes it on no API, so the deployment
declares the same thing here with ``CONSUMER_ADAPTER_SANDBOX_MODE``. The script timeout and the model
are read from ``GET /api/system-config`` (any signed-in consumer user may read it); changing the model
is ``PATCH /api/system-config`` section ``llm`` and needs a consumer ``admin`` account.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Mapping

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from .config import Settings
from .engine import EngineClient, EngineError, is_web_url
from .identity import EngineAuth, with_engine_token

logger = logging.getLogger(__name__)


LOCAL = {"mode": "local", "network": "on", "files": "workspace"}
# the consumer tries jiuwenbox only for nl2sql_http and mindsdb data sources; a package here is bound to the data
# gateway (api_gateway), so its scripts fall back to a local subprocess (logged there as SANDBOX_SECURITY_FALLBACK)
GATEWAY_FALLBACK = "数据源是数据网关（api_gateway）时消费端不进沙箱，脚本在消费端旁的子进程里运行"


def sandbox_view(settings: Settings, timeout_s: int) -> dict[str, Any]:
    """What the deployment configured, and under ``effective`` how a package's script actually runs."""
    if settings.sandbox_mode == "jiuwenbox":
        # jiuwenbox would mount the package read-only and allow egress only to the run's data proxy
        return {"mode": "jiuwenbox", "network": "off", "files": "read_only_package", "timeout_s": timeout_s,
                "effective": {**LOCAL, "reason": GATEWAY_FALLBACK}}
    return {**LOCAL, "timeout_s": timeout_s, "effective": dict(LOCAL)}


def effective_model(config: Mapping[str, Any]) -> str | None:
    """The default main profile when one is set, else the ``llm`` section."""
    profiles = config.get("llm_profiles") if isinstance(config.get("llm_profiles"), Mapping) else {}
    for profile in profiles.get("profiles") or []:
        if isinstance(profile, Mapping) and profile.get("is_default") and profile.get("model"):
            return str(profile["model"])
    llm = config.get("llm") if isinstance(config.get("llm"), Mapping) else {}
    return str(llm.get("model") or "") or None


def _script_timeout(config: Mapping[str, Any], default: int) -> int:
    agent = config.get("agent") if isinstance(config.get("agent"), Mapping) else {}
    value = agent.get("execute_script_timeout")
    return value if isinstance(value, int) and value > 0 else default


async def _read_config(engine: EngineClient, auth: EngineAuth, settings: Settings,
                       caller: Caller | None) -> dict[str, Any] | None:
    async def read(token: str) -> Any:
        return await engine.json("GET", "/api/system-config", token=token)

    try:
        if settings.has_service_account:
            return await engine.json("GET", "/api/system-config", token=await auth.service_token())
        if caller is not None and caller.delegation is not None:
            return await with_engine_token(auth, caller, read)
    except ApiError as exc:
        logger.info("cannot read the consumer system config: %s", exc.code)
    return None


async def runtime_view(settings: Settings, engine: EngineClient, auth: EngineAuth,
                       caller: Caller | None) -> dict[str, Any]:
    config = await _read_config(engine, auth, settings, caller) or {}
    return {"sandbox": sandbox_view(settings, _script_timeout(config, settings.script_timeout_s)),
            "model": {"name": effective_model(config)}}


async def set_model(settings: Settings, engine: EngineClient, auth: EngineAuth, name: str,
                    base_url_env: str | None) -> dict[str, Any]:
    data: dict[str, Any] = {"model": name}
    if base_url_env:
        if base_url_env not in settings.model_base_url_envs:
            raise ApiError("bad_request", f"base_url_env {base_url_env!r} 不在 CONSUMER_ADAPTER_MODEL_BASE_URL_ENVS 里")
        base_url = os.environ.get(base_url_env, "").strip()
        if not is_web_url(base_url):
            raise ApiError("bad_request", f"{base_url_env} 没有配置成 http(s) 地址")
        data["base_url"] = base_url
    token = await auth.service_token()
    try:
        await engine.call("PATCH", "/api/system-config", token=token, json_body={"section": "llm", "data": data})
    except EngineError as exc:
        if exc.engine_status == 403:
            raise ApiError("forbidden", "消费端服务账号不是管理员，改不了模型") from exc
        raise
    return await runtime_view(settings, engine, auth, None)
