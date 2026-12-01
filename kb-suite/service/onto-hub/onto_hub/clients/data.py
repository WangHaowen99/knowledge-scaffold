"""onto-data client (contract ontology-data/v1): mapping counts, connectors and the per-object mapping, and
dropping the mappings of a deleted package.

Everything here is optional for the registry: when onto-data is not deployed or does not answer, the
overview shows ``health.mapping = null`` and no connector sources, and entry attributes carry no mapping; a
package is deleted all the same, and onto-data drops its leftover mappings when they hold up deleting a
connector.

onto-data reads packages from onto-hub too (a version's parent, its objects, the caller's role). While onto-hub
answers such a request it does not ask onto-data back: the two would wait on each other until a timeout, and a
few of those at once use up the connection pool. ``answering_onto_data()`` marks the request (deps.caller).
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from typing import Any

import httpx

from ._http import NOT_FOUND, JsonClient, segment

logger = logging.getLogger(__name__)
_ANSWERING_ONTO_DATA: ContextVar[bool] = ContextVar("ontohub_answering_onto_data", default=False)


def answering_onto_data() -> None:
    """The current request comes from onto-data: nothing in it asks onto-data."""
    _ANSWERING_ONTO_DATA.set(True)


class DataClient:
    def __init__(self, base_url: str, key: str, *, timeout_s: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = JsonClient(base_url, key, timeout_s=timeout_s, cache_s=5.0, transport=transport)

    @property
    def configured(self) -> bool:
        return self._http.configured

    async def _get(self, package_id: str, version: str, tail: str) -> dict[str, Any] | None:
        if _ANSWERING_ONTO_DATA.get():
            return None
        value = await self._http.get(f"v1/packages/{segment(package_id)}/versions/{segment(version)}/{tail}")
        return value if isinstance(value, dict) and value is not NOT_FOUND else None

    async def summary(self, package_id: str, version: str) -> dict[str, Any] | None:
        """The mapping counts of a version (§5), or None.

        ``{attributes: {mapped, total, pending, skipped, missing}, objects: {configured, total},
        connectors: [{id, name, tables}]}``
        """
        return await self._get(package_id, version, "mapping/summary")

    async def mapping(self, package_id: str, version: str) -> dict[str, Any] | None:
        """The whole mapping of a version (§4.1) or None."""
        return await self._get(package_id, version, "mapping")

    async def drop_package(self, package_id: str) -> bool:
        """Have onto-data drop every mapping of a package just deleted (§4.3); False, logged, when it did not.

        Goes with onto-data's ``hub`` key and no user: onto-data checks with onto-hub that the package is gone.
        """
        if _ANSWERING_ONTO_DATA.get() or not self.configured:
            return False
        status = await self._http.delete(f"v1/packages/{segment(package_id)}/mapping")
        self._http.forget()
        if status != 204:
            logger.warning("onto-data kept the mappings of deleted package %s (%s)", package_id,
                           f"HTTP {status}" if status else "unavailable")
            return False
        return True

    def forget(self) -> None:
        self._http.forget()

    async def aclose(self) -> None:
        await self._http.aclose()
