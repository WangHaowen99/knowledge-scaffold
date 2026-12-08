"""The onto-data calls a consumer run makes (contract ontology-data/v1 §3, §4.3, §7).

The registry's own onto-data client (``clients/data.py``) covers what the package page needs; this one
covers the run: which objects still lack a mapping, AI mapping of a few objects, its job events, the
query log behind a consumer answer, and the connector list for the shared settings.
"""

from __future__ import annotations

from typing import Any, AsyncIterator
from urllib.parse import quote

from .http import ServiceClient, SseEvent, Who


def _seg(value: str) -> str:
    return quote(str(value), safe="")


def missing_of(body: Any, asked: list[str]) -> list[str]:
    """The objects of ``asked`` that have no mapping.

    ``mapping/needs`` gives no response shape in the contract; accepted: ``{"missing": [keys]}``,
    ``{"objects": [{"key", "mapped"|"status"}]}`` or a plain list of keys or such objects.
    """
    items: Any = body
    if isinstance(body, dict):
        if isinstance(body.get("missing"), list):
            return [str(k) for k in body["missing"] if str(k) in asked]
        items = body.get("objects") or body.get("items") or []
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            out.append(item)
            continue
        if not isinstance(item, dict):
            continue
        mapped = item.get("mapped")
        if mapped is None:
            mapped = item.get("status") not in (None, "missing", "unmapped")
        if not mapped:
            out.append(str(item.get("key") or item.get("object") or ""))
    return [key for key in out if key in asked]


def connector_of(body: Any) -> dict | None:
    if not isinstance(body, dict):
        return None
    connector = body.get("connector")
    if not isinstance(connector, dict):
        connectors = body.get("connectors")
        connector = connectors[0] if isinstance(connectors, list) and connectors else None
    if not isinstance(connector, dict):
        return None
    return {"id": connector.get("id"), "name": connector.get("name"), "type": connector.get("type")}


class DataService(ServiceClient):
    label = "数据服务"

    def _version_path(self, package_id: str, version: str, tail: str) -> str:
        return f"/v1/packages/{_seg(package_id)}/versions/{_seg(version)}/{tail}"

    async def needs(self, who: Who, package_id: str, version: str, objects: list[str]) -> tuple[list[str], dict | None]:
        body = await self.json("GET", self._version_path(package_id, version, "mapping/needs"), who,
                               params={"objects": ",".join(objects)})
        return missing_of(body, objects), connector_of(body)

    async def auto_map(self, who: Who, package_id: str, version: str, objects: list[str]) -> str:
        out = await self.json("POST", self._version_path(package_id, version, "mapping/auto"), who,
                              json_body={"objects": objects})
        return str(out["job_id"])

    def job_events(self, who: Who, job_id: str) -> AsyncIterator[SseEvent]:
        return self.events(f"/v1/jobs/{_seg(job_id)}/events", who)

    async def queries(self, who: Who, request_id: str) -> list[dict]:
        out = await self.json("GET", "/v1/queries", who, params={"request_id": request_id})
        if isinstance(out, dict):
            out = out.get("items") or []
        return [q for q in out or [] if isinstance(q, dict)]

    async def connectors(self, who: Who) -> list[dict]:
        out = await self.json("GET", "/v1/connectors", who)
        if isinstance(out, dict):
            out = out.get("items") or []
        return [c for c in out or [] if isinstance(c, dict)]
