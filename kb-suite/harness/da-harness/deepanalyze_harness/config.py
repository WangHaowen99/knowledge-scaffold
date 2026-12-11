"""Provider-owned configuration (frozen; unknown keys are rejected).

Two kinds of hosts create this harness:

* a host that knows the provider (the da-analyst plugin) passes the DA keys
  directly;
* an openJiuwen team spawning a third-party provider member passes only the
  keys every provider shares (``cwd``, ``env``, ``skills`` ...). Those are
  accepted, and the engine settings fall back to ``<prefix>*`` variables
  (``DA_*`` for DeepAnalyze) read from that ``env`` mapping, then from the
  process environment. ``cwd`` is kept: files DA pushes are fetched into it
  when the start context names no working directory.

Swarm trust (contract swarm-trust/v1, see ``trust.py``): a plugin host passes
the user's principal token as ``trust_principal``; a team passes the member's
ticket in ``env`` as ``SWARM_TRUST_TICKET``. The ticket is read from that
mapping only, never from the process environment: it names one user.
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit
from dataclasses import dataclass, field, fields
from typing import Any, Iterable, Mapping

# Keys an openJiuwen host hands every provider package; DA has no use for them.
HOST_KEYS = frozenset({
    "inherit_process_env", "skills", "skill_conflict", "cli_path", "system_prompt_mode", "model", "effort",
})

# Config field -> environment variable (after the engine prefix) consulted when the field is absent.
ENV_FALLBACKS = {
    "base_url": "BASE_URL",
    "tenant_id": "TENANT_ID",
    "kb_ids": "KB_IDS",
    "kb_catalog_url": "KB_CATALOG_URL",
    "kb_catalog_key_env": "KB_CATALOG_KEY_ENV",
    "kb_gateway_url": "KB_GATEWAY_URL",
    "mcp_bridge_host": "MCP_BRIDGE_HOST",
}

BOOL_ENV_FALLBACKS = {
    "require_delegation": "REQUIRE_DELEGATION",
    "require_kb_scope": "REQUIRE_KB_SCOPE",
    "context_tenant_required": "CONTEXT_TENANT_REQUIRED",
}


def normalize_kb_ids(values: Iterable[Any]) -> tuple[str, ...]:
    """Keep only non-empty string IDs, with stable order and no duplicates."""
    return tuple(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and value.strip()))


@dataclass(frozen=True)
class DeepAnalyzeConfig:
    """How to reach one DA engine.

    Secrets never live in config values: ``secret_env`` / ``kb_catalog_key_env``
    name the environment variables holding them.
    """

    base_url: str
    secret_env: str = "DA_ENGINE_SECRET"
    tenant_id: str = ""
    session_prefix: str = ""
    kb_ids: tuple[str, ...] = ()
    # Knowledge-base catalog (kb-service ``GET /v1/kbs``) used when no kb_ids are
    # given: DA hides its knowledge tools without a scope, so a team member
    # searches every knowledge base of the tenant, re-listed before each turn.
    kb_catalog_url: str = ""
    kb_catalog_key_env: str = ""
    # Host name DA uses to reach this process for bridged MCP servers; empty
    # disables the bridge (and the MCP_TOOLS capability is then unused).
    mcp_bridge_host: str = ""
    agent_type: str = ""
    max_turns: int | None = None
    connect_timeout_s: float = 10.0
    read_idle_timeout_s: float = 90.0
    reconnect_max_attempts: int = 5
    reconnect_backoff_s: float = 1.0
    abort_wait_s: float = 15.0
    # Cancellation/cleanup can leave a conversation temporarily ENGINE_BUSY;
    # a turn rejected before any output is retried for up to busy_retry_s.
    busy_retry_s: float = 180.0
    busy_poll_s: float = 3.0
    unanswered_reply: str = "（当前无法向用户提问，请基于已有信息继续完成任务）"
    # Host working directory for files DA pushes (``push_file``); the start
    # context's ``cwd`` wins. Empty and no context cwd: files stay on DA.
    cwd: str = ""
    # Largest pushed file fetched into the working directory (DA's own default cap).
    max_file_bytes: int = 104_857_600
    # Swarm trust: the user's principal token (plugin host) or ticket (team member); neither = no delegation
    trust_principal: str = field(default="", repr=False, compare=False)
    trust_ticket: str = field(default="", repr=False, compare=False)
    # Swarm's web port inside its container (``SWARM_TRUST_URL``); default http://127.0.0.1:$FRONTEND_PORT
    trust_url: str = ""
    # Multi-user deployments can forbid execution without a user delegation.
    require_delegation: bool = False
    # A knowledge-dependent expert can require a non-empty effective scope.
    require_kb_scope: bool = False
    # Enterprise hosts supply a verified routing identity per context. Never use
    # a process-wide tenant for these sessions; standalone behavior is unchanged.
    context_tenant_required: bool = False
    # kb-gateway for the session binding; default: ``kb_catalog_url`` without ``/v1/kbs``
    kb_gateway_url: str = ""
    # Legacy composer context, read only when the independent gateway context does not exist.
    hub_url: str = ""
    hub_key_env: str = "ONTOHUB_AGENT_KEY"
    # Optional per-session/per-turn model override passed in DA/LF runtimeConfig.modelConfig.
    # Secrets stay in memory only (repr=False, never logged).
    model_config: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)
    # Environment handed over by the host; consulted for secrets.
    env: Mapping[str, str] = field(default_factory=dict, repr=False, compare=False)

    def getenv(self, name: str) -> str:
        return self.env.get(name) or os.environ.get(name, "")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None, *, env_prefix: str = "DA_") -> "DeepAnalyzeConfig":
        """Validate a host mapping; ``env_prefix`` names the engine's variables (``DA_``, ``LF_`` ...)."""
        data = {k: v for k, v in dict(raw or {}).items() if k not in HOST_KEYS}
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"unknown deepanalyze config keys: {', '.join(unknown)}")
        env = {str(k): str(v) for k, v in dict(data.get("env") or {}).items()}
        data["env"] = env
        for key, suffix in ENV_FALLBACKS.items():
            if not data.get(key):
                var = env_prefix + suffix
                value = env.get(var) or os.environ.get(var, "")
                if value:
                    data[key] = value
        for key, suffix in BOOL_ENV_FALLBACKS.items():
            if key not in data:
                var = env_prefix + suffix
                value = env.get(var, os.environ.get(var))
                if value is not None:
                    data[key] = value
            if key in data:
                data[key] = _boolean(data[key], key)
        if "max_file_bytes" not in data:
            variable = env_prefix + "MAX_FILE_BYTES"
            value = env.get(variable, os.environ.get(variable))
            if value is not None:
                data["max_file_bytes"] = value
        data.setdefault("secret_env", f"{env_prefix}ENGINE_SECRET")
        if not data.get("trust_ticket"):
            data["trust_ticket"] = env.get("SWARM_TRUST_TICKET", "")
        if not data.get("trust_url"):
            data["trust_url"] = env.get("SWARM_TRUST_URL") or os.environ.get("SWARM_TRUST_URL", "")
        if not data.get("hub_url"):
            data["hub_url"] = env.get("ONTOHUB_URL") or os.environ.get("ONTOHUB_URL", "")
        for key in ("trust_principal", "trust_ticket", "trust_url", "kb_gateway_url"):
            data[key] = str(data.get(key) or "").strip()
        hub_url = str(data.get("hub_url") or "").strip()
        if hub_url and urlsplit(hub_url).scheme not in ("http", "https"):
            raise ValueError("hub_url (or ONTOHUB_URL) must be an http(s) URL")
        data["hub_url"] = hub_url.rstrip("/")
        base_url = str(data.get("base_url") or "").strip()
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"base_url (or {env_prefix}BASE_URL) must be an http(s) URL")
        data["base_url"] = base_url.rstrip("/")
        kb_ids = data.get("kb_ids") or ()
        if isinstance(kb_ids, str):
            kb_ids = [part for part in kb_ids.split(",") if part.strip()]
        data["kb_ids"] = normalize_kb_ids(kb_ids)
        for key in ("connect_timeout_s", "read_idle_timeout_s", "reconnect_backoff_s", "abort_wait_s",
                    "busy_retry_s", "busy_poll_s"):
            if key in data:
                data[key] = float(data[key])
                if data[key] <= 0:
                    raise ValueError(f"deepanalyze config {key} must be positive")
        if "reconnect_max_attempts" in data:
            data["reconnect_max_attempts"] = max(0, int(data["reconnect_max_attempts"]))
        if data.get("max_turns") is not None:
            data["max_turns"] = int(data["max_turns"])
        if "max_file_bytes" in data:
            data["max_file_bytes"] = max(0, int(data["max_file_bytes"]))
        raw_model_cfg = data.get("model_config")
        if raw_model_cfg:
            if not isinstance(raw_model_cfg, Mapping):
                raise ValueError("deepanalyze config model_config must be a mapping")
            data["model_config"] = _normalize_model_config(raw_model_cfg)
        else:
            data["model_config"] = {}
        data["cwd"] = str(data.get("cwd") or "")
        return cls(**data)


def _boolean(value: Any, key: str) -> bool:
    """Parse policy flags without treating the string ``false`` as truthy."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    raise ValueError(f"deepanalyze config {key} must be a boolean")


def _normalize_model_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a runtimeConfig.modelConfig dict."""
    model = str(raw.get("model") or "").strip()
    base_url = str(raw.get("baseUrl") or raw.get("base_url") or raw.get("api_base") or "").strip().rstrip("/")
    api_key = str(raw.get("apiKey") or raw.get("api_key") or "").strip()
    provider = str(raw.get("provider") or "openai").strip() or "openai"
    if not model:
        raise ValueError("model_config.model must be non-empty")
    parts = urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("model_config.baseUrl must be an http(s) URL")
    if not api_key:
        raise ValueError("model_config.apiKey must be non-empty")
    normalized: dict[str, Any] = {
        "provider": provider,
        "baseUrl": base_url,
        "apiKey": api_key,
        "model": model,
    }
    if raw.get("temperature") is not None:
        normalized["temperature"] = float(raw["temperature"])
    if raw.get("topP") is not None or raw.get("top_p") is not None:
        normalized["topP"] = float(raw.get("topP") if raw.get("topP") is not None else raw["top_p"])
    if raw.get("maxTokens") is not None or raw.get("max_tokens") is not None:
        normalized["maxTokens"] = int(raw.get("maxTokens") if raw.get("maxTokens") is not None else raw["max_tokens"])
    return normalized
