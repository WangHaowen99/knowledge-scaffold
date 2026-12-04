"""Forwarding for the kb-onto plugin: the browser names a service and a path, this module calls it.

Three services sit behind the plugin (plan interfaces §2):

- ``hub``  onto-hub, contracts ontology-package/v1 and ontology-agent/v1;
- ``data`` onto-data, contract ontology-data/v1 (management part);
- ``kb``   kb-gateway, read-only, for the knowledge-base picker under the task composer.

The browser never holds a service key. A path must sit under one of the prefixes the service's
contract lists; anything else is refused before a request leaves this process. Each request carries
the service key (``Authorization: Bearer``) and, when Swarm's trust layer is on, a delegation token
for the signed-in user that names this plugin as the actor (``X-Delegation-Token``, contract
swarm-trust/v1). A token refusal ends the call: there is no fallback to the service key alone.

Streams (server-sent events) are read here and handed out event by event; ``extension.py`` puts them
on the plugin's WebSocket.

Environment:
    KBONTO_HUB_URL,  KBONTO_HUB_KEY    onto-hub, key with read, write, manage
    KBONTO_DATA_URL, KBONTO_DATA_KEY   onto-data, key with read, manage
    KBONTO_KBGW_URL, KBONTO_KBGW_KEY   kb-gateway, key with retrieve
"""

from __future__ import annotations

import base64
import importlib.util
import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import unquote

import httpx

logger = logging.getLogger(__name__)


def _load_sibling(name: str) -> Any:
    """A module next to this file; loaded by path because the host imports the plugin files on their own."""
    spec = importlib.util.spec_from_file_location(f"{__name__}_{name}", Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up there
    spec.loader.exec_module(module)
    return module


trust = _load_sibling("swarm_trust")

PLUGIN_ID = "kb-onto"
ACTOR = f"plugin:{PLUGIN_ID}"
ALL_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
MAX_PATH = 2048
MAX_QUERY_KEYS = 50
MAX_QUERY_VALUE = 2000
MAX_BODY = 2 * 1024 * 1024
MAX_RESPONSE = 8 * 1024 * 1024
MAX_ERROR_BODY = 64 * 1024
MAX_EVENT = 1024 * 1024
# response headers the pages use: optimistic locking, package digest, entry of a file
KEPT_HEADERS = ("etag", "x-package-digest", "x-entry-id", "content-type")
# a path is refused when it has a query, a fragment, percent-escapes, backslashes or control characters
_BAD_PATH_CHARS = re.compile(r"[?#%\\\x00-\x1f\x7f]")
_QUERY_KEY = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_IF_MATCH = re.compile(r"^[\x21-\x7e]{1,200}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")
_STATUS_CODES = {400: "bad_request", 401: "auth_required", 403: "forbidden", 404: "not_found", 409: "conflict",
                 413: "payload_too_large", 501: "unsupported"}


@dataclass(frozen=True)
class Service:
    name: str
    url_env: str
    key_env: str
    audience: str
    scope: str
    prefixes: tuple[str, ...]
    methods: frozenset[str]
    streams: tuple[re.Pattern[str], ...]


SERVICES: dict[str, Service] = {
    "hub": Service(
        name="hub", url_env="KBONTO_HUB_URL", key_env="KBONTO_HUB_KEY", audience="onto-hub",
        scope="onto:read onto:write onto:manage",
        prefixes=("/v1/packages", "/v1/sessions", "/v1/runs", "/v1/cards", "/v1/evidence", "/v1/agents",
                  "/v1/shared-settings", "/v1/evaluations", "/v1/events"),
        methods=ALL_METHODS,
        streams=(re.compile(r"/v1/runs/[^/]+/events"), re.compile(r"/v1/runs/[^/]+/cards/events"),
                 re.compile(r"/v1/events")),
    ),
    "data": Service(
        name="data", url_env="KBONTO_DATA_URL", key_env="KBONTO_DATA_KEY", audience="onto-data",
        scope="data:read data:manage",
        prefixes=("/v1/connector-types", "/v1/connectors", "/v1/packages", "/v1/jobs", "/v1/queries"),
        methods=ALL_METHODS,
        streams=(re.compile(r"/v1/jobs/[^/]+/events"),),
    ),
    "kb": Service(
        name="kb", url_env="KBONTO_KBGW_URL", key_env="KBONTO_KBGW_KEY", audience="kb-gateway", scope="kb:read",
        prefixes=("/v1/kbs",), methods=frozenset({"GET"}), streams=(),
    ),
}


class RpcError(Exception):
    """A call refused or failed on this side; ``status`` is the HTTP status the page sees."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _assert_session_owner(session_id: str, token: str) -> None:
    """A signed-in page may persist choices only for its own Swarm conversation."""
    if not token:
        return
    try:
        from jiuwenswarm.trust.runtime import session_owner_denial
    except ImportError:
        return  # An unpatched host delegates session ownership to the upstream store.
    user = str(trust.claims_of(token).get("sub") or "")
    reason = session_owner_denial(session_id, user)
    if reason:
        raise RpcError("forbidden", "不能修改其他用户的会话知识选择", 403)


def service_of(name: Any) -> Service:
    service = SERVICES.get(name) if isinstance(name, str) else None
    if service is None:
        raise RpcError("bad_request", "service 只能是 hub、data 或 kb")
    return service


def _under(path: str, prefix: str) -> bool:
    """Whether the path is the prefix or below it, segment by segment."""
    prefix_parts = prefix.split("/")
    return path.split("/")[:len(prefix_parts)] == prefix_parts


def check_path(service: Service, path: Any) -> str:
    """The path when it is well formed and under one of the service's prefixes."""
    if not isinstance(path, str) or not path.startswith("/") or len(path) > MAX_PATH:
        raise RpcError("bad_request", "path 应为以 / 开头的路径")
    if _BAD_PATH_CHARS.search(path):
        raise RpcError("bad_request", "path 不能带查询串、#、% 转义、反斜杠或控制字符")
    if any(segment in ("", ".", "..") for segment in path.split("/")[1:]):
        raise RpcError("bad_request", "path 不能有空段、. 或 ..")
    if not any(_under(path, prefix) for prefix in service.prefixes):
        raise RpcError("forbidden", f"{service.name} 不开放 {path}", 403)
    return path


def check_stream_path(service: Service, path: Any) -> str:
    checked = check_path(service, path)
    if not any(pattern.fullmatch(checked) for pattern in service.streams):
        raise RpcError("forbidden", f"{service.name} 的 {checked} 不是事件流", 403)
    return checked


def check_method(service: Service, method: Any) -> str:
    verb = method.upper() if isinstance(method, str) else ""
    if verb not in service.methods:
        raise RpcError("forbidden", f"{service.name} 不允许 {method}", 403)
    return verb


def _query_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        text = str(value)
        if len(text) <= MAX_QUERY_VALUE:
            return text
    raise RpcError("bad_request", "query 的值只能是不太长的字符串、数字或布尔值")


def _query_pairs(key: Any, value: Any) -> list[tuple[str, str]]:
    if not isinstance(key, str) or not _QUERY_KEY.match(key):
        raise RpcError("bad_request", "query 的键不合法")
    values = value if isinstance(value, list) else [value]
    pairs: list[tuple[str, str]] = []
    for item in values:
        if item is not None:
            pairs.append((key, _query_value(item)))
    return pairs


def check_query(query: Any) -> list[tuple[str, str]]:
    if query is None:
        return []
    if not isinstance(query, dict) or len(query) > MAX_QUERY_KEYS:
        raise RpcError("bad_request", "query 应为对象")
    pairs: list[tuple[str, str]] = []
    for key, value in query.items():
        pairs.extend(_query_pairs(key, value))
    return pairs


def check_body(body: Any) -> bytes | None:
    if body is None:
        return None
    try:
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RpcError("bad_request", "body 不是 JSON") from exc
    if len(data) > MAX_BODY:
        raise RpcError("payload_too_large", "body 太大", 413)
    return data


def check_if_match(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not _IF_MATCH.match(value):
        raise RpcError("bad_request", "if_match 不合法")
    return value


def error_of(status: int, body: Any) -> tuple[str, str]:
    """The ``(code, message)`` of an upstream error answer (``{"error": {"code", "message"}}`` when it has one)."""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        code, message = error.get("code"), error.get("message")
    else:
        code, message = None, error if isinstance(error, str) else None
    fallback = _STATUS_CODES.get(status, "unavailable" if status >= 500 else "bad_request")
    return str(code or fallback), str(message or f"上游返回 {status}")


async def read_capped(resp: httpx.Response, cap: int) -> bytes:
    declared = resp.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cap:
        raise RpcError("payload_too_large", "上游返回的内容太大", 413)
    buf = bytearray()
    async for chunk in resp.aiter_bytes():
        buf += chunk
        if len(buf) > cap:
            raise RpcError("payload_too_large", "上游返回的内容太大", 413)
    return bytes(buf)


def kept_headers(headers: httpx.Headers) -> dict[str, str]:
    """The headers the pages use; the entry ID comes percent-encoded (it can carry Chinese) and goes out plain."""
    kept: dict[str, str] = {}
    for raw_name, raw_value in headers.raw:
        name = raw_name.decode("latin-1").lower()
        if name in KEPT_HEADERS and name not in kept:
            value = raw_value.decode("utf-8", errors="replace")
            kept[name] = unquote(value) if name == "x-entry-id" else value
    return kept


def decode_body(content_type: str, data: bytes) -> Any:
    """JSON as a value, text as a string, anything else as ``{"base64", "content_type"}``."""
    if not data:
        return None
    if "json" in content_type:
        try:
            return json.loads(data)
        except ValueError:
            return data.decode("utf-8", errors="replace")
    if content_type.startswith("text/") or not content_type:
        return data.decode("utf-8", errors="replace")
    return {"base64": base64.b64encode(data).decode("ascii"), "content_type": content_type}


def _strings(values: Any) -> list[str]:
    return [str(value) for value in values] if isinstance(values, list) else []


def _without(pairs: list[tuple[str, str]], key: str) -> list[tuple[str, str]]:
    kept: list[tuple[str, str]] = []
    for pair in pairs:
        if pair[0] != key:
            kept.append(pair)
    return kept


def _parse_data(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


class SseReader:
    """Server-sent events line by line (``id``, ``event``, ``data``; comments are heartbeats)."""

    def __init__(self) -> None:
        self._id: str | None = None
        self._event = ""
        self._data: list[str] = []
        self._size = 0

    def line(self, line: str) -> dict[str, Any] | None:
        """Feed one line; an event comes back when the line ends it."""
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            return None
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "data":
            self._size += len(value)
            if self._size > MAX_EVENT:
                raise RpcError("payload_too_large", "事件太大", 413)
            self._data.append(value)
        elif field == "event":
            self._event = value
        elif field == "id":
            self._id = value
        return None

    def _dispatch(self) -> dict[str, Any] | None:
        if not self._data and not self._event:
            return None
        seq = int(self._id) if self._id and self._id.isdigit() else None
        event = {"seq": seq, "event": self._event or "message", "data": _parse_data("\n".join(self._data))}
        self._id, self._event, self._data, self._size = None, "", [], 0
        return event


class Forwarder:
    """HTTP clients for the three services, with keys and delegation tokens."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 trust_transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport  # test seam
        self._clients: dict[str, httpx.AsyncClient] = {}
        self._delegations: dict[str, Any] = {}
        for name, service in SERVICES.items():
            self._delegations[name] = trust.DelegationSource(ACTOR, service.scope, service.audience,
                                                             transport=trust_transport)

    async def aclose(self) -> None:
        clients, self._clients = self._clients, {}
        for client in clients.values():
            await client.aclose()

    def client(self, service: Service) -> httpx.AsyncClient:
        client = self._clients.get(service.name)
        if client is None:
            base = os.getenv(service.url_env, "").strip().rstrip("/")
            if not base:
                raise RpcError("unavailable", f"{service.url_env} 未配置", 503)
            key = os.getenv(service.key_env, "").strip()
            if service.name == "kb" and not key:
                # Partial deployments omit onto keys; the existing retrieval-only key serves the same API.
                key = os.getenv("KBS_MCP_KEY", "").strip()
            if not key:
                raise RpcError("unavailable", f"{service.key_env} 未配置", 503)
            client = httpx.AsyncClient(
                base_url=base,
                headers={"Authorization": f"Bearer {key}"},
                timeout=httpx.Timeout(60.0, connect=10.0),
                trust_env=False,
                transport=self._transport,
            )
            self._clients[service.name] = client
        return client

    async def token(self, service: Service, principal: str) -> str:
        """The user's delegation token for the service, "" without Swarm trust; a refusal ends the call."""
        try:
            return await self._delegations[service.name].token(principal)
        except trust.TrustRefused as exc:
            raise RpcError("trust_refused", str(exc), 403) from exc

    async def _headers(self, service: Service, principal: str, if_match: str | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        token = await self.token(service, principal)
        if token:
            headers[trust.DELEGATION_HEADER] = token
        if if_match:
            headers["If-Match"] = if_match
        return headers

    async def request(self, principal: str, params: dict[str, Any]) -> dict[str, Any]:
        """``plugin.kb_onto.request``: the upstream answer as ``{status, body, headers}``, errors included."""
        service = service_of(params.get("service"))
        method = check_method(service, params.get("method", "GET"))
        path = check_path(service, params.get("path"))
        query = check_query(params.get("query"))
        content = check_body(params.get("body"))
        headers = await self._headers(service, principal, check_if_match(params.get("if_match")))
        if content is not None:
            headers["Content-Type"] = "application/json"
        client = self.client(service)
        try:
            async with client.stream(method, path, params=query, content=content, headers=headers) as resp:
                data = await read_capped(resp, MAX_RESPONSE)
                content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                return {"status": resp.status_code, "body": decode_body(content_type, data),
                        "headers": kept_headers(resp.headers)}
        except httpx.TimeoutException as exc:
            raise RpcError("unavailable", f"{service.name} 没有及时应答", 503) from exc
        except httpx.HTTPError as exc:
            logger.info("[kb-onto] %s unreachable: %s", service.name, type(exc).__name__)
            raise RpcError("unavailable", f"{service.name} 暂时连不上", 503) from exc

    async def knowledge_context(self, principal: str, params: dict[str, Any]) -> dict[str, Any]:
        """The caller's session knowledge selection; no ontology service is needed.

        The endpoint and methods are fixed here. General kb forwarding remains
        read-only and cannot write arbitrary gateway routes.
        """
        session_id = params.get("session_id")
        if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
            raise RpcError("bad_request", "session_id 不合法")
        method = params.get("method", "GET")
        if method not in ("GET", "PUT"):
            raise RpcError("bad_request", "会话知识选择只允许 GET 或 PUT")
        body = params.get("body")
        if method == "PUT" and (not isinstance(body, dict) or set(body) != {"kbs"}):
            raise RpcError("bad_request", "会话知识选择只接受 kbs")
        service = SERVICES["kb"]
        try:
            token = await self._delegations["kb"].token(principal, session=session_id)
        except trust.TrustRefused as exc:
            raise RpcError("trust_refused", str(exc), 403) from exc
        _assert_session_owner(session_id, token)
        headers = {trust.DELEGATION_HEADER: token} if token else {}
        content = check_body(body) if method == "PUT" else None
        if content is not None:
            headers["Content-Type"] = "application/json"
        path = f"/v1/sessions/{session_id}/knowledge-context"
        try:
            async with self.client(service).stream(method, path, content=content, headers=headers) as response:
                data = await read_capped(response, MAX_RESPONSE)
                reply = {"status": response.status_code,
                         "body": decode_body(response.headers.get("content-type", "").split(";")[0].strip().lower(), data),
                         "headers": kept_headers(response.headers)}
        except httpx.HTTPError as exc:
            raise RpcError("unavailable", "知识库会话设置暂时连不上", 503) from exc
        if method == "GET" and reply["status"] == 404:
            return await self._legacy_knowledge_context(principal, session_id, reply)
        return reply

    async def _legacy_knowledge_context(self, principal: str, session_id: str, missing: dict) -> dict:
        """Read an older native-agent choice without moving ontology agents' state."""
        if not os.getenv("KBONTO_HUB_URL") or not os.getenv("KBONTO_HUB_KEY"):
            return missing
        legacy = await self.request(principal, {"service": "hub", "method": "GET",
                                                "path": f"/v1/sessions/{session_id}/context"})
        if legacy["status"] != 200 or not isinstance(legacy["body"], dict):
            return missing if legacy["status"] == 404 else legacy
        context = legacy["body"]
        if context.get("agent") not in (None, ""):
            return missing
        catalog = await self.request(principal, {"service": "kb", "method": "GET", "path": "/v1/kbs"})
        if catalog["status"] != 200 or not isinstance(catalog["body"], dict):
            return catalog
        allowed = {item.get("id") for item in (catalog["body"].get("items") or []) if isinstance(item, dict)}
        kbs = [item for item in (context.get("kbs") or [])
               if isinstance(item, dict) and item.get("kb_id") in allowed]
        return {"status": 200, "body": {"agent": None, "kbs": kbs, "package": None,
                                         "connectors": [], "locked": False}, "headers": {}}

    async def whoami(self, principal: str) -> dict[str, Any]:
        """``plugin.kb_onto.whoami``: who onto-hub will see; ``local`` without Swarm trust."""
        token = await self.token(SERVICES["hub"], principal)
        if not token:
            return {"user": "local", "name": "", "roles": []}
        claims = trust.claims_of(token)
        roles = claims.get("roles")
        return {"user": str(claims.get("sub") or ""), "name": str(claims.get("name") or ""),
                "roles": _strings(roles)}

    async def events(self, principal: str, service: Service, path: str, *, after: int | None = None,
                     query: list[tuple[str, str]] | None = None) -> AsyncIterator[dict[str, Any]]:
        """Events of an SSE path, ``{seq, event, data}`` each; ends when the service ends the stream."""
        headers = await self._headers(service, principal)
        headers["Accept"] = "text/event-stream"
        pairs = list(query or [])
        if after is not None:
            pairs = _without(pairs, "after")
            pairs.append(("after", str(after)))
        timeout = httpx.Timeout(10.0, read=60.0)
        reader = SseReader()
        try:
            async with self.client(service).stream("GET", path, params=pairs, headers=headers,
                                                   timeout=timeout) as resp:
                if resp.status_code >= 400:
                    data = await read_capped(resp, MAX_ERROR_BODY)
                    code, message = error_of(resp.status_code, decode_body("application/json", data))
                    raise RpcError(code, message, resp.status_code)
                async for line in resp.aiter_lines():
                    event = reader.line(line)
                    if event is not None:
                        yield event
                tail = reader.line("")
                if tail is not None:
                    yield tail
        except httpx.TimeoutException as exc:
            raise RpcError("unavailable", f"{service.name} 的事件流超时", 503) from exc
        except httpx.HTTPError as exc:
            raise RpcError("unavailable", f"{service.name} 的事件流断开", 503) from exc
