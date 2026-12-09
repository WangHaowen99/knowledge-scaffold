"""DeepAnalyzeHarness: HarnessProtocol 1.0 over DA-java's /api/agents HTTP+SSE.

DA endpoints used (all need X-Engine-Secret, X-Da-Tenant-Id, X-Da-Session-Id):

* ``GET  /ready``                  readiness probe when a cycle starts
* ``POST /run-stream``             one protocol Turn (SSE, ``id:`` on every event)
* ``GET  /stream/{taskId}``        reconnect with ``Last-Event-ID``
* ``GET  /status/{taskId}``        fallback when a stream ends without ``done``
* ``POST /answer/{taskId}``        reply to ``ask_user`` (question or permission)
* ``POST /inject/{taskId}``        steer the running task
* ``POST /cancel/{taskId}``        graceful abort
* ``GET  /api/sessions/{sessionId}/output/{fileName}``  a file ``push_file``
  delivered (the ``downloadUrl`` of its result), fetched into the host's
  working directory; engines without that route keep the file to themselves
"""

from __future__ import annotations

import asyncio
import filecmp
import hashlib
import json
import logging
import mimetypes
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Sequence
from urllib.parse import quote, urlsplit

import httpx
from openjiuwen.harness_protocol import (
    AbortMode,
    CheckpointReason,
    HarnessCapability,
    HarnessCard,
    HarnessContext,
    HarnessInput,
    HostCapability,
    InteractionResponseStatus,
    ItemEventKind,
    ItemLifecycleEvent,
    McpServerConfig,
    McpTransport,
    ModelOption,
    ModelSelection,
    ResumePolicy,
    ToolApprovalDecision,
    ToolApprovalRequest,
    TurnError,
    TurnEventKind,
    TurnResult,
    UserInputRequest,
)
from openjiuwen.harness_providers.base import (
    PendingTurn,
    ProviderStartupError,
    SerializedTurnHarness,
    TurnTiming,
)

from .bridge import McpBridge, passthrough
from .config import DeepAnalyzeConfig
from .mapping import DaItemTracker, DaTurnState, FileFetch, json_safe
from .trust import DELEGATION_HEADER, TrustFailed, TurnIdentity, gateway_base

logger = logging.getLogger(__name__)

VERSION = "0.2.0"
API = "/api/agents"
PERMISSION_KIND = "permission_confirm"
ALLOW_ANSWER = "允许"
DENY_ANSWER = "拒绝"
# Appended to a host-supplied role prompt (a team member): DA's file tools act
# on the engine's own workspace, which nobody on the host side can read.
REMOTE_RUNTIME_NOTE = (
    "【运行环境】你运行在远端的 {engine} 引擎上：你的文件读写工具操作的是引擎自己的工作区，"
    "宿主和其他成员都看不到。需要交付的结果请直接写进消息正文（例如 send_message）或最终回复，不要只写成文件。"
)

DEEPANALYZE_CARD = HarnessCard(
    name="deepanalyze",
    implementation_version=VERSION,
    capabilities=frozenset({
        HarnessCapability.GRACEFUL_ABORT,
        HarnessCapability.STEER,
        HarnessCapability.CHECKPOINT,
        # stdio servers are bridged to DA over streamable HTTP (see bridge.py)
        HarnessCapability.MCP_TOOLS,
        HarnessCapability.DYNAMIC_MCP,
        HarnessCapability.ENDPOINT_MODELS,
        HarnessCapability.MODEL_SELECTION,
    }),
    optional_host_capabilities=frozenset({
        HostCapability.USER_INPUT,
        HostCapability.TOOL_APPROVAL,
        HostCapability.CHECKPOINT_SINK,
        HostCapability.MCP_SERVERS,
    }),
)


class _StreamBroken(Exception):
    """The SSE connection ended or stalled before ``done``."""


class _FileRefused(Exception):
    """A pushed file was not fetched (engine refused it, or it is over the size cap)."""


def _local_file_name(name: str) -> str | None:
    """The last path segment of an engine-supplied file name, without control characters."""

    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if ch >= " " and ch != "\x7f").strip()
    return None if base in ("", ".", "..") else base


def _link_or_copy(source: Path, target: Path) -> None:
    """Create ``target`` with ``source``'s bytes; FileExistsError when the name is taken."""

    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError:  # no hard links on this file system
        with source.open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)


def _publish(part: Path, directory: Path, name: str) -> Path:
    """Name a downloaded file without overwriting anything: ``a.pdf``, ``a (1).pdf`` ...

    A regular file with the same bytes already under a candidate name is reused.
    """

    stem, ext = os.path.splitext(name)
    for index in range(1000):
        candidate = directory / (name if index == 0 else f"{stem} ({index}){ext}")
        try:
            _link_or_copy(part, candidate)
            return candidate
        except FileExistsError:
            if candidate.is_file() and not candidate.is_symlink() and filecmp.cmp(candidate, part, shallow=False):
                return candidate
    raise FileExistsError(name)


def _option_labels(options: Any) -> list[str]:
    """Choice labels from DA's options: plain strings, or ``{"label", "description"}`` objects."""

    labels = []
    for option in options or []:
        label = option.get("label") if isinstance(option, dict) else option
        if label is not None and str(label):
            labels.append(str(label))
    return labels


def _error(message: str, *, code: str, category: str, retryable: bool | None = None) -> TurnError:
    return TurnError(message=message[:500], code=code, category=category, retryable=retryable)


def _http_error(exc: httpx.HTTPStatusError, engine: str) -> TurnError:
    status = exc.response.status_code
    if status in (401, 403):
        return _error(f"{engine} rejected the engine secret", code=f"HTTP_{status}", category="auth_required")
    if status == 503:
        return _error(f"{engine} is busy", code="HTTP_503", category="rate_limited", retryable=True)
    return _error(f"{engine} HTTP {status}", code=f"HTTP_{status}", category="unknown")


class DeepAnalyzeHarness(SerializedTurnHarness):
    """Harness for an engine speaking DA-java's /api/agents (DeepAnalyze, or a compatible one)."""

    card = DEEPANALYZE_CARD
    engine_name = "DeepAnalyze"  # shown in errors and in the remote-runtime note

    def __init__(self, config: DeepAnalyzeConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__()
        self._config = config  # no network until start()
        self._transport = transport  # test seam
        self._http: httpx.AsyncClient | None = None
        self._tenant_id = ""
        self._kb_ids: tuple[str, ...] = ()
        self._explicit_session_kb_picks = False
        self._host_session_id = ""
        self._task_id: str | None = None
        self._last_event_id: str | None = None
        self._stream: httpx.Response | None = None
        self._abort_timer: asyncio.Task[None] | None = None
        self._task_started = asyncio.Event()
        self._bridge: McpBridge | None = None
        self._runtime_mcp: list[dict[str, Any]] = []
        self._mcp_fingerprint: str = ""
        self._model_config: dict[str, Any] = dict(config.model_config) if config.model_config else {}
        self._system_prompt = ""  # sent once, ahead of the first turn of a new DA session
        self._kb_catalog: tuple[float, tuple[str, ...]] | None = None
        self._items = DaItemTracker()  # workflow members, across turns
        self._files_dir: Path | None = None  # where pushed files land (host working directory)
        self._identity = TurnIdentity(
            actor=f"agent:{self.card.name}",
            principal=config.trust_principal,
            ticket=config.trust_ticket,
            trust_url=config.trust_url,
            gateway_url=gateway_base(config.kb_gateway_url, config.kb_catalog_url),
            service_key=config.getenv(config.kb_catalog_key_env) if config.kb_catalog_key_env else "",
            transport=transport,
        )

    # -- lifecycle -----------------------------------------------------------

    def _secret(self, context: HarnessContext) -> str:
        name = self._config.secret_env
        return context.env.get(name) or self._config.getenv(name)

    def _validate_context(self, context: HarnessContext) -> None:
        super()._validate_context(context)
        if not self._secret(context):
            raise ProviderStartupError(
                f"environment variable {self._config.secret_env} is not set",
                error=_error(
                    f"{self.engine_name} engine secret is missing", code="SECRET_MISSING", category="auth_required"
                ),
            )
        if not (self._config.tenant_id or str(context.metadata.get("tenant_id") or "")):
            raise ProviderStartupError(
                "no tenant_id in provider config or context metadata",
                error=_error(f"{self.engine_name} tenant is not configured", code="TENANT_MISSING", category="config"),
            )

    async def _open_session(self, context: HarnessContext) -> str | None:
        self._identity.adopt_ticket(str((context.env or {}).get("SWARM_TRUST_TICKET") or ""))
        self._tenant_id = self._config.tenant_id or str(context.metadata.get("tenant_id") or "")
        self._host_session_id = str(context.host_session_id or "")
        self._explicit_session_kb_picks = str(context.agent_id or "").startswith("external_harness:")
        meta_kbs = context.metadata.get("kb_ids")
        self._kb_ids = tuple(str(k) for k in meta_kbs) if isinstance(meta_kbs, (list, tuple)) else self._config.kb_ids
        restored = None
        if context.resume_policy is not ResumePolicy.NEW:
            restored = self._restored_checkpoint_data(context)
            if restored is None and context.resume_policy is ResumePolicy.REQUIRE_RESUME:
                raise ProviderStartupError(
                    "resume required but no deepanalyze checkpoint was supplied",
                    error=_error("no checkpoint to resume", code="NO_CHECKPOINT", category="config"),
                )
        session_key = str(context.host_session_id or "")
        if context.metadata.get("team_name") and context.metadata.get("role") == "external_cli":
            # Team members share the host session, but each expert must keep
            # its own engine history and in-flight run. Keep main-chat IDs stable.
            member_key = hashlib.sha256(str(context.agent_id).encode("utf-8")).hexdigest()[:20]
            session_key = f"{session_key}:member:{member_key}"
        session_id = str((restored or {}).get("da_session_id") or "") or (
            f"{self._tenant_id}:{self._config.session_prefix}{session_key}"
        )
        self._http = httpx.AsyncClient(
            base_url=self._config.base_url,
            headers={
                "X-Engine-Secret": self._secret(context),
                "X-Da-Tenant-Id": self._tenant_id,
                "X-Da-Session-Id": session_id,
            },
            timeout=httpx.Timeout(30.0, connect=self._config.connect_timeout_s),
            trust_env=False,
            transport=self._transport,
        )
        try:
            ready = await self._http.get("/ready")
        except httpx.HTTPError as exc:
            raise ProviderStartupError(
                f"{self.engine_name} unreachable: {type(exc).__name__}",
                error=_error(
                    f"{self.engine_name} is unreachable",
                    code=type(exc).__name__,
                    category="server_unavailable",
                    retryable=True,
                ),
            ) from exc
        if ready.status_code >= 400:
            raise ProviderStartupError(
                f"{self.engine_name} not ready (HTTP {ready.status_code})",
                error=_error(f"{self.engine_name} is not ready", code=f"HTTP_{ready.status_code}",
                             category="server_unavailable", retryable=True),
            )
        self._session_id = session_id
        cwd = context.cwd or self._config.cwd
        self._files_dir = Path(cwd).resolve() if cwd and Path(cwd).is_dir() else None
        prompt = "" if restored else (context.system_prompt or "").strip()
        self._system_prompt = f"{prompt}\n\n{REMOTE_RUNTIME_NOTE.format(engine=self.engine_name)}" if prompt else ""
        await self._mount_mcp_servers(context)
        await self._publish_checkpoint(self._checkpoint_data(), reason=CheckpointReason.SESSION_ACTIVATED)
        return session_id

    async def _mount_mcp_servers(self, context: HarnessContext) -> None:
        """Make the host's MCP servers reachable from DA for every task of this session."""
        await self.sync_mcp_servers(tuple(context.mcp_servers))

    @staticmethod
    def _servers_fingerprint(servers: Sequence[McpServerConfig]) -> str:
        digest = hashlib.sha256()
        for server in sorted(servers, key=lambda s: s.name):
            item = {
                "name": server.name,
                "transport": server.transport.value,
                "url": server.url,
                "command": list(server.command),
                "headers": sorted(server.headers.items()),
                "env": sorted(server.env.items()),
            }
            digest.update(json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8"))
        return digest.hexdigest()

    async def sync_mcp_servers(self, servers: Sequence[McpServerConfig]) -> None:
        """Replace the active session's MCP server set without restarting the engine."""
        servers_tuple = tuple(servers)
        fp = self._servers_fingerprint(servers_tuple)
        if fp == self._mcp_fingerprint and (self._runtime_mcp or not servers_tuple):
            return
        old_bridge, self._bridge = self._bridge, None
        if old_bridge is not None:
            await old_bridge.stop()
        mounted = [passthrough(s) for s in servers_tuple if s.transport is McpTransport.HTTP]
        stdio = [s for s in servers_tuple if s.transport is McpTransport.STDIO]
        for server in servers_tuple:
            if server.transport is McpTransport.IN_PROCESS:
                logger.warning("deepanalyze cannot reach in-process MCP server %s; skipped", server.name)
        if stdio and not self._config.mcp_bridge_host:
            logger.warning("no MCP bridge host configured; %s runs without MCP servers %s", self.engine_name,
                           ", ".join(s.name for s in stdio))
        elif stdio:
            self._bridge = McpBridge(stdio, advertise_host=self._config.mcp_bridge_host)
            try:
                mounted.extend(await self._bridge.start())
            except Exception as exc:
                self._bridge = None
                raise ProviderStartupError(
                    f"cannot bridge MCP servers to {self.engine_name}: {type(exc).__name__}: {exc}",
                    error=_error("MCP bridge failed to start", code="MCP_BRIDGE", category="config"),
                ) from exc
        self._runtime_mcp = [m.runtime_entry() for m in mounted]
        self._mcp_fingerprint = fp

    async def list_models(self) -> tuple[ModelOption, ...]:
        """Model discovery is owned by the host catalog."""
        return ()

    async def set_model(self, selection: ModelSelection) -> None:
        """Switch the runtime model/endpoint for subsequent turns without reconnecting."""
        updated = dict(self._model_config)
        if selection.model:
            updated["model"] = selection.model.strip()
        endpoint = getattr(selection, "endpoint", None)
        if endpoint is not None:
            if endpoint.api_base:
                updated["baseUrl"] = endpoint.api_base.strip().rstrip("/")
            if endpoint.api_key:
                updated["apiKey"] = endpoint.api_key.strip()
            if endpoint.provider:
                updated["provider"] = endpoint.provider.strip()
        if updated.get("model") and updated.get("baseUrl") and updated.get("apiKey"):
            updated.setdefault("provider", "openai")
            self._model_config = updated

    async def _close_session(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            await stream.aclose()
        bridge, self._bridge = self._bridge, None
        if bridge is not None:
            await bridge.stop()
        self._runtime_mcp = []
        self._mcp_fingerprint = ""
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()

    def _checkpoint_data(self) -> dict[str, Any]:
        return {
            "da_session_id": self._session_id,
            "tenant_id": self._tenant_id,
            "last_task_id": self._task_id,
            "last_event_id": self._last_event_id,
        }

    # -- turn ----------------------------------------------------------------

    async def _turn_kbs(self, turn: PendingTurn, delegation: str = "") -> list[str]:
        override = turn.content.metadata.get("kb_ids") if turn.content.metadata else None
        if isinstance(override, (list, tuple)):
            return [str(k) for k in override]
        picked = await self._picked_kbs()
        if picked:
            return picked
        if self._kb_ids:
            return list(self._kb_ids)
        # In Swarm's main task conversation (agent_id="external_harness:..."), the composer
        # exposes an explicit knowledge-base picker. When the user has not picked any knowledge
        # base for the session, do NOT fall back to the full tenant catalog — leave kbIds empty
        # so DA/LF hides its knowledge tools instead of querying unpicked knowledge bases.
        if self._explicit_session_kb_picks:
            return []
        return await self._catalog_kbs(delegation)

    async def _turn_delegation(self) -> str:
        """The user this turn runs for, bound to DA's session at kb-gateway ("" without Swarm trust)."""
        token = await self._identity.token(self._session_id)
        await self._identity.bind(self._session_id, token)
        return token

    async def _picked_kbs(self) -> list[str]:
        """The knowledge bases picked under the composer for this Swarm session; [] when none or unknown.

        kb-gateway keeps native picks; older sessions can fall back to onto-hub. A folder
        pick narrows to its knowledge base: DA scopes by knowledge base only.
        """
        if not self._host_session_id:
            return []
        gateway = gateway_base(self._config.kb_gateway_url, self._config.kb_catalog_url)
        if gateway:
            key_env = self._config.kb_catalog_key_env or "KBS_MCP_KEY"
            key = self._config.getenv(key_env)
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            try:
                token = await self._identity.token(self._host_session_id, audience="kb-gateway", scope="kb:read")
                if token:
                    headers[DELEGATION_HEADER] = token
                async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                    response = await client.get(
                        f"{gateway}/v1/sessions/{quote(self._host_session_id, safe='')}/knowledge-context", headers=headers)
                if response.status_code != 404:
                    response.raise_for_status()
                    kbs = response.json().get("kbs") or []
                    return list(dict.fromkeys(str(kb["kb_id"]) for kb in kbs if isinstance(kb, dict) and kb.get("kb_id")))
            except (TrustFailed, httpx.HTTPError, ValueError, AttributeError) as exc:
                logger.info("deepanalyze: no knowledge-base picks from gateway: %s", type(exc).__name__)
                return []
        hub = self._config.hub_url
        if not hub:
            return []
        key = self._config.getenv(self._config.hub_key_env)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            token = await self._identity.token(self._host_session_id, audience="onto-hub", scope="onto:read")
            if token:
                headers[DELEGATION_HEADER] = token
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                response = await client.get(f"{hub}/v1/sessions/{quote(self._host_session_id, safe='')}/context",
                                            headers=headers)
                response.raise_for_status()
                kbs = response.json().get("kbs") or []
        except (TrustFailed, httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.info("deepanalyze: no knowledge-base picks from onto-hub: %s", type(exc).__name__)
            return []
        return list(dict.fromkeys(str(kb["kb_id"]) for kb in kbs if isinstance(kb, dict) and kb.get("kb_id")))

    async def _catalog_kbs(self, delegation: str = "") -> list[str]:
        """Every knowledge base of the tenant (of the user, with a delegation), from the catalog (cached briefly)."""
        url = self._config.kb_catalog_url
        if not url:
            return []
        cached = self._kb_catalog
        if cached is not None and time.monotonic() - cached[0] < 30:
            return list(cached[1])
        key_env = self._config.kb_catalog_key_env
        headers = {"Authorization": f"Bearer {self._config.getenv(key_env)}"} if key_env else {}
        if delegation:
            headers[DELEGATION_HEADER] = delegation
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                response = await client.get(url, headers=headers)
                response.raise_for_status()
                ids = tuple(str(kb["id"]) for kb in response.json().get("items", []) if kb.get("id"))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            logger.warning("deepanalyze knowledge-base catalog unavailable: %s", type(exc).__name__)
            return list(cached[1]) if cached else []
        self._kb_catalog = (time.monotonic(), ids)
        return list(ids)

    @staticmethod
    def _text(content: HarnessInput) -> str:
        value = content.content
        if isinstance(value, str):
            return value
        return json.dumps(json_safe(value), ensure_ascii=False)

    async def _events(self, response: httpx.Response) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        event, data_lines, event_id = "message", [], None
        async for line in response.aiter_lines():
            if line == "":
                if data_lines:
                    if event_id:
                        self._last_event_id = event_id
                    raw = "\n".join(data_lines)
                    try:
                        data = json.loads(raw)
                    except ValueError:
                        data = {"raw": raw}
                    yield event, data if isinstance(data, dict) else {"value": data}
                event, data_lines, event_id = "message", [], None
                continue
            if line.startswith(":"):
                continue
            key, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if key == "event":
                event = value
            elif key == "data":
                data_lines.append(value)
            elif key == "id":
                event_id = value

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError(f"{self.engine_name} harness is not started")
        return self._http

    def _stream_timeout(self) -> httpx.Timeout:
        return httpx.Timeout(self._config.read_idle_timeout_s, connect=self._config.connect_timeout_s)

    async def _open_run(self, turn: PendingTurn, text: str) -> httpx.Response:
        http = self._client()
        delegation = await self._turn_delegation()
        body: dict[str, Any] = {
            "sessionId": self._session_id,
            "input": text,
            "scope": {"kbIds": await self._turn_kbs(turn, delegation)},
        }
        if self._runtime_mcp or self._model_config:
            runtime_cfg: dict[str, Any] = {
                "version": 1,
                "tenantId": self._tenant_id,
                "sessionId": self._session_id,
            }
            if self._runtime_mcp:
                runtime_cfg["mcpServers"] = self._runtime_mcp
            if self._model_config:
                runtime_cfg["modelConfig"] = dict(self._model_config)
            body["runtimeConfig"] = runtime_cfg
        if self._config.agent_type:
            body["agentType"] = self._config.agent_type
        if self._config.max_turns:
            body["maxTurns"] = self._config.max_turns
        request = http.build_request(
            "POST", f"{API}/run-stream", json=body,
            headers={"Accept": "text/event-stream"}, timeout=self._stream_timeout(),
        )
        response = await http.send(request, stream=True)
        if response.status_code >= 400:
            await response.aread()
            response.raise_for_status()
        return response

    async def _open_reconnect(self) -> httpx.Response:
        http = self._client()
        if not self._task_id:
            raise RuntimeError(f"no {self.engine_name} task to reconnect to")
        headers = {"Accept": "text/event-stream"}
        if self._last_event_id:
            headers["Last-Event-ID"] = self._last_event_id
        request = http.build_request(
            "GET", f"{API}/stream/{self._task_id}", headers=headers, timeout=self._stream_timeout(),
        )
        response = await http.send(request, stream=True)
        if response.status_code >= 400:
            await response.aread()
            response.raise_for_status()
        return response

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnEventKind, TurnResult]:
        timing = TurnTiming()
        text = self._text(turn.content)
        if self._system_prompt:
            # DA takes no system prompt per request; the host's (e.g. a team
            # member's role and team-tool instructions) leads the first input.
            text = f"{self._system_prompt}\n\n---\n\n{text}"
            self._system_prompt = ""
        deadline = time.monotonic() + self._config.busy_retry_s
        while True:
            kind, result, state = await self._run_task(turn, text, timing)
            busy = (
                kind is TurnEventKind.FAILED and result.error is not None and result.error.code == "ENGINE_BUSY"
                and not state.answer and state.tool_calls == 0 and state.asks == 0
            )
            if not busy or turn.abort_requested or time.monotonic() >= deadline:
                return kind, result
            logger.info("deepanalyze conversation busy, retrying turn %s", turn.turn_id)
            await asyncio.sleep(self._config.busy_poll_s)

    async def _run_task(
        self, turn: PendingTurn, text: str, timing: TurnTiming,
    ) -> tuple[TurnEventKind, TurnResult, DaTurnState]:
        """One DA task for this turn: run-stream, reconnects, interactions."""

        state = DaTurnState(user_text=text, engine=self.engine_name, items=self._items)
        self._task_id = None
        self._last_event_id = None
        self._task_started.clear()
        attempts = 0

        def finish(**kwargs: Any) -> tuple[TurnEventKind, TurnResult, DaTurnState]:
            kind, result = state.result(
                started_at=timing.started_at, started_monotonic=timing.started_monotonic, **kwargs,
            )
            return kind, result, state

        try:
            response = await self._open_run(turn, text)
        except TrustFailed as exc:
            return finish(failure=_error(str(exc), code="TRUST_REFUSED", category="auth_required"))
        except httpx.HTTPStatusError as exc:
            return finish(failure=_http_error(exc, self.engine_name))
        except httpx.HTTPError as exc:
            if turn.abort_requested:
                return finish(aborted=not turn.stop_requested, stopped=turn.stop_requested)
            return finish(failure=_error(f"{self.engine_name} request failed: {type(exc).__name__}",
                                         code=type(exc).__name__, category="server_unavailable", retryable=True))

        while True:
            self._stream = response
            try:
                async for name, data in self._events(response):
                    attempts = 0
                    if name == "start" and data.get("taskId"):
                        self._task_id = str(data["taskId"])
                        self._task_started.set()
                        if turn.abort_requested:
                            await self._cancel_task()  # abort arrived before the task id
                    if name == "ask_user":
                        if not await self._handle_ask(turn, state, data):
                            await self._cancel_task()
                        continue
                    for mapped in state.consume(name, data):
                        payload = mapped.payload
                        if isinstance(payload, FileFetch):
                            payload = await self._deliver_file(turn, payload)
                            if payload is None:
                                continue
                        await self._emit(payload, turn=turn, item_id=mapped.item_id)
                    if name == "done":
                        break
                if state.status is None:
                    raise _StreamBroken("stream closed before done")
            except Exception as exc:  # noqa: BLE001 - every stream failure takes the same path
                await response.aclose()
                if turn.abort_requested:
                    return finish(aborted=not turn.stop_requested, stopped=turn.stop_requested)
                if not isinstance(exc, (httpx.HTTPError, httpx.StreamError, _StreamBroken)):
                    raise
                logger.info("deepanalyze stream interrupted (%s), task=%s", type(exc).__name__, self._task_id)
                status = await self._task_status()
                if status in {"completed", "failed", "cancelled"}:
                    state.status = state.status or status
                    break
                reconnected = await self._reconnect(attempts)
                if reconnected is None:
                    return finish(failure=_error(f"{self.engine_name} stream lost: {type(exc).__name__}",
                                                 code="STREAM_LOST", category="network_timeout", retryable=True))
                attempts, response = reconnected
                continue
            finally:
                if self._stream is response:
                    self._stream = None
            await response.aclose()
            break

        if self._abort_timer is not None:
            self._abort_timer.cancel()
            self._abort_timer = None
        await self._publish_checkpoint(self._checkpoint_data(), reason=CheckpointReason.TURN_COMPLETED)
        return finish(aborted=turn.abort_requested and state.status != "completed" and not turn.stop_requested,
                      stopped=turn.stop_requested and state.status != "completed")

    async def _reconnect(self, attempts: int) -> tuple[int, httpx.Response] | None:
        """Reopen the task stream from the last event id, with backoff."""

        while self._task_id and attempts < self._config.reconnect_max_attempts:
            attempts += 1
            await asyncio.sleep(self._config.reconnect_backoff_s * attempts)
            try:
                return attempts, await self._open_reconnect()
            except httpx.HTTPError:
                logger.info("deepanalyze reconnect attempt %s failed", attempts)
        return None

    async def _task_status(self) -> str | None:
        if self._http is None or not self._task_id:
            return None
        try:
            resp = await self._http.get(f"{API}/status/{self._task_id}")
            if resp.status_code >= 400:
                return None
            return str(resp.json().get("status") or "") or None
        except (httpx.HTTPError, ValueError):
            return None

    # -- pushed files --------------------------------------------------------

    def _engine_url(self, url: str) -> str | None:
        """``url`` if it points at this engine (the client sends the engine secret), else None."""

        parts = urlsplit(url)
        if parts.scheme or parts.netloc:
            base = urlsplit(self._config.base_url)
            return url if (parts.scheme, parts.netloc) == (base.scheme, base.netloc) else None
        if not parts.path.startswith("/") or parts.path.startswith("//"):
            return None
        return parts.path + (f"?{parts.query}" if parts.query else "")

    async def _deliver_file(self, turn: PendingTurn, fetch: FileFetch) -> ItemLifecycleEvent | None:
        """Fetch a pushed file into the working directory; the ``file`` item, or None (logged) when it stays on DA."""

        directory = self._files_dir
        if directory is None or turn.abort_requested:
            return None
        url, name = self._engine_url(fetch.download_url), _local_file_name(fetch.file_name)
        if url is None or name is None:
            logger.warning("deepanalyze pushed file not fetched: unusable name or download URL")
            return None
        part = directory / f".{name}.{uuid.uuid4().hex}.part"
        try:
            size, content_type = await self._download(url, part)
            path = await asyncio.to_thread(_publish, part, directory, name)
        except _FileRefused as exc:
            logger.warning("deepanalyze pushed file %s not fetched: %s", name, exc)
            return None
        except Exception as exc:  # noqa: BLE001 - a file DA could not hand over must not fail the turn
            logger.warning("deepanalyze pushed file %s not fetched: %s", name, type(exc).__name__)
            return None
        finally:
            part.unlink(missing_ok=True)
        mime = fetch.mime_type or content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return ItemLifecycleEvent(kind=ItemEventKind.COMPLETED, item_type="file", data={
            "path": str(path), "name": path.name, "size": size, "mime_type": mime, "title": fetch.title,
        })

    async def _download(self, url: str, part: Path) -> tuple[int, str]:
        http = self._client()
        limit = self._config.max_file_bytes
        response = await http.send(http.build_request("GET", url, timeout=self._stream_timeout()), stream=True)
        try:
            if response.status_code == 404:
                raise _FileRefused("HTTP 404 (engine without the session output download route?)")
            if response.status_code >= 400:
                raise _FileRefused(f"HTTP {response.status_code}")
            declared = response.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > limit:
                raise _FileRefused(f"larger than {limit} bytes")
            size = 0
            with part.open("xb") as out:
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise _FileRefused(f"larger than {limit} bytes")
                    out.write(chunk)
            return size, response.headers.get("content-type", "").split(";")[0].strip()
        finally:
            await response.aclose()

    # -- interactions --------------------------------------------------------

    async def _post(self, path: str, body: dict[str, Any] | None = None) -> bool:
        if self._http is None:
            return False
        try:
            resp = await self._http.post(path, json=body or {})
        except httpx.HTTPError:
            logger.warning("deepanalyze %s failed", path, exc_info=True)
            return False
        if resp.status_code >= 400:
            logger.warning("deepanalyze %s -> HTTP %s", path, resp.status_code)
            return False
        return True

    async def _answer(self, state: DaTurnState, answer: str, tool_call_id: Any) -> bool:
        body: dict[str, Any] = {"answer": answer}
        if tool_call_id:
            body["toolCallId"] = str(tool_call_id)
        ok = await self._post(f"{API}/answer/{state.task_id}", body)
        if ok:
            state.seg += 1  # DA restarts tool numbering for the resumed segment
        return ok

    async def _handle_ask(self, turn: PendingTurn, state: DaTurnState, data: dict[str, Any]) -> bool:
        """Route a DA interrupt to the host; False means the task should be cancelled."""

        state.asks += 1
        question = str(data.get("question") or "")
        options = _option_labels(data.get("options"))
        asked = [q for q in (data.get("questions") or []) if isinstance(q, dict) and str(q.get("question") or "")]
        if len(asked) > 1:
            # several questions in one card: list each with its own choices, the user answers them by number
            question = "\n".join(
                f"{i}. {q['question']}" + (f"（可选：{'、'.join(_option_labels(q.get('options')))}）"
                                           if _option_labels(q.get("options")) else "")
                for i, q in enumerate(asked, start=1)) + "\n请按序号逐个回答。"
            options = []
        tool_call_id = data.get("toolCallId")
        request_id = f"{state.task_id}:{state.seg}:ask:{state.asks}"
        caps = self._context.host_capabilities if self._context else frozenset()
        if data.get("kind") == PERMISSION_KIND:
            if self._is_host_tool(str(data.get("toolName") or "")):
                # The host mounted this MCP server for DA itself (e.g. a team's
                # coordination tools); DA's default policy still asks, but there
                # is nothing for the host to approve about its own tools.
                return await self._answer(state, ALLOW_ANSWER, tool_call_id)
            if HostCapability.TOOL_APPROVAL in caps and self._has_host_interactions():
                tool_name = str(data.get("toolName") or "unknown")
                arguments = data.get("arguments") or data.get("input") or state.pending_arguments(tool_name)
                response = await self._request_interaction(ToolApprovalRequest(
                    request_id=request_id,
                    call_id=str(tool_call_id or request_id),
                    tool_name=tool_name,
                    arguments=json_safe(arguments if isinstance(arguments, dict) else {"value": arguments}),
                    provider_session_id=self._session_id,
                    turn_id=turn.turn_id,
                    title=question or None,
                ))
                if response is None or response.decision is ToolApprovalDecision.ABORT:
                    return False
                allow = response.decision in (ToolApprovalDecision.ALLOW, ToolApprovalDecision.ALLOW_FOR_SESSION)
                return await self._answer(state, ALLOW_ANSWER if allow else DENY_ANSWER, tool_call_id)
            # No approval channel: never grant on the user's behalf.
            return await self._answer(state, DENY_ANSWER, tool_call_id)
        if HostCapability.USER_INPUT in caps and self._has_host_interactions():
            response = await self._request_interaction(UserInputRequest(
                request_id=request_id,
                prompt=question,
                provider_session_id=self._session_id,
                turn_id=turn.turn_id,
                choices=tuple(options),
            ))
            if response is None or response.status is not InteractionResponseStatus.COMPLETED:
                return False
            content = response.content
            answer = content if isinstance(content, str) else json.dumps(json_safe(content), ensure_ascii=False)
            return await self._answer(state, answer, tool_call_id)
        return await self._answer(state, self._config.unanswered_reply, tool_call_id)

    def _is_host_tool(self, tool_name: str) -> bool:
        """DA exposes runtime MCP tools as ``mcp_<serverName>_<tool>``."""
        return any(tool_name.startswith(f"mcp_{entry['serverName']}_") for entry in self._runtime_mcp)

    async def _cancel_task(self) -> None:
        if self._task_id:
            await self._post(f"{API}/cancel/{self._task_id}")

    # -- commands ------------------------------------------------------------

    async def _steer(self, turn: PendingTurn, content: HarnessInput, *, message_id: str | None = None) -> None:
        # message_id: newer openjiuwen hands over the receipt's id; DA's inject
        # API has nowhere to carry it.
        _ = turn, message_id
        if not self._task_id:
            # STEER may arrive right after STARTED, before DA has sent its task id.
            try:
                await asyncio.wait_for(self._task_started.wait(), timeout=30)
            except asyncio.TimeoutError as exc:
                raise RuntimeError(f"{self.engine_name} task did not start in time for steering") from exc
        if not await self._post(f"{API}/inject/{self._task_id}", {"message": self._text(content)}):
            raise RuntimeError(f"{self.engine_name} rejected the steering input")

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        _ = turn, mode
        await self._cancel_task()

        async def _deadline() -> None:
            await asyncio.sleep(self._config.abort_wait_s)
            stream = self._stream
            if stream is not None:
                await stream.aclose()

        if self._abort_timer is None or self._abort_timer.done():
            self._abort_timer = asyncio.create_task(_deadline(), name="deepanalyze_abort_deadline")
