"""End-user token validation and AuthZEN decisions for opted-in knowledge backends."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict

import httpx
import jwt

from .auth import AuthError, Principal
from .config import Settings
from .request_context import operation, request_id, unauthenticated_recorded

logger = logging.getLogger(__name__)

RETRIEVE = "kb.retrieve"
META = "kb.meta"
VIEW = "kb.view"
EXPORT = "kb.export"
WRITE = "kb.write"
CONFIGURE = "kb.configure"
DELETE = "kb.delete"
CREATE = "kb.create"
WRITE_ACTIONS = frozenset({WRITE, CONFIGURE, DELETE})
END_USER_TOKEN_REQUIRED_CODE = "end_user_token_required"
END_USER_TOKEN_REQUIRED_MESSAGE = "访问这个知识后端需要用户令牌（X-End-User-Token）"
JWKS_TTL = 300
LIST_CACHE_SIZE = 1024
BATCH_LIMIT = 1000


class AuthzUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("权限服务不可用")


class AuthzNotFound(Exception):
    def __init__(self) -> None:
        super().__init__("资源不存在")


class EndUserTokenRequired(Exception):
    def __init__(self) -> None:
        super().__init__(END_USER_TOKEN_REQUIRED_MESSAGE)


class Authorization:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self._client = httpx.AsyncClient(transport=transport, trust_env=False, timeout=settings.authz_timeout)
        self._jwks: dict[str, jwt.PyJWK] = {}
        self._jwks_expires = 0.0
        self._jwks_lock = asyncio.Lock()
        self._lists: OrderedDict[tuple[str, str], tuple[float, frozenset[str]]] = OrderedDict()

    async def close(self) -> None:
        await self._client.aclose()

    async def _key(self, kid: str) -> jwt.PyJWK:
        async with self._jwks_lock:
            if kid not in self._jwks or self._jwks_expires <= time.monotonic():
                async with asyncio.timeout(self.settings.authz_timeout):
                    response = await self._client.get(self.settings.user_jwks_url)
                    response.raise_for_status()
                    keys = response.json()["keys"]
                    if not isinstance(keys, list):
                        raise ValueError("invalid JWKS")
                    parsed = {}
                    for key in keys:
                        is_rsa_sig = key.get("kty") == "RSA" and key.get("alg", "RS256") == "RS256"
                        if is_rsa_sig and key.get("use", "sig") == "sig" and isinstance(key.get("kid"), str):
                            if key["kid"] in parsed:
                                raise ValueError("duplicate JWKS kid")
                            parsed[key["kid"]] = jwt.PyJWK.from_dict(key, algorithm="RS256")
                    self._jwks = parsed
                    self._jwks_expires = time.monotonic() + JWKS_TTL
            return self._jwks[kid]

    async def user(self, header: str) -> str:
        scheme, _, token = header.partition(" ")
        token = token.strip()
        if not (
            scheme.lower() == "bearer"
            and token
            and self.settings.user_jwks_url
            and self.settings.user_issuer
            and self.settings.user_audience
        ):
            raise AuthError(401, "invalid end-user token")
        try:
            jose = jwt.get_unverified_header(token)
            kid = jose.get("kid")
            if jose.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                raise ValueError("invalid JWT header")
            claims = jwt.decode(
                token,
                (await self._key(kid)).key,
                algorithms=["RS256"],
                issuer=self.settings.user_issuer,
                audience=self.settings.user_audience,
                options={"require": ["iss", "aud", "exp", "typ", "sub"]},
            )
            subject = claims["sub"]
            if claims["typ"] != "access" or not isinstance(subject, str) or not subject.strip():
                raise ValueError("invalid access token claims")
            return subject
        except (
            jwt.PyJWTError,
            httpx.HTTPError,
            httpx.InvalidURL,
            TimeoutError,
            AttributeError,
            KeyError,
            ValueError,
            TypeError,
            OverflowError,
        ):
            raise AuthError(401, "invalid end-user token") from None

    def active(self, principal: Principal | None) -> bool:
        return bool(principal and principal.end_user and self.settings.authz_mode != "off")

    def missing_user(self, principal: Principal | None) -> bool:
        return bool(principal and not principal.end_user and self.settings.authz_mode != "off")

    @property
    def enforcing(self) -> bool:
        return self.settings.authz_mode == "enforce"

    async def record_unauthenticated(
        self, principal: Principal, action: str, *, resource_id: str | None = None
    ) -> None:
        if unauthenticated_recorded.get():
            return
        unauthenticated_recorded.set(True)
        key = self.settings.authz_key.get_secret_value()
        if not self.settings.authz_url or not key:
            logger.warning(
                "authz_unauthenticated_record_failed",
                extra={"client": principal.name, "action": action, "reason": "missing authorization configuration"},
            )
            return
        payload: dict = {"action": {"name": action}, "context": self._context(principal)}
        if resource_id:
            payload["resource"] = {"type": "kb", "id": resource_id}
        try:
            async with asyncio.timeout(self.settings.authz_timeout):
                response = await self._client.post(
                    f"{self.settings.authz_url.rstrip('/')}/access/v1/unauthenticated",
                    headers={"Authorization": f"Bearer {key}"},
                    json=payload,
                )
                response.raise_for_status()
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError) as exc:
            logger.warning(
                "authz_unauthenticated_record_failed",
                extra={"client": principal.name, "action": action, "error": str(exc)},
            )

    def _context(self, principal: Principal) -> dict:
        context = {
            "request_id": request_id.get(),
            "operation": operation.get(),
            "mode": self.settings.authz_mode,
            "client": principal.name,
        }
        delegation = principal.user
        if delegation is not None:
            # swarm-trust/v1: follow one question from Swarm to here, and name the program acting for the user
            context.update({"trace": delegation.trace[:128] or None, "participant": delegation.actor[:128] or None})
        return context

    async def _post(self, path: str, principal: Principal, action: str, **body) -> dict:
        key = self.settings.authz_key.get_secret_value()
        if not self.settings.authz_url or not key:
            raise ValueError("missing authorization configuration")
        async with asyncio.timeout(self.settings.authz_timeout):
            response = await self._client.post(
                f"{self.settings.authz_url.rstrip('/')}/access/v1/{path}",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "subject": {"type": "user", "id": principal.end_user},
                    "action": {"name": action},
                    "context": self._context(principal),
                    **body,
                },
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("invalid authorization response")
            return payload

    def _failed(self, user: str, action: str, operation: str) -> None:
        if self.enforcing:
            raise AuthzUnavailable() from None
        logger.warning("authz_shadow_unavailable", extra={"user": user, "action": action, "operation": operation})

    def removed(self, user: str, action: str, ids: set[str], phase: str, *, dropped: int = 0) -> None:
        if not self.enforcing and (ids or dropped):
            logger.info(
                "authz_shadow_filtered",
                extra={
                    "user": user,
                    "action": action,
                    "phase": phase,
                    "removed_kb_count": len(ids),
                    "removed_kb_ids": sorted(ids),
                    "removed_item_count": dropped,
                },
            )

    async def list_ids(self, principal: Principal, action: str) -> frozenset[str] | None:
        user = principal.end_user
        key = (user, action)
        now = time.monotonic()
        cached = self._lists.get(key)
        if cached is not None and cached[0] > now:
            self._lists.move_to_end(key)
            return cached[1]
        try:
            payload = await self._post("search/resource", principal, action, resource={"type": "kb"})
            results = payload.get("results")
            if not isinstance(results, list) or any(
                not isinstance(entry, dict)
                or entry.get("type") != "kb"
                or not isinstance(entry.get("id"), str)
                or not entry["id"]
                for entry in results
            ):
                raise ValueError("invalid resource results")
            ids = frozenset(entry["id"] for entry in results)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
            self._failed(user, action, "search/resource")
            return None
        ttl = self.settings.authz_list_cache_seconds
        if ttl:
            self._lists[key] = (time.monotonic() + ttl, ids)
            self._lists.move_to_end(key)
            if len(self._lists) > LIST_CACHE_SIZE:
                self._lists.popitem(last=False)
        return ids

    async def decisions(self, principal: Principal, action: str, ids: set[str]) -> set[str] | None:
        user = principal.end_user
        ordered = sorted(ids)
        allowed: set[str] = set()
        try:
            for offset in range(0, len(ordered), BATCH_LIMIT):
                batch = ordered[offset : offset + BATCH_LIMIT]
                entries = [{"resource": {"type": "kb", "id": kb_id}} for kb_id in batch]
                payload = await self._post("evaluations", principal, action, evaluations=entries)
                decisions = payload.get("evaluations")
                if not isinstance(decisions, list) or len(decisions) != len(batch):
                    raise ValueError("invalid batch decisions")
                for entry in decisions:
                    if not isinstance(entry, dict) or not isinstance(entry.get("decision"), bool):
                        raise ValueError("invalid batch decisions")
                allowed.update(kb_id for kb_id, entry in zip(batch, decisions) if entry["decision"])
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
            self._failed(user, action, "evaluations")
            return None
        return allowed
