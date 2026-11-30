"""Swarm delegation tokens (contract ``swarm-trust/v1``): verify them and renew them.

A delegation token says *for whom* a call is made: Swarm signs it with Ed25519 for one user, one acting
participant, one audience and a few scopes, valid for minutes. Services verify it against Swarm's JWKS
and never trust a plain header for the user. Adapted from kb-gateway ``trust.py`` (same checks), with
the scopes left to each service.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Mapping

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .errors import ApiError

logger = logging.getLogger(__name__)

DELEGATION_HEADER = "x-delegation-token"
DELEGATION_TYP = "deleg+jwt"
LEEWAY_S = 30
JWKS_MIN_REFRESH_S = 30.0
# renew a token this long before it expires
RENEW_MARGIN_S = 120


def _unauthorized(message: str) -> ApiError:
    return ApiError("auth_required", message)


@dataclass(frozen=True)
class Delegation:
    """The verified claims of one delegation token, plus the raw token (to pass on or renew)."""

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
    grant_until: float = 0.0
    token_id: str = ""
    token: str = ""

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def brief(self) -> dict[str, Any]:
        return {"user": self.user, "tenant": self.tenant, "actor": self.actor, "trace": self.trace}

    @classmethod
    def from_claims(cls, claims: Mapping[str, Any], token: str = "") -> "Delegation":
        def names(key: str) -> tuple[str, ...]:
            value = claims.get(key) or []
            return tuple(str(v) for v in value) if isinstance(value, list) else ()

        act = claims.get("act") if isinstance(claims.get("act"), Mapping) else {}
        user, tenant = str(claims.get("sub") or ""), str(claims.get("tenant") or "")
        if not user or not tenant:
            raise _unauthorized("委托令牌缺少用户或租户")
        exp = float(claims.get("exp") or 0)
        return cls(
            user=user, tenant=tenant, actor=str(act.get("sub") or ""), name=str(claims.get("name") or ""),
            groups=names("groups"), roles=names("roles"), scopes=frozenset(str(claims.get("scope") or "").split()),
            session=str(claims.get("sid") or ""), trace=str(claims.get("trace") or ""), expires_at=exp,
            grant_until=float(claims.get("gnt") or exp), token_id=str(claims.get("jti") or ""), token=token,
        )


def _b64url_decode(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as exc:
        raise _unauthorized("委托令牌格式错误") from exc


def key_id(key: Ed25519PublicKey) -> str:
    raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    x = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": x}, separators=(",", ":"), sort_keys=True)
    return base64.urlsafe_b64encode(hashlib.sha256(canonical.encode()).digest()).rstrip(b"=").decode()


def parse_jwks(data: Mapping[str, Any]) -> dict[str, Ed25519PublicKey]:
    keys: dict[str, Ed25519PublicKey] = {}
    for jwk in data.get("keys") or []:
        if isinstance(jwk, Mapping) and jwk.get("kty") == "OKP" and jwk.get("crv") == "Ed25519":
            key = Ed25519PublicKey.from_public_bytes(_b64url_decode(str(jwk.get("x") or "")))
            keys[str(jwk.get("kid") or key_id(key))] = key
    return keys


def decode(token: str, keys: Mapping[str, Ed25519PublicKey], *, issuer: str, audience: str,
           now: float | None = None) -> dict[str, Any]:
    """Signature, type, issuer, audience and time; only EdDSA is accepted."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise _unauthorized("委托令牌格式错误")
    try:
        header = json.loads(_b64url_decode(parts[0]))
        claims = json.loads(_b64url_decode(parts[1]))
    except ValueError as exc:
        raise _unauthorized("委托令牌格式错误") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise _unauthorized("委托令牌格式错误")
    if header.get("alg") != "EdDSA" or header.get("typ") != DELEGATION_TYP:
        raise _unauthorized("不是委托令牌")
    key = keys.get(str(header.get("kid") or ""))
    if key is None:
        raise KeyError(header.get("kid"))
    try:
        key.verify(_b64url_decode(parts[2]), f"{parts[0]}.{parts[1]}".encode("ascii"))
    except InvalidSignature as exc:
        raise _unauthorized("委托令牌签名不符") from exc
    now = time.time() if now is None else now
    if claims.get("iss") != issuer:
        raise _unauthorized("委托令牌的签发方不对")
    aud = claims.get("aud")
    if audience not in (aud if isinstance(aud, list) else [aud]):
        raise _unauthorized("委托令牌不是发给本服务的")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or now > exp + LEEWAY_S:
        raise _unauthorized("委托令牌已过期")
    return claims


class Verifier:
    """Verifies tokens against the issuer's JWKS, fetched lazily and again when an unknown key id shows up."""

    def __init__(self, jwks_url: str, issuer: str, audience: str, *,
                 keys: Mapping[str, Ed25519PublicKey] | None = None, clock=time.time) -> None:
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

    async def verify(self, token: str) -> Delegation:
        if not self._keys:
            await self._refresh()
        try:
            claims = decode(token, self._keys, issuer=self.issuer, audience=self.audience, now=self._clock())
        except KeyError:
            await self._refresh()
            try:
                claims = decode(token, self._keys, issuer=self.issuer, audience=self.audience, now=self._clock())
            except KeyError as exc:
                raise _unauthorized("委托令牌的签名密钥未知") from exc
        return Delegation.from_claims(claims, token)


class Renewer:
    """Keeps a delegation usable for a long task: renews it at Swarm before it expires, up to its ``gnt``.

    ``POST /trust/v1/token`` with the token itself as the credential only renews or narrows
    (contract swarm-trust/v1 §5). The token endpoint is reachable inside the deployment network only.
    """

    def __init__(self, token_url: str, *, clock=time.time, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.token_url = token_url
        self._clock = clock
        self._transport = transport

    def needs_renewal(self, delegation: Delegation) -> bool:
        return delegation.expires_at - self._clock() < RENEW_MARGIN_S

    async def renew(self, delegation: Delegation, verifier: Verifier) -> Delegation:
        if not self.needs_renewal(delegation):
            return delegation
        if self._clock() >= delegation.grant_until:
            raise _unauthorized("委托已到续期上限，请重新发起")
        body = {"audience": verifier.audience, "scope": " ".join(sorted(delegation.scopes)),
                "actor": delegation.actor}
        if delegation.session:
            body["session"] = delegation.session
        if delegation.trace:
            body["trace"] = delegation.trace
        async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
            resp = await client.post(self.token_url, json=body,
                                     headers={"Authorization": f"Bearer {delegation.token}"})
        if resp.status_code >= 400:
            raise _unauthorized("委托令牌续期失败")
        token = str((resp.json() or {}).get("token") or "")
        return await verifier.verify(token)
