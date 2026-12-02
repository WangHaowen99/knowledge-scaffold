"""Settings from ``MODELING_ADAPTER_*`` environment variables (no secret values in code or files)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Mapping

PREFIX = "MODELING_ADAPTER_"
IDENTITY_MODES = ("exchange", "static")


def _get(env: Mapping[str, str], name: str, default: str = "") -> str:
    return (env.get(PREFIX + name) or default).strip()


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _get(env, name)
    try:
        return float(raw) if raw else default
    except ValueError as exc:
        raise ValueError(f"{PREFIX}{name} must be a number") from exc


@dataclass(frozen=True)
class Settings:
    # onto-modeling base URL, e.g. http://onto-modeling:8100 (the /api/v1 prefix is added by the client)
    engine_url: str
    # service keys onto-hub calls with: "hub=ONTOHUB_MODELING_KEY:read,write"
    keys: str = ""
    trust_mode: str = "required"
    jwks_url: str = ""
    trust_issuer: str = "swarm"
    # the audience of the delegation token onto-hub forwards (contract modeling-agent/v1 §2)
    delegation_audience: str = "onto-hub"
    tenant: str = "default"
    identity: str = "exchange"
    # exchange identity: Swarm narrows the onto-hub token to ks-auth, auth-server exchanges it (RFC 8693)
    swarm_token_url: str = ""
    ks_audience: str = "ks-auth"
    swarm_scopes: tuple[str, ...] = ("ks:act",)
    # only a label for logs: Swarm keeps the incoming token's actor when it narrows a delegation
    swarm_actor: str = "agent:kb-modeling"
    auth_token_url: str = ""
    auth_client_id: str = "modeling-adapter"
    auth_client_secret: str = field(default="", repr=False)
    auth_audience: str = "knowledge-scaffold"
    # static identity (development and tests only): one fixed onto-modeling account
    static_username: str = ""
    static_password: str = field(default="", repr=False)
    # where base package zips come from (onto-hub) and the key the adapter presents there (ONTOHUB_MODELING_KEY,
    # named <callee>_<caller>_KEY like onto-hub's outbound keys)
    ontohub_url: str = ""
    ontohub_key: str = field(default="", repr=False)
    data_dir: str = "/data"
    poll_s: float = 5.0
    engine_timeout_s: float = 30.0
    # keep a finished run's events this long
    retention_s: float = 7 * 24 * 3600.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        engine_url = _get(env, "ENGINE_URL")
        if not engine_url:
            raise ValueError(f"{PREFIX}ENGINE_URL is required (the onto-modeling base URL)")
        identity = _get(env, "IDENTITY", "exchange")
        if identity not in IDENTITY_MODES:
            raise ValueError(f"{PREFIX}IDENTITY must be one of {', '.join(IDENTITY_MODES)}")
        scopes = tuple(part for part in _get(env, "SWARM_SCOPE", "ks:act").split() if part)
        return cls(
            engine_url=engine_url.rstrip("/"),
            keys=_get(env, "KEYS"),
            trust_mode=_get(env, "TRUST_MODE", "required"),
            jwks_url=_get(env, "JWKS_URL"),
            trust_issuer=_get(env, "TRUST_ISSUER", "swarm"),
            delegation_audience=_get(env, "DELEGATION_AUDIENCE", "onto-hub"),
            tenant=_get(env, "TENANT", "default"),
            identity=identity,
            swarm_token_url=_get(env, "SWARM_TOKEN_URL"),
            ks_audience=_get(env, "KS_AUDIENCE", "ks-auth"),
            swarm_scopes=scopes,
            swarm_actor=_get(env, "SWARM_ACTOR", "agent:kb-modeling"),
            auth_token_url=_get(env, "AUTH_TOKEN_URL"),
            auth_client_id=_get(env, "AUTH_CLIENT_ID", "modeling-adapter"),
            auth_client_secret=_get(env, "AUTH_CLIENT_SECRET"),
            auth_audience=_get(env, "AUTH_AUDIENCE", "knowledge-scaffold"),
            static_username=_get(env, "STATIC_USERNAME"),
            static_password=_get(env, "STATIC_PASSWORD"),
            ontohub_url=_get(env, "ONTOHUB_URL").rstrip("/"),
            ontohub_key=(env.get("ONTOHUB_MODELING_KEY") or "").strip(),
            data_dir=_get(env, "DATA_DIR", "/data"),
            poll_s=_float(env, "POLL_S", 5.0),
            engine_timeout_s=_float(env, "ENGINE_TIMEOUT_S", 30.0),
        )

    def check(self) -> None:
        """Fail at start-up on combinations that cannot work."""
        if self.identity != "exchange":
            return
        required = (("SWARM_TOKEN_URL", self.swarm_token_url), ("AUTH_TOKEN_URL", self.auth_token_url),
                    ("AUTH_CLIENT_SECRET", self.auth_client_secret), ("JWKS_URL", self.jwks_url))
        missing = [name for name, value in required if not value]
        if missing:
            raise ValueError("exchange identity needs " + ", ".join(PREFIX + name for name in missing))
        if self.trust_mode == "off":
            raise ValueError("exchange identity needs the delegation token: set TRUST_MODE to optional or required")
