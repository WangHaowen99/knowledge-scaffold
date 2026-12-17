"""Delegation tokens from Swarm: who a call is made for (contract ``swarm-trust/v1``).

A service key (``auth.py``) says *which program* is calling. A delegation
token says *for whom*: Swarm signs it with its Ed25519 key for one user, one
acting participant (the MCP connector, a plugin, DA ...), one audience and a
few scopes, valid for minutes. The gateway verifies it against Swarm's JWKS and
never trusts a plain header for the user.

DA-java cannot forward a token on its tool calls, so the DA provider (running
inside Swarm) *binds* DA's session id to the user once per turn
(``PUT /v1/trust/sessions/{id}``, service key + token); later tool calls of
that session with the DA key are answered for the bound user.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .auth import CAP_INGEST, CAP_MANAGE, CAP_REPROCESS, CAP_RETRIEVE, AuthError

logger = logging.getLogger(__name__)

DELEGATION_HEADER = "x-delegation-token"
DELEGATION_TYP = "deleg+jwt"
LEEWAY_S = 30
# a binding never outlives this, whatever the token's grant says
MAX_BINDING_S = 24 * 3600
JWKS_MIN_REFRESH_S = 30.0

# delegation scopes -> gateway capabilities
SCOPE_CAPABILITIES = {
    "kb:read": frozenset({CAP_RETRIEVE}),
    "kb:write": frozenset({CAP_INGEST, CAP_REPROCESS}),
    "kb:manage": frozenset({CAP_MANAGE}),
}
MODES = ("off", "optional", "required")


@dataclass(frozen=True)
class Delegation:
    """The verified claims of one delegation token."""

    user: str
    tenant: str
    actor: str
    name: str = ""
    groups: tuple[str, ...] = ()
    roles: tuple[str, ...] = ()
    scopes: frozenset[str] = frozenset()
    session: str = ""
    trace: str = ""
    expires_at: float = 0.0
    engine_binding: bool = False
    grant_until: float = 0.0
    token_id: str = ""

    @property
    def capabilities(self) -> frozenset[str]:
        caps: set[str] = set()
        for scope in self.scopes:
            caps |= SCOPE_CAPABILITIES.get(scope, frozenset())
        return frozenset(caps)

    def is_admin(self) -> bool:
        return "kb-admin" in self.roles

    def brief(self) -> dict[str, Any]:
        return {"user": self.user, "tenant": self.tenant, "actor": self.actor, "trace": self.trace}

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any], *, enterprise: bool = False) -> "Delegation":
        def names(key: str) -> tuple[str, ...]:
            value = claims.get(key) or []
            return tuple(str(v) for v in value) if isinstance(value, list) else ()

        act = claims.get("act") if isinstance(claims.get("act"), Mapping) else {}
        if enterprise:
            tenant = claims.get("tenant")
            if not isinstance(tenant, str) or not isinstance(claims.get("sub"), str):
                raise AuthError(401, "missing enterprise delegation")
            groups = claims.get("groups")
            unassigned = False
            if isinstance(groups, list):
                for group in groups:
                    group_id = group.get("group_id") if isinstance(group, Mapping) else group
                    if group_id == "__none__":
                        unassigned = True
                        break
            if tenant == "__none__" or claims.get("group_id") == "__none__" or unassigned:
                raise AuthError(401, "enterprise delegation has no organization")
            if any(claims.get(key, tenant) != tenant for key in ("tenant_id", "group_id")):
                raise AuthError(401, "conflicting delegation tenant")
            exp = claims.get("exp")
            if not all(type(v) in (int, float) and 0 < v < 1e12 for v in (exp, claims.get("gnt", exp))):
                raise AuthError(401, "invalid delegation lifetime")
        user, tenant = str(claims.get("sub") or ""), str(claims.get("tenant") or "")
        if not user or not tenant:
            raise AuthError(401, "delegation token names no user or tenant")
        exp = float(claims.get("exp") or 0)
        return cls(
            user=user, tenant=tenant, actor=str(act.get("sub") or ""), name=str(claims.get("name") or ""),
            groups=names("groups"), roles=names("roles"), scopes=frozenset(str(claims.get("scope") or "").split()),
            session=str(claims.get("sid") or ""), trace=str(claims.get("trace") or ""), expires_at=exp,
            engine_binding=claims.get("engine_binding") is True,
            grant_until=float(claims.get("gnt") or exp),
            token_id=str(claims.get("jti") or ""),
        )


def _b64url_decode(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as exc:
        raise AuthError(401, "malformed delegation token") from exc


def _kid(key: Ed25519PublicKey) -> str:
    from cryptography.hazmat.primitives import serialization

    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    x = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": x}, separators=(",", ":"), sort_keys=True)
    return base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest()).rstrip(b"=").decode()


def parse_jwks(data: Mapping[str, Any]) -> dict[str, Ed25519PublicKey]:
    keys: dict[str, Ed25519PublicKey] = {}
    for jwk in data.get("keys") or []:
        if isinstance(jwk, Mapping) and jwk.get("kty") == "OKP" and jwk.get("crv") == "Ed25519":
            key = Ed25519PublicKey.from_public_bytes(_b64url_decode(str(jwk.get("x") or "")))
            keys[str(jwk.get("kid") or _kid(key))] = key
    return keys


def decode(token: str, keys: Mapping[str, Ed25519PublicKey], *, issuer: str, audience: str,
           now: float | None = None) -> dict[str, Any]:
    """Signature, type, issuer, audience and time; only EdDSA is accepted."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise AuthError(401, "malformed delegation token")
    try:
        header = json.loads(_b64url_decode(parts[0]))
        claims = json.loads(_b64url_decode(parts[1]))
    except ValueError as exc:
        raise AuthError(401, "malformed delegation token") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise AuthError(401, "malformed delegation token")
    if header.get("alg") != "EdDSA" or header.get("typ") != DELEGATION_TYP:
        raise AuthError(401, "not a delegation token")
    key = keys.get(str(header.get("kid") or ""))
    if key is None:
        raise KeyError(header.get("kid"))
    try:
        key.verify(_b64url_decode(parts[2]), f"{parts[0]}.{parts[1]}".encode("ascii"))
    except InvalidSignature as exc:
        raise AuthError(401, "delegation token signature does not match") from exc
    now = time.time() if now is None else now
    if claims.get("iss") != issuer:
        raise AuthError(401, "delegation token from another issuer")
    aud = claims.get("aud")
    if audience not in (aud if isinstance(aud, list) else [aud]):
        raise AuthError(401, "delegation token is for another audience")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or now - LEEWAY_S > exp:
        raise AuthError(401, "delegation token expired")
    return claims


class Verifier:
    """Verifies tokens against the issuer's JWKS, fetched lazily and again when an unknown key id shows up."""

    def __init__(self, jwks_url: str, issuer: str, audience: str, *, keys: Mapping[str, Ed25519PublicKey] | None = None,
                 clock=time.time) -> None:
        self.jwks_url, self.issuer, self.audience = jwks_url, issuer, audience
        self._keys: dict[str, Ed25519PublicKey] = dict(keys or {})
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()
        self._clock = clock

    async def _refresh(self) -> None:
        async with self._lock:
            if time.monotonic() - self._fetched_at < JWKS_MIN_REFRESH_S and self._keys:
                return
            if not self.jwks_url:
                return
            try:
                async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                    resp = await client.get(self.jwks_url)
                    resp.raise_for_status()
                    self._keys = parse_jwks(resp.json())
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("cannot fetch the delegation JWKS: %s", type(exc).__name__)
            self._fetched_at = time.monotonic()

    async def verify(self, token: str, *, enterprise: bool = False) -> Delegation:
        if not self._keys:
            await self._refresh()
        try:
            claims = decode(token, self._keys, issuer=self.issuer, audience=self.audience, now=self._clock())
        except KeyError:
            await self._refresh()
            try:
                claims = decode(token, self._keys, issuer=self.issuer, audience=self.audience, now=self._clock())
            except KeyError as exc:
                raise AuthError(401, "delegation token signed with an unknown key") from exc
        return Delegation.from_claims(claims, enterprise=enterprise)


@dataclass
class _Binding:
    delegation: Delegation
    until: float


@dataclass
class SessionBindings:
    """DA session id -> the user its turn runs for (in memory; the provider binds again every turn)."""

    clock: Any = time.time
    _items: dict[str, _Binding] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def bind(self, session_id: str, delegation: Delegation) -> float:
        now = self.clock()
        until = min(delegation.grant_until or delegation.expires_at, now + MAX_BINDING_S)
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if v.until > now}
            self._items[session_id] = _Binding(delegation, until)
        return until

    def get(self, session_id: str) -> Delegation | None:
        with self._lock:
            binding = self._items.get(session_id)
        if binding is None or binding.until < self.clock():
            return None
        return binding.delegation

    def unbind(self, session_id: str) -> None:
        with self._lock:
            self._items.pop(session_id, None)


@dataclass
class Trust:
    """The gateway's delegation settings.

    ``off`` ignores tokens, ``optional`` honours them when present, ``required`` also gives the keys in
    ``required_keys`` no knowledge base when a call carries no user (the call itself still works: an MCP
    handshake or a tool listing needs nobody's data).
    """

    mode: str = "off"
    verifier: Verifier | None = None
    bindings: SessionBindings = field(default_factory=SessionBindings)
    required_keys: frozenset[str] = frozenset()
    # keys whose calls are matched to a bound session by X-Session-Id
    require_qualified_binding: bool = False
    binding_keys: frozenset[str] = frozenset({"da"})

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"KBGW_TRUST_MODE must be one of {', '.join(MODES)}")
        if self.mode != "off" and self.verifier is None:
            raise ValueError("KBGW_TRUST_MODE needs KBGW_TRUST_JWKS_URL")

    @property
    def enabled(self) -> bool:
        return self.mode != "off"

    def user_required(self, key_name: str) -> bool:
        return self.mode == "required" and key_name in self.required_keys

    async def delegation(self, key_name: str, headers: Mapping[str, str]) -> Delegation | None:
        """The user a call is made for, or None; raises 401 for a bad token."""
        if not self.enabled:
            return None
        token = headers.get(DELEGATION_HEADER)
        found: Delegation | None = None
        if token:
            if self.verifier is None:
                raise AuthError(500, "delegation tokens are on but no verifier is configured")
            found = await self.verifier.verify(token)
        elif key_name in self.binding_keys and headers.get("x-session-id"):
            found = self.bindings.get(headers["x-session-id"])
        return found
