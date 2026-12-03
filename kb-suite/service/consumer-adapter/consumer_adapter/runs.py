"""Runs (contract consumer-agent/v1 §5): one adapter run may span several consumer runs.

The consumer ends a turn with ``awaiting_input`` when it asks the user something; the answer is a new
consumer run in the same session carrying ``interaction_response``. The adapter hides that: the run id
onto-hub holds stays the same, its event log stays open while waiting, and the next consumer run's
events are appended to it.

Event pump per consumer run: ``GET /agentic/runs/{id}/events`` with ``after_seq`` resume; when the
consumer no longer replays (410: the 120 s window after the run, or a restart) the pump reads the
session's persisted events instead.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping

import httpx

from onto_kit.caller import Caller
from onto_kit.errors import ApiError
from onto_kit.sse import EventLog

from . import normalize
from .config import Settings
from .engine import EngineClient, EngineError, EngineEvent, ReplayGone, event_from_persisted, seg
from .identity import EngineAuth, with_engine_token
from .packages import Workspaces, user_key
from .relay import RelayLog
from .store import SessionRow, Store

logger = logging.getLogger(__name__)

MAX_RECONNECTS = 5
RECONNECT_DELAY_S = 1.0
TOOL_OUTPUT_MAX_BYTES = 10 * 1024 * 1024
CANCEL_WAIT_S = 3.0
TERMINAL = frozenset({"completed", "failed", "cancelled"})
_FULL_OUTPUT_KINDS = frozenset({"query_data", "search_evidence", "run_script"})


@dataclass
class Call:
    call_id: str
    name: str
    kind: str
    engine_run_id: str
    plans: list[tuple[str, str]] = field(default_factory=list)
    request_ids: list[str] = field(default_factory=list)
    preview: str = ""
    output_ref: str = ""
    authoritative: Any = None


@dataclass
class Run:
    run_id: str
    session: SessionRow
    caller: Caller
    binding_id: str
    log: EventLog = field(default_factory=EventLog)
    state: str = "running"
    engine_run_id: str = ""
    engine_runs: list[str] = field(default_factory=list)
    engine_started_at: float = 0.0
    last_seq: int = 0
    calls: dict[str, Call] = field(default_factory=dict)
    # engine tool call id → the id used in this run's events (follow-up consumer runs may reuse ids)
    aliases: dict[str, str] = field(default_factory=dict)
    tool_count: int = 0
    pending: dict[str, Any] | None = None
    requested: dict[str, Any] | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    task: asyncio.Task | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def call_id(self, engine_call_id: str, *, new: bool = False) -> str:
        if not new:
            return self.aliases.get(engine_call_id, engine_call_id)
        call_id = engine_call_id
        if call_id in self.calls:
            call_id = f"{engine_call_id}~{len(self.engine_runs)}"
        self.aliases[engine_call_id] = call_id
        return call_id

    def adopt(self, caller: Caller) -> None:
        """Keep the freshest delegation onto-hub sent, for reconnects during a long run."""
        fresh = caller.delegation
        if fresh is None:
            return
        current = self.caller.delegation
        if current is None or fresh.expires_at > current.expires_at:
            self.caller = caller


def _ontology_arguments(session_workspace: Any) -> dict[str, str]:
    if not session_workspace.engine_ontology_id:
        return {}
    return {"selected_ontology_id": session_workspace.engine_ontology_id,
            "selected_ontology_version": session_workspace.engine_version}


@dataclass
class Runs:
    settings: Settings
    store: Store
    engine: EngineClient
    auth: EngineAuth
    workspaces: Workspaces
    relay_log: RelayLog
    clock: Any = time.time
    runs: dict[str, Run] = field(default_factory=dict)
    evidence_workspaces: dict[str, str] = field(default_factory=dict)
    _session_locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    # ---- lookup ---------------------------------------------------------------------------------

    def get(self, caller: Caller, run_id: str) -> Run:
        run = self.runs.get(run_id)
        if run is None or (run.session.tenant, run.session.user) != user_key(caller):
            raise ApiError("not_found", "run 不存在或已过期")
        run.adopt(caller)
        return run

    def _active_run(self, session_id: str) -> Run | None:
        for run in self.runs.values():
            if run.session.session_id == session_id and run.state not in TERMINAL:
                return run
        return None

    def _purge(self) -> None:
        limit = self.clock() - self.settings.run_ttl_s
        expired = [rid for rid, run in self.runs.items() if run.finished_at is not None and run.finished_at < limit]
        for rid in expired:
            self.runs.pop(rid, None)

    async def shutdown(self) -> None:
        tasks = [run.task for run in self.runs.values() if run.task is not None and not run.task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ---- start ----------------------------------------------------------------------------------

    async def start(self, caller: Caller, session_id: str, question: str, context: list[Mapping[str, Any]],
                    idempotency_key: str, instructions: str = "") -> dict[str, Any]:
        session = self.workspaces.owned_session(caller, session_id)
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            return await self._start_locked(caller, session, question, context, idempotency_key, instructions)

    async def _start_locked(self, caller: Caller, session: SessionRow, question: str,
                            context: list[Mapping[str, Any]], idempotency_key: str, instructions: str) -> dict:
        session_id = session.session_id
        scope = "run:" + ":".join(user_key(caller))
        remembered = self.store.remembered(scope, idempotency_key)
        if remembered is not None:
            return remembered
        self._purge()
        active = self._active_run(session_id)
        if active is not None and active.state == "awaiting_input":
            await self._drop_pending(active, reason="用户提了新问题")
        elif active is not None:
            raise ApiError("conflict", "这个会话还有一个没结束的 run", run_id=active.run_id)
        workspace = await self.workspaces.refresh(caller, session.workspace_id)
        run = Run(run_id="cr_" + uuid.uuid4().hex, session=session, caller=caller, binding_id=workspace.binding_id)
        request_text = normalize.render_question(question, context, instructions)
        body = {"session_id": session.engine_session_id, "request": request_text,
                "arguments": _ontology_arguments(workspace)}
        await self._start_engine_run(run, body, idempotency_key=f"{run.run_id}:start")
        self.runs[run.run_id] = run
        reply = {"run_id": run.run_id, "state": run.state}
        self.store.remember(scope, idempotency_key, reply)
        return reply

    async def _start_engine_run(self, run: Run, body: dict[str, Any], *, idempotency_key: str) -> None:
        async def create(token: str) -> Any:
            return await self.engine.json("POST", "/agentic/runs", token=token, workspace=run.session.workspace_id,
                                          json_body=body, headers={"Idempotency-Key": idempotency_key})

        run.engine_started_at = self.clock()
        created = await with_engine_token(self.auth, run.caller, create)
        engine_run_id = str(created.get("run_id") or "") if isinstance(created, dict) else ""
        if not engine_run_id:
            raise ApiError("unavailable", "消费端没有返回 run 编号")
        run.engine_run_id = engine_run_id
        run.engine_runs.append(engine_run_id)
        run.last_seq = 0
        run.aliases = {}
        run.state = "running"
        run.pending = None
        run.requested = None
        run.task = asyncio.create_task(self._pump(run, engine_run_id), name=f"consumer-run-{run.run_id}")

    # ---- event pump -----------------------------------------------------------------------------

    async def _pump(self, run: Run, engine_run_id: str) -> None:
        failures = 0
        while True:
            seen = run.last_seq
            try:
                if await self._follow(run, engine_run_id):
                    return
            except ReplayGone:
                await self._replay_persisted(run, engine_run_id)
                return
            except EngineError as exc:
                if exc.engine_status == 404:
                    await self._finish(run, "failed", error={"code": "engine_run_missing", "message": exc.message})
                    return
                if exc.engine_status == 401:
                    self.auth.forget(run.caller)
                logger.info("run %s: engine stream error %s", run.run_id, exc.engine_status)
            except (ApiError, httpx.HTTPError) as exc:
                logger.info("run %s: engine stream interrupted (%s)", run.run_id, type(exc).__name__)
            except Exception:  # noqa: BLE001 - a bug in one run must end that run, not leave it hanging
                logger.exception("run %s: event pump failed", run.run_id)
                await self._finish(run, "failed", error={"code": "adapter_error", "message": "消费适配服务内部错误"})
                return
            # a stream that delivered events before closing is a normal disconnect, not a failure
            failures = 1 if run.last_seq > seen else failures + 1
            if failures > MAX_RECONNECTS:
                lost = {"code": "engine_stream_lost", "message": "和消费端的事件流断开"}
                await self._finish(run, "failed", error=lost)
                return
            await asyncio.sleep(RECONNECT_DELAY_S * failures)

    async def _follow(self, run: Run, engine_run_id: str) -> bool:
        """Read live events until the consumer run's ``turn.finished``; False when the stream ended early."""
        token = await self.auth.token(run.caller)
        events = self.engine.run_events(engine_run_id, token=token, workspace=run.session.workspace_id,
                                        after=run.last_seq)
        async for event in events:
            if event.seq and event.seq <= run.last_seq:
                continue
            run.last_seq = max(run.last_seq, event.seq)
            if await self._handle(run, event):
                return True
        return False

    async def _replay_persisted(self, run: Run, engine_run_id: str) -> None:
        async def read(token: str) -> Any:
            return await self.engine.json("GET", f"/agentic/sessions/{seg(run.session.engine_session_id)}",
                                          token=token, workspace=run.session.workspace_id)

        try:
            session = await with_engine_token(self.auth, run.caller, read)
        except ApiError as exc:
            await self._finish(run, "failed", error={"code": "engine_replay_unavailable", "message": exc.message})
            return
        envelopes = session.get("events") if isinstance(session, dict) else None
        for envelope in envelopes or []:
            event = event_from_persisted(envelope) if isinstance(envelope, Mapping) else None
            if event is None or event.run_id != engine_run_id or event.seq <= run.last_seq:
                continue
            run.last_seq = event.seq
            if await self._handle(run, event):
                return
        await self._finish(run, "failed", error={"code": "engine_run_interrupted",
                                                 "message": "消费端没有这次运行的结束事件（可能重启过）"})

    async def _handle(self, run: Run, event: EngineEvent) -> bool:
        """Translate one consumer event; True when the consumer run ended (any terminal or awaiting_input)."""
        payload = event.payload
        if event.type == "token.delta":
            text = str(payload.get("text") or "")
            if text:
                await run.log.append("answer.delta", {"text": text})
        elif event.type == "tool.started":
            await self._tool_started(run, payload)
        elif event.type == "tool.progress":
            await self._tool_progress(run, payload)
        elif event.type == "tool.result.authoritative":
            call = run.calls.get(run.call_id(str(payload.get("tool_call_id") or "")))
            if call is not None:
                call.authoritative = payload.get("result")
        elif event.type == "tool.finished":
            await self._tool_finished(run, payload)
        elif event.type == "interaction.requested":
            run.requested = dict(payload)
        elif event.type == "turn.finished":
            await self._turn_finished(run, payload)
            return True
        return False

    async def _tool_started(self, run: Run, payload: Mapping[str, Any]) -> None:
        name = str(payload.get("name") or "")
        call_id = run.call_id(str(payload.get("tool_call_id") or ""), new=True)
        preview = payload.get("input_preview") if isinstance(payload.get("input_preview"), Mapping) else {}
        call = Call(call_id=call_id, name=name, kind=normalize.tool_kind(name), engine_run_id=run.engine_run_id)
        run.calls[call_id] = call
        run.tool_count += 1
        await run.log.append("tool.started", {
            "call_id": call_id, "kind": call.kind, "target": normalize.tool_target(name, preview),
            "input": normalize.tool_input(name, preview), "seq": run.tool_count})

    async def _tool_progress(self, run: Run, payload: Mapping[str, Any]) -> None:
        call_id = run.call_id(str(payload.get("tool_call_id") or ""))
        call = run.calls.get(call_id)
        if call is None:
            return
        progress = payload.get("progress") if isinstance(payload.get("progress"), Mapping) else {}
        step = progress.get("business_data_search_event") if isinstance(progress, Mapping) else None
        if isinstance(step, Mapping):
            if step.get("stage") == "provider_plan" and step.get("resource"):
                call.plans.append((str(step.get("resource")), str(step.get("operation") or "")))
            if step.get("request_id"):
                call.request_ids.append(str(step["request_id"]))
        message = str(payload.get("message") or "")
        await run.log.append("tool.progress", {"call_id": call_id, "message": message[:300]})

    async def _tool_finished(self, run: Run, payload: Mapping[str, Any]) -> None:
        call_id = run.call_id(str(payload.get("tool_call_id") or ""))
        name = str(payload.get("name") or "")
        call = run.calls.get(call_id) or Call(call_id, name, normalize.tool_kind(name), run.engine_run_id)
        run.calls[call_id] = call
        status = normalize.tool_status(payload.get("status"))
        call.preview = str(payload.get("output_preview") or "")
        call.output_ref = str(payload.get("output_ref") or "")
        engine_cut = bool(payload.get("output_truncated"))
        text, complete = call.preview, not engine_cut
        if engine_cut and call.output_ref and call.kind in _FULL_OUTPUT_KINDS:
            text, complete = await self._full_output(run, call)
        projection = payload.get("output_projection") if isinstance(payload.get("output_projection"), Mapping) else {}
        output, cut = self._output(run, call, text, projection)
        self._index_evidence(run, output, projection)
        await run.log.append("tool.finished", {
            "call_id": call_id, "status": status, "elapsed_ms": int(payload.get("elapsed_ms") or 0),
            "summary": normalize.summary(call.kind, status, output, normalize.tool_error(payload)),
            "output": output, "truncated": cut or not complete})

    def _output(self, run: Run, call: Call, text: str, projection: Mapping[str, Any]) -> tuple[dict, bool]:
        """(contract output, whether something was cut to fit the event)."""
        if call.kind == "query_data":
            parsed = normalize.parse_output(text)
            output = normalize.query_output(parsed)
            output["request_ids"] = self._request_ids(run, call, parsed)
            return output, output.get("row_count", 0) > len(output.get("rows") or [])
        if call.kind == "search_evidence":
            return {"hits": normalize.evidence_hits(projection, normalize.parse_output(text))}, False
        if call.kind == "run_script":
            return normalize.script_output(text, call.authoritative)
        return {}, False

    def _request_ids(self, run: Run, call: Call, parsed: Mapping[str, Any] | None) -> list[str]:
        """The ``request_id`` values this call sent to the data gateway (relay records + any the engine reported)."""
        plans = list(call.plans)
        if not plans and parsed and parsed.get("resource"):
            plans = [(str(parsed["resource"]), str(parsed.get("operation") or ""))]
        claimed = self.relay_log.claim(run.binding_id, plans, since=run.engine_started_at - 1) if run.binding_id else []
        reported = [str(parsed.get("request_id"))] if parsed and parsed.get("request_id") else []
        return list(dict.fromkeys([*claimed, *call.request_ids, *reported]))

    def _index_evidence(self, run: Run, output: Mapping[str, Any], projection: Mapping[str, Any]) -> None:
        ids = [hit.get("evidence_id") for hit in output.get("hits") or []]
        ids.extend(normalize.receipt_ids(projection))
        for evidence_id in ids:
            if evidence_id:
                self.evidence_workspaces[str(evidence_id)] = run.session.workspace_id

    async def _full_output(self, run: Run, call: Call) -> tuple[str, bool]:
        async def fetch(token: str) -> str:
            return await self.engine.tool_output(token=token, workspace=run.session.workspace_id,
                                                 session_id=run.session.engine_session_id,
                                                 run_id=call.engine_run_id, output_ref=call.output_ref,
                                                 max_bytes=TOOL_OUTPUT_MAX_BYTES)

        try:
            return await with_engine_token(self.auth, run.caller, fetch), True
        except ApiError as exc:
            logger.info("run %s: full output of %s unavailable (%s)", run.run_id, call.call_id, exc.code)
            return call.preview, False

    async def _turn_finished(self, run: Run, payload: Mapping[str, Any]) -> None:
        state = str(payload.get("status") or "failed")
        content = normalize.terminal_content(payload)
        if state == "awaiting_input":
            structured = payload.get("structured_content")
            structured = structured if isinstance(structured, Mapping) else {}
            raw = run.requested or structured.get("interaction") or {}
            run.pending = dict(raw)
            run.state = "awaiting_input"
            view = normalize.interaction_view(raw)
            await run.log.append("interaction", view)
            await run.log.append("finished", {"state": "awaiting_input", "content": content})
            return
        if state not in TERMINAL:
            state = "failed"
        extra: dict[str, Any] = {}
        if isinstance(payload.get("usage"), Mapping):
            extra["usage"] = dict(payload["usage"])
        await self._finish(run, state, content=content, error=normalize.terminal_error(payload), **extra)

    async def _finish(self, run: Run, state: str, *, content: str = "", error: dict | None = None,
                      usage: dict | None = None) -> None:
        if run.state in TERMINAL:
            return
        run.state = state
        run.pending = None
        data: dict[str, Any] = {"state": state, "content": content}
        if usage:
            data["usage"] = usage
        if error:
            data["error"] = error
        await run.log.append("finished", data)
        await run.log.close()
        run.finished_at = self.clock()
        run.done.set()

    # ---- interactions and cancel ----------------------------------------------------------------

    async def answer(self, caller: Caller, run_id: str, interaction_id: str, body: Mapping[str, Any]) -> dict:
        run = self.get(caller, run_id)
        pending = run.pending or {}
        pending_id = str(pending.get("interaction_id") or pending.get("id") or "")
        if run.state != "awaiting_input" or pending_id != interaction_id:
            raise ApiError("conflict", "这个 run 没有在等这个追问的回答")
        response, request_text = self._interaction_response(pending, body)
        workspace = self.store.workspace(run.session.workspace_id)
        engine_body = {"session_id": run.session.engine_session_id, "request": request_text,
                       "interaction_response": response, "arguments": _ontology_arguments(workspace)}
        await self._start_engine_run(run, engine_body, idempotency_key=f"{run.run_id}:{interaction_id}")
        return {"run_id": run.run_id, "state": run.state}

    @staticmethod
    def _interaction_response(pending: Mapping[str, Any], body: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
        """The consumer's ``interaction_response`` and the user text for the follow-up run."""
        interaction_id = str(pending.get("interaction_id") or pending.get("id") or "")
        kind = str(pending.get("type") or "input")
        text = str(body.get("text") or "").strip()
        option_id = str(body.get("option_id") or "").strip()
        response: dict[str, Any] = {"interaction_id": interaction_id, "type": kind}
        if kind == "input":
            if not text:
                raise ApiError("bad_request", "这个追问要填文字（text）")
            response["value"] = text
            return response, text
        for option in pending.get("options") or []:
            if not isinstance(option, Mapping):
                continue
            label = str(option.get("label") or "")
            matches_id = bool(option_id) and str(option.get("id") or "") == option_id
            matches_text = bool(text) and text in (label, str(option.get("value") or ""))
            if matches_id or matches_text:
                response["option_id"] = str(option.get("id") or "")
                return response, label or response["option_id"]
        raise ApiError("bad_request", "回答不是这个追问的选项之一")

    async def _drop_pending(self, run: Run, *, reason: str) -> None:
        """Cancel a pending question in the consumer (the session keeps its context) and end the run."""
        pending_id = str((run.pending or {}).get("interaction_id") or (run.pending or {}).get("id") or "")
        path = (f"/agentic/sessions/{seg(run.session.engine_session_id)}/interactions/{seg(pending_id)}/cancel")

        async def cancel(token: str) -> None:
            await self.engine.call("POST", path, token=token, workspace=run.session.workspace_id,
                                   headers={"Idempotency-Key": f"{run.run_id}:{pending_id}:cancel"})

        try:
            await with_engine_token(self.auth, run.caller, cancel)
        except EngineError as exc:
            if exc.engine_status not in (404, 409):
                raise
        await self._finish(run, "cancelled", error={"code": "cancelled", "message": reason})

    async def cancel(self, caller: Caller, run_id: str) -> dict[str, Any]:
        run = self.get(caller, run_id)
        if run.state == "awaiting_input":
            await self._drop_pending(run, reason="已取消")
        elif run.state not in TERMINAL:
            await self._cancel_engine_run(run)
        return {"run_id": run.run_id, "state": run.state}

    async def _cancel_engine_run(self, run: Run) -> None:
        async def cancel(token: str) -> None:
            await self.engine.call("POST", f"/agentic/runs/{seg(run.engine_run_id)}/cancel", token=token,
                                   workspace=run.session.workspace_id, json_body={"reason": "user_requested"})

        try:
            await with_engine_token(self.auth, run.caller, cancel)
        except EngineError as exc:
            if exc.engine_status != 404:
                raise
            await self._finish(run, "cancelled")
            return
        # the consumer confirms with turn.finished(cancelled); give the pump a moment to relay it
        try:
            await asyncio.wait_for(run.done.wait(), timeout=CANCEL_WAIT_S)
        except asyncio.TimeoutError:
            logger.info("run %s: cancel requested, waiting for the consumer to confirm", run.run_id)

    # ---- tool outputs and evidence --------------------------------------------------------------

    async def tool_output(self, caller: Caller, run_id: str, call_id: str) -> str:
        run = self.get(caller, run_id)
        call = run.calls.get(call_id)
        if call is None:
            raise ApiError("not_found", "这次工具调用不存在")
        if not call.output_ref:
            return call.preview

        async def fetch(token: str) -> str:
            return await self.engine.tool_output(token=token, workspace=run.session.workspace_id,
                                                 session_id=run.session.engine_session_id,
                                                 run_id=call.engine_run_id, output_ref=call.output_ref,
                                                 max_bytes=TOOL_OUTPUT_MAX_BYTES)

        return await with_engine_token(self.auth, caller, fetch)

    async def evidence(self, caller: Caller, evidence_id: str) -> dict[str, Any]:
        tenant, user = user_key(caller)
        own = [w.workspace_id for w in self.store.user_workspaces(tenant, user)]
        hinted = self.evidence_workspaces.get(evidence_id)
        candidates = ([hinted] if hinted in own else []) + [w for w in own if w != hinted]
        for workspace_id in candidates:
            found = await self._lookup_evidence(caller, workspace_id, evidence_id)
            if found is not None:
                self.evidence_workspaces[evidence_id] = workspace_id
                return found
        raise ApiError("not_found", "证据不存在")

    async def _lookup_evidence(self, caller: Caller, workspace_id: str, evidence_id: str) -> dict | None:
        async def lookup(token: str) -> Any:
            return await self.engine.json("GET", f"/agentic/evidence/{seg(evidence_id)}", token=token,
                                          workspace=workspace_id)

        try:
            result = await with_engine_token(self.auth, caller, lookup)
        except EngineError as exc:
            if exc.engine_status == 400:
                raise ApiError("bad_request", "证据编号格式不对") from exc
            if exc.engine_status == 404:
                return None
            raise
        return evidence_view(result if isinstance(result, Mapping) else {})


def evidence_view(result: Mapping[str, Any]) -> dict[str, Any]:
    """``EvidenceLookup/v1`` → contract §6 ``{kind, resource, key, section, content, source_path}``."""
    source = result.get("source") if isinstance(result.get("source"), Mapping) else {}
    subject = result.get("subject") if isinstance(result.get("subject"), Mapping) else {}
    view = {"kind": str(result.get("kind") or ""),
            "resource": str(result.get("resource") or subject.get("resource") or ""),
            "key": str(result.get("key") or subject.get("key") or ""),
            "section": str(result.get("section") or ""),
            "content": str(result.get("content") or result.get("summary") or ""),
            "source_path": str(source.get("path") or "")}
    for extra in ("evidence_id", "title", "ontology_version", "row_count", "status"):
        if result.get(extra) is not None:
            view[extra] = result[extra]
    return view
