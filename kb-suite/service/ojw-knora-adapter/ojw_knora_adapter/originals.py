"""Where each document's original file is kept in OJW: the artifact its upload returned, per version."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

from .client import atomic_write, state_path


class Originals:
    def __init__(self) -> None:
        self._lock = threading.Lock()

    def _load(self) -> dict:
        path = state_path("originals.json")
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def record(self, doc_id: str, version_id: str, artifact_id: str, size: int | None) -> None:
        with self._lock:
            data = self._load()
            entry = data.setdefault(doc_id, {"versions": {}})
            entry["versions"][version_id] = artifact_id
            if size is not None:
                entry["size"] = size
            entry.setdefault("created_at", datetime.now(timezone.utc).isoformat())
            atomic_write(state_path("originals.json"), json.dumps(data, ensure_ascii=False))

    def artifact(self, doc_id: str, version_id: str | None) -> str | None:
        with self._lock:
            entry = self._load().get(doc_id) or {}
        return (entry.get("versions") or {}).get(version_id or "")

    def meta(self, doc_id: str) -> dict:
        with self._lock:
            entry = self._load().get(doc_id) or {}
        return {k: entry[k] for k in ("size", "created_at") if k in entry}

    def all_meta(self) -> dict[str, dict]:
        with self._lock:
            data = self._load()
        return {doc: {k: e[k] for k in ("size", "created_at") if k in e} for doc, e in data.items()}

    def drop(self, doc_ids: list[str]) -> None:
        with self._lock:
            data = self._load()
            if any(doc in data for doc in doc_ids):
                for doc in doc_ids:
                    data.pop(doc, None)
                atomic_write(state_path("originals.json"), json.dumps(data, ensure_ascii=False))


class Requeue:
    """Documents moved into a folder while their first build ran: ``{document id: build id}``.

    OJW binds a build to the document's access policy when it starts; a move changes that policy, so the
    build fails with SOURCE_POLICY_CHANGED and has to be retried once it has.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def _load(self) -> dict[str, str]:
        path = state_path("requeue.json")
        if not path.exists():
            return {}
        try:
            return dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return {}

    def add(self, doc_id: str, build_id: str) -> None:
        with self._lock:
            data = self._load()
            data[doc_id] = build_id
            atomic_write(state_path("requeue.json"), json.dumps(data))

    def all(self) -> dict[str, str]:
        with self._lock:
            return self._load()

    def drop(self, doc_ids: list[str]) -> None:
        with self._lock:
            data = self._load()
            if any(doc in data for doc in doc_ids):
                for doc in doc_ids:
                    data.pop(doc, None)
                atomic_write(state_path("requeue.json"), json.dumps(data))
