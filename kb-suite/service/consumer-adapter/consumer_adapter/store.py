"""Durable state in one SQLite file: cached package versions, engine workspaces, sessions, idempotent replies.

Runs and their event logs stay in memory (a restart ends them, as it does in the consumer itself).
Each call is a short local transaction under one lock, so the async handlers call it directly.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS packages (
  package_id TEXT NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL, zip_path TEXT NOT NULL,
  gateway_url TEXT NOT NULL, profile TEXT NOT NULL, token_env TEXT NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY (package_id, version));
CREATE TABLE IF NOT EXISTS workspaces (
  workspace_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, user TEXT NOT NULL, package_id TEXT NOT NULL,
  version TEXT NOT NULL, shard INTEGER NOT NULL, digest TEXT NOT NULL DEFAULT '',
  engine_ontology_id TEXT NOT NULL DEFAULT '', engine_version TEXT NOT NULL DEFAULT '',
  binding_id TEXT NOT NULL DEFAULT '', binding_secret_sha TEXT NOT NULL DEFAULT '',
  ds_ok INTEGER NOT NULL DEFAULT 0, ds_message TEXT NOT NULL DEFAULT '',
  live_sessions INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, used_at REAL NOT NULL,
  UNIQUE (tenant, user, package_id, version, shard));
CREATE INDEX IF NOT EXISTS workspaces_binding ON workspaces (binding_id);
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, user TEXT NOT NULL, package_id TEXT NOT NULL,
  version TEXT NOT NULL, workspace_id TEXT NOT NULL, engine_session_id TEXT NOT NULL, title TEXT NOT NULL,
  created_at REAL NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS evaluation_workspaces (
  tenant TEXT NOT NULL, user TEXT NOT NULL, package_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
  created_at REAL NOT NULL, PRIMARY KEY (tenant, user, package_id));
CREATE TABLE IF NOT EXISTS idempotency (
  scope TEXT NOT NULL, key TEXT NOT NULL, reply TEXT NOT NULL, created_at REAL NOT NULL,
  PRIMARY KEY (scope, key));
"""

# idempotent replies are kept this long
IDEMPOTENCY_TTL_S = 7 * 86400


@dataclass(frozen=True)
class PackageRow:
    package_id: str
    version: str
    digest: str
    zip_path: str
    gateway_url: str
    profile: str
    token_env: str


@dataclass(frozen=True)
class WorkspaceRow:
    workspace_id: str
    tenant: str
    user: str
    package_id: str
    version: str
    shard: int
    digest: str
    engine_ontology_id: str
    engine_version: str
    binding_id: str
    binding_secret_sha: str
    ds_ok: bool
    ds_message: str
    live_sessions: int


@dataclass(frozen=True)
class SessionRow:
    session_id: str
    tenant: str
    user: str
    package_id: str
    version: str
    workspace_id: str
    engine_session_id: str
    title: str
    created_at: float


_WORKSPACE_COLUMNS = ("workspace_id, tenant, user, package_id, version, shard, digest, engine_ontology_id, "
                      "engine_version, binding_id, binding_secret_sha, ds_ok, ds_message, live_sessions")
_SESSION_COLUMNS = "session_id, tenant, user, package_id, version, workspace_id, engine_session_id, title, created_at"


def _workspace(row: tuple | None) -> WorkspaceRow | None:
    if row is None:
        return None
    values = list(row)
    values[11] = bool(values[11])
    return WorkspaceRow(*values)


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _one(self, sql: str, args: tuple = ()) -> tuple | None:
        with self._lock:
            return self._db.execute(sql, args).fetchone()

    def _all(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _run(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    # ---- packages -------------------------------------------------------------------------------

    def package(self, package_id: str, version: str) -> PackageRow | None:
        row = self._one("SELECT package_id, version, digest, zip_path, gateway_url, profile, token_env "
                        "FROM packages WHERE package_id=? AND version=?", (package_id, version))
        return PackageRow(*row) if row else None

    def put_package(self, row: PackageRow) -> None:
        self._run("INSERT INTO packages VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (package_id, version) DO UPDATE SET "
                  "digest=excluded.digest, zip_path=excluded.zip_path, gateway_url=excluded.gateway_url, "
                  "profile=excluded.profile, token_env=excluded.token_env, updated_at=excluded.updated_at",
                  (row.package_id, row.version, row.digest, row.zip_path, row.gateway_url, row.profile,
                   row.token_env, time.time()))

    # ---- workspaces -----------------------------------------------------------------------------

    def current_workspace(self, tenant: str, user: str, package_id: str, version: str) -> WorkspaceRow | None:
        """The newest shard of this user's workspace for one package version."""
        return _workspace(self._one(
            f"SELECT {_WORKSPACE_COLUMNS} FROM workspaces WHERE tenant=? AND user=? AND package_id=? AND version=? "
            "ORDER BY shard DESC LIMIT 1", (tenant, user, package_id, version)))

    def workspace(self, workspace_id: str) -> WorkspaceRow | None:
        return _workspace(self._one(f"SELECT {_WORKSPACE_COLUMNS} FROM workspaces WHERE workspace_id=?",
                                    (workspace_id,)))

    def workspace_by_binding(self, binding_id: str) -> WorkspaceRow | None:
        if not binding_id:
            return None
        return _workspace(self._one(f"SELECT {_WORKSPACE_COLUMNS} FROM workspaces WHERE binding_id=?", (binding_id,)))

    def user_workspaces(self, tenant: str, user: str) -> list[WorkspaceRow]:
        rows = self._all(f"SELECT {_WORKSPACE_COLUMNS} FROM workspaces WHERE tenant=? AND user=? "
                         "ORDER BY used_at DESC", (tenant, user))
        return [_workspace(row) for row in rows]

    def add_workspace(self, *, workspace_id: str, tenant: str, user: str, package_id: str, version: str,
                      shard: int) -> WorkspaceRow:
        now = time.time()
        self._run("INSERT OR IGNORE INTO workspaces (workspace_id, tenant, user, package_id, version, shard, "
                  "created_at, used_at) VALUES (?,?,?,?,?,?,?,?)",
                  (workspace_id, tenant, user, package_id, version, shard, now, now))
        return self.workspace(workspace_id)

    def set_imported(self, workspace_id: str, *, digest: str, engine_ontology_id: str, engine_version: str) -> None:
        self._run("UPDATE workspaces SET digest=?, engine_ontology_id=?, engine_version=?, used_at=? "
                  "WHERE workspace_id=?", (digest, engine_ontology_id, engine_version, time.time(), workspace_id))

    def set_data_source(self, workspace_id: str, *, binding_id: str, binding_secret_sha: str, ok: bool,
                        message: str) -> None:
        self._run("UPDATE workspaces SET binding_id=?, binding_secret_sha=?, ds_ok=?, ds_message=? "
                  "WHERE workspace_id=?", (binding_id, binding_secret_sha, int(ok), message[:500], workspace_id))

    def count_session(self, workspace_id: str, delta: int) -> None:
        self._run("UPDATE workspaces SET live_sessions=MAX(0, live_sessions + ?), used_at=? WHERE workspace_id=?",
                  (delta, time.time(), workspace_id))

    # ---- evaluation workspaces (one per user and package, never used for sessions) ---------------

    def evaluation_workspace(self, tenant: str, user: str, package_id: str) -> str | None:
        row = self._one("SELECT workspace_id FROM evaluation_workspaces WHERE tenant=? AND user=? AND package_id=?",
                        (tenant, user, package_id))
        return row[0] if row else None

    def add_evaluation_workspace(self, tenant: str, user: str, package_id: str, workspace_id: str) -> None:
        self._run("INSERT OR IGNORE INTO evaluation_workspaces VALUES (?,?,?,?,?)",
                  (tenant, user, package_id, workspace_id, time.time()))

    # ---- sessions -------------------------------------------------------------------------------

    def add_session(self, row: SessionRow) -> None:
        self._run(f"INSERT INTO sessions ({_SESSION_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?)",
                  (row.session_id, row.tenant, row.user, row.package_id, row.version, row.workspace_id,
                   row.engine_session_id, row.title, row.created_at))

    def session(self, session_id: str) -> SessionRow | None:
        row = self._one(f"SELECT {_SESSION_COLUMNS} FROM sessions WHERE session_id=? AND deleted=0", (session_id,))
        return SessionRow(*row) if row else None

    def delete_session(self, session_id: str) -> bool:
        return self._run("UPDATE sessions SET deleted=1 WHERE session_id=? AND deleted=0", (session_id,)) > 0

    # ---- idempotency ----------------------------------------------------------------------------

    def remembered(self, scope: str, key: str) -> Any | None:
        if not key:
            return None
        row = self._one("SELECT reply FROM idempotency WHERE scope=? AND key=? AND created_at>?",
                        (scope, key, time.time() - IDEMPOTENCY_TTL_S))
        return json.loads(row[0]) if row else None

    def remember(self, scope: str, key: str, reply: Any) -> None:
        if not key:
            return
        self._run("INSERT OR REPLACE INTO idempotency VALUES (?,?,?,?)",
                  (scope, key, json.dumps(reply, ensure_ascii=False), time.time()))
        self._run("DELETE FROM idempotency WHERE created_at<?", (time.time() - IDEMPOTENCY_TTL_S,))
