"""Who a turn runs for, shown to onto-hub (contracts swarm-trust/v1, ontology-agent/v1 §2).

Before every turn the provider asks Swarm for a delegation token with the
ticket the host put in the start context's ``env`` (``SWARM_TRUST_TICKET``):
``audience=onto-hub``, ``scope=onto:read onto:write data:read kb:read ks:act``,
``session`` = the Swarm session. onto-hub renews it for long runs and narrows it
for the services behind it (``kb:read`` for kb-gateway, ``data:read`` for onto-data,
``ks:act`` for the knowledge-scaffold login service). Without a ticket (Swarm
trust off) no token is asked for and onto-hub answers by the service key only.
When Swarm refuses, the turn fails: a run must not go on unbound.
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import urljoin

import httpx

logger = logging.getLogger(__name__)

DELEGATION_HEADER = "X-Delegation-Token"
ISSUE_PATH = "/trust/v1/token"
AUDIENCE = "onto-hub"
SCOPE = "onto:read onto:write data:read kb:read ks:act"


class TrustFailed(Exception):
    """Swarm did not sign a delegation: the turn must not run unbound."""


def default_trust_url() -> str:
    return f"http://127.0.0.1:{os.getenv('FRONTEND_PORT', '5173')}"


class TurnIdentity:
    """Per-turn delegation for one harness (one Swarm session, one user)."""

    def __init__(self, *, actor: str, ticket: str = "", trust_url: str = "",
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.actor = actor
        self._ticket = ticket
        self._trust_url = (trust_url or default_trust_url()).rstrip("/")
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return bool(self._ticket)

    async def token(self, session_id: str) -> str:
        """A delegation token for this turn; "" when trust is off."""
        if not self.enabled:
            return ""
        body = {"audience": AUDIENCE, "actor": self.actor, "scope": SCOPE, "session": session_id}
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                resp = await client.post(urljoin(self._trust_url, ISSUE_PATH), json=body,
                                         headers={"X-Swarm-Ticket": self._ticket})
        except httpx.HTTPError as exc:
            raise TrustFailed(f"无法向 Swarm 申请委托令牌：{type(exc).__name__}") from exc
        if resp.status_code == 404:
            logger.info("Swarm has no token endpoint; %s runs without a delegation", self.actor)
            return ""
        if resp.status_code >= 400:
            raise TrustFailed(f"Swarm 没有给 {self.actor} 签发委托令牌：{_message(resp)}")
        try:
            return str(resp.json()["token"])
        except (ValueError, KeyError, TypeError) as exc:
            raise TrustFailed("Swarm 返回的委托令牌格式不对") from exc


def _message(resp: httpx.Response) -> Any:
    try:
        data = resp.json()
    except ValueError:
        return resp.text[:200] or resp.status_code
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        return error.get("message") or resp.status_code
    return error or resp.status_code
