"""onto-modeling ``/api/v1`` client (PR 555): only the endpoints the adapter uses, plus the two SSE streams.

Every call carries the token ``identity`` gives for one user. A 401 drops the cached token and retries once.
Engine errors (``{code, message, details, trace_id}``) become contract errors (``ApiError``) with the engine
code kept in ``engine_code``. Interface numbers (P-02, S-13 ...) are the ones in onto-modeling's api-v1.md.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx

from onto_kit.errors import ApiError

logger = logging.getLogger(__name__)

TokenSource = Callable[[], Awaitable[str | None]]
# engine HTTP status -> contract error code
_STATUS_CODES = {400: "bad_request", 401: "auth_required", 403: "forbidden", 404: "not_found", 409: "conflict",
                 410: "conflict", 413: "payload_too_large", 415: "bad_request", 422: "conflict", 423: "conflict"}
ORIGIN = {"page": "kb-suite", "label": "kb-suite 构建"}
PAGE_LIMIT = 200
# execution records read to find the one a round ran (newest first; a run has a few per step)
EXECS_LIMIT = 20
# an SSE stream with no frame for this long is dead (the engine pings every 15 s)
SSE_READ_TIMEOUT_S = 60.0


def engine_error(resp: httpx.Response) -> ApiError:
    try:
        body = resp.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    code = str(body.get("code") or "")
    message = str(body.get("message") or f"建模服务返回 HTTP {resp.status_code}")
    status = resp.status_code
    contract = _STATUS_CODES.get(status, "unavailable" if status >= 500 or status == 429 else "bad_request")
    details = body.get("details") if isinstance(body.get("details"), dict) else None
    extra: dict[str, Any] = {"engine_code": code} if code else {}
    if details:
        extra["engine_details"] = details
    return ApiError(contract, message, **extra)


@dataclass
class Auth:
    token: TokenSource
    invalidate: Callable[[], None]


class EngineClient:
    def __init__(self, base_url: str, auth: Auth, *, timeout_s: float = 30.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        # httpx keeps a trailing slash on base_url, so relative paths ("api/v1/...") append to it
        self.base_url = base_url
        self.auth = auth
        self.timeout_s = timeout_s
        self.transport = transport

    def _client(self, timeout: httpx.Timeout | float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=timeout or self.timeout_s, trust_env=False,
                                 transport=self.transport)

    async def _headers(self) -> dict[str, str]:
        token = await self.auth.token()
        return {"Authorization": f"Bearer {token}"} if token else {}

    async def request(self, method: str, path: str, *, json_body: Any = None, params: dict | None = None,
                      files: Any = None, data: Any = None, raw: bool = False) -> Any:
        for attempt in (0, 1):
            try:
                async with self._client() as client:
                    resp = await client.request(method, path.lstrip("/"), json=json_body, params=params, files=files,
                                                data=data, headers=await self._headers())
            except httpx.HTTPError as exc:
                raise ApiError("unavailable", "建模服务不可用") from exc
            if resp.status_code == 401 and attempt == 0:
                self.auth.invalidate()
                continue
            if resp.status_code >= 400:
                raise engine_error(resp)
            if raw:
                return resp
            return resp.json() if resp.content else {}
        raise ApiError("auth_required", "建模服务不认这个身份")

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params={k: v for k, v in params.items() if v not in (None, "")})

    async def post(self, path: str, body: Any = None) -> Any:
        return await self.request("POST", path, json_body=body if body is not None else {})

    # ---- C-01, projects (P-02, P-04, P-05, P-10/11), build mode ----

    async def client_config(self) -> dict:
        try:
            async with self._client(10.0) as client:
                resp = await client.get("api/v1/client-config")
        except httpx.HTTPError as exc:
            raise ApiError("unavailable", "建模服务不可用") from exc
        if resp.status_code >= 400:
            raise engine_error(resp)
        return resp.json()

    async def name_for(self, name: str) -> str:
        """A project name the engine accepts for this user: the name itself, or its first suggested candidate."""
        check = await self.get("api/v1/projects/name-check", name=name)
        conflict = check.get("conflict") or {}
        candidates = conflict.get("candidates") or []
        return str(candidates[0]) if candidates else name

    async def create_project(self, name: str, goal: str, build_mode: str = "L2") -> dict:
        return await self.post("api/v1/projects", {"name": name, "goal": goal, "build_mode": build_mode})

    async def get_project(self, pid: str) -> dict:
        return await self.get(f"api/v1/projects/{pid}")

    async def set_goal(self, pid: str, goal: str) -> dict:
        return await self.request("PATCH", f"api/v1/projects/{pid}", json_body={"goal": goal})

    async def set_build_mode(self, pid: str, mode: str) -> dict:
        return await self.request("PUT", f"api/v1/projects/{pid}/build-mode", json_body={"build_mode": mode})

    async def upload(self, filename: str, content: bytes, purpose: str, content_type: str = "") -> dict:
        """U-01: staged upload (``project_import`` for a package zip)."""
        files = {"file": (filename, content, content_type or "application/octet-stream")}
        return await self.request("POST", "api/v1/uploads", files=files, data={"purpose": purpose})

    async def import_project(self, upload_id: str, name: str, build_mode: str = "L2") -> dict:
        return await self.post("api/v1/projects/import", {"upload_id": upload_id, "name": name,
                                                          "name_strategy": "suggested", "build_mode": build_mode})

    # ---- resources (R-01, R-02, R-07) ----

    async def upload_resource(self, pid: str, filename: str, content: bytes, content_type: str = "") -> dict:
        files = {"file": (filename, content, content_type or "application/octet-stream")}
        return await self.request("POST", f"api/v1/projects/{pid}/resources", files=files, data={"purpose": "auto"})

    async def resources(self, pid: str) -> list[dict]:
        data = await self.get(f"api/v1/projects/{pid}/resources")
        return [item for group in data.get("groups") or [] for item in group.get("items") or []]

    async def material_map(self, pid: str) -> dict:
        return await self.get(f"api/v1/projects/{pid}/materials/map")

    # ---- conversations (S-02, S-05, S-07, S-08, S-11, S-14, S-16, S-19, S-20) ----

    async def create_conversation(self, pid: str, title: str) -> str:
        data = await self.post(f"api/v1/projects/{pid}/conversations", {"title": title})
        return str(data.get("id") or data.get("conversation_id") or "")

    async def conversation(self, pid: str, cid: str) -> dict:
        return await self.get(f"api/v1/projects/{pid}/conversations/{cid}")

    async def send_message(self, pid: str, cid: str, text: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/conversations/{cid}/messages", {"text": text})

    async def interrupt(self, pid: str, cid: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/conversations/{cid}/interrupt")

    async def answer(self, pid: str, cid: str, qid: str, body: dict) -> dict:
        return await self.post(f"api/v1/projects/{pid}/conversations/{cid}/questions/{qid}/answer", body)

    async def retry(self, pid: str, cid: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/conversations/{cid}/retry")

    async def resume_exec(self, pid: str, exec_id: str, cid: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/execs/{exec_id}/resume", {"conversation_id": cid})

    async def command(self, pid: str, cid: str, command: str, text: str = "") -> dict:
        body = {"command": command, "origin": ORIGIN, "conversation_id": cid}
        if text:
            body["text"] = text
        return await self.post(f"api/v1/projects/{pid}/commands", body)

    async def tasks(self, pid: str, states: str = "") -> list[dict]:
        """CM tasks of kb-suite; the engine lists only active ones unless ``states`` (comma-separated) says more."""
        return (await self.get(f"api/v1/projects/{pid}/commands/tasks", origin_page=ORIGIN["page"],
                               state=states)).get("items") or []

    async def execs(self, pid: str, cid: str, states: str = "") -> list[dict]:
        """S-15 execution records of one conversation, newest first (first page)."""
        return (await self.get(f"api/v1/projects/{pid}/execs", conversation_id=cid, state=states,
                               limit=EXECS_LIMIT)).get("items") or []

    # ---- flow (FL-01, FL-02, FL-03, FL-05), blueprint (BP-01, BP-02) ----

    async def flow(self, pid: str, cid: str = "") -> dict:
        return await self.get(f"api/v1/projects/{pid}/flow", conversation_id=cid)

    async def suggestions(self, pid: str, cid: str = "") -> dict:
        return await self.get(f"api/v1/projects/{pid}/flow/suggestions", conversation_id=cid)

    async def start_node(self, pid: str, node_id: str, cid: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/flow/nodes/{node_id}/start",
                               {"origin": ORIGIN, "conversation_id": cid})

    async def skip_node(self, pid: str, node_id: str, reason: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/flow/nodes/{node_id}/skip", {"reason": reason})

    async def blueprint(self, pid: str) -> dict | None:
        try:
            return await self.get(f"api/v1/projects/{pid}/blueprint")
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise

    async def answer_blueprint(self, pid: str, revision: str, answer: dict) -> dict:
        return await self.request("PUT", f"api/v1/projects/{pid}/blueprint",
                                  json_body={"base_revision": revision, "mode": "draft", "answers": [answer]})

    # ---- autobuild (AB-03, AB-04, AB-05, AB-07, AB-14, AB-15, AB-19) ----

    async def autobuild_preview(self, pid: str, overrides: dict) -> dict:
        return await self.post(f"api/v1/projects/{pid}/autobuild/runs/preview", {"policy_overrides": overrides})

    async def autobuild_start(self, pid: str, preview_token: str, take_over: bool) -> dict:
        return await self.post(f"api/v1/projects/{pid}/autobuild/runs",
                               {"preview_token": preview_token, "take_over": take_over})

    async def autobuild_run(self, pid: str, run_id: str) -> dict:
        return await self.get(f"api/v1/projects/{pid}/autobuild/runs/{run_id}")

    async def autobuild_stop(self, pid: str, run_id: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/autobuild/runs/{run_id}/stop-at-safe-point")

    async def autobuild_acknowledge(self, pid: str, run_id: str) -> dict:
        return await self.post(f"api/v1/projects/{pid}/autobuild/runs/{run_id}/acknowledge")

    async def suspensions(self, pid: str, run_id: str) -> list[dict]:
        return (await self.get(f"api/v1/projects/{pid}/autobuild/runs/{run_id}/suspensions")).get("items") or []

    async def answer_suspension(self, pid: str, suspension_id: str, body: dict) -> dict:
        return await self.post(f"api/v1/projects/{pid}/autobuild/suspensions/{suspension_id}/answer", body)

    # ---- studio (ST-01, ST-03, ST-06) ----

    async def stats(self, pid: str) -> dict:
        return await self.get(f"api/v1/projects/{pid}/studio/stats")

    async def entries(self, pid: str) -> list[dict]:
        rows: list[dict] = []
        cursor = ""
        for _ in range(100):
            page = await self.get(f"api/v1/projects/{pid}/studio/entries", limit=PAGE_LIMIT, cursor=cursor)
            rows += page.get("items") or []
            cursor = str(page.get("next_cursor") or "")
            if not cursor:
                break
        return rows

    async def evidence(self, pid: str, entry_id: str) -> dict:
        return await self.get(f"api/v1/projects/{pid}/studio/entries/{entry_id}/evidence")

    # ---- publish (PB-01, PB-03, PB-07) ----

    async def publish_check(self, pid: str) -> dict:
        return await self.get(f"api/v1/projects/{pid}/publish/check")

    async def release(self, pid: str, request_id: str) -> dict:
        # kb-suite keeps data mappings itself (onto-data), so the engine's data binding never blocks a release
        return await self.post(f"api/v1/projects/{pid}/releases", {"request_id": request_id, "degrade": True})

    async def download(self, pid: str, version: str) -> tuple[AsyncIterator[bytes], dict[str, str]]:
        """PB-07: the package bytes as a stream, and the engine's package headers."""
        client = self._client(httpx.Timeout(self.timeout_s, read=120.0))
        resp = await self._open(client, f"api/v1/projects/{pid}/releases/{version}/download")
        if resp.status_code == 401:
            await resp.aclose()
            self.auth.invalidate()
            resp = await self._open(client, f"api/v1/projects/{pid}/releases/{version}/download")
        if resp.status_code >= 400:
            await resp.aread()
            await client.aclose()
            raise engine_error(resp)
        headers = {key: value for key, value in resp.headers.items() if key.lower().startswith("x-package-")}
        return _body(client, resp), headers

    async def _open(self, client: httpx.AsyncClient, path: str) -> httpx.Response:
        request = client.build_request("GET", path, headers=await self._headers())
        try:
            return await client.send(request, stream=True)
        except httpx.HTTPError as exc:
            await client.aclose()
            raise ApiError("unavailable", "建模服务不可用") from exc

    # ---- SSE: S-13 conversation stream, P-15 project stream ----

    async def stream(self, path: str, params: dict | None = None,
                     last_event_id: str = "") -> AsyncIterator[dict]:
        """Envelopes ``{id?, type, ts, project_id, conversation_id?, data}`` until the server closes the stream."""
        headers = await self._headers()
        headers["Accept"] = "text/event-stream"
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        timeout = httpx.Timeout(self.timeout_s, read=SSE_READ_TIMEOUT_S)
        async with self._client(timeout) as client:
            async with client.stream("GET", path.lstrip("/"), params=params or None, headers=headers) as resp:
                if resp.status_code == 401:
                    self.auth.invalidate()
                if resp.status_code >= 400:
                    await resp.aread()
                    raise engine_error(resp)
                async for envelope in parse_sse(resp.aiter_lines()):
                    yield envelope


async def _body(client: httpx.AsyncClient, resp: httpx.Response) -> AsyncIterator[bytes]:
    try:
        async for chunk in resp.aiter_bytes():
            yield chunk
    finally:
        await resp.aclose()
        await client.aclose()


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[dict]:
    """SSE frames -> JSON objects (``data:`` lines joined); the ``id:`` line overrides a missing ``id`` field."""
    data: list[str] = []
    frame_id = ""
    async for line in lines:
        if line == "":
            if data:
                envelope = _decode("\n".join(data))
                if envelope is not None:
                    if frame_id and "id" not in envelope:
                        envelope["id"] = frame_id
                    yield envelope
            data, frame_id = [], ""
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "data":
            data.append(value)
        elif name == "id":
            frame_id = value
    if data:
        envelope = _decode("\n".join(data))
        if envelope is not None:
            yield envelope


def _decode(text: str) -> dict | None:
    try:
        value = json.loads(text)
    except ValueError:
        logger.debug("skipping a non-JSON SSE frame")
        return None
    return value if isinstance(value, dict) else None
