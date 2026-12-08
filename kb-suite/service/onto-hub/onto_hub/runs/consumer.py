"""A consumer run.

Lock the package version, check data sources, search the knowledge base, run the consumer, and turn what it
did into the prototype's cards (``task.js`` ``consumeStream`` / ``consumePanel``):
``open_package`` → ``datasource_setup`` (when objects lack a mapping) → ``steps`` → ``reasoning_path`` →
``answer`` → ``evidence_chain``, with the right panel's reference items.

The package is optional, like the knowledge bases: without one the consumer answers from the question and the
knowledge base passages, and the package's steps (``open_package``, data sources, the reasoning path) are left out.

The consumer adapter (contract consumer-agent/v1) runs the question; onto-data (ontology-data/v1) holds the
mappings and the query log; kb-gateway the knowledge base.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
import zipfile
from datetime import datetime, timezone
from typing import Any
from pathlib import PurePosixPath

from onto_kit.errors import ApiError

from ..cards import types as ct
from ..cards.store import iso_now
from ..evidence import format as fmt
from ..evidence import pagetext
from ..evidence import store as ev
from . import answer as ans
from .context import ActionCall, RunContext
from .datasvc import connector_of
from .http import SseEvent, package_zip_url
from .reasoning import EntryIndex, ReasoningPath, filter_values, metric_value

logger = logging.getLogger(__name__)

STEP_LABELS = {"query_data": "查运行数据", "run_script": "运行脚本", "match_rule": "匹配规则",
               "search_kb": "检索知识库"}
STEP_ORDER = list(STEP_LABELS)
# answer text held back (no card yet) while there is no reasoning path card: up to this many characters since the
# last tool call it is taken for the model's narration before calling tools
ANSWER_HOLD_CHARS = 200
CONTEXT_TEXT_MAX = 1500
CONTEXT_ITEMS_MAX = 6
ANSWER_FLUSH_S = 0.2
RECONNECTS = 5
SOURCE_MAX = 20
SCRIPT_SOURCE_MAX = 20000
# what the evidence store sets on a record it keeps: a copy of a hit's record gets its own
_OWN_FIELDS = ("evidence_id", "run_id", "session_id", "package_id", "version")

OBJECTS_SYSTEM = (
    "根据业务问题判断：回答它要查哪些业务对象的运行数据。只能从 objects 里选 key；"
    "related 列出操作、指标、规则各用到哪些对象，可作参考。"
    "问题里按编号或名称点到的具体对象（如「3 号站」是一个换热站）是查询的过滤条件，它所属的对象也要选。"
    '不需要查数据时给空数组。输出 {"objects": [key]}。'
)
# how long the run waits for the model's object choice; without it in time the question's words decide
OBJECTS_MODEL_TIMEOUT_S = 20.0
# a thing by its number: 「3 号站」「三号站」「12号补水泵」; what follows 「号」 is where the object's name ends
_NUMBERED = re.compile(r"(?<![0-9A-Za-z.])([0-9]{1,3}|[零〇一二两三四五六七八九十]{1,3})\s*号\s*([\u4e00-\u9fff]{1,8})")
# more objects than this ending in the same characters: the reference names none of them in particular
NUMBERED_MAX = 3

# consumer-agent/v1 §5: instructions are at most 8000 characters
INSTRUCTIONS_LIMIT = 8000


def _iso(at: float | None = None) -> str:
    moment = datetime.fromtimestamp(at, timezone.utc) if at else datetime.now(timezone.utc)
    return moment.isoformat(timespec="milliseconds")


def _used_objects(index: EntryIndex, entry_id: str, depth: int = 2) -> list[str]:
    """Objects an operation, metric or rule uses, directly or through what it uses (two levels)."""
    found: list[str] = []
    for used in (index.by_id.get(entry_id) or {}).get("uses") or []:
        used_id = str(used.get("id")) if isinstance(used, dict) else str(used)
        if index.type_of(used_id) == "object":
            found.append(used_id)
        elif depth > 1:
            found.extend(_used_objects(index, used_id, depth - 1))
    return found


def keyword_objects(index: EntryIndex, question: str) -> list[str]:
    """Without a model: objects named in the question, and objects used by named operations, metrics, rules."""
    found: list[str] = []
    for entry_id, entry in index.by_id.items():
        names = [entry.get("title"), entry.get("key"), *(entry.get("aliases") or [])]
        if not any(n and len(str(n)) >= 2 and str(n) in question for n in names):
            continue
        if entry.get("type") == "object":
            found.append(entry_id)
        else:
            found.extend(_used_objects(index, entry_id))
    return list(dict.fromkeys(found))


def _names(entry: dict) -> list[str]:
    return [str(n) for n in (entry.get("title"), entry.get("key"), *(entry.get("aliases") or [])) if n]


def _shared_ending(entry: dict, tail: str) -> int:
    """Length of the longest ending of one of the entry's names that ``tail`` starts with (0 when none does)."""
    longest = 0
    for name in _names(entry):
        for size in range(len(name), longest, -1):
            if tail.startswith(name[-size:]):
                longest = size
                break
    return longest


def numbered_objects(index: EntryIndex, question: str) -> list[str]:
    """Objects the question names one of by its number: 「三号站」 is a 换热站 (its name ends in 站), 「7 号补水泵」 a
    补水泵. The question filters by it, so its data is needed even when no operation or metric uses it. The object
    whose name shares the longest ending with the words after 「号」 wins; a tie on one character keeps them all
    (up to ``NUMBERED_MAX``)."""
    objects = index.of_type("object")
    found: list[str] = []
    for _number, tail in _NUMBERED.findall(question or ""):
        best, size = [], 0
        for entry in objects:
            shared = _shared_ending(entry, tail)
            if shared and shared > size:
                best, size = [str(entry["id"])], shared
            elif shared and shared == size:
                best.append(str(entry["id"]))
        if 0 < len(best) <= NUMBERED_MAX:
            found.extend(best)
    return list(dict.fromkeys(found))


def datasource_summary(raw: Any, connector: str, objects: int) -> tuple[str, str]:
    """(card summary 「运行数据库 · AI 配置 3 个对象 · 2 处待确认」, panel meta 「AI 已配置 3 个对象 · 2 处待确认」)."""
    if isinstance(raw, str) and raw.strip():
        return raw.strip(), raw.strip()
    data = raw if isinstance(raw, dict) else {}
    configured = int(data.get("objects") or data.get("configured") or objects)
    pending = int(data.get("pending") or 0)
    tail = f" · {pending} 处待确认" if pending else ""
    card = " · ".join(p for p in (connector, f"AI 配置 {configured} 个对象{tail}") if p)
    return card, f"AI 已配置 {configured} 个对象{tail}"


def _object_brief(entry: dict) -> dict:
    return {"key": entry.get("key"), "title": entry.get("title"), "aliases": entry.get("aliases") or [],
            "summary": str(entry.get("summary") or "")[:80]}


def _related_brief(entry: dict) -> dict:
    """An operation, metric or rule with the keys of what it uses."""
    uses = [u for u in entry.get("uses") or [] if isinstance(u, dict)]
    return {"type": entry.get("type"), "title": entry.get("title"),
            "uses": [str(u.get("id")).split(":", 1)[-1] for u in uses]}


def _date_label(arguments: Any) -> str:
    time_range = arguments.get("time_range") if isinstance(arguments, dict) else None
    start = str((time_range or {}).get("from") or "") if isinstance(time_range, dict) else ""
    return start[5:10] if len(start) >= 10 else ""


class ConsumerFlow:
    def __init__(self, ctx: RunContext, session: dict) -> None:
        self.ctx = ctx
        self.s = ctx.services
        self.session = session
        self.context = session.get("context") or {}
        self.handle = ctx.handle
        self.pid = ""
        self.version = ""
        self.package: dict = {}
        self.version_obj: dict = {}
        self.index = EntryIndex([])
        # without a package the path stays empty and no path card is made
        self.path = ReasoningPath(self.index, [])
        self.calls: dict[str, dict] = {}
        self.records: list[dict] = []
        self.rules_read: set[str] = set()
        self.cards: dict[str, str] = {}
        self.search: dict | None = None
        self.hits_by_kb: dict[str, int] = {}
        self.connector_ref: dict | None = None
        self.datasource_confirmed = asyncio.Event()
        self.tasks: list[asyncio.Task] = []
        self.answer_text = ""
        self.answer_flushed = 0.0
        # answer text since the last tool call started or finished
        self.text_since_tool = 0
        self.engine_run = ""
        self.cursor = 0
        self.interaction: str | None = None
        self.resume = asyncio.Event()
        self.runtime: dict | None = None
        self.data_as_of: str | None = None

    # ---- the run ----------------------------------------------------------------------

    async def run(self) -> None:
        try:
            if await self._lock_version():
                engine_session = await self._open_package()
                await self._check_datasources()
            else:
                await self._references()
                engine_session = await self._engine_session()
            context = await self._search_knowledge()
            await self._run_consumer(engine_session, context)
            await self._finish()
        finally:
            for task in self.tasks:
                task.cancel()

    async def _open_package(self) -> str:
        await self._load_package()
        await self._references()
        objects = (self.version_obj.get("counts") or {}).get("objects") or len(self.index.of_type("object"))
        card = await self.ctx.card(ct.OPEN_PACKAGE, {
            "package": self.package.get("name") or self.pid, "version": self.version, "objects": int(objects),
            "done": False})
        engine_session = await self._engine_session()
        await self.ctx.update_card(card["card_id"], lambda s: s.update(done=True, t_done=iso_now()))
        return engine_session

    async def _lock_version(self) -> bool:
        """Lock the chosen package's version into the session; False when no package is chosen."""
        chosen = self.context.get("package") or {}
        if not chosen.get("id"):
            return False
        self.pid = str(chosen["id"])
        registry = self.s.registry
        self.version = str(chosen.get("version") or await registry.current_version(self.pid) or "")
        if not self.version:
            raise ApiError("bad_request", "这个本体包还没有发布的版本，请先选一个已发布的包")
        version = await registry.get_version(self.pid, self.version)
        if version is None:
            raise ApiError("not_found", f"本体包版本 {self.version} 不存在")
        self.version_obj = version
        if not self.session.get("locked"):
            self.context["package"] = {**chosen, "version": self.version, "mode": "locked"}
            self.session.update(context=self.context, locked=True)
            self.s.db.put_session(self.session)
            await registry.note_session(self.pid, self.version, session_id=self.handle.session_id, agent="kb-consumer")
        await registry.note_question(self.pid, self.version, session_id=self.handle.session_id)
        self.handle.package = {"id": self.pid, "version": self.version}
        self.s.db.set_run_package(self.handle.run_id, self.handle.package)
        return True

    async def _load_package(self) -> None:
        self.package = await self.s.registry.get_package(self.pid) or {"id": self.pid}
        entries = await self.s.registry.entries(self.pid, self.version)
        relations = await self.s.registry.relations(self.pid, self.version)
        self.index = EntryIndex(entries)
        self.path = ReasoningPath(self.index, relations)

    async def _engine_session(self) -> str:
        """The consumer session for the package version, or a package-less one without a package.

        Choosing a package after questions without one starts a new consumer session.
        """
        engine = self.session.get("engine") or {}
        profile = f"{self.pid}@{self.version}" if self.pid else ""
        if engine.get("consumer_session") and engine.get("profile", "") == profile:
            return str(engine["consumer_session"])
        who = await self.handle.identity.hub()
        settings = self.s.settings
        if self.pid:
            await self.s.consumer.put_version(
                who, self.pid, self.version, zip_url=package_zip_url(settings.public_url, self.pid, self.version),
                digest=str(self.version_obj.get("digest") or ""),
                data_gateway={"url": settings.data_gateway_url, "profile": profile,
                              "token_env": settings.data_gateway_token_env})
        session_id = await self.s.consumer.create_session(who, package_id=self.pid, version=self.version,
                                                          title=self.handle.message[:40])
        self.session["engine"] = {**engine, "consumer_session": session_id, "profile": profile}
        self.s.db.put_session(self.session)
        return session_id

    # ---- data sources -----------------------------------------------------------------------

    async def _needed_objects(self) -> list[str]:
        """The objects whose data the question needs: the model's choice (the question's words without one), plus
        every object the question names a thing of by its number (「三号站」 → 换热站), which the query filters by
        and which the model may leave out. No data needed, nothing added."""
        objects = self.index.of_type("object")
        if not objects:
            return []
        known = {str(o.get("key")): str(o["id"]) for o in objects}
        related = [e for e in self.index.by_id.values() if e.get("type") in ("operation", "metric", "rule")]
        payload = {"question": self.handle.message, "objects": [_object_brief(o) for o in objects],
                   "related": [_related_brief(e) for e in related]}
        answer = None
        if self.s.model.available:
            answer = await self.s.model.ask(OBJECTS_SYSTEM, payload, timeout_s=OBJECTS_MODEL_TIMEOUT_S)
        if isinstance(answer, dict) and isinstance(answer.get("objects"), list):
            picked = [known[str(k)] for k in answer["objects"] if str(k) in known]
        else:
            picked = keyword_objects(self.index, self.handle.message)
        if not picked:
            return []
        return list(dict.fromkeys([*picked, *numbered_objects(self.index, self.handle.message)]))

    async def _check_datasources(self) -> None:
        needed = await self._needed_objects()
        if not needed:
            return
        keys = [str(self.index.by_id[i].get("key")) for i in needed]
        try:
            who = await self.handle.identity.for_audience("onto-data", "data:read")
            missing, connector = await self.s.data.needs(who, self.pid, self.version, keys)
        except ApiError as exc:
            # the check only helps: without it the run goes on, and a query without a mapping fails as a step
            logger.warning("data source check skipped: %s", exc.code)
            return
        if not missing:
            return
        state = {"objects": [self.index.title(i) for i in needed], "missing": missing, "connector": connector,
                 "mode": None, "log": [], "ready": False, "confirmed": False}
        card = await self.ctx.card(ct.DATASOURCE_SETUP, state)
        self.cards[ct.DATASOURCE_SETUP] = card["card_id"]
        self.ctx.on_action(card["card_id"], self._datasource_action)
        await self.ctx.set_state("waiting_user", "datasource")
        await self.datasource_confirmed.wait()
        await self.ctx.set_state("running")

    async def _datasource_action(self, card_id: str, action: str, args: dict, call: ActionCall) -> None:
        del args
        card = self.s.cards.get(card_id) or {}
        state = card.get("state") or {}
        if state.get("confirmed"):
            raise ApiError("conflict", "数据源已经确认过了")
        link = self.ctx.link(self.pid, self.version, "datasource")
        if action == "auto":
            if state.get("mode") == "ai" and not state.get("ready"):
                raise ApiError("conflict", "AI 正在配置")
            who = await call.identity.for_audience("onto-data", "data:manage")
            job_id = await self.s.data.auto_map(who, self.pid, self.version, list(state.get("missing") or []))
            await self.ctx.update_card(card_id, lambda s: s.update(mode="ai", log=[], ready=False, job_id=job_id),
                                       enable={"auto": False, "manual": False})
            self.tasks.append(asyncio.create_task(self._follow_job(card_id, job_id, who)))
        elif action == "manual":
            await self.ctx.update_card(card_id, lambda s: s.update(mode="manual", link=link),
                                       enable={"confirm": True, "adjust": True})
        elif action == "adjust":
            await self.ctx.update_card(card_id, lambda s: s.update(link=link))
        elif action == "confirm":
            await self._confirm(card_id, state)

    async def _confirm(self, card_id: str, state: dict) -> None:
        if not (state.get("ready") or state.get("mode") == "manual"):
            raise ApiError("conflict", "数据源还没配置好")
        connector = state.get("connector") or {}
        if state.get("mode") == "manual":
            summary = " · ".join(p for p in (str(connector.get("name") or ""), "手动配置") if p)
            meta = "手动配置"
        else:
            summary, meta = state.get("summary") or "", state.get("panel_meta") or ""
        await self.ctx.update_card(card_id, lambda s: s.update(confirmed=True, summary=summary, t_confirmed=iso_now()),
                                   enable={"auto": False, "manual": False, "adjust": False, "confirm": False})
        if connector.get("name"):
            self.connector_ref = {"kind": "connector", "id": connector.get("id"), "title": connector["name"],
                                  "meta": meta}
        await self._references()
        self.datasource_confirmed.set()

    async def _follow_job(self, card_id: str, job_id: str, who) -> None:
        finished: dict | None = None
        try:
            async for event in self.s.data.job_events(who, job_id):
                data = event.data if isinstance(event.data, dict) else {}
                if event.type == "log":
                    await self._job_log(card_id, data.get("status"), data.get("text"), data.get("result"))
                elif event.type == "step" and data.get("state") == "failed":
                    await self._job_log(card_id, "warn", f"{data.get('id')} 没有完成", data.get("result"))
                elif event.type == "finished":
                    finished = data
                    break
        except ApiError as exc:
            await self._job_log(card_id, "warn", f"AI 配置中断：{exc.message}", None)
        card = self.s.cards.get(card_id) or {}
        state = card.get("state") or {}
        connector = connector_of(finished) or state.get("connector") or {}
        summary, meta = datasource_summary((finished or {}).get("summary"), str(connector.get("name") or ""),
                                           len(state.get("missing") or []))
        if finished is None:
            summary, meta = "AI 配置没有完成", "AI 配置没有完成"
        await self.ctx.update_card(
            card_id, lambda s: s.update(ready=True, summary=summary, panel_meta=meta, connector=connector or None),
            enable={"adjust": True, "confirm": True, "auto": finished is None, "manual": True})

    async def _job_log(self, card_id: str, status: Any, text: Any, result: Any) -> None:
        line = {"status": "ok" if status in (None, "ok") else "warn", "text": str(text or ""),
                "result": "" if result is None else str(result), "t": iso_now()}
        await self.ctx.update_card(card_id, lambda s: s.setdefault("log", []).append(line))

    # ---- knowledge base -----------------------------------------------------------------------

    async def _search_knowledge(self) -> list[dict]:
        kbs = [kb for kb in self.context.get("kbs") or [] if kb.get("kb_id")]
        if not kbs:
            return []
        started = time.time()
        self.search = {"t0": _iso(started), "target": " · ".join(str(kb.get("name") or "") for kb in kbs),
                       "hits": 0, "state": "running"}
        names = {kb["kb_id"]: str(kb.get("name") or "") for kb in kbs}
        try:
            who = await self.handle.identity.for_audience("kb-gateway", "kb:read")
            hits = await self.s.kb.search(who, query=self.handle.message, kb_ids=list(names),
                                          top_k=min(self.s.settings.search_top_k, CONTEXT_ITEMS_MAX))
        except ApiError as exc:
            logger.warning("knowledge search failed: %s", exc.code)
            self.search.update(state="failed", t1=_iso(), result="检索失败")
            return []
        context = []
        for hit in hits[:CONTEXT_ITEMS_MAX]:
            record = self._hit_record(hit, names)
            context.append({"id": record["evidence_id"], "text": str(hit.get("content") or "")[:CONTEXT_TEXT_MAX],
                            "source": record["cite_label"]})
            kb_id = str(hit.get("kb_id") or "")
            self.hits_by_kb[kb_id] = self.hits_by_kb.get(kb_id, 0) + 1
        self.search.update(state="done", t1=_iso(), hits=len(context), result=f"{len(context)} 处命中")
        await self._references()
        return context

    def _hit_record(self, hit: dict, kb_names: dict[str, str]) -> dict:
        pages = [loc.get("page") for loc in hit.get("locators") or [] if isinstance(loc, dict)]
        page = next((p for p in pages if isinstance(p, int)), None)
        header = str(hit.get("context_header") or "")
        locator = header.rsplit(">", 1)[-1].rsplit("/", 1)[-1].strip() if header else None
        doc = {"kind": "kb", "kb_id": hit.get("kb_id"), "doc_id": hit.get("doc_id"),
               "title": hit.get("title") or hit.get("file_name") or "",
               "kb_name": kb_names.get(str(hit.get("kb_id")), ""), "folder": None, "page": page, "locator": locator}
        record = ev.source_record(doc, quote=str(hit.get("content") or "")[:300], anchor=hit.get("anchor_id"),
                                  origin="search")
        # the passage the consumer got and its pages: the answer's citation is pinned to a paragraph of it
        record["passage"] = str(hit.get("content") or "")[:CONTEXT_TEXT_MAX]
        record["pages"] = sorted({p for p in pages if isinstance(p, int)})
        return self._keep(record)

    def _keep(self, record: dict) -> dict:
        stored = self.s.evidence.add(record, run_id=self.handle.run_id, session_id=self.handle.session_id,
                                     package_id=self.pid, version=self.version)
        self.records.append(stored)
        return stored

    # ---- the consumer run ------------------------------------------------------------------------

    def _instructions(self) -> str:
        """The host's system prompt, then the package's answer guide (ontology-agent/v1 §4), at most 8000 chars."""
        guide_of = getattr(self.s.registry, "answer_guide", None)
        guide = ""
        if guide_of is not None and self.pid:
            try:
                guide = str((guide_of(self.pid) or {}).get("text") or "")
            except ApiError:
                guide = ""
        text = "\n\n".join(part.strip() for part in (self.handle.instructions, guide) if part and part.strip())
        return text[:INSTRUCTIONS_LIMIT]

    async def _run_consumer(self, engine_session: str, context: list[dict]) -> None:
        notes = list((self.session.get("engine") or {}).get("notes") or []) + self.handle.steer_queue
        self.handle.steer_queue = []
        if notes:
            context = context + [{"id": f"note{i + 1}", "text": n, "source": "用户补充"} for i, n in enumerate(notes)]
            engine = self.session.get("engine") or {}
            engine["notes"] = []
            self.s.db.put_session(self.session)
        who = await self.handle.identity.hub()
        self.engine_run = await self.s.consumer.start_run(
            who, engine_session, question=self.handle.message, context=context,
            instructions=self._instructions() or None, idempotency_key=f"{self.handle.run_id}:run")
        self.handle.on_steer = self._steer
        self.handle.on_cancel.append(self._cancel)
        failures = 0
        while True:
            finished: dict | None = None
            try:
                who = await self.handle.identity.hub()
                async for event in self.s.consumer.run_events(who, self.engine_run, after=self.cursor):
                    self.cursor = max(self.cursor, event.seq)
                    failures = 0
                    finished = await self._on_event(event)
                    if finished is not None:
                        break
            except ApiError as exc:
                if exc.code != "unavailable":
                    raise
                logger.warning("consumer event stream broke: %s", exc.message)
            if finished is None:
                failures += 1
                if failures > RECONNECTS:
                    raise ApiError("unavailable", "消费适配服务的事件流一直断开")
                await asyncio.sleep(min(8.0, 0.5 * 2 ** (failures - 1)))
                continue
            if await self._on_finished(finished):
                return

    async def _on_finished(self, data: dict) -> bool:
        state = str(data.get("state") or "completed")
        usage = data.get("usage") or {}
        if usage:
            await self.ctx.usage(int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0))
        if state == "awaiting_input":
            self.resume.clear()
            await self.resume.wait()
            return False
        if state == "completed":
            if not self.answer_text.strip() and data.get("content"):
                self.answer_text = str(data["content"])
            return True
        error = data.get("error") or {}
        raise ApiError(str(error.get("code") or state), str(error.get("message") or "消费没有完成"))

    async def _on_event(self, event: SseEvent) -> dict | None:
        data = event.data if isinstance(event.data, dict) else {}
        if event.type == "finished":
            return data
        if event.type == "tool.started":
            await self._tool_started(data)
        elif event.type == "tool.finished":
            await self._tool_finished(data)
        elif event.type == "answer.delta":
            await self._answer_delta(str(data.get("text") or ""))
        elif event.type == "interaction":
            await self._interaction(data)
        return None

    # ---- tools ----------------------------------------------------------------------------------

    def _target_id(self, data: dict) -> str | None:
        target = data.get("target") if isinstance(data.get("target"), dict) else {}
        kind = str(data.get("kind") or "")
        key = target.get("key")
        type_hint = target.get("type")
        if kind == "run_script":
            key = (data.get("input") or {}).get("operation_key") or key
            type_hint = "operation"
        if type_hint == "root":
            return None
        return self.index.resolve(type_hint, key)

    @staticmethod
    def _step_kind(kind: str, target_id: str | None) -> str | None:
        if kind in ("query_data", "run_script"):
            return kind
        if kind == "read_ontology" and target_id and target_id.startswith("rule:"):
            return "match_rule"
        return None

    async def _tool_started(self, data: dict) -> None:
        self.text_since_tool = 0
        call_id = str(data.get("call_id") or "")
        kind = str(data.get("kind") or "")
        target_id = self._target_id(data)
        call = {"kind": kind, "target_id": target_id, "input": data.get("input") or {}, "t0": iso_now(),
                "state": "running", "step": self._step_kind(kind, target_id)}
        self.calls[call_id] = call
        changed = False
        if kind == "query_data":
            for object_id in filter_values(self.index, (call["input"] or {}).get("arguments") or call["input"]):
                changed |= self.path.visit(object_id, call["t0"])
        changed |= self.path.visit(target_id, call["t0"])
        if call["step"]:
            await self._update_steps()
        if changed:
            await self._update_path()

    async def _tool_finished(self, data: dict) -> None:
        call = self.calls.get(str(data.get("call_id") or ""))
        if call is None:
            return
        self.text_since_tool = 0
        ok = data.get("status") == "ok"
        call.update(state="done" if ok else "failed", t1=iso_now(), elapsed_ms=int(data.get("elapsed_ms") or 0),
                    summary=str(data.get("summary") or ""))
        output = data.get("output") if isinstance(data.get("output"), dict) else {}
        if data.get("truncated") and call["kind"] in ("query_data", "run_script"):
            output = await self._full_output(str(data.get("call_id")), output)
        if ok:
            await self._collect(call, output)
        if call["step"]:
            await self._update_steps()
        await self._update_path()

    async def _full_output(self, call_id: str, output: dict) -> dict:
        try:
            full = await self.s.consumer.tool_output(await self.handle.identity.hub(), self.engine_run, call_id)
        except ApiError as exc:
            logger.info("full tool output unavailable: %s", exc.code)
            return output
        return {**output, **full} if isinstance(full, dict) else output

    async def _collect(self, call: dict, output: dict) -> None:
        kind = call["kind"]
        if kind == "query_data":
            await self._collect_query(call, output)
        elif kind == "run_script":
            await self._collect_script(call, output)
        elif kind == "read_ontology" and call["step"] == "match_rule":
            await self._collect_rule(call["target_id"])
        elif kind == "search_evidence":
            await self._collect_hits(call, output)

    async def _collect_query(self, call: dict, output: dict) -> None:
        request_ids = [str(r) for r in output.get("request_ids") or []]
        entries: list[dict] = []
        if request_ids:
            who = await self.handle.identity.for_audience("onto-data", "data:read")
            for request_id in request_ids:
                try:
                    entries.extend(await self.s.data.queries(who, request_id))
                except ApiError as exc:
                    logger.info("query log unavailable: %s", exc.code)
        call["rows"] = int(output.get("row_count") or sum(int(e.get("row_count") or 0) for e in entries))
        arguments = (call["input"] or {}).get("arguments") or call["input"]
        for object_id, value in filter_values(self.index, arguments).items():
            self.path.set_value(object_id, value)
        self._note_as_of(arguments, entries)
        if not entries:
            return
        record = self._keep(ev.query_record(entries, connector=entries[0].get("connector")))
        call["record"] = record["evidence_id"]
        call["table"] = fmt.table_of(record["detail"]["queries"][0]["statement"]) if record["detail"]["queries"] else ""
        first = ev.summarize_query(entries[0])
        if first["value"] is not None and call["target_id"]:
            column = first["item"].get("highlight_column") or ""
            self.path.set_value(call["target_id"], f"{column} {fmt.number(round(first['value'], 2))}".strip())
        connector = entries[0].get("connector") or {}
        if connector.get("name") and self.connector_ref is None:
            self.connector_ref = {"kind": "connector", "id": connector.get("id"), "title": connector["name"],
                                  "meta": "", "queries": 0}
        if self.connector_ref is not None and "queries" in self.connector_ref:
            self.connector_ref["queries"] += 1
            self.connector_ref["meta"] = f"查询 {self.connector_ref['queries']} 次"
        await self._references()

    def _note_as_of(self, arguments: Any, entries: list[dict]) -> None:
        time_range = arguments.get("time_range") if isinstance(arguments, dict) else None
        moment = (time_range or {}).get("to") if isinstance(time_range, dict) else None
        moment = moment or next((e.get("at") for e in entries if e.get("at")), None)
        label = fmt.data_as_of(moment)
        if label and (self.data_as_of is None or label > self.data_as_of):
            self.data_as_of = label

    def _script_entry(self, operation_id: str | None, key: Any) -> dict | None:
        operation = self.index.by_id.get(operation_id or "") or {}
        for used in operation.get("uses") or []:
            used_id = str(used.get("id")) if isinstance(used, dict) else str(used)
            if self.index.type_of(used_id) == "script":
                return self.index.by_id[used_id]
        script_id = self.index.resolve("script", key)
        return self.index.by_id.get(script_id or "")

    def _script_source(self, path: str) -> str:
        try:
            with zipfile.ZipFile(self.s.registry.zip_path(self.pid, self.version)) as archive:
                wanted = PurePosixPath(path).parts
                for name in archive.namelist():
                    if wanted and PurePosixPath(name).parts[-len(wanted):] == wanted:
                        return archive.read(name)[:SCRIPT_SOURCE_MAX].decode("utf-8", "replace")
        except (OSError, zipfile.BadZipFile, KeyError) as exc:
            logger.info("script source unavailable: %s", type(exc).__name__)
        return ""

    async def _runtime(self) -> dict:
        if self.runtime is None:
            try:
                self.runtime = await self.s.consumer.runtime()
            except ApiError:
                self.runtime = {}
        return self.runtime

    async def _collect_script(self, call: dict, output: dict) -> None:
        arguments = (call["input"] or {}).get("arguments")
        key = (call["input"] or {}).get("operation_key")
        script = self._script_entry(call["target_id"], key) or {}
        path = str(script.get("path") or (f"scripts/{key}.py" if key else ""))
        # the validated result, else what the script printed (often JSON as text)
        result = fmt.structured(output.get("result") if output.get("result") is not None else output.get("stdout"))
        runtime = await self._runtime()
        record = self._keep(ev.calc_record(
            path=path, version=self.version, elapsed_ms=call["elapsed_ms"], ok=True, arguments=arguments,
            output=result, source=self._script_source(path),
            runtime=runtime))
        call.update(record=record["evidence_id"], script=record["title"],
                    word=fmt.sandbox_word(fmt.effective_sandbox(runtime).get("mode")))
        self.path.set_value(call["target_id"], f"{call['word']} {fmt.seconds(call['elapsed_ms'])}")
        for metric in self.index.of_type("metric"):
            value = metric_value(self.index, str(metric["id"]), result)
            if value is not None:
                self.path.visit(str(metric["id"]), call.get("t1") or iso_now())
                self.path.set_value(str(metric["id"]), value)
        await self._references()

    async def _collect_rule(self, rule_id: str | None) -> None:
        if not rule_id or rule_id in self.rules_read:
            return
        self.rules_read.add(rule_id)
        entry = self.index.by_id.get(rule_id) or {}
        self._keep(ev.rule_record(entry, self.version))
        for item in (entry.get("sources") or [])[:SOURCE_MAX]:
            doc = item.get("doc") if isinstance(item, dict) else None
            if isinstance(doc, dict):
                resolvable = bool(item.get("resolvable", True))
                self._keep(ev.source_record(doc, quote=str(item.get("quote") or ""), anchor=item.get("anchor"),
                                            origin="rule", entry_id=rule_id, resolvable=resolvable))

    async def _collect_hits(self, call: dict, output: dict) -> None:
        changed = False
        for hit in output.get("hits") or []:
            if not isinstance(hit, dict):
                continue
            entry_id = self.index.resolve(hit.get("resource"), hit.get("key"))
            changed |= self.path.visit(entry_id, call.get("t1") or iso_now())
            if entry_id and entry_id.startswith("rule:"):
                await self._collect_rule(entry_id)
        if changed:
            await self._update_path()

    # ---- steps and path cards ------------------------------------------------------------------------

    def _step_item(self, kind: str) -> dict | None:
        if kind == "search_kb":
            if not self.search:
                return None
            item = {"kind": kind, "label": STEP_LABELS[kind], "target": self.search["target"],
                    "result": self.search.get("result", ""), "state": self.search["state"], "t0": self.search["t0"]}
            if self.search.get("t1"):
                item["t1"] = self.search["t1"]
            return item
        calls = [c for c in self.calls.values() if c["step"] == kind]
        if not calls:
            return None
        running = any(c["state"] == "running" for c in calls)
        failed = all(c["state"] == "failed" for c in calls)
        state = "running" if running else ("failed" if failed else "done")
        item = {"kind": kind, "label": STEP_LABELS[kind], "target": self._step_target(kind, calls),
                "result": "" if running else self._step_result(kind, calls), "state": state, "t0": calls[0]["t0"]}
        if not running:
            item["t1"] = max(c.get("t1") or c["t0"] for c in calls)
        return item

    def _step_target(self, kind: str, calls: list[dict]) -> str:
        if kind == "query_data":
            # every query the row count adds up (the done ones once any is done), so 「补水泵 · 一次网」 goes with
            # 72 + 24 = 96 行 and not 「补水泵」 alone
            counted = [c for c in calls if c["state"] == "done"] or calls
            arguments = (counted[0]["input"] or {}).get("arguments") or counted[0]["input"]
            parts = list(dict.fromkeys(c.get("table") or self.index.title(c["target_id"] or "") for c in counted))
            parts.extend(list(filter_values(self.index, arguments).values())[:2])
            parts.append(_date_label(arguments))
            return " · ".join(p for p in parts if p)
        if kind == "run_script":
            names = [c.get("script") or self.index.title(c["target_id"] or "") for c in calls]
            return " · ".join(dict.fromkeys(n for n in names if n))
        names = [self.index.title(c["target_id"] or "") for c in calls]
        return " · ".join(dict.fromkeys(n for n in names if n))

    def _step_result(self, kind: str, calls: list[dict]) -> str:
        done = [c for c in calls if c["state"] == "done"]
        if not done:
            return "失败"
        if kind == "query_data":
            return f"{sum(int(c.get('rows') or 0) for c in done)} 行"
        if kind == "run_script":
            word = done[0].get("word") or "本地"
            if len(done) == 1:
                return f"{word} {fmt.seconds(done[0].get('elapsed_ms'))}"
            return f"{word} {len(done)} 次"
        return "命中" if any(c.get("hit") for c in done) else "已读"

    async def _update_steps(self, *, with_search: bool = False) -> None:
        include_search = with_search or self._search_shown()
        kinds = [k for k in STEP_ORDER if k != "search_kb" or include_search]
        items = [i for i in (self._step_item(k) for k in kinds) if i]
        if not items:
            return
        card_id = self.cards.get(ct.STEPS)
        if card_id is None:
            card = await self.ctx.card(ct.STEPS, {"items": items})
            self.cards[ct.STEPS] = card["card_id"]
            return
        await self.ctx.update_card(card_id, lambda s: s.update(items=items))

    def _search_shown(self) -> bool:
        if ct.STEPS not in self.cards:
            return False
        card = self.s.cards.get(self.cards[ct.STEPS]) or {}
        return any(i.get("kind") == "search_kb" for i in (card.get("state") or {}).get("items") or [])

    async def _update_path(self, *, now: bool = False) -> None:
        """The reasoning path card, once the path has a node, whether or not the answer card is there yet.

        Cards keep the order they are made in: steps → reasoning_path → answer (contract §6.3). The path card waits
        for the steps card (made here with the knowledge search when there is one), unless the answer card is about
        to be made (``now``); the answer card waits for the path card (``_answer_may_open``). A path whose first
        node comes after the answer card still gets its card."""
        if self.path is None or not self.path.nodes:
            return
        state = self.path.state()
        card_id = self.cards.get(ct.REASONING_PATH)
        if card_id is None:
            await self._update_steps(with_search=True)
            if ct.STEPS not in self.cards and not now and ct.ANSWER not in self.cards:
                return
            card = await self.ctx.card(ct.REASONING_PATH, state)
            self.cards[ct.REASONING_PATH] = card["card_id"]
            return
        await self.ctx.update_card(card_id, lambda s: s.update(state))

    # ---- answer ---------------------------------------------------------------------------------------

    async def _answer_delta(self, text: str) -> None:
        if not text:
            return
        self.answer_text += text
        self.text_since_tool += len(text)
        if ct.ANSWER not in self.cards:
            if self._answer_may_open():
                await self._open_answer()
            return
        if time.monotonic() - self.answer_flushed >= ANSWER_FLUSH_S:
            await self._flush_answer()

    def _answer_may_open(self) -> bool:
        """Text before any tool ran is mostly the model saying what it will look up; opening the answer card on it
        puts the answer above the steps and the path. Wait until no tool runs and the path card is out, or the text
        since the last tool call is long enough to be the answer itself (a question that reads no entry)."""
        if any(c["state"] == "running" for c in self.calls.values()):
            return False
        return ct.REASONING_PATH in self.cards or self.text_since_tool >= ANSWER_HOLD_CHARS

    async def _open_answer(self) -> None:
        await self._update_steps(with_search=True)
        await self._update_path(now=True)
        blocks = ans.parse_blocks(self.answer_text)
        card = await self.ctx.card(ct.ANSWER, ans.answer_state(blocks, None, {}, streaming=True))
        self.cards[ct.ANSWER] = card["card_id"]
        self.answer_flushed = time.monotonic()

    async def _flush_answer(self) -> None:
        blocks = ans.parse_blocks(self.answer_text)
        self.answer_flushed = time.monotonic()
        await self.ctx.update_card(self.cards[ct.ANSWER],
                                   lambda s: s.update(ans.answer_state(blocks, None, {}, streaming=True)))

    async def _interaction(self, data: dict) -> None:
        self.interaction = str(data.get("interaction_id") or "")
        options = [str(o.get("label") or "") for o in data.get("options") or [] if isinstance(o, dict)]
        lines = [str(data.get("prompt") or "")] + [f"- {o}" for o in options if o]
        await self.ctx.paragraph("\n".join(line for line in lines if line))
        await self.ctx.set_state("waiting_user", "interaction")

    async def _finish(self) -> None:
        await self._update_steps(with_search=True)
        await self._update_path(now=True)
        blocks = ans.parse_blocks(self.answer_text)
        by_id = {r["evidence_id"]: r for r in self.records}
        linking = await ans.link(self.s.model, blocks, self.records)
        self._pin_sources(blocks, linking, by_id)
        state = ans.answer_state(blocks, linking, by_id, streaming=False)
        if ct.ANSWER in self.cards:
            await self.ctx.update_card(self.cards[ct.ANSWER], lambda s: s.update(state))
        elif blocks:
            card = await self.ctx.card(ct.ANSWER, state)
            self.cards[ct.ANSWER] = card["card_id"]
        hits = ans.cited_rules(linking, by_id)
        await self._mark_rule_hits(hits)
        rows = ans.chain_rows(linking, by_id)
        if rows:
            await self.ctx.card(ct.EVIDENCE_CHAIN, {"package_version": self.version or None,
                                                    "data_as_of": self.data_as_of, "rows": rows})
        await self._references()

    def _pin_sources(self, blocks: list[ans.Block], linking: ans.Linking, by_id: dict[str, dict]) -> None:
        """A knowledge-base passage the answer cites, pinned to the paragraph each citing statement rests on: that
        paragraph gives the page, chapter and clause, and is the one the drawer highlights. Statements of one passage
        resting on different paragraphs get a record each (a copy of the hit's), so each label opens on its own
        paragraph; the group that matches best keeps the hit's record. A hit's page is where its chunk starts, often
        a page or two before the paragraph cited."""
        for evidence_id, owners in ans.citing(blocks, linking).items():
            record = by_id.get(evidence_id)
            if record is None or record["kind"] != "source" or not record.get("passage"):
                continue
            title = str((record["detail"].get("doc") or {}).get("title") or "")
            groups: dict[tuple, list[tuple[tuple[str, int], pagetext.Citation]]] = {}
            for owner, text in owners:
                found = pagetext.cite(record["passage"], list(record.get("pages") or []), [text], title)
                if found is not None:
                    groups.setdefault((found.page, found.quotes), []).append((owner, found))
            ranked = sorted(groups.values(), key=lambda members: -max(found.score for _, found in members))
            base = {key: copy.deepcopy(value) for key, value in record.items() if key not in _OWN_FIELDS}
            for rank, members in enumerate(ranked):
                target = record
                if rank:
                    target = self._keep(copy.deepcopy(base))
                    by_id[target["evidence_id"]] = target
                    ans.recite(linking, [owner for owner, _ in members], evidence_id, target["evidence_id"])
                self._pin(target, max((found for _, found in members), key=lambda found: found.score))

    def _pin(self, record: dict, found: pagetext.Citation) -> None:
        doc = dict(record["detail"].get("doc") or {})
        if found.page is not None:
            doc["page"] = found.page
        if found.locator:
            doc["locator"] = found.locator
        record["detail"].update(doc=doc, quote=found.quote, quotes=list(found.quotes or (found.quote,)),
                                section=found.section)
        record.update(sub=fmt.source_sub(doc), cite_label=fmt.source_label(doc))
        self.s.evidence.save(record)

    async def _mark_rule_hits(self, hits: set[str]) -> None:
        changed = False
        for call in self.calls.values():
            if call["step"] == "match_rule" and call["target_id"] in hits:
                call["hit"] = True
        for rule_id in hits:
            if rule_id in self.rules_read:
                changed |= self.path.visit(rule_id, iso_now())
            changed |= self.path.set_value(rule_id, "命中")
        await self._update_steps(with_search=True)
        if changed:
            await self._update_path()

    # ---- right panel --------------------------------------------------------------------------------

    async def _references(self) -> None:
        items = []
        if self.pid:
            name = self.package.get("name") or (self.context.get("package") or {}).get("name") or self.pid
            items.append({"kind": "package", "id": self.pid, "title": f"{name} v{self.version}",
                          "meta": "本会话锁定此版本", "locked": True})
        for kb in self.context.get("kbs") or []:
            hits = self.hits_by_kb.get(str(kb.get("kb_id")), 0)
            items.append({"kind": "kb", "id": kb.get("kb_id"), "title": kb.get("name"),
                          "meta": f"{hits} 处引用" if hits else "未使用"})
        if self.connector_ref:
            items.append({k: v for k, v in self.connector_ref.items() if k != "queries"})
        scripts: dict[str, list[dict]] = {}
        for call in self.calls.values():
            if call["kind"] == "run_script" and call.get("script"):
                scripts.setdefault(call["script"], []).append(call)
        for script, calls in scripts.items():
            word = calls[0].get("word") or "本地"
            items.append({"kind": "script", "id": script, "title": script, "meta": f"{word}运行 {len(calls)} 次"})
        await self.ctx.reference(items)

    # ---- steer, cancel ------------------------------------------------------------------------------

    async def _steer(self, text: str) -> bool:
        if self.interaction:
            interaction, self.interaction = self.interaction, None
            await self.s.consumer.interact(await self.handle.identity.hub(), self.engine_run, interaction, text=text)
            await self.ctx.set_state("running")
            self.resume.set()
            return True
        engine = self.session.setdefault("engine", {})
        engine.setdefault("notes", []).append(text)
        self.s.db.put_session(self.session)
        return False

    async def _cancel(self) -> None:
        if self.engine_run:
            await self.s.consumer.cancel(await self.handle.identity.hub(), self.engine_run)
