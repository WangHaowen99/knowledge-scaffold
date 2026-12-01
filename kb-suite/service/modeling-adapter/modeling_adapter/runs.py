"""Build runs: drive onto-modeling through the mainline and turn its streams into contract events (§6).

One ``RunDriver`` task per active run. It follows two engine streams — the conversation stream (S-13) of the
conversation the run works in and the project stream (P-15) — and re-reads snapshots (FL-01, S-05, AB-05) every
``poll_s`` seconds, so a missed frame only delays an event.

``guided`` (陪伴): the run creates its own conversation and walks the steps research → objects → operations →
rules_metrics → validate. For each step it asks the engine what to do next (FL-02) and does it when the suggestion
belongs to that step or is about the conversation (retry, resume, answer first); otherwise it starts the node
(FL-05). A step is done when its node is confirmed on the mainline (FL-01), or when the node's own command ran to its
end in this run and saved nothing (S-15 ``state: done``, ``saved.files: 0``) while its done check already holds
(FL-01 ``stale``, or ``confirmed`` flagged for review): the engine confirms a node only when a round's changes merge,
so an incremental build whose materials add nothing to a step would otherwise refresh it forever. An optional node
whose command saved nothing and that has no output is skipped (FL-03).

Every run does every step. A node an earlier build finished stays confirmed in the engine: new materials do not
make it stale (no node's ``stale_on`` watches ``resource/``). Such a step (``done_before``, taken when the run starts)
is done in this run only once its node's command ran to its end in this run's conversation (an S-15 record of that
node with ``state: done``) and the engine accepts the step as above. Research runs again as 「追加资料分析」
(``tr.rerun_target``) naming the materials the report does not cover yet: its primary command only re-checks an
existing report. Each step's first command carries the run's instruction (validate's arguments are entry names, so
not there). ``auto`` does this for research; the engine's own build decides which later steps to redo (it redoes
stale nodes, not confirmed ones). The assistant's questions become
contract ``question`` events; answers go back with S-11. Before each action the run also asks the user the
decisions the assistant registered in the blueprint but left unanswered (BP-01 ``questions[]``; the engine lists
them only in its inbox and does not wait for them), and answers them with BP-02, so the next command applies them.
After the last step it asks once more (that step may register decisions while it runs) before the publish card;
those answers are applied by one more validate round.
A card for a registered decision that the engine drops unanswered (it waits ten minutes, then the assistant goes
on without the answer and the decision stays open in the list) is not withdrawn: it stays open and stands for the
decision (``data.decision``), so the decision is asked once and its answer goes in with BP-02. While the assistant
still writes that round the list cannot be written (423 ``write_scope_locked``): the answer is kept
(``data.deferred``) and written before the next action.
When check reports still hold unhandled items (FL-01 ``stage`` 校验待审阅), the validate command goes with the
engine's own inbox wording for them: a plain re-run writes new reports and leaves the old items as they are.

``auto`` (自主): research runs first (on an L4 project the engine answers its questions by policy), then the
blueprint's goal question if any goes to the user, then one auto-build run (AB-03/AB-04) covers the remaining
steps. Suspended questions (AB-14) go to the user; their answers (AB-15) make the engine redo that part.

Both end with the publish check (PB-01): ``check``, then ``changes`` and ``ready_to_publish`` when it passes.

The engine's incremental-update node (``core.update``, shown after new materials are added to a project that
already has objects and operations) is not one of the contract's steps: the run ends that round (FL-03, 「这一轮
不处理」, which only hides the node) and does the mainline instead, research reading the new materials.

The assistant's own prose is not forwarded: the run reports each finished step as one sentence built from
engine facts. Only replies to the user's own words (``steer``) are forwarded, until that round ends, and the
assistant's last words when a step cannot be finished or, before the publish card, when they wait for the user
(they say what it still waits for).

Tokens: background work runs as the run's user (``identity`` keeps that user's latest delegation). When no
usable delegation is left, the run waits (``state: waiting_user, reason: delegation_expired``) and a later
request for it with a fresh token (reading its events, answering, steering) picks it up again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from onto_kit.errors import ApiError
from onto_kit.sse import Event, EventLog

from . import translate as tr
from .engine import EngineClient
from .identity import Principal
from .store import Store

logger = logging.getLogger(__name__)

# guided: how many engine actions one step may take before it counts as failed
STEP_ATTEMPTS = 4
# polls a node may stay "running" after its round ended before the run asks the engine what is left
STUCK_POLLS = 3
# polls to wait for a sent action to make the conversation busy before treating it as already done
BUSY_GRACE_POLLS = 6
# an idle conversation whose command task never reports an end: stop waiting after this many polls
IDLE_LIMIT_POLLS = 30
SESSION_BUSY = ("connecting", "running", "waiting_user", "queued")
SESSION_IDLE = ("idle", "error", "closed")
TASK_DONE = ("done", "failed", "interrupted", "cancelled")
AUTOBUILD_ENDED = ("completed", "stopped", "budget_exhausted", "failed", "converted")
AUTOBUILD_OVERRIDES = {"scope": {"include_optional": True}}
PROVENANCE_CONCURRENCY = 8
# FL-01 ``stage`` while a check report under reports/ has an unhandled ``[ ]`` item: the validate node is not done
# until they are handled. The engine's inbox sends ``/ontology-validate`` with this request for one report (IN-02
# ``send_to_assistant``); it does not list numbered items (``12. [ ]``) though they block too, so ask for all.
REPORTS_PENDING_STAGE = "校验待审阅"
REPORTS_PENDING_TEXT = "处理 reports/ 下各份检查报告里还没处理的 [ ] 条目，包括之前几轮报告里留下的"
# guided: how many times decisions registered by the last round are asked (and applied) before the publish card
PUBLISH_DECISION_ROUNDS = 3
# BP-02 refused while the assistant writes the round's copy of the decision list
WRITE_LOCKED = "write_scope_locked"


class StepFailed(Exception):
    def __init__(self, step: str, message: str, code: str = "step_failed") -> None:
        super().__init__(message)
        self.step = step
        self.message = message
        self.code = code


class RunCancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# event log
# ---------------------------------------------------------------------------


class RunLog:
    """A run's contract events: an ``onto_kit.sse.EventLog`` for live followers, persisted for replay."""

    def __init__(self, run_id: str, store: Store, events: list[Event] | None = None, closed: bool = False) -> None:
        self.run_id = run_id
        self.store = store
        self.events = EventLog(events=list(events or []), closed=closed)
        # no driver is working on the run (its delegation ran out): live followers are let go
        self.detached = False

    @classmethod
    def load(cls, run_id: str, store: Store, closed: bool) -> "RunLog":
        rows = store.events(run_id)
        return cls(run_id, store, [Event(row["seq"], row["type"], row["data"], row["at"]) for row in rows], closed)

    async def emit(self, type_: str, data: dict) -> Event:
        event = await self.events.append(type_, data)
        self.store.add_event(self.run_id, event.seq, event.type, event.data, event.at)
        return event

    async def close(self) -> None:
        await self.events.close()

    @property
    def closed(self) -> bool:
        return self.events.closed


# ---------------------------------------------------------------------------
# check (shared by runs and GET publish/check)
# ---------------------------------------------------------------------------


async def provenance(engine: EngineClient, pid: str) -> tuple[int, int]:
    """(entries citing a source material, all entries), from ST-03 and ST-06."""
    rows = await engine.entries(pid)
    gate = asyncio.Semaphore(PROVENANCE_CONCURRENCY)

    async def cited(row: dict) -> bool:
        async with gate:
            try:
                data = await engine.evidence(pid, str(row.get("id")))
            except ApiError:
                return False
        return bool(data.get("items"))

    results = await asyncio.gather(*(cited(row) for row in rows))
    return sum(1 for value in results if value), len(rows)


async def compute_check(engine: EngineClient, pid: str) -> dict:
    view = await engine.publish_check(pid)
    return tr.check_event(view, await provenance(engine, pid))


# ---------------------------------------------------------------------------
# engine stream watcher
# ---------------------------------------------------------------------------


class Watcher:
    """Follows one engine SSE stream into a queue, reconnecting from the last id it saw."""

    def __init__(self, engine: EngineClient, path: str, queue: asyncio.Queue, *, conversation: bool,
                 after: int = 0, backoff_s: float = 1.0) -> None:
        self.engine = engine
        self.path = path
        self.queue = queue
        self.conversation = conversation
        self.after = after
        self.last_event_id = ""
        self.backoff_s = backoff_s
        self.task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.task

    async def _loop(self) -> None:
        while True:
            try:
                params = {"after": self.after} if self.conversation else None
                last_id = "" if self.conversation else self.last_event_id
                async for envelope in self.engine.stream(self.path, params, last_id):
                    self._note(envelope)
                    await self.queue.put(envelope)
            except asyncio.CancelledError:
                raise
            except (ApiError, httpx.HTTPError) as exc:
                logger.info("engine stream %s dropped: %s", self.path, type(exc).__name__)
            await asyncio.sleep(self.backoff_s)

    def _note(self, envelope: dict) -> None:
        raw = str(envelope.get("id") or "")
        if not raw:
            return
        if self.conversation and raw.isdigit():
            self.after = max(self.after, int(raw))
        elif not self.conversation:
            self.last_event_id = raw


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


@dataclass
class Action:
    kind: str  # start | command | send | retry | resume | wait
    node: str = ""
    text: str = ""
    exec_id: str = ""


class RunDriver:
    def __init__(self, manager: "RunManager", run: dict, workspace: dict, log: RunLog, engine: EngineClient) -> None:
        self.manager = manager
        self.store = manager.store
        self.poll_s = manager.poll_s
        self.run_id = run["id"]
        self.mode = run["mode"]
        self.instruction = str(run.get("instruction") or "").strip()
        self.workspace = workspace
        self.pid = workspace["project_id"]
        self.log = log
        self.engine = engine
        self.data: dict = dict(run.get("data") or {})
        self.queue: asyncio.Queue = asyncio.Queue()
        self.conversation_watcher: Watcher | None = None
        self.project_watcher: Watcher | None = None
        self.task: asyncio.Task | None = None
        self.state = run.get("state") or "queued"
        self.nodes: dict[str, dict] = {}
        self.forced: dict[str, str] = {}
        self.results: dict[str, str] = dict(self.data.get("results") or {})
        self.current_step = ""
        self.done_seen: set[str] = set()
        self.last_steps = ""
        self.session_state = "idle"
        self.busy_seen = False
        self.forward_replies = False
        self.task_states: dict[str, str] = {}
        # command task -> its execution record (CM ``exec_id``, from ``command.progress``)
        self.task_execs: dict[str, str] = {}
        # steps whose command ran in this run and found nothing to change (see the module docstring)
        self.settled: set[str] = set(self.data.get("settled") or [])
        # steps an earlier build finished, as the run started, and those of them this run ran its command for
        self.done_before: set[str] = set(self.data.get("done_before") or [])
        self.ran: set[str] = set(self.data.get("ran") or [])
        # steps whose command took the run's instruction
        self.instructed: set[str] = set(self.data.get("instructed") or [])
        # the last round of the current step ran its command to the end and wrote nothing
        self.empty_round = False
        self.flow_dirty = True
        self.materials_dirty = False
        self.start_entries: dict[str, dict] = {}
        self.check: dict | None = None
        self.check_head = ""
        self.last_error = ""
        # FL-01 ``stage`` (the engine's linear stage) at the last flow read
        self.stage = ""
        # the assistant's last words in the round the last action started (cleaned)
        self.last_reply = ""
        # actions this driver sent, and the last words it passed on (not twice)
        self.actions_sent = 0
        self.words_sent = ""
        self.answered = asyncio.Event()

    # ---- lifecycle ----

    def start(self) -> None:
        self.task = asyncio.create_task(self._main())

    async def _main(self) -> None:
        try:
            await self._set_state("running")
            await self._prepare()
            if self.mode == "auto":
                await self._auto()
            else:
                await self._guided()
            await self._conclude()
        except asyncio.CancelledError:
            raise
        except RunCancelled:
            await self._finish("cancelled")
        except StepFailed as exc:
            self.forced[exc.step] = "failed"
            await self._emit_steps()
            last_words = ""
            with contextlib.suppress(ApiError, httpx.HTTPError):  # the run still has to end with ``finished``
                last_words = await self._last_words()
            if last_words:
                await self.log.emit("message", {"text": last_words})
            await self._finish("failed", exc.code, exc.message)
        except ApiError as exc:
            if exc.code == "auth_required":
                await self._detach()
            else:
                logger.warning("run %s failed: %s %s", self.run_id, exc.code, exc.message)
                await self._finish("failed", exc.code, exc.message)
        except Exception:  # noqa: BLE001 - a broken run must still end with a finished event
            logger.exception("run %s crashed", self.run_id)
            await self._finish("failed", "internal", "适配服务内部错误")
        finally:
            await self._stop_watchers()
            self.manager.forget_driver(self.run_id, self)

    async def _stop_watchers(self) -> None:
        for watcher in (self.conversation_watcher, self.project_watcher):
            if watcher is not None:
                await watcher.stop()

    async def _set_state(self, state: str, reason: str | None = None) -> None:
        if state == self.state and reason is None:
            return
        self.state = state
        self.store.set_run_state(self.run_id, state)
        data = {"state": state}
        if reason:
            data["reason"] = reason
        await self.log.emit("state", data)

    async def _finish(self, state: str, code: str = "", message: str = "") -> None:
        """The run's last event; ``error`` is ``{code, message}`` as in ontology-agent/v1 §5."""
        if self.log.closed:
            return
        data: dict[str, Any] = {"state": state}
        if code:
            data["error"] = {"code": code, "message": message}
        self.store.set_run_state(self.run_id, state, message or None, finished=True)
        self.state = state
        await self.log.emit("finished", data)
        await self.log.close()

    async def _detach(self) -> None:
        """No usable delegation: stop driving; a request with a fresh token restarts the driver.

        Open event streams end at their next heartbeat, so onto-hub reconnects (with a renewed token).
        """
        self.store.set_run_state(self.run_id, "waiting_user")
        self.state = "waiting_user"
        await self.log.emit("state", {"state": "waiting_user", "reason": "delegation_expired"})
        self.log.detached = True

    def _save(self, **fields: Any) -> None:
        self.data.update(fields)
        self.store.update_run_data(self.run_id, **fields)

    # ---- engine events ----

    async def _watch_conversation(self, conversation_id: str, after: int = 0) -> None:
        if self.conversation_watcher is not None:
            await self.conversation_watcher.stop()
        path = f"api/v1/projects/{self.pid}/conversations/{conversation_id}/events"
        self.conversation_watcher = Watcher(self.engine, path, self.queue, conversation=True, after=after,
                                            backoff_s=self.poll_s)
        self.conversation_watcher.start()
        self.session_state = "idle"

    def _watch_project(self) -> None:
        path = f"api/v1/projects/{self.pid}/events"
        self.project_watcher = Watcher(self.engine, path, self.queue, conversation=False, backoff_s=self.poll_s)
        self.project_watcher.start()

    async def _pump(self, timeout: float) -> bool:
        """Handle engine events for up to ``timeout`` seconds; True when something arrived."""
        try:
            envelope = await asyncio.wait_for(self.queue.get(), timeout)
        except asyncio.TimeoutError:
            return False
        await self._handle(envelope)
        while not self.queue.empty():
            await self._handle(self.queue.get_nowait())
        return True

    async def _last_words(self) -> str:
        """The assistant's last words in the last round: its message can still be on the stream when the
        conversation already reads idle, so take what has arrived and give it one poll if there is none."""
        while not self.queue.empty():
            await self._handle(self.queue.get_nowait())
        if not self.last_reply:
            await self._pump(self.poll_s)
        return self.last_reply

    async def _handle(self, envelope: dict) -> None:
        kind = str(envelope.get("type") or "")
        data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
        if "conversation_id" in envelope:
            if envelope.get("conversation_id") != self.data.get("conversation_id"):
                return
            raw = str(envelope.get("id") or "")
            if raw.isdigit() and int(raw) > int(self.data.get("conv_after") or 0):
                self._save(conv_after=int(raw))
            await self._on_conversation(kind, data)
        else:
            self._on_project(kind, data)

    async def _on_conversation(self, kind: str, data: dict) -> None:
        if kind == "session.state":
            self.session_state = str(data.get("state") or "idle")
            if self.session_state in SESSION_BUSY:
                self.busy_seen = True
            elif self.forward_replies and self.busy_seen:
                self.forward_replies = False  # the round that answered the user's words is over
        elif kind == "session.error":
            self.last_error = str(data.get("message") or "")
        elif kind == "message.assistant":
            text = tr.clean_text(data.get("text_md"))
            if text:
                self.last_reply = text
            if text and self.forward_replies:
                await self.log.emit("message", {"text": text})
        elif kind == "question.asked":
            await self._on_question(data)
        elif kind == "question.answered":
            by = "policy" if data.get("by") == "autobuild_policy" else "user"
            await self._engine_resolved(str(data.get("question_id") or ""), data.get("answer") or {}, by)
        elif kind == "question.withdrawn":
            await self._engine_resolved(str(data.get("question_id") or ""), {}, "policy", withdrawn=True)

    def _on_project(self, kind: str, data: dict) -> None:
        if kind in ("flow.updated", "stream.reset", "workspace.changed"):
            self.flow_dirty = True
        if kind in ("materials.updated", "stream.reset"):
            self.materials_dirty = True
        if kind == "command.progress" and data.get("task_id"):
            self.task_states[str(data["task_id"])] = str(data.get("state") or "")
            if data.get("exec_id"):
                self.task_execs[str(data["task_id"])] = str(data["exec_id"])

    # ---- questions ----

    async def _on_question(self, question: dict) -> None:
        if question.get("state") not in (None, "open"):
            return
        title = str(question.get("title") or "")
        # a card asks a registered decision with the registered title; its sources are only in the blueprint
        registered: list[dict] = []
        with contextlib.suppress(ApiError):  # the card goes out without them rather than not at all
            registered = await self._blueprint_questions()
        sources = next((item.get("sources") or [] for item in registered if item.get("title") == title), [])
        data = tr.engine_question(question, paths=await self._material_paths(),
                                  sources=[str(item) for item in sources if isinstance(item, str)])
        await self._ask("conversation", str(question.get("question_id") or ""),
                        str(self.data.get("conversation_id") or ""), data)

    async def _blueprint_questions(self) -> list[dict]:
        """BP-01 ``questions[]``; none when the engine cannot read the blueprint (that alone does not stop a build)."""
        try:
            blueprint = await self.engine.blueprint(self.pid)
        except ApiError as exc:
            if exc.code in ("auth_required", "unavailable"):
                raise
            logger.info("run %s: blueprint not readable: %s", self.run_id, exc.message)
            return []
        return [item for item in (blueprint or {}).get("questions") or [] if isinstance(item, dict)]

    async def _material_paths(self) -> list[str]:
        """The engine's material paths (R-01), so anchors keep names with brackets and spaces whole."""
        paths = set(self.store.material_sources(self.workspace["id"]))
        with contextlib.suppress(ApiError):
            paths.update(str(item.get("path") or "") for item in await self.engine.resources(self.pid))
        return sorted(path for path in paths if path)

    async def _ask(self, kind: str, engine_ref: str, conversation_id: str, data: dict) -> None:
        row, created = self.store.add_question(wid=self.workspace["id"], rid=self.run_id, kind=kind,
                                               engine_ref=engine_ref, conversation_id=conversation_id, data=data)
        if not created:
            # a blueprint question stays open in the engine after the run that asked it ended: ask it again here
            if kind != "blueprint" or row["state"] != "open" or row["run_id"] == self.run_id:
                return
            row = self.store.move_question(row["id"], self.run_id) or row
        await self.log.emit("question", {"question_id": row["id"], **data})
        await self._waiting_changed()

    async def _engine_resolved(self, engine_ref: str, answer: dict, by: str, withdrawn: bool = False) -> None:
        """A conversation question answered or dropped in the engine."""
        row = self.store.question_by_ref(self.workspace["id"], "conversation", engine_ref)
        if row is None:
            return
        if withdrawn and await self._carry_to_decision(row):
            return
        await self.resolve(row, answer, by, withdrawn=withdrawn)

    async def _carry_to_decision(self, row: dict) -> bool:
        """An open card the engine dropped unanswered that asks a registered decision still open: it stays open
        for that decision (True). Withdrawing it would show a dead card, and the decision would be asked again."""
        if row["state"] != "open" or row["kind"] != "conversation":
            return False
        if row["data"].get("decision"):
            return True
        try:
            questions = await self._blueprint_questions()
        except ApiError as exc:
            if exc.code == "auth_required":
                raise
            return False
        decision = tr.open_decision(questions, str(row["data"].get("title") or ""))
        if decision is None:
            return False
        self.store.link_decision(row["id"], str(decision["id"]))
        logger.info("run %s: card %s dropped by the engine stays open for decision %s", self.run_id, row["id"],
                    decision["id"])
        return True

    async def resolve(self, row: dict, answer: dict, by: str, *, withdrawn: bool = False) -> None:
        if not self.store.resolve_question(row["id"]):
            return
        data: dict[str, Any] = {"question_id": row["id"], "by": by}
        for key in ("option_id", "option_ids", "custom_text"):
            if answer.get(key):
                data[key] = answer[key]
        if withdrawn:
            data["withdrawn"] = True
        await self.log.emit("question.resolved", data)
        self.answered.set()
        await self._waiting_changed()

    async def _withdraw_stale_questions(self) -> None:
        """The round is over with nothing open: a question still open here timed out or was dropped there."""
        for row in self._open_questions():
            if row["kind"] != "conversation" or row["conversation_id"] != self._cid() or row["data"].get("decision"):
                continue
            if not await self._carry_to_decision(row):
                await self.resolve(row, {}, "policy", withdrawn=True)

    def _open_questions(self) -> list[dict]:
        return self.store.open_questions(self.run_id)

    async def _waiting_changed(self) -> None:
        if self.log.closed:
            return
        await self._set_state("waiting_user" if self._open_questions() else "running")
        await self._emit_steps()

    async def _wait_answers(self, refresh: Callable[[], Any] | None = None) -> None:
        """Until every open question of this run is answered (or withdrawn)."""
        while self._open_questions():
            self.answered.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.answered.wait(), self.poll_s)
            await self._pump(0)
            if refresh is not None:
                await refresh()

    # ---- steps ----

    def _step_state(self, step: str) -> str:
        """The step's state in this run: from FL-01, done as well when this run settled it (``_settle``); a step an
        earlier build finished is pending until this run ran its command (the module docstring)."""
        node = self.nodes.get(tr.NODE[step])
        state = tr.step_state(node)
        if self._rerun(step):
            return "running" if state == "running" else "pending"
        if state == "pending" and step in self.settled and tr.holds(node):
            return "done"
        return state

    def _rerun(self, step: str) -> bool:
        """An earlier build finished the step and this run has not run it yet."""
        return step in self.done_before and step not in self.ran

    def _step_items(self) -> list[dict]:
        waiting = bool(self._open_questions())
        items = []
        for step, title, _node in tr.STEPS:
            base = self._step_state(step)
            state = self.forced.get(step) or base
            if step == self.current_step and state == "pending":
                state = "running"
            if step == self.current_step and waiting and state == "running":
                state = "waiting_user"
            item = {"id": step, "title": title, "state": state}
            if self.results.get(step):
                item["result"] = self.results[step]
            items.append(item)
        return items

    async def _emit_steps(self) -> None:
        if self.log.closed:
            return
        items = self._step_items()
        encoded = json.dumps(items, ensure_ascii=False, sort_keys=True)
        if encoded != self.last_steps:
            self.last_steps = encoded
            await self.log.emit("steps", {"items": items})

    async def _refresh_flow(self) -> None:
        flow = await self.engine.flow(self.pid)
        self.nodes = tr.nodes_by_id(flow)
        self.stage = str(flow.get("stage") or "")
        self.flow_dirty = False
        await self._dismiss_update()
        await self._note_steps()

    async def _note_steps(self) -> None:
        """Steps that became done since the last look get their result and sentence; the steps event follows."""
        for step in tr.BUILD_STEPS:
            state = self._step_state(step)
            if state != "done":
                self.done_seen.discard(step)
                continue
            if step not in self.done_seen:
                self.done_seen.add(step)
                await self._step_done(step)
        await self._emit_steps()

    async def _dismiss_update(self) -> None:
        """FL-03 on ``core.update``: 「这一轮不处理」 only ends the engine's new-materials round and hides the node (it
        changes no node state); this run reads the new materials in its research step instead."""
        node = self.nodes.get(tr.UPDATE_NODE)
        if node is None or node.get("state") in ("running", "skipped") or self.data.get("update_dismissed"):
            return
        with contextlib.suppress(ApiError):
            await self.engine.skip_node(self.pid, tr.UPDATE_NODE, "kb-suite 按主线重新构建")
        self._save(update_dismissed=True)
        self.nodes.pop(tr.UPDATE_NODE, None)

    async def _entries_now(self) -> dict[str, dict]:
        return tr.snapshot(await self.engine.entries(self.pid))

    async def _step_done(self, step: str) -> None:
        """A step became done during this run: its result, a sentence, and for some steps a card event."""
        counts = tr.counts_of(await self.engine.stats(self.pid))
        diff = tr.entries_diff(self.start_entries, await self._entries_now())
        materials = None
        check = None
        if step == "research":
            map_data = await self.engine.material_map(self.pid)
            materials = tr.materials_used(map_data)
            await self._emit_materials(map_data, done=True)
        if step == "validate":
            check = await self._run_check()
        result = tr.step_result(step, counts=counts, diff=diff, materials=materials, check=check)
        if result:
            self.results[step] = result
            self._save(results=self.results)
        if step == "validate":
            return  # the check card says it
        sentence = tr.step_sentence(step, counts=counts, diff=diff, base_label=self._base_label(),
                                    materials=materials, check=check)
        if sentence:
            await self.log.emit("message", {"text": sentence})

    def _base_label(self) -> str:
        version = self.workspace.get("base_version")
        return f"v{version}" if version else ""

    async def _emit_materials(self, map_data: dict | None = None, *, done: bool | None = None) -> None:
        map_data = map_data if map_data is not None else await self.engine.material_map(self.pid)
        if done is None:
            done = self._step_state("research") == "done"
        sources = self.store.material_sources(self.workspace["id"])
        await self.log.emit("materials", tr.materials_event(map_data, sources, done))
        self.materials_dirty = False

    async def _run_check(self) -> dict:
        head = str((await self.engine.stats(self.pid)).get("head") or "")
        if self.check is not None and head and head == self.check_head:
            return self.check
        self.check = await compute_check(self.engine, self.pid)
        self.check_head = head
        await self.log.emit("check", self.check)
        return self.check

    async def _tick(self) -> None:
        """Snapshots that changed since the last look."""
        if self.flow_dirty:
            await self._refresh_flow()
        if self.materials_dirty and self.current_step == "research":
            await self._emit_materials()

    # ---- preparation ----

    async def _prepare(self) -> None:
        self._watch_project()
        stored = self.data.get("start_entries")
        if isinstance(stored, dict):
            self.start_entries = stored
        else:
            self.start_entries = await self._entries_now()
            self._save(start_entries=self.start_entries)
        flow = await self.engine.flow(self.pid)
        self.nodes = tr.nodes_by_id(flow)
        self.stage = str(flow.get("stage") or "")
        if "done_before" not in self.data:
            # a run prepared before this record existed keeps going as it was
            own = () if isinstance(stored, dict) else tr.STEP_IDS if self.mode == "guided" else ("research", "publish")
            self.done_before = {step for step in own
                                if tr.step_state(self.nodes.get(tr.NODE[step])) in ("done", "skipped")}
            self._save(done_before=sorted(self.done_before))
        self.done_seen = {step for step in tr.BUILD_STEPS if self._step_state(step) == "done"}
        await self._dismiss_update()
        await self._emit_steps()
        if self._step_state("research") != "done":
            await self._emit_materials(done=False)
        conversation_id = str(self.data.get("conversation_id") or "")
        if not conversation_id:
            title = "kb-suite · 自主构建前的资料分析" if self.mode == "auto" else "kb-suite · 构建"
            conversation_id = await self.engine.create_conversation(self.pid, title)
            self._save(conversation_id=conversation_id, conv_after=0)
        await self._watch_conversation(conversation_id, int(self.data.get("conv_after") or 0))
        await self._waiting_changed()

    # ---- guided ----

    async def _guided(self) -> None:
        # blueprint questions are asked before the next action (``_drive_step``): its command applies the answers
        for step in tr.BUILD_STEPS:
            await self._drive_step(step)
        await self._before_publish()
        self.current_step = ""

    async def _before_publish(self) -> None:
        """What the last round left for the user, before the publish card.

        The check before each action does not see a decision the last command registered while it ran (validate
        registers them too): ask those here. Their answers go back with BP-02; one more validate round applies them
        (its A5.4 step works through the answered decisions not yet in the documents) and checks again, and may
        register new ones. The assistant's last words that wait for the user go out as a message, card or not."""
        for _ in range(PUBLISH_DECISION_ROUNDS):
            await self._forward_waiting_words()
            asked = {str(item.get("id")) for item in
                     _pending_questions(await self._blueprint_questions(), goal_only=False)}
            self.forced["validate"] = "waiting_user"
            try:
                waited = await self._decisions()
            finally:
                self.forced.pop("validate", None)
                await self._emit_steps()
            answered = [str(item.get("id")) for item in await self._blueprint_questions()
                        if str(item.get("id")) in asked and item.get("answer") and not item.get("applied")]
            if not waited or not answered:
                return
            await self._apply_decisions(answered)

    async def _forward_waiting_words(self) -> None:
        if not self.actions_sent:
            return  # nothing ran in this driver: no last words of ours
        words = await self._last_words()
        if words and words != self.words_sent and tr.asks_user(words):
            self.words_sent = words
            await self.log.emit("message", {"text": words})

    async def _apply_decisions(self, question_ids: list[str]) -> None:
        """One validate round that applies the decisions just answered, then validate until it is done again."""
        self.current_step = "validate"
        tickets = "、".join(tr.decision_ticket(qid) for qid in question_ids)
        action = Action("start", node=tr.NODE["validate"])
        hint = "\n\n".join(part for part in (f"用户刚答了{tickets}：先照答案改好对应的文档并标记落实，再做校验。",
                                             await self._hint("validate", action)) if part)
        task_id = await self._execute("validate", action, hint)
        await self._wait_round(task_id)
        await self._drive_step("validate")

    async def _drive_step(self, step: str) -> None:
        node_id = tr.NODE[step]
        self.current_step = step
        self.last_error = ""
        self.empty_round = False
        attempts = 0
        stuck = 0
        while True:
            await self._refresh_flow()
            if self._rerun(step) and await self._finished_exec(node_id, "") is not None:
                # its command ended while no driver looked (the run was picked up after a restart)
                await self._mark_ran(step)
            state = self._step_state(step)
            if state in ("done", "skipped"):
                return
            if attempts >= STEP_ATTEMPTS:
                reason = self._why_not_done(step)
                raise StepFailed(step, f"「{tr.TITLE[step]}」没能完成" + (f"：{reason}" if reason else ""))
            if await self._decisions():
                continue  # answered meanwhile: look at the flow again before acting
            action = self._pick(await self.engine.suggestions(self.pid, self._cid()), node_id, attempts)
            if action is None and state == "running" and stuck < STUCK_POLLS:
                stuck += 1
                await self._pump(self.poll_s)
                continue
            if action is None:
                action = Action("start", node=node_id)
            if action.kind == "wait":
                if not self._open_questions():
                    await self._pump(self.poll_s)  # the engine's question has not reached us yet
                await self._wait_answers()
                continue
            stuck = 0
            attempts += 1
            task_id = await self._execute(step, action, await self._hint(step, action))
            await self._wait_round(task_id)
            await self._settle(step, task_id)

    async def _settle(self, step: str, task_id: str) -> None:
        """After a round: note that the step's command ran in this run, and when it ran to its end and saved nothing,
        take the engine at its word.

        A step an earlier build finished counts again once this run's conversation has a finished execution of its
        node (S-15 ``state: done``). The engine confirms an agent node only when a round's changes merge into the
        mainline. A command that finds nothing to add (an incremental build whose materials bring no new objects)
        merges nothing, so the node stays ``stale`` (or ``confirmed``, flagged for review after an import) and FL-02
        keeps offering the same refresh. Its done check already holds then: the step counts as done for this run.
        An optional node without output is skipped (FL-03), the way the engine's own page settles it."""
        node_id = tr.NODE[step]
        self.empty_round = False
        unproven = self._rerun(step)
        if not unproven and (not task_id or self._step_state(step) in ("done", "skipped", "running")):
            return
        record = await self._finished_exec(node_id, task_id)
        if record is None:
            return
        if unproven:
            await self._mark_ran(step)
        if not task_id or int((record.get("saved") or {}).get("files") or 0) \
                or self._step_state(step) in ("done", "skipped", "running"):
            return
        self.empty_round = True
        node = self.nodes.get(node_id) or {}
        if tr.holds(node):
            self.settled.add(step)
            self._save(settled=sorted(self.settled))
            logger.info("run %s: %s ran without changes; its step counts as done", self.run_id, node_id)
        elif node.get("optional"):
            try:
                await self.engine.skip_node(self.pid, node_id, "这一步没有可提取的内容")
            except ApiError as exc:
                if exc.code in ("auth_required", "unavailable"):
                    raise
                logger.info("run %s: engine kept %s: %s", self.run_id, node_id, exc.message)
                return
        else:
            return
        await self._refresh_flow()

    async def _mark_ran(self, step: str) -> None:
        self.ran.add(step)
        self._save(ran=sorted(self.ran))
        logger.info("run %s: %s ran in this run", self.run_id, tr.NODE[step])
        await self._note_steps()

    async def _finished_exec(self, node_id: str, task_id: str) -> dict | None:
        """The node's execution record in this run's conversation that ran to its end (S-15 ``state: done``): the
        one the round's command task started; for a round without one (继续, a retry, a resume), the newest."""
        exec_id = ""
        if task_id:
            exec_id = self.task_execs.get(task_id) if self.task_states.get(task_id) == "done" else ""
            if not exec_id:
                # the project stream may have missed the end; the engine lists finished tasks only when asked
                task = next((item for item in await self.engine.tasks(self.pid, "done")
                             if item.get("task_id") == task_id), None)
                if task is None or not task.get("exec_id"):
                    return None
                exec_id = str(task["exec_id"])
                self.task_states[task_id], self.task_execs[task_id] = "done", exec_id
        for record in await self.engine.execs(self.pid, self._cid(), "done"):
            if (record.get("node") or {}).get("id") == node_id and (not exec_id or record.get("id") == exec_id):
                return record
        return None

    async def _hint(self, step: str, action: Action) -> str:
        """What goes with the step's own command besides the user's instruction."""
        if step == "validate" and action.kind in ("start", "command") and self.stage == REPORTS_PENDING_STAGE:
            return REPORTS_PENDING_TEXT
        if step == "research" and action.kind == "start" and self._rerun(step):
            return tr.unread_hint(await self.engine.material_map(self.pid))
        return ""

    def _why_not_done(self, step: str) -> str:
        if self.last_error:
            return self.last_error
        if step == "validate" and self.stage == REPORTS_PENDING_STAGE:
            return "检查报告里还有没处理的问题"
        if self.empty_round:
            return "这一步跑完了，但没有写出内容"
        return ""

    def _cid(self) -> str:
        return str(self.data.get("conversation_id") or "")

    @staticmethod
    def _owns(item: dict, node_id: str) -> bool:
        sid = str(item.get("id") or "")
        return sid == f"refresh:{node_id}" or sid.startswith(f"{node_id}#")

    def _pick(self, suggestions: dict, node_id: str, attempts: int) -> Action | None:
        """What FL-02 says to do now, if it is about this step or about the conversation itself."""
        if suggestions.get("mode") == "waiting_decision":
            return Action("wait")
        primary = suggestions.get("primary") or {}
        action = primary.get("action") or {}
        kind = action.get("type")
        if kind == "retry":
            return Action("retry")
        if kind == "resume_exec" and action.get("exec_id"):
            return Action("resume", exec_id=str(action["exec_id"]))
        if kind != "send":
            return None
        if self._owns(primary, node_id):
            kind = "command" if action.get("command") else "send"
            return Action(kind, node=node_id, text=str(action.get("text") or ""))
        if primary.get("id") == "continue" and attempts:
            return Action("send", text=str(action.get("text") or "继续"))
        return None

    async def _execute(self, step: str, action: Action, hint: str = "") -> str:
        """Send one action for ``step`` to the engine; returns the command task id when there is one.

        The step's first action carries the run's instruction (not validate's: its arguments are entry names)."""
        cid = self._cid()
        self.busy_seen = False
        self.last_reply = ""
        self.actions_sent += 1
        instructed = (bool(self.instruction) and action.kind in ("start", "command", "send")
                      and step != "validate" and step not in self.instructed)
        extra = "\n\n".join(part for part in (self.instruction if instructed else "", hint) if part)
        try:
            if action.kind == "start":
                node = self.nodes.get(action.node)
                target = tr.rerun_target(node) if self._rerun(step) else tr.node_target(node)
                if target and (extra or target != tr.node_target(node)):
                    reply = await self.engine.command(self.pid, cid, target, extra)
                else:
                    reply = await self.engine.start_node(self.pid, action.node, cid)
            elif action.kind == "command":
                reply = await self.engine.command(self.pid, cid, action.text.strip(), extra)
            elif action.kind == "retry":
                reply = await self.engine.retry(self.pid, cid)
            elif action.kind == "resume":
                reply = await self.engine.resume_exec(self.pid, action.exec_id, cid)
            else:
                text = f"{action.text}\n\n{extra}" if extra else action.text
                reply = await self.engine.send_message(self.pid, cid, text)
        except ApiError as exc:
            if exc.code in ("auth_required", "unavailable"):
                raise
            # busy, a guard that says no now, a node that cannot start: the step loop looks again
            logger.info("run %s: engine refused %s: %s", self.run_id, action.kind, exc.message)
            self.last_error = exc.message
            return ""
        if instructed:
            self.instructed.add(step)
            self._save(instructed=sorted(self.instructed))
        return str(((reply or {}).get("task") or {}).get("task_id") or "")

    async def _conversation_state(self) -> tuple[str, list]:
        view = await self.engine.conversation(self.pid, self._cid())
        return str(view.get("state") or "idle"), list(view.get("open_questions") or [])

    async def _task_state(self, task_id: str) -> str:
        if self.task_states.get(task_id) in TASK_DONE:
            return self.task_states[task_id]
        for task in await self.engine.tasks(self.pid):
            if task.get("task_id") == task_id:
                self.task_states[task_id] = str(task.get("state") or "")
        return self.task_states.get(task_id, "")

    async def _wait_round(self, task_id: str = "") -> None:
        """Until the conversation finished the round the last action started (questions are answered meanwhile)."""
        polls = 0
        idle = 0
        while True:
            await self._pump(self.poll_s)
            await self._tick()
            polls += 1
            state, open_questions = await self._conversation_state()
            if state in SESSION_BUSY or open_questions:
                self.busy_seen = True
                idle = 0
                continue
            idle += 1
            await self._withdraw_stale_questions()
            if await self._round_over(task_id, polls, idle):
                break
        await self._refresh_flow()

    async def _round_over(self, task_id: str, polls: int, idle: int) -> bool:
        """The conversation is idle: is the round the last action started over?"""
        if not task_id:
            return self.busy_seen or polls > BUSY_GRACE_POLLS
        task = await self._task_state(task_id)
        if task in TASK_DONE or idle > IDLE_LIMIT_POLLS:
            return True
        # waiting_user here: the command waits for a typed reply; the step loop decides what to do
        return task in ("", "waiting_user") and polls > BUSY_GRACE_POLLS

    # ---- auto ----

    async def _auto(self) -> None:
        if not self.data.get("autobuild_run_id"):
            await self.engine.set_build_mode(self.pid, "L4")
            await self._drive_step("research")
            await self._decisions()
            try:
                preview = await self.engine.autobuild_preview(self.pid, AUTOBUILD_OVERRIDES)
            except ApiError as exc:
                if (exc.extra.get("engine_details") or {}).get("fields", {}).get("scope") == "empty":
                    self.current_step = ""
                    return  # every step after research is already done
                raise
            started = await self.engine.autobuild_start(self.pid, str(preview.get("preview_token") or ""),
                                                        take_over=bool(preview.get("busy")))
            conversation_id = str(started.get("conversation_id") or "")
            self._save(autobuild_run_id=str(started.get("run_id") or ""), conversation_id=conversation_id, conv_after=0)
            await self._watch_conversation(conversation_id, 0)
        await self._follow_autobuild()
        await self._settle_suspensions()
        with contextlib.suppress(ApiError):
            await self.engine.autobuild_acknowledge(self.pid, self.data["autobuild_run_id"])
        self.current_step = ""

    async def _follow_autobuild(self) -> None:
        run_id = str(self.data.get("autobuild_run_id") or "")
        state = ""
        while state not in AUTOBUILD_ENDED:
            await self._pump(self.poll_s)
            run = await self.engine.autobuild_run(self.pid, run_id)
            current = (run.get("current") or {}).get("slice_id")
            self.current_step = tr.STEP_OF_NODE.get(str(current or ""), "")
            await self._refresh_flow()
            await self._refresh_suspensions()
            state = str(run.get("state") or "")
            if state == "paused" and self.state != "waiting_user":
                # the engine paused it (e.g. the user's quota ran out); it continues when resumed there
                await self._set_state("waiting_user", "autobuild_paused")
            elif state == "running" and self.state == "waiting_user" and not self._open_questions():
                await self._set_state("running")
        if state in ("stopped", "converted"):
            raise RunCancelled()
        if state != "completed":
            step = self.current_step or "validate"
            raise StepFailed(step, f"自主构建没有跑完（{state}）", "autobuild_failed")

    async def _refresh_suspensions(self) -> None:
        run_id = str(self.data.get("autobuild_run_id") or "")
        if not run_id:
            return
        for item in await self.engine.suspensions(self.pid, run_id):
            engine_ref = str(item.get("id") or "")
            if item.get("state") == "open":
                await self._ask("suspension", engine_ref, self._cid(), tr.suspension_question(item))
                continue
            row = self.store.question_by_ref(self.workspace["id"], "suspension", engine_ref)
            if row is not None and row["state"] == "open":
                await self.resolve(row, {}, "user")

    async def _settle_suspensions(self) -> None:
        """Suspended questions answered after the run ended make the engine redo that part: wait for it."""
        while self._open_questions():
            await self._wait_answers(self._refresh_suspensions)
            await self._wait_round()

    # ---- blueprint questions: the goal question, registered decisions ----

    async def _decisions(self) -> bool:
        """Ask the blueprint's unanswered questions and wait for the answers; True when it waited.

        ``guided`` asks every one: a decision the assistant registered (``blueprint.py ask``) without putting it on a
        card stays unanswered in the engine, which builds on regardless. ``auto`` asks the goal question only;
        the engine's policy decides the rest."""
        wrote = await self._write_deferred()
        pending = _pending_questions(await self._blueprint_questions(), goal_only=self.mode == "auto")
        deferred = {_decision_of(row) for row in self.store.deferred_answers(self.run_id)}
        pending = [item for item in pending if str(item.get("id")) not in deferred]
        if pending:
            open_rows = self._open_questions()
            # already on a card: one the engine dropped (stands for the decision) or one it still waits on
            linked = {str(row["data"]["decision"]) for row in open_rows if row["data"].get("decision")}
            shown = {str(row["data"].get("title") or "") for row in open_rows if row["kind"] == "conversation"}
            paths = await self._material_paths()
            for item in pending:
                if str(item.get("id")) in linked or tr.clean_text(str(item.get("title") or "请确认"), 400) in shown:
                    continue
                await self._ask("blueprint", str(item.get("id")), "", tr.blueprint_question(item, paths=paths))
        if not any(row["kind"] == "blueprint" or row["data"].get("decision") for row in self._open_questions()):
            return wrote
        await self._wait_answers(self._recheck_decisions)
        return True

    async def _write_deferred(self) -> bool:
        """Answers the decision list could not take while the assistant wrote its round: written now, between
        rounds, so the next command applies them. True when one went in."""
        wrote = False
        for row in self.store.deferred_answers(self.run_id):
            try:
                await RunManager.answer_decision(self.engine, self.pid, row, _decision_of(row), row["data"]["deferred"])
                wrote = True
            except ApiError as exc:
                if exc.extra.get("engine_code") == WRITE_LOCKED:
                    continue
                if exc.code in ("auth_required", "unavailable"):
                    raise
                logger.warning("run %s: deferred answer to %s not taken: %s", self.run_id, _decision_of(row),
                               exc.message)
            self.store.defer_answer(row["id"], None)
        return wrote

    async def _recheck_decisions(self) -> None:
        """Decisions answered somewhere else (the engine's own inbox) close their cards here."""
        linked = {str(row["data"]["decision"]): row for row in self._open_questions() if row["data"].get("decision")}
        for item in await self._blueprint_questions():
            answer = item.get("answer") or {}
            if not answer:
                continue
            by = "policy" if answer.get("by") == "auto" else "user"
            row = linked.get(str(item.get("id")))
            if row is not None:
                await self.resolve(row, tr.card_answer(row["data"].get("options") or [], item, answer), by)
                continue
            row = self.store.question_by_ref(self.workspace["id"], "blueprint", str(item.get("id")))
            if row is not None and row["state"] == "open":
                await self.resolve(row, answer, by)

    # ---- conclusion ----

    async def _conclude(self) -> None:
        await self._refresh_flow()
        check = await self._run_check()
        if "validate" not in self.results:
            self.results["validate"] = tr.step_result("validate", counts={}, diff={}, check=check) or ""
        if not check["passed"]:
            self.forced["validate"] = "failed"
            await self._emit_steps()
            await self._finish("failed", "check_failed", f"发布检查有 {tr.failing_count(check)} 项没通过")
            return
        diff = tr.entries_diff(self.start_entries, await self._entries_now())
        await self.log.emit("changes", tr.changes_event(diff))
        counts = tr.counts_of(await self.engine.stats(self.pid))
        await self.log.emit("ready_to_publish", {"counts": counts,
                                                 "delta": tr.counts_delta(counts, self.workspace.get("baseline"))})
        self.forced["publish"] = "waiting_user"
        self.results["publish"] = "等你确认"
        await self._emit_steps()
        await self._finish("completed")


# ---------------------------------------------------------------------------
# manager
# ---------------------------------------------------------------------------


class RunManager:
    def __init__(self, store: Store, engine_for: Callable[[Principal], EngineClient], *, poll_s: float = 5.0) -> None:
        self.store = store
        self.engine_for = engine_for
        self.poll_s = poll_s
        self.logs: dict[str, RunLog] = {}
        self.drivers: dict[str, RunDriver] = {}

    def log(self, run: dict) -> RunLog:
        log = self.logs.get(run["id"])
        if log is None:
            log = RunLog.load(run["id"], self.store, closed=finished(run))
            self.logs[run["id"]] = log
        return log

    def forget_driver(self, run_id: str, driver: RunDriver) -> None:
        if self.drivers.get(run_id) is driver:
            self.drivers.pop(run_id, None)

    def ensure_driver(self, run: dict, workspace: dict) -> RunDriver | None:
        """A live driver for an active run (after a restart or a lapsed delegation, a new one picks it up)."""
        if finished(run):
            return None
        driver = self.drivers.get(run["id"])
        if driver is not None:
            return driver
        engine = self.engine_for((run["tenant"], run["user"]))
        log = self.log(run)
        log.detached = False
        driver = RunDriver(self, run, workspace, log, engine)
        self.drivers[run["id"]] = driver
        driver.start()
        return driver

    async def start(self, workspace: dict, principal: Principal, mode: str, instruction: str) -> dict:
        if self.store.active_run(workspace["id"]) is not None:
            raise ApiError("conflict", "这个工作区有一次构建还没结束")
        run = self.store.add_run(wid=workspace["id"], mode=mode, instruction=instruction,
                                 tenant=principal[0], user=principal[1])
        self.ensure_driver(run, workspace)
        return run

    async def cancel(self, run: dict, workspace: dict, principal: Principal) -> None:
        if finished(run):
            return
        # the driver stops first: interrupted, the conversation reads idle and a live driver would send the next step
        driver = self.drivers.pop(run["id"], None)
        if driver is not None and driver.task is not None:
            driver.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await driver.task
        run = self.store.run(run["id"]) or run
        engine = self.engine_for(principal)
        data = run.get("data") or {}
        try:
            if data.get("autobuild_run_id"):
                await engine.autobuild_stop(workspace["project_id"], data["autobuild_run_id"])
            elif data.get("conversation_id"):
                await engine.interrupt(workspace["project_id"], data["conversation_id"])
        except ApiError as exc:
            if exc.code in ("auth_required", "unavailable"):
                raise
            logger.info("cancel %s: engine said %s", run["id"], exc.message)
        log = self.log(run)
        if not log.closed:
            self.store.set_run_state(run["id"], "cancelled", finished=True)
            await log.emit("finished", {"state": "cancelled"})
            await log.close()

    async def steer(self, run: dict, workspace: dict, principal: Principal, text: str) -> dict:
        conversation_id = (run.get("data") or {}).get("conversation_id")
        if finished(run) or not conversation_id:
            raise ApiError("conflict", "这次构建不在进行中")
        driver = self.drivers.get(run["id"])
        if driver is not None:
            driver.forward_replies = True
        reply = await self.engine_for(principal).send_message(workspace["project_id"], conversation_id, text)
        return {"ok": True, "delivery": reply.get("delivery")}

    async def answer(self, question: dict, workspace: dict, principal: Principal, body: dict) -> dict:
        if question["state"] != "open":
            raise ApiError("conflict", "这个问题已经回答过或已失效")
        answer = _checked_answer(question["data"], body)
        engine = self.engine_for(principal)
        pid = workspace["project_id"]
        decision_id = str(question["data"].get("decision") or "")
        if question["kind"] == "conversation" and not decision_id:
            try:
                await engine.answer(pid, question["conversation_id"], question["engine_ref"], answer)
            except ApiError as exc:
                if exc.extra.get("engine_code") != "question_gone":
                    raise
                # the engine dropped the card just now: a registered decision still takes the answer
                decision_id = await self._carry(engine, pid, question)
                if not decision_id:
                    await self._withdrawn(question)
                    raise
                await self.answer_decision(engine, pid, question, decision_id, answer)
        elif question["kind"] in ("blueprint", "conversation"):
            try:
                await self.answer_decision(engine, pid, question, decision_id or question["engine_ref"], answer)
            except ApiError as exc:
                if exc.extra.get("engine_code") != WRITE_LOCKED or question["run_id"] not in self.drivers:
                    raise
                # the assistant is still writing this round: the run writes the answer before its next action
                self.store.defer_answer(question["id"], answer)
        else:
            single = {key: answer[key] for key in ("option_id", "custom_text") if answer.get(key)}
            await engine.answer_suspension(pid, question["engine_ref"], single)
        run = self.store.run(question["run_id"])
        driver = self.drivers.get(question["run_id"])
        if driver is not None:
            await driver.resolve(question, answer, "user")
        elif run is not None:
            await self._resolve_offline(run, question, answer)
        return {"question_id": question["id"], "state": "resolved"}

    @staticmethod
    async def answer_decision(engine: EngineClient, pid: str, question: dict, decision_id: str, answer: dict) -> None:
        """BP-02 for a decision, the card's option taken to the decision's own option ids."""
        blueprint = await engine.blueprint(pid) or {}
        decision = next((item for item in blueprint.get("questions") or []
                         if isinstance(item, dict) and str(item.get("id")) == decision_id), {})
        reply = tr.decision_reply(question["data"].get("options") or [], decision, answer)
        await engine.answer_blueprint(pid, str(blueprint.get("revision") or ""), {"question_id": decision_id, **reply})

    async def _carry(self, engine: EngineClient, pid: str, question: dict) -> str:
        """The registered decision, still open, that a dropped card asks; the card is linked to it."""
        blueprint = await engine.blueprint(pid) or {}
        decision = tr.open_decision(blueprint.get("questions") or [], str(question["data"].get("title") or ""))
        if decision is None:
            return ""
        self.store.link_decision(question["id"], str(decision["id"]))
        return str(decision["id"])

    async def _withdrawn(self, question: dict) -> None:
        driver = self.drivers.get(question["run_id"])
        if driver is not None:
            await driver.resolve(question, {}, "policy", withdrawn=True)
            return
        run = self.store.run(question["run_id"])
        if run is not None and self.store.resolve_question(question["id"]):
            log = self.log(run)
            if not log.closed:
                await log.emit("question.resolved", {"question_id": question["id"], "by": "policy", "withdrawn": True})

    async def _resolve_offline(self, run: dict, question: dict, answer: dict) -> None:
        if not self.store.resolve_question(question["id"]):
            return
        log = self.log(run)
        if not log.closed:
            await log.emit("question.resolved", {"question_id": question["id"], "by": "user", **answer})

    async def shutdown(self) -> None:
        for driver in list(self.drivers.values()):
            if driver.task is not None:
                driver.task.cancel()
        for driver in list(self.drivers.values()):
            if driver.task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await driver.task
        self.drivers.clear()


def _pending_questions(questions: list[dict], *, goal_only: bool) -> list[dict]:
    """The blueprint questions nobody answered; ``goal_only``: just the goal question (never answered by policy)."""
    return [item for item in questions
            if not item.get("answer") and item.get("id") and (item.get("kind") == "goal" or not goal_only)]


def _decision_of(row: dict) -> str:
    """The decision a question row answers: its own ref for a decision card, the linked one for a dropped card."""
    return str(row["data"].get("decision") or row["engine_ref"])


def finished(run: dict) -> bool:
    return run.get("finished_at") is not None


def _checked_answer(question: dict, body: dict) -> dict:
    """``{option_id}`` or ``{custom_text}`` (``option_ids`` for multi-select), checked against the question."""
    options = {str(item.get("id")) for item in question.get("options") or []}
    option_id = str(body.get("option_id") or "")
    given = body.get("option_ids")
    option_ids = [str(item) for item in given] if isinstance(given, list) else []
    custom = str(body.get("custom_text") or "").strip()
    chosen = [option_id] if option_id else option_ids
    if not chosen and not custom:
        raise ApiError("bad_request", "要选一个选项或写下回答")
    if any(item not in options for item in chosen):
        raise ApiError("bad_request", "选项不存在")
    if custom and not question.get("allow_custom", True):
        raise ApiError("bad_request", "这个问题只能从选项里选")
    if len(chosen) > 1 and not question.get("multi"):
        raise ApiError("bad_request", "这个问题只能选一个")
    answer: dict[str, Any] = {}
    if option_id:
        answer["option_id"] = option_id
    elif option_ids:
        answer["option_ids"] = option_ids
    if custom:
        answer["custom_text"] = custom
    return answer
