"""Which onto-modeling token a call is made with.

onto-modeling only accepts auth-server tokens (and checks every one at ``/userinfo``). Two ways to get one:

``exchange`` (production): onto-hub forwards the user's Swarm delegation token (``aud=onto-hub``).
  1. narrow it at Swarm (``POST /trust/v1/token``, the token itself as the credential) to ``aud=ks-auth`` with
     the ``ks:act`` scope only;
  2. exchange that at auth-server (RFC 8693 token exchange, client credentials of this adapter) for the user's
     auth-server token (``onto_kit.exchange.TokenExchanger``).
  The result is cached per user until shortly before it expires. Background work (a build run) keeps the
  user's latest delegation token and renews it at Swarm before it expires, up to its ``gnt``.

``static`` (development and tests only): one fixed onto-modeling account logs in (``POST /api/v1/auth/login``)
  and every call runs as that account; when onto-modeling runs without auth (local mode) no token is sent.
  The engine then cannot tell users apart, and publishing to the Hub carries that account's name.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from typing import Protocol

import httpx

from onto_kit.caller import Caller
from onto_kit.delegation import LEEWAY_S, Delegation, Renewer, Verifier
from onto_kit.errors import ApiError
from onto_kit.exchange import ExchangedToken, TokenExchanger

from .config import Settings

logger = logging.getLogger(__name__)

# use a cached engine token only while it has at least this long to live
MARGIN_S = 120.0
Principal = tuple[str, str]  # (tenant, user)


def principal_of(caller: Caller) -> Principal:
    return caller.tenant or "default", caller.require_user()


class Identity(Protocol):
    mode: str

    def remember(self, caller: Caller) -> None: ...

    async def token(self, principal: Principal) -> str | None: ...

    def invalidate(self, principal: Principal) -> None: ...


def _expired(delegation: Delegation, now: float) -> bool:
    return now > delegation.expires_at + LEEWAY_S


class ExchangeIdentity:
    mode = "exchange"

    def __init__(self, *, swarm_token_url: str, ks_audience: str, swarm_scopes: frozenset[str], actor: str,
                 exchanger: TokenExchanger, renewer: Renewer | None = None, verifier: Verifier | None = None,
                 clock=time.time, transport: httpx.AsyncBaseTransport | None = None, timeout_s: float = 10.0) -> None:
        self.swarm_token_url = swarm_token_url
        self.ks_audience = ks_audience
        self.swarm_scopes = swarm_scopes
        self.actor = actor  # how logs name this adapter; the token keeps its own actor
        self.exchanger = exchanger
        self.renewer = renewer
        self.verifier = verifier
        self._clock = clock
        self._transport = transport
        self._timeout_s = timeout_s
        self._delegations: dict[Principal, Delegation] = {}
        self._tokens: dict[Principal, ExchangedToken] = {}
        self._locks: dict[Principal, asyncio.Lock] = {}

    def remember(self, caller: Caller) -> None:
        """Keep the newest delegation token per user for background work."""
        delegation = caller.delegation
        if delegation is None or not caller.user:
            return
        key = principal_of(caller)
        known = self._delegations.get(key)
        if known is None or delegation.expires_at >= known.expires_at:
            self._delegations[key] = delegation

    def invalidate(self, principal: Principal) -> None:
        self._tokens.pop(principal, None)

    def _fresh(self, principal: Principal) -> ExchangedToken | None:
        token = self._tokens.get(principal)
        if token is not None and token.expires_at - self._clock() > MARGIN_S:
            return token
        return None

    async def token(self, principal: Principal) -> str | None:
        lock = self._locks.setdefault(principal, asyncio.Lock())
        cached = self._fresh(principal)
        if cached is not None:
            if self._renewal_due(principal):
                async with lock:
                    await self._keep_alive(principal)
            return cached.access_token
        async with lock:
            cached = self._fresh(principal)
            if cached is not None:
                return cached.access_token
            delegation = await self._usable_delegation(principal)
            narrowed = await self._narrow(delegation)
            self.exchanger.forget(delegation)
            exchanged = await self.exchanger.token_for(dataclasses.replace(delegation, token=narrowed))
            self._tokens[principal] = exchanged
            return exchanged.access_token

    def _renewal_due(self, principal: Principal) -> bool:
        delegation = self._delegations.get(principal)
        if delegation is None or self.renewer is None or self.verifier is None:
            return False
        return self.renewer.needs_renewal(delegation) and not _expired(delegation, self._clock())

    async def _keep_alive(self, principal: Principal) -> None:
        """Renew the user's delegation at Swarm before it lapses, so background work can exchange again later.

        A refused renewal is left for the next exchange to report.
        """
        if not self._renewal_due(principal):
            return
        try:
            self._delegations[principal] = await self.renewer.renew(self._delegations[principal], self.verifier)
        except ApiError as exc:
            logger.info("delegation renewal refused: %s", exc.message)

    async def _usable_delegation(self, principal: Principal) -> Delegation:
        await self._keep_alive(principal)
        delegation = self._delegations.get(principal)
        if delegation is None:
            raise ApiError("auth_required", "需要新的委托令牌才能以这个用户的身份调用建模")
        if _expired(delegation, self._clock()):
            raise ApiError("auth_required", "委托令牌已过期，需要新的委托")
        return delegation

    async def _narrow(self, delegation: Delegation) -> str:
        """Swarm signs an ``aud=ks-auth`` token for the same user, actor and grant with only the needed scopes."""
        scopes = delegation.scopes & self.swarm_scopes
        if not scopes:
            wanted = " ".join(sorted(self.swarm_scopes))
            raise ApiError("forbidden", f"委托令牌没有 {wanted} 权限，不能以用户身份调用建模")
        logger.info("%s narrows a delegation of %s (actor %s) to %s", self.actor, delegation.user, delegation.actor,
                    self.ks_audience)
        # Swarm keeps the token's actor when it narrows; ask for the same one
        body = {"audience": self.ks_audience, "scope": " ".join(sorted(scopes)), "actor": delegation.actor}
        if delegation.session:
            body["session"] = delegation.session
        if delegation.trace:
            body["trace"] = delegation.trace
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s, trust_env=False, transport=self._transport) as client:
                resp = await client.post(self.swarm_token_url, json=body,
                                         headers={"Authorization": f"Bearer {delegation.token}"})
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "Swarm 不可用，换不到建模身份") from exc
        if resp.status_code >= 400:
            raise ApiError("auth_required", f"Swarm 拒绝换取建模身份（HTTP {resp.status_code}）")
        token = str((resp.json() or {}).get("token") or "") if resp.content else ""
        if not token:
            raise ApiError("auth_required", "Swarm 没有返回令牌")
        return token


class StaticIdentity:
    """One fixed engine account. Not for production: every user runs as it (see the module docstring)."""

    mode = "static"

    def __init__(self, *, engine_url: str, username: str, password: str, clock=time.time,
                 transport: httpx.AsyncBaseTransport | None = None, timeout_s: float = 10.0) -> None:
        self.engine_url = engine_url
        self.username = username
        self._password = password
        self._clock = clock
        self._transport = transport
        self._timeout_s = timeout_s
        self._auth_enabled: bool | None = None
        self._access = ""
        self._refresh = ""
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    def remember(self, caller: Caller) -> None:
        return None

    def invalidate(self, principal: Principal) -> None:
        self._expires_at = 0.0

    async def _post(self, path: str, body: dict) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s, trust_env=False, transport=self._transport,
                                         base_url=self.engine_url) as client:
                return await client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "建模服务不可用") from exc

    async def _auth_on(self) -> bool:
        if self._auth_enabled is None:
            try:
                async with httpx.AsyncClient(timeout=self._timeout_s, trust_env=False, transport=self._transport,
                                             base_url=self.engine_url) as client:
                    resp = await client.get("api/v1/client-config")
                resp.raise_for_status()
                self._auth_enabled = bool(((resp.json() or {}).get("auth") or {}).get("enabled"))
            except (httpx.HTTPError, ValueError) as exc:
                raise ApiError("unavailable", "建模服务不可用") from exc
        return self._auth_enabled

    def _take(self, body: dict) -> bool:
        access = str(body.get("access_token") or "")
        if not access:
            return False
        self._access = access
        self._refresh = str(body.get("refresh_token") or "")
        self._expires_at = self._clock() + float(body.get("expires_in") or 300)
        return True

    async def token(self, principal: Principal) -> str | None:
        if not await self._auth_on():
            return None
        if self._access and self._expires_at - self._clock() > MARGIN_S:
            return self._access
        async with self._lock:
            if self._access and self._expires_at - self._clock() > MARGIN_S:
                return self._access
            if self._refresh:
                resp = await self._post("api/v1/auth/refresh", {"refresh_token": self._refresh})
                if resp.status_code < 400 and self._take(resp.json() or {}):
                    return self._access
            if not self.username:
                raise ApiError("unavailable", "建模开了登录，static 身份要配 STATIC_USERNAME / STATIC_PASSWORD")
            resp = await self._post("api/v1/auth/login", {"username": self.username, "password": self._password})
            if resp.status_code >= 400 or not self._take(resp.json() or {}):
                raise ApiError("unavailable", f"static 账号登录建模失败（HTTP {resp.status_code}）")
            return self._access


def build_identity(settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                   verifier: Verifier | None = None) -> Identity:
    if settings.identity == "static":
        logger.warning("static identity: every call runs as one onto-modeling account; not for production")
        return StaticIdentity(engine_url=settings.engine_url, username=settings.static_username,
                              password=settings.static_password, transport=transport)
    exchanger = TokenExchanger(token_url=settings.auth_token_url, client_id=settings.auth_client_id,
                               client_secret=settings.auth_client_secret, audience=settings.auth_audience,
                               transport=transport)
    # the Swarm token endpoint renews too (same audience, POST /trust/v1/token)
    renewer = Renewer(settings.swarm_token_url, transport=transport) if settings.swarm_token_url else None
    return ExchangeIdentity(swarm_token_url=settings.swarm_token_url, ks_audience=settings.ks_audience,
                            swarm_scopes=frozenset(settings.swarm_scopes), actor=settings.swarm_actor,
                            exchanger=exchanger,
                            renewer=renewer, verifier=verifier, transport=transport)
