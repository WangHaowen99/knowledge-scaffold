"""Configuration for authz-admin."""

from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AUTHZ_ADMIN_", extra="ignore")

    enterprise: bool = False
    identity_url: str = ""
    membership_key: SecretStr = SecretStr("")
    manager_url: str = ""
    platform_role_ids: str = ""
    platform_permissions: str = ""

    auth_server_url: str = ""
    auth_server_admin_token: SecretStr = SecretStr("")
    authz_url: str = ""
    authz_admin_key: SecretStr = SecretStr("")
    authz_access_key: SecretStr = SecretStr("")
    weknora_adapter_url: str = ""
    weknora_adapter_key: SecretStr = SecretStr("")
    weknora_adapter_admin_key: SecretStr = SecretStr("")
    kb_auth_jwks_url: str = ""
    kb_auth_issuer: str = "kb-auth"
    kb_auth_audience: str = "swarm"
    kb_auth_admin_roles: str = "kb-admin,swarm-admin"

    request_timeout: float = 20.0
    sync_timeout: float = 75.0
    session_ttl_seconds: int = 18000
    admin_recheck_seconds: int = 60
    jwks_cache_seconds: int = 300
    max_sessions: int = 32
    allowed_hosts: str = "localhost,127.0.0.1"
    static_dir: str = ""

    def normalized_allowed_hosts(self) -> list[str]:
        hosts = [item.strip() for item in self.allowed_hosts.split(",") if item.strip()]
        return hosts or ["localhost", "127.0.0.1"]

    def normalized_admin_roles(self) -> set[str]:
        return {item.strip() for item in self.kb_auth_admin_roles.split(",") if item.strip()}
