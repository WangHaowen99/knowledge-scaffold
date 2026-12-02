"""HTTP client of the agent-solution consumer backend (``/agentic/*``, ``/auth/login``, ``/api/system-config``).

The consumer answers errors in several shapes (``{"error": {"error_code", "detail"}}`` for runs,
``{"detail": ...}`` or ``{"error": "..."}`` elsewhere); ``EngineError`` keeps the HTTP status and the
engine's own code so callers can branch on them, and maps to the contract error codes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

from onto_kit.errors import ApiError

# read timeout on the event stream: the consumer sends a heartbeat every 15 s
STREAM_READ_TIMEOUT_S = 60.0
_STATUS_CODES = {400: "bad_request", 401: "auth_required", 403: "forbidden", 404: "not_found", 409: "conflict",
                 410: "not_found", 413: "payload_too_large"}


def seg(value: str) -> str:
    """One path segment, percent-encoded."""
    return quote(str(value), safe="")


def is_web_url(url: str) -> bool:
    parts = urlsplit(url or "")
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def dir_url(url: str) -> str:
    """``url`` with a trailing slash on its path, so ``urljoin``/``base_url`` keep the last segment."""
    parts = urlsplit(url)
    path = parts.path if parts.path.endswith("/") else f"{parts.path}/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _engine_message(body: Any) -> tuple[str, str]:
    """(engine error code, message) from any of the consumer's error shapes."""
    if not isinstance(body, Mapping):
        return "", str(body or "")[:300]
    error = body.get("error")
    if isinstance(error, Mapping):
        code = str(error.get("error_code") or error.get("code") or "")
        return code, str(error.get("detail") or error.get("message") or code)[:300]
    code = str(body.get("error_code") or body.get("code") or "")
    detail = body.get("detail") if body.get("detail") is not None else error
    if isinstance(detail, (list, dict)):
        detail = json.dumps(detail, ensure_ascii=False)
    return code, str(detail or code or "")[:300]


class EngineError(ApiError):
    def __init__(self, status: int, engine_code: str, message: str) -> None:
        code = _STATUS_CODES.get(status, "unavailable" if status >= 429 else "bad_request")
        super().__init__(code, f"消费端：{message}" if message else "消费端出错", status=_public_status(status),
                         engine_status=status, engine_code=engine_code)
        self.engine_status = status
        self.engine_code = engine_code
        self.engine_message = message


def _public_status(status: int) -> int:
    if status == 410:
        return 404
    if status == 429 or status >= 500:
        return 503
    return status


def raise_for(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    try:
        body = resp.json()
    except ValueError:
        body = resp.text
    engine_code, message = _engine_message(body)
    raise EngineError(resp.status_code, engine_code, message)


@dataclass(frozen=True)
class EngineEvent:
    """One public event of a consumer run (live SSE or the session's persisted copy)."""

    seq: int
    type: str
    payload: dict[str, Any]
    run_id: str
    created_at: str = ""


def event_from_live(data: Mapping[str, Any]) -> EngineEvent:
    return EngineEvent(seq=int(data.get("seq") or 0), type=str(data.get("event_type") or ""),
                       payload=dict(data.get("payload") or {}), run_id=str(data.get("run_id") or ""),
                       created_at=str(data.get("created_at") or ""))


def event_from_persisted(envelope: Mapping[str, Any]) -> EngineEvent | None:
    """``GET /agentic/sessions/{id}`` keeps ``{event: "agent.v2", data: {type, seq, ts, payload, …}}``."""
    data = envelope.get("data") if isinstance(envelope, Mapping) else None
    if envelope.get("event") != "agent.v2" or not isinstance(data, Mapping):
        return None
    return EngineEvent(seq=int(data.get("seq") or 0), type=str(data.get("type") or ""),
                       payload=dict(data.get("payload") or {}), run_id=str(data.get("run_id") or ""))


class ReplayGone(Exception):
    """The consumer no longer replays this run's live events (HTTP 410)."""


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[dict[str, Any]]:
    """``id:/event:/data:`` frames → the decoded ``data`` objects; comments and ``retry:`` are skipped."""
    data_lines: list[str] = []
    async for raw in lines:
        line = raw.rstrip("\r")
        if line == "":
            if data_lines:
                text = "\n".join(data_lines)
                data_lines = []
                try:
                    decoded = json.loads(text)
                except ValueError:
                    continue
                if isinstance(decoded, dict):
                    yield decoded
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if field == "data":
            data_lines.append(value[1:] if value.startswith(" ") else value)


class EngineClient:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout_s: float = 60.0) -> None:
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s, trust_env=False,
                                         transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _headers(token: str | None, workspace: str | None, extra: Mapping[str, str] | None) -> dict[str, str]:
        headers = dict(extra or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if workspace:
            headers["X-Workspace-Id"] = workspace
        return headers

    async def call(self, method: str, path: str, *, token: str | None, workspace: str | None = None,
                   json_body: Any = None, files: Any = None, data: Any = None, params: Mapping[str, Any] | None = None,
                   headers: Mapping[str, str] | None = None, check: bool = True) -> httpx.Response:
        try:
            resp = await self._client.request(method, path, headers=self._headers(token, workspace, headers),
                                              json=json_body, files=files, data=data, params=params)
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "消费端不可达") from exc
        if check:
            raise_for(resp)
        return resp

    async def json(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = await self.call(method, path, **kwargs)
        if not resp.content:
            return {}
        try:
            return resp.json()
        except ValueError as exc:
            raise ApiError("unavailable", "消费端返回的不是 JSON") from exc

    async def health(self) -> dict[str, Any]:
        try:
            resp = await self._client.get("/health")
        except httpx.HTTPError:
            return {"reachable": False, "version": None}
        version = None
        if resp.status_code < 400:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            version = body.get("version") if isinstance(body, dict) else None
        return {"reachable": resp.status_code < 400, "version": version}

    async def run_events(self, run_id: str, *, token: str, workspace: str, after: int) -> AsyncIterator[EngineEvent]:
        """Live events after ``after``; raises ``ReplayGone`` on 410 and ``EngineError`` on other errors."""
        timeout = httpx.Timeout(30.0, read=STREAM_READ_TIMEOUT_S)
        path = f"/agentic/runs/{seg(run_id)}/events"
        headers = self._headers(token, workspace, {"Accept": "text/event-stream"})
        async with self._client.stream("GET", path, params={"after_seq": after}, timeout=timeout,
                                       headers=headers) as resp:
            if resp.status_code == 410:
                raise ReplayGone(run_id)
            if resp.status_code >= 400:
                await resp.aread()
                raise_for(resp)
            async for data in parse_sse(resp.aiter_lines()):
                yield event_from_live(data)

    async def tool_output(self, *, token: str, workspace: str, session_id: str, run_id: str, output_ref: str,
                          max_bytes: int) -> str:
        path = (f"/agentic/sessions/{seg(session_id)}/runs/{seg(run_id)}/tool-outputs/{seg(output_ref)}")
        resp = await self.call("GET", path, token=token, workspace=workspace)
        if len(resp.content) > max_bytes:
            raise ApiError("payload_too_large", "工具输出超过上限")
        return resp.content.decode("utf-8", errors="replace")
