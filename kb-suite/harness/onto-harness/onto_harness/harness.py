"""OntoHubHarness: HarnessProtocol 1.0 over onto-hub runs (contract ontology-agent/v1).

onto-hub endpoints used (``Authorization: Bearer <ONTOHUB_AGENT_KEY>``, plus
``X-Delegation-Token`` when Swarm trust is on):

* ``POST /v1/runs``                  one protocol turn: ``{session_id, agent, message, turn, instructions?}``
* ``PUT  /v1/sessions/{id}/context``  only for an RSI evaluation case (``metadata.rsi``): the case's
                                      ``metadata.session_context`` (package, knowledge bases) before the first run
* ``GET  /v1/runs/{id}/events``      the run's SSE (``?after=<seq>`` to resume)
* ``POST /v1/runs/{id}/steer``       text the user adds while the run goes on
* ``POST /v1/runs/{id}/cancel``      interrupt
* a run's ``artifact`` links          package versions, fetched into the working directory

The Swarm session id is the run's ``session_id``: the knowledge bases, package
and data sources the user picked for this session live in onto-hub under it.
The agent itself runs behind onto-hub; this harness only translates.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import mimetypes
import os
import re
import uuid
from pathlib import Path
from collections.abc import Mapping
from typing import Any, AsyncIterator
from urllib.parse import quote, urljoin, urlsplit

import httpx
from openjiuwen.harness_protocol import (
    AbortMode,
    HarnessCapability,
    HarnessCard,
    HarnessContext,
    HarnessInput,
    ItemEventKind,
    ItemLifecycleEvent,
    TurnError,
    TurnEventKind,
    TurnResult,
    json_value_to_builtin,
)
from openjiuwen.harness_providers.base import (
    PendingTurn,
    ProviderStartupError,
    SerializedTurnHarness,
    TurnTiming,
)

from .config import OntoHarnessConfig
from .mapping import ArtifactFetch, Mapped, RunTurnState, json_safe
from .trust import DELEGATION_HEADER, TrustFailed, TurnIdentity

logger = logging.getLogger(__name__)

VERSION = "0.1.0"
RUNS_PATH = "v1/runs"
SESSIONS_PATH = "v1/sessions"
_CONTEXT_KEYS = ("kbs", "package", "connectors")
# how long stopping the harness waits for onto-hub to take the cancel of a run still going
STOP_CANCEL_TIMEOUT_S = 5.0
_UNSAFE_NAME = re.compile(r"[\\/:*?\"<>|\x00-\x1f\x7f]+")


def _card(name: str) -> HarnessCard:
    return HarnessCard(
        name=name,
        implementation_version=VERSION,
        capabilities=frozenset({HarnessCapability.GRACEFUL_ABORT, HarnessCapability.STEER}),
    )


def _error(message: str, *, code: str, category: str, retryable: bool | None = None) -> TurnError:
    return TurnError(message=message[:500], code=code, category=category, retryable=retryable)


def _http_error(exc: httpx.HTTPStatusError) -> TurnError:
    status = exc.response.status_code
    detail = _api_message(exc.response)
    if status in (401, 403):
        return _error(f"onto-hub 拒绝了请求：{detail}", code=f"HTTP_{status}", category="auth_required")
    if status == 409:
        return _error(f"onto-hub：{detail}", code="RUN_CONFLICT", category="unknown")
    if status == 503:
        return _error("onto-hub 暂时不可用", code="HTTP_503", category="server_unavailable", retryable=True)
    return _error(f"onto-hub HTTP {status}：{detail}", code=f"HTTP_{status}", category="unknown")


def _api_message(resp: httpx.Response) -> str:
    """The message of an ``{"error": {"code", "message"}}`` body (ontology-package/v1 §2)."""
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or resp.status_code)
    return str(resp.status_code)


def user_text(content: Any) -> str:
    """The user's own words: Swarm hands a third-party agent a lead-in plus a JSON envelope.

    The envelope's ``content`` is what the user typed; onto-hub gets the session's
    knowledge bases and package itself, by session id. Anything else is sent as is.
    """
    if not isinstance(content, str):
        return json.dumps(json_safe(content), ensure_ascii=False)
    start = content.find("{")
    if start < 0:
        return content
    try:
        envelope = json.loads(content[start:])
    except ValueError:
        return content
    inner = envelope.get("content") if isinstance(envelope, dict) else None
    return inner if isinstance(inner, str) and inner.strip() else content


def _file_name(title: str, link: str) -> str:
    """A file name for an artifact: the link's own name (``package.zip``) prefixed by the title."""
    base = _UNSAFE_NAME.sub("_", title).strip(" ._") or "artifact"
    suffix = Path(urlsplit(link).path).suffix
    return f"{base[:120]}{suffix if suffix else '.zip'}"


class OntoHubHarness(SerializedTurnHarness):
    """Harness for one onto-hub agent; subclasses fix the card and the agent name."""

    card = _card("kb-onto")
    agent = ""

    def __init__(self, config: OntoHarnessConfig, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__()
        self._config = config  # no network until start()
        self._transport = transport  # test seam
        self._http: httpx.AsyncClient | None = None
        self._host_session_id = ""
        self._instructions = ""
        self._turns = 0
        self._run_id: str | None = None
        # the run is still going on onto-hub: no ``finished`` read and no cancel taken
        self._run_open = False
        self._run_started = asyncio.Event()
        self._stream: httpx.Response | None = None
        self._abort_timer: asyncio.Task[None] | None = None
        self._files_dir: Path | None = None
        self._case_context: dict[str, Any] | None = None  # an RSI case's session picks, written before turn 1
        self._identity = TurnIdentity(actor=f"agent:{self.card.name}", trust_url=config.trust_url,
                                      transport=transport)

    # -- lifecycle -----------------------------------------------------------

    def _env(self, context: HarnessContext, name: str) -> str:
        return context.env.get(name) or self._config.getenv(name)

    def _validate_context(self, context: HarnessContext) -> None:
        super()._validate_context(context)
        if not (self._config.hub_url or context.env.get("ONTOHUB_URL")):
            raise ProviderStartupError(
                "ONTOHUB_URL is not set",
                error=_error("没有配置 onto-hub 地址（ONTOHUB_URL）", code="HUB_URL_MISSING", category="config"),
            )
        if not self._env(context, self._config.agent_key_env):
            raise ProviderStartupError(
                f"environment variable {self._config.agent_key_env} is not set",
                error=_error("没有配置 onto-hub 服务密钥", code="SECRET_MISSING", category="auth_required"),
            )

    async def _open_session(self, context: HarnessContext) -> str | None:
        # httpx gives the base URL a trailing slash, so the relative paths below stay under it
        hub_url = (self._config.hub_url or context.env.get("ONTOHUB_URL", "")).rstrip("/")
        self._host_session_id = context.host_session_id
        self._instructions = self._bounded_instructions(context.system_prompt or "")
        ticket = context.env.get("SWARM_TRUST_TICKET", "")
        trust_url = self._config.trust_url or context.env.get("SWARM_TRUST_URL", "")
        self._identity = TurnIdentity(actor=f"agent:{self.card.name}", ticket=ticket, trust_url=trust_url,
                                      transport=self._transport)
        self._http = httpx.AsyncClient(
            base_url=hub_url,
            headers={"Authorization": f"Bearer {self._env(context, self._config.agent_key_env)}"},
            timeout=httpx.Timeout(30.0, connect=self._config.connect_timeout_s),
            trust_env=False,
            transport=self._transport,
        )
        cwd = context.cwd or self._config.cwd
        self._files_dir = Path(cwd).resolve() if cwd and Path(cwd).is_dir() else None
        self._case_context = self._evaluation_context(context.metadata)
        return context.host_session_id

    def _evaluation_context(self, metadata: Any) -> dict[str, Any] | None:
        """An RSI case (``metadata.rsi``) brings the session picks a user would make in the composer."""
        if not isinstance(metadata, Mapping) or "rsi" not in metadata:
            return None
        picks = metadata.get("session_context")
        if not isinstance(picks, Mapping):
            return None
        body = {key: json_value_to_builtin(picks[key]) for key in _CONTEXT_KEYS if key in picks}
        return {"agent": self.agent, **body}

    def _bounded_instructions(self, prompt: str) -> str:
        text = prompt.strip()
        limit = self._config.max_instructions_chars
        if len(text) > limit:
            logger.warning("%s: system prompt of %d characters cut to %d for onto-hub", self.card.name,
                           len(text), limit)
            text = text[:limit]
        return text

    async def _close_session(self) -> None:
        # stopping the harness ends its accepted turns: a run still going on onto-hub would build on unseen
        if self._run_open and self._http is not None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._cancel_run(), STOP_CANCEL_TIMEOUT_S)
        stream, self._stream = self._stream, None
        if stream is not None:
            await stream.aclose()
        timer, self._abort_timer = self._abort_timer, None
        if timer is not None:
            timer.cancel()
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            raise RuntimeError(f"{self.card.name} harness is not started")
        return self._http

    # -- turn ----------------------------------------------------------------

    async def _headers(self) -> dict[str, str]:
        token = await self._identity.token(self._host_session_id)
        return {DELEGATION_HEADER: token} if token else {}

    async def _write_case_context(self, headers: dict[str, str]) -> None:
        """Before an RSI case's first run, store its session picks the way the composer would."""
        body, self._case_context = self._case_context, None
        if body is None:
            return
        resp = await self._client().put(f"{SESSIONS_PATH}/{quote(self._host_session_id, safe='')}/context",
                                        json=body, headers=headers)
        resp.raise_for_status()

    async def _create_run(self, turn: PendingTurn, text: str, headers: dict[str, str]) -> str:
        self._turns += 1
        body: dict[str, Any] = {
            "session_id": self._host_session_id,
            "agent": self.agent,
            "message": {"text": text, "message_id": turn.message_id},
            "turn": self._turns,
        }
        if self._instructions:
            body["instructions"] = self._instructions
        resp = await self._client().post(RUNS_PATH, json=body, headers=headers)
        resp.raise_for_status()
        answer = resp.json()
        run_id = answer.get("run_id") if isinstance(answer, dict) else None
        if not isinstance(run_id, str) or not run_id:
            raise httpx.HTTPStatusError("no run_id in onto-hub's answer", request=resp.request, response=resp)
        return run_id

    async def _open_events(self, run_id: str, after: int, headers: dict[str, str]) -> httpx.Response:
        http = self._client()
        params = {"after": str(after)} if after else None
        request = http.build_request(
            "GET", f"{RUNS_PATH}/{run_id}/events", params=params,
            headers={"Accept": "text/event-stream", **headers},
            timeout=httpx.Timeout(self._config.read_idle_timeout_s, connect=self._config.connect_timeout_s),
        )
        response = await http.send(request, stream=True)
        if response.status_code >= 400:
            await response.aread()
            response.raise_for_status()
        return response

    @staticmethod
    async def _events(response: httpx.Response) -> AsyncIterator[tuple[int, str, dict[str, Any]]]:
        """``(seq, event, data)`` from an SSE body; comments (keep-alives) are skipped."""
        event, data_lines, seq = "message", [], 0
        async for line in response.aiter_lines():
            if line == "":
                if data_lines:
                    try:
                        data = json.loads("\n".join(data_lines))
                    except ValueError:
                        data = {"raw": "\n".join(data_lines)}
                    yield seq, event, data if isinstance(data, dict) else {"value": data}
                event, data_lines, seq = "message", [], 0
                continue
            if line.startswith(":"):
                continue
            key, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if key == "event":
                event = value
            elif key == "data":
                data_lines.append(value)
            elif key == "id" and value.isdigit():
                seq = int(value)

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnEventKind, TurnResult]:
        timing = TurnTiming()
        text = user_text(turn.content.content)
        self._run_id = None
        self._run_started.clear()
        state = RunTurnState(run_id="", user_text=text)

        def finish(**kwargs: Any) -> tuple[TurnEventKind, TurnResult]:
            return state.result(started_at=timing.started_at, started_monotonic=timing.started_monotonic, **kwargs)

        try:
            headers = await self._headers()
            await self._write_case_context(headers)
            run_id = await self._create_run(turn, text, headers)
        except TrustFailed as exc:
            return finish(failure=_error(str(exc), code="TRUST_REFUSED", category="auth_required"))
        except httpx.HTTPStatusError as exc:
            return finish(failure=_http_error(exc))
        except httpx.HTTPError as exc:
            return finish(failure=_error(f"onto-hub 请求失败：{type(exc).__name__}", code=type(exc).__name__,
                                         category="server_unavailable", retryable=True))
        state.run_id = run_id
        self._run_id = run_id
        self._run_open = True
        self._run_started.set()
        if turn.abort_requested:
            await self._cancel_run()
        failure = await self._follow(turn, state, headers)
        if state.finished:
            self._run_open = False
        elif self._run_open and not turn.stop_requested:
            # the turn is over without the run's end (stream lost, aborted before it settled): the run must not go on
            # unseen; when the harness stops, closing the session does this
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._cancel_run(), STOP_CANCEL_TIMEOUT_S)
        timer, self._abort_timer = self._abort_timer, None
        if timer is not None:
            timer.cancel()
        return finish(failure=failure, aborted=turn.abort_requested and not turn.stop_requested and not state.finished,
                      stopped=turn.stop_requested and not state.finished)

    async def _follow(self, turn: PendingTurn, state: RunTurnState, headers: dict[str, str]) -> TurnError | None:
        """Read the run's events until ``finished``, resuming after the last seq when the stream drops."""
        attempts = 0
        while True:
            try:
                response = await self._open_events(state.run_id, state.last_seq, headers)
            except httpx.HTTPStatusError as exc:
                return _http_error(exc)
            except httpx.HTTPError as exc:
                response = None
                broken: Exception = exc
            if response is not None:
                broken = await self._read(turn, state, response)
            if state.finished or turn.abort_requested:
                return None
            attempts += 1
            if attempts > self._config.reconnect_max_attempts:
                return _error(f"onto-hub 事件流中断：{type(broken).__name__}", code="STREAM_LOST",
                              category="network_timeout", retryable=True)
            logger.info("%s run %s stream interrupted (%s); resuming after %d", self.card.name, state.run_id,
                        type(broken).__name__, state.last_seq)
            await asyncio.sleep(self._config.reconnect_backoff_s * attempts)
            try:
                headers = await self._headers()  # a delegation token lives 10 minutes
            except TrustFailed as exc:
                return _error(str(exc), code="TRUST_REFUSED", category="auth_required")

    async def _read(self, turn: PendingTurn, state: RunTurnState, response: httpx.Response) -> Exception:
        """Consume one SSE connection; returns why it ended when it ended before ``finished``."""
        self._stream = response
        try:
            async for seq, name, data in self._events(response):
                if seq:
                    state.last_seq = max(state.last_seq, seq)
                for mapped in state.consume(name, data):
                    await self._deliver(turn, mapped)
                if state.finished:
                    break
            return ConnectionError("stream closed before finished")
        except (httpx.HTTPError, httpx.StreamError) as exc:
            return exc
        finally:
            if self._stream is response:
                self._stream = None
            await response.aclose()

    async def _deliver(self, turn: PendingTurn, mapped: Any) -> None:
        if isinstance(mapped, ArtifactFetch):
            path = await self._fetch_artifact(mapped)
            if path is None:
                return
            data = {"path": str(path), "name": path.name, "title": mapped.title,
                    "mime_type": mimetypes.guess_type(path.name)[0] or "application/zip"}
            mapped = Mapped(ItemLifecycleEvent(kind=ItemEventKind.COMPLETED, item_type="file", data=data),
                            item_id=mapped.item_id)
        await self._emit(mapped.payload, turn=turn, item_id=mapped.item_id)

    async def _fetch_artifact(self, artifact: ArtifactFetch) -> Path | None:
        """Download a package version into the working directory (fail soft: the turn goes on).

        Only links on onto-hub's own origin are fetched, since the request carries the service key.
        """
        if self._files_dir is None:
            logger.info("%s: no working directory; artifact %s stays on onto-hub", self.card.name, artifact.title)
            return None
        http = self._client()
        url = urljoin(str(http.base_url), artifact.link)
        if urlsplit(url)[:2] != urlsplit(str(http.base_url))[:2]:
            logger.warning("%s: artifact link on another origin not fetched", self.card.name)
            return None
        target = self._files_dir / _file_name(artifact.title, artifact.link)
        part = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.part")
        try:
            headers = await self._headers()
            async with http.stream("GET", url, headers=headers) as resp:
                resp.raise_for_status()
                size = 0
                with part.open("wb") as out:
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > self._config.max_file_bytes:
                            raise ValueError("artifact larger than max_file_bytes")
                        out.write(chunk)
            os.replace(part, target)
            return target
        except (httpx.HTTPError, OSError, ValueError, TrustFailed) as exc:
            logger.warning("%s: artifact %s not fetched: %s", self.card.name, artifact.title, type(exc).__name__)
            return None
        finally:
            part.unlink(missing_ok=True)

    # -- commands ------------------------------------------------------------

    async def _post_run(self, action: str, body: dict[str, Any] | None = None) -> bool:
        if not self._run_id or self._http is None:
            return False
        try:
            headers = await self._headers()
            resp = await self._http.post(f"{RUNS_PATH}/{self._run_id}/{action}", json=body or {}, headers=headers)
        except (httpx.HTTPError, TrustFailed) as exc:
            logger.warning("%s: %s of run %s failed: %s", self.card.name, action, self._run_id, type(exc).__name__)
            return False
        if resp.status_code >= 400:
            logger.warning("%s: onto-hub refused %s of run %s: HTTP %d", self.card.name, action, self._run_id,
                           resp.status_code)
            return False
        return True

    async def _cancel_run(self) -> None:
        logger.info("%s: cancelling run %s", self.card.name, self._run_id)
        if await self._post_run("cancel"):
            self._run_open = False

    async def _steer(self, turn: PendingTurn, content: HarnessInput, *, message_id: str | None = None) -> None:
        _ = turn, message_id
        if not self._run_id:
            # STEER may arrive right after STARTED, before onto-hub has given the run id.
            try:
                await asyncio.wait_for(self._run_started.wait(), timeout=30)
            except asyncio.TimeoutError as exc:
                raise RuntimeError("onto-hub run did not start in time for steering") from exc
        if not await self._post_run("steer", {"text": user_text(content.content)}):
            raise RuntimeError("onto-hub rejected the steering input")

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        _ = turn, mode
        await self._cancel_run()

        async def _deadline() -> None:
            await asyncio.sleep(self._config.abort_wait_s)
            stream = self._stream
            if stream is not None:
                await stream.aclose()

        if self._abort_timer is None or self._abort_timer.done():
            self._abort_timer = asyncio.create_task(_deadline(), name=f"{self.card.name}_abort_deadline")


class ModelingHarness(OntoHubHarness):
    """The modeling agent (builds ontology packages)."""

    card = _card("kb-modeling")
    agent = "modeling"


class ConsumerHarness(OntoHubHarness):
    """The consumer agent (answers with ontology packages and data)."""

    card = _card("kb-consumer")
    agent = "consumer"


__all__ = ["ConsumerHarness", "ModelingHarness", "OntoHubHarness", "user_text"]
