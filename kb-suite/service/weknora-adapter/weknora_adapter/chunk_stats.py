"""Chunk totals of WeKnora document knowledge bases, refreshed in the background.

WeKnora fills a knowledge base's ``chunk_count`` for FAQ bases only
(knowledgebase.go, FillKnowledgeBaseCounts). For document bases the total is the
sum of every document's chunk list, one request per document, so knowledge-base
views never compute it synchronously on listings: listings read only the cached
total and single-KB views schedule bounded background refreshes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable

from kb_provider_kit import ProviderError

log = logging.getLogger(__name__)

# parse statuses without chunks yet, and those whose chunk count can still change
NO_CHUNKS_YET = frozenset({"pending", "draft"})
STILL_CHUNKING = NO_CHUNKS_YET | {"processing"}

# raw kb id -> the knowledge base's documents (WeKnora knowledge objects)
ListDocs = Callable[[str], Awaitable[list[dict]]]
# raw doc id -> the total of the document's chunk list
CountChunks = Callable[[str], Awaitable[int]]


@dataclass
class _Total:
    # (knowledge_count, processing_count) the total was computed for
    signature: tuple[int, int]
    at: float
    value: int | None


class ChunkStats:
    def __init__(
        self,
        list_docs: ListDocs,
        count_chunks: CountChunks,
        *,
        ttl_s: float,
        concurrency: int = 8,
        max_kbs: int = 3,
        cooldown_s: float = 30.0,
        max_docs: int = 500,
        budget_s: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._list_docs = list_docs
        self._count_chunks = count_chunks
        self._ttl_s = max(0.0, ttl_s)
        self._concurrency = max(1, concurrency)
        self._max_kbs = max(1, max_kbs)
        self._cooldown_s = max(0.0, cooldown_s)
        self._max_docs = max(1, max_docs)
        self._budget_s = max(0.0, budget_s)
        self._clock = clock
        self._gate = asyncio.Semaphore(self._concurrency)
        self._kb_gate = asyncio.Semaphore(self._max_kbs)
        self._totals: dict[str, _Total] = {}
        # kb id -> {doc id -> ((updated_at, parse_status), chunks)} for documents whose count is settled
        self._settled: dict[str, dict[str, tuple[tuple[str, str], int]]] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def cached(self, kb: dict) -> int | None:
        """Read-only lookup of the last chunk total; never schedules any background task."""

        if kb.get("chunk_count"):
            return int(kb["chunk_count"])
        if not kb.get("knowledge_count"):
            return 0
        known = self._totals.get(str(kb["id"]))
        return known.value if known else None

    def peek(self, kb: dict, *, docs: list[dict] | None = None) -> int | None:
        """The last chunk total of ``kb`` (a WeKnora knowledge base); None until one is computed.

        Never waits: schedules at most one bounded background refresh per knowledge base when
        missing, past TTL, or changed outside the write cooldown window.
        """

        if kb.get("chunk_count"):
            return int(kb["chunk_count"])
        kb_id = str(kb["id"])
        if not kb.get("knowledge_count"):
            self._totals.pop(kb_id, None)
            self._settled.pop(kb_id, None)
            return 0
        signature = (int(kb.get("knowledge_count") or 0), int(kb.get("processing_count") or 0))
        known = self._totals.get(kb_id)
        if known is None:
            stale = True
        else:
            elapsed = self._clock() - known.at
            stale = elapsed >= self._ttl_s or (known.signature != signature and elapsed >= self._cooldown_s)
        if stale and kb_id not in self._tasks and len(self._tasks) < self._max_kbs * 4:
            snapshot = list(docs) if docs is not None else None
            task = asyncio.create_task(self._refresh(kb_id, signature, docs=snapshot))
            self._tasks[kb_id] = task
            task.add_done_callback(lambda _: self._tasks.pop(kb_id, None))
        return known.value if known else None

    def doc_count(self, doc: dict) -> int | None:
        """Return the chunk count from the last refresh.

        Return None if the document was not counted or has changed since.
        """

        kb_id = str(doc.get("knowledge_base_id") or "")
        cached = self._settled.get(kb_id, {}).get(str(doc.get("id")))
        version = (str(doc.get("updated_at") or ""), str(doc.get("parse_status") or ""))
        return cached[1] if cached and cached[0] == version else None

    def forget(self, kb_id: str) -> None:
        """Drop cached totals and settled document counts for a deleted knowledge base."""

        key = str(kb_id)
        self._totals.pop(key, None)
        self._settled.pop(key, None)
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()

    async def settle(self, kb_ids: Iterable[str], timeout_s: float) -> None:
        """Wait at most ``timeout_s`` for the running refreshes of ``kb_ids``; they go on afterwards."""

        running = {self._tasks[k] for k in kb_ids if k in self._tasks}
        if running and timeout_s > 0:
            await asyncio.wait(running, timeout=timeout_s)

    async def aclose(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _refresh(self, kb_id: str, signature: tuple[int, int], *, docs: list[dict] | None = None) -> None:
        known = self._totals.get(kb_id)
        try:
            async with self._kb_gate:
                value: int | None = await self._compute(kb_id, docs=docs, fallback=known.value if known else None)
        except Exception:  # noqa: BLE001 - a failed refresh keeps the last total until the next TTL
            log.warning("chunk total of knowledge base %s not refreshed", kb_id, exc_info=True)
            value = known.value if known else None
        self._totals[kb_id] = _Total(signature, self._clock(), value)

    async def _compute(
        self, kb_id: str, *, docs: list[dict] | None = None, fallback: int | None = None
    ) -> int | None:
        known = self._settled.get(kb_id, {})
        settled: dict[str, tuple[tuple[str, str], int]] = {}
        items = docs if docs is not None else await self._list_docs(kb_id)
        if len(items) > self._max_docs:
            log.info("chunk total of knowledge base %s skipped: %d docs exceed limit %d",
                     kb_id, len(items), self._max_docs)
            return fallback

        total = 0
        pending: list[tuple[str, str, tuple[str, str]]] = []
        for doc in items:
            status = str(doc.get("parse_status") or "")
            if status in NO_CHUNKS_YET:
                continue
            doc_id = str(doc["id"])
            version = (str(doc.get("updated_at") or ""), status)
            cached = known.get(doc_id)
            if cached and cached[0] == version:
                settled[doc_id] = cached
                total += cached[1]
            else:
                pending.append((doc_id, status, version))

        if not pending:
            self._settled[kb_id] = settled
            return total

        started = self._clock()
        queue: asyncio.Queue[tuple[str, str, tuple[str, str]]] = asyncio.Queue()
        for entry in pending:
            queue.put_nowait(entry)

        budget_exceeded = False
        extra = 0

        async def worker() -> None:
            nonlocal budget_exceeded, extra
            while not budget_exceeded:
                if self._budget_s > 0 and self._clock() - started >= self._budget_s:
                    budget_exceeded = True
                    return
                try:
                    doc_id, status, version = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    async with self._gate:
                        count = await self._count_chunks(doc_id)
                except ProviderError:
                    # deleted in the meantime, or WeKnora busy: counted on the next refresh
                    continue
                extra += count
                if status not in STILL_CHUNKING:
                    settled[doc_id] = (version, count)

        worker_count = min(self._concurrency, len(pending))
        await asyncio.gather(*(worker() for _ in range(worker_count)))
        if budget_exceeded:
            log.info("chunk total of knowledge base %s stopped after %.1fs budget", kb_id, self._budget_s)
            if settled:
                self._settled[kb_id] = {**known, **settled}
            return fallback
        self._settled[kb_id] = settled
        return total + extra
