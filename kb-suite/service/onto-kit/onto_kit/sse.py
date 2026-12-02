"""Resumable server-sent events.

An ``EventLog`` is one stream (a run, a job, a card feed): events get sequence numbers starting at 1,
subscribers replay from ``after`` and then wait for new ones. Logs stay readable after they close until
the owner drops them. ``frame`` renders the wire format ``id: <seq>\\nevent: <type>\\ndata: <json>\\n\\n``.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

HEARTBEAT_S = 15.0


@dataclass(frozen=True)
class Event:
    seq: int
    type: str
    data: dict[str, Any]
    at: float


def frame(event: Event) -> str:
    payload = json.dumps(event.data, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event.seq}\nevent: {event.type}\ndata: {payload}\n\n"


@dataclass
class EventLog:
    max_events: int = 20000
    events: list[Event] = field(default_factory=list)
    closed: bool = False
    _changed: asyncio.Condition = field(default_factory=asyncio.Condition)

    @property
    def last_seq(self) -> int:
        return self.events[-1].seq if self.events else 0

    async def append(self, type_: str, data: dict[str, Any]) -> Event:
        async with self._changed:
            event = Event(self.last_seq + 1, type_, data, time.time())
            self.events.append(event)
            if len(self.events) > self.max_events:
                del self.events[: len(self.events) - self.max_events]
            self._changed.notify_all()
            return event

    async def close(self) -> None:
        async with self._changed:
            self.closed = True
            self._changed.notify_all()

    def since(self, after: int) -> list[Event]:
        return [e for e in self.events if e.seq > after]

    async def follow(self, after: int = 0, *, heartbeat_s: float = HEARTBEAT_S) -> AsyncIterator[Event | None]:
        """Yield events after ``after``; yield None as a heartbeat; stop once closed and drained."""
        cursor = after
        while True:
            pending = self.since(cursor)
            for event in pending:
                cursor = event.seq
                yield event
            if self.closed and not self.since(cursor):
                return
            async with self._changed:
                if self.since(cursor) or self.closed:
                    continue
                try:
                    await asyncio.wait_for(self._changed.wait(), timeout=heartbeat_s)
                except asyncio.TimeoutError:
                    yield None


async def stream(log: EventLog, after: int = 0, *, heartbeat_s: float = HEARTBEAT_S) -> AsyncIterator[str]:
    """Wire frames for ``StreamingResponse(media_type="text/event-stream")``."""
    yield "retry: 3000\n\n"
    async for event in log.follow(after, heartbeat_s=heartbeat_s):
        yield ": heartbeat\n\n" if event is None else frame(event)


def resume_point(after: int | None, last_event_id: str | None) -> int:
    if after is not None:
        return max(0, after)
    try:
        return max(0, int(last_event_id or 0))
    except ValueError:
        return 0
