"""Settings from the environment (``CONSUMER_ADAPTER_*``). No secret value lives in configuration files."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

IDENTITY_MODES = ("exchange", "static")
GATEWAY_MODES = ("relay", "direct")
SANDBOX_MODES = ("jiuwenbox", "local")
# names of env vars, not secrets: onto-data's gateway key (what onto-hub sends as token_env) and the older name
DEFAULT_GATEWAY_TOKEN_ENV = "ONTODATA_GATEWAY_KEY"  # noqa: S105
DEFAULT_GATEWAY_TOKEN_ENVS = "ONTODATA_GATEWAY_KEY,CONSUMER_ADAPTER_GATEWAY_TOKEN"  # noqa: S105
DEFAULT_MODEL_BASE_URL_ENV = "CONSUMER_ADAPTER_MODEL_BASE_URL"


def _names(value: str, default: str) -> frozenset[str]:
    parts = (value or default).replace(";", ",").split(",")
    return frozenset(p.strip() for p in parts if p.strip())


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _choice(env: Mapping[str, str], name: str, default: str, allowed: tuple[str, ...]) -> str:
    value = (env.get(name) or default).strip().lower()
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}")
    return value


@dataclass(frozen=True)
class Settings:
    engine_url: str
    keys_spec: str
    trust_mode: str = "required"
    jwks_url: str = ""
    trust_issuer: str = "swarm"
    trust_audience: str = "onto-hub"
    tenant: str = "default"
    identity: str = "exchange"
    # delegation (aud=onto-hub) → Swarm → token for auth-server (aud=ks-auth)
    swarm_token_url: str = ""
    swarm_audience: str = "ks-auth"
    swarm_scope: str = "ks:act"
    swarm_actor: str = "agent:kb-consumer"
    # RFC 8693 exchange at auth-server
    auth_token_url: str = ""
    auth_client_id: str = "consumer-adapter"
    auth_client_secret: str = field(default="", repr=False)
    auth_audience: str = "knowledge-scaffold"
    # a consumer account: every call in static mode; system settings (model) in both modes
    service_username: str = ""
    service_password: str = field(default="", repr=False)
    gateway_mode: str = "relay"
    relay_url: str = ""
    gateway_token_envs: frozenset[str] = frozenset(DEFAULT_GATEWAY_TOKEN_ENVS.split(","))
    gateway_timeout_s: int = 30
    gateway_max_rows: int = 200
    hub_url: str = ""
    hub_key: str = field(default="", repr=False)
    sandbox_mode: str = "local"
    script_timeout_s: int = 300
    model_base_url_envs: frozenset[str] = frozenset({DEFAULT_MODEL_BASE_URL_ENV})
    sessions_per_workspace: int = 100
    max_package_mb: int = 64
    data_dir: str = "/data"
    run_ttl_s: int = 86400

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        engine_url = (env.get("CONSUMER_ADAPTER_ENGINE_URL") or "").strip()
        if not engine_url:
            raise ValueError("CONSUMER_ADAPTER_ENGINE_URL is required (the consumer backend, e.g. port 5055)")
        settings = cls(
            engine_url=engine_url,
            keys_spec=env.get("CONSUMER_ADAPTER_KEYS") or "",
            trust_mode=_choice(env, "CONSUMER_ADAPTER_TRUST_MODE", "required", ("off", "optional", "required")),
            jwks_url=(env.get("CONSUMER_ADAPTER_JWKS_URL") or "").strip(),
            trust_issuer=(env.get("CONSUMER_ADAPTER_TRUST_ISSUER") or "swarm").strip(),
            trust_audience=(env.get("CONSUMER_ADAPTER_TRUST_AUDIENCE") or "onto-hub").strip(),
            tenant=(env.get("CONSUMER_ADAPTER_TENANT") or "default").strip(),
            identity=_choice(env, "CONSUMER_ADAPTER_IDENTITY", "exchange", IDENTITY_MODES),
            swarm_token_url=(env.get("CONSUMER_ADAPTER_SWARM_TOKEN_URL") or "").strip(),
            swarm_audience=(env.get("CONSUMER_ADAPTER_SWARM_AUDIENCE") or "ks-auth").strip(),
            swarm_scope=(env.get("CONSUMER_ADAPTER_SWARM_SCOPE") or "ks:act").strip(),
            swarm_actor=(env.get("CONSUMER_ADAPTER_SWARM_ACTOR") or "agent:kb-consumer").strip(),
            auth_token_url=(env.get("CONSUMER_ADAPTER_AUTH_TOKEN_URL") or "").strip(),
            auth_client_id=(env.get("CONSUMER_ADAPTER_AUTH_CLIENT_ID") or "consumer-adapter").strip(),
            auth_client_secret=env.get("CONSUMER_ADAPTER_AUTH_CLIENT_SECRET") or "",
            auth_audience=(env.get("CONSUMER_ADAPTER_AUTH_AUDIENCE") or "knowledge-scaffold").strip(),
            service_username=(env.get("CONSUMER_ADAPTER_SERVICE_USERNAME") or "").strip(),
            service_password=env.get("CONSUMER_ADAPTER_SERVICE_PASSWORD") or "",
            gateway_mode=_choice(env, "CONSUMER_ADAPTER_GATEWAY_MODE", "relay", GATEWAY_MODES),
            relay_url=(env.get("CONSUMER_ADAPTER_RELAY_URL") or "").strip(),
            gateway_token_envs=_names(env.get("CONSUMER_ADAPTER_GATEWAY_TOKEN_ENVS", ""), DEFAULT_GATEWAY_TOKEN_ENVS),
            gateway_timeout_s=_int(env, "CONSUMER_ADAPTER_GATEWAY_TIMEOUT_S", 30),
            gateway_max_rows=_int(env, "CONSUMER_ADAPTER_GATEWAY_MAX_ROWS", 200),
            hub_url=(env.get("CONSUMER_ADAPTER_HUB_URL") or "").strip(),
            hub_key=env.get("ONTOHUB_CONSUMER_KEY") or "",
            sandbox_mode=_choice(env, "CONSUMER_ADAPTER_SANDBOX_MODE", "local", SANDBOX_MODES),
            script_timeout_s=_int(env, "CONSUMER_ADAPTER_SCRIPT_TIMEOUT_S", 300),
            model_base_url_envs=_names(env.get("CONSUMER_ADAPTER_MODEL_BASE_URL_ENVS", ""), DEFAULT_MODEL_BASE_URL_ENV),
            sessions_per_workspace=_int(env, "CONSUMER_ADAPTER_SESSIONS_PER_WORKSPACE", 100),
            max_package_mb=_int(env, "CONSUMER_ADAPTER_MAX_PACKAGE_MB", 64),
            data_dir=(env.get("CONSUMER_ADAPTER_DATA_DIR") or "/data").strip(),
            run_ttl_s=_int(env, "CONSUMER_ADAPTER_RUN_TTL_S", 86400),
        )
        settings.check()
        return settings

    def check(self) -> None:
        """Fail at start-up on combinations that cannot work, instead of on the first request."""
        if self.identity == "exchange":
            required = (
                ("CONSUMER_ADAPTER_SWARM_TOKEN_URL", self.swarm_token_url),
                ("CONSUMER_ADAPTER_AUTH_TOKEN_URL", self.auth_token_url),
                ("CONSUMER_ADAPTER_AUTH_CLIENT_SECRET", self.auth_client_secret),
            )
            missing = [name for name, value in required if not value]
            if missing:
                raise ValueError(f"identity=exchange needs {', '.join(missing)}")
            if self.trust_mode == "off":
                raise ValueError("identity=exchange needs CONSUMER_ADAPTER_TRUST_MODE optional or required")
        if self.identity == "static" and not (self.service_username and self.service_password):
            raise ValueError("identity=static needs CONSUMER_ADAPTER_SERVICE_USERNAME and _PASSWORD")
        if self.gateway_mode == "relay" and not self.relay_url:
            raise ValueError("gateway mode relay needs CONSUMER_ADAPTER_RELAY_URL "
                             "(how the consumer reaches this service)")
        if self.sessions_per_workspace < 1:
            raise ValueError("CONSUMER_ADAPTER_SESSIONS_PER_WORKSPACE must be at least 1")

    @property
    def max_package_bytes(self) -> int:
        return self.max_package_mb * 1024 * 1024

    @property
    def has_service_account(self) -> bool:
        return bool(self.service_username and self.service_password)
