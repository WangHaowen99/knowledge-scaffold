"""onto-hub calls of this package (contract ontology-agent/v1 §3, §7).

Every call shows ``ONTOHUB_PLUGIN_KEY`` (which program calls) and, with Swarm's trust layer
on, a delegation token for the user, issued in-process for participant ``plugin:kb-onto``
(contract swarm-trust/v1). With the trust layer off it passes ``X-User-Id`` like the rest of
kb-suite in that mode.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any
from urllib.parse import quote

import httpx

ACTOR = "plugin:kb-onto"
AUDIENCE = "onto-hub"
DELEGATION_HEADER = "X-Delegation-Token"


class HubError(Exception):
    """onto-hub could not be asked or refused; ``message`` is safe to show."""


def _issue(user: str, scopes: frozenset[str], session: str) -> dict[str, str]:
    """Identity headers for ``user`` (blocking: the trust store is SQLite)."""
    try:
        from jiuwenswarm.trust.config import load_config
        from jiuwenswarm.trust.service import TrustError, get_service
    except ImportError:  # a Swarm without the trust layer
        return {"X-User-Id": user} if user else {}
    if not load_config().enabled:
        return {"X-User-Id": user} if user else {}
    service = get_service()
    principal = service.store.principal(user) if user else None
    if principal is None:
        raise HubError("没有登录用户，无法访问 onto-hub")
    try:
        issued = service.issue(principal, actor=ACTOR, audience=AUDIENCE, scopes=scopes, session=session)
    except TrustError as exc:
        raise HubError(f"Swarm 没有给 {ACTOR} 签发委托令牌：{exc.message}") from exc
    return {DELEGATION_HEADER: issued["token"]}


class OntoHub:
    """A small client; one per call site, the transport is a test seam."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None, timeout_s: float = 10.0) -> None:
        self._url = os.environ.get("ONTOHUB_URL", "").rstrip("/")
        self._key = os.environ.get("ONTOHUB_PLUGIN_KEY", "")
        self._transport = transport
        self._timeout_s = timeout_s

    @property
    def configured(self) -> bool:
        return bool(self._url and self._key)

    async def _call(self, method: str, path: str, *, user: str, scopes: str, session: str = "",
                    body: Any = None) -> Any:
        if not self._url:
            raise HubError("没有配置 onto-hub 地址（ONTOHUB_URL）")
        headers = await asyncio.to_thread(_issue, user, frozenset(scopes.split()), session)
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        try:
            # httpx gives the base URL a trailing slash, so the relative paths stay under it
            async with httpx.AsyncClient(base_url=self._url, timeout=self._timeout_s, trust_env=False,
                                         transport=self._transport) as client:
                resp = await client.request(method, path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise HubError(f"onto-hub 不可用：{type(exc).__name__}") from exc
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise HubError(_error_message(resp))
        return resp.json() if resp.content else None

    async def agents(self, user: str) -> list[dict[str, Any]]:
        items = await self._call("GET", "v1/agents", user=user, scopes="onto:read")
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    async def set_agent_enabled(self, user: str, agent_id: str, enabled: bool) -> None:
        await self._call("PUT", f"v1/agents/{quote(agent_id, safe='')}", user=user, scopes="onto:read onto:manage",
                         body={"enabled": enabled})

    async def shared_settings(self, user: str) -> dict[str, Any]:
        value = await self._call("GET", "v1/shared-settings", user=user, scopes="onto:read")
        return value if isinstance(value, dict) else {}

    async def session_context(self, user: str, session_id: str) -> dict[str, Any]:
        value = await self._call("GET", f"v1/sessions/{quote(session_id, safe='')}/context", user=user,
                                 scopes="onto:read", session=session_id)
        return value if isinstance(value, dict) else {}


def _error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return f"onto-hub HTTP {resp.status_code}"
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    if resp.status_code == 403:
        return "没有权限（需要 onto-admin）"
    return f"onto-hub HTTP {resp.status_code}"
