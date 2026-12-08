"""Client of a consumer adapter (contract consumer-agent/v1)."""

from __future__ import annotations

from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx

from ..runs.http import ServiceClient, SseEvent, Who

IMPORT_TIMEOUT = httpx.Timeout(300.0, connect=5.0)


def _seg(value: str) -> str:
    return quote(str(value), safe="")


class ConsumerClient(ServiceClient):
    label = "消费适配服务"

    async def capabilities(self) -> dict:
        return await self.json("GET", "/v1/capabilities") or {}

    async def health(self) -> dict:
        return await self.json("GET", "/v1/health") or {}

    async def runtime(self) -> dict:
        return await self.json("GET", "/v1/runtime") or {}

    async def set_model(self, name: str) -> None:
        await self.json("PUT", "/v1/runtime/model", json_body={"name": name})

    async def put_version(self, who: Who, package_id: str, version: str, *, zip_url: str, digest: str,
                          data_gateway: dict) -> dict:
        body = {"zip_url": zip_url, "digest": digest, "data_gateway": data_gateway}
        return await self.json("PUT", f"/v1/packages/{_seg(package_id)}/versions/{_seg(version)}", who,
                               json_body=body, idempotency_key=f"{package_id}@{version}:{digest}",
                               timeout=IMPORT_TIMEOUT) or {}

    async def create_session(self, who: Who, *, package_id: str = "", version: str = "",
                             title: str | None = None) -> str:
        """A session on the package version; without a package (both empty) one that selects no ontology."""
        body: dict[str, Any] = {"package_id": package_id, "version": version} if package_id else {}
        if title:
            body["title"] = title
        out = await self.json("POST", "/v1/sessions", who, json_body=body)
        return str(out["session_id"])

    async def start_run(self, who: Who, session_id: str, *, question: str, context: list[dict],
                        instructions: str | None = None, idempotency_key: str | None = None) -> str:
        body: dict[str, Any] = {"question": question, "context": context}
        if instructions:
            body["instructions"] = instructions
        out = await self.json("POST", f"/v1/sessions/{_seg(session_id)}/runs", who, json_body=body,
                              idempotency_key=idempotency_key)
        return str(out["run_id"])

    def run_events(self, who: Who, run_id: str, *, after: int = 0) -> AsyncIterator[SseEvent]:
        return self.events(f"/v1/runs/{_seg(run_id)}/events", who, after=after)

    async def cancel(self, who: Who, run_id: str) -> None:
        await self.json("POST", f"/v1/runs/{_seg(run_id)}/cancel", who, json_body={})

    async def interact(self, who: Who, run_id: str, interaction_id: str, *, option_id: str | None = None,
                       text: str | None = None) -> None:
        body = {"option_id": option_id} if option_id else {"text": text or ""}
        await self.json("POST", f"/v1/runs/{_seg(run_id)}/interactions/{_seg(interaction_id)}", who, json_body=body)

    async def tool_output(self, who: Who, run_id: str, call_id: str) -> Any:
        return await self.json("GET", f"/v1/runs/{_seg(run_id)}/tool-outputs/{_seg(call_id)}", who)
