"""Shared parser results and bounded access to external media services."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from ..job_control import Defer


class ParseError(Exception):
    def __init__(self, code: str, message: str, *, retriable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retriable = retriable


@dataclass
class SourceBlock:
    start: int
    end: int
    locator: dict


@dataclass
class ParseResult:
    markdown: str
    engine: str
    source_blocks: list[SourceBlock] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    title: str = ""
IMAGE_TYPES = {"jpg", "jpeg", "png", "gif", "bmp", "tiff", "webp"}
MINERU_IMAGE_TYPES = IMAGE_TYPES | {"tif"}
AUDIO_TYPES = {"mp3", "wav", "flac", "aac", "ogg", "m4a", "wma"}
VIDEO_TYPES = {"mp4", "avi", "mov", "mkv", "webm", "flv", "wmv"}

_slots: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]] = {}


@asynccontextmanager
async def service_slot(name: str, limit: int, wait_s: float):
    """Hold one of ``limit`` per-process slots for an external service.

    A job that gets no slot within ``wait_s`` goes back to the queue without
    using an attempt (jobs.Defer) instead of waiting past its lease.
    """

    loop = asyncio.get_running_loop()
    held = _slots.get(name)
    if held is None or held[0] is not loop:
        held = (loop, asyncio.Semaphore(max(1, limit)))
        _slots[name] = held
    gate = held[1]
    try:
        async with asyncio.timeout(wait_s):
            await gate.acquire()
    except TimeoutError:
        raise Defer(30) from None
    try:
        yield
    finally:
        gate.release()
