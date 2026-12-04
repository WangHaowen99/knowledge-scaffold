"""Persistent native-agent knowledge selections, independent of ontology packages."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .auth import AuthError


@dataclass
class KnowledgeContexts:
    path: Path
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS knowledge_contexts (session_id TEXT PRIMARY KEY, "
                "tenant TEXT NOT NULL, user TEXT NOT NULL, kbs TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def _owned(row: tuple, tenant: str, user: str) -> None:
        if row[:2] != (tenant, user):
            raise AuthError(403, "this session belongs to another user")

    def get(self, session_id: str, tenant: str, user: str) -> list[dict] | None:
        with self._lock, self._connect() as db:
            row = db.execute("SELECT tenant, user, kbs FROM knowledge_contexts WHERE session_id = ?",
                             (session_id,)).fetchone()
        if row is None:
            return None
        self._owned(row, tenant, user)
        return json.loads(row[2])

    def put(self, session_id: str, tenant: str, user: str, kbs: list[dict]) -> None:
        with self._lock, self._connect() as db:
            # The ownership check and write share a transaction, including across gateway workers.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT tenant, user FROM knowledge_contexts WHERE session_id = ?",
                             (session_id,)).fetchone()
            if row is not None:
                self._owned(row, tenant, user)
            db.execute(
                "INSERT INTO knowledge_contexts (session_id, tenant, user, kbs) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET kbs=excluded.kbs",
                (session_id, tenant, user, json.dumps(kbs, ensure_ascii=False)),
            )
