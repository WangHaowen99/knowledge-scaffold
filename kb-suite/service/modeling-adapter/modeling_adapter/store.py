"""The adapter's own state in one SQLite file: what onto-modeling does not keep for kb-suite.

- workspace -> engine project, the base version and the counts a release is compared with;
- material path -> knowledge-base source (``meta.source``), so anchors can be traced back to KB documents;
- runs, their contract events (so ``?after=`` replays survive a restart) and the questions they asked;
- releases and idempotency records.

Calls are short and serialised with a lock; the file lives on the ``/data`` volume.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY, tenant TEXT NOT NULL, package_id TEXT NOT NULL, name TEXT NOT NULL, goal TEXT NOT NULL,
  project_id TEXT NOT NULL, created_by TEXT NOT NULL, base_version TEXT, baseline TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS workspaces_package ON workspaces (tenant, package_id);
CREATE TABLE IF NOT EXISTS materials (
  workspace_id TEXT NOT NULL, path TEXT NOT NULL, source TEXT NOT NULL, uploaded_by TEXT NOT NULL,
  created_at REAL NOT NULL, PRIMARY KEY (workspace_id, path));
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, mode TEXT NOT NULL, instruction TEXT NOT NULL,
  state TEXT NOT NULL, tenant TEXT NOT NULL, user TEXT NOT NULL, data TEXT NOT NULL, error TEXT,
  created_at REAL NOT NULL, finished_at REAL);
CREATE INDEX IF NOT EXISTS runs_workspace ON runs (workspace_id, created_at);
CREATE TABLE IF NOT EXISTS run_events (
  run_id TEXT NOT NULL, seq INTEGER NOT NULL, type TEXT NOT NULL, data TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (run_id, seq));
CREATE TABLE IF NOT EXISTS questions (
  id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, run_id TEXT NOT NULL, kind TEXT NOT NULL,
  engine_ref TEXT NOT NULL, conversation_id TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL,
  created_at REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS questions_ref ON questions (workspace_id, kind, engine_ref);
CREATE TABLE IF NOT EXISTS releases (
  workspace_id TEXT NOT NULL, ref TEXT NOT NULL, digest TEXT NOT NULL, request_id TEXT NOT NULL,
  counts TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY (workspace_id, ref));
CREATE TABLE IF NOT EXISTS idempotency (
  scope TEXT NOT NULL, key TEXT NOT NULL, status INTEGER NOT NULL, body TEXT NOT NULL, created_at REAL NOT NULL,
  PRIMARY KEY (scope, key));
"""

# idempotency records older than this are dropped
IDEMPOTENCY_TTL_S = 24 * 3600.0


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(text: str | None, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, args).fetchone()

    def _run(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    # ---- workspaces ----

    @staticmethod
    def _workspace(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        out["baseline"] = _loads(out.get("baseline"))
        return out

    def add_workspace(self, *, tenant: str, package_id: str, name: str, goal: str, project_id: str, created_by: str,
                      base_version: str | None, baseline: dict | None) -> dict:
        now = time.time()
        wid = new_id("mw")
        self._run("INSERT INTO workspaces VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (wid, tenant, package_id, name, goal, project_id, created_by, base_version,
                   _dumps(baseline) if baseline is not None else None, now, now))
        return self.workspace(wid)

    def workspace(self, wid: str) -> dict | None:
        return self._workspace(self._one("SELECT * FROM workspaces WHERE id=?", (wid,)))

    def workspace_for_package(self, tenant: str, package_id: str) -> dict | None:
        return self._workspace(self._one("SELECT * FROM workspaces WHERE tenant=? AND package_id=?",
                                         (tenant, package_id)))

    def update_workspace(self, wid: str, **fields: Any) -> None:
        allowed = ("name", "goal", "project_id", "base_version", "baseline")
        pairs = [(key, _dumps(value) if key == "baseline" and value is not None else value)
                 for key, value in fields.items() if key in allowed]
        if not pairs:
            return
        sets = ", ".join(f"{key}=?" for key, _ in pairs)
        self._run(f"UPDATE workspaces SET {sets}, updated_at=? WHERE id=?",  # noqa: S608 - keys from the allow-list
                  (*[value for _, value in pairs], time.time(), wid))

    # ---- materials ----

    def put_material(self, wid: str, path: str, source: dict, uploaded_by: str) -> None:
        self._run("INSERT INTO materials VALUES (?,?,?,?,?) ON CONFLICT(workspace_id, path) DO UPDATE SET "
                  "source=excluded.source, uploaded_by=excluded.uploaded_by, created_at=excluded.created_at",
                  (wid, path, _dumps(source), uploaded_by, time.time()))

    def material_sources(self, wid: str) -> dict[str, dict]:
        rows = self._all("SELECT path, source FROM materials WHERE workspace_id=?", (wid,))
        return {row["path"]: _loads(row["source"], {}) for row in rows}

    # ---- runs ----

    @staticmethod
    def _run_row(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        out["data"] = _loads(out.get("data"), {})
        return out

    def add_run(self, *, wid: str, mode: str, instruction: str, tenant: str, user: str) -> dict:
        rid = new_id("run")
        self._run("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, wid, mode, instruction, "queued", tenant, user, "{}", None, time.time(), None))
        return self.run(rid)

    def run(self, rid: str) -> dict | None:
        return self._run_row(self._one("SELECT * FROM runs WHERE id=?", (rid,)))

    def active_run(self, wid: str) -> dict | None:
        """The run of this workspace that has not finished (a run waiting for the user is still active)."""
        return self._run_row(self._one(
            "SELECT * FROM runs WHERE workspace_id=? AND finished_at IS NULL ORDER BY created_at DESC LIMIT 1", (wid,)))

    def last_run(self, wid: str) -> dict | None:
        return self._run_row(self._one("SELECT * FROM runs WHERE workspace_id=? ORDER BY created_at DESC LIMIT 1",
                                       (wid,)))

    def set_run_state(self, rid: str, state: str, error: str | None = None, *, finished: bool = False) -> None:
        """``finished`` ends the run; ``waiting_user`` is both a live wait and a finished state."""
        self._run("UPDATE runs SET state=?, error=?, finished_at=? WHERE id=?",
                  (state, error, time.time() if finished else None, rid))

    def update_run_data(self, rid: str, **fields: Any) -> dict:
        with self._lock:
            row = self._db.execute("SELECT data FROM runs WHERE id=?", (rid,)).fetchone()
            data = _loads(row["data"], {}) if row else {}
            data.update(fields)
            self._db.execute("UPDATE runs SET data=? WHERE id=?", (_dumps(data), rid))
        return data

    # ---- run events ----

    def add_event(self, rid: str, seq: int, type_: str, data: dict, at: float) -> None:
        self._run("INSERT OR REPLACE INTO run_events VALUES (?,?,?,?,?)", (rid, seq, type_, _dumps(data), at))

    def events(self, rid: str) -> list[dict]:
        rows = self._all("SELECT seq, type, data, at FROM run_events WHERE run_id=? ORDER BY seq", (rid,))
        return [{"seq": row["seq"], "type": row["type"], "data": _loads(row["data"], {}), "at": row["at"]}
                for row in rows]

    def prune(self, older_than_s: float) -> int:
        cutoff = time.time() - older_than_s
        with self._lock:
            rows = self._db.execute("SELECT id FROM runs WHERE finished_at IS NOT NULL AND finished_at < ?",
                                    (cutoff,)).fetchall()
            old = [row["id"] for row in rows]
            for rid in old:
                self._db.execute("DELETE FROM run_events WHERE run_id=?", (rid,))
            self._db.execute("DELETE FROM idempotency WHERE created_at < ?", (time.time() - IDEMPOTENCY_TTL_S,))
        return len(old)

    # ---- questions ----

    @staticmethod
    def _question(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        out["data"] = _loads(out.get("data"), {})
        return out

    def add_question(self, *, wid: str, rid: str, kind: str, engine_ref: str, conversation_id: str,
                     data: dict) -> tuple[dict, bool]:
        """(question, created): the same engine question keeps its adapter id."""
        known = self._question(self._one("SELECT * FROM questions WHERE workspace_id=? AND kind=? AND engine_ref=?",
                                         (wid, kind, engine_ref)))
        if known is not None:
            return known, False
        qid = new_id("q")
        self._run("INSERT INTO questions VALUES (?,?,?,?,?,?,?,?,?)",
                  (qid, wid, rid, kind, engine_ref, conversation_id, "open", _dumps(data), time.time()))
        return self.question(qid), True

    def question(self, qid: str) -> dict | None:
        return self._question(self._one("SELECT * FROM questions WHERE id=?", (qid,)))

    def move_question(self, qid: str, rid: str) -> dict | None:
        """An open question goes on with another run (its first run ended before anyone answered it)."""
        self._run("UPDATE questions SET run_id=? WHERE id=? AND state='open'", (rid, qid))
        return self.question(qid)

    def link_decision(self, qid: str, decision_id: str) -> dict | None:
        """An open card the engine dropped unanswered now stands for a registered decision (``data.decision``):
        its answer goes to the decision list."""
        row = self.question(qid)
        if row is None or row["state"] != "open":
            return row
        self._run("UPDATE questions SET data=? WHERE id=? AND state='open'",
                  (_dumps({**row["data"], "decision": decision_id}), qid))
        return self.question(qid)

    def defer_answer(self, qid: str, answer: dict | None) -> None:
        """An answer the decision list could not take yet (the assistant is writing the round's copy); None: taken."""
        row = self.question(qid)
        if row is None:
            return
        data = {key: value for key, value in row["data"].items() if key != "deferred"}
        if answer is not None:
            data["deferred"] = answer
        self._run("UPDATE questions SET data=? WHERE id=?", (_dumps(data), qid))

    def deferred_answers(self, rid: str) -> list[dict]:
        rows = self._all("SELECT * FROM questions WHERE run_id=? ORDER BY created_at", (rid,))
        return [row for row in (self._question(r) for r in rows) if row and row["data"].get("deferred")]

    def question_by_ref(self, wid: str, kind: str, engine_ref: str) -> dict | None:
        return self._question(self._one("SELECT * FROM questions WHERE workspace_id=? AND kind=? AND engine_ref=?",
                                         (wid, kind, engine_ref)))

    def open_questions(self, rid: str) -> list[dict]:
        rows = self._all("SELECT * FROM questions WHERE run_id=? AND state='open' ORDER BY created_at", (rid,))
        return [self._question(row) for row in rows]

    def resolve_question(self, qid: str) -> bool:
        """True when this call closed it (False: already closed)."""
        return self._run("UPDATE questions SET state='resolved' WHERE id=? AND state='open'", (qid,)) > 0

    # ---- releases ----

    def add_release(self, wid: str, ref: str, digest: str, request_id: str, counts: dict) -> None:
        self._run("INSERT OR REPLACE INTO releases VALUES (?,?,?,?,?,?)",
                  (wid, ref, digest, request_id, _dumps(counts), time.time()))

    def release(self, wid: str, ref: str) -> dict | None:
        row = self._one("SELECT * FROM releases WHERE workspace_id=? AND ref=?", (wid, ref))
        return dict(row) if row else None

    # ---- idempotency ----

    def idempotent(self, scope: str, key: str) -> tuple[int, Any] | None:
        row = self._one("SELECT status, body FROM idempotency WHERE scope=? AND key=?", (scope, key))
        return (row["status"], _loads(row["body"])) if row else None

    def remember_idempotent(self, scope: str, key: str, status: int, body: Any) -> None:
        self._run("INSERT OR IGNORE INTO idempotency VALUES (?,?,?,?,?)",
                  (scope, key, status, _dumps(body), time.time()))
