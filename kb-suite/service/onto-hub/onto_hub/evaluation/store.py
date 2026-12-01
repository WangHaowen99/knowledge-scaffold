"""SQLite tables of the evaluation part, in their own file ``<state_dir>/evaluation.sqlite3``.

- ``eval_sets``: question sets imported in package settings (the copy every user's evaluation is made from)
- ``eval_settings``: a package's chosen set and its "evaluate before publishing" switch
- ``remote_sets`` / ``remote_sources``: per user, the evaluation service's own records made from them (the
  evaluation service keeps every record private to one user, so each user gets a copy)
- ``evaluations``: one row per evaluation, with the result snapshot once the run stops
- ``optimizations``: each routing of an evaluation's failed cases and the RSI task started from it
- ``todos``: failed cases attributed to the data mapping (``mapping``, on the data source page) or to the
  question itself (``case_fix``, on the question set)
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_sets (
  id TEXT PRIMARY KEY, package_id TEXT NOT NULL, name TEXT NOT NULL, revision INTEGER NOT NULL,
  digest TEXT NOT NULL, cases TEXT NOT NULL, updated_at TEXT NOT NULL, updated_by TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS eval_settings (
  package_id TEXT PRIMARY KEY, set_id TEXT, auto_before_publish INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS remote_sets (
  set_id TEXT NOT NULL, tenant TEXT NOT NULL, user TEXT NOT NULL, remote_id TEXT NOT NULL,
  remote_revision INTEGER NOT NULL, digest TEXT NOT NULL, PRIMARY KEY (set_id, tenant, user));
CREATE TABLE IF NOT EXISTS remote_sources (
  package_id TEXT NOT NULL, tenant TEXT NOT NULL, user TEXT NOT NULL, remote_id TEXT NOT NULL,
  PRIMARY KEY (package_id, tenant, user));
CREATE TABLE IF NOT EXISTS evaluations (
  id TEXT PRIMARY KEY, package_id TEXT NOT NULL, version TEXT NOT NULL, set_id TEXT NOT NULL,
  set_revision INTEGER NOT NULL, case_ids TEXT NOT NULL, state TEXT NOT NULL, auto INTEGER NOT NULL,
  tenant TEXT NOT NULL, user TEXT NOT NULL, user_name TEXT NOT NULL, run_id TEXT, workspace_id TEXT,
  remote TEXT, error TEXT, summary TEXT, results TEXT, attribution TEXT, routed TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, finished_at TEXT);
CREATE INDEX IF NOT EXISTS evaluations_by_version ON evaluations (package_id, version, created_at);
CREATE INDEX IF NOT EXISTS evaluations_by_user ON evaluations (tenant, user, state);
CREATE TABLE IF NOT EXISTS optimizations (
  id TEXT PRIMARY KEY, package_id TEXT NOT NULL, version TEXT NOT NULL, evaluation_id TEXT NOT NULL,
  routed TEXT NOT NULL, rsi_task_id TEXT, adopted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS optimizations_by_version ON optimizations (package_id, version, created_at);
CREATE TABLE IF NOT EXISTS todos (
  evaluation_id TEXT NOT NULL, case_id TEXT NOT NULL, kind TEXT NOT NULL, package_id TEXT NOT NULL,
  version TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (evaluation_id, case_id, kind));
CREATE INDEX IF NOT EXISTS todos_by_version ON todos (package_id, version);
"""
JSON_COLUMNS = ("case_ids", "remote", "error", "summary", "results", "attribution", "routed", "cases", "detail")
EVALUATION_COLUMNS = ("package_id", "version", "set_id", "set_revision", "case_ids", "state", "auto", "tenant", "user",
                      "user_name", "run_id", "workspace_id", "remote", "error", "summary", "results", "attribution",
                      "routed", "created_at", "updated_at", "finished_at")
# states in which a run may still be working at the evaluation service
OPEN_STATES = ("queued", "running", "waiting_auth")


def _encode(name: str, value: Any) -> Any:
    if name in JSON_COLUMNS and value is not None:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    value = dict(row)
    for name in JSON_COLUMNS:
        if value.get(name) is not None:
            value[name] = json.loads(value[name])
    return value


class EvalStore:
    def __init__(self, state_dir: str | Path) -> None:
        path = Path(state_dir)
        path.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path / "evaluation.sqlite3", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _one(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        with self._lock:
            return _decode(self._db.execute(sql, params).fetchone())

    def _all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [_decode(row) for row in rows]

    def _write(self, sql: str, params: tuple = ()) -> None:
        with self._lock, self._db:
            self._db.execute(sql, params)

    # ---- question sets and settings ----

    def eval_set(self, set_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM eval_sets WHERE id = ?", (set_id,))

    def save_set(self, row: dict[str, Any]) -> None:
        self._write("INSERT OR REPLACE INTO eval_sets (id, package_id, name, revision, digest, cases, updated_at,"
                    " updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (row["id"], row["package_id"], row["name"], row["revision"], row["digest"],
                     _encode("cases", row["cases"]), row["updated_at"], row["updated_by"]))

    def settings(self, package_id: str) -> dict[str, Any]:
        row = self._one("SELECT * FROM eval_settings WHERE package_id = ?", (package_id,))
        return row or {"package_id": package_id, "set_id": None, "auto_before_publish": 0}

    def save_settings(self, package_id: str, *, set_id: str | None, auto_before_publish: bool) -> None:
        self._write("INSERT OR REPLACE INTO eval_settings (package_id, set_id, auto_before_publish) VALUES (?, ?, ?)",
                    (package_id, set_id, int(auto_before_publish)))

    # ---- the evaluation service's per-user records ----

    def remote_set(self, set_id: str, tenant: str, user: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM remote_sets WHERE set_id = ? AND tenant = ? AND user = ?",
                         (set_id, tenant, user))

    def save_remote_set(self, set_id: str, tenant: str, user: str, *, remote_id: str, revision: int,
                        digest: str) -> None:
        self._write("INSERT OR REPLACE INTO remote_sets VALUES (?, ?, ?, ?, ?, ?)",
                    (set_id, tenant, user, remote_id, revision, digest))

    def remote_source(self, package_id: str, tenant: str, user: str) -> str | None:
        row = self._one("SELECT remote_id FROM remote_sources WHERE package_id = ? AND tenant = ? AND user = ?",
                        (package_id, tenant, user))
        return row["remote_id"] if row else None

    def save_remote_source(self, package_id: str, tenant: str, user: str, remote_id: str | None) -> None:
        if remote_id is None:
            self._write("DELETE FROM remote_sources WHERE package_id = ? AND tenant = ? AND user = ?",
                        (package_id, tenant, user))
            return
        self._write("INSERT OR REPLACE INTO remote_sources VALUES (?, ?, ?, ?)", (package_id, tenant, user, remote_id))

    # ---- evaluations ----

    def insert_evaluation(self, row: dict[str, Any]) -> None:
        names = ("id",) + EVALUATION_COLUMNS
        marks = ", ".join("?" for _ in names)
        self._write(f"INSERT INTO evaluations ({', '.join(names)}) VALUES ({marks})",  # NOSONAR(S2077) fixed names
                    tuple(_encode(name, row.get(name)) for name in names))

    def update_evaluation(self, evaluation_id: str, **values: Any) -> None:
        unknown = set(values) - set(EVALUATION_COLUMNS)
        if unknown:
            raise ValueError(f"unknown evaluation columns {sorted(unknown)}")
        assignments = ", ".join(f"{name} = ?" for name in values)
        params = tuple(_encode(name, value) for name, value in values.items()) + (evaluation_id,)
        self._write(f"UPDATE evaluations SET {assignments} WHERE id = ?", params)  # NOSONAR(S2077) checked names

    def evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM evaluations WHERE id = ?", (evaluation_id,))

    def evaluations(self, package_id: str, version: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM evaluations WHERE package_id = ? AND version = ? ORDER BY created_at DESC,"
                         " rowid DESC", (package_id, version))

    def open_evaluations(self, tenant: str, user: str) -> list[dict[str, Any]]:
        marks = ", ".join("?" for _ in OPEN_STATES)
        return self._all(f"SELECT * FROM evaluations WHERE tenant = ? AND user = ? AND state IN ({marks})"  # NOSONAR
                         " ORDER BY created_at", (tenant, user, *OPEN_STATES))

    def latest_completed(self, package_id: str, version: str, *, set_id: str | None = None,
                         set_revision: int | None = None) -> dict[str, Any] | None:
        """The newest completed evaluation with a score; with ``set_id`` only those on that set revision."""
        rows = self._all("SELECT * FROM evaluations WHERE package_id = ? AND version = ? AND state = 'completed'"
                         " ORDER BY finished_at DESC, rowid DESC", (package_id, version))
        for row in rows:
            if (row.get("summary") or {}).get("score") is None:
                continue
            if set_id is not None and (row["set_id"], row["set_revision"]) != (set_id, set_revision):
                continue
            return row
        return None

    def pending_attributions(self, tenant: str, user: str) -> list[dict[str, Any]]:
        """Completed evaluations of this user still waiting for the failure attribution."""
        return self._all("SELECT * FROM evaluations WHERE tenant = ? AND user = ? AND state = 'completed'"
                         " AND json_extract(attribution, '$.state') = 'pending' ORDER BY created_at", (tenant, user))

    def forget_package(self, package_id: str) -> None:
        """Drop everything of a deleted package; the evaluation service keeps its users' own records."""
        with self._lock, self._db:
            for table in ("todos", "optimizations", "evaluations", "remote_sources", "eval_settings", "eval_sets"):
                self._db.execute(f"DELETE FROM {table} WHERE package_id = ?", (package_id,))  # NOSONAR(S2077) fixed
            self._db.execute("DELETE FROM remote_sets WHERE set_id NOT IN (SELECT id FROM eval_sets)")

    # ---- optimizations ----

    def insert_optimization(self, row: dict[str, Any]) -> None:
        self._write("INSERT INTO optimizations (id, package_id, version, evaluation_id, routed, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)", (row["id"], row["package_id"], row["version"], row["evaluation_id"],
                                                   _encode("routed", row["routed"]), row["created_at"]))

    def optimization(self, optimization_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM optimizations WHERE id = ?", (optimization_id,))

    def optimizations(self, package_id: str, version: str | None = None) -> list[dict[str, Any]]:
        if version is None:
            return self._all("SELECT * FROM optimizations WHERE package_id = ? ORDER BY created_at DESC, rowid DESC",
                             (package_id,))
        return self._all("SELECT * FROM optimizations WHERE package_id = ? AND version = ?"
                         " ORDER BY created_at DESC, rowid DESC", (package_id, version))

    def set_rsi_task(self, optimization_id: str, task_id: str) -> None:
        self._write("UPDATE optimizations SET rsi_task_id = ? WHERE id = ?", (task_id, optimization_id))

    def mark_adopted(self, package_id: str, task_id: str) -> int:
        with self._lock, self._db:
            cursor = self._db.execute("UPDATE optimizations SET adopted = 1 WHERE package_id = ? AND rsi_task_id = ?",
                                      (package_id, task_id))
            return cursor.rowcount

    # ---- todos ----

    def add_todos(self, items: list[dict[str, Any]]) -> None:
        with self._lock, self._db:
            for item in items:
                self._db.execute("INSERT OR REPLACE INTO todos VALUES (?, ?, ?, ?, ?, ?, ?)",
                                 (item["evaluation_id"], item["case_id"], item["kind"], item["package_id"],
                                  item["version"], _encode("detail", item["detail"]), item["created_at"]))

    def todos(self, package_id: str, version: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM todos WHERE package_id = ? AND version = ? ORDER BY created_at, case_id",
                         (package_id, version))
