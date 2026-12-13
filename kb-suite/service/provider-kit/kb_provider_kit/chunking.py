"""Heading-aware Markdown blocks and their source offsets."""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
IMAGE_LINE_RE = re.compile(r"^\s*!\[[^\]]*\]\([^)]*\)\s*$")
HTML_TABLE_OPEN = re.compile(r"<table\b", re.IGNORECASE)
HTML_TABLE_CLOSE = re.compile(r"</table\s*>", re.IGNORECASE)

ANCHOR_KIND = {
    "heading": "heading",
    "paragraph": "paragraph",
    "list": "list",
    "code": "code",
    "table": "table",
    "image": "image",
}


@dataclass
class Block:
    start: int
    end: int
    kind: str
    header_path: tuple[str, ...]
    level: int = 0
    anchor_id: str = ""


class _Lines:
    def __init__(self, text: str) -> None:
        self.text = text
        self.starts = [0]
        for match in re.finditer("\n", text):
            self.starts.append(match.end())

    def line_of(self, offset: int) -> int:
        return bisect.bisect_right(self.starts, offset)

    def __len__(self) -> int:
        return len(self.starts)

    def span(self, index: int) -> tuple[int, int]:
        start = self.starts[index]
        end = self.starts[index + 1] - 1 if index + 1 < len(self.starts) else len(self.text)
        return start, end


def parse_blocks(markdown: str, doc_id: str = "") -> list[Block]:
    lines = _Lines(markdown)
    blocks: list[Block] = []
    stack: list[tuple[int, str]] = []
    counters: dict[str, int] = {}

    def path() -> tuple[str, ...]:
        return tuple(title for _, title in stack)

    def emit(start: int, end: int, kind: str, level: int = 0) -> None:
        if end <= start or not markdown[start:end].strip():
            return
        anchor_kind = ANCHOR_KIND[kind]
        index = counters.get(anchor_kind, 0)
        counters[anchor_kind] = index + 1
        anchor = f"{doc_id}:{anchor_kind}:{index}" if doc_id else ""
        blocks.append(Block(start, end, kind, path(), level, anchor))

    i = 0
    para_start: int | None = None
    para_kind = "paragraph"
    para_end = 0

    def flush_para() -> None:
        nonlocal para_start
        if para_start is not None:
            emit(para_start, para_end, para_kind)
            para_start = None

    total = len(lines)
    while i < total:
        start, end = lines.span(i)
        line = markdown[start:end]
        stripped = line.strip()

        fence = FENCE_RE.match(line)
        if fence:
            flush_para()
            marker = fence.group(1)[0] * 3
            j = i + 1
            block_end = end
            while j < total:
                s, e = lines.span(j)
                block_end = e
                if markdown[s:e].strip().startswith(marker):
                    break
                j += 1
            emit(start, block_end, "code")
            i = j + 1
            continue

        if HTML_TABLE_OPEN.search(line):
            flush_para()
            j = i
            block_end = end
            while j < total:
                s, e = lines.span(j)
                block_end = e
                if HTML_TABLE_CLOSE.search(markdown[s:e]):
                    break
                j += 1
            emit(start, block_end, "table")
            i = j + 1
            continue

        if stripped.startswith("|"):
            flush_para()
            j = i
            block_end = end
            while j < total:
                s, e = lines.span(j)
                if not markdown[s:e].strip().startswith("|"):
                    break
                block_end = e
                j += 1
            emit(start, block_end, "table")
            i = j
            continue

        heading = HEADING_RE.match(line)
        if heading:
            flush_para()
            level = len(heading.group(1))
            title = heading.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            emit(start, end, "heading", level)
            i += 1
            continue

        if not stripped:
            flush_para()
            i += 1
            continue

        if IMAGE_LINE_RE.match(line):
            flush_para()
            emit(start, end, "image")
            i += 1
            continue

        is_list = bool(LIST_RE.match(line))
        if para_start is None:
            para_start = start
            para_kind = "list" if is_list else "paragraph"
        elif is_list and para_kind != "list":
            flush_para()
            para_start = start
            para_kind = "list"
        para_end = end
        i += 1
    flush_para()
    return blocks
