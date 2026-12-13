"""Thin client for OJW-Knora's HTTP API: a rotating bearer token, envelope unwrapping, error mapping."""

from __future__ import annotations

import asyncio
import copy
import os
import threading
import uuid
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from time import monotonic
from typing import Any

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from kb_provider_kit import ProviderError

METADATA_TTL_S = 2.0
MAX_METADATA = 128


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OJW_")

    # base of the OJW-Knora service, without /v1 (set by compose)
    api_base: str = ""
    # OJW issues bearer tokens that expire within a day: its container writes a fresh administrator
    # token here on every start and then periodically; the file is shared read-only with this adapter
    token_file: str = "/token/adapter-token"
    # the workspace new knowledge bases go into; empty: the first one the token's principal sees
    workspace_id: str = ""
    search_mode: str = "hybrid"
    # OJW refuses files above 20 MiB (MAX_FILE_BYTES)
    max_file_mb: int = 20
    timeout_s: float = 120.0
    # adapter side
    adapter_key: str = ""
    id_prefix: str = "ojw_"
    label: str = "OJW-Knora"
    # the deployment's MinerU (KBS_MINERU_*), used until kb-gateway hands over the setting saved on the page
    mineru_enabled: bool = False
    mineru_url: str = ""
    mineru_mode: str = "pipeline"
    # original-file artifacts recorded at upload time
    state_dir: str = "/data"
    # how often documents moved into a folder during their first build are checked for a retry
    requeue_interval_s: float = 2.0
    upload_dir: str = "/tmp/ojw-adapter-uploads"


@lru_cache
def get_settings() -> Settings:
    return Settings()


# OJW error codes with their own contract code; the rest keep OJW's code in lower case
_CODES = {
    "UNSUPPORTED_FORMAT": (400, "unsupported_file_type"),
    "INVALID_DOCUMENT_FORMAT": (400, "unsupported_file_type"),
    "FILE_TOO_LARGE": (413, "too_large"),
    "REVISION_CONFLICT": (409, "conflict"),
    "PRECONDITION_REQUIRED": (409, "conflict"),
}


def _error(response: httpx.Response) -> ProviderError:
    try:
        body = response.json()
    except ValueError:
        body = None
    err = body.get("error") if isinstance(body, dict) else None
    code = str(err.get("code") or "") if isinstance(err, dict) else ""
    message = str(err.get("message") or code) if isinstance(err, dict) else response.text[:300]
    status = response.status_code
    if code == "RESOURCE_NOT_FOUND":
        # OJW answers the same for a missing object and one its principal may not see
        return ProviderError(404, "not_found", "OJW-Knora 中不存在或无权访问")
    if code in _CODES:
        mapped, contract_code = _CODES[code]
        return ProviderError(mapped, contract_code, f"OJW-Knora：{message}")
    # the adapter's own token being refused is a deployment fault, not the caller's
    if status in (401, 403):
        return ProviderError(502, "backend_auth", f"OJW-Knora 拒绝了适配器的访问令牌：{code or status}")
    if status >= 500:
        return ProviderError(502, "backend_error", f"OJW-Knora：{message or status}")
    if status in (400, 422, 428):
        return ProviderError(400, (code or "bad_request").lower(), f"OJW-Knora：{message}")
    return ProviderError(status, (code or "backend_error").lower(), f"OJW-Knora：{message}")


class TokenFile:
    """The bearer token OJW's container keeps current; read again when the file changes."""

    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._token = ""
        self._revision = 0

    @property
    def revision(self) -> int:
        self.get()
        return self._revision

    def get(self, *, reload: bool = False) -> str:
        with self._lock:
            try:
                stat = self.path.stat()
            except OSError:
                raise ProviderError(503, "backend_unavailable", "OJW-Knora 还没有发放适配器令牌") from None
            stamp = (stat.st_mtime_ns, stat.st_size)
            if reload or stamp != self._stamp or not self._token:
                self._token = self.path.read_text(encoding="utf-8").strip()
                self._stamp = stamp
                self._revision += 1
            if not self._token:
                raise ProviderError(503, "backend_unavailable", "OJW-Knora 的适配器令牌为空")
            return self._token


class Ojw:
    def __init__(self, client: httpx.AsyncClient, token: TokenFile | None) -> None:
        self.client = client
        self.token = token
        self._metadata: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._pending: dict[str, asyncio.Task] = {}
        self._loads: set[asyncio.Task] = set()
        self._generation = 0
        self._identity_revision = 0

    def forget_metadata(self) -> None:
        """A write must not reuse a snapshot, including one whose read is still in flight."""

        self._generation += 1
        self._metadata.clear()
        self._pending.clear()

    @classmethod
    def from_settings(cls, transport: httpx.AsyncBaseTransport | None = None) -> "Ojw":
        s = get_settings()
        client = httpx.AsyncClient(
            base_url=s.api_base.rstrip("/"), timeout=s.timeout_s, transport=transport, trust_env=False,
        )
        return cls(client, TokenFile(s.token_file))

    def _headers(self, extra: dict | None, *, reload: bool = False) -> dict:
        headers = dict(extra or {})
        if self.token is not None:
            headers["Authorization"] = f"Bearer {self.token.get(reload=reload)}"
        return headers

    async def send(
        self, method: str, path: str, *, stream: bool = False, headers: dict | None = None, **kwargs: Any,
    ) -> httpx.Response:
        mutation = method.upper() not in {"GET", "HEAD", "OPTIONS"} and path != "/v1/search"
        if mutation:
            self.forget_metadata()
        try:
            return await self._send(method, path, stream=stream, headers=headers, **kwargs)
        finally:
            if mutation:
                self.forget_metadata()

    async def _send(
        self, method: str, path: str, *, stream: bool = False, headers: dict | None = None, **kwargs: Any,
    ) -> httpx.Response:
        for attempt in (0, 1):
            # a 401 right after OJW rotated its token: read the file again once
            request = self.client.build_request(
                method, path, headers=self._headers(headers, reload=attempt == 1), **kwargs
            )
            try:
                response = await self.client.send(request, stream=stream)
            except httpx.HTTPError as exc:
                raise ProviderError(502, "backend_unavailable", f"OJW-Knora 不可用：{type(exc).__name__}") from exc
            if response.status_code == 401 and attempt == 0 and self.token is not None:
                self.forget_metadata()
                await response.aclose()
                continue
            break
        if response.status_code >= 400:
            if response.status_code in {401, 403, 404}:
                self.forget_metadata()
            if stream:
                await response.aread()
                await response.aclose()
            raise _error(response)
        return response

    async def data(self, method: str, path: str, *, fresh: bool = False, **kwargs: Any) -> Any:
        """The ``data`` of OJW's ``{"data", "request_id"}`` envelope."""

        if method != "GET" or fresh or kwargs:
            return await self._data(method, path, **kwargs)

        parts = path.split("/")
        if parts[1:3] == ["v1", "kbs"]:
            if len(parts) == 5 and parts[4] in {"documents", "folders"}:
                return await self._metadata_data(path)
            if len(parts) == 4:
                return await self._metadata_data(path, cache=False)
        return await self._data(method, path)

    async def _data(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self.send(method, path, **kwargs)
        if not response.content:
            return None
        body = response.json()
        return body.get("data") if isinstance(body, dict) and "data" in body else body

    async def _metadata_data(self, path: str, *, cache: bool = True) -> Any:
        revision = self.token.revision if self.token is not None else 0
        if revision != self._identity_revision:
            self.forget_metadata()
            self._identity_revision = revision
        cached = self._metadata.get(path)
        if cached and cached[0] > monotonic():
            self._metadata.move_to_end(path)
            return copy.deepcopy(cached[1])
        self._metadata.pop(path, None)
        task = self._pending.get(path)
        if task is None or task.done():
            task = asyncio.create_task(self._load_metadata(path, self._generation, cache=cache))
            self._pending[path] = task
            self._loads.add(task)

            def finished(done: asyncio.Task) -> None:
                self._loads.discard(done)
                if self._pending.get(path) is done:
                    self._pending.pop(path, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(finished)
        return copy.deepcopy(await asyncio.shield(task))

    async def _load_metadata(self, path: str, generation: int, *, cache: bool) -> Any:
        data = await self._data("GET", path)
        if cache and generation == self._generation and isinstance(data, list):
            self._metadata[path] = (monotonic() + METADATA_TTL_S, data)
            self._metadata.move_to_end(path)
            while len(self._metadata) > MAX_METADATA:
                self._metadata.popitem(last=False)
        return data

    async def health(self) -> bool:
        try:
            response = await self.client.get("/health", timeout=5)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def aclose(self) -> None:
        tasks = list(self._loads)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.forget_metadata()
        await self.client.aclose()


def idempotency_key() -> dict:
    return {"Idempotency-Key": uuid.uuid4().hex}


def state_path(*parts: str) -> Path:
    path = Path(get_settings().state_dir, *parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def atomic_write(path: Path, data: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)
