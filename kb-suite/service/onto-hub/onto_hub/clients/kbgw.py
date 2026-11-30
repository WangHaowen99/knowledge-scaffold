"""kb-gateway client for provenance.

Titles, folders and knowledge base names of the documents provenance anchors point to, and whether those
documents still exist (``resolvable``).
"""

from __future__ import annotations

from typing import Any

import httpx

from ._http import NOT_FOUND, JsonClient, segment

MISSING = NOT_FOUND


class KbgwClient:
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

    async def aclose(self) -> None:
        await self._http.aclose()
