"""Who may do what with each knowledge base (the knowledge base is the permission domain).

Each knowledge base belongs to one tenant and has an owner, members with one of
three roles, and a switch that lets everyone in the tenant view it:

    viewer  read: list, open, search, read documents
    editor  + write: upload, reprocess, delete documents
    owner   + manage: rename, settings, Wiki edits, sharing, delete the knowledge base

A user with the ``kb-admin`` role is owner of every knowledge base of their own
tenant. Nobody reaches another tenant's knowledge bases.

Knowledge bases created before sharing existed have no record: they belong to
``legacy_tenant`` and everyone in it may view them; only kb-admins manage them
until an admin gives them an owner.

Records live in SQLite next to the gateway's other state (``KBGW_STATE_DIR``);
the backends keep no permission data.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .auth import AuthError
from .trust import Delegation

READ, WRITE, MANAGE = "read", "write", "manage"
ROLES = ("viewer", "editor", "owner")
_RANK = {role: rank for rank, role in enumerate(ROLES, start=1)}
_NEEDS = {READ: "viewer", WRITE: "editor", MANAGE: "owner"}
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
MAX_MEMBERS = 200


@dataclass(frozen=True)
class Member:
    kind: str  # "user" | "group"
    id: str
    role: str

    def as_dict(self) -> dict[str, str]:
        return {"type": self.kind, "id": self.id, "role": self.role}


@dataclass(frozen=True)
class Access:
    kb_id: str
    tenant: str
    owner: str = ""
    tenant_read: bool = False
    members: tuple[Member, ...] = ()
    legacy: bool = False

    def role_of(self, user: Delegation) -> str | None:
        if user.tenant != self.tenant:
            return None
        if user.is_admin() or (self.owner and user.user == self.owner):
            return "owner"
        best = "viewer" if self.tenant_read else None
        for member in self.members:
            matches = (member.kind == "user" and member.id == user.user) or (
                member.kind == "group" and member.id in user.groups)
            if matches and (best is None or _RANK[member.role] > _RANK[best]):
                best = member.role
        return best

    def allows(self, user: Delegation, action: str) -> bool:
        role = self.role_of(user)
        return role is not None and _RANK[role] >= _RANK[_NEEDS[action]]

    def as_dict(self) -> dict[str, Any]:
        return {"kb_id": self.kb_id, "tenant": self.tenant, "owner": self.owner or None,
                "tenant_read": self.tenant_read, "members": [m.as_dict() for m in self.members],
                "legacy": self.legacy}


def parse_members(raw: Any) -> tuple[Member, ...]:
    if not isinstance(raw, list) or len(raw) > MAX_MEMBERS:
        raise AuthError(400, f"members must be a list of at most {MAX_MEMBERS} entries")
    members: dict[tuple[str, str], Member] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise AuthError(400, "each member is an object {type, id, role}")
        kind, member_id, role = str(item.get("type") or ""), str(item.get("id") or ""), str(item.get("role") or "")
        if kind not in ("user", "group") or not _ID_RE.match(member_id) or role not in ROLES:
            raise AuthError(400, f"bad member {item!r}: type user|group, role {'|'.join(ROLES)}")
        members[(kind, member_id)] = Member(kind, member_id, role)
    return tuple(members.values())


@dataclass
class AccessStore:
    path: Path
    legacy_tenant: str = "default"
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS kb_access (kb_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, owner TEXT, "
                "tenant_read INTEGER NOT NULL DEFAULT 0, members TEXT NOT NULL DEFAULT '[]', "
                "updated_at INTEGER NOT NULL, updated_by TEXT)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def get(self, kb_id: str) -> Access:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT tenant, owner, tenant_read, members FROM kb_access WHERE kb_id = ?",
                             (kb_id,)).fetchone()
        if row is None:
            return Access(kb_id, self.legacy_tenant, tenant_read=True, legacy=True)
        members = parse_members(json.loads(row[3] or "[]"))
        return Access(kb_id, row[0], row[1] or "", bool(row[2]), members)

    def get_many(self, kb_ids: list[str]) -> dict[str, Access]:
        if not kb_ids:
            return {}
        unique = list(dict.fromkeys(kb_ids))
        placeholders = ",".join("?" for _ in unique)
        with self._lock, self._connect() as db:
            rows = db.execute(
                f"SELECT kb_id, tenant, owner, tenant_read, members FROM kb_access WHERE kb_id IN ({placeholders})",
                unique,
            ).fetchall()
        found: dict[str, Access] = {}
        for row in rows:
            members = parse_members(json.loads(row[4] or "[]"))
            found[row[0]] = Access(row[0], row[1], row[2] or "", bool(row[3]), members)
        return {
            kb_id: found.get(kb_id, Access(kb_id, self.legacy_tenant, tenant_read=True, legacy=True))
            for kb_id in unique
        }

    def put(self, access: Access, by: str) -> Access:
        members = json.dumps([m.as_dict() for m in access.members], ensure_ascii=False)
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO kb_access (kb_id, tenant, owner, tenant_read, members, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(kb_id) DO UPDATE SET tenant=excluded.tenant, "
                "owner=excluded.owner, tenant_read=excluded.tenant_read, members=excluded.members, "
                "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (access.kb_id, access.tenant, access.owner or None, int(access.tenant_read), members,
                 int(time.time()), by),
            )
        return self.get(access.kb_id)

    def created(self, kb_id: str, user: Delegation) -> Access:
        """A new knowledge base is private to its creator."""
        return self.put(Access(kb_id, user.tenant, owner=user.user), user.user)

    def deleted(self, kb_id: str) -> None:
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM kb_access WHERE kb_id = ?", (kb_id,))

    def update(self, kb_id: str, user: Delegation, body: Any) -> Access:
        """Sharing change by an owner: members, tenant_read, and (kb-admins only) a new owner."""
        if not isinstance(body, dict):
            raise AuthError(400, "body must be an object")
        current = self.get(kb_id)
        owner = current.owner
        if "owner" in body:
            wanted = str(body.get("owner") or "")
            if wanted != owner and not user.is_admin():
                raise AuthError(403, "only a kb-admin may change a knowledge base's owner")
            if wanted and not _ID_RE.match(wanted):
                raise AuthError(400, "bad owner id")
            owner = wanted
        members = parse_members(body["members"]) if "members" in body else current.members
        tenant_read = bool(body["tenant_read"]) if "tenant_read" in body else current.tenant_read
        return self.put(Access(kb_id, current.tenant, owner, tenant_read, members), user.user)
