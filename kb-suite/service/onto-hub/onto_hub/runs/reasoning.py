"""The reasoning path card: which entries the consumer visited, in what order (contract ontology-agent/v1 §6.3).

The algorithm follows the consumer's own front end (graph replay): an alias index over the package's
entries (ID, key, title, aliases, file path and name; only unique hits count), one node per entry a tool
call touched, numbered by first visit, and an edge wherever both ends were visited. It shows the order in
which the agent looked things up, not a proof. Edge labels come from the package's relations; references
between entry types get the prototype's words (输入, 算出, 触发). Values on nodes come only from query
results and script outputs; a rule is marked hit only when the answer cites it.
"""

from __future__ import annotations

import os
from typing import Any

from ..evidence import format as fmt

NODE_TYPES = ("object", "operation", "rule", "metric")
# (from type, to type) → label, for references between entries (an entry's ``uses``)
REFERENCE_LABELS = {("object", "operation"): "输入", ("operation", "metric"): "算出", ("metric", "rule"): "触发"}
CONTEXT_NODES = 3


def _names(entry: dict) -> list[str]:
    path = str(entry.get("path") or "")
    base = os.path.basename(path)
    names = [entry.get("id"), entry.get("key"), entry.get("title"), path, base, os.path.splitext(base)[0]]
    names.extend(entry.get("aliases") or [])
    return [str(n).strip() for n in names if n and str(n).strip()]


class EntryIndex:
    """Entries by ID, and an alias index where only names pointing at one entry resolve."""

    def __init__(self, entries: list[dict]) -> None:
        self.by_id = {str(e.get("id")): e for e in entries if e.get("id")}
        hits: dict[str, set[str]] = {}
        for entry_id, entry in self.by_id.items():
            for name in _names(entry):
                hits.setdefault(name, set()).add(entry_id)
        self._alias = {name: next(iter(ids)) for name, ids in hits.items() if len(ids) == 1}

    def resolve(self, type_hint: str | None, key: Any) -> str | None:
        if key is None or str(key).strip() == "":
            return None
        key = str(key).strip()
        if type_hint and f"{type_hint}:{key}" in self.by_id:
            return f"{type_hint}:{key}"
        return self._alias.get(key)

    def of_type(self, entry_type: str) -> list[dict]:
        return [e for e in self.by_id.values() if e.get("type") == entry_type]

    def title(self, entry_id: str) -> str:
        entry = self.by_id.get(entry_id) or {}
        return str(entry.get("title") or entry.get("key") or entry_id)

    def type_of(self, entry_id: str) -> str:
        return str((self.by_id.get(entry_id) or {}).get("type") or "")

    def operation_of_script(self, script_id: str) -> str | None:
        for entry in self.of_type("operation"):
            if any(str(u.get("id")) == script_id for u in entry.get("uses") or [] if isinstance(u, dict)):
                return str(entry["id"])
        return None


def _reference_edges(index: EntryIndex) -> list[dict]:
    edges = []
    for entry_id, entry in index.by_id.items():
        for used in entry.get("uses") or []:
            used_id = str(used.get("id")) if isinstance(used, dict) else str(used)
            if used_id not in index.by_id:
                continue
            pair = (index.type_of(used_id), index.type_of(entry_id))
            if pair in REFERENCE_LABELS:
                edges.append({"from": used_id, "to": entry_id, "label": REFERENCE_LABELS[pair]})
            elif pair[::-1] in REFERENCE_LABELS:
                edges.append({"from": entry_id, "to": used_id, "label": REFERENCE_LABELS[pair[::-1]]})
    return edges


def _other_end(edge: dict, node_id: str) -> str | None:
    if edge["from"] == node_id:
        return edge["to"]
    if edge["to"] == node_id:
        return edge["from"]
    return None


class ReasoningPath:
    def __init__(self, index: EntryIndex, relations: list[dict]) -> None:
        self.index = index
        self.nodes: dict[str, dict] = {}
        self._edges = [{"from": str(r.get("source")), "to": str(r.get("target")), "label": str(r.get("label") or "")}
                       for r in relations if r.get("source") and r.get("target")]
        self._edges.extend(_reference_edges(index))

    def visit(self, entry_id: str | None, at: str) -> bool:
        """Light up an entry; scripts light up the operation that runs them. True when the path changed."""
        if not entry_id:
            return False
        if self.index.type_of(entry_id) == "script":
            entry_id = self.index.operation_of_script(entry_id)
        if not entry_id or entry_id in self.nodes or self.index.type_of(entry_id) not in NODE_TYPES:
            return False
        self.nodes[entry_id] = {"id": entry_id, "no": len(self.nodes) + 1, "label": self.index.title(entry_id),
                                "type": self.index.type_of(entry_id), "t": at}
        return True

    def set_value(self, entry_id: str | None, value: Any) -> bool:
        node = self.nodes.get(entry_id or "")
        text = "" if value is None else str(value)
        if node is None or not text or node.get("value") == text:
            return False
        node["value"] = text
        return True

    def edges(self) -> list[dict]:
        seen, out = set(), []
        for edge in self._edges:
            pair = (edge["from"], edge["to"])
            if pair in seen or edge["from"] not in self.nodes or edge["to"] not in self.nodes:
                continue
            seen.add(pair)
            out.append(edge)
        return sorted(out, key=lambda e: max(self.nodes[e["from"]]["no"], self.nodes[e["to"]]["no"]))

    def context_nodes(self) -> list[dict]:
        """Unvisited neighbours of visited objects (dimmed), at most one per visited node, three in all."""
        out, taken = [], set(self.nodes)
        for node in sorted(self.nodes.values(), key=lambda n: n["no"]):
            if len(out) >= CONTEXT_NODES:
                break
            for edge in self._edges:
                other = _other_end(edge, node["id"])
                if other and other not in taken and self.index.type_of(other) == "object":
                    taken.add(other)
                    out.append({"id": other, "label": self.index.title(other), "type": "object"})
                    break
        return out

    def state(self) -> dict:
        nodes = sorted(self.nodes.values(), key=lambda n: n["no"])
        return {"nodes": [dict(n) for n in nodes], "edges": self.edges(), "context_nodes": self.context_nodes()}


def metric_value(index: EntryIndex, metric_id: str, result: Any) -> str | None:
    """A metric's value from a script result: a key matching the metric's key, title or an alias."""
    if not isinstance(result, dict):
        return None
    entry = index.by_id.get(metric_id) or {}
    names = {str(n) for n in [entry.get("key"), entry.get("title"), *(entry.get("aliases") or [])] if n}
    for key, value in result.items():
        if str(key) in names and not isinstance(value, (dict, list)):
            return fmt.number(value)
    return None


def filter_values(index: EntryIndex, arguments: Any) -> dict[str, str]:
    """Objects named in a query's filters (``{"换热站.站号": "S03"}``) → the value asked for."""
    filters = arguments.get("filters") if isinstance(arguments, dict) else None
    out: dict[str, str] = {}
    for name, value in (filters or {}).items() if isinstance(filters, dict) else []:
        head = str(name).split(".", 1)[0]
        entry_id = index.resolve("object", head) if "." in str(name) else None
        if entry_id and not isinstance(value, (dict, list)):
            out[entry_id] = str(value)
    return out
