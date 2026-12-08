"""Read retained originals created by an earlier image conversion deployment."""
from __future__ import annotations

import json
from pathlib import Path

from kb_provider_kit import ProviderError


class Originals:
    def __init__(self, directory: str):
        self.root = Path(directory) / "image-originals"

    def _path(self, doc_id: str) -> Path:
        if not doc_id or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for c in doc_id):
            raise ProviderError(400, "bad_request", "文档 ID 无效")
        return self.root / doc_id

    def metadata(self, doc_id: str) -> dict | None:
        try:
            value = json.loads((self._path(doc_id) / "metadata.json").read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else None
        except FileNotFoundError:
            return None

    def read(self, doc_id: str) -> bytes:
        return (self._path(doc_id) / "original").read_bytes()

    def entries(self) -> list[tuple[str, str]]:
        if not self.root.is_dir():
            return []
        return [(path.name, (self.metadata(path.name) or {}).get("kb_id", ""))
                for path in self.root.iterdir() if path.is_dir()]

    def delete(self, doc_id: str) -> None:
        path = self._path(doc_id)
        for name in ("original", "metadata.json"):
            (path / name).unlink(missing_ok=True)
        if path.exists():
            path.rmdir()
