"""「AI 自动配置」 as a job with resumable events (contract ontology-data/v1 §4.3 ``mapping/auto``).

Steps: ``read_schema`` → ``map_objects`` → ``map_attributes`` → ``find_joins`` → ``test``. The result only
fills gaps (objects without a mapping, attributes and relations without one), so it goes into the current
set (「补空不改版」); the trial queries run before the write, and a join they catch fanning out is kept
``pending``.

The model passes of ``map_attributes`` (the tables' open items, each graph connector) are optional: they run side
by side, each within ``llm_review_timeout_s``; one that does not answer in time leaves the rule result and a ``warn``
line, so a slow model costs the job that long once and not once per pass.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from onto_kit.caller import Caller
from onto_kit.errors import ApiError
from onto_kit.sse import EventLog

from ..connectors import kinds
from ..connectors.sensitive import is_sensitive
from ..connectors.sql import SqlConnector
from ..deps import State
from ..llm import data_text, fenced
from . import engine, model, rules
from .joins import SqlProber
from .service import Mappings, add_log, log_entry, now_iso

logger = logging.getLogger(__name__)
JOB_TTL_S = 3600.0
STEPS = ("read_schema", "map_objects", "map_attributes", "find_joins", "test")


@dataclass
class Job:
    id: str
    package_id: str
    version: str
    user: str | None
    events: EventLog = field(default_factory=EventLog)
    created_at: float = field(default_factory=time.time)
    finished: bool = False
    task: asyncio.Task | None = None
    stop_reason: str = ""

    def stop(self, reason: str) -> None:
        self.stop_reason = reason
        if self.task is not None:
            self.task.cancel()


@dataclass
class Source:
    item: dict[str, Any]
    kind: str
    schema: dict[str, Any]
    tables: list[engine.Table] = field(default_factory=list)
    conn: Any = None


class AttrChoice(BaseModel):
    key: str
    table: str | None = None
    column: str | None = None
    confidence: float = Field(default=0.5, ge=0, le=1)


class ObjectChoice(BaseModel):
    key: str
    primary_table: str | None = None
    attributes: list[AttrChoice] = Field(default_factory=list)


class Review(BaseModel):
    objects: list[ObjectChoice] = Field(default_factory=list)


class GraphPick(BaseModel):
    object: str
    part: str | None = None
    kind: str = Field(description="node | relationship")
    target: str = Field(description="节点标签名或关系类型名，不带括号")
    confidence: float = Field(default=0.5, ge=0, le=1)


class GraphReview(BaseModel):
    items: list[GraphPick] = Field(default_factory=list)


def new_job_id() -> str:
    return "job_" + secrets.token_hex(8)


def prune_jobs(jobs: dict[str, Job]) -> None:
    cutoff = time.time() - JOB_TTL_S
    for job_id in [j for j, job in jobs.items() if job.finished and job.created_at < cutoff]:
        jobs.pop(job_id, None)


async def start(state: State, package_id: str, version: str, body: dict[str, Any], caller: Caller) -> Job:
    prune_jobs(state.jobs)
    job = Job(new_job_id(), package_id, version, caller.user)
    state.jobs[job.id] = job
    job.task = asyncio.create_task(_guarded(state, job, body, caller))
    return job


async def _guarded(state: State, job: Job, body: dict[str, Any], caller: Caller) -> None:
    try:
        summary = await AutoRun(state, job, body, caller).run()
        await job.events.append("finished", {"ok": True, "summary": summary})
    except ApiError as exc:
        await job.events.append("log", {"status": "warn", "text": exc.message})
        await job.events.append("finished", {"ok": False, "summary": None,
                                             "error": {"code": exc.code, "message": exc.message}})
    except Exception as exc:  # noqa: BLE001 - a job must always finish its event stream
        logger.exception("auto mapping job %s failed", job.id)
        await job.events.append("finished", {"ok": False, "summary": None,
                                             "error": {"code": "internal", "message": type(exc).__name__}})
    except asyncio.CancelledError:
        if job.stop_reason:
            await job.events.append("finished", {"ok": False, "summary": None,
                                                 "error": {"code": "cancelled", "message": job.stop_reason}})
        raise
    finally:
        job.finished = True
        await job.events.close()


class AutoRun:
    def __init__(self, state: State, job: Job, body: dict[str, Any], caller: Caller) -> None:
        self.state = state
        self.job = job
        self.caller = caller
        self.connector_id = body.get("connector_id")
        self.wanted = [str(k) for k in body.get("objects") or []]
        self.origin = body.get("origin") if body.get("origin") in ("chat", "ai") else "ai"
        self.mappings = Mappings(state)

    async def step(self, step_id: str, state_: str, result: str | None = None) -> None:
        payload: dict[str, Any] = {"id": step_id, "state": state_}
        if result is not None:
            payload["result"] = result
        await self.job.events.append("step", payload)

    async def log(self, status: str, text: str, result: str | None = None) -> None:
        payload: dict[str, Any] = {"status": status, "text": text}
        if result is not None:
            payload["result"] = result
        await self.job.events.append("log", payload)

    # ---- the job ----
    async def run(self) -> dict[str, Any]:
        pid, ver = self.job.package_id, self.job.version
        current = await self.mappings.load(pid, ver, self.caller)
        await self.mappings.ensure_defs(current, self.caller, force=True)
        defs = current.get("defs") or {}
        if not defs:
            raise ApiError("unavailable", "从 onto-hub 取不到这个版本的对象")
        unknown = [k for k in self.wanted if k not in defs]
        if unknown:
            raise ApiError("bad_request", "包里没有这些对象：" + "、".join(unknown))
        targets = self.wanted or [k for k in defs if not _configured(current, k)]

        await self.step("read_schema", "running")
        sources = await self._sources(current)
        await self.step("read_schema", "done", _schema_result(sources))

        await self.step("map_objects", "running")
        plans, graph_items = self._map_objects([defs[k] for k in targets], sources, current)
        await self.step("map_objects", "done", f"{len(plans)} 个对象 → {len({p.primary.name for p in plans})} 张表")

        await self.step("map_attributes", "running")
        for plan in plans:
            engine.assign_attributes(plan)
        reviewed, _ = await asyncio.gather(self._review(plans, sources),
                                           self._review_graph([defs[k] for k in targets], sources, graph_items))
        await self.step("map_attributes", "done", _attr_result(plans, current))

        await self.step("find_joins", "running")
        proposal = copy.deepcopy(current)
        joins = await self._connect(plans, proposal, sources, reviewed)
        joins += await self._relations(proposal, sources)
        _merge_graph(proposal, graph_items)
        graph_count = sum(len(v) for v in graph_items.values())
        if graph_count:
            await self.log("ok", "对上图结构", f"{graph_count} 处")
        await self.step("find_joins", "done", f"{joins} 条")
        built = [model.find_object(proposal, p.defn["key"]) for p in plans]
        built = [b for b in built if b is not None]
        if built:
            mapped = sum(_mapped_count(b) for b in built)
            await self.log("ok", "配置 " + " · ".join(b["key"] for b in built), f"{mapped} 个属性")

        await self.step("test", "running")
        tested, problems = await self._test(proposal, {b["key"] for b in built})
        await self.step("test", "done", f"{tested} 个对象 · " + ("通过" if not problems else f"{problems} 个有问题"))
        await self._log_open_items(built)
        rev = await self._write(current, proposal, plans)
        counts = model.summary(proposal)
        relational = next((s.item for s in sources if s.kind == kinds.RELATIONAL), None)
        return {"objects": len(built), "attributes": {"mapped": counts["attributes"]["mapped"],
                                                      "total": counts["attributes"]["total"]},
                "pending": counts["attributes"]["pending"] + counts["joins_pending"],
                "missing": counts["attributes"]["missing"],
                "tables": len({t["name"] for b in built for t in b.get("tables") or []}),
                "connector": connector_brief(relational), "joins": joins, "tested": tested, "problems": problems,
                "rev": rev}

    async def _log_open_items(self, built: list[dict[str, Any]]) -> None:
        pending, missing = [], []
        for obj in built:
            pending += [a["key"] for a in obj.get("attributes") or [] if a.get("status") == "pending"]
            pending += [f"{t.get('label') or t['name']}的关联键" for t in obj.get("tables") or []
                        if (t.get("join") or {}).get("status") == "pending"]
            missing += [a["key"] for a in obj.get("attributes") or [] if a.get("status") == "missing"]
        if pending:
            await self.log("warn", "、".join(pending) + "没有把握", "待确认")
        if missing:
            await self.log("warn", "、".join(missing) + "库里没有对应字段", "未配")

    async def _sources(self, current: dict[str, Any]) -> list[Source]:
        tenant = self.caller.tenant
        if self.connector_id:
            items = [self.state.connectors.get(str(self.connector_id), tenant)]
        else:
            chosen = resolve_connector(self.state, current, tenant)
            all_items = self.state.store.list_connectors(tenant)
            relational = [chosen] if chosen else [i for i in all_items if _kind(i) == kinds.RELATIONAL]
            items = relational + [i for i in all_items if _kind(i) == kinds.GRAPH]
        if not items:
            raise ApiError("bad_request", "还没有接入任何连接器")
        out: list[Source] = []
        for item in items:
            try:
                schema = await self.state.schema(item)
            except ApiError as exc:
                await self.log("warn", f"读不了 {item['name']} 的结构：{exc.message}")
                continue
            kind = _kind(item)
            await self.log("ok", f"找到连接器 {item['name']}", kinds.type_of(item["type"])["label"])
            source = Source(item, kind, schema, conn=self.state.connectors.connection(item))
            if kind == kinds.RELATIONAL:
                dialect = source.conn.dialect if isinstance(source.conn, SqlConnector) else "postgres"
                source.tables = engine.tables_of(schema, dialect)
                await self.log("ok", "读表结构", f"{len(source.tables)} 张表")
            else:
                await self.log("ok", "读图结构", f"节点 {len(schema.get('labels') or [])} 类 · "
                                                 f"关系 {len(schema.get('relationships') or [])} 类")
            out.append(source)
        if not out:
            raise ApiError("unavailable", "连接器都读不了结构")
        return out

    def _map_objects(self, defs: list[dict[str, Any]], sources: list[Source],
                     current: dict[str, Any]) -> tuple[list[engine.Planned], dict[str, list[dict[str, Any]]]]:
        plans: list[engine.Planned] = []
        for defn in defs:
            existing = model.find_object(current, defn["key"])
            if existing is not None and model.configured(existing):
                plan = _plan_from_existing(defn, existing, sources)
            else:
                candidates = [engine.choose_primary(defn, s.tables, s.item["id"]) for s in sources if s.tables]
                found = [c for c in candidates if c is not None]
                plan = max(found, key=lambda p: p.score) if found else None
            if plan is not None:
                plans.append(plan)
        graph: dict[str, list[dict[str, Any]]] = {}
        for source in sources:
            if source.kind == kinds.GRAPH:
                graph[source.item["id"]] = engine.map_graph(defs, source.schema)
        return plans, graph

    async def _review(self, plans: list[engine.Planned], sources: list[Source]) -> dict[str, dict[str, Any]]:
        """Optional model pass over what the rules left open; failure keeps the rule result."""
        open_plans = [p for p in plans if _has_open_items(p)]
        if not open_plans or not self.state.llm.available:
            return {}
        by_id = {s.item["id"]: s for s in sources}
        payload = [_review_payload(p, by_id[p.connector_id]) for p in open_plans]
        system = ("你在把本体对象对到数据库的表和字段。只能从给出的表和字段里选，选不出就填 null。"
                  "每个属性给一个 0 到 1 的把握度。")
        result = await self.state.llm.typed(Review, system=system, user=fenced(payload),
                                            timeout_s=self.state.settings.llm_review_timeout_s)
        if result is None:
            logger.info("model review of job %s failed; rule results kept", self.job.id)
            await self.log("warn", "字段的 AI 复核没完成，先按名称对上", "规则结果")
            return {}
        return {o.key: o.model_dump() for o in result.objects}

    async def _review_graph(self, defs: list[dict[str, Any]], sources: list[Source],
                            items: dict[str, list[dict[str, Any]]]) -> None:
        """Model pass for graph connectors: object and relation names rarely equal label names (管段 ↔ Pipe).

        Only labels and relationship types that exist are kept, and model picks are ``pending``.
        """
        graphs = [s for s in sources if s.kind == kinds.GRAPH]
        if not graphs or not defs or not self.state.llm.available:
            return
        objects = [{"key": d["key"], "aliases": d.get("aliases") or [],
                    "attributes": [a["key"] for a in d.get("attributes") or []],
                    "relations": [r.get("label") for r in d.get("relations") or []]} for d in defs]
        system = ("你把本体对象对到图数据库的节点标签，把对象的关系或组成部分对到关系类型。只能用给出的标签和关系类型；"
                  "对象的一部分（如一次网的管段）写在 part。对不上就不要输出。")

        async def review(source: Source) -> GraphReview | None:
            schema = source.schema
            payload = {"objects": objects,
                       "labels": [{"name": lab["name"], "properties": lab.get("properties") or []}
                                  for lab in schema.get("labels") or []],
                       "relationships": [{"type": r["type"], "from": r.get("from"), "to": r.get("to")}
                                         for r in schema.get("relationships") or []]}
            return await self.state.llm.typed(GraphReview, system=system, user=fenced(payload),
                                              timeout_s=self.state.settings.llm_review_timeout_s)

        results = await asyncio.gather(*(review(source) for source in graphs))
        for source, result in zip(graphs, results, strict=True):
            schema = source.schema
            if result is None:
                await self.log("warn", f"{source.item['name']} 的 AI 对图没完成，先按名称对上", "规则结果")
                continue
            found = items.setdefault(source.item["id"], [])
            for pick in result.items:
                item = _graph_item(pick, schema, {d["key"] for d in defs})
                present = {(i["object"], i["target"]) for i in found}
                if item is not None and (item["object"], item["target"]) not in present:
                    found.append(item)

    async def _connect(self, plans: list[engine.Planned], proposal: dict[str, Any], sources: list[Source],
                       reviewed: dict[str, dict[str, Any]]) -> int:
        by_id = {s.item["id"]: s for s in sources}
        joins = 0
        now = now_iso()
        for plan in plans:
            source = by_id[plan.connector_id]
            prober = SqlProber(source.conn) if isinstance(source.conn, SqlConnector) else None
            built = await self.state.connectors.call(
                plan.connector_id, lambda p=plan, pr=prober: engine.connect_tables(p, pr, origin=self.origin, now=now))
            _apply_review(built, reviewed.get(plan.defn["key"]), source)
            built["notes"] = list(plan.notes)
            joins += sum(1 for t in built["tables"] if t.get("join"))
            _fill(proposal, built)
        return joins

    async def _relations(self, proposal: dict[str, Any], sources: list[Source]) -> int:
        tables: dict[str, dict[str, engine.Table]] = {s.item["id"]: {t.name: t for t in s.tables} for s in sources}
        conns = {s.item["id"]: s.conn for s in sources}
        found = 0
        for defn in (proposal.get("defs") or {}).values():
            source_obj = model.find_object(proposal, defn["key"])
            if source_obj is None or not model.configured(source_obj):
                continue
            for rel in defn.get("relations") or []:
                target = model.find_object(proposal, rel["target"])
                same_db = target is not None and target.get("connector_id") == source_obj.get("connector_id")
                existing = model.find_relation(proposal, defn["key"], rel["label"], rel["target"])
                if not same_db or not model.configured(target) or (existing or {}).get("join"):
                    continue
                cid = source_obj["connector_id"]
                prober = SqlProber(conns[cid]) if isinstance(conns.get(cid), SqlConnector) else None
                known = tables.get(cid, {})
                mapped = await self.state.connectors.call(
                    cid, lambda s=source_obj, r=rel, t=target, p=prober, k=known: engine.map_relation(
                        s, r["label"], t, k, p))
                if mapped is not None:
                    proposal.setdefault("relations", []).append(mapped)
                    found += 1
        return found

    async def _test(self, proposal: dict[str, Any], fresh: set[str]) -> tuple[int, int]:
        """Every configured object once; the ones configured now get a line on the card."""
        from ..query.trial import run_trials

        keys = [o["key"] for o in proposal.get("objects") or [] if model.configured(o) and not o.get("removed")]
        outcome = await run_trials(self.state, proposal, keys, None, user=self.caller.user)
        where = f" · {outcome['sample_label']}" if outcome.get("sample_label") else ""
        objects = [model.find_object(proposal, k) for k in keys]
        tested = problems = 0
        for obj, result in zip(objects, outcome["results"], strict=True):
            tested += 1
            if result["problems"]:
                problems += 1
                for problem in result["problems"]:
                    await self.log("warn", f"试查 {obj['key']}：{problem['detail']}")
                if any(p["kind"] == "fanout" for p in result["problems"]):
                    _hold_joins(obj)
            elif obj["key"] in fresh:
                await self.log("ok", f"试查 {obj['key']}{where}", f"{result['row_count']} 行")
        return tested, problems

    async def _write(self, current: dict[str, Any], proposal: dict[str, Any], plans: list[engine.Planned]) -> int:
        if all(proposal.get(k) == current.get(k) for k in ("objects", "relations", "graph")):
            return current["rev"]
        names = "、".join(p.defn["key"] for p in plans)
        text = f"AI 配了{names}" if names else "AI 补了关系和图映射"
        if self.origin == "chat":
            text = "消费对话中，" + text
        add_log(proposal, log_entry(self.caller, self.origin, text))
        proposal["rev"] = current["rev"] + 1
        if not self.state.store.put_mapping(proposal, expect_rev=current["rev"]):
            raise ApiError("conflict", "配置期间映射被别人改过，请重新运行")
        return proposal["rev"]


# ---------------------------------------------------------------- helpers
def _configured(mapping: dict[str, Any], key: str) -> bool:
    obj = model.find_object(mapping, key)
    return obj is not None and model.configured(obj) and not obj.get("removed")


def _schema_result(sources: list[Source]) -> str:
    parts = []
    tables = [t for s in sources for t in s.tables]
    if tables:
        parts.append(f"{len(tables)} 张表 · {sum(len(t.columns) for t in tables)} 个字段")
    for s in sources:
        if s.kind == kinds.GRAPH:
            labels, rels = len(s.schema.get("labels") or []), len(s.schema.get("relationships") or [])
            parts.append(f"节点 {labels} 类 · 关系 {rels} 类")
    return "；".join(parts) or "没有可用的结构"


def _attr_result(plans: list[engine.Planned], current: dict[str, Any]) -> str:
    """Attributes with a column across the package once this job's choices are in, e.g. 「17 / 18」."""
    planned = {p.defn["key"]: p for p in plans}
    found = total = 0
    for key, defn in (current.get("defs") or {}).items():
        names = [a["key"] for a in defn.get("attributes") or []]
        total += len(names)
        plan = planned.get(key)
        obj = model.find_object(current, key) or {}
        mapped = {a["key"] for a in obj.get("attributes") or [] if model.is_mapped(a)}
        if plan is not None:
            mapped |= {k for k, v in plan.assigned.items() if v is not None}
        found += len(mapped & set(names))
    return f"{found} / {total}"


def _mapped_count(obj: dict[str, Any]) -> int:
    return sum(1 for a in obj.get("attributes") or [] if model.is_mapped(a))


def _kind(item: dict[str, Any]) -> str:
    return kinds.type_of(item["type"])["kind"]


def connector_brief(item: dict[str, Any] | None) -> dict[str, Any] | None:
    return {"id": item["id"], "name": item["name"], "type": item["type"]} if item else None


def resolve_connector(state: State, mapping: dict[str, Any], tenant: str) -> dict[str, Any] | None:
    """The relational connector 「AI 自动配置」 uses.

    The one the package is bound to (most of its objects use it); without one, the tenant's only usable
    relational connector; otherwise None.
    """
    counts: dict[str, int] = {}
    for obj in mapping.get("objects") or []:
        if obj.get("connector_id") and not obj.get("removed"):
            counts[obj["connector_id"]] = counts.get(obj["connector_id"], 0) + 1
    for cid in sorted(counts, key=lambda c: -counts[c]):
        item = state.store.get_connector(cid)
        if item is not None and item["tenant"] == tenant and _kind(item) == kinds.RELATIONAL:
            return item
    usable = [i for i in state.store.list_connectors(tenant) if _kind(i) == kinds.RELATIONAL and i["status"] != "error"]
    return usable[0] if len(usable) == 1 else None


def _plan_from_existing(defn: dict[str, Any], existing: dict[str, Any], sources: list[Source]) -> engine.Planned | None:
    source = next((s for s in sources if s.item["id"] == existing.get("connector_id")), None)
    primary = model.primary_table(existing)
    table = next((t for t in source.tables if t.name == primary["name"]), None) if source and primary else None
    if table is None:
        return None
    return engine.Planned(defn, source.tables, source.item["id"], table, existing.get("identity"), 1.0)


def _has_open_items(plan: engine.Planned) -> bool:
    for key, chosen in plan.assigned.items():
        cands = plan.best.get(key) or []
        second = cands[1].score if len(cands) > 1 else 0.0
        if chosen is None or chosen.score < rules.ATTR_AUTO_MIN or chosen.score - second < rules.LEAD_MIN:
            return True
    return False


def _review_payload(plan: engine.Planned, source: Source) -> dict[str, Any]:
    scored = sorted(source.tables, key=lambda t: -engine.primary_score(plan.defn, t)[0])[:6]
    tables = []
    for table in scored:
        columns = [{"name": c.name, "type": c.type, "comment": data_text(c.comment, 80)} for c in table.columns
                   if not is_sensitive(c.name, c.comment)][:40]
        tables.append({"name": table.name, "comment": data_text(table.comment, 80), "columns": columns})
    attrs = [{"key": a["key"], "type": a.get("type"), "unit": a.get("unit")} for a in plan.defn.get("attributes") or []]
    return {"object": plan.defn["key"], "summary": data_text(plan.defn.get("summary"), 200), "attributes": attrs,
            "rule_primary_table": plan.primary.name, "tables": tables}


def _apply_review(built: dict[str, Any], choice: dict[str, Any] | None, source: Source) -> None:
    """A model choice can only add candidates or turn a decision into ``pending``, never into ``auto``."""
    if not choice:
        return
    joined = {t["name"] for t in built["tables"]}
    columns = {(t.name, c.name) for t in source.tables for c in t.columns}
    for pick in choice.get("attributes") or []:
        attr = next((a for a in built["attributes"] if a["key"] == pick.get("key")), None)
        spot = (pick.get("table"), pick.get("column"))
        usable = attr is not None and spot in columns and spot[0] in joined
        if not usable or (attr.get("table"), attr.get("column")) == spot:
            continue
        previous = {"table": attr.get("table"), "column": attr.get("column"), "confidence": attr.get("confidence"),
                    "reason": "规则"} if attr.get("table") else None
        cands = [c for c in attr.get("candidates") or [] if (c["table"], c["column"]) != spot]
        attr.update({"table": spot[0], "column": spot[1], "status": "pending",
                     "confidence": round(float(pick.get("confidence") or 0.5), 2)})
        attr["candidates"] = [{"table": spot[0], "column": spot[1], "confidence": attr["confidence"], "reason": "模型"},
                              *([previous] if previous else []), *cands][: rules.CANDIDATES_KEPT]


def _fill(proposal: dict[str, Any], built: dict[str, Any]) -> None:
    """Gaps only: a new object as a whole; for a configured one, unmapped attributes and unjoined tables."""
    existing = model.find_object(proposal, built["key"])
    if existing is None or not model.configured(existing):
        if existing is not None:
            proposal["objects"].remove(existing)
        proposal.setdefault("objects", []).append(built)
        return
    for table in built["tables"]:
        if model.find_table(existing, table["name"]) is None:
            existing["tables"].append(table)
    joined = {t["name"] for t in existing["tables"]}
    for attr in built["attributes"]:
        old = model.find_attribute(existing, attr["key"])
        open_slot = old is None or (not old.get("table") and old.get("status") != "skipped")
        if open_slot and attr.get("table") in joined:
            if old is not None:
                existing["attributes"].remove(old)
            existing["attributes"].append(attr)


def _graph_item(pick: GraphPick, schema: dict[str, Any], keys: set[str]) -> dict[str, Any] | None:
    labels = {lab["name"]: lab for lab in schema.get("labels") or []}
    types = {r["type"] for r in schema.get("relationships") or []}
    if pick.object not in keys:
        return None
    confidence = round(min(pick.confidence, 0.99), 2)
    if pick.kind == "node" and pick.target in labels:
        return {"object": pick.object, "part": pick.part or None, "target": f"(:{pick.target})", "kind": "node",
                "confidence": confidence, "status": "pending", "fields": labels[pick.target].get("properties") or [],
                "origin": "model"}
    if pick.kind == "relationship" and pick.target in types:
        return {"object": pick.object, "part": pick.part or None, "target": f"[:{pick.target}]",
                "kind": "relationship", "confidence": confidence, "status": "pending", "origin": "model"}
    return None


def _merge_graph(proposal: dict[str, Any], items: dict[str, list[dict[str, Any]]]) -> None:
    for connector_id, found in items.items():
        group = next((g for g in proposal.setdefault("graph", []) if g.get("connector_id") == connector_id), None)
        if group is None:
            group = {"connector_id": connector_id, "items": []}
            proposal["graph"].append(group)
        present = {(i.get("object"), i.get("target")) for i in group["items"]}
        group["items"].extend(i for i in found if (i["object"], i["target"]) not in present)


def _hold_joins(obj: dict[str, Any]) -> None:
    """The trial saw one object fan out: no join of a multi-row table stays ``auto``."""
    for table in obj.get("tables") or []:
        join = table.get("join")
        if join and join.get("status") == "auto" and table.get("pick") != "latest":
            join["status"] = "pending"


def job_visible_to(job: Job, caller: Caller) -> bool:
    if job.user is None or caller.user is None:
        return True
    return caller.user == job.user or caller.has_role("onto-admin")
