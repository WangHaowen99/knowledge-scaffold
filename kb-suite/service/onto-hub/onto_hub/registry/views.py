"""Derived views of one parsed version: entries, graph, file tree, search (contract ontology-package/v1 §5).

Pure functions over ``ParsedPackage``; anything that needs another service (provenance documents, data
mappings) is passed in by the registry.
"""

from __future__ import annotations

import posixpath
from typing import Any

from onto_kit.errors import ApiError

from . import markdown as md
from .package import TYPES, Entry, ParsedPackage

MAX_GRAPH_NODES = 500
MAX_ATTRIBUTES = 100
MAX_SOURCES = 20
MAX_FILES = 2000
MAX_SEARCH = 50
SNIPPET_CHARS = 80


def entry_base(package: ParsedPackage, entry: Entry) -> dict[str, Any]:
    """§5 entry detail without the mapping of attributes and with raw provenance (anchor + quote)."""
    return {
        "id": entry.id, "type": entry.type, "key": entry.key, "title": entry.title, "path": entry.path,
        "files": [entry.path, *entry.files], "aliases": list(entry.aliases), "summary": entry.summary,
        "attributes": [{"key": a["key"], "name": a["name"], "type": a["type"], "unit": a["unit"]}
                       for a in entry.attributes[:MAX_ATTRIBUTES]],
        "attributes_count": len(entry.attributes),
        "relations": relations_of(package, entry),
        "referenced_by": [package.by_id[i].brief() for i in package.referenced_by.get(entry.id, [])],
        "uses": [package.by_id[i].brief() for i in entry.uses if i in package.by_id],
        "sources": [dict(a) for a in entry.anchors[:MAX_SOURCES]],
        "sources_count": len(entry.anchors),
    }


def relations_of(package: ParsedPackage, entry: Entry) -> list[dict[str, Any]]:
    out = []
    for relation in package.relations:
        if entry.id not in (relation["source"], relation["target"]):
            continue
        outgoing = relation["source"] == entry.id
        other = relation["target"] if outgoing else relation["source"]
        item = {"label": relation["label"], "target": other, "target_title": package.by_id[other].title,
                "direction": "out" if outgoing else "in"}
        if relation.get("join"):
            item["join"] = relation["join"]
        out.append(item)
    return out


def relation_pairs(package: ParsedPackage) -> list[dict[str, str]]:
    return [{"source": r["source"], "label": r["label"], "target": r["target"]} for r in package.relations]


# ---------- graph ----------

def _node(entry: Entry, hop: int | None = None) -> dict[str, Any]:
    node = {"id": entry.id, "type": entry.type, "key": entry.key, "label": entry.title,
            "attributes_count": len(entry.attributes)}
    if hop is not None:
        node["hop"] = hop
    return node


def _edges(package: ParsedPackage) -> list[dict[str, Any]]:
    edges = [{"source": r["source"], "target": r["target"], "kind": "relation", "label": r["label"]}
             for r in package.relations]
    for entry in package.entries:
        for used in entry.uses:
            if used.startswith("object:"):
                edges.append({"source": entry.id, "target": used, "kind": "reference", "label": ""})
    return edges


def _default_center(package: ParsedPackage) -> str:
    degree: dict[str, int] = {}
    for edge in _edges(package):
        for end in (edge["source"], edge["target"]):
            degree[end] = degree.get(end, 0) + 1
    objects = package.of_type("object") or package.entries
    if not objects:
        raise ApiError("not_found", "这个版本没有条目")
    return max(objects, key=lambda e: (degree.get(e.id, 0), -package.entries.index(e))).id


def _directed(edge: dict[str, Any], near: str) -> dict[str, Any]:
    return {**edge, "direction": "out" if edge["source"] == near else "in"}


def graph(package: ParsedPackage, *, center: str | None, mode: str, types: set[str] | None) -> dict[str, Any]:
    edges = _edges(package)

    def keep(entry: Entry) -> bool:
        return not types or entry.type in types

    if mode == "all":
        nodes = [_node(e) for e in package.entries if keep(e)][:MAX_GRAPH_NODES]
        ids = {n["id"] for n in nodes}
        chosen = [_directed(e, e["source"]) for e in edges if e["source"] in ids and e["target"] in ids]
        return {"mode": "all", "center": None, "nodes": nodes, "edges": chosen,
                "total_nodes": sum(1 for e in package.entries if keep(e))}
    center = center or _default_center(package)
    if center not in package.by_id:
        raise ApiError("not_found", f"条目 {center} 不存在")
    hops: dict[str, int] = {center: 0}
    chosen: list[dict[str, Any]] = []
    for edge in edges:
        if center in (edge["source"], edge["target"]):
            other = edge["target"] if edge["source"] == center else edge["source"]
            if keep(package.by_id[other]) and other != center:
                hops.setdefault(other, 1)
                chosen.append(_directed(edge, center))
    for neighbour in [n for n, h in hops.items() if h == 1 and package.by_id[n].type == "object"]:
        for edge in edges:
            if edge["kind"] != "relation" or neighbour not in (edge["source"], edge["target"]):
                continue
            other = edge["target"] if edge["source"] == neighbour else edge["source"]
            if other in hops or not keep(package.by_id[other]):
                continue
            hops[other] = 2
            chosen.append(_directed(edge, neighbour))
            break
    nodes = [_node(package.by_id[i], hop) for i, hop in hops.items()]
    return {"mode": "two_hop", "center": center, "nodes": nodes, "edges": chosen}


# ---------- files ----------

def file_tree(package: ParsedPackage) -> list[dict[str, Any]]:
    entry_dirs: dict[str, int] = {}
    for entry in package.entries:
        directory = posixpath.dirname(entry.path)
        entry_dirs[directory] = entry_dirs.get(directory, 0) + 1
    dirs: dict[str, int] = {}
    files = []
    for path in sorted(package.files):
        parts = path.split("/")
        for depth in range(1, len(parts)):
            directory = "/".join(parts[:depth])
            dirs[directory] = dirs.get(directory, 0) + (1 if depth == len(parts) - 1 else 0)
        item = {"path": path, "kind": "file", "size": len(package.files[path])}
        owner = package.by_path.get(path)
        if owner is not None:
            item["entry_id"] = owner.id
        files.append(item)
    tree = [{"path": d, "kind": "dir", "count": entry_dirs.get(d, n)} for d, n in dirs.items()]
    return sorted(tree + files, key=_tree_order)[:MAX_FILES]


def _tree_order(item: dict[str, Any]) -> tuple:
    path = item["path"]
    top_files = ("manifest.yaml", "index.md")
    return (0 if path in top_files else 1, top_files.index(path) if path in top_files else 0, path)


# ---------- search ----------

def _snippet(text: str, query: str) -> str:
    flat = " ".join(text.split())
    position = flat.lower().find(query.lower())
    if position < 0:
        return flat[:SNIPPET_CHARS]
    start = max(0, position - SNIPPET_CHARS // 3)
    head = "…" if start else ""
    tail = "…" if start + SNIPPET_CHARS < len(flat) else ""
    return head + flat[start:start + SNIPPET_CHARS] + tail


def _entry_rank(entry: Entry, query: str) -> int | None:
    lowered = query.lower()
    title, key = entry.title.lower(), entry.key.lower()
    if lowered in (title, key):
        return 0
    if lowered in title or lowered in key:
        return 1
    if any(lowered in a.lower() for a in entry.aliases):
        return 2
    if lowered in entry.summary.lower() or lowered in entry.body.lower():
        return 3
    return None


def search(package: ParsedPackage, query: str) -> dict[str, Any]:
    query = query.strip()
    if not query:
        raise ApiError("bad_request", "q 不能为空")
    hits: list[tuple[int, int, dict[str, Any]]] = []
    for position, entry in enumerate(package.entries):
        rank = _entry_rank(entry, query)
        if rank is not None:
            text = entry.summary if rank < 3 else md.split_frontmatter(package.text(entry.path))[1]
            hits.append((rank, position, {"kind": "entry", "id": entry.id, "type": entry.type, "title": entry.title,
                                          "path": entry.path, "snippet": _snippet(text, query)}))
    for position, path in enumerate(sorted(package.files)):
        if path in package.by_path or not is_text_file(path):
            continue
        text = package.text(path)
        if query.lower() in path.lower() or query.lower() in text.lower():
            hits.append((4, position, {"kind": "file", "path": path, "title": posixpath.basename(path),
                                       "snippet": _snippet(text, query)}))
    hits.sort(key=lambda h: (h[0], h[1]))
    return {"items": [h[2] for h in hits[:MAX_SEARCH]], "total": len(hits)}


TEXT_SUFFIXES = (".md", ".yaml", ".yml", ".json", ".py", ".txt", ".csv", ".sql", ".cypher")


def is_text_file(path: str) -> bool:
    return path.lower().endswith(TEXT_SUFFIXES)


def file_kind(name: str) -> str:
    """Icon kind of a material: pdf, doc, xls, ppt, txt, table, img or file."""
    suffix = posixpath.splitext(name.lower())[1]
    kinds = {".pdf": "pdf", ".doc": "doc", ".docx": "doc", ".xls": "xls", ".xlsx": "xls", ".xlsm": "xls",
             ".csv": "xls", ".ppt": "ppt", ".pptx": "ppt", ".md": "txt", ".txt": "txt", ".datasource": "table",
             ".png": "img", ".jpg": "img", ".jpeg": "img"}
    return kinds.get(suffix, "file")


def types_param(value: str | None) -> set[str] | None:
    if not value:
        return None
    wanted = {t.strip() for t in value.split(",") if t.strip()}
    unknown = wanted - set(TYPES)
    if unknown:
        raise ApiError("bad_request", f"types 只能取 {','.join(TYPES)}")
    return wanted
