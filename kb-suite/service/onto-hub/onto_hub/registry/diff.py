"""Differences between two versions of a package (contract ontology-package/v1 §7).

Each changed entry gets one sentence that names what changed when the tables or the text allow it:
aliases (「别名 + 补水装置」), attributes (「属性 + 额定流量」), relations (「关系 + 补水 → 一次网」),
uses (「引用 + 分段阀」), numbers in an otherwise unchanged sentence (「阈值 1.5% → 1%」); anything else is
「正文修改」.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from .package import TYPE_LABEL, TYPES, Entry, ParsedPackage

MAX_CHANGES = 500
MAX_PARTS = 3
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|‰|MPa|kPa|Pa|m³/h|m3/h|m³|t/h|℃|°C|MW|kW|Hz|分钟|小时|秒|天|次|台|mm|m)?")
THRESHOLD_WORDS = ("超过", "低于", "高于", "大于", "小于", "不超过", "不低于", "不高于", "达到", "阈值", "上限",
                   "下限", "≥", "≤", ">", "<")
OP_ORDER = {"add": 0, "modify": 1, "remove": 2}


def _names(items: list[str]) -> str:
    return "、".join(items[:3]) + ("等" if len(items) > 3 else "")


def _set_change(label: str, old: list[str], new: list[str]) -> list[str]:
    added = [x for x in new if x not in old]
    removed = [x for x in old if x not in new]
    parts = []
    if added:
        parts.append(f"{label} + {_names(added)}")
    if removed:
        parts.append(f"{label} − {_names(removed)}")
    return parts


def _attribute_changes(old: Entry, new: Entry) -> list[str]:
    before = {a["key"]: a for a in old.attributes}
    after = {a["key"]: a for a in new.attributes}
    parts = _set_change("属性", list(before), list(after))
    for key in after:
        if key not in before:
            continue
        for field, label in (("type", "类型"), ("unit", "单位")):
            if before[key].get(field) != after[key].get(field):
                parts.append(f"{key} {label} {before[key].get(field) or '无'} → {after[key].get(field) or '无'}")
        if before[key].get("aliases") != after[key].get("aliases"):
            parts.extend(f"{key} {p}" for p in _set_change("别名", before[key]["aliases"], after[key]["aliases"]))
    return parts


def _relation_texts(package: ParsedPackage, entry: Entry) -> list[str]:
    out = []
    for relation in package.relations:
        if relation["source"] == entry.id:
            out.append(f"{relation['label']} → {relation['target'].split(':', 1)[1]}")
    return out


def _skeleton(line: str) -> str:
    return NUMBER_RE.sub("#", line)


def _number_changes(old_text: str, new_text: str) -> list[str]:
    """Pairs like 「阈值 1.5% → 1%」 from changed lines that differ only in their numbers."""
    old_lines = [line.strip() for line in old_text.split("\n") if line.strip()]
    new_lines = [line.strip() for line in new_text.split("\n") if line.strip()]
    pairs: list[str] = []
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag != "replace" or (i2 - i1) != (j2 - j1):
            continue
        for before, after in zip(old_lines[i1:i2], new_lines[j1:j2]):
            if _skeleton(before) != _skeleton(after):
                continue
            label = "阈值" if any(w in after for w in THRESHOLD_WORDS) else "数值"
            for x, y in zip(NUMBER_RE.findall(before), NUMBER_RE.findall(after)):
                text = f"{label} {x.strip()} → {y.strip()}"
                if x != y and text not in pairs:
                    pairs.append(text)
    return pairs


def summarize(old_pkg: ParsedPackage, old: Entry, new_pkg: ParsedPackage, new: Entry) -> str | None:
    """None when the entry did not change at all."""
    old_raw = old_pkg.files.get(old.path, b"")
    new_raw = new_pkg.files.get(new.path, b"")
    old_sources = [old_pkg.files.get(p, b"") for p in old.files]
    new_sources = [new_pkg.files.get(p, b"") for p in new.files]
    if old_raw == new_raw and old_sources == new_sources:
        return None
    parts: list[str] = []
    if old.title != new.title:
        parts.append(f"标题 {old.title} → {new.title}")
    parts += _set_change("别名", old.aliases, new.aliases)
    parts += _attribute_changes(old, new)
    parts += _set_change("关系", _relation_texts(old_pkg, old), _relation_texts(new_pkg, new))
    parts += _set_change("引用", [u.split(":", 1)[1] for u in old.uses], [u.split(":", 1)[1] for u in new.uses])
    numbers = _number_changes(old_pkg.text(old.path), new_pkg.text(new.path))
    parts += [p for p in numbers if p not in parts]
    if old_sources != new_sources:
        parts.append("脚本修改")
    if not parts:
        return "正文修改"
    return "；".join(parts[:MAX_PARTS]) + ("等" if len(parts) > MAX_PARTS else "")


def _order(change: dict[str, Any], position: dict[str, int]) -> tuple:
    return (OP_ORDER[change["op"]], TYPES.index(change["type"]),
            position.get(f"{change['type']}:{change['key']}", 0))


def diff(old_pkg: ParsedPackage, new_pkg: ParsedPackage, limit: int = MAX_CHANGES) -> dict[str, Any]:
    changes: list[dict[str, Any]] = []
    for entry in new_pkg.entries:
        before = old_pkg.by_id.get(entry.id)
        if before is None:
            changes.append({"op": "add", "type": entry.type, "key": entry.key, "title": entry.title,
                            "summary": f"新增{TYPE_LABEL[entry.type]}"})
            continue
        summary = summarize(old_pkg, before, new_pkg, entry)
        if summary is not None:
            changes.append({"op": "modify", "type": entry.type, "key": entry.key, "title": entry.title,
                            "summary": summary})
    for entry in old_pkg.entries:
        if entry.id not in new_pkg.by_id:
            changes.append({"op": "remove", "type": entry.type, "key": entry.key, "title": entry.title,
                            "summary": f"删除{TYPE_LABEL[entry.type]}"})
    position = {e.id: i for i, e in enumerate(new_pkg.entries)}
    position.update({e.id: i for i, e in enumerate(old_pkg.entries) if e.id not in position})
    changes.sort(key=lambda c: _order(c, position))
    return {"changes": changes[:limit], "total": len(changes)}


def entry_note(old_pkg: ParsedPackage | None, new_pkg: ParsedPackage, entry_id: str) -> str | None:
    """One line for an entry's history at ``new_pkg``: 引入 / the change summary / 删除; None if unchanged."""
    new = new_pkg.by_id.get(entry_id)
    old = old_pkg.by_id.get(entry_id) if old_pkg else None
    if new is None:
        return "删除" if old is not None else None
    if old is None:
        return "引入"
    return summarize(old_pkg, old, new_pkg, new)

