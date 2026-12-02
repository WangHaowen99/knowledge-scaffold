"""auth-server access tokens, checked the way the services behind auth-server check them.

RS256 against auth-server's JWKS (fetched lazily, again when an unknown key ID shows up, at most every 30
seconds), then issuer, audience, expiry (60 seconds of leeway, as onto-modeling allows) and ``typ=access``.
The token is not looked up at ``/userinfo``: a revoked token stays usable until it expires (15 minutes by
default).

A federated user's name is ``<prefix><tenant>.<sub>`` (auth-server's token exchange); ``kb_suite_user`` turns it
back into the kb-suite user for a known tenant. Hashed names (used when a part does not fit auth-server's rules)
cannot be turned back and get no access.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any, Mapping

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from onto_kit.errors import ApiError

logger = logging.getLogger(__name__)

LEEWAY_S = 60
JWKS_MIN_REFRESH_S = 30.0
MAX_SUB = 256


def _denied(message: str) -> ApiError:
    return ApiError("auth_required", message)


def _b64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as exc:
        raise _denied("登录令牌格式错误") from exc


def _number(value: str) -> int:
    return int.from_bytes(_b64(value), "big")


def parse_jwks(data: Mapping[str, Any]) -> dict[str, rsa.RSAPublicKey]:
    keys: dict[str, rsa.RSAPublicKey] = {}
    for jwk in data.get("keys") or []:
        if not isinstance(jwk, Mapping) or jwk.get("kty") != "RSA" or not jwk.get("kid"):
            continue
        try:
            keys[str(jwk["kid"])] = rsa.RSAPublicNumbers(_number(str(jwk.get("e") or "")),
                                                         _number(str(jwk.get("n") or ""))).public_key()
        except (ValueError, ApiError):
            logger.warning("skipping an unusable key in the auth-server JWKS")
    return keys


def _audiences(claims: Mapping[str, Any]) -> list[Any]:
    aud = claims.get("aud")
    return aud if isinstance(aud, list) else [aud]


def check_claims(claims: Mapping[str, Any], *, issuer: str, audience: str, now: float) -> str:
    """The subject of valid access-token claims."""
    if claims.get("iss") != issuer:
        raise _denied("登录令牌的签发方不对")
    if audience not in _audiences(claims):
        raise _denied("登录令牌不是发给这里的")
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or now > exp + LEEWAY_S:
        raise _denied("登录令牌已过期")
    if claims.get("typ") != "access":
        raise _denied("不是访问令牌")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not 0 < len(sub) <= MAX_SUB:
        raise _denied("登录令牌缺少用户")
    return sub


def decode(token: str, keys: Mapping[str, rsa.RSAPublicKey]) -> dict[str, Any]:
    """Header and signature (RS256 only); raises ``KeyError`` for an unknown key ID."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        raise _denied("登录令牌格式错误")
    try:
        header = json.loads(_b64(parts[0]))
        claims = json.loads(_b64(parts[1]))
    except ValueError as exc:
        raise _denied("登录令牌格式错误") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict) or header.get("alg") != "RS256":
        raise _denied("登录令牌格式错误")
    key = keys[str(header.get("kid") or "")]
    try:
        key.verify(_b64(parts[2]), f"{parts[0]}.{parts[1]}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise _denied("登录令牌签名不符") from exc
    return claims


class AuthServerVerifier:
    def __init__(self, jwks_url: str, issuer: str, audience: str, *, clock=time.time,
                 transport: httpx.AsyncBaseTransport | None = None,
                 keys: Mapping[str, rsa.RSAPublicKey] | None = None) -> None:
        self.jwks_url, self.issuer, self.audience = jwks_url, issuer, audience
        self._clock = clock
        self._transport = transport
        self._keys: dict[str, rsa.RSAPublicKey] = dict(keys or {})
        self._fetched_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.jwks_url and self.issuer and self.audience)

    async def _refresh(self) -> None:
        async with self._lock:
            if self._keys and time.monotonic() - self._fetched_at < JWKS_MIN_REFRESH_S:
                return
            try:
                async with httpx.AsyncClient(timeout=5, trust_env=False, transport=self._transport) as client:
                    resp = await client.get(self.jwks_url)
                    resp.raise_for_status()
                    self._keys = parse_jwks(resp.json())
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("cannot fetch the auth-server JWKS: %s", type(exc).__name__)
            self._fetched_at = time.monotonic()

    async def subject(self, token: str) -> str:
        if not self.configured:
            raise ApiError("unavailable", "没有配置 auth-server 的公钥地址、签发方和 audience")
        if not self._keys:
            await self._refresh()
        try:
            claims = decode(token, self._keys)
        except KeyError:
            await self._refresh()
            try:
                claims = decode(token, self._keys)
            except KeyError as exc:
                raise _denied("登录令牌的签名密钥未知") from exc
        return check_claims(claims, issuer=self.issuer, audience=self.audience, now=self._clock())


def kb_suite_user(username: str, *, prefix: str, tenant: str) -> str | None:
    """The kb-suite user of a federated auth-server user in ``tenant``, or None when the name is not one."""
    head = f"{prefix}{tenant}."
    if not prefix or not username.startswith(head):
        return None
    return username[len(head):] or None
