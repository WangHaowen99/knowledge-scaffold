"""Provider configuration (frozen; unknown keys are rejected).

The expert manifest's ``runtime.config`` is usually empty: where onto-hub is
and which key to show come from the environment of the Swarm container
(``ONTOHUB_URL``, ``ONTOHUB_AGENT_KEY``, ``SWARM_TRUST_URL``), read first from
the ``env`` the host hands over, then from the process. Secrets never live in
config values: ``agent_key_env`` names the variable holding the service key.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from typing import Any, Mapping
from urllib.parse import urlsplit

# Keys an openJiuwen host hands every provider package; this provider has no use for them.
HOST_KEYS = frozenset({
    "inherit_process_env", "skills", "skill_conflict", "cli_path", "system_prompt_mode", "model", "effort",
})
_FLOAT_KEYS = ("connect_timeout_s", "read_idle_timeout_s", "reconnect_backoff_s", "abort_wait_s")


def _positive(key: str, value: Any) -> float:
    number = float(value)
    if number <= 0:
        raise ValueError(f"onto-harness config {key} must be positive")
    return number


@dataclass(frozen=True)
class OntoHarnessConfig:
    """How to reach onto-hub and Swarm's token endpoint."""

    hub_url: str = ""
    agent_key_env: str = "ONTOHUB_AGENT_KEY"
    # Swarm's web port inside its container; default http://127.0.0.1:$FRONTEND_PORT
    trust_url: str = ""
    connect_timeout_s: float = 10.0
    # onto-hub sends a keep-alive comment at least this often while a run is open
    read_idle_timeout_s: float = 120.0
    reconnect_max_attempts: int = 5
    reconnect_backoff_s: float = 1.0
    abort_wait_s: float = 15.0
    # Host's system prompt (the expert's prompt sections) handed to onto-hub as run instructions
    max_instructions_chars: int = 8000
    # A package version an artifact links to is fetched into the working directory up to this size
    max_file_bytes: int = 67_108_864
    # Fallback working directory when the start context names none
    cwd: str = ""
    # Environment handed over by the host; consulted before the process environment.
    env: Mapping[str, str] = field(default_factory=dict, repr=False, compare=False)

    def getenv(self, name: str) -> str:
        return self.env.get(name) or os.environ.get(name, "")

    @property
    def agent_key(self) -> str:
        return self.getenv(self.agent_key_env)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> "OntoHarnessConfig":
        data = {key: value for key, value in dict(raw or {}).items() if key not in HOST_KEYS}
        unknown = sorted(set(data) - {f.name for f in fields(cls)})
        if unknown:
            raise ValueError(f"unknown onto-harness config keys: {', '.join(unknown)}")
        env = {str(key): str(value) for key, value in dict(data.get("env") or {}).items()}
        data["env"] = env
        hub_url = str(data.get("hub_url") or env.get("ONTOHUB_URL") or os.environ.get("ONTOHUB_URL", "")).strip()
        if hub_url:
            parts = urlsplit(hub_url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError("hub_url (or ONTOHUB_URL) must be an http(s) URL")
        data["hub_url"] = hub_url.rstrip("/")
        trust_url = data.get("trust_url") or env.get("SWARM_TRUST_URL") or os.environ.get("SWARM_TRUST_URL", "")
        data["trust_url"] = str(trust_url).strip().rstrip("/")
        for key in _FLOAT_KEYS:
            if key in data:
                data[key] = _positive(key, data[key])
        for key in ("reconnect_max_attempts", "max_instructions_chars", "max_file_bytes"):
            if key in data:
                data[key] = max(0, int(data[key]))
        data["cwd"] = str(data.get("cwd") or "")
        data["agent_key_env"] = str(data.get("agent_key_env") or "ONTOHUB_AGENT_KEY")
        return cls(**data)
