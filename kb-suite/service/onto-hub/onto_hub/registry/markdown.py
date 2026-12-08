"""Tolerant readers for the markdown of ontology packages: frontmatter, headings, tables, links.

Package documents come from modeling's renderer, from hand-written packages and from older templates, so
every reader here returns "what it could find" instead of failing on a missing block.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

import yaml

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
SEPARATOR_CELL_RE = re.compile(r"^:?-{2,}:?$")
WIKI_LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
LIST_MARK_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+")
ALIAS_SPLIT_RE = re.compile(r"[、,，;；/]")
EMPTY_MARKS = {"", "无", "-", "—", "–", "n/a", "none"}


def split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """``---`` YAML block at the very top → (data, rest). A broken block gives ``{}`` and is still removed."""
    text = text.replace("\r\n", "\n").lstrip("﻿")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text
    raw = text[4:end]
    rest = text[end + 4:]
    rest = rest[1:] if rest.startswith("\n") else rest
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        data = None
    return (data if isinstance(data, dict) else {}), rest


@dataclass(frozen=True)
class Section:
    level: int
    title: str
    text: str


def _code_fence_mask(lines: list[str]) -> list[bool]:
    inside, mask = False, []
    for line in lines:
        if line.strip().startswith("```"):
            inside = not inside
            mask.append(True)
            continue
        mask.append(inside)
    return mask


def sections(body: str) -> list[Section]:
    """Every heading with the text up to the next heading of the same or a higher level."""
    lines = body.replace("\r\n", "\n").split("\n")
    in_code = _code_fence_mask(lines)
    heads = []
    for index, line in enumerate(lines):
        match = None if in_code[index] else HEADING_RE.match(line)
        if match:
            heads.append((index, len(match.group(1)), match.group(2).strip()))
    found = []
    for pos, (index, level, title) in enumerate(heads):
        end = len(lines)
        for later_index, later_level, _ in heads[pos + 1:]:
            if later_level <= level:
                end = later_index
                break
        found.append(Section(level, title, "\n".join(lines[index + 1:end]).strip()))
    return found


def norm(text: str) -> str:
    """Spaces removed, lower case: how headings and table headers are compared."""
    return re.sub(r"\s+", "", text or "").lower()


def section(body: str, names: Iterable[str]) -> str:
    """Text of the first heading whose title is one of ``names`` (spaces and case ignored)."""
    wanted = {norm(n) for n in names}
    for item in sections(body):
        if norm(item.title) in wanted:
            return item.text
    return ""


def split_row(line: str) -> list[str]:
    """Cells of one markdown table row; ``\\|`` stays inside a cell."""
    value = line.strip()
    value = value[1:] if value.startswith("|") else value
    value = value[:-1] if value.endswith("|") and not value.endswith("\\|") else value
    cells, current, escaped = [], "", False
    for char in value:
        if escaped:
            current += char
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append(current.strip())
            current = ""
        else:
            current += char
    cells.append(current.strip())
    return cells


def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all(SEPARATOR_CELL_RE.match(c.replace(" ", "")) for c in cells if c)


def table(text: str) -> tuple[list[str], list[list[str]]]:
    """The first table in ``text`` → (header cells, data rows)."""
    rows: list[list[str]] = []
    started = False
    for line in text.split("\n"):
        if line.strip().startswith("|"):
            started = True
            cells = split_row(line)
            if not _is_separator(cells):
                rows.append(cells)
        elif started:
            break
    if not rows:
        return [], []
    return rows[0], rows[1:]


def column(headers: list[str], names: Iterable[str]) -> int:
    """Index of the first header matching one of ``names`` (spaces and case ignored); -1 when absent."""
    normalized = [norm(h) for h in headers]
    for name in names:
        target = norm(name)
        if target in normalized:
            return normalized.index(target)
    return -1


def cell(row: list[str], index: int) -> str:
    return row[index].strip() if 0 <= index < len(row) else ""


def is_empty(value: str) -> bool:
    return (value or "").strip().lower() in EMPTY_MARKS


def plain(value: str) -> str:
    """Link markup and code ticks removed: ``[[补水泵]]``, ``[补水泵](补水泵.md)``, `` `x` `` → the name."""
    text = WIKI_LINK_RE.sub(lambda m: m.group(1).strip(), value or "")
    text = MD_LINK_RE.sub(lambda m: m.group(1).strip(), text)
    return text.replace("`", "").strip()


def wiki_links(text: str) -> list[str]:
    return [m.group(1).strip() for m in WIKI_LINK_RE.finditer(text or "")]


def names_list(value: Any) -> list[str]:
    """Aliases written as a YAML list or as one string separated by 、 , ; /."""
    if isinstance(value, (list, tuple)):
        items = [str(v) for v in value if v is not None]
    elif isinstance(value, str):
        items = ALIAS_SPLIT_RE.split(value)
    else:
        items = []
    out: list[str] = []
    for item in items:
        name = plain(item).strip()
        if name and not is_empty(name) and name not in out:
            out.append(name)
    return out


def first_paragraph(body: str, limit: int = 200) -> str:
    """First prose paragraph (no heading, table, list, quote or code), cut to ``limit`` characters."""
    lines = body.replace("\r\n", "\n").split("\n")
    in_code = _code_fence_mask(lines)
    paragraph: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        skip = in_code[index] or stripped.startswith(("#", "|", ">", "-", "*", "<!--"))
        if not stripped or skip:
            if paragraph:
                break
            continue
        paragraph.append(stripped)
    text = plain(" ".join(paragraph))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def code_masked_lines(body: str) -> list[tuple[str, bool]]:
    lines = body.replace("\r\n", "\n").split("\n")
    return list(zip(lines, _code_fence_mask(lines)))
