"""Storage of the registry.

SQLite (``<state_dir>/onto-hub.db``) and package files (``<state_dir>/packages/<pid>/<ver>.zip``, written
to a temporary file and renamed into place).

Rows hold JSON columns for the nested parts (access, settings, origin, counts); every write goes through
``transaction`` so a version row and its file appear together or not at all.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterator

from .versioning import is_version

PACKAGE_ID_RE = re.compile(r"^pkg_[a-z0-9]{12}$")
JSON_COLUMNS = {"building", "extends", "access", "settings", "origin", "created_by", "counts", "provenance",
                "manifest", "source", "failures", "detail"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS packages (
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  owner TEXT NOT NULL, owner_name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1, building TEXT, extends TEXT, current_version TEXT,
  access TEXT NOT NULL, settings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
  package_id TEXT NOT NULL, version TEXT NOT NULL, kind TEXT NOT NULL, parent TEXT, origin TEXT NOT NULL,
  created_at TEXT NOT NULL, created_by TEXT NOT NULL, digest TEXT NOT NULL, size INTEGER NOT NULL,
  counts TEXT NOT NULL, provenance TEXT NOT NULL, manifest TEXT NOT NULL,
  PRIMARY KEY (package_id, version)
);
CREATE TABLE IF NOT EXISTS materials (
  package_id TEXT NOT NULL, path TEXT NOT NULL, source TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY (package_id, path)
);
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, package_id TEXT NOT NULL, version TEXT NOT NULL, agent TEXT NOT NULL,
  at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_by_version ON sessions (package_id, version);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, package_id TEXT NOT NULL, version TEXT NOT NULL,
  session_id TEXT NOT NULL, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS questions_by_version ON questions (package_id, version, at);
CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY, package_id TEXT NOT NULL, version TEXT NOT NULL, kind TEXT NOT NULL,
  entry_id TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  created_by TEXT NOT NULL, detail TEXT
);
CREATE TABLE IF NOT EXISTS evaluations (
  id TEXT PRIMARY KEY, package_id TEXT NOT NULL, version TEXT NOT NULL, set_id TEXT, state TEXT NOT NULL,
  score REAL, cases INTEGER, passed INTEGER, partial INTEGER, failed INTEGER, at TEXT,
  failures TEXT, created_at TEXT NOT NULL, created_by TEXT NOT NULL
);
"""


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def check_package_id(package_id: str) -> str:
    if not PACKAGE_ID_RE.match(package_id or ""):
        raise ValueError(f"包 ID 格式不对：{package_id!r}")
    return package_id


def _row(cursor: sqlite3.Cursor, values: tuple) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for column, value in zip((d[0] for d in cursor.description), values):
        out[column] = json.loads(value) if column in JSON_COLUMNS and value is not None else value
    return out


def _dump(value: Any) -> Any:
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value


class Store:
    def __init__(self, state_dir: str | os.PathLike[str]) -> None:
        self.root = Path(state_dir)
        self.packages_dir = self.root / "packages"
        self.packages_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.root / "onto-hub.db", check_same_thread=False, isolation_level=None)
        self._conn.row_factory = _row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())

    def one(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple = ()) -> Any:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return next(iter(row.values())) if row else None

    @staticmethod
    def insert(conn: sqlite3.Connection, table: str, values: dict[str, Any]) -> None:
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})",  # NOSONAR(S2077) fixed names
                     tuple(_dump(v) for v in values.values()))

    @staticmethod
    def update(conn: sqlite3.Connection, table: str, key: dict[str, Any], values: dict[str, Any]) -> int:
        sets = ", ".join(f"{c} = ?" for c in values)
        where = " AND ".join(f"{c} = ?" for c in key)
        cursor = conn.execute(f"UPDATE {table} SET {sets} WHERE {where}",  # NOSONAR(S2077) fixed names
                              tuple(_dump(v) for v in values.values()) + tuple(key.values()))
        return cursor.rowcount

    # ---------- files ----------

    def zip_path(self, package_id: str, version: str) -> Path:
        check_package_id(package_id)
        if not is_version(version):
            raise ValueError(f"版本号格式不对：{version!r}")
        return self.packages_dir / package_id / f"{version}.zip"

    def write_zip(self, package_id: str, version: str, data: bytes) -> Path:
        target = self.zip_path(package_id, version)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        return target

    def remove_package_files(self, package_id: str) -> None:
        directory = self.packages_dir / check_package_id(package_id)
        if not directory.is_dir():
            return
        for item in directory.iterdir():
            item.unlink(missing_ok=True)
        directory.rmdir()
