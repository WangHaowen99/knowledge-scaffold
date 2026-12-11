"""OJW-Knora objects as knowledge-provider/v1 views (pure functions, no I/O)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import PurePosixPath

from kb_provider_kit import Ids
from kb_provider_kit.folder_time import include_upload_time, upload_time

DEFAULT_CHUNK_SIZE = 800
DEFAULT_CHUNK_OVERLAP = 80
# OJW's own limits (KBChanges)
CONFIG_SCHEMA = {
    "type": "object",
    "properties": {
        "chunk_size": {"type": "integer", "title": "分块大小（字符）", "minimum": 100, "maximum": 4000,
                       "default": DEFAULT_CHUNK_SIZE,
                       "description": "改动只影响之后入库或重新处理的文档。"},
        "chunk_overlap": {"type": "integer", "title": "分块重叠（字符）", "minimum": 0, "maximum": 3999,
                          "default": DEFAULT_CHUNK_OVERLAP},
    },
}
SEARCH_MODES = ["hybrid", "sparse", "vector"]
# OJW job states; a document without a job is published once it has an active build
STATES = {
    "received": "pending", "queued": "pending", "running": "processing", "succeeded": "completed",
    "failed": "failed", "cancelled": "cancelled",
}
# the failure of a build that a folder move made stale; the adapter retries it (see Requeue)
POLICY_CHANGED = "SOURCE_POLICY_CHANGED"
CONTEXT_CHARS = 300
MAX_REGIONS = 20
# OJW's folder names (Name)
MAX_FOLDER_NAME = 200


def search_options_schema(default_mode: str) -> dict:
    return {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "title": "检索方式", "enum": SEARCH_MODES, "default": default_mode,
                     "description": "hybrid：关键词与向量融合；sparse：只用关键词；vector：只用向量。"},
        },
    }


def iso(epoch: object) -> str | None:
    if not isinstance(epoch, (int, float)):
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def file_type(name: str) -> str:
    return PurePosixPath(name or "").suffix.lower().lstrip(".")


def parse_status(raw: dict, requeued: bool = False) -> tuple[str, str | None]:
    """``requeued``: the document waits for the retry of a build its folder move made stale."""

    job = raw.get("processing")
    if isinstance(job, dict) and job.get("state"):
        if requeued and job.get("state") == "failed" and job.get("error_code") == POLICY_CHANGED:
            return "pending", None
        status = STATES.get(str(job["state"]), "processing")
        return status, (str(job.get("error_code") or "处理失败") if status == "failed" else None)
    return ("completed" if raw.get("active_build_id") else "pending"), None


def folder_paths(folders: list[dict]) -> dict[str, str]:
    """``{folder id: "a/b"}`` from OJW's flat folder list."""

    by_id = {str(f["id"]): f for f in folders if f.get("id")}
    paths: dict[str, str] = {}

    def path(folder_id: str, seen: frozenset = frozenset()) -> str:
        if folder_id in paths:
            return paths[folder_id]
        folder = by_id.get(folder_id)
        if folder is None or folder_id in seen:
            return ""
        parent = str(folder.get("parent_id") or "")
        head = path(parent, seen | {folder_id}) if parent else ""
        paths[folder_id] = f"{head}/{folder.get('name')}" if head else str(folder.get("name") or "")
        return paths[folder_id]

    for folder_id in by_id:
        path(folder_id)
    return paths


def norm_folder(path: object) -> str:
    """A contract folder path: '/' separated, no leading or trailing '/', root is ''."""

    return "/".join(p for p in str(path or "").replace("\\", "/").split("/") if p)


def folder_parts(path: object) -> list[str]:
    """The names along a folder path; '.' and '..' are refused (OJW folders are plain names)."""

    parts = norm_folder(path).split("/") if norm_folder(path) else []
    if any(p in (".", "..") or len(p) > MAX_FOLDER_NAME for p in parts):
        raise ValueError(path)
    return parts


def in_folder(doc: dict, folder: str, recursive: bool = True) -> bool:
    """``doc`` is a document view; ``folder`` '' with ``recursive`` False means the top level."""

    path = norm_folder(doc.get("folder_path"))
    return path == folder or (recursive and bool(folder) and path.startswith(folder + "/"))


def folders(docs: list[dict]) -> list[dict]:
    """Contract 9.8: every folder holding documents (views), counting the documents in it and below it."""

    items: dict[str, dict] = {}
    for doc in docs:
        parts = norm_folder(doc.get("folder_path")).split("/")
        if parts == [""]:
            continue
        timestamp = upload_time(doc.get("created_at"))
        kind = (doc.get("file_type") or "").lower() or doc.get("source_type") or "other"
        for depth in range(1, len(parts) + 1):
            path = "/".join(parts[:depth])
            item = items.setdefault(path, {"path": path, **document_stats([]), "file_types": {}})
            include_upload_time(item, timestamp)
            for key, value in document_stats([doc]).items():
                item[key] += value
            item["file_types"][kind] = item["file_types"].get(kind, 0) + 1
    return [items[path] for path in sorted(items)]


def doc_view(raw: dict, ids: Ids, folders: dict[str, str] | None = None, stored: dict | None = None,
             requeued: bool = False) -> dict:
    status, error = parse_status(raw, requeued)
    name = str(raw.get("name") or "")
    stored = stored or {}
    return {
        "id": ids.out(raw["id"]),
        "kb_id": ids.out(raw.get("kb_id")),
        "title": name,
        "file_name": name,
        "file_type": file_type(name),
        "file_size": stored.get("size"),
        "folder_path": (folders or {}).get(str(raw.get("folder_id") or ""), ""),
        "source_type": "url" if raw.get("web_snapshot_available") else "file",
        "parse_status": status,
        "error_message": error,
        "summary": None,
        "chunk_count": None,
        "l1_chars": None,
        "created_at": stored.get("created_at"),
        "processed_at": None,
        "tags": list(raw.get("tags") or []),
        # OJW's own version handles, for citations that name the version they came from
        "version_id": raw.get("active_version_id"),
        "build_id": raw.get("active_build_id"),
    }


def document_stats(docs: list[dict]) -> dict:
    stats = {"documents": len(docs), "completed": 0, "processing": 0, "queued": 0, "failed": 0, "cancelled": 0}
    for doc in docs:
        status = doc.get("parse_status")
        if status == "completed":
            stats["completed"] += 1
        elif status == "failed":
            stats["failed"] += 1
        elif status == "cancelled":
            stats["cancelled"] += 1
        else:
            stats["processing"] += 1
            if status == "pending":
                stats["queued"] += 1
    return stats


def kb_view(raw: dict, ids: Ids, docs: list[dict]) -> dict:
    return {
        "id": ids.out(raw["id"]),
        "name": raw.get("name") or "",
        "description": raw.get("description") or "",
        "created_at": None,
        "updated_at": None,
        "stats": document_stats(docs),
        "config": {
            "chunk_size": raw.get("chunk_size") or DEFAULT_CHUNK_SIZE,
            "chunk_overlap": raw.get("chunk_overlap") if raw.get("chunk_overlap") is not None else DEFAULT_CHUNK_OVERLAP,
        },
        "shared": bool(raw.get("shared")),
    }


def is_listed(raw: dict) -> bool:
    """Document knowledge bases that are in use; FAQ bases and ones being deleted stay out."""

    return raw.get("kind", "document") == "document" and raw.get("state", "active") == "active"


def kb_changes(body: dict) -> dict:
    changes: dict = {}
    for key in ("name", "description"):
        if body.get(key) is not None:
            changes[key] = str(body[key])
    config = body.get("config") if isinstance(body.get("config"), dict) else {}
    for key in ("chunk_size", "chunk_overlap"):
        if config.get(key) is not None:
            changes[key] = int(config[key])
    return changes


# ---- chunks -----------------------------------------------------------------------------

def windows(length: int, size: int, overlap: int) -> list[tuple[int, int]]:
    """OJW's chunk spans over a text of ``length`` characters (its local engine's fixed windows)."""

    step = size - overlap if size > overlap >= 0 else DEFAULT_CHUNK_SIZE - DEFAULT_CHUNK_OVERLAP
    spans = []
    for start in range(0, length, step):
        end = min(start + size, length)
        spans.append((start, end))
        if end == length:
            break
    return spans


def seq_of(start: int, spans: list[tuple[int, int]]) -> int:
    """The window a hit starting at ``start`` belongs to: the last one starting at or before it."""

    seq = 0
    for index, (span_start, _) in enumerate(spans):
        if span_start > start:
            break
        seq = index
    return seq


def line_of(text: str, start: int) -> int | None:
    if not 0 <= start <= len(text):
        return None
    return text.count("\n", 0, start) + 1


def locate(layout: dict, start: int, end: int) -> dict:
    """OJW's ``source_locator`` for a span of its content text (as its ``formats.locate``)."""

    kind = str(layout.get("kind") or "text")
    spans = [s for s in layout.get("segments") or [] if s.get("start", 0) < end and s.get("end", 0) > start]
    result: dict = {"kind": kind, "start": start, "end": end}
    if kind == "pdf":
        result["pages"] = sorted({s["page"] for s in spans if isinstance(s.get("page"), int)})
    if kind == "pptx":
        result["slides"] = sorted({s["slide"] for s in spans if s.get("slide") is not None})
    if kind == "xlsx":
        result["sheets"] = sorted({str(s["sheet"]) for s in spans if s.get("sheet") is not None})
    regions = [{k: v for k, v in s.items() if k not in ("start", "end")} for s in spans if "bbox" in s]
    if regions:
        result["regions"] = regions
    return result


def placeable(region: dict) -> bool:
    """A region's box can be drawn on its page: a page number and four coordinates in points.

    Boxes in pixels of an unknown scale cannot be placed on the page.
    """

    if not isinstance(region.get("page"), int) or region.get("unit", "pt") != "pt":
        return False
    bbox = region.get("bbox")
    return isinstance(bbox, list) and len(bbox) == 4


def locators(source: dict | None) -> list[dict]:
    """Contract locators from an OJW ``source_locator``: pages (with their boxes), slides, sheets."""

    source = source or {}
    boxes: dict[int, list[dict]] = {}
    for region in (source.get("regions") or [])[:MAX_REGIONS]:
        if placeable(region):
            boxes.setdefault(region["page"], []).append({"page": region["page"], "bbox": region["bbox"]})
    out: list[dict] = []
    for page in source.get("pages") or sorted(boxes):
        out.extend(boxes.get(page) or [{"page": page}])
    out.extend({"slide": slide} for slide in source.get("slides") or [])
    out.extend({"sheet": sheet} for sheet in source.get("sheets") or [])
    return out


def chunk_view(doc_id: str, text: str, seq: int, span: tuple[int, int], layout: dict) -> dict:
    start, end = span
    return {
        "id": f"{doc_id}.{seq}",
        "seq": seq,
        "chunk_type": "text",
        "content": text[start:end],
        "context_header": "",
        "line_start": line_of(text, start),
        "anchor_id": None,
        "source_locators": locators(locate(layout, start, end)),
    }


def anchor(doc_id: str, evidence_id: str) -> str:
    return f"{doc_id}:ev:{evidence_id}"


def hit_view(item: dict, ids: Ids, content: dict | None, spans: list[tuple[int, int]] | None,
             folder: str | None = None) -> dict:
    """A search result. ``content`` (OJW's content of the hit's build) and its ``spans`` give the line and seq;
    ``folder`` is the document's folder path when known."""

    doc_id = ids.out(item["document_id"])
    source = item.get("source_locator") or {}
    start = source.get("start") if isinstance(source.get("start"), int) else None
    same_build = bool(content) and content.get("build_id") == item.get("build_id")
    seq = seq_of(start, spans) if same_build and spans and start is not None else None
    line = line_of(content["text"], start) if same_build and start is not None else None
    title = str(item.get("title") or "")
    hit = {
        "chunk_id": f"{doc_id}.{seq}" if seq is not None else f"{ids.prefix}{item['evidence_id']}",
        "doc_id": doc_id,
        "kb_id": ids.out(item.get("kb_id")),
        "seq": seq,
        "chunk_type": "text",
        "title": title,
        "file_name": title,
        "context_header": "",
        "content": item.get("text") or "",
        "score": item.get("score"),
        "relevance": None,
        "line_start": line,
        "anchor_id": anchor(doc_id, str(item["evidence_id"])),
        "locators": locators(source),
        "version_id": item.get("document_version_id"),
        "build_id": item.get("build_id"),
    }
    if folder is not None:
        hit["folder_path"] = folder
    return hit


def span_in(text: str | None, start: object, end: object) -> bool:
    """``start``..``end`` is a span of ``text`` (offsets into OJW's content of the same build)."""

    if text is None or not isinstance(start, int) or not isinstance(end, int):
        return False
    return 0 <= start <= end <= len(text)


def evidence_view(source: dict, anchor_id: str, ids: Ids, text: str | None) -> dict:
    """Contract 9.6 from OJW's ``/evidence/{id}/source``; ``text`` is the content of the evidence's build."""

    loc = source.get("source_locator") or {}
    start, end = loc.get("start"), loc.get("end")
    found = locators(loc)
    before = after = ""
    if span_in(text, start, end):
        before = text[max(0, start - CONTEXT_CHARS):start]
        after = text[end:end + CONTEXT_CHARS]
        found.append({"line_start": line_of(text, start), "line_end": line_of(text, max(start, end - 1))})
    title = str(source.get("title") or "")
    return {
        "anchor_id": anchor_id,
        "doc_id": ids.out(source.get("document_id")),
        "kb_id": ids.out(source.get("kb_id")),
        "title": title,
        "file_name": title,
        "section_title": None,
        "text": source.get("text") or "",
        "context_before": before,
        "context_after": after,
        "locators": found,
        "version_id": source.get("document_version_id"),
        "build_id": source.get("build_id"),
        # a citation of a version that is no longer the document's current one
        "historical": bool(source.get("historical")),
    }
