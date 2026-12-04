"""Retain accepted native deletion receipts until WeKnora's durable cleanup removes the rows."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path


class Deletions:
    def __init__(self, directory: str):
        self.path = Path(directory) / "accepted-deletions.json"
        self.lock = threading.RLock()
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            self.entries = value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            self.entries = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".partial")
        temporary.write_text(json.dumps(self.entries), encoding="utf-8")
        os.replace(temporary, self.path)

    def accept(self, kb_id: str, doc_ids: list[str]) -> None:
        with self.lock:
            self.entries.update({doc_id: kb_id for doc_id in doc_ids})
            self._save()

    def contains(self, doc_id: str) -> bool:
        with self.lock:
            return doc_id in self.entries

    def has_kb(self, kb_id: str) -> bool:
        with self.lock:
            return kb_id in self.entries.values()

    def visible(self, kb_id: str, docs: list[dict]) -> list[dict]:
        # Called only after every page has been read, so absence confirms native cleanup completed.
        with self.lock:
            present = {str(doc["id"]) for doc in docs}
            done = [doc_id for doc_id, kb in self.entries.items() if kb == kb_id and doc_id not in present]
            for doc_id in done:
                del self.entries[doc_id]
            if done:
                self._save()
            return [doc for doc in docs if str(doc["id"]) not in self.entries]

    def drop_kb(self, kb_id: str) -> None:
        with self.lock:
            self.entries = {doc_id: kb for doc_id, kb in self.entries.items() if kb != kb_id}
            self._save()
