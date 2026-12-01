"""kb-gateway client for provenance.

Titles, folders and knowledge base names of the documents provenance anchors point to, whether those documents
still exist (``resolvable``), and the knowledge bases and documents a material recorded by name only is looked up
in (knowledge-provider/v1 §5.1, §5.2).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import httpx

from ._http import NOT_FOUND, JsonClient, segment

MISSING = NOT_FOUND
DOC_PAGE = 500


class KbgwClient:
    # documents read from one knowledge base when looking a material up by name
    DOC_LIMIT = 5000

    def __init__(self, base_url: str, key: str, *, timeout_s: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = JsonClient(base_url, key, timeout_s=timeout_s, cache_s=60.0, transport=transport)

    @property
    def configured(self) -> bool:
        return self._http.configured

    async def document(self, doc_id: str) -> Any:
        """The knowledge-provider/v1 ``Document``; ``MISSING`` when it is gone; None when unknown."""
        value = await self._http.get(f"v1/documents/{segment(doc_id)}")
        return value if value is MISSING or isinstance(value, dict) else None

    async def kb(self, kb_id: str) -> Any:
        value = await self._http.get(f"v1/kbs/{segment(kb_id)}")
        return value if value is MISSING or isinstance(value, dict) else None

    async def kbs(self) -> list[dict] | None:
        """Every knowledge base (``GET /v1/kbs`` is not paged); None when kb-gateway is not there."""
        value = await self._http.get("v1/kbs")
        if not isinstance(value, dict):
            return None
        return [kb for kb in value.get("items") or [] if isinstance(kb, dict)]

    async def documents(self, kb_id: str) -> list[dict] | None:
        """The documents of a knowledge base, at most ``DOC_LIMIT``; None when a page could not be read."""
        items: list[dict] = []
        while len(items) < self.DOC_LIMIT:
            query = urlencode({"limit": DOC_PAGE, "offset": len(items)})
            value = await self._http.get(f"v1/kbs/{segment(kb_id)}/documents?{query}")
            if not isinstance(value, dict):
                return None
            page = [doc for doc in value.get("items") or [] if isinstance(doc, dict)]
            items.extend(page)
            if len(page) < DOC_PAGE or len(items) >= int(value.get("total") or 0):
                break
        return items[: self.DOC_LIMIT]

    async def aclose(self) -> None:
        await self._http.aclose()
