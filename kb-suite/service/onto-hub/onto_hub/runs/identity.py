"""For whom a run acts, over its whole length.

The provider (or the plugin backend, for card actions) brings a delegation token for onto-hub. The
adapters take that same token (modeling-agent/v1 §2, consumer-agent/v1 §2); a long run renews it at Swarm
before it expires, up to its ``gnt`` (``onto_kit.delegation.Renewer``). onto-data and kb-gateway each want a
token for themselves: we ask Swarm's token endpoint for one with the current token as the credential
(swarm-trust/v1 §5) and cache it until shortly before it expires. With the trust layer off there are no
tokens and calls carry the user.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time

import httpx

from onto_kit.caller import Caller
from onto_kit.delegation import RENEW_MARGIN_S, Delegation, Renewer, Verifier
from onto_kit.errors import ApiError

from .http import Who

logger = logging.getLogger(__name__)


def _expiry(token: str) -> float:
    """``exp`` of a token we only pass on (the receiver verifies it); 0 when unreadable."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims.get("exp") or 0)
    except (IndexError, ValueError, TypeError):
        return 0.0


class Identity:
    def __init__(self, *, user: str, name: str = "", delegation: Delegation | None = None,
                 verifier: Verifier | None = None, token_url: str = "",
                 transport: httpx.AsyncBaseTransport | None = None, clock=time.time) -> None:
        self.user = user
        self.name = name or user
        self.delegation = delegation
        self._verifier = verifier
        self._token_url = token_url
        self._transport = transport
        self._clock = clock
        self._renewer = Renewer(token_url, clock=clock, transport=transport) if token_url else None
        self._others: dict[tuple[str, str], str] = {}
        self._lock = asyncio.Lock()

    @classmethod
    def of(cls, caller: Caller, *, verifier: Verifier | None, token_url: str,
           transport: httpx.AsyncBaseTransport | None = None) -> "Identity":
        return cls(user=caller.user or "", name=caller.name, delegation=caller.delegation, verifier=verifier,
                   token_url=token_url, transport=transport)

    @property
    def brief(self) -> dict:
        return {"id": self.user, "name": self.name}

    async def hub(self) -> Who:
        """For the adapters: the onto-hub token, renewed when close to expiry."""
        if self.delegation is None:
            return Who(user=self.user)
        async with self._lock:
            if self._renewer is not None and self._verifier is not None:
                self.delegation = await self._renewer.renew(self.delegation, self._verifier)
        return Who(token=self.delegation.token)

    async def for_audience(self, audience: str, scope: str) -> Who:
        """For onto-data (``onto-data``) or kb-gateway (``kb-gateway``)."""
        if self.delegation is None:
            return Who(user=self.user)
        key = (audience, scope)
        cached = self._others.get(key)
        if cached and _expiry(cached) - self._clock() > RENEW_MARGIN_S:
            return Who(token=cached)
        if not self._token_url:
            raise ApiError("auth_required", f"没有配置 Swarm 的令牌接口，无法替用户调用 {audience}")
        current = (await self.hub()).token
        body = {"audience": audience, "scope": scope, "actor": self.delegation.actor}
        if self.delegation.session:
            body["session"] = self.delegation.session
        if self.delegation.trace:
            body["trace"] = self.delegation.trace
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                response = await client.post(self._token_url, json=body, headers={"Authorization": f"Bearer {current}"})
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "连不上 Swarm 的令牌接口") from exc
        if response.status_code >= 400:
            logger.warning("token for %s refused: %s", audience, response.status_code)
            raise ApiError("auth_required", f"Swarm 不肯签发给 {audience} 的委托令牌")
        token = str((response.json() or {}).get("token") or "")
        if not token:
            raise ApiError("auth_required", f"Swarm 没有返回给 {audience} 的委托令牌")
        self._others[key] = token
        return Who(token=token)

    def adopt(self, caller: Caller) -> None:
        """A fresher token of the same user and participant (the provider's next turn) replaces ours."""
        if caller.delegation is None or self.delegation is None or caller.user != self.user:
            return
        if caller.delegation.actor != self.delegation.actor:
            return
        if caller.delegation.expires_at > self.delegation.expires_at:
            self.delegation = caller.delegation
            self._others.clear()
