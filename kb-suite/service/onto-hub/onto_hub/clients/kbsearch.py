"""kb-gateway as the runs use it.

Search before a consumer run, the page text of a source, and the original files a modeling run imports
(paths and shapes of contract knowledge-provider/v1 §5, served by kb-gateway).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx

from ..runs.http import ServiceClient, Who

FILE_TIMEOUT = httpx.Timeout(300.0, connect=5.0)
CHUNK_PAGE = 200
MAX_CHUNKS = 4000
DOC_PAGE = 500
PAGE_TEXT_MAX = 6000
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_SPACE = re.compile(r"\s+")


def _seg(value: str) -> str:
    return quote(str(value), safe="")


def normalize(text: str) -> str:
    return _SPACE.sub("", text or "").strip("。．.，,；;：:")


@dataclass(frozen=True)
class PageText:
    items: list[dict]
    section: str


def _chunk_pages(chunk: dict) -> set[int]:
    pages = set()
    for loc in chunk.get("source_locators") or chunk.get("locators") or []:
        page = loc.get("page") if isinstance(loc, dict) else None
        if isinstance(page, int):
            pages.add(page)
    return pages


def _blocks_of(content: str) -> list[tuple[int, str]]:
    """(heading level or 0 for a paragraph, text) for each block of a chunk's markdown."""
    out: list[tuple[int, str]] = []
    paragraph: list[str] = []
    for line in (content or "").splitlines():
        heading = _HEADING.match(line.strip())
        if heading or not line.strip():
            if paragraph:
                out.append((0, " ".join(paragraph)))
                paragraph = []
            if heading:
                out.append((len(heading.group(1)), heading.group(2).strip()))
            continue
        paragraph.append(line.strip())
    if paragraph:
        out.append((0, " ".join(paragraph)))
    return out


def _highlighted(text: str, marks: list[str]) -> bool:
    flat = normalize(text)
    for mark in marks:
        core = mark[:24]
        if not core:
            continue
        if core in flat:
            return True
        # a short paragraph quoted in full by a longer mark
        if len(flat) >= 12 and flat in mark:
            return True
    return False


def page_items(chunks: list[dict], marks: list[str]) -> PageText:
    """Turn the chunks of one page into ``page_text`` items: the shallowest heading level is h3, deeper h4."""
    blocks = [block for chunk in chunks for block in _blocks_of(str(chunk.get("content") or ""))]
    levels = [level for level, _ in blocks if level]
    top = min(levels) if levels else 0
    normalized = [normalize(m) for m in marks if m]
    items, used, section = [], 0, ""
    for level, block_text in blocks:
        if used >= PAGE_TEXT_MAX:
            break
        text = block_text[: PAGE_TEXT_MAX - used]
        used += len(text)
        if level:
            kind = "h3" if level == top else "h4"
            section = section or (text if kind == "h3" else "")
            items.append({"kind": kind, "text": text, "highlight": False})
            continue
        items.append({"kind": "p", "text": text, "highlight": _highlighted(text, normalized)})
    return PageText(items, section)


class KbSearch(ServiceClient):
    label = "知识网关"

    async def search(self, who: Who, *, query: str, kb_ids: list[str], top_k: int) -> list[dict]:
        body = {"query": query, "kb_ids": kb_ids, "top_k": top_k}
        out = await self.json("POST", "/v1/search", who, json_body=body) or {}
        return [hit for hit in out.get("items") or [] if isinstance(hit, dict)]

    async def kbs(self, who: Who) -> list[dict]:
        out = await self.json("GET", "/v1/kbs", who) or {}
        return list(out.get("items") or [])

    async def document(self, who: Who, doc_id: str) -> dict:
        return await self.json("GET", f"/v1/documents/{_seg(doc_id)}", who) or {}

    async def documents(self, who: Who, kb_id: str, *, folder: str | None, limit: int) -> list[dict]:
        """Documents of a knowledge base (only a folder and its subfolders when given), at most ``limit``."""
        items: list[dict] = []
        offset = 0
        while len(items) < limit:
            params: dict[str, Any] = {"limit": min(DOC_PAGE, limit - len(items)), "offset": offset}
            if folder:
                params["folder"] = folder
            out = await self.json("GET", f"/v1/kbs/{_seg(kb_id)}/documents", who, params=params) or {}
            page = [doc for doc in out.get("items") or [] if isinstance(doc, dict)]
            items.extend(_in_folder(page, folder))
            offset += len(page)
            if not page or offset >= int(out.get("total") or 0):
                break
        return items[:limit]

    async def download(self, who: Who, doc_id: str) -> tuple[bytes, str]:
        response = await self.request("GET", f"/v1/documents/{_seg(doc_id)}/file", who, timeout=FILE_TIMEOUT)
        return response.content, response.headers.get("content-type", "application/octet-stream")

    async def page(self, who: Who, doc_id: str, *, page: int | None, marks: list[str]) -> PageText:
        """The text of one page (PDF, Excel), or the passage around the first mark (Word and others)."""
        chunks = await self._chunks(who, doc_id)
        if page is not None:
            on_page = [c for c in chunks if page in _chunk_pages(c)]
            if on_page:
                return page_items(on_page, marks)
        return page_items(_around_mark(chunks, marks), marks)

    async def _chunks(self, who: Who, doc_id: str) -> list[dict]:
        chunks: list[dict] = []
        while len(chunks) < MAX_CHUNKS:
            out = await self.json("GET", f"/v1/documents/{_seg(doc_id)}/chunks", who,
                                  params={"offset": len(chunks), "limit": CHUNK_PAGE}) or {}
            page = [c for c in out.get("items") or [] if isinstance(c, dict)]
            chunks.extend(page)
            if len(page) < CHUNK_PAGE or len(chunks) >= int(out.get("total") or 0):
                break
        return chunks


def _in_folder(docs: list[dict], folder: str | None) -> list[dict]:
    """Backends without the ``folders`` feature ignore ``folder``: filter by ``folder_path`` here as well."""
    if not folder:
        return docs
    prefix = PurePosixPath(folder.strip("/"))
    out = []
    for doc in docs:
        if PurePosixPath(str(doc.get("folder_path") or "").strip("/")).is_relative_to(prefix):
            out.append(doc)
    return out


def _around_mark(chunks: list[dict], marks: list[str]) -> list[dict]:
    normalized = [normalize(m)[:24] for m in marks if m]
    for index, chunk in enumerate(chunks):
        flat = normalize(str(chunk.get("content") or ""))
        if any(mark and mark in flat for mark in normalized):
            return chunks[max(0, index - 1): index + 2]
    return chunks[:1]
