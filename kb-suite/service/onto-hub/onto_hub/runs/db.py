"""SQLite storage of the run side: session contexts, runs, cards, evidence, workspaces, materials, agent settings.

Kept apart from the registry's database (``runs.db`` in the same data volume) so the two halves of onto-hub
can change their schemas independently. Values are JSON text; every call is short and runs under one lock.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY, owner TEXT, agent TEXT, context TEXT NOT NULL, locked INTEGER NOT NULL DEFAULT 0,
  engine TEXT NOT NULL DEFAULT '{}', updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, agent TEXT NOT NULL, message_id TEXT, owner TEXT,
  state TEXT NOT NULL, created_at REAL NOT NULL, finished_at REAL, error TEXT, package TEXT
);
CREATE INDEX IF NOT EXISTS runs_session ON runs(session_id);
CREATE TABLE IF NOT EXISTS cards (
  card_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, session_id TEXT NOT NULL, type TEXT NOT NULL, rev INTEGER NOT NULL,
  state TEXT NOT NULL, actions TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS cards_run ON cards(run_id);
CREATE TABLE IF NOT EXISTS evidence (
  evidence_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, session_id TEXT NOT NULL, package_id TEXT, version TEXT,
  kind TEXT NOT NULL, record TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_run ON evidence(run_id);
CREATE TABLE IF NOT EXISTS workspaces (package_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS materials (
  workspace_id TEXT NOT NULL, doc_id TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY (workspace_id, doc_id)
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _load(text: str | None, default: Any = None) -> Any:
    if text is None:
        return default
    return json.loads(text)


class Db:
    def __init__(self, data_dir: str) -> None:
        if data_dir == ":memory:":
            path = ":memory:"
        else:
            os.makedirs(data_dir, exist_ok=True)
            path = os.path.join(data_dir, "runs.db")
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def _one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchone()

    def _all(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    # ---- sessions -------------------------------------------------------------

    def get_session(self, session_id: str) -> dict | None:
        row = self._one("SELECT * FROM sessions WHERE session_id = ?", (session_id,))
        if row is None:
            return None
        return {"session_id": row["session_id"], "owner": row["owner"], "agent": row["agent"],
                "context": _load(row["context"], {}), "locked": bool(row["locked"]),
                "engine": _load(row["engine"], {})}

    def put_session(self, session: dict) -> None:
        self._exec(
            "INSERT INTO sessions (session_id, owner, agent, context, locked, engine, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET owner=excluded.owner, "
            "agent=excluded.agent, context=excluded.context, locked=excluded.locked, engine=excluded.engine, "
            "updated_at=excluded.updated_at",
            (session["session_id"], session.get("owner"), session.get("agent"), _dump(session.get("context") or {}),
             int(bool(session.get("locked"))), _dump(session.get("engine") or {}), time.time()))

    # ---- runs -----------------------------------------------------------------

    @staticmethod
    def _run(row: sqlite3.Row) -> dict:
        return {"run_id": row["run_id"], "session_id": row["session_id"], "agent": row["agent"],
                "message_id": row["message_id"], "owner": row["owner"], "state": row["state"],
                "created_at": row["created_at"], "finished_at": row["finished_at"],
                "error": _load(row["error"]), "package": _load(row["package"])}

    def insert_run(self, run: dict) -> None:
        self._exec(
            "INSERT INTO runs (run_id, session_id, agent, message_id, owner, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run["run_id"], run["session_id"], run["agent"], run.get("message_id"), run.get("owner"), run["state"],
             run["created_at"]))

    def set_run_state(self, run_id: str, state: str, *, finished_at: float | None = None,
                      error: dict | None = None) -> None:
        self._exec("UPDATE runs SET state = ?, finished_at = ?, error = ? WHERE run_id = ?",
                   (state, finished_at, _dump(error) if error else None, run_id))

    def set_run_package(self, run_id: str, package: dict) -> None:
        self._exec("UPDATE runs SET package = ? WHERE run_id = ?", (_dump(package), run_id))

    def get_run(self, run_id: str) -> dict | None:
        row = self._one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
        return self._run(row) if row else None

    def run_for_message(self, session_id: str, message_id: str) -> dict | None:
        row = self._one("SELECT * FROM runs WHERE session_id = ? AND message_id = ?", (session_id, message_id))
        return self._run(row) if row else None

    def unfinished_runs(self) -> list[dict]:
        rows = self._all("SELECT * FROM runs WHERE finished_at IS NULL")
        return [self._run(r) for r in rows]

    # ---- cards ----------------------------------------------------------------

    @staticmethod
    def _card(row: sqlite3.Row) -> dict:
        return {"card_id": row["card_id"], "run_id": row["run_id"], "session_id": row["session_id"],
                "type": row["type"], "rev": row["rev"], "state": _load(row["state"], {}),
                "actions": _load(row["actions"], [])}

    def put_card(self, card: dict) -> None:
        self._exec(
            "INSERT INTO cards (card_id, run_id, session_id, type, rev, state, actions, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(card_id) DO UPDATE SET rev=excluded.rev, "
            "state=excluded.state, actions=excluded.actions",
            (card["card_id"], card["run_id"], card["session_id"], card["type"], card["rev"], _dump(card["state"]),
             _dump(card["actions"]), time.time()))

    def get_card(self, card_id: str) -> dict | None:
        row = self._one("SELECT * FROM cards WHERE card_id = ?", (card_id,))
        return self._card(row) if row else None

    def cards_of_run(self, run_id: str) -> list[dict]:
        rows = self._all("SELECT * FROM cards WHERE run_id = ? ORDER BY created_at, rowid", (run_id,))
        return [self._card(r) for r in rows]

    # ---- evidence -------------------------------------------------------------

    def put_evidence(self, record: dict) -> None:
        self._exec(
            "INSERT INTO evidence (evidence_id, run_id, session_id, package_id, version, kind, record, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(evidence_id) DO UPDATE SET record=excluded.record",
            (record["evidence_id"], record["run_id"], record["session_id"], record.get("package_id"),
             record.get("version"), record["kind"], _dump(record), time.time()))

    def get_evidence(self, evidence_id: str) -> dict | None:
        row = self._one("SELECT record FROM evidence WHERE evidence_id = ?", (evidence_id,))
        return _load(row["record"]) if row else None

    def prune(self, older_than: float) -> None:
        self._exec("DELETE FROM evidence WHERE created_at < ?", (older_than,))
        self._exec("DELETE FROM cards WHERE created_at < ?", (older_than,))

    # ---- workspaces and materials -----------------------------------------------

    def workspace_of(self, package_id: str) -> str | None:
        row = self._one("SELECT workspace_id FROM workspaces WHERE package_id = ?", (package_id,))
        return row["workspace_id"] if row else None

    def set_workspace(self, package_id: str, workspace_id: str) -> None:
        self._exec("INSERT INTO workspaces (package_id, workspace_id) VALUES (?, ?) "
                   "ON CONFLICT(package_id) DO UPDATE SET workspace_id=excluded.workspace_id",
                   (package_id, workspace_id))

    def uploaded_docs(self, workspace_id: str) -> dict[str, str]:
        rows = self._all("SELECT doc_id, path FROM materials WHERE workspace_id = ?", (workspace_id,))
        return {r["doc_id"]: r["path"] for r in rows}

    def add_material(self, workspace_id: str, doc_id: str, path: str) -> None:
        self._exec("INSERT OR REPLACE INTO materials (workspace_id, doc_id, path) VALUES (?, ?, ?)",
                   (workspace_id, doc_id, path))

    # ---- small settings ---------------------------------------------------------

    def get_kv(self, key: str, default: Any = None) -> Any:
        row = self._one("SELECT value FROM kv WHERE key = ?", (key,))
        return _load(row["value"]) if row else default

    def set_kv(self, key: str, value: Any) -> None:
        self._exec("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, _dump(value)))
