"""Persistent state in one SQLite file under ``ONTODATA_STATE_DIR``.

Connectors (secrets sealed by ``crypto.SecretBox``), mapping sets (one JSON document per package version,
with its revision number), drafts (one per package, a list of edit operations), package names seen from
onto-hub, and the query log.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS connectors (
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL,
  config TEXT NOT NULL, secret TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'untested',
  last_test TEXT, created_by TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS mapping_sets (
  package_id TEXT NOT NULL, version TEXT NOT NULL, rev INTEGER NOT NULL, data TEXT NOT NULL,
  updated_at REAL NOT NULL, PRIMARY KEY (package_id, version)
);
CREATE TABLE IF NOT EXISTS drafts (
  package_id TEXT PRIMARY KEY, base_version TEXT NOT NULL, base_rev INTEGER NOT NULL,
  ops TEXT NOT NULL, created_by TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS packages (
  package_id TEXT PRIMARY KEY, name TEXT NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS query_log (
  query_id TEXT PRIMARY KEY, request_id TEXT, kind TEXT NOT NULL, profile TEXT, package_id TEXT,
  version TEXT, resource TEXT, operation TEXT, user_id TEXT, data TEXT NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS query_log_request ON query_log (request_id);
CREATE INDEX IF NOT EXISTS query_log_at ON query_log (at);
"""


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


class Store:
    def __init__(self, path: str | Path) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            if str(path) != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def _one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, params).fetchone()

    def _run(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, params).rowcount

    # ---- connectors ----
    @staticmethod
    def _connector(row: sqlite3.Row) -> dict[str, Any]:
        return {"id": row["id"], "tenant": row["tenant"], "name": row["name"], "type": row["type"],
                "config": json.loads(row["config"]), "secret": row["secret"], "status": row["status"],
                "last_test": json.loads(row["last_test"]) if row["last_test"] else None,
                "created_by": json.loads(row["created_by"]), "created_at": row["created_at"],
                "updated_at": row["updated_at"]}

    def list_connectors(self, tenant: str) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM connectors WHERE tenant = ? ORDER BY created_at", (tenant,))
        return [self._connector(r) for r in rows]

    def get_connector(self, connector_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM connectors WHERE id = ?", (connector_id,))
        return self._connector(row) if row else None

    def put_connector(self, item: dict[str, Any]) -> None:
        now = time.time()
        self._run(
            "INSERT INTO connectors (id, tenant, name, type, config, secret, status, last_test, created_by,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET name = excluded.name, config = excluded.config,"
            " secret = excluded.secret, status = excluded.status, last_test = excluded.last_test,"
            " updated_at = excluded.updated_at",
            (item["id"], item["tenant"], item["name"], item["type"], _dumps(item["config"]), item.get("secret") or "",
             item.get("status") or "untested", _dumps(item["last_test"]) if item.get("last_test") else None,
             _dumps(item["created_by"]), item.get("created_at") or now, now))

    def set_connector_status(self, connector_id: str, status: str, last_test: dict[str, Any]) -> None:
        self._run("UPDATE connectors SET status = ?, last_test = ?, updated_at = ? WHERE id = ?",
                  (status, _dumps(last_test), time.time(), connector_id))

    def delete_connector(self, connector_id: str) -> bool:
        return self._run("DELETE FROM connectors WHERE id = ?", (connector_id,)) > 0

    # ---- mapping sets ----
    def get_mapping(self, package_id: str, version: str) -> dict[str, Any] | None:
        row = self._one("SELECT data FROM mapping_sets WHERE package_id = ? AND version = ?", (package_id, version))
        return json.loads(row["data"]) if row else None

    def put_mapping(self, data: dict[str, Any], *, expect_rev: int | None = None) -> bool:
        """Write a mapping set; with ``expect_rev`` only if the stored one still has that revision."""
        pid, ver = data["package_id"], data["version"]
        with self._lock:
            row = self._db.execute("SELECT rev FROM mapping_sets WHERE package_id = ? AND version = ?",
                                   (pid, ver)).fetchone()
            current = row["rev"] if row else None
            if expect_rev is not None and current is not None and current != expect_rev:
                return False
            self._db.execute(
                "INSERT INTO mapping_sets (package_id, version, rev, data, updated_at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(package_id, version) DO UPDATE SET rev = excluded.rev, data = excluded.data,"
                " updated_at = excluded.updated_at",
                (pid, ver, int(data["rev"]), _dumps(data), time.time()))
            return True

    def iter_mappings(self) -> Iterator[dict[str, Any]]:
        for row in self._all("SELECT data FROM mapping_sets ORDER BY updated_at"):
            yield json.loads(row["data"])

    def mapping_versions(self, package_id: str) -> list[str]:
        rows = self._all("SELECT version FROM mapping_sets WHERE package_id = ?", (package_id,))
        return [r["version"] for r in rows]

    # ---- drafts ----
    def get_draft(self, package_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM drafts WHERE package_id = ?", (package_id,))
        if not row:
            return None
        return {"package_id": row["package_id"], "base_version": row["base_version"], "base_rev": row["base_rev"],
                "ops": json.loads(row["ops"]), "created_by": json.loads(row["created_by"]),
                "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def put_draft(self, draft: dict[str, Any]) -> None:
        now = time.time()
        self._run(
            "INSERT INTO drafts (package_id, base_version, base_rev, ops, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(package_id) DO UPDATE SET ops = excluded.ops,"
            " base_rev = excluded.base_rev, updated_at = excluded.updated_at",
            (draft["package_id"], draft["base_version"], int(draft["base_rev"]), _dumps(draft["ops"]),
             _dumps(draft["created_by"]), draft.get("created_at") or now, now))

    def delete_draft(self, package_id: str) -> bool:
        return self._run("DELETE FROM drafts WHERE package_id = ?", (package_id,)) > 0

    # ---- package names (for "used_by") ----
    def remember_package(self, package_id: str, name: str) -> None:
        self._run("INSERT INTO packages (package_id, name, updated_at) VALUES (?, ?, ?) ON CONFLICT(package_id)"
                  " DO UPDATE SET name = excluded.name, updated_at = excluded.updated_at",
                  (package_id, name, time.time()))

    def package_name(self, package_id: str) -> str:
        row = self._one("SELECT name FROM packages WHERE package_id = ?", (package_id,))
        return row["name"] if row else package_id

    # ---- a whole package (the query log stays: it ages out on its own) ----
    def has_package(self, package_id: str) -> bool:
        """Whether anything is kept for the package: a mapping set of any version, a draft, its name."""
        row = self._one("SELECT 1 FROM mapping_sets WHERE package_id = ? UNION ALL"
                        " SELECT 1 FROM drafts WHERE package_id = ? UNION ALL"
                        " SELECT 1 FROM packages WHERE package_id = ? LIMIT 1", (package_id,) * 3)
        return row is not None

    def delete_package(self, package_id: str) -> int:
        """Remove the package's mapping sets (every version), draft and name at once; how many sets went."""
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            removed = self._db.execute("DELETE FROM mapping_sets WHERE package_id = ?", (package_id,)).rowcount
            self._db.execute("DELETE FROM drafts WHERE package_id = ?", (package_id,))
            self._db.execute("DELETE FROM packages WHERE package_id = ?", (package_id,))
            return removed

    # ---- query log ----
    def add_query(self, entry: dict[str, Any]) -> None:
        self._run(
            "INSERT INTO query_log (query_id, request_id, kind, profile, package_id, version, resource, operation,"
            " user_id, data, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (entry["query_id"], entry.get("request_id"), entry["kind"], entry.get("profile"), entry.get("package_id"),
             entry.get("version"), entry.get("resource"), entry.get("operation"), entry.get("user"),
             _dumps(entry), entry["at_ts"]))

    def get_query(self, query_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT data FROM query_log WHERE query_id = ?", (query_id,))
        return json.loads(row["data"]) if row else None

    def queries_by_request(self, request_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._all("SELECT data FROM query_log WHERE request_id = ? ORDER BY at LIMIT ?", (request_id, limit))
        return [json.loads(r["data"]) for r in rows]

    def purge_queries(self, older_than: float) -> int:
        return self._run("DELETE FROM query_log WHERE at < ?", (older_than,))
