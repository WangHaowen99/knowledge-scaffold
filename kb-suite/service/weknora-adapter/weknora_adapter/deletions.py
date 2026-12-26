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
        self._kb_counts: dict[str, int] = {}
        for kb_id in self.entries.values():
            key = str(kb_id)
            self._kb_counts[key] = self._kb_counts.get(key, 0) + 1

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".partial")
        temporary.write_text(json.dumps(self.entries), encoding="utf-8")
        os.replace(temporary, self.path)

    def accept(self, kb_id: str, doc_ids: list[str]) -> None:
        key = str(kb_id)
        with self.lock:
            for doc_id in doc_ids:
                prev = self.entries.get(doc_id)
                if prev is not None:
                    prev_key = str(prev)
                    if prev_key == key:
                        continue
                    remaining = self._kb_counts.get(prev_key, 0) - 1
                    if remaining > 0:
                        self._kb_counts[prev_key] = remaining
                    else:
                        self._kb_counts.pop(prev_key, None)
                self.entries[doc_id] = key
                self._kb_counts[key] = self._kb_counts.get(key, 0) + 1
            self._save()

    def contains(self, doc_id: str) -> bool:
        if not self.entries:
            return False
        with self.lock:
            return doc_id in self.entries

    def has_kb(self, kb_id: str) -> bool:
        if not self._kb_counts:
            return False
        with self.lock:
            return self._kb_counts.get(str(kb_id), 0) > 0

    def visible(self, kb_id: str, docs: list[dict]) -> list[dict]:
        # Called only after every page has been read, so absence confirms native cleanup completed.
        key = str(kb_id)
        with self.lock:
            if self._kb_counts.get(key, 0) <= 0:
                return docs
            present = {str(doc["id"]) for doc in docs}
            done = [doc_id for doc_id, kb in self.entries.items() if str(kb) == key and doc_id not in present]
            for doc_id in done:
                del self.entries[doc_id]
            if done:
                remaining = self._kb_counts.get(key, 0) - len(done)
                if remaining > 0:
                    self._kb_counts[key] = remaining
                else:
                    self._kb_counts.pop(key, None)
                self._save()
            return [doc for doc in docs if str(doc["id"]) not in self.entries]

    def drop_kb(self, kb_id: str) -> None:
        key = str(kb_id)
        with self.lock:
            if key not in self._kb_counts:
                return
            self.entries = {doc_id: kb for doc_id, kb in self.entries.items() if str(kb) != key}
            self._kb_counts.pop(key, None)
            self._save()
