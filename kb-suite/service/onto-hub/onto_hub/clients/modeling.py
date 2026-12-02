"""Client of a modeling adapter (contract modeling-agent/v1)."""

from __future__ import annotations

import json
from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx

from ..runs.http import ServiceClient, SseEvent, Who

UPLOAD_TIMEOUT = httpx.Timeout(300.0, connect=5.0)


def _seg(value: str) -> str:
    return quote(str(value), safe="")


class ModelingClient(ServiceClient):
    label = "建模适配服务"

    async def capabilities(self) -> dict:
        return await self.json("GET", "/v1/capabilities") or {}

    async def health(self) -> dict:
        return await self.json("GET", "/v1/health") or {}

    async def create_workspace(self, who: Who, *, package_id: str, name: str, goal: str | None = None,
                               base: dict | None = None, idempotency_key: str | None = None) -> str:
        body: dict[str, Any] = {"package_id": package_id, "name": name}
        if goal:
            body["goal"] = goal
        if base:
            body["base"] = base
        out = await self.json("POST", "/v1/workspaces", who, json_body=body, idempotency_key=idempotency_key)
        return str(out["workspace_id"])

    async def get_workspace(self, who: Who, workspace_id: str) -> dict:
        return await self.json("GET", f"/v1/workspaces/{_seg(workspace_id)}", who)

    async def materials(self, who: Who, workspace_id: str) -> list[dict]:
        out = await self.json("GET", f"/v1/workspaces/{_seg(workspace_id)}/materials", who)
        return [item for item in out or [] if isinstance(item, dict)]

    async def upload_material(self, who: Who, workspace_id: str, *, file_name: str, content: bytes,
                              content_type: str, source: dict, idempotency_key: str | None = None) -> dict:
        files = {"file": (file_name, content, content_type or "application/octet-stream")}
        data = {"meta": json.dumps({"source": source}, ensure_ascii=False)}
        return await self.json("POST", f"/v1/workspaces/{_seg(workspace_id)}/materials", who, files=files,
                               data=data, idempotency_key=idempotency_key, timeout=UPLOAD_TIMEOUT)

    async def start_run(self, who: Who, workspace_id: str, *, instruction: str, mode: str = "guided",
                        idempotency_key: str | None = None) -> str:
        out = await self.json("POST", f"/v1/workspaces/{_seg(workspace_id)}/runs", who,
                              json_body={"instruction": instruction, "mode": mode}, idempotency_key=idempotency_key)
        return str(out["run_id"])

    def run_events(self, who: Who, workspace_id: str, run_id: str, *, after: int = 0) -> AsyncIterator[SseEvent]:
        return self.events(f"/v1/workspaces/{_seg(workspace_id)}/runs/{_seg(run_id)}/events", who, after=after)

    async def steer(self, who: Who, workspace_id: str, run_id: str, text: str) -> None:
        await self.json("POST", f"/v1/workspaces/{_seg(workspace_id)}/runs/{_seg(run_id)}/steer", who,
                        json_body={"text": text})

    async def cancel(self, who: Who, workspace_id: str, run_id: str) -> None:
        await self.json("POST", f"/v1/workspaces/{_seg(workspace_id)}/runs/{_seg(run_id)}/cancel", who,
                        json_body={})

    async def answer(self, who: Who, workspace_id: str, question_id: str, *, option_id: str | None = None,
                     custom_text: str | None = None, idempotency_key: str | None = None) -> None:
        body = {"option_id": option_id} if option_id else {"custom_text": custom_text or ""}
        await self.json("POST", f"/v1/workspaces/{_seg(workspace_id)}/questions/{_seg(question_id)}/answer", who,
                        json_body=body, idempotency_key=idempotency_key)

    async def release(self, who: Who, workspace_id: str, *, request_id: str) -> dict:
        return await self.json("POST", f"/v1/workspaces/{_seg(workspace_id)}/releases", who,
                               json_body={"request_id": request_id}, idempotency_key=request_id)

    async def release_zip(self, who: Who, workspace_id: str, release_ref: str) -> bytes:
        response = await self.request(
            "GET", f"/v1/workspaces/{_seg(workspace_id)}/releases/{_seg(release_ref)}/package.zip", who,
            timeout=UPLOAD_TIMEOUT)
        return response.content
