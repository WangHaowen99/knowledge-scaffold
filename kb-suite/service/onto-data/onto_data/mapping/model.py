"""Mapping sets and the version rule (contract ontology-data/v1 §4.1, §4.2).

A mapping set is one JSON document per package version (shape of §4.1 plus the object definitions in
``defs``). The rule 「补空不改版，改动出修订版」 is decided here, per edit, against the *current* set:

- filling a gap (an object, a table join, an attribute that has no mapping yet) or confirming a ``pending``
  item without changing its value goes into the current set, whose ``rev`` goes up by one;
- changing a mapping that exists (another join key, another column, marking an attribute 「不接数据」,
  removing an object) goes into the package's draft, which is a list of edits replayed on top of the
  current set to show the overlay and, on publish, to build the revision version's set.

Everything here is pure: no I/O, no clock except the ``now`` argument.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from onto_kit.errors import ApiError

MAPPED_STATES = ("auto", "pending", "confirmed", "manual")
TO_CURRENT = "current"
TO_DRAFT = "draft"
OPS = ("set_join", "set_attribute", "confirm", "skip", "remove")


def empty_set(package_id: str, version: str) -> dict[str, Any]:
    return {"package_id": package_id, "version": version, "rev": 0, "objects": [], "relations": [], "graph": [],
            "log": [], "defs": {}}


def find_object(mapping: dict[str, Any], key: str) -> dict[str, Any] | None:
    return next((o for o in mapping.get("objects") or [] if o.get("key") == key), None)


def find_table(obj: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((t for t in obj.get("tables") or [] if t.get("name") == name), None)


def find_attribute(obj: dict[str, Any], key: str) -> dict[str, Any] | None:
    return next((a for a in obj.get("attributes") or [] if a.get("key") == key), None)


def find_relation(mapping: dict[str, Any], source: str, label: str, target: str) -> dict[str, Any] | None:
    for rel in mapping.get("relations") or []:
        if (rel.get("source"), rel.get("label"), rel.get("target")) == (source, label, target):
            return rel
    return None


def primary_table(obj: dict[str, Any]) -> dict[str, Any] | None:
    return next((t for t in obj.get("tables") or [] if t.get("role") == "primary"), None)


def is_mapped(attr: dict[str, Any]) -> bool:
    return bool(attr.get("table")) and bool(attr.get("column")) and attr.get("status") in MAPPED_STATES


def configured(obj: dict[str, Any]) -> bool:
    return primary_table(obj) is not None


def _same_join(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    if not a or not b:
        return False
    return list(a.get("from") or []) == list(b.get("from") or []) and list(a.get("to") or []) == list(b.get("to") or [])


def _clean_join(join: Any) -> dict[str, Any]:
    if not isinstance(join, dict):
        raise ApiError("bad_request", "join 要写成 {from: [...], to: [...]}")
    frm, to = join.get("from"), join.get("to")
    lists_ok = isinstance(frm, list) and isinstance(to, list)
    if not lists_ok or not frm or len(frm) != len(to):
        raise ApiError("bad_request", "join 的 from 和 to 要是等长的非空列表")
    for col in [*frm, *to]:
        if not isinstance(col, str) or col.count(".") != 1:
            raise ApiError("bad_request", "关联键写成 表.字段")
    return {"from": list(frm), "to": list(to)}


# ---------------------------------------------------------------- the decision for one edit
@dataclass
class Edit:
    """An edit after classification: where it goes and how to apply it."""

    op: dict[str, Any]
    to: str
    target: tuple[str, ...]
    # the edit sets the value back to the current one: drop the draft edit on the same target
    revert: bool = False


@dataclass
class Outcome:
    current: dict[str, Any]
    current_changed: bool
    draft_ops: list[dict[str, Any]]
    applied: list[dict[str, Any]] = field(default_factory=list)


def _target(op: dict[str, Any]) -> tuple[str, ...]:
    kind, obj = op["op"], op.get("object", "")
    if kind == "remove":
        return ("object", obj)
    if op.get("relation"):
        rel = op["relation"]
        return ("relation", obj, str(rel.get("label")), str(rel.get("target")))
    if kind == "set_join" or (kind == "confirm" and op.get("table")):
        return ("table", obj, str(op.get("table")))
    return ("attribute", obj, str(op.get("attribute")))


def classify(current: dict[str, Any], op: dict[str, Any]) -> Edit:
    kind = op.get("op")
    if kind not in OPS:
        raise ApiError("bad_request", f"不认识的操作：{kind}")
    key = str(op.get("object") or "")
    if not key:
        raise ApiError("bad_request", "操作要指明对象")
    obj = find_object(current, key)
    if kind == "remove":
        if obj is None:
            raise ApiError("bad_request", f"对象「{key}」还没有映射")
        return Edit(op, TO_DRAFT, _target(op))
    if kind == "confirm":
        if obj is None:
            raise ApiError("bad_request", f"对象「{key}」还没有映射")
        return Edit(op, TO_CURRENT, _target(op))
    if kind == "set_join":
        return _classify_join(current, obj, op)
    if obj is None:
        raise ApiError("bad_request", f"对象「{key}」还没有映射，先配置它的表")
    if kind == "skip":
        attr = find_attribute(obj, str(op.get("attribute") or ""))
        already = attr is not None and attr.get("status") == "skipped"
        return Edit(op, TO_DRAFT, _target(op), revert=already)
    return _classify_attribute(obj, op)


def _classify_join(current: dict[str, Any], obj: dict[str, Any] | None, op: dict[str, Any]) -> Edit:
    if op.get("relation"):
        rel_spec = op["relation"]
        rel = find_relation(current, str(op["object"]), str(rel_spec.get("label")), str(rel_spec.get("target")))
        join = _clean_join(op.get("join"))
        if rel is None or not rel.get("join"):
            return Edit(op, TO_CURRENT, _target(op))
        if _same_join(rel.get("join"), join):
            return Edit({**op, "op": "confirm"}, TO_CURRENT, _target(op), revert=True)
        return Edit(op, TO_DRAFT, _target(op))
    table = str(op.get("table") or "")
    if not table:
        raise ApiError("bad_request", "set_join 要指明表或关系")
    if obj is None or not configured(obj):
        if not op.get("connector_id"):
            raise ApiError("bad_request", "给没配置的对象设主表要带 connector_id")
        return Edit(op, TO_CURRENT, _target(op))
    existing = find_table(obj, table)
    join = _clean_join(op.get("join"))
    if existing is not None and existing.get("role") == "primary":
        raise ApiError("bad_request", "主表没有关联键")
    if existing is None or not existing.get("join"):
        return Edit(op, TO_CURRENT, _target(op))
    if _same_join(existing.get("join"), join):
        return Edit({**op, "op": "confirm"}, TO_CURRENT, _target(op), revert=True)
    return Edit(op, TO_DRAFT, _target(op))


def _classify_attribute(obj: dict[str, Any], op: dict[str, Any]) -> Edit:
    attr_key = str(op.get("attribute") or "")
    table, column = str(op.get("table") or ""), str(op.get("column") or "")
    if not attr_key or not table or not column:
        raise ApiError("bad_request", "set_attribute 要带 attribute、table、column")
    if find_table(obj, table) is None:
        raise ApiError("bad_request", f"表 {table} 还没连到对象上，先用 set_join 连过来")
    attr = find_attribute(obj, attr_key)
    has_value = attr is not None and bool(attr.get("table")) and bool(attr.get("column"))
    skipped = attr is not None and attr.get("status") == "skipped"
    if not has_value and not skipped:
        return Edit(op, TO_CURRENT, _target(op))
    if has_value and (attr.get("table"), attr.get("column")) == (table, column):
        return Edit({"op": "confirm", "object": op["object"], "attribute": attr_key}, TO_CURRENT, _target(op),
                    revert=True)
    return Edit(op, TO_DRAFT, _target(op))


# ---------------------------------------------------------------- applying edits
def apply_op(mapping: dict[str, Any], op: dict[str, Any], *, now: str, mark_draft: bool = False) -> None:
    kind = op["op"]
    key = str(op["object"])
    if kind == "remove":
        obj = find_object(mapping, key)
        if obj is not None and mark_draft:
            obj["removed"] = True
            obj["draft"] = True
        elif obj is not None:
            mapping["objects"] = [o for o in mapping["objects"] if o.get("key") != key]
            mapping["relations"] = [r for r in mapping.get("relations") or [] if r.get("source") != key]
        return
    if op.get("relation"):
        _apply_relation(mapping, op, mark_draft)
        return
    if kind == "set_join":
        _apply_set_join(mapping, op, now, mark_draft)
        return
    obj = find_object(mapping, key)
    if obj is None:
        return
    if kind == "confirm":
        _apply_confirm(obj, op)
        return
    attr = find_attribute(obj, str(op["attribute"]))
    if attr is None:
        attr = {"key": str(op["attribute"]), "table": None, "column": None, "status": None}
        obj.setdefault("attributes", []).append(attr)
    if kind == "skip":
        attr.update({"table": None, "column": None, "status": "skipped", "confidence": None})
    else:
        attr.update({"table": op["table"], "column": op["column"], "status": "manual", "confidence": None})
    if mark_draft:
        attr["draft"] = True


def _apply_confirm(obj: dict[str, Any], op: dict[str, Any]) -> None:
    items: list[dict[str, Any]] = []
    if op.get("attribute"):
        attr = find_attribute(obj, str(op["attribute"]))
        items = [attr] if attr else []
    elif op.get("table"):
        table = find_table(obj, str(op["table"]))
        items = [table["join"]] if table and table.get("join") else []
    else:
        items = [a for a in obj.get("attributes") or [] if a.get("status") == "pending"]
        items += [t["join"] for t in obj.get("tables") or [] if (t.get("join") or {}).get("status") == "pending"]
    for item in items:
        if item.get("status") in ("pending", "auto"):
            item["status"] = "confirmed"


def _apply_relation(mapping: dict[str, Any], op: dict[str, Any], mark_draft: bool) -> None:
    spec = op["relation"]
    rel = find_relation(mapping, str(op["object"]), str(spec.get("label")), str(spec.get("target")))
    if op["op"] == "confirm":
        if rel is not None and rel.get("status") in ("pending", "auto"):
            rel["status"] = "confirmed"
        return
    if rel is None:
        rel = {"source": str(op["object"]), "label": str(spec.get("label")), "target": str(spec.get("target"))}
        mapping.setdefault("relations", []).append(rel)
    join = _clean_join(op["join"])
    join["label"] = (op.get("join") or {}).get("label") or join["to"][0].split(".", 1)[1]
    rel.update({"join": join, "status": "manual", "confidence": None})
    if mark_draft:
        rel["draft"] = True


def _apply_set_join(mapping: dict[str, Any], op: dict[str, Any], now: str, mark_draft: bool) -> None:
    key, table = str(op["object"]), str(op["table"])
    obj = find_object(mapping, key)
    if obj is None or not configured(obj):
        if obj is None:
            obj = {"key": key, "attributes": []}
            mapping.setdefault("objects", []).append(obj)
        obj.update({"connector_id": op["connector_id"], "origin": "manual", "configured_at": now,
                    "identity": obj.get("identity"),
                    "tables": [{"name": table, "label": op.get("label") or table, "role": "primary",
                                "grain": op.get("grain") or ""}]})
        return
    existing = find_table(obj, table)
    join = _clean_join(op["join"])
    if existing is None:
        existing = {"name": table, "label": op.get("label") or table, "role": "detail", "grain": op.get("grain") or "",
                    "pick": op.get("pick") or "latest"}
        if op.get("order_by"):
            existing["order_by"] = op["order_by"]
        obj.setdefault("tables", []).append(existing)
    old = existing.get("join") or {}
    known = next((c for c in old.get("candidates") or [] if _same_join(c, join)), None)
    candidates = [c for c in old.get("candidates") or [] if not _same_join(c, join)]
    if old.get("from") and not _same_join(old, join):
        candidates.insert(0, {"from": old["from"], "to": old["to"], "confidence": old.get("confidence"),
                              "label": old.get("label", "")})
    label = (op.get("join") or {}).get("label") or (known or {}).get("label") or join["to"][0].split(".", 1)[1]
    existing["join"] = {**join, "label": label, "confidence": None, "status": "manual", "candidates": candidates}
    if mark_draft:
        existing["draft"] = True
        existing["join"]["draft"] = True


def decide(current: dict[str, Any], draft_ops: list[dict[str, Any]], ops: list[dict[str, Any]], *,
           now: str) -> Outcome:
    """Classify and apply a PATCH's edits. The current set is copied; the caller persists the result."""
    out = Outcome(current=copy.deepcopy(current), current_changed=False, draft_ops=list(draft_ops))
    for raw in ops:
        if not isinstance(raw, dict):
            raise ApiError("bad_request", "ops 里每项要是对象")
        edit = classify(out.current, dict(raw))
        if edit.to == TO_CURRENT:
            apply_op(out.current, edit.op, now=now)
            out.current_changed = True
            if edit.op["op"] != "confirm" or edit.revert:
                out.draft_ops = [d for d in out.draft_ops if _target(d) != edit.target]
        else:
            out.draft_ops = _replace_draft(out.draft_ops, edit)
        out.applied.append({"op": raw.get("op"), "to": edit.to})
    return out


def _replace_draft(draft_ops: list[dict[str, Any]], edit: Edit) -> list[dict[str, Any]]:
    kept = [d for d in draft_ops if _target(d) != edit.target]
    if edit.op["op"] == "remove":
        obj = edit.op["object"]
        kept = [d for d in kept if d.get("object") != obj]
    if not edit.revert:
        kept.append(edit.op)
    return kept


def overlay(current: dict[str, Any], draft_ops: list[dict[str, Any]], *, now: str) -> dict[str, Any]:
    view = copy.deepcopy(current)
    for op in draft_ops:
        apply_op(view, op, now=now, mark_draft=True)
    return view


def merged(parent: dict[str, Any], draft_ops: list[dict[str, Any]], *, now: str) -> dict[str, Any]:
    """The revision's set: parent set with the draft edits applied (no draft marks)."""
    result = copy.deepcopy(parent)
    for op in draft_ops:
        apply_op(result, op, now=now)
    return result


def draft_edits(draft_ops: list[dict[str, Any]]) -> int:
    return len({_target(op) for op in draft_ops})


# ---------------------------------------------------------------- counts
def summary(mapping: dict[str, Any]) -> dict[str, Any]:
    defs = mapping.get("defs") or {}
    objects = [o for o in mapping.get("objects") or [] if not o.get("removed")]
    by_key = {o["key"]: o for o in objects}
    keys = list(dict.fromkeys([*defs.keys(), *by_key.keys()]))
    counts = {"mapped": 0, "total": 0, "pending": 0, "skipped": 0, "missing": 0}
    joins_pending = 0
    for key in keys:
        obj = by_key.get(key) or {}
        attrs = {a["key"]: a for a in obj.get("attributes") or []}
        names = [a["key"] for a in (defs.get(key) or {}).get("attributes") or []] or list(attrs)
        for name in dict.fromkeys([*names, *attrs]):
            counts["total"] += 1
            attr = attrs.get(name) or {}
            counts["mapped"] += 1 if is_mapped(attr) else 0
            counts["pending"] += 1 if attr.get("status") == "pending" else 0
            counts["skipped"] += 1 if attr.get("status") == "skipped" else 0
            counts["missing"] += 1 if attr.get("status") == "missing" else 0
        joins_pending += sum(1 for t in obj.get("tables") or [] if (t.get("join") or {}).get("status") == "pending")
    joins_pending += sum(1 for r in mapping.get("relations") or [] if r.get("status") == "pending")
    return {"attributes": counts, "objects": {"configured": sum(1 for o in objects if configured(o)),
                                              "total": len(keys)},
            "joins_pending": joins_pending}


def connectors_used(mapping: dict[str, Any]) -> dict[str, set[str]]:
    used: dict[str, set[str]] = {}
    for obj in mapping.get("objects") or []:
        if obj.get("connector_id") and not obj.get("removed"):
            used.setdefault(obj["connector_id"], set()).update(t["name"] for t in obj.get("tables") or [])
    for group in mapping.get("graph") or []:
        if group.get("connector_id") and group.get("items"):
            used.setdefault(group["connector_id"], set()).update(i.get("target", "") for i in group["items"])
    return used
