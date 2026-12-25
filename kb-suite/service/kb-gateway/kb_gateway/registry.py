"""Registered backends: capabilities, health, id routing and upstream calls."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from time import monotonic
from typing import Any

import httpx

from .config import BackendConfig, ConfigError, get_settings
from .request_context import enterprise_request, request_id

logger = logging.getLogger(__name__)

KB_LIST_TTL_S = 5.0
CONTRACT = "knowledge-provider/v1"
ENTERPRISE_PREFIXES = {"dap": "dap_", "weknora": "wk_", "ojw": "ojw_"}
ENTERPRISE_MANAGED = frozenset({"dap", "weknora"})
WRITE_FEATURES = frozenset({
    "kbs.write", "kbs.reprocess", "ingest.file", "ingest.text", "ingest.url", "documents.delete",
    "documents.reprocess", "documents.cancel", "wiki.write", "questions", "profile", "uploads",
    "actions", "settings", "folders.delete", "mineru.settings", "media.settings",
})
# what a backend declares about its v1.1 mechanisms; handed to the knowledge-base page as is
DECLARATIONS = ("actions", "views", "tab_labels", "hide_tabs", "settings_schema", "search_options_schema",
                "export_formats")


class UpstreamError(Exception):
    """A backend answered with an error or could not be reached."""

    def __init__(self, status: int, code: str, message: str, backend: str = "",
                 details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.backend = backend
        # other scalar fields of the backend's error object (e.g. existingDocId of a duplicate upload)
        self.details = details or {}


@dataclass
class Backend:
    config: BackendConfig
    client: httpx.AsyncClient
    capabilities: dict[str, Any] = field(default_factory=dict)
    healthy: bool = False
    last_error: str | None = None
    answered: bool = False
    enterprise: bool = False
    # names of its knowledge bases as last listed: lets a tool result name them while the backend is down
    kb_names: dict[str, str] = field(default_factory=dict)
    _list_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False, compare=False)
    _list_generation: int = field(default=0, init=False, repr=False, compare=False)
    _listed: tuple[float, list[dict]] | None = field(default=None, init=False, repr=False, compare=False)

    def forget_kb_list(self) -> None:
        self._list_generation += 1
        self._listed = None

    async def knowledge_bases(self) -> list[dict]:
        """Share only provider metadata. The caller applies its own access policy on every read."""
        if self.enterprise:
            entry = enterprise_request.get()
            if not entry or not entry.principal:
                raise UpstreamError(401, "auth", "missing enterprise context")
        async with self._list_lock:
            if self._listed is not None and self._listed[0] > monotonic():
                return copy.deepcopy(self._listed[1])
            generation = self._list_generation
            data = await self.json("GET", "/v1/kbs", timeout=get_settings().search_timeout_s)
            raw_items = (data or {}).get("items", [])
            if self.enterprise:
                items = [item for item in raw_items if isinstance(item.get("id"), str) and self.owns(item["id"])]
            else:
                items = raw_items
            if generation == self._list_generation and self.healthy:
                if not self.enterprise:
                    self.kb_names = {item["id"]: str(item.get("name") or item["id"]) for item in items}
                self._listed = (monotonic() + KB_LIST_TTL_S, copy.deepcopy(items))
            return copy.deepcopy(items)

    @property
    def id(self) -> str:
        return self.config.id

    @property
    def enterprise_managed(self) -> bool:
        return self.enterprise and self.id in ENTERPRISE_MANAGED

    @property
    def enterprise_da(self) -> bool:
        return self.enterprise and self.id == "dap"

    @property
    def type(self) -> str:
        return str((self.capabilities.get("provider") or {}).get("type") or "unknown")

    @property
    def features(self) -> frozenset[str]:
        declared = frozenset(self.capabilities.get("features") or ())
        if self.enterprise:
            declared = declared - {"settings", "media.settings", "mineru.settings", "tools.da"}
            if self.id == "ojw":
                declared = declared - {"documents.export", "documents.file", "documents.file.range"}
        return declared - WRITE_FEATURES if self.config.readonly else declared

    @property
    def visible(self) -> bool:
        """An optional backend that never answered is simply not deployed: not listed, not reported unavailable."""

        return self.answered or not self.config.optional

    def has(self, feature: str) -> bool:
        return feature in self.features

    def owns(self, item_id: str) -> bool:
        if self.enterprise:
            if not isinstance(item_id, str) or len(item_id) <= len(self.config.id_prefix):
                return False
            if any(c in item_id for c in "/,?#%\\") or not item_id.isprintable():
                return False
        return bool(self.config.id_prefix) and item_id.startswith(self.config.id_prefix)

    def summary(self) -> dict:
        return {
            "id": self.id,
            "label": self.config.label,
            "type": self.type,
            "default": self.config.default,
            "readonly": self.config.readonly,
            "healthy": self.healthy,
            "error": self.last_error,
            "features": sorted(self.features),
            "file_types": self.capabilities.get("file_types") or [],
            "limits": self.capabilities.get("limits") or {},
            "config_schema": self.capabilities.get("config_schema"),
            **{key: self.declared(key) for key in DECLARATIONS},
        }

    def declared(self, key: str) -> Any:
        """A v1.1 declaration (contract section 9); empty when the feature it belongs to is not offered."""

        value = self.capabilities.get(key)
        if key == "actions" and not self.has("actions"):
            return []
        if key == "settings_schema" and not self.has("settings"):
            return None
        if key == "search_options_schema" and not self.has("search.options"):
            return None
        if key in {"actions", "views", "export_formats", "hide_tabs"}:
            return value if isinstance(value, list) else []
        return value if isinstance(value, dict) else None

    def entry(self, key: str, entry_id: str, scope: str) -> dict | None:
        """The declared action or view with this id for this scope (``kb`` or ``document``)."""

        for item in self.declared(key):
            if isinstance(item, dict) and item.get("id") == entry_id and item.get("scope") == scope:
                return item
        return None

    def ref(self) -> dict:
        return {"id": self.id, "label": self.config.label, "type": self.type}

    def _headers(self, tools: bool, extra: dict | None) -> dict:
        headers = {} if self.enterprise else {"X-Tenant-Id": get_settings().tenant}
        credential = self.config.credential(tools=tools)
        if credential:
            headers["Authorization"] = f"Bearer {credential}"
        if extra:
            headers.update(extra)
        entry = enterprise_request.get() if self.enterprise else None
        if entry is not None and entry.principal:
            user = entry.principal.user
            headers.update({"X-Tenant-Id": user.tenant, "X-Group-Id": user.tenant,
                            "X-Request-Id": request_id.get()})
        return headers

    async def send(
        self,
        method: str,
        path: str,
        *,
        tools: bool = False,
        headers: dict | None = None,
        timeout: float | None = None,
        stream: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        _check_path(path)
        if self.enterprise and path != "/v1/capabilities":
            entry = enterprise_request.get()
            if not entry or not entry.principal:
                raise UpstreamError(401, "auth", "missing enterprise context")
            # Provider payloads never select the authenticated user or tenant.
            identity_fields = {"tenant_id", "group_id", "user_id"}
            for key in ("params", "json"):
                if isinstance(kwargs.get(key), dict):
                    kwargs[key] = {k: v for k, v in kwargs[key].items() if k not in identity_fields}
        request = self.client.build_request(
            method, path, headers=self._headers(tools, headers),
            timeout=timeout or get_settings().backend_timeout_s, **kwargs,
        )
        mutation = method.upper() not in {"GET", "HEAD", "OPTIONS"} and (
            path == "/v1/kbs" or path.startswith(("/v1/kbs/", "/v1/documents/", "/v1/uploads/", "/v1/jobs/"))
        )
        try:
            response = await self.client.send(request, stream=stream)
        except httpx.HTTPError as exc:
            if self.enterprise:
                raise UpstreamError(502, "backend_unavailable", "知识后端不可用", self.id) from None
            raise UpstreamError(502, "backend_unavailable", f"{self.config.label} 不可用：{exc}", self.id) from exc
        finally:
            if mutation:
                self.forget_kb_list()
        if response.status_code >= 400:
            if stream:
                await response.aread()
                await response.aclose()
            raise _upstream_error(self, response)
        return response

    async def json(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self.send(method, path, **kwargs)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    async def text(self, method: str, path: str, **kwargs: Any) -> str:
        response = await self.send(method, path, **kwargs)
        return response.text

    async def refresh(self) -> None:
        try:
            caps = await self.json("GET", "/v1/capabilities", timeout=10)
        except UpstreamError as exc:
            self.healthy, self.last_error = False, exc.message
            return
        except ValueError as exc:
            # e.g. a base_url that points at an HTML page: not a backend, but not fatal either
            self.healthy, self.last_error = False, f"capabilities 不是 JSON：{exc}"
            return
        self.answered = True
        problem = _check_capabilities(caps)
        if problem:
            self.healthy, self.last_error = False, problem
            logger.error("backend %s rejected: %s", self.id, problem)
            return
        self.capabilities, self.healthy, self.last_error = caps, True, None


def _check_path(path: str) -> None:
    """Paths are built from caller-supplied ids; query strings go in ``params``, never in ``path``.

    Dot segments or URL syntax in an id would reach other backend endpoints with the gateway's credential.
    """

    if any(c in path for c in "?#%\\") or any(seg in {"", ".", ".."} for seg in path.split("/")[1:]):
        raise UpstreamError(400, "bad_request", "ID 含有非法字符")


def _check_capabilities(caps: Any) -> str | None:
    if not isinstance(caps, dict) or caps.get("contract") != CONTRACT:
        return f"不是 {CONTRACT} 后端"
    if caps.get("role", "base") != "base":
        return "增强服务（role=enhancement）在 v1 中只预留了设计，gateway 暂不接入"
    return None


ERROR_DETAIL_KEYS = 10
_RESERVED_ERROR_KEYS = ("code", "message", "backend")


def _passed_detail(key: Any, value: Any) -> bool:
    """A field of a backend error object that reaches the caller: a scalar under a key of its own."""

    scalar = value is None or isinstance(value, (str, int, float, bool))
    return isinstance(key, str) and key not in _RESERVED_ERROR_KEYS and scalar


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_CREDENTIAL = re.compile(
    r"""(?i)(?:bearer|basic|\btoken)\s+["']?[^\s,;"':=：][^\s,;"']*"""
    r"""|(?<![a-z0-9])sk-[a-z0-9_.-]+|[a-f0-9]{32,}|eyJ[\w-]+\.[\w.-]+"""
    r"""|(?<![a-z0-9_])(?:[a-z0-9]+_)*(?<!invalid_)(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|"""
    r"""token|authorization|password|secret|密钥)"""
    r"""["']?\s*(?:provided\s*)?[:=：]\s*(?:(?:bearer|basic)\s+)?(?:"[^"]*"|'[^']*'|[^\s,;}]+)"""
)
_RESOURCE = re.compile(
    r"""(?i)https?://[^\s"'<>]+|/(?:knowledge|documents|chunks)/[^\s"'<>]+"""
    r"""|(?:existing)?(?:doc(?:ument)?|knowledge|chunk|文档)[_ -]?ids?"""
    r"""["']?\s*[:=：]?\s*(?:\[[^\]]*\]|["']?[\w.-]+)|wk_[\w-]+"""
    r"|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|(?:SSRF|WEKNORA)_[A-Z0-9_]+"
)
_ADDRESS = re.compile(
    r"(?i)(?:\[?::ffff:)?(?:\d{1,3}\.){3}\d{1,3}\]?(?::\d+)?"
    r"|\[?(?:(?:[a-f0-9]{1,4}:){0,6}[a-f0-9]{0,4}::[a-f0-9:]*|(?:[a-f0-9]{1,4}:){7}[a-f0-9]{1,4})\]?(?::\d+)?"
)


def _model_error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except (ValueError, RecursionError):
        return ""
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict) or error.get("code") != "model_error":
        return ""
    message = error.get("message")
    if not isinstance(message, str):
        return ""
    message = _CONTROL.sub(" ", message)
    for pattern in (_CREDENTIAL, _RESOURCE, _ADDRESS):
        message = pattern.sub("******", message)
    return message.strip()[:300]


def _upstream_error(backend: Backend, response: httpx.Response) -> UpstreamError:
    if backend.enterprise:
        # Upstream diagnostics can include names, IDs of duplicate documents, and raw backend messages.
        if response.status_code in (403, 404):
            return UpstreamError(404, "not_found", "资源不存在", backend.id)
        if response.status_code != 409:
            message = _model_error_message(response)
            if message:
                return UpstreamError(response.status_code, "model_error", message, backend.id)
        return UpstreamError(response.status_code, "backend_error", "知识后端未能完成此操作", backend.id)
    code, message, details = "backend_error", response.text[:500], {}
    try:
        err = response.json().get("error") or {}
        if isinstance(err, dict):
            code = err.get("code") or code
            message = err.get("message") or message
            details = {k: v for k, v in err.items() if _passed_detail(k, v)}
            details = dict(list(details.items())[:ERROR_DETAIL_KEYS])
        elif isinstance(err, str):
            message = err
    except (ValueError, AttributeError):
        pass
    return UpstreamError(response.status_code, code, message, backend.id, details)


class Registry:
    def __init__(self, backends: list[Backend]) -> None:
        self._all = backends
        self.backends = backends
        self.by_id = {b.id: b for b in backends}
        # where new knowledge bases go
        self.default = next(b for b in backends if b.config.default)
        # longest prefix first so "da2_" is not taken for "da_"
        self._prefixed = sorted((b for b in backends if b.config.id_prefix), key=lambda b: -len(b.config.id_prefix))
        # A removed backend's unprefixed ids must never be sent to another backend.
        self._unprefixed = next((b for b in backends if not b.config.id_prefix), None)
        self._task: asyncio.Task | None = None
        # called with each backend that has just become reachable (its first answer, or back after an outage)
        self.on_ready: list[Callable[[Backend], Awaitable[None]]] = []

    def enterprise_only(self) -> dict[str, str]:
        """No implicit fallthrough to the personal default or to an ungoverned provider."""
        selected = [b for b in self.backends if b.id in ENTERPRISE_PREFIXES]
        if not selected or any(b.config.id_prefix != ENTERPRISE_PREFIXES[b.id] for b in selected):
            raise ConfigError("enterprise requires registered backend prefixes dap_, wk_ or ojw_")
        managed = next((b for b in selected if b.id in ENTERPRISE_MANAGED), selected[0])
        default = next((b for b in selected if b.id == "dap"), managed)
        for backend in selected:
            backend.enterprise = True
            backend.config = replace(backend.config, authz=True, default=backend is default,
                                     readonly=backend.config.readonly or backend.id == "ojw")
            backend.kb_names.clear()
            backend.forget_kb_list()
        self.default = default
        self.backends = selected
        self.by_id = {b.id: b for b in selected}
        self._prefixed = selected
        self._unprefixed = None
        return {b.id: b.config.id_prefix for b in selected}

    @classmethod
    def from_configs(
        cls, configs: list[BackendConfig], transport: httpx.AsyncBaseTransport | None = None
    ) -> "Registry":
        backends = [
            Backend(c, httpx.AsyncClient(base_url=c.base_url, transport=transport, trust_env=False))
            for c in configs
        ]
        return cls(backends)

    def route(self, item_id: str) -> Backend:
        for backend in self._prefixed:
            if backend.owns(item_id):
                return backend
        if self._unprefixed is not None:
            return self._unprefixed
        raise UpstreamError(404, "not_found", "没有这个知识资源")

    def get(self, backend_id: str | None) -> Backend:
        if not backend_id:
            return self.default
        backend = self.by_id.get(backend_id)
        if backend is None:
            raise UpstreamError(404, "not_found", f"没有这个知识后端：{backend_id}")
        return backend

    def group(self, item_ids: list[str]) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for item_id in item_ids:
            groups.setdefault(self.route(item_id).id, []).append(item_id)
        return groups

    def authz_ids(self, item_ids: Iterable[str]) -> set[str]:
        return {item_id for item_id in item_ids if self.route(item_id).config.authz}

    def healthy(self) -> list[Backend]:
        return [b for b in self.backends if b.healthy]

    async def refresh(self) -> None:
        was = {b.id: b.healthy for b in self.backends}
        await asyncio.gather(*(b.refresh() for b in self.backends))
        for backend in self.backends:
            if was[backend.id] != backend.healthy:
                backend.forget_kb_list()
        ready = [b for b in self.backends if b.healthy and not was[b.id]]
        for listener in self.on_ready:
            await asyncio.gather(*(listener(b) for b in ready))

    async def _loop(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await self.refresh()
            except Exception:  # the loop is the only thing that ever marks a backend healthy again
                logger.exception("backend refresh failed")

    def start(self, interval: float) -> None:
        self._task = asyncio.create_task(self._loop(interval), name="kb-gateway-refresh")

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
        await asyncio.gather(*(b.client.aclose() for b in self._all), return_exceptions=True)


def require(backend: Backend, feature: str | None = None) -> None:
    """``feature=None`` checks only health: core operations every backend implements."""

    if not backend.healthy:
        raise UpstreamError(
            503, "backend_unavailable", f"{backend.config.label} 当前不可用：{backend.last_error}", backend.id
        )
    if feature and not backend.has(feature):
        raise UpstreamError(501, "unsupported", f"{backend.config.label} 不支持此操作（{feature}）", backend.id)
