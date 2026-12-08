"""Registry events (contract ontology-package/v1 §10): one resumable log for all packages.

Types: ``package.updated``, ``version.created``, ``building.progress``, ``mapping.updated``,
``evaluation.updated``, plus ``request.created`` (a request to modeling, consumed by the runs part).
Every event's data carries ``package_id``; subscribers filter by package and by what they may see. Events
stay replayable for ``buffer_s`` seconds (30 minutes by default).
"""

from __future__ import annotations

import time
from typing import Any, AsyncIterator, Awaitable, Callable

from onto_kit.sse import HEARTBEAT_S, Event, EventLog, frame

PACKAGE_UPDATED = "package.updated"
VERSION_CREATED = "version.created"
BUILDING_PROGRESS = "building.progress"
MAPPING_UPDATED = "mapping.updated"
EVALUATION_UPDATED = "evaluation.updated"
REQUEST_CREATED = "request.created"


class EventHub:
    def __init__(self, buffer_s: float = 1800.0, clock: Callable[[], float] = time.time) -> None:
        self.log = EventLog()
        self.buffer_s = buffer_s
        self._clock = clock

    async def publish(self, type_: str, package_id: str, data: dict[str, Any] | None = None) -> Event:
        event = await self.log.append(type_, {"package_id": package_id, **(data or {})})
        self._prune()
        return event

    def _prune(self) -> None:
        cutoff = self._clock() - self.buffer_s
        events = self.log.events
        stale = 0
        while stale < len(events) - 1 and events[stale].at < cutoff:
            stale += 1
        if stale:
            del events[:stale]

    async def stream(self, after: int, accept: Callable[[Event], Awaitable[bool]], *,
                     heartbeat_s: float = HEARTBEAT_S) -> AsyncIterator[str]:
        """SSE frames of the accepted events after ``after`` (their ids are the global sequence numbers)."""
        yield "retry: 3000\n\n"
        async for event in self.log.follow(after, heartbeat_s=heartbeat_s):
            if event is None:
                yield ": heartbeat\n\n"
            elif await accept(event):
                yield frame(event)
