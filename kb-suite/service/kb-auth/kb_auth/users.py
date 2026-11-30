"""The user list (a YAML file outside the repository) and scrypt password hashes.

```yaml
users:
  - id: alice              # stable user id, becomes the token subject
    name: 张三              # display name
    tenant: tenant-a       # the enterprise customer the user belongs to
    groups: [finance]      # used by knowledge-base sharing
    roles: [kb-admin]      # optional; kb-admin manages every knowledge base of the tenant,
                           # swarm-admin may change Swarm's shared settings
    password: "scrypt$..." # from `python -m kb_auth.cli hash-password`
    disabled: false
```

The file is re-read when it changes, so adding or disabling a user needs no restart.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1


class UserFileError(ValueError):
    pass


@dataclass(frozen=True)
class User:
    id: str
    name: str
    tenant: str
    groups: tuple[str, ...]
    roles: tuple[str, ...]
    password: str
    disabled: bool = False


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    encode = base64.urlsafe_b64encode
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${encode(salt).decode()}${encode(digest).decode()}"


def check_password(password: str, stored: str) -> bool:
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = (int(x) for x in parts[1:4])
        salt = base64.urlsafe_b64decode(parts[4])
        expected = base64.urlsafe_b64decode(parts[5])
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
    return hmac.compare_digest(digest, expected)


def _names(raw: object, what: str, user_id: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(x, str) and _ID_RE.match(x) for x in raw):
        raise UserFileError(f"user {user_id}: {what} must be a list of ids ({_ID_RE.pattern})")
    return tuple(raw)


def parse_users(data: object) -> dict[str, User]:
    entries = (data or {}).get("users") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise UserFileError("the user file needs a 'users' list")
    users: dict[str, User] = {}
    for raw in entries:
        if not isinstance(raw, dict):
            raise UserFileError(f"bad user entry {raw!r}")
        user_id = str(raw.get("id") or "")
        tenant = str(raw.get("tenant") or "")
        if not _ID_RE.match(user_id) or not _ID_RE.match(tenant):
            raise UserFileError(f"user {user_id!r}: id and tenant must match {_ID_RE.pattern}")
        if user_id in users:
            raise UserFileError(f"duplicate user id {user_id}")
        password = str(raw.get("password") or "")
        if not password.startswith("scrypt$"):
            raise UserFileError(f"user {user_id}: password must be a scrypt hash, never plain text")
        users[user_id] = User(
            id=user_id,
            name=str(raw.get("name") or user_id),
            tenant=tenant,
            groups=_names(raw.get("groups"), "groups", user_id),
            roles=_names(raw.get("roles"), "roles", user_id),
            password=password,
            disabled=bool(raw.get("disabled", False)),
        )
    return users


class UserFile:
    """Reloads the file when its modification time changes; a broken edit keeps the last good list."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._mtime: float | None = None
        self._users: dict[str, User] = {}
        self.last_error: str = ""

    def _refresh(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except OSError as exc:
            self.last_error = f"cannot read {self.path.name}: {exc.strerror}"
            return
        if mtime == self._mtime:
            return
        try:
            self._users = parse_users(yaml.safe_load(self.path.read_text(encoding="utf-8")))
            self.last_error = ""
        except (OSError, yaml.YAMLError, UserFileError) as exc:
            self.last_error = str(exc)
        self._mtime = mtime

    def get(self, user_id: str) -> User | None:
        with self._lock:
            self._refresh()
            user = self._users.get(user_id)
        return None if user is None or user.disabled else user

    def count(self) -> int:
        with self._lock:
            self._refresh()
            return len(self._users)
