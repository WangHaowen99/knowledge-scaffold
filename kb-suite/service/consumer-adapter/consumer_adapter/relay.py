"""The data gateway relay (``CONSUMER_ADAPTER_GATEWAY_MODE=relay``, the default).

Why it exists: the consumer's ``api_gateway`` provider makes up a ``request_id`` for every query it sends
to the gateway, but none of its public events carries that id (``api_gateway_search.py`` only emits the
planned resource and operation). onto-hub needs it to read the SQL and rows from onto-data's query log.

So each engine workspace's data source points at ``<relay>/relay/<binding>/`` with a secret only that
workspace knows. The relay checks the secret and the profile, records ``request_id``, resource and
operation, and forwards the request unchanged to onto-data with the real gateway token, which never
reaches the consumer. A run claims the records of its own ``business_data_search`` calls when the call
finishes (``RelayLog.claim``).

A binding belongs to one user's workspace for one package version. Two runs of the same user on the
same version that query the same resource at the same moment can swap request ids between them (FIFO);
the data is the same user's, so nothing leaks across users.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from onto_kit.errors import ApiError
from onto_kit.keys import bearer

from .config import Settings
from .engine import dir_url
from .store import Store

logger = logging.getLogger(__name__)

# unclaimed records older than this are dropped
RECORD_TTL_S = 3600
MAX_RECORDS_PER_BINDING = 500


def secret_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


@dataclass
class RelayQuery:
    request_id: str
    resource: str
    operation: str
    at: float
    status: int | None = None


@dataclass
class RelayLog:
    clock: Callable[[], float] = time.time
    _records: dict[str, deque[RelayQuery]] = field(default_factory=dict)

    def record(self, binding_id: str, query: RelayQuery) -> None:
        records = self._records.setdefault(binding_id, deque(maxlen=MAX_RECORDS_PER_BINDING))
        records.append(query)

    def claim(self, binding_id: str, plans: list[tuple[str, str]], *, since: float) -> list[str]:
        """Take the oldest unclaimed queries matching each planned (resource, operation), recorded after ``since``."""
        records = self._records.get(binding_id)
        if not records:
            return []
        self._expire(records)
        claimed: list[str] = []
        for resource, operation in plans:
            match = self._first(records, resource, operation, since)
            if match is not None:
                records.remove(match)
                claimed.append(match.request_id)
        return claimed

    @staticmethod
    def _first(records: deque[RelayQuery], resource: str, operation: str, since: float) -> RelayQuery | None:
        for query in records:
            same_target = query.resource == resource and (not operation or query.operation == operation)
            if same_target and query.at >= since:
                return query
        return None

    def _expire(self, records: deque[RelayQuery]) -> None:
        limit = self.clock() - RECORD_TTL_S
        while records and records[0].at < limit:
            records.popleft()


def _forbidden(message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": "forbidden", "message": message}}, status_code=403)


@dataclass
class Relay:
    settings: Settings
    store: Store
    log: RelayLog
    transport: httpx.AsyncBaseTransport | None = None

    def _binding(self, binding_id: str, request: Request) -> tuple[Any, Any]:
        workspace = self.store.workspace_by_binding(binding_id)
        token = bearer({k.lower(): v for k, v in request.headers.items()}) or ""
        if workspace is None or not hmac.compare_digest(secret_digest(token), workspace.binding_secret_sha):
            raise ApiError("auth_required", "数据网关中转：凭据无效")
        package = self.store.package(workspace.package_id, workspace.version)
        if package is None:
            raise ApiError("not_found", "数据网关中转：包版本未登记")
        return workspace, package

    def _upstream_token(self, token_env: str) -> str:
        if token_env not in self.settings.gateway_token_envs:
            raise ApiError("forbidden", "数据网关令牌的环境变量不在允许列表里")
        return os.environ.get(token_env, "")

    async def _forward(self, method: str, package: Any, path: str, *, params: dict | None = None,
                       body: bytes | None = None, idempotency_key: str = "") -> Response:
        headers = {"Content-Type": "application/json"}
        token = self._upstream_token(package.token_env)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        base = dir_url(package.gateway_url)
        try:
            async with httpx.AsyncClient(base_url=base, timeout=self.settings.gateway_timeout_s + 5,
                                         trust_env=False, transport=self.transport) as client:
                resp = await client.request(method, path, params=params, content=body, headers=headers)
        except httpx.HTTPError:
            return JSONResponse({"protocol_version": "1.0", "status": "failed",
                                 "error": {"code": "transport_error", "message": "数据网关不可达", "retryable": True}},
                                status_code=502)
        media = resp.headers.get("content-type", "application/json")
        return Response(content=resp.content, status_code=resp.status_code, media_type=media)

    def router(self) -> APIRouter:
        router = APIRouter()

        @router.get("/relay/{binding_id}/v1/health")
        async def health(binding_id: str, request: Request) -> Response:
            _, package = self._binding(binding_id, request)
            return await self._forward("GET", package, "v1/health")

        @router.get("/relay/{binding_id}/v1/catalog")
        async def catalog(binding_id: str, request: Request) -> Response:
            _, package = self._binding(binding_id, request)
            profile = request.query_params.get("profile") or ""
            if profile != package.profile:
                return _forbidden("数据网关中转：档案不属于这个工作空间")
            return await self._forward("GET", package, "v1/catalog", params={"profile": profile})

        @router.post("/relay/{binding_id}/v1/query")
        async def query(binding_id: str, request: Request) -> Response:
            _, package = self._binding(binding_id, request)
            raw = await request.body()
            try:
                body = await request.json()
            except ValueError:
                body = None
            if not isinstance(body, dict) or body.get("profile") != package.profile:
                return _forbidden("数据网关中转：档案不属于这个工作空间")
            request_id = str(body.get("request_id") or "")
            entry = RelayQuery(request_id=request_id, resource=str(body.get("resource") or ""),
                               operation=str(body.get("operation") or ""), at=self.log.clock())
            if request_id:
                self.log.record(binding_id, entry)
            idempotency_key = request.headers.get("idempotency-key") or request_id
            resp = await self._forward("POST", package, "v1/query", body=raw, idempotency_key=idempotency_key)
            entry.status = resp.status_code
            return resp

        return router
