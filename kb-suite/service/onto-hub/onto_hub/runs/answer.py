"""The answer card and the evidence chain card, from one linking of the answer to the collected evidence.

``parse_blocks`` turns the streamed answer into blocks: the first sentence bold (``b``), list items (``li``),
paragraphs (``p``), and takes out the citations the answer wrote itself (``[ctx:ev_…]``, the form the consumer
adapter asks for, or ``[ev_…]``). ``link`` decides which evidence each block and each conclusion rests on: one
structured model call (1–4 conclusions, each citing only known ``evidence_id``s; unknown IDs are dropped), or,
without a model, rules (a conclusion per paragraph; evidence matched by the numbers and rule names in the text).
Either way, what the answer cited itself is in a conclusion. The answer's tags and the chain use the same linking.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .llm import StructuredModel

_ID = r"(?:ctx\s*[:：]\s*)?ev_[0-9a-f]{12}"
_MARK = re.compile(r"\s*[\[【(（]\s*(" + _ID + r"(?:\s*[,，、;；]\s*" + _ID + r")*)\s*[\]】)）]")
_MARK_ID = re.compile(r"ev_[0-9a-f]{12}")
_ITEM = re.compile(r"^\s*(?:[-*•·]|\d+[.、)）])\s+")
_HEADING = re.compile(r"^\s*#{1,6}\s+")
_EMPHASIS = re.compile(r"\*\*|__|`")
_SENTENCE = re.compile(r"^(.+?(?:[。！？!?]|\.(?=\s|$)))\s*(.*)$", re.S)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?%?")
_CLAUSE = re.compile(r"[，,；;。！？!?]")

MAX_CONCLUSIONS = 4
TITLE_MAX = 18
SUB_MAX = 28
CITE_KINDS = {"query": "data", "calc": "script", "rule": "rule", "source": "source"}
CITE_ORDER = ("data", "script", "rule", "source")
MIDDLE_KINDS = ("calc", "rule")

LINK_SYSTEM = (
    "你把一段业务回答拆成 1 到 4 条结论，并为每条结论和回答的每一块标出依据。"
    "依据只能从给出的 evidence 列表里选 evidence_id，不能编造；没有依据的结论不要写。"
    "块里的 cited 是回答自己标的出处，结论用到这一块时把它们也算作依据。"
    "结论 title 不超过 16 字，写结论本身（例如「失水率 1.40%」）；sub 不超过 24 字，写范围或要求。"
    '输出 {"conclusions": [{"title", "sub", "evidence_ids": []}], "blocks": [{"index", "evidence_ids": []}]}。'
)


@dataclass
class Block:
    kind: str
    text: str
    marks: list[str] = field(default_factory=list)


@dataclass
class Linking:
    blocks: dict[int, list[str]]
    conclusions: list[dict]


def _clean(line: str) -> tuple[str, list[str]]:
    marks = [mark for group in _MARK.findall(line) for mark in _MARK_ID.findall(group)]
    text = _MARK.sub("", line)
    text = _EMPHASIS.sub("", _HEADING.sub("", text)).strip()
    return text, marks


def parse_blocks(text: str) -> list[Block]:
    blocks: list[Block] = []
    paragraph: list[str] = []
    marks: list[str] = []

    def flush() -> None:
        if paragraph:
            blocks.append(Block("p", "".join(paragraph).strip(), list(marks)))
        paragraph.clear()
        marks.clear()

    for line in (text or "").splitlines():
        if not line.strip():
            flush()
            continue
        if _HEADING.match(line):
            flush()
            heading, heading_marks = _clean(line)
            if heading:
                blocks.append(Block("p", heading, heading_marks))
            continue
        if _ITEM.match(line):
            flush()
            item, item_marks = _clean(_ITEM.sub("", line, count=1))
            if item:
                blocks.append(Block("li", item, item_marks))
            continue
        clean, line_marks = _clean(line)
        paragraph.append(clean)
        marks.extend(line_marks)
    flush()
    return _bold_first(blocks)


def _bold_first(blocks: list[Block]) -> list[Block]:
    if not blocks or blocks[0].kind != "p":
        return blocks
    first = _SENTENCE.match(blocks[0].text)
    if not first:
        return [Block("b", blocks[0].text, blocks[0].marks)] + blocks[1:]
    head, rest = first.group(1).strip(), first.group(2).strip()
    out = [Block("b", head, blocks[0].marks if not rest else [])]
    if rest:
        out.append(Block("p", rest, blocks[0].marks))
    return out + blocks[1:]


def _numbers(text: str) -> list[float]:
    """Numbers worth matching: with a decimal point, a percent sign, or at least 100 (not dates and counts)."""
    out = []
    for raw in _NUMBER.findall(text or ""):
        plain = raw.rstrip("%").replace(",", "")
        try:
            value = float(plain)
        except ValueError:
            continue
        if "." in plain or raw.endswith("%") or value >= 100:
            out.append(value)
    return out


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.005, 0.0005 * max(abs(a), abs(b)))


def _rule_names(record: dict) -> list[str]:
    names = [record.get("title") or ""] + list(record.get("aliases") or [])
    return [n for n in names if len(n) >= 2]


def match_block(block: Block, records: list[dict]) -> list[str]:
    """Rules: evidence whose numbers or names appear in the block."""
    found: list[str] = []
    numbers = _numbers(block.text)
    for record in records:
        kind = record["kind"]
        if kind in ("query", "calc"):
            hit = any(_close(n, m) for n in numbers for m in record.get("numbers") or [])
        elif kind == "rule":
            hit = any(name in block.text for name in _rule_names(record))
        else:
            hit = bool(record.get("title")) and record["title"] in block.text
        if hit:
            found.append(record["evidence_id"])
    rules = {r["entry_id"] for r in records if r["evidence_id"] in found and r["kind"] == "rule"}
    for record in records:
        if record["kind"] == "source" and record.get("entry_id") in rules and record["evidence_id"] not in found:
            found.append(record["evidence_id"])
    return found


def _title_and_sub(text: str) -> tuple[str, str]:
    parts = [p.strip() for p in _CLAUSE.split(text or "") if p.strip()]
    title = parts[0][:TITLE_MAX] if parts else ""
    sub = parts[1][:SUB_MAX] if len(parts) > 1 else ""
    return title, sub


def fallback_linking(blocks: list[Block], records: list[dict]) -> Linking:
    known = {r["evidence_id"] for r in records}
    per_block = {}
    for index, block in enumerate(blocks):
        found = match_block(block, records)
        found.extend(m for m in block.marks if m in known and m not in found)
        per_block[index] = found
    groups: list[list[int]] = []
    for index, block in enumerate(blocks):
        if block.kind == "li" and groups:
            groups[-1].append(index)
        else:
            groups.append([index])
    conclusions = []
    for group in groups:
        ids: list[str] = []
        for index in group:
            ids.extend(e for e in per_block[index] if e not in ids)
        if not ids:
            continue
        title, sub = _title_and_sub(blocks[group[0]].text)
        conclusions.append({"title": title, "sub": sub, "evidence_ids": ids})
    return Linking(per_block, conclusions[:MAX_CONCLUSIONS])


def validate_linking(raw: Any, known: set[str], n_blocks: int) -> Linking | None:
    """Keep only well-formed conclusions citing known evidence; None when nothing usable is left."""
    if not isinstance(raw, dict):
        return None
    conclusions = []
    for item in raw.get("conclusions") or []:
        if not isinstance(item, dict):
            continue
        ids = [str(e) for e in item.get("evidence_ids") or [] if str(e) in known]
        if ids:
            conclusions.append({"title": str(item.get("title") or "")[:TITLE_MAX],
                                "sub": str(item.get("sub") or "")[:SUB_MAX], "evidence_ids": list(dict.fromkeys(ids))})
    blocks: dict[int, list[str]] = {}
    for item in raw.get("blocks") or []:
        index = item.get("index") if isinstance(item, dict) else None
        if isinstance(index, int) and 0 <= index < n_blocks:
            blocks[index] = [str(e) for e in item.get("evidence_ids") or [] if str(e) in known]
    if not conclusions:
        return None
    return Linking(blocks, conclusions[:MAX_CONCLUSIONS])


def _evidence_brief(record: dict) -> dict:
    return {"evidence_id": record["evidence_id"], "kind": record["kind"], "title": record.get("title"),
            "sub": record.get("sub"), "facts": record.get("facts")}


async def link(model: StructuredModel, blocks: list[Block], records: list[dict]) -> Linking:
    known = {r["evidence_id"] for r in records}
    linking = None
    if blocks and records and model.available:
        payload = {"answer_blocks": [{"index": i, "kind": b.kind, "text": b.text,
                                      "cited": [m for m in b.marks if m in known]} for i, b in enumerate(blocks)],
                   "evidence": [_evidence_brief(r) for r in records]}
        linking = validate_linking(await model.ask(LINK_SYSTEM, payload), known, len(blocks))
    if linking is None:
        linking = fallback_linking(blocks, records)
    _keep_marks(linking, blocks, known)
    for index, block in enumerate(blocks):
        cited = linking.blocks.setdefault(index, [])
        cited.extend(m for m in block.marks if m in known and m not in cited)
    return linking


def _keep_marks(linking: Linking, blocks: list[Block], known: set[str]) -> None:
    """Evidence the answer cited itself but no conclusion holds: into the conclusion sharing most evidence with the
    citing block, else a conclusion of its own (from the block's words), else the first conclusion."""
    for index, block in enumerate(blocks):
        held = {e for c in linking.conclusions for e in c["evidence_ids"]}
        missing = [m for m in dict.fromkeys(block.marks) if m in known and m not in held]
        if not missing:
            continue
        near = set(linking.blocks.get(index, []))
        best = max(linking.conclusions, key=lambda c: len(near & set(c["evidence_ids"])), default=None)
        if best is not None and near & set(best["evidence_ids"]):
            best["evidence_ids"].extend(missing)
        elif len(linking.conclusions) < MAX_CONCLUSIONS:
            title, sub = _title_and_sub(block.text)
            linking.conclusions.append({"title": title, "sub": sub, "evidence_ids": missing})
        elif linking.conclusions:
            linking.conclusions[0]["evidence_ids"].extend(missing)


def cites_of(ids: list[str], by_id: dict[str, dict]) -> list[dict]:
    seen, cites = set(), []
    for evidence_id in ids:
        record = by_id.get(evidence_id)
        if record is None:
            continue
        cite = {"kind": CITE_KINDS[record["kind"]], "label": record.get("cite_label") or record.get("title") or "",
                "evidence_id": evidence_id}
        if (cite["kind"], cite["label"]) in seen:
            continue
        seen.add((cite["kind"], cite["label"]))
        cites.append(cite)
    return sorted(cites, key=lambda c: CITE_ORDER.index(c["kind"]))


def answer_state(blocks: list[Block], linking: Linking | None, by_id: dict[str, dict], *, streaming: bool) -> dict:
    out = []
    for index, block in enumerate(blocks):
        ids = linking.blocks.get(index, []) if linking else []
        out.append({"kind": block.kind, "text": block.text, "cites": cites_of(ids, by_id)})
    return {"blocks": out, "streaming": streaming}


def _node(record: dict) -> dict:
    return {"evidence_id": record["evidence_id"], "kind": record["kind"], "title": record.get("title") or "",
            "sub": record.get("sub") or ""}


def chain_rows(linking: Linking, by_id: dict[str, dict]) -> list[dict]:
    """Each conclusion ← the calculation or rule it rests on ← the data or text behind that."""
    rows = []
    for conclusion in linking.conclusions:
        records = [by_id[e] for e in conclusion["evidence_ids"] if e in by_id]
        rule_entries = {r.get("entry_id") for r in records if r["kind"] == "rule"}
        for record in by_id.values():
            if record["kind"] == "source" and record.get("entry_id") in rule_entries and record not in records:
                records.append(record)
        middle = [_node(r) for r in records if r["kind"] in MIDDLE_KINDS]
        leaves = [_node(r) for r in records if r["kind"] not in MIDDLE_KINDS]
        rows.append({"conclusion": {"title": conclusion["title"], "sub": conclusion["sub"]},
                     "middle": middle, "leaves": leaves})
    return rows


def cited_rules(linking: Linking, by_id: dict[str, dict]) -> set[str]:
    """Entry IDs of the rules the answer cites (the reasoning path marks only those as hit)."""
    ids = [e for ids in linking.blocks.values() for e in ids]
    ids += [e for c in linking.conclusions for e in c["evidence_ids"]]
    return {str(by_id[e].get("entry_id")) for e in ids if e in by_id and by_id[e]["kind"] == "rule"}
