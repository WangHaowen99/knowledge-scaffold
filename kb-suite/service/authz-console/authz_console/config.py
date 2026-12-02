"""Configuration and file loaders for authz-console."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_SERVICE_FALLBACKS: dict[str, str] = {
    "weknora": "weknora-adapter",
    "da": "da-kb-adapter",
    "dap": "da-kb-adapter",
    "kb-service": "kb-service",
}

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def resolve_backend_service_name(backend_id: str, base_url: str | None = None) -> str:
    """Resolve adapter/service name from backends.yaml base_url hostname or backend_id mapping."""
    if base_url:
        try:
            host = (urlparse(str(base_url)).hostname or "").strip()
        except ValueError:
            host = ""
        if host and host.lower() not in _LOCAL_HOSTS:
            return host
    return BACKEND_SERVICE_FALLBACKS.get(backend_id, backend_id)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CONSOLE_", extra="ignore")

    auth_server_url: str = ""
    gateway_url: str = ""
    gateway_key: SecretStr = SecretStr("")
    authz_url: str = ""
    authz_access_key: SecretStr = SecretStr("")
    authz_admin_key: SecretStr = SecretStr("")
    weknora_adapter_url: str = ""
    weknora_adapter_key: SecretStr = SecretStr("")
    backends_file: str = ""
    preset_accounts_file: str = ""
    user_token_header: str = "X-End-User-Token"
    request_timeout: float = 15.0
    session_ttl_seconds: int = 1800
    max_sessions: int = 32
    allowed_hosts: str = "localhost,127.0.0.1"
    static_dir: str = ""

    def normalized_allowed_hosts(self) -> list[str]:
        hosts = [item.strip() for item in self.allowed_hosts.split(",") if item.strip()]
        return hosts or ["localhost", "127.0.0.1"]


@dataclass(frozen=True)
class BackendManifestEntry:
    id: str
    label: str
    service_name: str
    id_prefix: str
    authz: bool
    default: bool
    optional: bool


@dataclass(frozen=True)
class PresetAccount:
    username: str
    password: str
    label: str


def load_backends_manifest(path: str) -> dict[str, BackendManifestEntry]:
    if not path:
        return {}
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    raw = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
    items = raw.get("backends") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return {}
    entries: dict[str, BackendManifestEntry] = {}
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        backend_id = str(item["id"])
        base_url = str(item.get("base_url") or "").strip() or None
        entries[backend_id] = BackendManifestEntry(
            id=backend_id,
            label=str(item.get("label") or backend_id),
            service_name=resolve_backend_service_name(backend_id, base_url),
            id_prefix=str(item.get("id_prefix") or ""),
            authz=bool(item.get("authz", False)),
            default=bool(item.get("default", False)),
            optional=bool(item.get("optional", False)),
        )
    return entries


def load_preset_accounts(path: str) -> tuple[list[PresetAccount], str | None]:
    """Load optional preset accounts JSON file.

    Returns ``(accounts, error_message)``. Only regular files with mode 0600 are accepted.
    """
    if not path:
        return [], None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        return [], "预设账号文件无法读取"
    try:
        stream = os.fdopen(fd, encoding="utf-8")
    except OSError:
        os.close(fd)
        return [], "预设账号文件无法读取"
    try:
        with stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                return [], "预设账号文件必须是权限为 600 的普通文件"
            data: Any = json.load(stream)
    except (OSError, ValueError):
        return [], "预设账号文件格式无效"
    if not isinstance(data, list):
        return [], "预设账号文件顶层必须是数组"
    accounts: list[PresetAccount] = []
    seen: set[str] = set()
    for row in data:
        if not isinstance(row, dict):
            continue
        username = str(row.get("username") or "").strip()
        password = str(row.get("password") or "")
        label = str(row.get("label") or username).strip() or username
        if not username or not password or username in seen:
            continue
        seen.add(username)
        accounts.append(PresetAccount(username=username, password=password, label=label))
    return accounts, None
