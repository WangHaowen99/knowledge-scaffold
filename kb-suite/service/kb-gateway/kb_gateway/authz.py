"""End-user token validation and AuthZEN decisions for opted-in knowledge backends."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass

import httpx
import jwt

from .auth import AuthError, Principal
from .config import Settings
from .enterprise import EnterpriseStore
from .request_context import operation, request_id, unauthenticated_recorded

logger = logging.getLogger(__name__)

RETRIEVE = "kb.retrieve"
META = "kb.meta"
VIEW = "kb.view"
EXPORT = "kb.export"
WRITE = "kb.write"
UPLOAD = "kb.upload"
UPDATE = "kb.update"
REMOVE_DOCUMENT = "kb.remove_document"
CONFIGURE = "kb.configure"
DELETE = "kb.delete"
CREATE = "kb.create"
DOCUMENT_MUTATIONS = {UPDATE: "update", REMOVE_DOCUMENT: "delete"}
WRITE_ACTIONS = frozenset({WRITE, CONFIGURE, DELETE, UPLOAD, *DOCUMENT_MUTATIONS})
END_USER_TOKEN_REQUIRED_CODE = "end_user_token_required"
END_USER_TOKEN_REQUIRED_MESSAGE = "访问这个知识后端需要用户令牌（X-End-User-Token）"
JWKS_TTL = 300
LIST_CACHE_SIZE = 1024
BATCH_LIMIT = 1000
DOCUMENT_BATCH = 200
ENTERPRISE_ID = re.compile(r"[A-Za-z0-9_./:@%~+-]{1,220}")


@dataclass(frozen=True)
class DocumentAccess:
    restricted: bool
    read: set[str]
    download: set[str]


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
        self.store: EnterpriseStore | None = None
        self.prefixes: dict[str, str] = {}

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
        return bool(
            principal and principal.end_user and (self.settings.enterprise or self.settings.authz_mode != "off")
        )

    def missing_user(self, principal: Principal | None) -> bool:
        return bool(principal and not principal.end_user and self.settings.authz_mode != "off")

    @property
    def enforcing(self) -> bool:
        # Enterprise always applies the effective policy, including local owner-only in off/shadow.
        return self.settings.enterprise or self.settings.authz_mode == "enforce"

    @staticmethod
    def identity(principal: Principal) -> dict[str, str]:
        user = principal.user
        # User.groups uses this sentinel when there is no organization. Never provision it.
        if user and user.tenant == "__none__":
            raise AuthError(401, "enterprise delegation has no organization")
        if not user or not user.tenant or not user.user:
            raise AuthError(401, "missing enterprise delegation")
        if (user.user != principal.end_user or not ENTERPRISE_ID.fullmatch(user.tenant)
                or not ENTERPRISE_ID.fullmatch(user.user)):
            raise AuthError(401, "missing enterprise delegation")
        return {"user_id": user.user, "group_id": user.tenant, "tenant_id": user.tenant}

    async def manual_request(self, action: str, **fields) -> dict:
        if (not self.settings.manual_enabled or self.settings.authz_mode != "enforce"
                or action not in {"inventory", "publish"}):
            raise AuthzUnavailable()
        response = await self._service_post(f"manual/{action}", fields, timeout=120)
        return response.json()

    async def enterprise_post(self, path: str, principal: Principal, **fields) -> httpx.Response:
        return await self._service_post(path, {**fields, **self.identity(principal)}, self.settings.authz_timeout)

    async def _service_post(self, path: str, fields: dict, timeout: float) -> httpx.Response:
        key = self.settings.authz_key.get_secret_value()
        if not self.settings.enterprise or not self.settings.authz_url or not key:
            raise AuthzUnavailable()
        try:
            async with asyncio.timeout(timeout):
                response = await self._client.post(
                    f"{self.settings.authz_url.rstrip('/')}/enterprise/v1/{path}",
                    headers={"Authorization": f"Bearer {key}"},
                    json=fields, timeout=timeout,
                )
            if path in {"shares/query", "shares/change", "kbs/rename"} and response.status_code in (403, 409, 422):
                # Only expose the authorization service's business reason, never raw validation inputs.
                data = response.json() if response.content else None
                detail = data.get("detail") if isinstance(data, dict) else None
                reason = detail if isinstance(detail, str) and detail else "操作未通过授权服务校验"
                raise AuthError(response.status_code, reason)
            if response.status_code in (401, 403, 404, 409):
                raise AuthError(response.status_code, "enterprise operation denied")
            if not response.is_success or (path == "session" and response.status_code != 200):
                raise AuthzUnavailable()
            return response
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
            raise AuthzUnavailable() from None

    async def _enterprise_json(self, path: str, principal: Principal, **fields) -> dict:
        response = await self.enterprise_post(path, principal, **fields)
        try:
            data = response.json()
        except ValueError:
            raise AuthzUnavailable() from None
        if response.status_code != 200 or not isinstance(data, dict):
            raise AuthzUnavailable()
        return data

    async def spaces(self, principal: Principal, *, backend_id: str | None = None) -> list[dict[str, str]]:
        query = {"backend_id": backend_id} if backend_id is not None else {}
        items = (await self._enterprise_json("spaces", principal, **query)).get("items")
        if not isinstance(items, list):
            raise AuthzUnavailable()
        spaces = {}
        for item in items:
            if not isinstance(item, dict):
                raise AuthzUnavailable()
            space_id, name = item.get("space_id"), item.get("name")
            if not isinstance(space_id, str) or not ENTERPRISE_ID.fullmatch(space_id) or space_id in spaces:
                raise AuthzUnavailable()
            if not isinstance(name, str) or not name.strip():
                raise AuthzUnavailable()
            space = {"space_id": space_id, "name": name}
            if "backend_id" in item:
                provider = item["backend_id"]
                mismatch = backend_id is not None and provider != backend_id
                if not isinstance(provider, str) or not provider or mismatch:
                    raise AuthzUnavailable()
                space["backend_id"] = provider
            spaces[space_id] = space
        return list(spaces.values())

    async def shares(self, principal: Principal, kb_id: str, change: dict | None = None) -> dict:
        if change is None:
            return await self._enterprise_json("shares/query", principal, kb_id=kb_id)
        return await self._enterprise_json("shares/change", principal, kb_id=kb_id, **change)

    async def mutable_documents(self, principal: Principal, kb_id: str, doc_ids: list[str], action: str) -> set[str]:
        """Check document inheritance after a non-owner receives a managed library action."""
        allowed = set()
        for start in range(0, len(doc_ids), DOCUMENT_BATCH):
            batch = doc_ids[start:start + DOCUMENT_BATCH]
            data = await self._enterprise_json("documents/mutable", principal, kb_id=kb_id,
                                               doc_ids=batch, action=DOCUMENT_MUTATIONS[action])
            ids = data.get("allowed")
            if not isinstance(ids, list) or any(not isinstance(d, str) or d not in batch for d in ids):
                raise AuthzUnavailable()
            allowed.update(ids)
        return allowed

    async def sync_documents(self, principal: Principal, kb_id: str, items: list[dict],
                             *, remove_ids: list[str] | None = None) -> None:
        """Register or remove metadata for one managed library at a time."""
        removed = remove_ids or []
        for start in range(0, max(len(items), len(removed)), DOCUMENT_BATCH):
            end = start + DOCUMENT_BATCH
            await self.enterprise_post("documents/sync", principal, kb_id=kb_id,
                                       items=items[start:end], remove_ids=removed[start:end])

    async def _document_batch(self, principal: Principal, kb_id: str, batch: list[str]) -> DocumentAccess:
        data = await self._enterprise_json("documents/check", principal, kb_id=kb_id, doc_ids=batch)
        if not isinstance(data.get("restricted"), bool):
            raise AuthzUnavailable()
        requested = set(batch)
        for field in ("read", "download"):
            ids = data.get(field)
            if not isinstance(ids, list) or any(not isinstance(d, str) or d not in requested for d in ids):
                raise AuthzUnavailable()
        read, download = set(data["read"]), set(data["download"])
        if not download <= read:
            raise AuthzUnavailable()
        return DocumentAccess(data["restricted"], read, download)

    async def documents(self, principal: Principal, kb_id: str, doc_ids: list[str]) -> DocumentAccess:
        """Only for verified managed resources. An empty batch checks access to KB-wide data."""
        local = self._local(principal)
        if local is not None:
            if kb_id not in local:
                raise AuthzNotFound()
            owner = DocumentAccess(False, set(doc_ids), set(doc_ids))
            if self.settings.authz_mode == "off":
                return owner
        ids = list(dict.fromkeys(doc_ids))
        restricted, read, download = False, set(), set()
        try:
            for start in range(0, len(ids) or 1, DOCUMENT_BATCH):
                result = await self._document_batch(principal, kb_id, ids[start:start + DOCUMENT_BATCH])
                restricted |= result.restricted
                read.update(result.read)
                download.update(result.download)
        except (AuthError, AuthzUnavailable):
            if local is None:
                raise
            logger.warning("authz_shadow_unavailable", extra={"operation": "documents/check"})
            return owner
        if local is not None:
            self._compare(owner.read, read, VIEW)
            self._compare(owner.download, download, EXPORT)
            return owner
        return DocumentAccess(restricted, read, download)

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
        if self.settings.enterprise:
            identity = self.identity(principal)
            context.update(group_id=identity["group_id"], tenant_id=identity["tenant_id"])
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
        if self.settings.authz_mode == "enforce":
            raise AuthzUnavailable() from None
        logger.warning("authz_shadow_unavailable", extra={"user": user, "action": action, "operation": operation})

    def removed(self, user: str, action: str, ids: set[str], phase: str, *, dropped: int = 0) -> None:
        if self.settings.authz_mode == "shadow" and (ids or dropped):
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

    def owns_id(self, kb_id: str) -> bool:
        if not ENTERPRISE_ID.fullmatch(kb_id) or any(c in kb_id for c in "/%"):
            return False
        return any(kb_id.startswith(prefix) and len(kb_id) > len(prefix) for prefix in self.prefixes.values())

    def _local(self, principal: Principal) -> set[str] | None:
        if not self.settings.enterprise or self.settings.authz_mode == "enforce":
            return None
        self.identity(principal)
        if self.store is None:
            raise AuthzUnavailable()
        return self.store.private_ids(principal.user, self.prefixes)

    def _compare(self, local: set[str], remote: set[str] | frozenset[str] | None, action: str) -> None:
        if remote is not None and local != remote:
            logger.info("authz_shadow_difference", extra={"action": action, "local_only": len(local - remote),
                                                        "remote_only": len(remote - local)})

    async def list_ids(self, principal: Principal, action: str) -> frozenset[str] | None:
        local = self._local(principal)
        if local is not None and self.settings.authz_mode == "off":
            return frozenset(local)
        result = await self._remote_list(principal, action)
        if self.settings.enterprise and result is not None:
            result = frozenset(kb for kb in result if self.owns_id(kb))
        if local is not None:
            self._compare(local, result, action)
            return frozenset(local)
        return result

    async def _remote_list(self, principal: Principal, action: str) -> frozenset[str] | None:
        user = principal.end_user
        key = (user, action)
        now = time.monotonic()
        cached = None if self.settings.enterprise else self._lists.get(key)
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
        if ttl and not self.settings.enterprise:
            self._lists[key] = (time.monotonic() + ttl, ids)
            self._lists.move_to_end(key)
            if len(self._lists) > LIST_CACHE_SIZE:
                self._lists.popitem(last=False)
        return ids

    async def decisions(
        self, principal: Principal, action: str, ids: set[str], *, single: bool = False
    ) -> set[str] | None:
        local = self._local(principal)
        if local is not None and self.settings.authz_mode == "off":
            return local & ids
        result = await self._remote_decisions(principal, action, ids, single=single and self.settings.enterprise)
        if local is not None:
            self._compare(local & ids, result, action)
            return local & ids
        return result

    async def _remote_decisions(
        self, principal: Principal, action: str, ids: set[str], *, single: bool
    ) -> set[str] | None:
        user = principal.end_user
        ordered = sorted(ids)
        allowed: set[str] = set()
        try:
            if single and len(ordered) == 1:
                result = await self._post("evaluation", principal, action, resource={"type": "kb", "id": ordered[0]})
                if not isinstance(result.get("decision"), bool):
                    raise ValueError("invalid decision")
                return ids if result["decision"] else set()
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
