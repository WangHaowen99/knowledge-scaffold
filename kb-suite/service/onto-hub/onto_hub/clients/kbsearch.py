"""kb-gateway as the runs use it.

Search before a consumer run, the page text of a source, and the original files a modeling run imports
(paths and shapes of contract knowledge-provider/v1 §5, served by kb-gateway).
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx

from ..evidence.pagetext import PageText, normalize, page_blocks, page_items
from ..runs.http import ServiceClient, Who

__all__ = ["KbSearch", "PageText", "page_items"]

FILE_TIMEOUT = httpx.Timeout(300.0, connect=5.0)
CHUNK_PAGE = 200
MAX_CHUNKS = 4000
DOC_PAGE = 500


def _seg(value: str) -> str:
    return quote(str(value), safe="")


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

    async def page(self, who: Who, doc_id: str, *, page: int | None, marks: list[str], title: str = "") -> PageText:
        """The text of one page (PDF, Excel): the asked page, or the page the mark is on when it is on another one;
        for Word and others the passage around the first mark. ``title`` is the document's, to drop running headers."""
        chunks = await self._chunks(who, doc_id)
        if page is not None:
            found = page_blocks(chunks, page, marks)
            if found:
                number, blocks = found
                return page_items([{"content": block} for block in blocks], marks, title=title, page=number)
        return page_items(_around_mark(chunks, marks), marks, title=title)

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
