"""weknora_adapter.chunk_stats: chunk totals refreshed in the background (synthetic documents)."""

from __future__ import annotations

import asyncio

import pytest

from kb_provider_kit import ProviderError
from weknora_adapter.chunk_stats import ChunkStats

TTL = 10.0


class Backend:
    """Documents and chunk-list totals of one knowledge base, with a call log."""

    def __init__(self) -> None:
        self.docs = [
            {"id": "d1", "parse_status": "completed", "updated_at": "t1"},
            {"id": "d2", "parse_status": "processing", "updated_at": "t1"},
            {"id": "d3", "parse_status": "pending", "updated_at": "t1"},
        ]
        self.totals = {"d1": 5, "d2": 2, "d3": 7}
        self.listed = 0
        self.asked: list[str] = []
        self.fail_listing = False
        self.release = asyncio.Event()
        self.release.set()

    async def list_docs(self, kb_id: str) -> list[dict]:
        self.listed += 1
        await self.release.wait()
        if self.fail_listing:
            raise ProviderError(502, "backend_unavailable", "WeKnora 不可用")
        return [dict(d) for d in self.docs]

    async def count(self, doc_id: str) -> int:
        self.asked.append(doc_id)
        if doc_id not in self.totals:
            raise ProviderError(404, "not_found", "文档不存在")
        return self.totals[doc_id]


@pytest.fixture
def backend():
    return Backend()


@pytest.fixture
def clock():
    return [0.0]


@pytest.fixture
def stats(backend, clock):
    return ChunkStats(backend.list_docs, backend.count, ttl_s=TTL, cooldown_s=0.0, clock=lambda: clock[0])


KB = {"id": "kb1", "knowledge_count": 3, "processing_count": 2, "chunk_count": 0}


async def _settled(stats: ChunkStats, kb: dict | None = None, *, docs: list[dict] | None = None) -> int | None:
    kb = kb or KB
    stats.peek(kb, docs=docs)
    await stats.settle([kb["id"]], 5)
    return stats.peek(kb)


async def test_the_first_view_does_not_wait_and_one_refresh_runs(stats, backend):
    backend.release.clear()
    assert stats.peek(KB) is None and stats.peek(KB) is None
    await asyncio.sleep(0)
    assert backend.listed == 1
    backend.release.set()
    await stats.settle(["kb1"], 5)
    # a pending document has no chunks to ask about
    assert stats.peek(KB) == 5 + 2 and sorted(backend.asked) == ["d1", "d2"]


async def test_settle_returns_after_its_timeout(stats, backend):
    backend.release.clear()
    stats.peek(KB)
    await stats.settle(["kb1"], 0.01)
    assert stats.peek(KB) is None
    backend.release.set()
    await stats.settle(["kb1"], 5)
    assert stats.peek(KB) == 7


async def test_totals_are_kept_for_the_ttl_and_only_unsettled_documents_are_asked_again(stats, backend, clock):
    assert await _settled(stats) == 7
    clock[0] = TTL - 1
    assert await _settled(stats) == 7 and backend.listed == 1
    clock[0] = TTL + 1
    backend.totals["d2"] = 3
    assert await _settled(stats) == 5 + 3 and backend.listed == 2
    # the completed document was counted once, the processing one on every refresh
    assert backend.asked.count("d1") == 1 and backend.asked.count("d2") == 2
    # a reparsed document (new updated_at) is counted again
    backend.docs[0]["updated_at"] = "t2"
    backend.totals["d1"] = 6
    clock[0] = 2 * TTL + 2
    assert await _settled(stats) == 6 + 3 and backend.asked.count("d1") == 2


async def test_a_change_in_document_counts_refreshes_before_the_ttl(stats, backend):
    assert await _settled(stats) == 7
    backend.docs[1]["parse_status"] = "completed"
    assert await _settled(stats, {**KB, "processing_count": 1}) == 7 and backend.listed == 2


async def test_a_failed_refresh_keeps_the_last_total(stats, backend, clock):
    assert await _settled(stats) == 7
    backend.fail_listing = True
    clock[0] = TTL + 1
    assert await _settled(stats) == 7
    # and is not retried before the next TTL
    assert await _settled(stats) == 7 and backend.listed == 2


async def test_a_document_gone_in_the_meantime_counts_nothing(stats, backend):
    backend.docs.append({"id": "gone", "parse_status": "completed", "updated_at": "t1"})
    assert await _settled(stats) == 7


async def test_faq_and_empty_knowledge_bases_need_no_refresh(stats, backend):
    assert stats.peek({**KB, "chunk_count": 12}) == 12
    assert stats.peek({**KB, "knowledge_count": 0}) == 0
    await asyncio.sleep(0)
    assert backend.listed == 0


async def test_closing_cancels_running_refreshes(stats, backend):
    backend.release.clear()
    stats.peek(KB)
    await asyncio.sleep(0)
    await stats.aclose()
    backend.release.set()
    await asyncio.sleep(0)
    assert backend.listed == 1 and backend.asked == []


async def test_cached_is_read_only_and_never_schedules_background_work(stats, backend):
    assert stats.cached(KB) is None
    assert stats.cached({**KB, "chunk_count": 9}) == 9
    assert stats.cached({**KB, "knowledge_count": 0}) == 0
    await asyncio.sleep(0)
    assert backend.listed == 0 and backend.asked == []
    assert await _settled(stats) == 7
    assert stats.cached(KB) == 7
    stats.forget("kb1")
    assert stats.cached(KB) is None


async def test_cooldown_debounces_changes_during_writes(backend, clock):
    stats = ChunkStats(backend.list_docs, backend.count, ttl_s=180.0, cooldown_s=30.0, clock=lambda: clock[0])
    assert await _settled(stats) == 7 and backend.listed == 1
    # document counts change inside the cooldown window: keep cached value without re-scanning
    clock[0] = 10.0
    backend.totals["d2"] = 9
    assert await _settled(stats, {**KB, "knowledge_count": 4}) == 7 and backend.listed == 1
    # once past cooldown_s, the signature change triggers a refresh
    clock[0] = 31.0
    assert await _settled(stats, {**KB, "knowledge_count": 4}) == 5 + 9 and backend.listed == 2


async def test_peek_reuses_caller_docs_without_calling_list_docs(stats, backend):
    docs = [dict(d) for d in backend.docs]
    assert await _settled(stats, docs=docs) == 7
    assert backend.listed == 0
    assert sorted(backend.asked) == ["d1", "d2"]


async def test_max_kbs_bounds_concurrent_refreshes():
    active = 0
    peak = 0
    gate = asyncio.Event()
    started = asyncio.Event()
    entered = 0

    async def list_docs(kb_id: str) -> list[dict]:
        nonlocal active, peak, entered
        active += 1
        peak = max(peak, active)
        entered += 1
        if entered >= 2:
            started.set()
        await gate.wait()
        active -= 1
        return [{"id": f"{kb_id}_d1", "parse_status": "completed", "updated_at": "t1"}]

    async def count(_doc_id: str) -> int:
        return 3

    stats = ChunkStats(list_docs, count, ttl_s=60.0, max_kbs=2)
    kbs = [{"id": f"kb{i}", "knowledge_count": 1, "processing_count": 0, "chunk_count": 0} for i in range(6)]
    for kb in kbs:
        stats.peek(kb)
    await asyncio.wait_for(started.wait(), timeout=2.0)
    await asyncio.sleep(0.02)
    assert peak == 2
    gate.set()
    await stats.settle([kb["id"] for kb in kbs], 5.0)
    assert peak == 2
    assert all(stats.cached(kb) == 3 for kb in kbs)


async def test_max_docs_skips_oversized_knowledge_base(backend, clock):
    stats = ChunkStats(backend.list_docs, backend.count, ttl_s=60.0, max_docs=2, clock=lambda: clock[0])
    # backend.docs has 3 docs > max_docs=2, so _count_chunks is skipped
    assert await _settled(stats) is None
    assert backend.asked == []


async def test_budget_stops_scanning_and_keeps_previous_total(clock):
    asked: list[str] = []

    async def list_docs(_kb_id: str) -> list[dict]:
        return [{"id": f"d{i}", "parse_status": "completed", "updated_at": "t1"} for i in range(10)]

    async def count(doc_id: str) -> int:
        asked.append(doc_id)
        # advance synthetic clock beyond budget after 2 docs
        clock[0] += 10.0
        return 4

    stats = ChunkStats(list_docs, count, ttl_s=60.0, concurrency=1, budget_s=15.0, clock=lambda: clock[0])
    kb = {"id": "kb1", "knowledge_count": 10, "processing_count": 0, "chunk_count": 0}
    assert await _settled(stats, kb) is None
    assert len(asked) == 2
