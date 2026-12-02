"""Calling the other services: service key + whom we act for, error mapping, server-sent events.

Every downstream call says whom it is made for: with the trust layer on, a delegation token for the
receiving service (``X-Delegation-Token``); with it off, the plain user (``X-User-Id``), which receivers
in trust mode ``off`` accept.
"""

from __future__ import annotations

import json
import posixpath
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx

from onto_kit.errors import ApiError

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=5.0)
STREAM_TIMEOUT = httpx.Timeout(30.0, connect=5.0, read=None)


def slash_base(url: str) -> str:
    """``url`` with a trailing slash on its path, so relative paths resolve under it."""
    parts = urlsplit(url or "")
    return urlunsplit(parts._replace(path=posixpath.join(parts.path or "/", "")))


def service_url(base: str, *segments: str) -> str:
    """``base`` plus path segments, each percent-encoded."""
    return urljoin(slash_base(base), posixpath.join(*(quote(str(s), safe="") for s in segments)))


def package_zip_url(public_url: str, package_id: str, version: str) -> str:
    """Where the adapters download a package version from onto-hub (ontology-package/v1 §3)."""
    return service_url(public_url, "v1", "packages", package_id, "versions", version, "package.zip")


@dataclass(frozen=True)
class Who:
    """For whom a call is made: a delegation token for the receiver, or the user when trust is off."""

    token: str | None = None
    user: str | None = None

    def headers(self) -> dict[str, str]:
        if self.token:
            return {"X-Delegation-Token": self.token}
        if self.user:
            return {"X-User-Id": self.user}
        return {}


@dataclass(frozen=True)
class SseEvent:
    seq: int
    type: str
    data: Any


class UpstreamError(ApiError):
    pass


def _error_of(response: httpx.Response, label: str) -> UpstreamError:
    code, message = "unavailable", f"{label} 返回 {response.status_code}"
    try:
        body = response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        code = str(error.get("code") or code)
        message = str(error.get("message") or message)
    status = response.status_code if response.status_code < 500 else 503
    if response.status_code >= 500:
        code = "unavailable"
    return UpstreamError(code, message, status)


class ServiceClient:
    """One downstream service: base URL, service key, a label for error messages."""

    label = "服务"

    def __init__(self, base_url: str, key: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 label: str | None = None) -> None:
        self.base_url = slash_base(base_url) if base_url else ""
        self.key = key
        self.transport = transport
        if label:
            self.label = label

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def _client(self, timeout: httpx.Timeout = DEFAULT_TIMEOUT) -> httpx.AsyncClient:
        # trust_env=False: internal services are never reached through a proxy from the environment
        return httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=self.transport,
                                 trust_env=False)

    def _headers(self, who: Who | None, *, write: bool = False, idempotency_key: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        headers.update((who or Who()).headers())
        if write:
            headers["Idempotency-Key"] = idempotency_key or uuid.uuid4().hex
        return headers

    @staticmethod
    def _path(path: str) -> str:
        return path.lstrip("/")

    async def request(self, method: str, path: str, who: Who | None = None, *, json_body: Any = None,
                      params: dict | None = None, files: Any = None, data: Any = None,
                      idempotency_key: str | None = None, timeout: httpx.Timeout = DEFAULT_TIMEOUT
                      ) -> httpx.Response:
        if not self.configured:
            raise ApiError("unavailable", f"{self.label}没有配置")
        write = method.upper() in ("POST", "PUT", "PATCH", "DELETE")
        headers = self._headers(who, write=write, idempotency_key=idempotency_key)
        try:
            async with self._client(timeout) as client:
                response = await client.request(method, self._path(path), headers=headers, json=json_body,
                                                params=params, files=files, data=data)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", f"连不上{self.label}（{type(exc).__name__}）") from exc
        if response.status_code >= 400:
            raise _error_of(response, self.label)
        return response

    async def json(self, method: str, path: str, who: Who | None = None, **kwargs: Any) -> Any:
        response = await self.request(method, path, who, **kwargs)
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError("unavailable", f"{self.label}返回的不是 JSON") from exc

    async def events(self, path: str, who: Who | None = None, *, after: int = 0) -> AsyncIterator[SseEvent]:
        """Server-sent events from ``path`` after ``after``; ends when the server closes the stream."""
        if not self.configured:
            raise ApiError("unavailable", f"{self.label}没有配置")
        headers = self._headers(who)
        headers["Accept"] = "text/event-stream"
        params = {"after": after} if after else None
        try:
            async with self._client(STREAM_TIMEOUT) as client:
                async with client.stream("GET", self._path(path), headers=headers, params=params) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        raise _error_of(response, self.label)
                    async for event in parse_sse(response.aiter_lines()):
                        yield event
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", f"{self.label}的事件流断开（{type(exc).__name__}）") from exc


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[SseEvent]:
    seq, kind, data_lines = 0, "message", []
    async for raw in lines:
        line = raw.rstrip("\r")
        if not line:
            if data_lines:
                yield SseEvent(seq, kind, _decode("\n".join(data_lines)))
            kind, data_lines = "message", []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "id":
            seq = int(value) if value.isdigit() else seq
        elif name == "event":
            kind = value
        elif name == "data":
            data_lines.append(value)
    if data_lines:
        yield SseEvent(seq, kind, _decode("\n".join(data_lines)))


def _decode(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text
