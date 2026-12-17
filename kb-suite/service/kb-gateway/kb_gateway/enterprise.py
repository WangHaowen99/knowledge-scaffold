"""Gateway-owned enterprise records. Personal sharing and legacy defaults never enter these tables."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .auth import AuthError
from .trust import MAX_BINDING_S, Delegation


class EnterpriseStore:
    """Private owners for off/shadow, and durable identities for asynchronous work."""

    def __init__(self, directory: str, clock=time.time):
        self.clock = clock
        self.path = Path(directory) / "enterprise.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS private_kbs (backend TEXT, kb TEXT, tenant TEXT, owner TEXT, "
                "PRIMARY KEY (backend, kb))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS jobs (backend TEXT, job TEXT, tenant TEXT, owner TEXT, kb TEXT, "
                "PRIMARY KEY (backend, job))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS engine_sessions (sid TEXT PRIMARY KEY, tenant TEXT, owner TEXT, "
                "actor TEXT, trace TEXT, scopes TEXT, expires_at REAL)"
            )

    def created(self, backend: str, kb: str, user: Delegation) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR IGNORE INTO private_kbs VALUES (?, ?, ?, ?)",
                       (backend, kb, user.tenant, user.user))
            row = db.execute("SELECT tenant, owner FROM private_kbs WHERE backend=? AND kb=?",
                             (backend, kb)).fetchone()
            if row != (user.tenant, user.user):
                raise AuthError(409, "knowledge base already registered")

    def deleted(self, backend: str, kb: str, user: Delegation) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM private_kbs WHERE tenant=? AND backend=? AND kb=?", (user.tenant, backend, kb))
            db.execute("DELETE FROM jobs WHERE tenant=? AND backend=? AND kb=?", (user.tenant, backend, kb))

    def private_ids(self, user: Delegation, prefixes: dict[str, str]) -> set[str]:
        with sqlite3.connect(self.path) as db:
            rows = db.execute("SELECT backend, kb FROM private_kbs WHERE tenant=? AND owner=?",
                              (user.tenant, user.user))
            return {kb for backend, kb in rows if backend in prefixes and kb.startswith(prefixes[backend])}

    def bind(self, sid: str, user: Delegation) -> float:
        # DA's tool request has no signed subject of its own. Never recycle a qualified session across identities.
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR IGNORE INTO engine_sessions (sid, tenant, owner) VALUES (?, ?, ?)",
                       (sid, user.tenant, user.user))
            row = db.execute("SELECT tenant, owner FROM engine_sessions WHERE sid=?", (sid,)).fetchone()
            if row != (user.tenant, user.user):
                raise AuthError(403, "session belongs to another identity")
            now = self.clock()
            expires_at = min(user.expires_at, user.grant_until, now + MAX_BINDING_S)
            if expires_at <= now or user.session != sid or not user.engine_binding:
                raise AuthError(403, "valid engine delegation required")
            db.execute("UPDATE engine_sessions SET actor=?, trace=?, scopes=?, expires_at=? WHERE sid=?",
                       (user.actor, user.trace, json.dumps(sorted(user.scopes)), expires_at, sid))
            return expires_at

    def binding(self, sid: str) -> Delegation | None:
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT owner, tenant, actor, trace, scopes, expires_at FROM engine_sessions "
                             "WHERE sid=? AND expires_at>?", (sid, self.clock())).fetchone()
        if not row:
            return None
        return Delegation(user=row[0], tenant=row[1], actor=row[2], trace=row[3], session=sid,
                          engine_binding=True, scopes=frozenset(json.loads(row[4])),
                          expires_at=row[5], grant_until=row[5])

    def unbind(self, sid: str, user: Delegation) -> None:
        # Keep the identity reservation so a retired engine session cannot be reused across users.
        with sqlite3.connect(self.path) as db:
            changed = db.execute("UPDATE engine_sessions SET actor=NULL, trace=NULL, scopes=NULL, expires_at=NULL "
                                 "WHERE sid=? AND tenant=? AND owner=?", (sid, user.tenant, user.user))
            if not changed.rowcount and db.execute("SELECT 1 FROM engine_sessions WHERE sid=?", (sid,)).fetchone():
                raise AuthError(403, "session belongs to another identity")

    def start_job(self, backend: str, job: str, user: Delegation, kb: str) -> None:
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR IGNORE INTO jobs VALUES (?, ?, ?, ?, ?)",
                       (backend, job, user.tenant, user.user, kb))
            row = db.execute("SELECT tenant, owner, kb FROM jobs WHERE backend=? AND job=?", (backend, job)).fetchone()
            if row != (user.tenant, user.user, kb):
                raise AuthError(409, "job already registered")

    def jobs(self, backend: str, user: Delegation) -> dict[str, str]:
        with sqlite3.connect(self.path) as db:
            return dict(db.execute("SELECT job, kb FROM jobs WHERE backend=? AND tenant=? AND owner=?",
                                   (backend, user.tenant, user.user)))
