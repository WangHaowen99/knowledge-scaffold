"""The consumer adapter's evaluation workspaces (proposed addition to contract consumer-agent/v1).

``POST /v1/evaluation-workspaces`` ``{package_id}`` → ``{workspace_id}``, with the service key and the user's
delegation token like every consumer-agent call. The adapter answers with an engine workspace that belongs to
this user alone, is never shared and is never used for the user's sessions: the evaluation service imports and
activates the version under test there and points its data source at the gateway profile under test. The
same user and package always get the same workspace.
"""

from __future__ import annotations

import re

import httpx
from onto_kit.delegation import DELEGATION_HEADER, Delegation
from onto_kit.errors import ApiError

# what the evaluation service accepts as an evaluation workspace ID
WORKSPACE_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")


class ConsumerWorkspaces:
    def __init__(self, base_url: str, key: str, *, timeout_s: float = 30.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.key = key
        self.timeout_s = timeout_s
        self._transport = transport

    async def evaluation_workspace(self, delegation: Delegation, package_id: str) -> str:
        headers = {"Authorization": f"Bearer {self.key}", DELEGATION_HEADER: delegation.token,
                   "Idempotency-Key": f"evaluation-workspace-{package_id}"}
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout_s, trust_env=False,
                                         transport=self._transport) as client:
                resp = await client.post("/v1/evaluation-workspaces", json={"package_id": package_id}, headers=headers)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "消费适配服务不可达") from exc
        if resp.status_code in (404, 405):
            raise ApiError("unavailable", "消费适配服务还不支持评测工作空间（POST /v1/evaluation-workspaces）")
        if resp.status_code >= 400:
            raise ApiError("unavailable", f"消费适配服务没有给出评测工作空间（HTTP {resp.status_code}）")
        try:
            workspace_id = str((resp.json() or {}).get("workspace_id") or "")
        except (ValueError, AttributeError) as exc:
            raise ApiError("unavailable", "消费适配服务的响应格式不对") from exc
        if not WORKSPACE_ID.fullmatch(workspace_id):
            raise ApiError("unavailable", "消费适配服务给的评测工作空间 ID 不合规")
        return workspace_id
