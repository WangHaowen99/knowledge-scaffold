"""Sessions, runs, cards and evidence behind the ontology-agent/v1 API, with the permission checks.

Who may do what:
- a session belongs to the user who first used it; only that user (or ``onto-admin``) reads its context,
  runs, cards and evidence. A package ``owner`` may also read evidence of runs on the package.
- starting a modeling run needs ``write`` and the ``builder`` role on the chosen package; a consumer run
  needs ``read`` and the ``asker`` role.
- card actions: see ``cards.types.ACTIONS``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import datetime, timezone
from typing import Any

from onto_kit.caller import Caller
from onto_kit.errors import ApiError
from onto_kit.sse import Event, EventLog

from ..cards import types as ct
from ..cards.store import new_id, public
from .consumer import ConsumerFlow
from .context import ActionCall, RunContext, RunHandle, Services
from .http import Who
from .identity import Identity
from .modeling import ModelingFlow
from .ports import role_at_least

logger = logging.getLogger(__name__)

AGENT_IDS = {"modeling": "kb-modeling", "consumer": "kb-consumer"}
ADMIN_ROLE = "onto-admin"
ROLE_WORDS = {"asker": "提问", "builder": "构建", "owner": "管理"}
CANCEL_WAIT_S = 5.0
SWEEP_EVERY_S = 600.0


def _iso(at: float | None) -> str | None:
    if at is None:
        return None
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds")


def empty_context() -> dict:
    return {"agent": None, "kbs": [], "package": None, "connectors": []}


class Runs:
    def __init__(self, services: Services) -> None:
        self.s = services
        self.handles: dict[str, RunHandle] = {}
        self._swept = 0.0
        # packages a run marked as building when onto-hub stopped (``release_orphans`` clears them)
        self._orphaned: set[str] = set()
        self._recover()

    # ---- housekeeping -------------------------------------------------------------------

    def _recover(self) -> None:
        """Runs that were going when onto-hub stopped cannot continue: mark them failed."""
        for run in self.s.db.unfinished_runs():
            self.s.db.set_run_state(run["run_id"], "failed", finished_at=time.time(),
                                    error={"code": "interrupted", "message": "onto-hub 重启，这次运行中断了"})
            package_id = (run.get("package") or {}).get("id") if run.get("agent") == "modeling" else None
            if package_id:
                self._orphaned.add(str(package_id))

    async def release_orphans(self) -> None:
        """The packages those runs were building are no longer building (called once the app has started)."""
        for package_id in sorted(self._orphaned):
            try:
                await self.s.registry.set_building(package_id, run_id=None, progress=None)
            except ApiError as exc:  # a package deleted meanwhile has nothing to clear
                logger.info("building state of %s not cleared: %s", package_id, exc.code)
        self._orphaned.clear()

    def sweep(self) -> None:
        now = time.time()
        if now - self._swept < SWEEP_EVERY_S:
            return
        self._swept = now
        keep = self.s.settings.event_retention_s
        for run_id in [r for r, h in self.handles.items() if h.finished_at and now - h.finished_at > keep]:
            self.handles.pop(run_id, None)
            self.s.cards.forget_run(run_id)
        self.s.db.prune(now - self.s.settings.evidence_retention_days * 86400)

    # ---- identity and ownership -----------------------------------------------------------

    def identity(self, caller: Caller) -> Identity:
        access = self.s.settings.access
        return Identity.of(caller, verifier=access.verifier, token_url=self.s.settings.swarm_token_url,
                           transport=self.s.settings.transport)

    @staticmethod
    def _user(caller: Caller) -> str:
        return caller.require_user()

    @staticmethod
    def _check_owner(caller: Caller, owner: str | None) -> None:
        if owner and owner != caller.user and not caller.has_role(ADMIN_ROLE):
            raise ApiError("forbidden", "这个会话不是你的")

    def _session(self, caller: Caller, session_id: str) -> dict | None:
        session = self.s.db.get_session(session_id)
        if session is not None:
            self._check_owner(caller, session.get("owner"))
        return session

    async def _require_role(self, caller: Caller, package_id: str, role: str) -> None:
        if caller.has_role(ADMIN_ROLE):
            return
        found = await self.s.registry.role_of(caller, package_id)
        if not role_at_least(found, role):
            raise ApiError("forbidden", f"你在这个本体包上没有{ROLE_WORDS.get(role, role)}权限")

    # ---- session context (§3) ----------------------------------------------------------------

    async def get_context(self, caller: Caller, session_id: str) -> dict:
        caller.require("read")
        self._user(caller)
        session = self._session(caller, session_id)
        if session is None:
            return {**empty_context(), "locked": False}
        return {**empty_context(), **(session.get("context") or {}), "agent": session.get("agent"),
                "locked": bool(session.get("locked"))}

    async def put_context(self, caller: Caller, session_id: str, body: dict) -> dict:
        caller.require("read")
        user = self._user(caller)
        session = self._session(caller, session_id) or {"session_id": session_id, "owner": user, "agent": None,
                                                         "context": {}, "locked": False, "engine": {}}
        agent = body.get("agent") or session.get("agent")
        if session.get("locked"):
            self._check_locked(session, body, agent)
        package = body.get("package")
        if package:
            await self._check_package(caller, agent, package)
        session["agent"] = agent
        context = {k: body.get(k) for k in ("kbs", "connectors")}
        context["kbs"] = context["kbs"] or []
        context["connectors"] = context["connectors"] or []
        context["package"] = (session.get("context") or {}).get("package") if session.get("locked") else package
        session["context"] = context
        self.s.db.put_session(session)
        return await self.get_context(caller, session_id)

    @staticmethod
    def _check_locked(session: dict, body: dict, agent: str | None) -> None:
        if session.get("agent") and agent != session.get("agent"):
            raise ApiError("conflict", "会话已经开始，不能换智能体")
        stored = (session.get("context") or {}).get("package") or {}
        wanted = body.get("package") or {}
        same = stored.get("id") == wanted.get("id") and stored.get("version") == wanted.get("version")
        if wanted and not same:
            raise ApiError("conflict", "会话已经开始，本体包版本已锁定")

    async def _check_package(self, caller: Caller, agent: str | None, package: dict) -> None:
        found = await self.s.registry.get_package(package["id"])
        if found is None:
            raise ApiError("not_found", "本体包不存在")
        await self._require_role(caller, package["id"], "builder" if agent == "modeling" else "asker")
        version = package.get("version")
        if version and await self.s.registry.get_version(package["id"], version) is None:
            raise ApiError("not_found", f"本体包版本 {version} 不存在")

    # ---- runs (§4, §5) ----------------------------------------------------------------------

    def _agent_enabled(self, agent: str) -> bool:
        return bool((self.s.db.get_kv("agents", {}) or {}).get(AGENT_IDS[agent], True))

    async def create(self, caller: Caller, body: dict) -> dict:
        agent = body["agent"]
        caller.require("write" if agent == "modeling" else "read")
        user = self._user(caller)
        self.sweep()
        if not self._agent_enabled(agent):
            raise ApiError("unavailable", "这个智能体已停用")
        session_id = body["session_id"]
        session = self._session(caller, session_id) or {"session_id": session_id, "owner": user, "agent": agent,
                                                         "context": {}, "locked": False, "engine": {}}
        message = body["message"]
        existing = self.s.db.run_for_message(session_id, message["message_id"])
        if existing is not None:
            return {"run_id": existing["run_id"], "state": existing["state"]}
        if session.get("agent") and session["agent"] != agent:
            raise ApiError("conflict", "这个会话属于另一个智能体")
        if any(h.session_id == session_id and not h.done for h in self.handles.values()):
            raise ApiError("conflict", "这个会话还有一个运行没结束")
        package = (session.get("context") or {}).get("package") or {}
        if package.get("id"):
            await self._require_role(caller, package["id"], "builder" if agent == "modeling" else "asker")
        session["agent"] = agent
        self.s.db.put_session(session)
        handle = RunHandle(run_id=new_id("run"), session_id=session_id, agent=agent, owner=user,
                           message=str(message["text"]), turn=int(body.get("turn") or 1),
                           identity=self.identity(caller), instructions=str(body.get("instructions") or ""))
        self.s.db.insert_run({"run_id": handle.run_id, "session_id": session_id, "agent": agent,
                              "message_id": message["message_id"], "owner": user, "state": "queued",
                              "created_at": time.time()})
        self.handles[handle.run_id] = handle
        self.s.cards.open_feed(handle.run_id)
        ctx = RunContext(handle, self.s)
        flow = ModelingFlow(ctx, session) if agent == "modeling" else ConsumerFlow(ctx, session)
        handle.task = asyncio.create_task(self._drive(ctx, flow))
        return {"run_id": handle.run_id, "state": handle.state}

    async def _drive(self, ctx: RunContext, flow: Any) -> None:
        try:
            await ctx.set_state("running")
            await flow.run()
            await self._finish(ctx.handle, "completed")
        except asyncio.CancelledError:
            await self._finish(ctx.handle, "cancelled")
        except ApiError as exc:
            await self._finish(ctx.handle, "failed", {"code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001  a flow bug must end the run, not leave it hanging
            logger.exception("run %s failed", ctx.handle.run_id)
            await self._finish(ctx.handle, "failed", {"code": "internal", "message": "运行出错了"})

    async def _finish(self, handle: RunHandle, state: str, error: dict | None = None) -> None:
        if handle.done:
            return
        handle.state = state
        handle.finished_at = time.time()
        handle.handlers.clear()
        self.s.db.set_run_state(handle.run_id, state, finished_at=handle.finished_at, error=error)
        await handle.log.append("state", {"state": state})
        data: dict[str, Any] = {"state": state}
        if error:
            data["error"] = error
        await handle.log.append("finished", data)
        await handle.log.close()
        await self.s.cards.close_feed(handle.run_id)

    def _run_record(self, caller: Caller, run_id: str) -> dict:
        run = self.s.db.get_run(run_id)
        if run is None:
            raise ApiError("not_found", "运行不存在")
        self._check_owner(caller, run.get("owner"))
        return run

    def get(self, caller: Caller, run_id: str) -> dict:
        caller.require("read")
        run = self._run_record(caller, run_id)
        out = {"run_id": run["run_id"], "session_id": run["session_id"], "agent": run["agent"],
               "state": run["state"], "created_at": _iso(run["created_at"])}
        if run.get("finished_at"):
            out["finished_at"] = _iso(run["finished_at"])
        if run.get("error"):
            out["error"] = run["error"]
        return out

    def events(self, caller: Caller, run_id: str) -> EventLog:
        caller.require("read")
        self._run_record(caller, run_id)
        handle = self.handles.get(run_id)
        if handle is None:
            raise ApiError("not_found", "这次运行的事件已过期")
        return handle.log

    def _live(self, caller: Caller, run_id: str) -> RunHandle:
        self._run_record(caller, run_id)
        handle = self.handles.get(run_id)
        if handle is None or handle.done:
            raise ApiError("conflict", "这次运行已经结束")
        return handle

    async def steer(self, caller: Caller, run_id: str, text: str) -> dict:
        caller.require("read")
        handle = self._live(caller, run_id)
        handle.identity.adopt(caller)
        if handle.on_steer is None:
            handle.steer_queue.append(text)
        else:
            await handle.on_steer(text)
        return {"run_id": run_id, "state": handle.state}

    async def cancel(self, caller: Caller, run_id: str) -> dict:
        """The run's own task stops first (it ends ``cancelled`` and lets go of the package it was building), then
        the downstream run: the other way round, the downstream ``finished`` could end this run as failed."""
        caller.require("read")
        handle = self._live(caller, run_id)
        logger.info("run %s: cancel requested", run_id)
        if handle.task is not None and not handle.task.done():
            handle.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(handle.task), CANCEL_WAIT_S)
        for hook in handle.on_cancel:
            try:
                await hook()
            except ApiError as exc:
                logger.warning("downstream cancel failed: %s", exc.code)
        await self._finish(handle, "cancelled")
        return self.get(caller, run_id)

    # ---- cards (§6) ---------------------------------------------------------------------------

    def _card(self, caller: Caller, card_id: str) -> dict:
        card = self.s.cards.get(card_id)
        if card is None:
            raise ApiError("not_found", "卡片不存在")
        session = self.s.db.get_session(card["session_id"]) or {}
        self._check_owner(caller, session.get("owner"))
        return card

    def card(self, caller: Caller, card_id: str) -> dict:
        caller.require("read")
        return public(self._card(caller, card_id))

    def card_feed(self, caller: Caller, run_id: str) -> EventLog:
        """The live card feed; after it is gone, a closed one replaying each card's current state."""
        caller.require("read")
        self._run_record(caller, run_id)
        log = self.s.cards.feed(run_id)
        if log is not None:
            return log
        replay = EventLog()
        replay.events.extend(_replay_events(self.s.cards.of_run(run_id)))
        replay.closed = True
        return replay

    async def act(self, caller: Caller, card_id: str, action_id: str, args: dict) -> dict:
        card = self._card(caller, card_id)
        spec = ct.action_spec(card["type"], action_id)
        if spec is None:
            raise ApiError("not_found", "这张卡片没有这个动作")
        caller.require(spec.capability)
        self._user(caller)
        enabled = next((a.get("enabled") for a in card["actions"] if a["id"] == action_id), False)
        if not enabled:
            raise ApiError("conflict", "这个动作现在不能用")
        if spec.role:
            package = self._package_of(card)
            if not package:
                raise ApiError("conflict", "这张卡片不属于任何本体包")
            await self._require_role(caller, package, spec.role)
        if spec.live:
            handle = self._live(caller, card["run_id"])
            handler = handle.handlers.get(card_id)
            if handler is None:
                raise ApiError("conflict", "这张卡片已经不能操作了")
            await handler(card_id, action_id, args, ActionCall(identity=self.identity(caller), user=caller.user or ""))
        else:
            await self._passive_action(card, action_id, args)
        return public(self.s.cards.get(card_id) or card)

    def _package_of(self, card: dict) -> str | None:
        handle = self.handles.get(card["run_id"])
        package = handle.package if handle else (self.s.db.get_run(card["run_id"]) or {}).get("package")
        return (package or {}).get("id") or card["state"].get("package_id")

    async def _passive_action(self, card: dict, action_id: str, args: dict) -> None:
        if action_id == "view_changes":
            await self.s.cards.update(card["card_id"], lambda s: s.update(changes_open=True))
        elif action_id == "open_evidence":
            record = self.s.evidence.get(str(args.get("evidence_id") or ""))
            if record is None or record.get("run_id") != card["run_id"]:
                raise ApiError("bad_request", "这张卡片里没有这条证据")

    # ---- evidence (§6.4) -------------------------------------------------------------------------

    async def evidence(self, caller: Caller, evidence_id: str) -> dict:
        caller.require("read")
        self._user(caller)
        record = self.s.evidence.get(evidence_id)
        if record is None:
            raise ApiError("not_found", "证据不存在")
        session = self.s.db.get_session(record["session_id"]) or {}
        if session.get("owner") != caller.user and not caller.has_role(ADMIN_ROLE):
            role = await self.s.registry.role_of(caller, record.get("package_id") or "")
            if role != "owner":
                raise ApiError("forbidden", "只有提问的人和本体包的主人能看这条证据")
        try:
            who = await self.identity(caller).for_audience("kb-gateway", "kb:read")
        except ApiError:
            who = Who(user=caller.user)
        return await self.s.evidence.detail(record, who)


def _replay_events(cards: list[dict]) -> list[Event]:
    return [Event(i + 1, "card", {"card_id": c["card_id"], "rev": c["rev"], "state": c["state"],
                                  "actions": c["actions"]}, time.time()) for i, c in enumerate(cards)]
