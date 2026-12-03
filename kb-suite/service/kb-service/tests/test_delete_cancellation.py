"""Synthetic bulk deletion and cancellation: queued work stops and running calls are interrupted."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy

import asyncpg
import pytest

from kb_service import documents, jobs


def test_bulk_delete_uses_one_update_and_one_cleanup_insert(fake_pool):
    seen = []
    def handler(kind, sql, args):
        seen.append((kind, sql, args))
        if sql.startswith("UPDATE documents"):
            return [{"id": "synthetic_a"}, {"id": "synthetic_b"}]
        return None
    fake_pool(handler)
    found = asyncio.run(documents.delete_many("synthetic_tenant", ["synthetic_a", "synthetic_b"]))
    assert found == ["synthetic_a", "synthetic_b"]
    assert sum(sql.startswith("UPDATE documents") for _, sql, _ in seen) == 1
    assert sum(sql.startswith("INSERT INTO jobs") for _, sql, _ in seen) == 1
    cancelled = next(sql for _, sql, _ in seen if sql.startswith("UPDATE jobs"))
    assert "'queued', 'running'" in cancelled and "'delete', 'wiki_retract'" in cancelled


def test_cancelled_running_job_stops_its_handler_without_retry(fake_pool, monkeypatch):
    monkeypatch.setattr(jobs, "CANCEL_POLL_S", 0.001)
    seen, stopped = [], []
    def query(kind, sql, args):
        seen.append(sql)
        return "done" if sql.startswith("SELECT status") else None
    fake_pool(query)
    async def running(job):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(job.id)
    job = jobs.Job(1, jobs.KIND_INGEST, "synthetic_a", {}, 1, 3)
    asyncio.run(jobs.Worker({jobs.KIND_INGEST: running})._run_one(job))
    assert stopped == [1]
    assert not any("status = 'queued'" in sql for sql in seen)


def test_cancelled_job_cannot_be_requeued_after_late_model_error(fake_pool):
    seen = []
    fake_pool(lambda kind, sql, args: seen.append(sql))
    job = jobs.Job(1, jobs.KIND_INGEST, "synthetic_a", {}, 1, 3)
    asyncio.run(jobs.Worker({})._finish(job, error="synthetic temporary failure", retry=True))
    assert "AND status = 'running'" in seen[0]


def test_deleting_whole_kb_skips_wiki_rewrite_and_profile_jobs(fake_pool, monkeypatch):
    from kb_service import pipeline, storage
    def query(kind, sql, args):
        if sql.startswith("SELECT d.tenant_id"):
            return {"tenant_id": "synthetic_tenant", "kb_id": "synthetic_kb", "title": "synthetic document",
                    "kb_config": {"profile": {"enabled": True}}, "kb_deleted": True}
        if sql.startswith("SELECT EXISTS"):
            return True
        return None
    fake_pool(query)
    async def enqueue_must_not_run(*args, **kwargs):
        raise AssertionError("deleted knowledge bases must not cause model work")
    monkeypatch.setattr(jobs, "enqueue", enqueue_must_not_run)
    monkeypatch.setattr(jobs, "enqueue_kb_once", enqueue_must_not_run)
    monkeypatch.setattr(storage, "delete_prefix", lambda prefix: None)
    asyncio.run(pipeline.handle_delete(jobs.Job(1, jobs.KIND_DELETE, "synthetic_a", {}, 1, 3)))


def test_kb_is_fenced_before_document_cleanup_can_start(api_client, fake_pool, monkeypatch):
    seen = []
    def query(kind, sql, args):
        if sql.startswith("SELECT id FROM documents"):
            return [{"id": "synthetic_a"}]
        if sql.startswith("UPDATE knowledge_bases"):
            seen.append("kb-fenced")
        return None
    pool = fake_pool(query)
    async def remove(tenant, ids, *, connection):
        assert connection is pool and pool.depth == 1
        assert seen == ["kb-fenced"]
        seen.append("cleanup-queued")
    monkeypatch.setattr(documents, "delete_many", remove)
    assert api_client.delete("/v1/kbs/kb_demo").status_code == 204
    assert seen == ["kb-fenced", "cleanup-queued"]


def test_failed_kb_cleanup_rolls_back_fence_and_remains_retryable(monkeypatch):
    from conftest import FakeCaller, FakePool
    from kb_service import db
    from kb_service.api.management import delete_kb

    state = {"kb_deleted": False, "document_deleted": False, "jobs_cancelled": False,
             "cleanup_jobs": 0, "wiki_deleted": False}
    fail = True

    def query(kind, sql, args):
        assert pool.depth == 1, "all deletion writes must share one transaction"
        if sql.startswith("SELECT id FROM documents"):
            return [{"id": "synthetic_a"}]
        if sql.startswith("UPDATE knowledge_bases"):
            state["kb_deleted"] = True
        elif sql.startswith("UPDATE documents"):
            assert state["kb_deleted"], "fence the knowledge base before admitting cleanup"
            state["document_deleted"] = True
            return [{"id": "synthetic_a"}]
        elif sql.startswith("UPDATE jobs"):
            state["jobs_cancelled"] = True
        elif sql.startswith("INSERT INTO jobs"):
            state["cleanup_jobs"] += 1
        elif sql.startswith("UPDATE wiki_pages"):
            if fail:
                raise asyncpg.InternalServerError("synthetic wiki update failure")
            state["wiki_deleted"] = True
        return None

    class TransactionalPool(FakePool):
        @asynccontextmanager
        async def transaction(self):
            before = deepcopy(state)
            try:
                async with super().transaction():
                    yield
            except BaseException:
                state.clear()
                state.update(before)
                raise

    pool = TransactionalPool(query)
    monkeypatch.setattr(db, "pool", lambda: pool)

    async def scenario():
        nonlocal fail
        original = deepcopy(state)
        with pytest.raises(asyncpg.InternalServerError, match="synthetic wiki update failure"):
            await delete_kb("synthetic_kb", FakeCaller())
        assert state == original
        fail = False
        await delete_kb("synthetic_kb", FakeCaller())
        assert state == {"kb_deleted": True, "document_deleted": True, "jobs_cancelled": True,
                         "cleanup_jobs": 1, "wiki_deleted": True}

    asyncio.run(scenario())
