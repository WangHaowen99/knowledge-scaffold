"""Mapping sets with storage and onto-hub around the pure rules in ``model.py``.

A version without a stored set starts from its parent version's set (a new release keeps the mappings of
the objects it still has); a revision's set is written when its draft is published.
"""

from __future__ import annotations

import copy
import datetime as dt
import time
from typing import Any

from onto_kit.caller import Caller
from onto_kit.errors import ApiError

from ..connectors import kinds
from ..deps import State, actor, require_package
from . import model

DEFS_TTL_S = 600.0
LOG_KEPT = 200
LOG_SHOWN = 50


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def log_entry(caller: Caller | None, origin: str, text: str) -> dict[str, Any]:
    by = actor(caller) if caller is not None else {"id": "onto-data", "name": "onto-data"}
    return {"at": now_iso(), "by": by, "origin": origin, "text": text}


def add_log(mapping: dict[str, Any], entry: dict[str, Any]) -> None:
    mapping.setdefault("log", []).append(entry)
    del mapping["log"][:-LOG_KEPT]


def parse_if_match(value: str | None) -> int:
    text = (value or "").strip()
    if not text:
        raise ApiError("bad_request", "修改映射要带 If-Match: <rev>")
    text = text.removeprefix("W/").strip('"')
    try:
        return int(text)
    except ValueError as exc:
        raise ApiError("bad_request", "If-Match 要是映射集的修订号") from exc


class Mappings:
    def __init__(self, state: State) -> None:
        self.state = state
        self.store = state.store

    # ---- loading ----
    async def load(self, package_id: str, version: str, caller: Caller | None) -> dict[str, Any]:
        stored = self.store.get_mapping(package_id, version)
        if stored is not None:
            return stored
        fresh = model.empty_set(package_id, version)
        if not self.state.hub.configured:
            return fresh
        try:
            info = await self.state.hub.version(package_id, version, caller)
        except ApiError:
            return fresh
        parent = str(info.get("parent") or "")
        parent_set = self.store.get_mapping(package_id, parent) if parent else None
        if parent_set is None:
            return fresh
        try:
            defs = await self.state.hub.objects(package_id, version, caller)
        except ApiError:
            return fresh
        inherited = copy.deepcopy(parent_set)
        keys = {d["key"] for d in defs}
        inherited.update({"version": version, "rev": 1, "defs": {d["key"]: d for d in defs},
                          "defs_at": time.time(), "log": []})
        inherited["objects"] = [o for o in inherited.get("objects") or [] if o.get("key") in keys]
        inherited["relations"] = [r for r in inherited.get("relations") or []
                                  if r.get("source") in keys and r.get("target") in keys]
        add_log(inherited, log_entry(None, "manual", f"沿用 {parent} 的映射"))
        self.store.put_mapping(inherited)
        return inherited

    async def ensure_defs(self, mapping: dict[str, Any], caller: Caller | None, *, force: bool = False) -> None:
        """Object definitions (attributes, relations) from onto-hub, refreshed every ten minutes."""
        stale = time.time() - float(mapping.get("defs_at") or 0) > DEFS_TTL_S
        if not (force or stale or not mapping.get("defs")) or not self.state.hub.configured:
            return
        try:
            defs = await self.state.hub.objects(mapping["package_id"], mapping["version"], caller)
        except ApiError:
            return
        mapping["defs"] = {d["key"]: d for d in defs}
        mapping["defs_at"] = time.time()
        if self.store.get_mapping(mapping["package_id"], mapping["version"]) is not None:
            self.store.put_mapping(mapping, expect_rev=mapping["rev"])

    # ---- reading ----
    async def view(self, package_id: str, version: str, caller: Caller) -> dict[str, Any]:
        mapping = await self.load(package_id, version, caller)
        await self.ensure_defs(mapping, caller)
        draft = self.store.get_draft(package_id)
        shown = mapping
        draft_info = None
        if draft is not None and draft["base_version"] == version:
            shown = model.overlay(mapping, draft["ops"], now=now_iso())
            draft_info = {"edits": model.draft_edits(draft["ops"]), "base_rev": draft["base_rev"]}
        elif draft is not None:
            draft_info = {"edits": model.draft_edits(draft["ops"]), "base_rev": draft["base_rev"],
                          "base_version": draft["base_version"]}
        view = self.render(shown, draft_info)
        view["suggestions"] = self.suggestions(mapping, caller.tenant)
        return view

    def suggestions(self, mapping: dict[str, Any], tenant: str) -> list[dict[str, Any]]:
        """Connectors worth binding (or already bound), for the data source page's left column.

        Bound: used by an object or a graph mapping of this version. Unbound graph connectors are always
        suggested (relations such as 「连接」 often live there); unbound relational ones when objects are
        still without a mapping.
        """
        used = model.connectors_used(mapping)
        objects_by_connector: dict[str, int] = {}
        for obj in mapping.get("objects") or []:
            if obj.get("connector_id") and not obj.get("removed"):
                objects_by_connector[obj["connector_id"]] = objects_by_connector.get(obj["connector_id"], 0) + 1
        graph_items = {g.get("connector_id"): len(g.get("items") or []) for g in mapping.get("graph") or []}
        unconfigured = [k for k in (mapping.get("defs") or {}) if not _configured_key(mapping, k)]
        out = []
        for item in self.store.list_connectors(tenant):
            graph = kinds.type_of(item["type"])["kind"] == kinds.GRAPH
            bound = item["id"] in used
            if bound and graph:
                hint = f"{graph_items.get(item['id'], 0)} 处图映射"
            elif bound:
                hint = f"已配 {objects_by_connector.get(item['id'], 0)} 个对象"
            elif graph:
                hint = graph_hint(mapping)
            elif unconfigured:
                hint = f"可配还没配的 {len(unconfigured)} 个对象"
            else:
                continue
            out.append({"connector_id": item["id"], "name": item["name"], "type": item["type"],
                        "state": "bound" if bound else "unbound", "hint": hint})
        return out

    def render(self, mapping: dict[str, Any], draft_info: dict[str, Any] | None) -> dict[str, Any]:
        counts = model.summary(mapping)
        attrs = counts["attributes"]
        objects = list(mapping.get("objects") or [])
        present = {o["key"] for o in objects}
        for key, defn in (mapping.get("defs") or {}).items():
            if key not in present:
                objects.append({"key": key, "connector_id": None, "origin": None, "configured_at": None,
                                "identity": None, "tables": [], "configured": False,
                                "attributes": [{"key": a["key"], "table": None, "column": None, "status": None}
                                               for a in defn.get("attributes") or []]})
        for obj in objects:
            obj.setdefault("configured", model.configured(obj))
        return {"package_id": mapping["package_id"], "version": mapping["version"], "rev": mapping["rev"],
                "draft": draft_info,
                "summary": {"attributes": {"mapped": attrs["mapped"], "total": attrs["total"]},
                            "objects": counts["objects"], "pending": attrs["pending"] + counts["joins_pending"],
                            "missing": attrs["missing"]},
                "objects": objects, "relations": mapping.get("relations") or [], "graph": mapping.get("graph") or [],
                "log": list(reversed((mapping.get("log") or [])[-LOG_SHOWN:]))}

    async def summary(self, package_id: str, version: str, caller: Caller | None) -> dict[str, Any]:
        mapping = await self.load(package_id, version, caller)
        await self.ensure_defs(mapping, caller)
        counts = model.summary(mapping)
        used = model.connectors_used(mapping)
        connectors = []
        for cid, tables in used.items():
            item = self.store.get_connector(cid)
            connectors.append({"id": cid, "name": item["name"] if item else cid, "tables": len(tables)})
        return {"attributes": counts["attributes"], "objects": counts["objects"],
                "joins_pending": counts["joins_pending"], "rev": mapping["rev"], "connectors": connectors}

    async def needs(self, package_id: str, version: str, keys: list[str], caller: Caller | None,
                    tenant: str) -> dict[str, Any]:
        """Which of these objects have no mapping at all, and the connector 「AI 自动配置」 would use."""
        from .auto import connector_brief, resolve_connector

        mapping = await self.load(package_id, version, caller)
        missing = []
        for key in keys:
            obj = model.find_object(mapping, key)
            if obj is None or obj.get("removed") or not model.configured(obj):
                missing.append(key)
        return {"missing": missing, "connector": connector_brief(resolve_connector(self.state, mapping, tenant))}

    # ---- writing ----
    def save_current(self, mapping: dict[str, Any], *, expect_rev: int) -> None:
        mapping["rev"] = expect_rev + 1
        if not self.store.put_mapping(mapping, expect_rev=expect_rev):
            raise ApiError("conflict", "映射刚被别人改过，请刷新后重试")

    async def patch(self, package_id: str, version: str, ops: list[dict[str, Any]], if_match: str | None,
                    caller: Caller) -> dict[str, Any]:
        await require_package(self.state, caller, package_id, "builder")
        expected = parse_if_match(if_match)
        current = await self.load(package_id, version, caller)
        if current["rev"] != expected:
            raise ApiError("conflict", f"映射集已经是修订号 {current['rev']}，请刷新后重试", rev=current["rev"])
        if not isinstance(ops, list) or not ops:
            raise ApiError("bad_request", "ops 不能为空")
        draft = self.store.get_draft(package_id)
        draft_ops = draft["ops"] if draft is not None and draft["base_version"] == version else []
        outcome = model.decide(current, draft_ops, ops, now=now_iso())
        goes_to_draft = any(a["to"] == model.TO_DRAFT for a in outcome.applied)
        if goes_to_draft and draft is not None and draft["base_version"] != version:
            raise ApiError("conflict", f"这个包已有基于 {draft['base_version']} 的未发布改动，先发布或放弃它")
        if outcome.current_changed:
            texts = [describe(a, op) for a, op in zip(outcome.applied, ops) if a["to"] == model.TO_CURRENT]
            add_log(outcome.current, log_entry(caller, "manual", "；".join(texts)))
            self.save_current(outcome.current, expect_rev=current["rev"])
        if outcome.draft_ops:
            self.store.put_draft({"package_id": package_id, "base_version": version,
                                  "base_rev": outcome.current["rev"], "ops": outcome.draft_ops,
                                  "created_by": (draft or {}).get("created_by") or actor(caller)})
        elif draft is not None and draft["base_version"] == version:
            self.store.delete_draft(package_id)
        draft_info = ({"edits": model.draft_edits(outcome.draft_ops), "base_rev": outcome.current["rev"]}
                      if outcome.draft_ops else None)
        return {"rev": outcome.current["rev"], "draft": draft_info, "applied": outcome.applied}

    async def discard(self, package_id: str, caller: Caller) -> None:
        await require_package(self.state, caller, package_id, "builder")
        if not self.store.delete_draft(package_id):
            raise ApiError("not_found", "这个包没有未发布的改动")

    async def publish(self, package_id: str, caller: Caller) -> dict[str, Any]:
        await require_package(self.state, caller, package_id, "owner")
        draft = self.store.get_draft(package_id)
        if draft is None or not draft["ops"]:
            raise ApiError("not_found", "这个包没有未发布的改动")
        parent = draft["base_version"]
        current = await self.load(package_id, parent, caller)
        merged = model.merged(current, draft["ops"], now=now_iso())
        edits = model.draft_edits(draft["ops"])
        origin = {"kind": "mapping", "base_version": parent, "base_rev": current["rev"], "edits": edits}
        registered = await self.state.hub.register_revision(package_id, parent=parent, origin=origin,
                                                            mappings=package_file(merged), caller=caller)
        new_version = str(registered["version"])
        merged.update({"version": new_version, "rev": 1})
        merged["log"] = []
        add_log(merged, log_entry(caller, "manual", f"由 {parent} 的映射改动发布，共 {edits} 处"))
        self.store.put_mapping(merged)
        self.store.delete_draft(package_id)
        return {"version": new_version}

    # ---- a deleted package ----
    async def drop(self, package_id: str) -> int:
        """Remove everything kept for a package onto-hub no longer has (contract §4.3); how many sets went.

        Only onto-hub saying the package is gone lets this delete: 409 while it is there, 503 when onto-hub
        cannot tell. Nothing kept → nothing to ask, so a repeated call succeeds without onto-hub.
        """
        running = any(j.package_id == package_id and not j.finished for j in self.state.jobs.values())
        if not self.store.has_package(package_id) and not running:
            self.state.forget_package(package_id)
            return 0
        if not await self.state.hub.package_gone(package_id):
            raise ApiError("conflict", "onto-hub 里还有这个本体包，它的映射跟着包一起删")
        return self.purge(package_id)

    def purge(self, package_id: str) -> int:
        """Remove a package's mapping sets, draft, name and in-memory state; the caller made sure it is gone."""
        removed = self.store.delete_package(package_id)
        self.state.forget_package(package_id)
        return removed


CONNECTION_WORDS = ("连接", "连通", "相连", "上游", "下游", "拓扑", "接入")


def _configured_key(mapping: dict[str, Any], key: str) -> bool:
    obj = model.find_object(mapping, key)
    return obj is not None and model.configured(obj) and not obj.get("removed")


def graph_hint(mapping: dict[str, Any]) -> str:
    """What a graph connector would hold for this package, e.g. 「管段、阀门的连接关系」."""
    defs = mapping.get("defs") or {}
    ends: list[str] = []
    for key, defn in defs.items():
        for rel in defn.get("relations") or []:
            if any(word in str(rel.get("label") or "") for word in CONNECTION_WORDS):
                ends.extend([key, str(rel.get("target") or "")])
    ends = [e for e in dict.fromkeys(ends) if e]
    if ends:
        return "、".join(ends[:3]) + "的连接关系"
    return "对象之间的连接关系"


def describe(applied: dict[str, Any], op: dict[str, Any]) -> str:
    obj = op.get("object", "")
    what = op.get("attribute") or op.get("table") or (op.get("relation") or {}).get("label") or ""
    words = {"set_join": "设关联键", "set_attribute": "对字段", "confirm": "确认", "skip": "标为不接数据",
             "remove": "删除映射"}
    text = f"{words.get(str(op.get('op')), op.get('op'))} {obj}"
    return f"{text} · {what}" if what else text


def package_file(mapping: dict[str, Any]) -> dict[str, Any]:
    """``mappings/object-data-mappings.json`` for a version (contract ontology-package/v1 §3.2).

    Objects → data gateway resources, with no tables or columns.
    """
    defs = mapping.get("defs") or {}
    objects: dict[str, Any] = {}
    for obj in mapping.get("objects") or []:
        if obj.get("removed") or not model.configured(obj):
            continue
        attr_defs = {a["key"]: a for a in (defs.get(obj["key"]) or {}).get("attributes") or []}
        fields = {}
        for attr in obj.get("attributes") or []:
            if model.is_mapped(attr):
                fields[attr["key"]] = {"source": attr["key"], "type": (attr_defs.get(attr["key"]) or {}).get("type")
                                       or "string", "required": False}
        if not fields:
            continue
        identity = obj.get("identity")
        objects[obj["key"]] = {"provider_alias": "data", "resource": obj["key"],
                               "primary_key": [identity] if identity in fields else [], "fields": fields}
    for group in mapping.get("graph") or []:
        for item in group.get("items") or []:
            if item.get("kind") != "node" or item["object"] in objects:
                continue
            props = item.get("properties") or {name: name for name in item.get("fields") or []}
            if props:
                objects[item["object"]] = {"provider_alias": "data", "resource": item["object"], "primary_key": [],
                                           "fields": {k: {"source": k, "type": "string", "required": False}
                                                      for k in props}}
    return {"objects": objects}
