"""Managed enterprise document metadata and aggregates, computed before pagination."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import datetime, timezone

from .auth import CAP_INGEST, Principal
from .authz import DELETE, ENTERPRISE_ID, REMOVE_DOCUMENT, UPDATE, AuthzNotFound
from .deps import state
from .registry import Backend, UpstreamError, require
from .upload_sessions import normalize_folder


def check_metadata(backend: Backend, kb_id: str, items: list[dict]) -> None:
    if not isinstance(items, list):
        raise AuthzNotFound()
    for doc in items:
        if not isinstance(doc, dict) or doc.get("kb_id") != kb_id or not backend.owns(doc.get("id")):
            raise AuthzNotFound()
        if not ENTERPRISE_ID.fullmatch(doc["id"]) or ":" in doc["id"]:
            raise AuthzNotFound()


def check_references(doc_id: str, page: dict) -> None:
    """A chunk or structure window may only reference the document we authorized."""
    if not isinstance(page, dict) or page.get("doc_id", doc_id) != doc_id:
        raise AuthzNotFound()
    for field, key in (("items", "anchor_id"), ("anchors", "id")):
        rows = page.get(field, [])
        if not isinstance(rows, list):
            raise AuthzNotFound()
        for row in rows:
            if not isinstance(row, dict) or row.get("doc_id", doc_id) != doc_id:
                raise AuthzNotFound()
            anchor = row.get(key)
            if anchor is not None and (not isinstance(anchor, str) or not anchor.startswith(doc_id + ":")):
                raise AuthzNotFound()


async def sync(backend: Backend, principal: Principal, kb_id: str, items: list[dict]) -> None:
    """Only managed list rows and newly created provider documents may register metadata."""
    check_metadata(backend, kb_id, items)
    names = {}
    for doc in items:
        name = doc.get("file_name") or doc.get("title") or doc["id"]
        names[doc["id"]] = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(name))[:512].strip() or doc["id"]
    documents = [{"doc_id": doc_id, "name": name} for doc_id, name in names.items()]
    await state().authz.sync_documents(principal, kb_id, documents)


async def restricted(backend: Backend, principal: Principal, kb_id: str) -> bool:
    """Aggregate views have no trustworthy per-document provenance. Owners can see the entire KB."""
    if not backend.enterprise_managed:
        return False
    policy = state().authz
    access = await policy.documents(principal, kb_id, [])
    return access.restricted and kb_id not in await policy.decisions(principal, DELETE, {kb_id})


async def annotate_mutations(backend: Backend, principal: Principal, kb_id: str, items: list[dict]) -> None:
    """Only check the visible page. A detached document may still have an independent read grant."""
    if not items:
        return
    policy = state().authz
    owner = None
    ids = [item["id"] for item in items]
    for permission, feature, field in (
        (UPDATE, "documents.reprocess", "can_update"),
        (REMOVE_DOCUMENT, "documents.delete", "can_delete"),
    ):
        allowed = set()
        if (CAP_INGEST in principal.capabilities and backend.has(feature)
                and kb_id in await policy.decisions(principal, permission, {kb_id})):
            if owner is None:
                owner = kb_id in await policy.decisions(principal, DELETE, {kb_id})
            allowed = set(ids) if owner else await policy.mutable_documents(principal, kb_id, ids, permission)
        for item in items:
            item[field] = item["id"] in allowed


async def _fetch(backend: Backend, kb_id: str, params: dict) -> tuple[list[dict], int]:
    require(backend)
    data = await backend.json("GET", f"/v1/kbs/{kb_id}/documents", params=params)
    if not isinstance(data, dict) or type(data.get("total")) is not int or data["total"] < 0:
        raise UpstreamError(502, "backend_error", "invalid document list")
    items = data.get("items")
    check_metadata(backend, kb_id, items)
    return items, data["total"]


async def _filter(backend: Backend, principal: Principal, kb_id: str, items: list[dict]) -> tuple[list[dict], bool]:
    await sync(backend, principal, kb_id, items)
    access = await state().authz.documents(principal, kb_id, [d["id"] for d in items])
    visible = [{**d, "can_download": d["id"] in access.download} for d in items if d["id"] in access.read]
    return visible, access.restricted or len(visible) != len(items)


async def pages(backend: Backend, kb_id: str, params: dict) -> AsyncIterator[list[dict]]:
    offset = 0
    while True:
        items, total = await _fetch(backend, kb_id, {**params, "limit": 500, "offset": offset})
        if not items:
            return
        yield items
        offset += len(items)
        if offset >= total:
            return


async def visible(backend: Backend, principal: Principal, kb_id: str, params: dict) -> AsyncIterator[dict]:
    async for items in pages(backend, kb_id, params):
        allowed, _ = await _filter(backend, principal, kb_id, items)
        for doc in allowed:
            yield doc


async def page(backend: Backend, principal: Principal, kb_id: str, params: dict) -> dict:
    # Only use the provider's offset and total when the entire KB is readable.
    if not (await state().authz.documents(principal, kb_id, [])).restricted:
        items, total = await _fetch(backend, kb_id, params)
        allowed, changed = await _filter(backend, principal, kb_id, items)
        if not changed:
            return {"items": allowed, "total": total}
    result, total = [], 0
    async for doc in visible(backend, principal, kb_id, params):
        if total >= params["offset"] and len(result) < params["limit"]:
            result.append(doc)
        total += 1
    return {"items": result, "total": total}


def _stats() -> dict:
    return dict(documents=0, completed=0, processing=0, queued=0, failed=0, cancelled=0)


def _count(stats: dict, doc: dict) -> None:
    stats["documents"] += 1
    status = doc.get("parse_status")
    if status == "pending":
        stats["queued"] += 1
        stats["processing"] += 1
    elif status in ("completed", "processing", "failed", "cancelled"):
        stats[status] += 1


def _include_folder(folder: dict, doc: dict) -> None:
    _count(folder, doc)
    name = doc.get("file_name") or ""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else "other"
    kinds = folder["file_types"]
    kinds[ext] = kinds.get(ext, 0) + 1
    try:
        created = datetime.fromisoformat(doc.get("created_at") or "")
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        stamp = created.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        return
    folder["first_uploaded_at"] = min(stamp, folder.get("first_uploaded_at", stamp))


async def overview(backend: Backend, principal: Principal, kb_id: str, *, folders: bool = False) -> tuple[dict, bool]:
    stats, entries, downloadable = _stats(), {}, False
    async for doc in visible(backend, principal, kb_id, {"include_summary": "false"}):
        _count(stats, doc)
        downloadable |= doc["can_download"]
        if folders:
            path = normalize_folder(doc.get("folder_path") or "")
            while path:
                folder = entries.setdefault(path, {"path": path, "file_types": {}, **_stats()})
                _include_folder(folder, doc)
                path = path.rpartition("/")[0]
    return {"items": [folder for _, folder in sorted(entries.items())], "stats": stats}, downloadable
