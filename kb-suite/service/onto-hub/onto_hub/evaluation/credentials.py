"""The user's auth-server token for the evaluation service, kept usable while an evaluation runs.

Same chain as the two adapters: the delegation onto-hub holds (``aud=onto-hub``) is narrowed at Swarm
(``POST /trust/v1/token`` → ``aud=ks-auth``, scope ``ks:act``), then exchanged at auth-server (RFC 8693, client
``onto-hub``). auth-server issues no refresh token for federated users, so a long evaluation is kept going by
renewing the delegation at Swarm before it expires (up to its ``gnt``) and exchanging it again when the
auth-server token runs low; the caller then hands the new token to the running evaluation.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import time
from typing import Any, Callable

import httpx
from onto_kit.delegation import Delegation, Renewer, Verifier
from onto_kit.errors import ApiError
from onto_kit.exchange import ExchangedToken, TokenExchanger

# lifetime assumed for a narrowed token whose expiry cannot be read (Swarm issues 10 minutes)
DEFAULT_NARROWED_S = 300.0
# a cached auth-server token is reused only while it has at least this long to live
MIN_REMAINING_S = 60.0


def token_expiry(token: str) -> float:
    """The ``exp`` claim of a JWT, read without verification and only to schedule renewals; 0 when unreadable."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return 0.0
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        return 0.0
    exp = claims.get("exp") if isinstance(claims, dict) else None
    return float(exp) if isinstance(exp, (int, float)) else 0.0


class Credentials:
    def __init__(self, *, swarm_token_url: str, swarm_audience: str, swarm_scope: str, exchanger: TokenExchanger,
                 verifier: Callable[[], Verifier | None], clock=time.time,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        """``verifier`` returns onto-hub's delegation verifier (``aud=onto-hub``) when renewals are needed."""
        self.swarm_token_url = swarm_token_url
        self.swarm_audience = swarm_audience
        self.swarm_scope = swarm_scope
        self.exchanger = exchanger
        self._verifier = verifier
        self._renewer = Renewer(swarm_token_url, clock=clock, transport=transport)
        self._clock = clock
        self._transport = transport
        self._cache: dict[tuple[str, str], ExchangedToken] = {}

    async def token(self, delegation: Delegation) -> ExchangedToken:
        """An auth-server token for the delegation's user, reused while it has a minute left."""
        key = (delegation.tenant, delegation.user)
        cached = self._cache.get(key)
        if cached is not None and cached.expires_at - self._clock() > MIN_REMAINING_S:
            return cached
        token = await self.exchanger.token_for(await self._narrowed(delegation))
        self._cache[key] = token
        return token

    async def fresh_token(self, delegation: Delegation) -> ExchangedToken:
        """A newly exchanged token, so the evaluation gets the longest lifetime auth-server grants now."""
        self.forget(delegation)
        return await self.token(delegation)

    def forget(self, delegation: Delegation) -> None:
        self._cache.pop((delegation.tenant, delegation.user), None)
        self.exchanger.forget(delegation)

    async def renewed(self, delegation: Delegation) -> Delegation:
        """The delegation renewed at Swarm when it is about to expire; ``auth_required`` past its ``gnt``."""
        verifier = self._verifier()
        if verifier is None or not self._renewer.needs_renewal(delegation):
            return delegation
        try:
            return await self._renewer.renew(delegation, verifier)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "Swarm 续期委托令牌的接口不可达") from exc

    async def _narrowed(self, delegation: Delegation) -> Delegation:
        if not delegation.token:
            raise ApiError("auth_required", "评测要以用户身份发起（缺委托令牌）")
        body: dict[str, Any] = {"audience": self.swarm_audience, "scope": self.swarm_scope, "actor": delegation.actor}
        if delegation.session:
            body["session"] = delegation.session
        if delegation.trace:
            body["trace"] = delegation.trace
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                resp = await client.post(self.swarm_token_url, json=body,
                                         headers={"Authorization": f"Bearer {delegation.token}"})
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "Swarm 换发令牌的接口不可达") from exc
        if resp.status_code >= 400:
            raise ApiError("auth_required", f"Swarm 拒绝为 {self.swarm_audience} 换发令牌（HTTP {resp.status_code}），"
                           f"委托里要有 {self.swarm_scope}")
        try:
            payload = resp.json() if resp.content else {}
        except ValueError:
            payload = {}
        token = str((payload or {}).get("token") or "")
        if not token:
            raise ApiError("auth_required", "Swarm 没有返回令牌")
        expires_at = token_expiry(token) or self._clock() + DEFAULT_NARROWED_S
        return dataclasses.replace(delegation, token=token, expires_at=expires_at)
