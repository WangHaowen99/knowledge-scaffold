"""A small JSON client for the upstream services onto-hub reads from.

Short timeouts, a brief cache, and "unavailable" instead of an exception: callers show ``null`` for what
they could not get.
"""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

NOT_FOUND = object()
CACHE_SIZE = 2048


def segment(value: str) -> str:
    """One path segment, percent-encoded (ids may contain ``:``, ``/`` or non-ASCII text)."""
    return quote(str(value), safe="")


class JsonClient:
    def __init__(self, base_url: str, key: str, *, timeout_s: float = 10.0, cache_s: float = 5.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.cache_s = cache_s
        self._cache: dict[str, tuple[float, Any]] = {}
        self._client = None
        if self.base_url:
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            self._client = httpx.AsyncClient(base_url=f"{self.base_url}/", headers=headers, timeout=timeout_s,
                                             trust_env=False, transport=transport)

    @property
    def configured(self) -> bool:
        return self._client is not None

    async def get(self, path: str) -> Any:
        """Parsed JSON; ``NOT_FOUND`` for 404; None when the service is not configured or unavailable."""
        if self._client is None:
            return None
        cached = self._cache.get(path)
        if cached and time.monotonic() - cached[0] < self.cache_s:
            return cached[1]
        try:
            response = await self._client.get(path.lstrip("/"))
        except httpx.HTTPError as exc:
            logger.warning("%s unavailable: %s", self.base_url, type(exc).__name__)
            return None
        if response.status_code == 404:
            value: Any = NOT_FOUND
        elif response.status_code >= 400:
            logger.warning("%s answered %s for a read", self.base_url, response.status_code)
            return None
        else:
            try:
                value = response.json()
            except ValueError:
                return None
        if len(self._cache) >= CACHE_SIZE:
            self._cache.clear()
        self._cache[path] = (time.monotonic(), value)
        return value

    async def delete(self, path: str) -> int | None:
        """The status code of a DELETE; None when the service is not configured or unavailable."""
        if self._client is None:
            return None
        try:
            response = await self._client.delete(path.lstrip("/"))
        except httpx.HTTPError as exc:
            logger.warning("%s unavailable: %s", self.base_url, type(exc).__name__)
            return None
        return response.status_code

    def forget(self) -> None:
        self._cache.clear()

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
