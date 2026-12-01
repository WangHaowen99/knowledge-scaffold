"""Small text helpers shared by evidence, cards and the flows (labels as the prototype writes them)."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from typing import Any

_TRAILING_NOTE = re.compile(r"[（(][^（）()]*[）)]\s*$")
_FROM = re.compile(r"\bfrom\s+([A-Za-z_][\w.]*)", re.IGNORECASE)
_MATCH_LABEL = re.compile(r"\(\s*\w*\s*:\s*([A-Za-z_]\w*)")

CONNECTOR_TYPES = {"postgresql": "PostgreSQL", "mysql": "MySQL", "sqlserver": "SQL Server", "neo4j": "Neo4j"}
FILE_KINDS = {"pdf": "pdf", "doc": "doc", "docx": "doc", "xls": "xls", "xlsx": "xls", "csv": "xls", "ppt": "ppt",
              "pptx": "ppt", "md": "md", "txt": "md", "html": "web", "htm": "web"}


def structured(value: Any) -> Any:
    """A script's printed JSON (``'{"loss_rate": 1.26}'``) as the object it is, so it reads as keys and values
    rather than an escaped string; anything else as it came."""
    if not isinstance(value, str) or value.strip()[:1] not in ("{", "["):
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    return parsed if isinstance(parsed, (dict, list)) else value


def short_title(title: str) -> str:
    """「一次网运行调度规程（2025 修订）.pdf」→「一次网运行调度规程」."""
    stem, ext = os.path.splitext(title or "")
    base = stem if ext and len(ext) <= 6 else (title or "")
    return _TRAILING_NOTE.sub("", base).strip() or base.strip()


def file_kind(name: str) -> str:
    ext = os.path.splitext(name or "")[1].lower().lstrip(".")
    return FILE_KINDS.get(ext, "doc")


def connector_label(kind: str | None) -> str:
    return CONNECTOR_TYPES.get(str(kind or "").lower(), str(kind or ""))


def source_label(doc: dict) -> str:
    """The tag text of a source: 「一次网运行调度规程 · 第 12 页」, or the locator when there is no page."""
    title = short_title(str(doc.get("title") or ""))
    page = doc.get("page")
    if isinstance(page, int):
        return f"{title} · 第 {page} 页"
    locator = str(doc.get("locator") or "")
    return f"{title} · {locator}" if locator else title


def source_sub(doc: dict) -> str:
    """The second line of a source node: 「第 12 页 · 4.2 节」."""
    parts = []
    if isinstance(doc.get("page"), int):
        parts.append(f"第 {doc['page']} 页")
    if doc.get("locator"):
        parts.append(str(doc["locator"]))
    return " · ".join(parts)


def number(value: Any) -> str:
    """1330 → 「1,330」, 18.6 → 「18.6」, 1.4 → 「1.4」."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return f"{int(value):,}"


def seconds(ms: Any) -> str:
    try:
        return f"{float(ms) / 1000:.1f} s"
    except (TypeError, ValueError):
        return ""


def table_of(statement: str) -> str:
    """The first table of a SQL statement, or the first node label of a Cypher one."""
    found = _FROM.search(statement or "")
    if found:
        return found.group(1)
    label = _MATCH_LABEL.search(statement or "")
    return label.group(1) if label else ""


def data_as_of(value: str | None) -> str | None:
    """「2026-11-30T00:00:00」→「11-29 24:00」; other times → 「MM-DD HH:MM」."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if (moment.hour, moment.minute, moment.second) == (0, 0, 0):
        day = moment - timedelta(days=1)
        return f"{day.month:02d}-{day.day:02d} 24:00"
    return f"{moment.month:02d}-{moment.day:02d} {moment.hour:02d}:{moment.minute:02d}"


def effective_sandbox(runtime: dict) -> dict:
    """How the consumer actually runs a package's scripts (consumer-agent/v1 §7 ``effective``); an older adapter
    only says what is configured."""
    configured = runtime.get("sandbox") or {}
    return configured.get("effective") or configured


def sandbox_word(mode: str | None) -> str:
    """How a script ran: 「沙箱」 under jiuwenbox, 「本地」 otherwise (the consumer's effective mode)."""
    return "沙箱" if mode == "jiuwenbox" else "本地"
