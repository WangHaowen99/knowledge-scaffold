"""RFC 8693 token exchange: turn a Swarm delegation token into the user's token at an upstream issuer.

The adapters (modeling, consumer) call upstream services that only accept their own issuer's tokens
(auth-server). With a token-exchange grant the adapter presents the user's Swarm delegation token as the
``subject_token`` and authenticates itself with client credentials; the issuer answers with a token for
the same (federated) user. Tokens are cached per user and audience until shortly before they expire.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

import httpx

from .delegation import Delegation
from .errors import ApiError

GRANT_TYPE = "urn:ietf:params:oauth:grant-type:token-exchange"
SUBJECT_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:jwt"
REQUESTED_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"
# use a cached token only while it has at least this long to live
MIN_REMAINING_S = 60


@dataclass(frozen=True)
class ExchangedToken:
    access_token: str
    expires_at: float
    user: str


@dataclass
class TokenExchanger:
    token_url: str
    client_id: str
    client_secret: str
    audience: str
    timeout_s: float = 10.0
    clock: object = time.time
    transport: httpx.AsyncBaseTransport | None = None
    _cache: dict[tuple[str, str], ExchangedToken] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def token_for(self, delegation: Delegation) -> ExchangedToken:
        if not delegation.token:
            raise ApiError("auth_required", "没有委托令牌，无法以用户身份调用上游")
        key = (delegation.tenant, delegation.user)
        now = self.clock()
        cached = self._cache.get(key)
        if cached is not None and cached.expires_at - now > MIN_REMAINING_S:
            return cached
        async with self._lock:
            cached = self._cache.get(key)
            if cached is not None and cached.expires_at - self.clock() > MIN_REMAINING_S:
                return cached
            token = await self._exchange(delegation)
            self._cache[key] = token
            return token

    def forget(self, delegation: Delegation) -> None:
        self._cache.pop((delegation.tenant, delegation.user), None)

    async def _exchange(self, delegation: Delegation) -> ExchangedToken:
        form = {
            "grant_type": GRANT_TYPE,
            "subject_token": delegation.token,
            "subject_token_type": SUBJECT_TOKEN_TYPE,
            "requested_token_type": REQUESTED_TOKEN_TYPE,
            "audience": self.audience,
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s, trust_env=False, transport=self.transport) as client:
                resp = await client.post(self.token_url, data=form, auth=(self.client_id, self.client_secret))
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "身份服务不可用") from exc
        if resp.status_code >= 400:
            raise ApiError("auth_required", f"身份交换被拒绝（HTTP {resp.status_code}）")
        body = resp.json() if resp.content else {}
        access = str(body.get("access_token") or "")
        if not access:
            raise ApiError("auth_required", "身份交换没有返回令牌")
        lifetime = float(body.get("expires_in") or 300)
        return ExchangedToken(access_token=access, expires_at=self.clock() + lifetime, user=delegation.user)
