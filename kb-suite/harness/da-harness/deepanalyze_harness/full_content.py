"""Bounded full-content attachments for host display projections."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from .mapping import MAX_TOOL_RESULT_CHARS, todo_item_data

MAX_PANEL_TODOS = 200
MAX_TURN_ATTACHMENTS = 20
WRITE_CHARS = 16384


@dataclass(frozen=True)
class FullContent:
    stem: str
    extension: str
    title: str
    mime_type: str
    value: Any

    def chunks(self) -> Iterable[str]:
        if self.extension == ".txt":
            for offset in range(0, len(self.value), WRITE_CHARS):
                yield self.value[offset:offset + WRITE_CHARS]
            return
        yield from json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(self.value)


def full_content(event: str, data: dict[str, Any]) -> FullContent | None:
    """Retain the exact tool text or every normalized plan item, without raw metadata."""
    output = data.get("output")
    if event == "tool_result" and isinstance(output, str) and len(output) > MAX_TOOL_RESULT_CHARS:
        return FullContent("full-tool-result", ".txt", "完整工具结果", "text/plain", output)
    if event == "todo_update":
        plan = todo_item_data(data)
        if plan is not None and len(plan["todos"]) > MAX_PANEL_TODOS:
            return FullContent("full-plan", ".json", "完整任务计划", "application/json", plan)
    return None


class ContentTooLarge(Exception):
    """The attachment exceeded the configured delivery bound."""


class ContentCancelled(Exception):
    """The turn was cancelled before the full content could be delivered."""


async def write_content(part: Path, content: FullContent, limit: int, cancelled: Callable[[], bool]) -> int:
    """Write UTF-8 incrementally; callers own publication and unconditional cleanup."""
    size = 0
    with part.open("xb") as stream:
        for text in content.chunks():
            # JSON may yield one very long string, so split every encoder fragment too.
            for offset in range(0, len(text), WRITE_CHARS):
                if cancelled():
                    raise ContentCancelled
                chunk = text[offset:offset + WRITE_CHARS].encode("utf-8")
                size += len(chunk)
                if size > limit:
                    raise ContentTooLarge
                stream.write(chunk)
                await asyncio.sleep(0)
    return size
