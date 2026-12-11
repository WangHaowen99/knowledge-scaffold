# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""Synthetic mixed workloads must keep ingestion and enrichment progressing."""

import asyncio

import pytest

from kb_service import jobs


@pytest.mark.asyncio
async def test_upload_can_start_while_enrichment_is_still_busy(monkeypatch):
    waiting = [jobs.KIND_WIKI_INGEST, jobs.KIND_QUESTIONS]
    enrichment_started = asyncio.Event()
    parsed = asyncio.Event()

    async def enrich(job):
        enrichment_started.set()
        await asyncio.Event().wait()

    async def ingest(job):
        parsed.set()

    worker = jobs.Worker(
        {jobs.KIND_WIKI_INGEST: enrich, jobs.KIND_QUESTIONS: enrich, jobs.KIND_INGEST: ingest},
        concurrency=2,
    )

    async def claim(kinds):
        for kind in waiting:
            if kind in kinds:
                waiting.remove(kind)
                return jobs.Job(1, kind, None, {}, 1, 1)
        return None

    async def run_job(job):
        await worker.handlers[job.kind](job)

    monkeypatch.setattr(worker, "_claim", claim)
    monkeypatch.setattr(worker, "_run_one", run_job)
    monkeypatch.setattr(worker, "_listen", worker._stop.wait)
    monkeypatch.setattr(worker, "_reap", worker._stop.wait)

    task = asyncio.create_task(worker.run())
    try:
        await asyncio.wait_for(enrichment_started.wait(), 2)
        waiting.append(jobs.KIND_INGEST)
        worker._wake.set()
        await asyncio.wait_for(parsed.wait(), 2)
    finally:
        worker.stop()
        await task


@pytest.mark.asyncio
async def test_single_slot_still_handles_enrichment(monkeypatch):
    worker = jobs.Worker({jobs.KIND_INGEST: None, jobs.KIND_QUESTIONS: None}, concurrency=1)
    claimed_kinds = []

    async def capture(kinds):
        claimed_kinds.extend(kinds)
        worker.stop()

    monkeypatch.setattr(worker, "_loop", capture)
    monkeypatch.setattr(worker, "_listen", worker._stop.wait)
    monkeypatch.setattr(worker, "_reap", worker._stop.wait)
    await worker.run()
    assert set(claimed_kinds) == set(worker.handlers)
