"""Synthetic upstream responses exercising shared metadata reads and write boundaries."""

from __future__ import annotations

import asyncio
import secrets
from collections import Counter

import httpx
import pytest

from ojw_knora_adapter import client as client_module
from ojw_knora_adapter.client import Ojw

DOCUMENTS = "/v1/kbs/kb1/documents"
FOLDERS = "/v1/kbs/kb1/folders"


def response(data):
    return httpx.Response(200, json={"data": data})


@pytest.mark.asyncio
async def test_parallel_metadata_reads_share_one_request_and_do_not_share_mutable_values(monkeypatch):
    counts = Counter()
    clock = [10.0]
    monkeypatch.setattr(client_module, "monotonic", lambda: clock[0])

    async def upstream(request):
        counts[request.url.path] += 1
        await asyncio.sleep(0)
        return response([{"id": "synthetic_document"}])

    async with httpx.AsyncClient(base_url="https://example.com", transport=httpx.MockTransport(upstream)) as http:
        ojw = Ojw(http, None)
        results = await asyncio.gather(*(ojw.data("GET", DOCUMENTS) for _ in range(4)))
        assert counts[DOCUMENTS] == 1
        results[0][0]["id"] = "changed_by_caller"
        assert (await ojw.data("GET", DOCUMENTS))[0]["id"] == "synthetic_document"
        assert results[1][0]["id"] == "synthetic_document"
        clock[0] += 2.01
        await ojw.data("GET", DOCUMENTS)
        assert counts[DOCUMENTS] == 2
        for _ in range(2):
            await ojw.data("GET", "/v1/documents/synthetic_document")
        assert counts["/v1/documents/synthetic_document"] == 2
        await ojw.aclose()


@pytest.mark.asyncio
async def test_failed_metadata_read_is_retried():
    attempts = 0

    async def upstream(request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": {"code": "UNAVAILABLE"}})
        return response([])

    async with httpx.AsyncClient(base_url="https://example.com", transport=httpx.MockTransport(upstream)) as http:
        ojw = Ojw(http, None)
        with pytest.raises(client_module.ProviderError):
            await ojw.data("GET", DOCUMENTS)
        assert await ojw.data("GET", DOCUMENTS) == []
        assert attempts == 2
        await ojw.aclose()


@pytest.mark.asyncio
async def test_concurrent_knowledge_base_checks_share_only_the_inflight_request():
    entered, release = asyncio.Event(), asyncio.Event()
    attempts = 0

    async def upstream(request):
        nonlocal attempts
        attempts += 1
        entered.set()
        await release.wait()
        if attempts > 1:
            return httpx.Response(404, json={"error": {"code": "RESOURCE_NOT_FOUND"}})
        return response({"id": "kb1", "permissions": {"list_metadata": True}})

    async with httpx.AsyncClient(base_url="https://example.com", transport=httpx.MockTransport(upstream)) as http:
        ojw = Ojw(http, None)
        tasks = [asyncio.create_task(ojw.data("GET", "/v1/kbs/kb1")) for _ in range(3)]
        await asyncio.wait_for(entered.wait(), timeout=5)
        release.set()
        results = await asyncio.gather(*tasks)
        assert attempts == 1
        results[0]["permissions"]["list_metadata"] = False
        assert results[1]["permissions"]["list_metadata"] is True
        with pytest.raises(client_module.ProviderError):
            await ojw.data("GET", "/v1/kbs/kb1")
        assert attempts == 2
        await ojw.aclose()


@pytest.mark.asyncio
async def test_a_cancelled_waiter_does_not_cancel_shared_metadata_read():
    entered, release = asyncio.Event(), asyncio.Event()
    attempts = 0

    async def upstream(request):
        nonlocal attempts
        attempts += 1
        entered.set()
        await release.wait()
        return response([{"id": "synthetic_document"}])

    async with httpx.AsyncClient(base_url="https://example.com", transport=httpx.MockTransport(upstream)) as http:
        ojw = Ojw(http, None)
        first = asyncio.create_task(ojw.data("GET", DOCUMENTS))
        await asyncio.wait_for(entered.wait(), timeout=5)
        second = asyncio.create_task(ojw.data("GET", DOCUMENTS))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert await second == [{"id": "synthetic_document"}]
        assert attempts == 1
        await ojw.aclose()


@pytest.mark.asyncio
async def test_write_invalidates_completed_and_inflight_metadata_reads():
    entered, release = asyncio.Event(), asyncio.Event()
    attempts, revision = 0, 1

    async def upstream(request):
        nonlocal attempts, revision
        if request.method != "GET":
            revision = 2
            return response({})
        attempts += 1
        captured = revision
        if attempts == 1:
            entered.set()
            await release.wait()
        return response([{"revision": captured}])

    async with httpx.AsyncClient(base_url="https://example.com", transport=httpx.MockTransport(upstream)) as http:
        ojw = Ojw(http, None)
        old = asyncio.create_task(ojw.data("GET", DOCUMENTS))
        await asyncio.wait_for(entered.wait(), timeout=5)
        await ojw.data("POST", "/v1/kbs/kb1/documents", json={})
        assert await ojw.data("GET", DOCUMENTS) == [{"revision": 2}]
        release.set()
        assert await old == [{"revision": 1}]
        assert await ojw.data("GET", DOCUMENTS) == [{"revision": 2}]
        assert attempts == 2
        await ojw.data("DELETE", "/v1/documents/synthetic_document")
        await ojw.data("GET", DOCUMENTS)
        assert attempts == 3
        await ojw.aclose()


@pytest.mark.asyncio
async def test_search_keeps_metadata_but_permission_refusal_discards_it():
    counts = Counter()

    async def upstream(request):
        counts[request.url.path] += 1
        if request.url.path == "/v1/kbs/kb1":
            return httpx.Response(404, json={"error": {"code": "RESOURCE_NOT_FOUND"}})
        return response([])

    async with httpx.AsyncClient(base_url="https://example.com", transport=httpx.MockTransport(upstream)) as http:
        ojw = Ojw(http, None)
        await ojw.data("GET", FOLDERS)
        await ojw.data("POST", "/v1/search", json={})
        await ojw.data("GET", FOLDERS)
        assert counts[FOLDERS] == 1
        with pytest.raises(client_module.ProviderError):
            await ojw.data("GET", "/v1/kbs/kb1")
        await ojw.data("GET", FOLDERS)
        assert counts[FOLDERS] == 2
        await ojw.aclose()


@pytest.mark.asyncio
async def test_rotated_service_identity_does_not_get_an_earlier_snapshot(tmp_path):
    path = tmp_path / "synthetic-identity"
    path.write_text(secrets.token_hex(12), encoding="utf-8")
    calls = []

    async def upstream(request):
        calls.append(request.url.path)
        return response([{"id": len(calls)}])

    async with httpx.AsyncClient(base_url="https://example.com", transport=httpx.MockTransport(upstream)) as http:
        ojw = Ojw(http, client_module.TokenFile(str(path)))
        assert await ojw.data("GET", DOCUMENTS) == [{"id": 1}]
        path.write_text(secrets.token_hex(16), encoding="utf-8")
        assert await ojw.data("GET", DOCUMENTS) == [{"id": 2}]
        await ojw.aclose()
