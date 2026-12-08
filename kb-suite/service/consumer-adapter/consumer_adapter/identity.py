"""Which consumer token to use for a caller.

``exchange`` (default): the caller's delegation token (``aud=onto-hub``) is narrowed at Swarm
(``POST /trust/v1/token`` → ``aud=ks-auth``), then exchanged at auth-server (RFC 8693, client
``consumer-adapter``) for the federated user's auth-server token. The consumer checks that token
against ``/userinfo`` on every request, so the consumer sees the real person.

``static`` (development only): one consumer account logs in with ``POST /auth/login`` and every
kb-suite user acts as that account; the adapter still keeps each user's workspaces apart.

The service account (``CONSUMER_ADAPTER_SERVICE_*``) also reads and changes the consumer's system
model settings, which need the consumer's ``admin`` role.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, TypeVar

import httpx

from onto_kit.caller import Caller
from onto_kit.delegation import Delegation
from onto_kit.errors import ApiError
from onto_kit.exchange import TokenExchanger

from .config import Settings
from .engine import EngineClient, EngineError

T = TypeVar("T")

# reuse a cached token only while it has at least this long to live
MIN_REMAINING_S = 60
DEFAULT_LOGIN_TTL_S = 900


@dataclass
class _Cached:
    token: str
    expires_at: float


@dataclass
class EngineAuth:
    settings: Settings
    engine: EngineClient
    clock: object = time.time
    transport: httpx.AsyncBaseTransport | None = None
    exchanger: TokenExchanger | None = None
    _user_tokens: dict[tuple[str, str], _Cached] = field(default_factory=dict)
    _swarm_tokens: dict[tuple[str, str], _Cached] = field(default_factory=dict)
    _service: _Cached | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def __post_init__(self) -> None:
        if self.exchanger is None and self.settings.identity == "exchange":
            self.exchanger = TokenExchanger(
                token_url=self.settings.auth_token_url, client_id=self.settings.auth_client_id,
                client_secret=self.settings.auth_client_secret, audience=self.settings.auth_audience,
                clock=self.clock, transport=self.transport)

    def _fresh(self, cached: _Cached | None) -> bool:
        return cached is not None and cached.expires_at - self.clock() > MIN_REMAINING_S

    async def token(self, caller: Caller) -> str:
        """The consumer bearer token that acts for ``caller``."""
        if self.settings.identity == "static":
            return await self.service_token()
        delegation = caller.delegation
        if delegation is None or not delegation.token:
            raise ApiError("auth_required", "这个调用要带委托令牌（X-Delegation-Token）")
        key = (delegation.tenant, delegation.user)
        cached = self._user_tokens.get(key)
        if self._fresh(cached):
            return cached.token
        narrowed = await self._narrowed(delegation)
        exchanged = await self.exchanger.token_for(narrowed)
        self._user_tokens[key] = _Cached(exchanged.access_token, exchanged.expires_at)
        return exchanged.access_token

    def forget(self, caller: Caller) -> None:
        """Drop cached tokens after the consumer refused one (401)."""
        if self.settings.identity == "static":
            self._service = None
            return
        delegation = caller.delegation
        if delegation is None:
            return
        key = (delegation.tenant, delegation.user)
        self._user_tokens.pop(key, None)
        self._swarm_tokens.pop(key, None)
        if self.exchanger is not None:
            self.exchanger.forget(delegation)

    async def _narrowed(self, delegation: Delegation) -> Delegation:
        """A delegation for auth-server (``aud=ks-auth``), same user; cached until shortly before it expires."""
        key = (delegation.tenant, delegation.user)
        cached = self._swarm_tokens.get(key)
        if not self._fresh(cached):
            cached = await self._swarm_exchange(delegation)
            self._swarm_tokens[key] = cached
        return dataclasses.replace(delegation, token=cached.token, expires_at=cached.expires_at)

    async def _swarm_exchange(self, delegation: Delegation) -> _Cached:
        # Swarm keeps the token's own actor on an exchange; ``actor`` is sent for the audit trail and for
        # Swarm builds that honour it.
        body = {"audience": self.settings.swarm_audience, "scope": self.settings.swarm_scope,
                "actor": self.settings.swarm_actor}
        if delegation.session:
            body["session"] = delegation.session
        if delegation.trace:
            body["trace"] = delegation.trace
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self.transport) as client:
                resp = await client.post(self.settings.swarm_token_url, json=body,
                                         headers={"Authorization": f"Bearer {delegation.token}"})
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "Swarm 换发令牌的接口不可达") from exc
        if resp.status_code >= 400:
            raise ApiError("auth_required", f"Swarm 拒绝为 {self.settings.swarm_audience} 换发令牌"
                           f"（HTTP {resp.status_code}），委托里要有 {self.settings.swarm_scope}")
        payload = resp.json() if resp.content else {}
        token = str(payload.get("token") or "")
        if not token:
            raise ApiError("auth_required", "Swarm 没有返回令牌")
        expires_at = float(payload.get("expires_at") or (self.clock() + 300))
        return _Cached(token, expires_at)

    async def service_token(self) -> str:
        """The service account's token (``POST /auth/login``), cached until shortly before it expires."""
        if not self.settings.has_service_account:
            raise ApiError("unsupported", "没有配置消费端服务账号（CONSUMER_ADAPTER_SERVICE_USERNAME/_PASSWORD）")
        if self._fresh(self._service):
            return self._service.token
        async with self._lock:
            if self._fresh(self._service):
                return self._service.token
            body = await self.engine.json("POST", "/auth/login", token=None,
                                          json_body={"username": self.settings.service_username,
                                                     "password": self.settings.service_password})
            token = str(body.get("token") or "") if isinstance(body, dict) else ""
            if not token:
                raise ApiError("auth_required", "消费端登录没有返回令牌")
            lifetime = float(body.get("expires_in") or DEFAULT_LOGIN_TTL_S)
            self._service = _Cached(token, self.clock() + lifetime)
            return token


async def with_engine_token(auth: EngineAuth, caller: Caller, action: Callable[[str], Awaitable[T]]) -> T:
    """Run ``action(token)``; when the consumer answers 401 once, drop the cached token and retry."""
    token = await auth.token(caller)
    try:
        return await action(token)
    except EngineError as exc:
        if exc.engine_status != 401:
            raise
    auth.forget(caller)
    return await action(await auth.token(caller))
