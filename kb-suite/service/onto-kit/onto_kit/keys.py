"""Service keys: which program is calling.

Configured as ``"plugin=ONTOHUB_PLUGIN_KEY:read,write,manage;agent=ONTOHUB_AGENT_KEY:read,write"``.
Each entry names the env var holding the key value and the capabilities it grants, so no key value
lives in configuration. Comparison is constant time on SHA-256 digests.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from dataclasses import dataclass
from typing import Iterable, Mapping

from .errors import ApiError


@dataclass(frozen=True)
class ServiceKey:
    name: str
    digest: bytes
    capabilities: frozenset[str]


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def parse_keys(spec: str, allowed: Iterable[str], env: Mapping[str, str] | None = None) -> list[ServiceKey]:
    env = os.environ if env is None else env
    allowed = frozenset(allowed)
    keys: list[ServiceKey] = []
    for entry in (part.strip() for part in (spec or "").split(";")):
        if not entry:
            continue
        name, _, rest = entry.partition("=")
        var, _, caps = rest.partition(":")
        name, var = name.strip(), var.strip()
        capabilities = frozenset(c.strip() for c in caps.split(",") if c.strip())
        unknown = capabilities - allowed
        if not (name and var and capabilities) or unknown:
            raise ValueError(f"bad key entry {entry!r} (unknown capabilities: {sorted(unknown)})")
        value = env.get(var, "")
        if not value:
            raise ValueError(f"key {name!r}: env var {var} is empty")
        keys.append(ServiceKey(name, _digest(value), capabilities))
    return keys


class KeyRing:
    def __init__(self, keys: Iterable[ServiceKey]) -> None:
        self._keys = list(keys)

    def __len__(self) -> int:
        return len(self._keys)

    def authenticate(self, token: str | None) -> ServiceKey:
        if not token:
            raise ApiError("auth_required", "缺少服务密钥")
        digest = _digest(token)
        for key in self._keys:
            if hmac.compare_digest(key.digest, digest):
                return key
        raise ApiError("auth_required", "服务密钥无效")


def bearer(headers: Mapping[str, str]) -> str | None:
    value = headers.get("authorization") or ""
    if value.lower().startswith("bearer "):
        return value[7:].strip() or None
    return None
