"""Synthetic loading regressions: fast known-base reads without weakening ACLs."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from conftest import auth

from kb_gateway import ops, registry as registry_module
from kb_gateway.config import parse_backends
from kb_gateway.registry import Registry


def _lists(providers):
    return [call for provider in providers.values() for call in provider.calls
            if call[:2] == ("GET", "/v1/kbs")]


def test_successful_mutation_refreshes_metadata(client, providers):
    client.get("/v1/kbs", headers=auth())
    providers["kbs"].kbs["kb1"]["name"] = "synthetic updated name"
    assert client.patch("/v1/kbs/kb1", headers=auth(), json={"name": "synthetic updated name"}).status_code == 200
    listed = client.get("/v1/kbs", headers=auth()).json()["items"]
    assert next(kb for kb in listed if kb["id"] == "kb1")["name"] == "synthetic updated name"
    assert len(_lists(providers)) == 3


@pytest.mark.parametrize("value", ["false", "true", None])
def test_document_summary_option_is_forwarded_only_when_requested(client, providers, value):
    params = {} if value is None else {"include_summary": value}
    response = client.get("/v1/kbs/kb1/documents", headers=auth(), params=params)
    assert response.status_code == 200
    calls = [call for call in providers["kbs"].calls if call[:2] == ("GET", "/v1/kbs/kb1/documents")]
    assert calls
    assert calls[-1][2]["params"].get("include_summary") == value


def _registry(handle):
    configs = parse_backends({"backends": [{"id": "synthetic", "default": True,
                                            "base_url": "https://example.com"}]})
    registry = Registry.from_configs(configs, transport=httpx.MockTransport(handle))
    registry.backends[0].healthy = True
    return registry


@pytest.mark.asyncio
async def test_concurrent_reads_share_one_snapshot_without_sharing_mutations():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        calls.append(request.url.path)
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb", "name": "synthetic"}]})

    registry = _registry(handle)
    try:
        tasks = [asyncio.create_task(ops.list_kbs(registry)) for _ in range(4)]
        await asyncio.wait_for(entered.wait(), timeout=5)
        release.set()
        results = await asyncio.gather(*tasks)
        assert len(calls) == 1
        results[0][0][0]["access"] = {"role": "owner"}
        assert all("access" not in result[0][0] for result in results[1:])
        assert "access" not in (await ops.list_kbs(registry))[0][0]
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_inflight_invalidation_does_not_store_old_snapshot():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        calls.append(request.url.path)
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        task = asyncio.create_task(ops.list_kbs(registry))
        await asyncio.wait_for(entered.wait(), timeout=5)
        registry.backends[0].forget_kb_list()
        release.set()
        await task
        await ops.list_kbs(registry)
        assert len(calls) == 2
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_cancelled_reader_does_not_poison_subsequent_reads():
    entered, release = asyncio.Event(), asyncio.Event()

    async def handle(_):
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        task = asyncio.create_task(ops.list_kbs(registry))
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        assert (await ops.list_kbs(registry))[0][0]["id"] == "synthetic_kb"
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_health_transition_invalidates_cached_metadata():
    async def handle(_):
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        assert (await ops.list_kbs(registry))[0]
        registry.backends[0].healthy = False
        registry.backends[0].last_error = "synthetic outage"
        items, unavailable = await ops.list_kbs(registry)
        assert not items and unavailable[0]["id"] == "synthetic"
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_failed_list_is_not_cached():
    attempts = []

    async def handle(request):
        attempts.append(request.url.path)
        if len(attempts) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        assert (await ops.list_kbs(registry))[1]
        assert (await ops.list_kbs(registry))[0][0]["id"] == "synthetic_kb"
        assert len(attempts) == 2
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_metadata_expiry_fetches_updates_without_a_write(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(registry_module, "monotonic", lambda: clock[0])
    calls = []

    async def handle(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb", "count": len(calls)}]})

    registry = _registry(handle)
    try:
        counts = []
        for stamp in (10.0, 14.9, 15.1):
            clock[0] = stamp
            counts.append((await ops.list_kbs(registry))[0][0]["count"])
        assert counts == [1, 1, 2]
    finally:
        await registry.close()
