"""The answer card and the evidence chain card, from one linking of the answer to the collected evidence.

``parse_blocks`` turns the streamed answer into blocks: the first sentence bold (``b``), list items (``li``),
paragraphs (``p``; a Markdown table is a paragraph of its own, its rows kept one per line), and takes out the evidence
IDs the answer wrote itself: ``[ctx:ev_…]`` (the form the consumer adapter asks for), ``[ev_…]``, and bare or labelled
ones (「（evidence_id: ev_…）」「运行证据 ev_…」). Known IDs become the block's citations, the others are dropped: a
reader cannot use an ID. ``link`` decides which evidence each block and each conclusion rests on: one
structured model call (1–4 conclusions, each citing only known ``evidence_id``s; unknown IDs are dropped), or,
without a model, rules (a conclusion per paragraph; evidence matched by the numbers and rule names in the text).
Either way, what the answer cited itself is in a conclusion. The answer's tags and the chain use the same linking.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from ..evidence import format as fmt
from .llm import StructuredModel

# an evidence ID: onto-hub's (``ev_`` + 12 hex) or one the consumer engine made up its own way
_EV = r"(?<![0-9A-Za-z_])ev_[0-9A-Za-z]{8,64}(?![0-9A-Za-z_])"
_EV_LABEL = r"(?:(?:ctx|evidence[ _]?ids?|证据编号|证据号|运行证据|证据|详见|参见|见)\s*[:：=]?\s*)?"
_EV_GROUP = _EV_LABEL + _EV + r"(?:\s*(?:[,，、;；]|和|与|及)\s*" + _EV_LABEL + _EV + r")*"
_MARK = re.compile(r"\s*[\[【(（]\s*" + _EV_GROUP + r"\s*[\]】)）]")
_LOOSE_MARK = re.compile(r"\s*[,，、;；:：]?\s*" + _EV_GROUP)
_MARK_ID = re.compile(_EV)
_EMPTY_BRACKETS = re.compile(r"\s*[\[【(（]\s*[,，、;；:：]?\s*[\]】)）]")
_BRACKET_LEAD = re.compile(r"([\[【(（])\s*[,，、;；]\s*")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^[\s|:\-]+$")
_ITEM = re.compile(r"^\s*(?:[-*•·]|\d+[.、)）])\s+")
_HEADING = re.compile(r"^\s*#{1,6}\s+")
_EMPHASIS = re.compile(r"\*\*|__|`")
_SENTENCE = re.compile(r"^(.+?(?:[。！？!?]|\.(?=\s|$)))\s*(.*)$", re.S)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?%?")
# a tool's error object passed on into the answer as it was (the consumer engine's 「阻塞原因：{…}」)
_JSON_START = re.compile(r'\{\s*"[A-Za-z_][\w-]*"\s*:')
_JSON_ERROR = re.compile(r'"(?:error_code|error)"\s*:|"success"\s*:\s*false|"status"\s*:\s*"(?:error|failed)"')
_JSON_MESSAGE = re.compile(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)')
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
    # a Markdown table (shown as ``p``, rows one per line)
    table: bool = False


@dataclass
class Linking:
    blocks: dict[int, list[str]]
    conclusions: list[dict]


def _json_end(text: str, start: int) -> int:
    """Where the JSON object starting at ``start`` closes; the end of the text when it was cut short."""
    depth, quoted, escaped = 0, False, False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return len(text)


def _error_words(blob: str) -> str:
    found = _JSON_MESSAGE.search(blob)
    if not found:
        return ""
    try:
        return str(json.loads(f'"{found.group(1)}"'))
    except ValueError:
        return found.group(1)


def without_error_json(line: str) -> str:
    """A tool's error object in the answer → its message (left out when it has none); other JSON stays."""
    out: list[str] = []
    position = 0
    while True:
        found = _JSON_START.search(line, position)
        if found is None:
            out.append(line[position:])
            return "".join(out)
        end = _json_end(line, found.start())
        blob = line[found.start():end]
        out.append(line[position:found.start()])
        out.append(_error_words(blob) if _JSON_ERROR.search(blob) else blob)
        position = end


def _clean(line: str) -> tuple[str, list[str]]:
    marks: list[str] = []
    line = without_error_json(line)

    def take(match: re.Match) -> str:
        marks.extend(_MARK_ID.findall(match.group(0)))
        return ""

    text = _LOOSE_MARK.sub(take, _MARK.sub(take, line))
    text = _BRACKET_LEAD.sub(r"\1", _EMPTY_BRACKETS.sub("", text))
    text = _EMPHASIS.sub("", _HEADING.sub("", text)).strip()
    return text, list(dict.fromkeys(marks))


def parse_blocks(text: str) -> list[Block]:
    blocks: list[Block] = []
    paragraph: list[str] = []
    marks: list[str] = []
    table: list[str] = []

    def flush() -> None:
        if paragraph:
            blocks.append(Block("p", "".join(paragraph).strip(), list(marks)))
        elif table:
            blocks.append(Block("p", "\n".join(table), list(marks), table=True))
        paragraph.clear()
        table.clear()
        marks.clear()

    for line in (text or "").splitlines():
        if not line.strip():
            flush()
            continue
        if _TABLE_ROW.match(line):
            if paragraph:
                flush()
            row, row_marks = _clean(line)
            table.append(row)
            marks.extend(row_marks)
            continue
        if table:
            flush()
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
    if not blocks or blocks[0].kind != "p" or blocks[0].table:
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
    rows = table_rows(text)
    if rows:
        return _table_title(rows)
    parts = [p.strip() for p in _CLAUSE.split(text or "") if p.strip()]
    title = parts[0][:TITLE_MAX] if parts else ""
    sub = parts[1][:SUB_MAX] if len(parts) > 1 else ""
    return title, sub


def table_rows(text: str) -> list[list[str]]:
    """The data rows of a Markdown table (head and rule rows left out); [] when ``text`` is not one."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    if len(lines) < 3 or not all(_TABLE_ROW.match(line) for line in lines) or not _TABLE_RULE.match(lines[1]):
        return []
    return [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines[2:]]


def _cells_text(cells: list[str], limit: int) -> str:
    """A row's cells one after another, as many whole cells as fit in ``limit`` (the first one cut if it must)."""
    out = ""
    for cell in (c for c in cells if c):
        joined = f"{out} {cell}".strip()
        if len(joined) > limit:
            return out or joined[:limit]
        out = joined
    return out


def _table_title(rows: list[list[str]]) -> tuple[str, str]:
    """A table as a conclusion: the item and value of its last row with a number (where a result usually is) as the
    title, those of the first row as the sub; never the table's own markup."""
    numbered = [row for row in rows if _NUMBER.search(" ".join(row))]
    last = numbered[-1] if numbered else rows[-1]
    title = _cells_text(last[:2], TITLE_MAX)
    sub = _cells_text(rows[0][:2], SUB_MAX) if rows[0] is not last else ""
    return title, sub


def _plain_title(text: str, limit: int) -> str:
    """A conclusion's words without table markup (a model may copy a table row into them)."""
    return re.sub(r"\s+", " ", re.sub(r"\|+|-{3,}", " ", text or "")).strip()[:limit]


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
            conclusions.append({"title": _plain_title(str(item.get("title") or ""), TITLE_MAX),
                                "sub": _plain_title(str(item.get("sub") or ""), SUB_MAX),
                                "evidence_ids": list(dict.fromkeys(ids))})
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


Owner = tuple[str, int]  # ("block", index) or ("conclusion", index)


def citing(blocks: list[Block], linking: Linking) -> dict[str, list[tuple[Owner, str]]]:
    """Evidence ID → the statements citing it, with their words: answer blocks, and conclusions (title and sub)."""
    out: dict[str, list[tuple[Owner, str]]] = {}
    for index, ids in sorted(linking.blocks.items()):
        if 0 <= index < len(blocks):
            for evidence_id in dict.fromkeys(ids):
                out.setdefault(evidence_id, []).append((("block", index), blocks[index].text))
    for index, conclusion in enumerate(linking.conclusions):
        words = f"{conclusion['title']} {conclusion['sub']}".strip()
        for evidence_id in dict.fromkeys(conclusion["evidence_ids"]):
            out.setdefault(evidence_id, []).append((("conclusion", index), words))
    return out


def recite(linking: Linking, owners: list[Owner], old: str, new: str) -> None:
    """These statements cite ``new`` where they cited ``old``."""
    for kind, index in owners:
        holder = linking.blocks if kind == "block" else linking.conclusions[index]
        key = index if kind == "block" else "evidence_ids"
        holder[key] = list(dict.fromkeys(new if evidence_id == old else evidence_id for evidence_id in holder[key]))


def cites_of(ids: list[str], by_id: dict[str, dict]) -> list[dict]:
    seen, cites = set(), []
    for evidence_id in ids:
        record = by_id.get(evidence_id)
        if record is None:
            continue
        cite = {"kind": CITE_KINDS[record["kind"]], "label": record.get("cite_label") or record.get("title") or "",
                "evidence_id": evidence_id}
        if record["kind"] == "source":
            # the label drops the extension: the file type goes with it (a Word or Excel file is not a PDF)
            cite["file"] = fmt.file_kind(str(((record.get("detail") or {}).get("doc") or {}).get("title") or ""))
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
