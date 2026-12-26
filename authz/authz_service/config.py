import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENABLED_BACKENDS = ("dap", "ojw")
BACKEND_PREFIX = {"dap": "dap_", "weknora": "wk_", "ojw": "ojw_"}
CAPABILITIES = {"access", "resources", "identity", "admin"}
NAME = re.compile(r"[a-z][a-z0-9_-]*\Z")
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*\Z")


class Deployment(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AUTHZ_", hide_input_in_errors=True)

    enterprise: bool = False


class Settings(Deployment):
    manual_enabled: bool = False
    database_url: SecretStr
    openfga_url: str = "http://localhost:8080"
    keys: str = ""
    enabled_backends: str = ",".join(DEFAULT_ENABLED_BACKENDS)
    sources_file: Path = ROOT / "deploy/sources.yaml"
    authserver_url: str | None = None
    authserver_token_env: str | None = None
    identity_url: str | None = None
    membership_key: SecretStr | None = None
    directory_sync_seconds: float = Field(300, gt=0)
    authserver_sync_seconds: float = Field(60, gt=0)
    access_log_required: bool = True
    access_log_days: int = Field(90, gt=0, le=36500)

    def parsed_enabled_backends(self) -> tuple[str, ...]:
        backends = tuple(dict.fromkeys(item.strip() for item in self.enabled_backends.split(",")))
        if any(item not in BACKEND_PREFIX for item in backends):
            raise ValueError("AUTHZ_ENABLED_BACKENDS requires a nonempty list of dap, weknora or ojw")
        return backends

    @field_validator("authserver_url", "authserver_token_env", "identity_url", "membership_key", mode="before")
    @classmethod
    def empty_optional(cls, value):
        return value or None

    @model_validator(mode="after")
    def membership_configuration(self):
        if self.enterprise and not self.identity_url and not self.membership_key:
            raise ValueError("enterprise deployment requires Identity membership verification")
        if bool(self.identity_url) != bool(self.membership_key):
            raise ValueError("AUTHZ_IDENTITY_URL and AUTHZ_MEMBERSHIP_KEY must be configured together")
        if self.membership_key and not self.membership_key.get_secret_value().strip():
            raise ValueError("AUTHZ_MEMBERSHIP_KEY must not be blank")
        if self.identity_url and not self.identity_url.strip():
            raise ValueError("AUTHZ_IDENTITY_URL must not be blank")
        return self


class Source(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    token_env: str = Field(pattern=r"^[A-Z_][A-Z0-9_]*$")
    principal_prefix: str = Field(pattern=r"^ext:[a-z][a-z0-9_-]*/$")
    resource_prefix: str = Field(pattern=r"^[a-z][a-z0-9_-]*_$")


@dataclass(frozen=True)
class Caller:
    name: str
    capabilities: frozenset[str]
    source: str | None = None


def load_sources(path: Path) -> dict[str, Source]:
    entries = [Source.model_validate(item) for item in yaml.safe_load(path.read_text())["sources"]]
    sources = {item.id: item for item in entries}
    if len(sources) != len(entries) or "platform" in sources:
        raise ValueError("duplicate or reserved source ID")
    for item in entries:
        if item.principal_prefix != f"ext:{item.id}/":
            raise ValueError("principal_prefix must use the source ID")
        if any(other.id != item.id and item.resource_prefix.startswith(other.resource_prefix) for other in entries):
            raise ValueError("resource prefixes overlap")
    return sources


def read_secret(env_name: str) -> str:
    value = os.environ.get(env_name, "") if ENV_NAME.fullmatch(env_name) else ""
    if not value:
        raise ValueError("required credential environment variable is invalid or empty")
    return value
