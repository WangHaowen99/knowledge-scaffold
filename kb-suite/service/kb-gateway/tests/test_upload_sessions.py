"""Synthetic uploads exercise directory deletion without real files or credentials."""

from __future__ import annotations

import asyncio

import pytest

from conftest import auth
from kb_gateway.registry import UpstreamError
from kb_gateway.upload_sessions import UploadSessions, finish_ingest


def test_waiting_requests_time_out_without_releasing_an_unconfirmed_ingest(monkeypatch):
    import kb_gateway.upload_sessions as uploads
    monkeypatch.setattr(uploads, "LOCK_WAIT_S", 0.01)

    async def scenario():
        sessions = UploadSessions()
        active = sessions.admit("kb-a", "alpha")
        entered, release = asyncio.Event(), asyncio.Event()

        async def complete():
            async with sessions.ingest(active):
                entered.set()
                await release.wait()

        running = asyncio.create_task(complete())
        await entered.wait()
        try:
            with pytest.raises(UpstreamError) as error:
                async with sessions.delete("kb-a", "alpha"):
                    raise AssertionError("unconfirmed upload must not be overtaken by deletion")
            assert error.value.code == "ingest_in_progress"
            assert sessions._lock("kb-a").locked()
            # Other knowledge bases remain usable while the backend confirms this one.
            async with sessions.ingest(sessions.admit("kb-b", "alpha")):
                pass
        finally:
            release.set()
            await running
        async with sessions.delete("kb-a", "alpha"):
            pass

    asyncio.run(scenario())


def test_deleting_folder_cancels_descendants_and_stale_batch_only():
    async def scenario():
        sessions = UploadSessions()
        for upload_id, kb, folder in [("root", "kb-a", "alpha"), ("child", "kb-a", "alpha/nested"),
                                      ("sibling", "kb-a", "alphabet"), ("other", "kb-b", "alpha")]:
            admission = sessions.admit(kb, folder, "old-batch")
            async with sessions.ingest(admission):
                sessions.register(upload_id, admission)
        async with sessions.delete("kb-a", "/alpha/"):
            with pytest.raises(UpstreamError, match="上传已取消"):
                sessions.admit("kb-a", "alpha/nested", "new-batch")
        for upload_id in ["root", "child", "unknown"]:
            with pytest.raises(UpstreamError) as error:
                sessions.get(upload_id)
            assert error.value.code == "upload_cancelled"
        assert sessions.get("sibling").folder == "alphabet"
        assert sessions.get("other").kb_id == "kb-b"
        with pytest.raises(UpstreamError):
            sessions.admit("kb-a", "alpha/new", "old-batch")
        assert sessions.admit("kb-a", "alpha/new", "new-batch")
        assert sessions.admit("kb-a", "alphabet", "old-batch")
    asyncio.run(scenario())


def test_delete_waits_for_sent_completion_and_refuses_waiting_completion():
    async def scenario():
        sessions = UploadSessions()
        first = sessions.admit("kb-a", "alpha")
        second = sessions.admit("kb-a", "alpha/nested")
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def complete(admission, wait=False):
            async with sessions.ingest(admission):
                if wait:
                    entered.set()
                    await release.wait()
                calls.append("insert")
                sessions.check(admission)
        async def delete():
            async with sessions.delete("kb-a", "alpha"):
                calls.append("delete")
        active = asyncio.create_task(complete(first, True))
        await entered.wait()
        waiting = asyncio.create_task(complete(second))
        deletion = asyncio.create_task(delete())
        await asyncio.sleep(0)
        assert calls == []
        release.set()
        results = await asyncio.gather(active, waiting, deletion, return_exceptions=True)
        assert isinstance(results[0], UpstreamError)
        assert isinstance(results[1], UpstreamError)
        assert results[2] is None
        assert calls == ["insert", "delete"]
    asyncio.run(scenario())


def test_disconnected_request_keeps_barrier_until_upstream_finishes():
    async def scenario():
        sessions = UploadSessions()
        admission = sessions.admit("kb-a", "alpha")
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def upstream():
            entered.set()
            await release.wait()
            calls.append("insert")
        async def complete():
            async with sessions.ingest(admission):
                await finish_ingest(upstream())
        async def delete():
            async with sessions.delete("kb-a", "alpha"):
                calls.append("delete")
        active = asyncio.create_task(complete())
        await entered.wait()
        active.cancel()
        deletion = asyncio.create_task(delete())
        await asyncio.sleep(0)
        assert calls == []
        release.set()
        result = await asyncio.gather(active, deletion, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)
        assert calls == ["insert", "delete"]
    asyncio.run(scenario())


def test_slow_begin_cannot_register_live_session_after_delete_starts():
    async def scenario():
        sessions = UploadSessions()
        admission = sessions.admit("kb-a", "alpha")
        entered, release = asyncio.Event(), asyncio.Event()
        async def begin():
            async with sessions.ingest(admission):
                entered.set()
                await release.wait()
                sessions.register("late-session", admission)
                sessions.check(admission)
        async def delete():
            async with sessions.delete("kb-a", "alpha"):
                pass
        active = asyncio.create_task(begin())
        await entered.wait()
        deletion = asyncio.create_task(delete())
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(active, deletion, return_exceptions=True)
        with pytest.raises(UpstreamError):
            sessions.get("late-session")
    asyncio.run(scenario())


def test_gateway_blocks_stale_upload_requests_before_forwarding(client, providers):
    provider = providers["wk"]
    provider.features.append("folders.delete")
    # Synthetic provider handles a folder deletion while the regular fixture handles uploads.
    original = provider.handle
    def handle(request):
        if request.method == "DELETE" and request.url.path.endswith("/folders"):
            import httpx
            return httpx.Response(204)
        return original(request)
    provider.handle = handle
    asyncio.run(client.app.state.gateway.registry.refresh())
    body = {"kb_id": "wk_kb1", "file_name": "synthetic.md", "file_size": 3,
            "folder_path": "alpha/nested", "upload_batch_id": "old-batch"}
    begin = client.post("/v1/uploads", headers=auth(), json=body)
    assert begin.status_code == 201
    assert "upload_batch_id" not in provider.uploads[-1]["begin"]
    assert client.delete("/v1/kbs/wk_kb1/folders", params={"path": "alpha"}, headers=auth()).status_code == 204
    before = len(provider.calls)
    for method, path, kwargs in [
        ("PUT", "/v1/uploads/wk_up1/parts/0", {"content": b"abc"}),
        ("POST", "/v1/uploads/wk_up1/complete", {}),
        ("POST", "/v1/uploads", {"json": body}),
    ]:
        response = client.request(method, path, headers=auth(), **kwargs)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "upload_cancelled"
    assert len(provider.calls) == before
    assert client.post("/v1/uploads", headers=auth(), json={**body, "upload_batch_id": "new-batch"}).status_code == 201
