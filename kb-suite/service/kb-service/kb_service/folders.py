"""Folders of a knowledge base (contract knowledge-provider/v1 section 9.8).

A document's folder is its ``folder_path`` with backslashes turned into ``/`` and
empty segments dropped, so ``/a\\b/`` and ``a/b`` are the same folder.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

# the same normalisation as ``norm`` done in SQL over documents.folder_path
SQL_PATH = "array_to_string(array_remove(string_to_array(replace(folder_path, '\\', '/'), '/'), ''), '/')"

# parse_status -> the status counters of a folder; ``processing`` also counts queued
# documents, as the knowledge base stats do
_COUNTERS = {
    "completed": ("completed",),
    "processing": ("processing",),
    "pending": ("processing", "queued"),
    "failed": ("failed",),
    "cancelled": ("cancelled",),
}
STATUS_FIELDS = ("completed", "processing", "queued", "failed", "cancelled")


def norm(path: object) -> str:
    return "/".join(p for p in str(path or "").replace("\\", "/").split("/") if p)


def valid(path: str) -> bool:
    return bool(path) and all(part not in (".", "..") for part in path.split("/"))


def summarize(rows: Iterable[Mapping]) -> list[dict]:
    """Every folder holding documents, counted with everything below it.

    ``rows`` group documents by folder, parse status and type, with counts and earliest upload time;
    folders with no document of their own still appear when a subfolder has one.
    """

    items: dict[str, dict] = {}
    for row in rows:
        parts = norm(row["folder"]).split("/")
        if parts == [""]:
            continue
        n = int(row["n"])
        first_upload = row.get("first_uploaded_at")
        for depth in range(1, len(parts) + 1):
            path = "/".join(parts[:depth])
            item = items.setdefault(path, {"path": path, "documents": 0, **dict.fromkeys(STATUS_FIELDS, 0),
                                           "chunks": 0, "file_types": {}})
            item["documents"] += n
            recorded_upload = item.get("first_uploaded_at")
            if first_upload is not None and (recorded_upload is None or first_upload < recorded_upload):
                item["first_uploaded_at"] = first_upload
            item["chunks"] += int(row["chunks"] or 0)
            for field in _COUNTERS.get(row["parse_status"], ()):
                item[field] += n
            kind = row["kind"] or "other"
            item["file_types"][kind] = item["file_types"].get(kind, 0) + n
    for item in items.values():
        if "first_uploaded_at" in item:
            item["first_uploaded_at"] = item["first_uploaded_at"].isoformat()
    return [items[path] for path in sorted(items)]


def document_stats(rows: Iterable[Mapping]) -> dict:
    """Overview counters from the same grouped rows as folders, including the root group."""
    stats = {"documents": 0, **dict.fromkeys(STATUS_FIELDS, 0), "chunks": 0}
    for row in rows:
        n = int(row["n"])
        stats["documents"] += n
        stats["chunks"] += int(row["chunks"] or 0)
        for field in _COUNTERS.get(row["parse_status"], ()):
            stats[field] += n
    return stats
