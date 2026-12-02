"""onto-hub client (contract ontology-package/v1): package roles, whether a package still exists, object
definitions, revision versions.

Calls carry ``ONTOHUB_DATA_KEY`` as the service key. For a user, onto-hub needs a delegation token with
``aud=onto-hub``; the token onto-data received is ``aud=onto-data``, so it is exchanged first at Swarm
(``POST /trust/v1/token`` with the received token as the credential, contract swarm-trust/v1 §5: renew or
narrow only) for the ``onto:*`` part of its scopes, and the result is cached until shortly before it
expires. With trust off there is no token and the user goes as ``X-User-Id``.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any
from urllib.parse import quote

import httpx

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

ROLE_CACHE_S = 30.0
ROLE_RANK = {"asker": 1, "builder": 2, "owner": 3}
ADMIN_ROLE = "onto-admin"
OBJECT_PREFIX = "object:"
HUB_AUDIENCE = "onto-hub"
DEFAULT_HUB_SCOPE = "onto:read"
# an exchanged token is used while it has at least this long to live
TOKEN_MARGIN_S = 60.0
TOKEN_FALLBACK_TTL_S = 300.0


def _seg(value: str) -> str:
    return quote(str(value), safe="")


def _expiry(token: str, body: dict[str, Any]) -> float:
    """When an exchanged token expires.

    From the answer, else from the token's ``exp`` claim (read, not verified: onto-hub verifies it; this only
    decides how long to cache it).
    """
    for key in ("expires_at", "exp"):
        if isinstance(body.get(key), (int, float)):
            return float(body[key])
    if isinstance(body.get("expires_in"), (int, float)):
        return time.time() + float(body["expires_in"])
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return time.time() + TOKEN_FALLBACK_TTL_S


class Hub:
    def __init__(self, base_url: str, key: str, *, token_url: str = "", timeout_s: float = 15.0,
                 transport: httpx.AsyncBaseTransport | None = None,
                 swarm_transport: httpx.AsyncBaseTransport | None = None, clock=time.time) -> None:
        self.base_url = (base_url or "").strip()
        self.key = key
        self.token_url = token_url
        self.timeout_s = timeout_s
        self._transport = transport
        self._swarm_transport = swarm_transport
        self._clock = clock
        self._roles: dict[tuple[str, str, str], tuple[float, str | None, str]] = {}
        self._tokens: dict[str, tuple[float, str]] = {}
        self._token_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    async def hub_token(self, caller: Caller) -> str:
        """An ``aud=onto-hub`` token for the caller's delegation, exchanged at Swarm and cached."""
        delegation = caller.delegation
        if delegation is None or not delegation.token:
            raise ApiError("auth_required", "没有委托令牌")
        cache_key = delegation.token_id or delegation.token
        cached = self._tokens.get(cache_key)
        if cached is not None and cached[0] - self._clock() > TOKEN_MARGIN_S:
            return cached[1]
        async with self._token_lock:
            cached = self._tokens.get(cache_key)
            if cached is not None and cached[0] - self._clock() > TOKEN_MARGIN_S:
                return cached[1]
            token, expires_at = await self._exchange(caller)
            self._tokens = {k: v for k, v in self._tokens.items() if v[0] > self._clock()}
            self._tokens[cache_key] = (expires_at, token)
            return token

    async def _exchange(self, caller: Caller) -> tuple[str, float]:
        delegation = caller.delegation
        if not self.token_url:
            raise ApiError("unavailable",
                           "没有配置 Swarm 的令牌地址（ONTODATA_SWARM_TOKEN_URL），无法以用户身份调 onto-hub")
        scope = " ".join(sorted(s for s in delegation.scopes if s.startswith("onto:"))) or DEFAULT_HUB_SCOPE
        body: dict[str, Any] = {"audience": HUB_AUDIENCE, "scope": scope, "actor": delegation.actor}
        if delegation.session:
            body["session"] = delegation.session
        if delegation.trace:
            body["trace"] = delegation.trace
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s, trust_env=False,
                                         transport=self._swarm_transport) as client:
                resp = await client.post(self.token_url, json=body,
                                         headers={"Authorization": f"Bearer {delegation.token}"})
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", f"Swarm 令牌服务不可用：{type(exc).__name__}") from exc
        if resp.status_code in (401, 403):
            raise ApiError("auth_required", "Swarm 不肯为 onto-hub 换发委托令牌")
        if resp.status_code >= 400:
            raise ApiError("unavailable", f"Swarm 令牌服务返回 {resp.status_code}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise ApiError("unavailable", "Swarm 令牌服务返回的不是 JSON") from exc
        token = str((data or {}).get("token") or "") if isinstance(data, dict) else ""
        if not token:
            raise ApiError("unavailable", "Swarm 没有返回令牌")
        return token, _expiry(token, data)

    async def _headers(self, caller: Caller | None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        if caller is not None and caller.delegation is not None and caller.delegation.token:
            headers["X-Delegation-Token"] = await self.hub_token(caller)
        elif caller is not None and caller.user:
            headers["X-User-Id"] = caller.user
        return headers

    async def _send(self, method: str, path: str, caller: Caller | None, *, params: dict | None = None,
                    body: Any = None) -> httpx.Response:
        if not self.configured:
            raise ApiError("unavailable", "没有配置 onto-hub 地址（ONTODATA_HUB_URL）")
        headers = await self._headers(caller)
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout_s, trust_env=False,
                                         transport=self._transport) as client:
                return await client.request(method, path.lstrip("/"), params=params, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", f"onto-hub 不可用：{type(exc).__name__}") from exc

    async def _request(self, method: str, path: str, caller: Caller | None, *, params: dict | None = None,
                       body: Any = None) -> Any:
        resp = await self._send(method, path, caller, params=params, body=body)
        if resp.status_code == 404:
            raise ApiError("not_found", "onto-hub 里没有这个包或版本")
        if resp.status_code in (401, 403):
            raise ApiError("forbidden", "onto-hub 不允许这个调用")
        if resp.status_code == 409:
            raise ApiError("conflict", _error_message(resp) or "onto-hub 报告冲突")
        if resp.status_code >= 400:
            raise ApiError("unavailable", f"onto-hub 返回 {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise ApiError("unavailable", "onto-hub 返回的不是 JSON") from exc

    # ---- packages and roles ----
    async def package(self, package_id: str, caller: Caller | None) -> dict[str, Any]:
        data = await self._request("GET", f"v1/packages/{_seg(package_id)}", caller)
        return data if isinstance(data, dict) else {}

    async def role_of(self, caller: Caller, package_id: str) -> tuple[str | None, str]:
        """(role, package name). ``onto-admin`` counts as owner; a call without a user has no role."""
        if caller.has_role(ADMIN_ROLE):
            return "owner", ""
        if not caller.user:
            return None, ""
        token_id = caller.delegation.token_id if caller.delegation else ""
        key = (caller.user, token_id, package_id)
        cached = self._roles.get(key)
        if cached is not None and time.monotonic() - cached[0] < ROLE_CACHE_S:
            return cached[1], cached[2]
        pkg = await self.package(package_id, caller)
        access = pkg.get("access") if isinstance(pkg.get("access"), dict) else {}
        role = access.get("role") if access.get("role") in ROLE_RANK else None
        name = str(pkg.get("name") or "")
        self._roles[key] = (time.monotonic(), role, name)
        return role, name

    async def package_gone(self, package_id: str) -> bool:
        """Whether onto-hub no longer has the package; asked without a user, so onto-hub looks at every package.

        True only for onto-hub's own answer that it does not exist (404 with the contract's error body, code
        ``not_found``); False while it is there. Anything else — not configured, unreachable, refused, a 404 from
        something that is not onto-hub — raises ``unavailable``: what is not known to be gone stays.
        """
        resp = await self._send("GET", f"v1/packages/{_seg(package_id)}", None)
        if resp.status_code == 200:
            return False
        if resp.status_code == 404 and _error_code(resp) == "not_found":
            return True
        raise ApiError("unavailable", f"onto-hub 没有说清这个包还在不在（HTTP {resp.status_code}）")

    def forget_package(self, package_id: str) -> None:
        self._roles = {k: v for k, v in self._roles.items() if k[2] != package_id}

    async def version(self, package_id: str, version: str, caller: Caller | None) -> dict[str, Any]:
        data = await self._request("GET", f"v1/packages/{_seg(package_id)}/versions/{_seg(version)}", caller)
        return data if isinstance(data, dict) else {}

    # ---- objects ----
    async def object_keys(self, package_id: str, version: str, caller: Caller | None) -> list[dict[str, Any]]:
        path = f"v1/packages/{_seg(package_id)}/versions/{_seg(version)}/graph"
        data = await self._request("GET", path, caller, params={"mode": "all", "types": "object"})
        nodes = data.get("nodes") if isinstance(data, dict) else None
        out = []
        for node in nodes or []:
            if isinstance(node, dict) and node.get("type") == "object" and node.get("key"):
                out.append(node)
        edges = data.get("edges") if isinstance(data, dict) else None
        relations = [e for e in edges or [] if isinstance(e, dict) and e.get("kind") == "relation"]
        for node in out:
            node["_relations"] = [e for e in relations if e.get("source") == node.get("id")]
        return out

    async def entry(self, package_id: str, version: str, entry_id: str, caller: Caller | None) -> dict[str, Any]:
        path = f"v1/packages/{_seg(package_id)}/versions/{_seg(version)}/entries/{_seg(entry_id)}"
        data = await self._request("GET", path, caller)
        return data if isinstance(data, dict) else {}

    async def objects(self, package_id: str, version: str, caller: Caller | None,
                      only: list[str] | None = None) -> list[dict[str, Any]]:
        """Object definitions of a version.

        Each is ``{key, title, summary, aliases, attributes: [{key, name, type, unit}], relations: [{label,
        target}]}``; ``only`` limits them to these keys.
        """
        nodes = await self.object_keys(package_id, version, caller)
        if only:
            wanted = set(only)
            nodes = [n for n in nodes if n["key"] in wanted]
        keys_by_id = {n.get("id"): n["key"] for n in nodes}
        entries = await asyncio.gather(*(self.entry(package_id, version, str(n.get("id") or OBJECT_PREFIX + n["key"]),
                                                    caller) for n in nodes))
        return [_definition(node, entry, keys_by_id) for node, entry in zip(nodes, entries)]

    # ---- revisions ----
    async def register_revision(self, package_id: str, *, parent: str, origin: dict[str, Any],
                                mappings: dict[str, Any], caller: Caller) -> dict[str, Any]:
        body = {"kind": "revision", "parent": parent, "origin": origin, "mappings": mappings}
        data = await self._request("POST", f"v1/packages/{_seg(package_id)}/versions", caller, body=body)
        if not isinstance(data, dict) or not data.get("version"):
            raise ApiError("unavailable", "onto-hub 没有返回新版本号")
        return data


def _error(resp: httpx.Response) -> dict[str, Any]:
    """The contract's ``{"error": {...}}`` object of an answer, or empty."""
    try:
        body = resp.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _error_message(resp: httpx.Response) -> str:
    return str(_error(resp).get("message") or "")


def _error_code(resp: httpx.Response) -> str:
    return str(_error(resp).get("code") or "")


def _definition(node: dict[str, Any], entry: dict[str, Any], keys_by_id: dict[Any, str]) -> dict[str, Any]:
    attributes = []
    for attr in entry.get("attributes") or []:
        if isinstance(attr, dict) and attr.get("key"):
            attributes.append({"key": str(attr["key"]), "name": str(attr.get("name") or attr["key"]),
                               "type": str(attr.get("type") or ""), "unit": str(attr.get("unit") or "")})
    relations = []
    for rel in entry.get("relations") or []:
        if isinstance(rel, dict) and rel.get("target") and rel.get("direction", "out") == "out":
            target = str(rel["target"])
            relations.append({"label": str(rel.get("label") or ""),
                              "target": keys_by_id.get(target, target.removeprefix(OBJECT_PREFIX))})
    if not relations:
        for edge in node.get("_relations") or []:
            target = keys_by_id.get(edge.get("target"), str(edge.get("target") or "").removeprefix(OBJECT_PREFIX))
            relations.append({"label": str(edge.get("label") or ""), "target": target})
    return {"key": node["key"], "title": str(entry.get("title") or node.get("label") or node["key"]),
            "summary": str(entry.get("summary") or ""), "aliases": [str(a) for a in entry.get("aliases") or []],
            "attributes": attributes, "relations": relations}
