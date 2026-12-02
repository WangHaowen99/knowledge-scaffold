"""Evidence records and their drawer details (contract ontology-agent/v1 §6.4).

A record is made while a consumer run goes: one per data query (from onto-data's query log), per script
run, per rule read, per source (a rule's provenance or a knowledge-base hit). Besides the §6.4 ``detail``
it keeps what the answer tags and the evidence chain show (``cite_label``, ``title``, ``sub``) and short
``facts`` for linking the answer to it. Source page text is fetched from kb-gateway when first opened.
"""

from __future__ import annotations

import logging
import os
import posixpath
from typing import Any

from onto_kit.errors import ApiError

from ..cards.store import new_id
from ..clients.kbsearch import KbSearch
from ..runs.db import Db
from ..runs.http import Who
from . import format as fmt

logger = logging.getLogger(__name__)

ROWS_MAX = 50
CELL_MAX = 200
FACTS_MAX = 400
KINDS = ("query", "calc", "rule", "source")


def _dir(folder: str) -> str:
    """「scripts」→「scripts/」, as the prototype writes a package folder."""
    return posixpath.join(folder, "") if folder else ""


def _dotted(*parts: str) -> str:
    return " · ".join(p for p in parts if p)


def _cell(value: Any) -> Any:
    if isinstance(value, str) and len(value) > CELL_MAX:
        return value[:CELL_MAX]
    return value


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _column_names(columns: Any, rows: list) -> list[str]:
    names = []
    for column in columns or []:
        names.append(str(column.get("name")) if isinstance(column, dict) else str(column))
    if not names and rows and isinstance(rows[0], dict):
        names = [str(k) for k in rows[0]]
    return names


def _row_values(row: Any, names: list[str]) -> list[Any]:
    if isinstance(row, dict):
        return [row.get(name) for name in names]
    return list(row) if isinstance(row, (list, tuple)) else [row]


def _numeric_column(names: list[str], rows: list) -> int | None:
    """The last column whose values are all numbers (the measured value; keys and times come first)."""
    found = None
    for index, _ in enumerate(names):
        values = [_row_values(r, names)[index] for r in rows]
        present = [v for v in values if v is not None]
        if present and all(_as_number(v) is not None for v in present):
            found = index
    return found


def summarize_query(entry: dict) -> dict:
    """One onto-data query log entry → a §6.4 ``queries`` item plus its value for labels."""
    rows = list(entry.get("rows") or [])[:ROWS_MAX]
    names = _column_names(entry.get("columns"), rows)
    statements = entry.get("statements") or []
    statement = statements[0] if statements and isinstance(statements[0], dict) else {}
    count = int(entry.get("row_count") or len(rows))
    item = {"title": str(entry.get("resource") or ""), "statement": str(statement.get("text") or ""),
            "language": str(statement.get("language") or "sql"), "columns": names,
            "rows": [[_cell(v) for v in _row_values(r, names)] for r in rows], "row_count": count, "note": ""}
    value = None
    column = _numeric_column(names, rows)
    if column is not None:
        item["highlight_column"] = names[column]
        numbers = [_as_number(_row_values(r, names)[column]) for r in rows]
        numbers = [n for n in numbers if n is not None]
        value = numbers[0] if len(numbers) == 1 else (sum(numbers) / len(numbers) if numbers else None)
    if count == 1 and value is not None:
        item["note"] = f"1 行 · {fmt.number(value)}"
    elif value is not None:
        item["note"] = f"共 {count} 行 · 均值 {fmt.number(round(value, 2))}"
    else:
        item["note"] = f"共 {count} 行"
    return {"item": item, "value": value, "table": fmt.table_of(item["statement"]), "numbers": numbers_of(rows)}


def numbers_of(value: Any, limit: int = 200) -> list[float]:
    """Numbers found in a JSON value (for matching them against the answer)."""
    out: list[float] = []
    stack = [value]
    while stack and len(out) < limit:
        current = stack.pop()
        if isinstance(current, dict):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            stack.extend(current)
        else:
            number = _as_number(current) if not isinstance(current, str) or current[:1].isdigit() else None
            if number is not None:
                out.append(number)
    return out


def query_record(entries: list[dict], *, connector: dict | None) -> dict:
    summaries = [summarize_query(e) for e in entries]
    first = summaries[0] if summaries else {"item": {"title": "", "row_count": 0}, "value": None, "table": ""}
    connector = connector or (entries[0].get("connector") if entries else None) or {}
    elapsed = sum(int(e.get("elapsed_ms") or 0) for e in entries)
    name, kind = str(connector.get("name") or ""), str(connector.get("type") or "")
    title = first["item"]["title"]
    if first["value"] is not None:
        title = f"{title} {fmt.number(round(first['value'], 2))}"
    rows = sum(s["item"]["row_count"] for s in summaries)
    numbers: list[float] = []
    for summary in summaries:
        numbers.extend(summary["numbers"])
        if summary["value"] is not None:
            numbers.append(round(summary["value"], 2))
    facts = "；".join(f"{s['item']['title']} {s['item']['note']}" for s in summaries)
    return {
        "kind": "query", "title": title.strip(), "sub": f"{first['table'] or first['item']['title']} · {rows} 行",
        "cite_label": name, "facts": facts[:FACTS_MAX], "numbers": numbers,
        "query_ids": [str(e.get("query_id") or "") for e in entries],
        "detail": {"connector": {"name": name, "type": kind}, "generated_by": "mapping", "account": "readonly",
                   "elapsed_ms": elapsed, "queries": [s["item"] for s in summaries],
                   "title": f"查询 · {name}",
                   "meta": f"{fmt.connector_label(kind)} · 按映射生成 · 只读账号 · {elapsed} ms"},
    }


def calc_record(*, path: str, version: str, elapsed_ms: int, ok: bool, arguments: Any, output: Any, source: str,
                runtime: dict) -> dict:
    arguments, output = fmt.structured(arguments), fmt.structured(output)
    configured = runtime.get("sandbox") or {}
    sandbox = fmt.effective_sandbox(runtime)
    word = fmt.sandbox_word(sandbox.get("mode"))
    name = os.path.basename(path) or path
    folder = os.path.dirname(path)
    exit_code = 0 if ok else 1
    return {
        "kind": "calc", "title": name, "sub": f"{word}运行 · {fmt.seconds(elapsed_ms)}", "cite_label": name,
        "facts": f"{name} 输入 {arguments} 输出 {output}"[:FACTS_MAX], "numbers": numbers_of([arguments, output]),
        "detail": {"script": {"path": path, "package_version": version}, "elapsed_ms": elapsed_ms,
                   "exit_code": exit_code, "input": arguments, "output": output,
                   "sandbox": {"network": sandbox.get("network"), "files": sandbox.get("files"),
                               "timeout_s": configured.get("timeout_s"), "mode": sandbox.get("mode"),
                               "reason": sandbox.get("reason")},
                   "source": source, "title": f"{name} · {word}运行",
                   "meta": _dotted(f"本体包 v{version}", _dir(folder), fmt.seconds(elapsed_ms), f"退出码 {exit_code}")},
    }


def rule_record(entry: dict, version: str) -> dict:
    path = str(entry.get("path") or "")
    folder = os.path.dirname(path)
    title = str(entry.get("title") or entry.get("key") or "")
    return {
        "kind": "rule", "title": title, "sub": _dotted(f"本体包 v{version}", _dir(folder)),
        "cite_label": title, "entry_id": entry.get("id"), "aliases": list(entry.get("aliases") or []),
        "facts": f"{title}：{entry.get('summary') or ''}"[:FACTS_MAX], "numbers": [],
        "detail": {"entry_id": entry.get("id"), "title": title, "summary": entry.get("summary") or "", "path": path,
                   "version": version},
    }


def source_record(doc: dict, *, quote: str, anchor: str | None, origin: str, entry_id: str | None = None,
                  resolvable: bool = True) -> dict:
    return {
        "kind": "source", "title": fmt.short_title(str(doc.get("title") or "")), "sub": fmt.source_sub(doc),
        "cite_label": fmt.source_label(doc), "origin": origin, "entry_id": entry_id,
        "facts": f"{doc.get('title') or ''}：{quote}"[:FACTS_MAX], "numbers": [],
        "detail": {"doc": doc, "anchor": anchor, "quote": quote, "resolvable": resolvable},
    }


class EvidenceStore:
    def __init__(self, db: Db, kb: KbSearch, document_link: str) -> None:
        self._db = db
        self._kb = kb
        self._document_link = document_link

    def add(self, record: dict, *, run_id: str, session_id: str, package_id: str, version: str) -> dict:
        record = {**record, "evidence_id": new_id("ev"), "run_id": run_id, "session_id": session_id,
                  "package_id": package_id, "version": version}
        self._db.put_evidence(record)
        return record

    def get(self, evidence_id: str) -> dict | None:
        return self._db.get_evidence(evidence_id)

    def save(self, record: dict) -> None:
        """Store a record changed after it was added (a source pinned to the paragraph the answer cites)."""
        self._db.put_evidence(record)

    async def detail(self, record: dict, who: Who) -> dict:
        out = {"evidence_id": record["evidence_id"], "kind": record["kind"], **record.get("detail", {})}
        if record["kind"] != "source":
            return out
        if "page_text" not in record["detail"]:
            page = await self._page(record["detail"], who)
            if page.pop("retry", False):
                out.update(page)
            else:
                record["detail"].update(page)
                self._db.put_evidence(record)
        out.update(record["detail"])
        for key in ("anchor", "section", "quotes"):
            out.pop(key, None)
        return out

    async def _page(self, detail: dict, who: Who) -> dict:
        doc = detail.get("doc") or {}
        quote = str(detail.get("quote") or "")
        # what the answer rests on: the paragraphs a cited passage was pinned to, else the quote
        marks = [str(m) for m in detail.get("quotes") or [] if m] or ([quote] if quote else [])
        fallback = [{"kind": "p", "text": quote, "highlight": True}] if quote else []
        page = doc.get("page") if isinstance(doc.get("page"), int) else None
        title = os.path.splitext(str(doc.get("title") or ""))[0]
        usable = bool(doc.get("kind") == "kb" and doc.get("doc_id") and detail.get("resolvable", True))
        base = self._frame(doc, page, title, str(detail.get("section") or ""), usable)
        base["page_text"] = fallback
        if not usable:
            return base
        try:
            text = await self._kb.page(who, str(doc["doc_id"]), page=page, marks=marks,
                                       title=str(doc.get("title") or ""))
        except ApiError as exc:
            logger.warning("page text of a source unavailable: %s", exc.code)
            return {**base, "retry": True}
        if not text.items:
            return base
        if text.page is not None and text.page != page:
            # the quote is on another page of the passage than the hit's first one
            doc = {**doc, "page": text.page}
            base = {**self._frame(doc, text.page, title, str(detail.get("section") or ""), usable), "doc": doc}
        base["page_text"] = text.items
        base["header"]["section"] = text.section or base["header"]["section"] or text.heading
        return base

    def _frame(self, doc: dict, page: int | None, title: str, section: str, usable: bool) -> dict:
        """Header, footer, meta and link of a source page (§6.4); the link only for a document kb-gateway has."""
        folder = " / ".join(p for p in str(doc.get("folder") or "").split("/") if p)
        meta = " · ".join(p for p in (str(doc.get("kb_name") or ""), folder, f"第 {page} 页" if page else "") if p)
        link = None
        if usable:
            link = self._document_link.format(kb_id=doc.get("kb_id") or "", doc_id=doc["doc_id"])
            link = f"{link}?page={page}" if page else link
        return {"header": {"title": title, "section": section}, "footer": f"— {page} —" if page else "",
                "meta": meta, "open_link": link}
