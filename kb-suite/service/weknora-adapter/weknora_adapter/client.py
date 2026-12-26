"""WeKnora HTTP client and per-workspace channel routing."""

from __future__ import annotations

import asyncio
import os
import re
from collections import OrderedDict
from functools import lru_cache
from time import monotonic
from typing import Any
from urllib.parse import unquote

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from kb_provider_kit import ProviderError, not_found, segment


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WEKNORA_")

    # base of the WeKnora REST API: the service address followed by /api/v1 (set by compose)
    api_base: str = ""
    api_key: str = ""
    tenant_keys: str = ""
    default_tenant: str = ""
    catalog_ttl_s: float = 30.0
    embedding_model_id: str = ""
    chat_model_id: str = ""
    max_file_mb: int = 50
    timeout_s: float = 120.0
    kb_list_ttl_s: float = 3.0
    kb_docs_ttl_s: float = 2.0
    chunk_ttl_s: float = 180.0
    chunk_cooldown_s: float = 30.0
    chunk_max_kbs: int = 3
    chunk_max_docs: int = 500
    chunk_budget_s: float = 15.0
    max_connections: int = 64
    bg_max_connections: int = 8
    probe_max_connections: int = 8
    # hand .json files to WeKnora as plain text: its JSON reader refuses malformed JSON and
    # rewrites the rest (arrays become objects keyed "0", "1", ...); false keeps that reader
    json_as_text: bool = True
    # adapter side
    adapter_key: str = ""
    authz_admin_key: str = ""
    admin_tenant_keys: str = ""
    id_prefix: str = "wk_"
    label: str = "WeKnora"
    # the deployment's MinerU (KBS_MINERU_*), used until kb-gateway hands over the setting saved on the page
    mineru_enabled: bool = False
    mineru_url: str = ""
    mineru_mode: str = "pipeline"
    # hosts WeKnora's SSRF allow-list lets through so that it can reach MinerU (KBS_MINERU_SSRF_ALLOW):
    # a URL import never goes there; comma separated names, "*.name" or CIDR, as WeKnora's SSRF_WHITELIST_EXTRA
    parse_only_hosts: str = ""
    # where the MinerU setting handed over by kb-gateway is kept
    state_dir: str = "/data"
    upload_dir: str = "/tmp/weknora-adapter-uploads"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def _message(response: httpx.Response) -> tuple[str, str]:
    try:
        body = response.json()
    except ValueError:
        return "backend_error", response.text[:300]
    if not isinstance(body, dict):
        return "backend_error", response.text[:300]
    err = body.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "backend_error"), str(err.get("message") or "")
    if isinstance(err, str):
        return str(body.get("code") or "backend_error"), err
    return str(body.get("code") or "backend_error"), str(body.get("message") or response.text[:300])


def _status(code: int) -> int:
    # the adapter's own key being refused is a deployment fault, not the caller's
    if code in (401, 403):
        return 502
    if code >= 500:
        return 502
    return code


class UpstreamError(ProviderError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(_status(status), code, message)
        self.upstream_status = status


_MODEL_FAILURE = re.compile(
    r"embed|vector|model|chat|llm|summar|dimension|向量|模型|维度|摘要", re.IGNORECASE,
)
_SEARCH_FAILURE = re.compile(
    r"unauthorized|api[ _-]?key|quota|rate[ _-]?limit|invalid_request_error|authentication|"
    r"connection|timeout|timed out|配额|限流|超时|鉴权", re.IGNORECASE,
)


def is_model_failure(exc: ProviderError, *, search: bool) -> bool:
    if exc.status < 400 or exc.status == 409:
        return False
    reason = f"{exc.code} {exc.message}"
    return bool(_MODEL_FAILURE.search(reason) or (search and _SEARCH_FAILURE.search(reason)))


class WeKnora:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        probe_client: httpx.AsyncClient | None = None,
        bg_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.client = client
        self.probe_client = probe_client or client
        self.bg_client = bg_client or client

    @classmethod
    def from_settings(cls, transport: httpx.AsyncBaseTransport | None = None) -> "WeKnora":
        settings = get_settings()
        if settings.tenant_keys.strip():
            return TenantWeKnora(settings, transport)
        return cls._channel(settings, settings.api_key, transport)

    @classmethod
    def _channel(cls, settings: Settings, key: str, transport: httpx.AsyncBaseTransport | None) -> "WeKnora":
        base_url = settings.api_base.rstrip("/")
        headers = {"X-API-Key": key}
        max_conn = max(1, int(settings.max_connections))
        bg_conn = max(1, int(settings.bg_max_connections))
        probe_conn = max(1, int(settings.probe_max_connections))
        client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            limits=httpx.Limits(max_connections=max_conn, max_keepalive_connections=min(32, max_conn)),
            timeout=httpx.Timeout(settings.timeout_s, pool=5.0),
            transport=transport,
            trust_env=False,
        )
        probe_client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            limits=httpx.Limits(max_connections=probe_conn, max_keepalive_connections=min(4, probe_conn)),
            timeout=httpx.Timeout(5.0, pool=2.0),
            transport=transport,
            trust_env=False,
        )
        bg_client = httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            limits=httpx.Limits(max_connections=bg_conn, max_keepalive_connections=min(4, bg_conn)),
            timeout=httpx.Timeout(15.0, pool=3.0),
            transport=transport,
            trust_env=False,
        )
        return cls(client, probe_client=probe_client, bg_client=bg_client)

    def _pool_client(self, pool: str) -> httpx.AsyncClient:
        if pool == "probe":
            return self.probe_client
        if pool == "bg":
            return self.bg_client
        return self.client

    async def send(
        self, method: str, path: str, *, stream: bool = False, pool: str = "main", **kwargs: Any
    ) -> httpx.Response:
        target = self._pool_client(pool)
        request = target.build_request(method, path, **kwargs)
        try:
            response = await target.send(request, stream=stream)
        except httpx.HTTPError as exc:
            raise ProviderError(502, "backend_unavailable", f"WeKnora 不可用：{exc}") from exc
        if response.status_code >= 400:
            if stream:
                await response.aread()
                await response.aclose()
            code, message = _message(response)
            # Only the adapter may mark diagnostics as safe for the enterprise gateway.
            if code == "model_error":
                code = "upstream_model_error"
            channel_key = request.headers.get("X-API-Key")
            if channel_key:
                code = code.replace(channel_key, "******")
                message = message.replace(channel_key, "******")
            if response.status_code == 409:
                raise ProviderError(409, "duplicate", message or "文档已存在")
            raise UpstreamError(response.status_code, code, f"WeKnora：{message}")
        return response

    async def call(self, method: str, path: str, *, pool: str = "main", **kwargs: Any) -> Any:
        """The parsed body; for ``{success, data}`` envelopes the whole envelope (callers read data/total)."""

        response = await self.send(method, path, pool=pool, **kwargs)
        if not response.content:
            return None
        return response.json()

    async def data(self, method: str, path: str, *, pool: str = "main", **kwargs: Any) -> Any:
        body = await self.call(method, path, pool=pool, **kwargs)
        return body.get("data") if isinstance(body, dict) and "success" in body else body

    async def health(self) -> bool:
        root = str(self.probe_client.base_url).rstrip("/").removesuffix("/api/v1")
        try:
            response = await self.probe_client.get(f"{root}/health", timeout=5)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    async def aclose(self) -> None:
        unique: list[httpx.AsyncClient] = []
        seen: set[int] = set()
        for candidate in (self.client, self.probe_client, self.bg_client):
            if candidate is not None and id(candidate) not in seen:
                seen.add(id(candidate))
                unique.append(candidate)
        await asyncio.gather(*(item.aclose() for item in unique))


KB_PATH = re.compile(r"^/(?:knowledge-bases|knowledgebase)/([^/]+)(?:/|$)")
DOC_PATH = re.compile(r"^/(knowledge|chunks)/([^/]+)(?:/|$)")
KB_COLLECTION = "/knowledge-bases"
SEARCH_PATHS = {"/knowledge-search", "/wiki-search"}
DOC_CACHE_SIZE = 20_000


def _tenant_keys(setting: str) -> dict[str, str]:
    keys = {}
    for entry in setting.split(","):
        tenant, _, env = (part.strip() for part in entry.partition("="))
        invalid_tenant = not tenant or tenant == "default" or tenant in keys
        invalid_env = not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env)
        if invalid_tenant or invalid_env:
            raise ValueError("WEKNORA_TENANT_KEYS 格式错误或工作空间重复")
        key = os.environ.get(env, "").strip()
        if not key:
            raise ValueError(f"缺少 WeKnora 通道密钥环境变量：{env}")
        if key in keys.values():
            raise ValueError("不同 WeKnora 工作空间不能使用同一通道密钥")
        keys[tenant] = key
    return keys


class TenantWeKnora(WeKnora):
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None) -> None:
        keys = _tenant_keys(settings.tenant_keys)
        if settings.default_tenant and settings.default_tenant not in keys:
            raise ValueError("WEKNORA_DEFAULT_TENANT 必须出现在 WEKNORA_TENANT_KEYS 中")
        self.default_name = next((tenant for tenant, key in keys.items() if key == settings.api_key), None)
        if settings.api_key and self.default_name is None:
            self.default_name = "default"
            keys[self.default_name] = settings.api_key
        self.create_name = settings.default_tenant or self.default_name
        self.channels = {tenant: WeKnora._channel(settings, key, transport) for tenant, key in keys.items()}
        default_channel = self.channels.get(self.default_name or self.create_name)
        super().__init__(
            default_channel.client if default_channel is not None else None,
            probe_client=default_channel.probe_client if default_channel is not None else None,
            bg_client=default_channel.bg_client if default_channel is not None else None,
        )
        self.default = default_channel
        self.ttl = max(0.0, settings.catalog_ttl_s)
        self.expires = 0.0
        self.lock = asyncio.Lock()
        self.generation = 0
        self.catalog: dict[str, tuple[str, dict]] = {}
        self.unavailable: set[str] = set()
        self.documents: OrderedDict[str, str] = OrderedDict()

    async def _list_channel(self, tenant: str) -> tuple[list, list] | None:
        channel = self.channels[tenant]
        try:
            owned = await asyncio.wait_for(channel.data("GET", KB_COLLECTION), timeout=5)
        except (ProviderError, TimeoutError, ValueError):
            return None
        if not isinstance(owned, list):
            return None
        try:
            shared = await asyncio.wait_for(channel.data("GET", "/shared-knowledge-bases"), timeout=5)
        except (ProviderError, TimeoutError, ValueError):
            shared = []
        return owned, shared if isinstance(shared, list) else []

    async def _refresh(self, generation: int | None = None) -> None:
        async with self.lock:
            if generation is None and monotonic() < self.expires:
                return
            if generation is not None and generation != self.generation:
                return
            listings = dict(zip(self.channels, await asyncio.gather(
                *(self._list_channel(tenant) for tenant in self.channels))))
            self.unavailable = {tenant for tenant, result in listings.items() if result is None}
            catalog = {kb: entry for kb, entry in self.catalog.items() if entry[0] in self.unavailable}
            owner_channels = {tenant: tenant for tenant in self.channels if tenant != "default"}
            for tenant, result in listings.items():
                if result is None:
                    continue
                for row in result[0]:
                    owner = str(row.get("tenant_id") or tenant)
                    if tenant == "default":
                        owner_channels.setdefault(owner, tenant)
                    if owner_channels.get(owner) == tenant and row.get("id"):
                        catalog[row["id"]] = (tenant, row)
            for result in listings.values():
                if result is None:
                    continue
                for share in result[1]:
                    row = share.get("knowledge_base") or share
                    owner = owner_channels.get(str(row.get("tenant_id") or share.get("source_tenant_id") or ""))
                    if owner and row.get("id"):
                        catalog.setdefault(row["id"], (owner, row))
            self.catalog = catalog
            self.expires = monotonic() + self.ttl
            self.generation += 1

    async def _entries(self, ids: list[str]) -> dict[str, tuple[str, dict]]:
        generation = self.generation
        await self._refresh()
        if any(kb not in self.catalog for kb in ids):
            await self._refresh(generation)
        return {kb: self.catalog[kb] for kb in ids if kb in self.catalog}

    async def list_catalog(self, ids: list[str] | None = None, *, refresh: bool = False) -> list[dict]:
        if ids:
            entries = await self._entries(ids)
        else:
            await self._refresh(self.generation if refresh else None)
            entries = self.catalog
        if len(self.unavailable) == len(self.channels):
            raise ProviderError(502, "backend_unavailable", "没有可用的 WeKnora 通道")
        return [row for tenant, row in entries.values() if tenant not in self.unavailable]

    async def _kb_channel(self, kb: str) -> str:
        entry = (await self._entries([kb])).get(kb)
        if entry is None:
            raise not_found("知识库")
        return entry[0]

    def _remember(self, doc: str, kb: str) -> None:
        self.documents[doc] = kb
        self.documents.move_to_end(doc)
        if len(self.documents) > DOC_CACHE_SIZE:
            self.documents.popitem(last=False)

    async def _send(self, tenant: str, method: str, path: str, *, pool: str = "main", **kwargs: Any) -> httpx.Response:
        try:
            return await self.channels[tenant].send(method, path, pool=pool, **kwargs)
        except UpstreamError as error:
            if error.upstream_status == 401:
                # A rejected model credential does not invalidate the workspace channel.
                if not (path == "/knowledge-search" and is_model_failure(error, search=True)):
                    self.unavailable.add(tenant)
            raise error

    async def _document(self, doc: str, *, pool: str = "main") -> tuple[str, httpx.Response]:
        path = f"/knowledge/{segment(doc)}"
        await self._refresh()
        tenants = sorted(self.channels, key=self.unavailable.__contains__)
        while tenants:
            tenant = tenants.pop(0)
            try:
                response = await self._send(tenant, "GET", path, pool=pool)
            except UpstreamError as error:
                if error.upstream_status in (401, 403, 404):
                    continue
                raise
            row = response.json().get("data") or {}
            kb = row.get("knowledge_base_id")
            if not kb:
                continue
            owner = await self._kb_channel(kb)
            if owner != tenant:
                if owner in tenants:
                    tenants.remove(owner)
                    tenants.insert(0, owner)
                continue
            self._remember(doc, kb)
            return owner, response
        raise not_found("文档")

    async def send(
        self, method: str, path: str, *, stream: bool = False, pool: str = "main", **kwargs: Any
    ) -> httpx.Response:
        kb_path, doc_path = KB_PATH.match(path), DOC_PATH.match(path)
        kb = unquote(kb_path[1]) if kb_path else None
        doc = unquote(doc_path[2]) if doc_path else None
        if kb:
            tenant = await self._kb_channel(kb)
        elif doc:
            known = self.documents.get(doc)
            if known:
                try:
                    tenant = await self._kb_channel(known)
                    self.documents.move_to_end(doc)
                except ProviderError as error:
                    if error.status != 404:
                        raise
                    self.documents.pop(doc, None)
                    tenant, _ = await self._document(doc, pool=pool)
            else:
                tenant, response = await self._document(doc, pool=pool)
                is_plain_doc_get = method == "GET" and doc_path[0] == path and doc_path[1] == "knowledge"
                if is_plain_doc_get and not kwargs and not stream:
                    return response
        else:
            tenant = self.create_name if path == KB_COLLECTION and method == "POST" else self.default_name
            tenant = tenant or self.create_name
            if tenant is None:
                raise ProviderError(500, "misconfigured", "请配置 WeKnora 默认通道")
        try:
            response = await self._send(tenant, method, path, stream=stream, pool=pool, **kwargs)
        except UpstreamError as error:
            if error.upstream_status == 404:
                if kb and path == f"{KB_COLLECTION}/{segment(kb)}":
                    self.catalog.pop(kb, None)
                    self.expires = 0
                if doc:
                    self.documents.pop(doc, None)
            raise
        if method == "DELETE":
            if kb:
                self.catalog.pop(kb, None)
                self.expires = 0
            if doc:
                self.documents.pop(doc, None)
        return response

    async def _search(self, path: str, body: dict, *, pool: str = "main", **kwargs: Any) -> dict:
        groups: dict[str, list[str]] = {}
        for kb, (tenant, _) in (await self._entries(body["knowledge_base_ids"])).items():
            if tenant not in self.unavailable:
                groups.setdefault(tenant, []).append(kb)

        async def fetch(tenant: str, kbs: list[str]) -> list:
            try:
                response = await self._send(
                    tenant, "POST", path, pool=pool, json={**body, "knowledge_base_ids": kbs}, **kwargs
                )
            except UpstreamError as error:
                if error.upstream_status == 401 and tenant in self.unavailable:
                    return []
                raise
            if not response.content:
                return []
            return response.json().get("data") or []

        results = await asyncio.gather(*(fetch(tenant, kbs) for tenant, kbs in groups.items()))
        return {"success": True, "data": [row for batch in results for row in batch]}

    async def call(self, method: str, path: str, *, pool: str = "main", **kwargs: Any) -> Any:
        if method == "GET" and path == KB_COLLECTION:
            refresh = bool(kwargs.pop("refresh", False))
            return {"success": True, "data": await self.list_catalog(refresh=refresh)}
        if method == "POST" and path in SEARCH_PATHS:
            body = await self._search(path, kwargs.pop("json"), pool=pool, **kwargs)
        else:
            body = await super().call(method, path, pool=pool, **kwargs)
        data = body.get("data") if isinstance(body, dict) else None
        kb_path = KB_PATH.match(path)
        if data and method == "POST" and path == KB_COLLECTION:
            self.catalog[data["id"]] = (self.create_name, data)
            self.expires = 0
        is_doc_endpoint = bool(DOC_PATH.match(path) and path.startswith("/knowledge/"))
        is_kb_docs = bool(kb_path and path.startswith(f"{KB_COLLECTION}/{kb_path[1]}/knowledge"))
        tracks_docs = path == "/knowledge-search" or is_doc_endpoint or is_kb_docs
        if data and tracks_docs:
            for row in data if isinstance(data, list) else [data]:
                if not isinstance(row, dict):
                    continue
                kb = row.get("knowledge_base_id") or (unquote(kb_path[1]) if kb_path else None)
                doc = row.get("knowledge_id") if path == "/knowledge-search" else row.get("id")
                if doc and kb:
                    self._remember(doc, kb)
        return body

    async def health_report(self) -> tuple[int, dict]:
        async def available(channel: WeKnora) -> bool:
            try:
                await asyncio.wait_for(channel.call("GET", KB_COLLECTION, pool="probe"), timeout=5)
            except (ProviderError, TimeoutError):
                return False
            return True

        results = await asyncio.gather(*(available(channel) for channel in self.channels.values()))
        failed = [tenant for tenant, ok in zip(self.channels, results) if not ok]
        if self.unavailable != set(failed):
            self.expires = 0
        self.unavailable = set(failed)
        if not failed:
            return 200, {"status": "ok"}
        if any(results):
            return 200, {"status": "degraded", "unavailable_tenants": failed}
        return 503, {"status": "unavailable", "unavailable_tenants": failed}

    async def health(self) -> bool:
        status, _ = await self.health_report()
        return status == 200

    async def aclose(self) -> None:
        await asyncio.gather(*(channel.aclose() for channel in self.channels.values()))
