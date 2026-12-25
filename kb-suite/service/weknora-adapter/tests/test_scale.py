"""Scale, concurrency, and probe-isolation regression tests for weknora-adapter (synthetic data)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import time
from collections import Counter

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response

from weknora_adapter import app as app_mod
from weknora_adapter import client as client_mod
from weknora_adapter.app import create_app
from weknora_adapter.client import WeKnora

logger = logging.getLogger(__name__)

KB_COUNT = 120
DOCS_PER_KB = 13


@pytest.mark.parametrize(
    ("configured", "expected"),
    [(None, (64, 8, 8)), ((12, 6, 2), (12, 6, 2)), ((0, -1, 0), (1, 1, 1))],
)
async def test_independent_connection_limits(monkeypatch, configured, expected):
    keys = ("WEKNORA_MAX_CONNECTIONS", "WEKNORA_BG_MAX_CONNECTIONS", "WEKNORA_PROBE_MAX_CONNECTIONS")
    for i, key in enumerate(keys):
        if configured is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, str(configured[i]))
    by_client = {}
    make_client = httpx.AsyncClient

    def capture(**kwargs):
        client = make_client(**kwargs)
        by_client[client] = kwargs["limits"]
        return client

    monkeypatch.setattr(httpx, "AsyncClient", capture)
    settings = client_mod.Settings(api_base="http://localhost/api/v1", tenant_keys="")
    wk = WeKnora._channel(settings, "", None)
    try:
        assert len(by_client) == 3
        clients = (wk.client, wk.bg_client, wk.probe_client)
        for client, size, keepalive in zip(clients, expected, (32, 4, 4), strict=True):
            limits = by_client.get(client)
            assert limits is not None
            assert limits.max_connections == size
            assert limits.max_keepalive_connections == min(keepalive, size)
    finally:
        await wk.aclose()


def _noop_signal_handlers() -> None:
    return None


def _ok(data, **extra) -> httpx.Response:
    return httpx.Response(200, json={"success": True, "data": data, **extra})


class SyntheticScaleWeKnora:
    """Synthetic WeKnora upstream with 120 KBs and 1560 docs plus optional per-route latency."""

    def __init__(
        self,
        *,
        kb_count: int = KB_COUNT,
        docs_per_kb: int = DOCS_PER_KB,
        kb_delay_s: float = 0.0,
        docs_delay_s: float = 0.0,
        chunks_delay_s: float = 0.0,
    ) -> None:
        self.kb_delay_s = kb_delay_s
        self.docs_delay_s = docs_delay_s
        self.chunks_delay_s = chunks_delay_s
        self.counts: Counter[str] = Counter()
        self.kbs: dict[str, dict] = {}
        self.docs_by_kb: dict[str, list[dict]] = {}
        for i in range(kb_count):
            kb_id = f"kb_{i:03d}"
            self.kbs[kb_id] = {
                "id": kb_id,
                "name": f"合成知识库 {i:03d}",
                "description": "",
                "type": "document",
                "knowledge_count": docs_per_kb,
                "processing_count": 0,
                "chunk_count": 0,
                "chunking_config": {"chunk_size": 1000, "chunk_overlap": 200},
                "indexing_strategy": {"vector_enabled": True, "wiki_enabled": False},
            }
            docs: list[dict] = []
            for j in range(docs_per_kb):
                docs.append(
                    {
                        "id": f"doc_{i:03d}_{j:02d}",
                        "knowledge_base_id": kb_id,
                        "type": "file",
                        "title": f"文档 {i:03d}-{j:02d}",
                        "file_name": f"doc_{i:03d}_{j:02d}.md",
                        "file_type": "md",
                        "parse_status": "completed",
                        "updated_at": "2026-01-01T00:00:00Z",
                        "created_at": f"2026-01-01T00:{j:02d}:00Z",
                        "description": "",
                    }
                )
            self.docs_by_kb[kb_id] = docs
        self._write_seq = 0

    def _classify(self, method: str, path: str) -> str:
        if path == "/health":
            return "health"
        if path == "/knowledge-bases" and method == "GET":
            return "list_kbs"
        if re.fullmatch(r"/knowledge-bases/[^/]+", path) and method == "GET":
            return "get_kb"
        if re.fullmatch(r"/knowledge-bases/[^/]+/knowledge", path) and method == "GET":
            return "list_docs"
        if re.fullmatch(r"/knowledge-bases/[^/]+/knowledge/manual", path) and method == "POST":
            return "write_doc"
        if path.startswith("/chunks/"):
            return "chunks"
        if path in ("/tenants/kv/retrieval-config", "/models"):
            return "capabilities"
        return f"{method}:{path}"

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        kind = self._classify(request.method, path)
        self.counts[kind] += 1

        if kind == "health":
            return httpx.Response(200, json={"status": "ok"})
        if kind == "capabilities":
            if path == "/models":
                return _ok([{"id": "m1", "type": "Embedding", "status": "active"}])
            return _ok({"embedding_top_k": 0, "vector_threshold": 0, "keyword_threshold": 0})
        if kind == "list_kbs":
            if self.kb_delay_s > 0:
                await asyncio.sleep(self.kb_delay_s)
            return _ok(list(self.kbs.values()))

        match = re.fullmatch(r"/knowledge-bases/([^/]+)", path)
        if match and request.method == "GET":
            if self.kb_delay_s > 0:
                await asyncio.sleep(self.kb_delay_s)
            row = self.kbs.get(match[1])
            return _ok(row) if row else httpx.Response(404, json={"success": False, "error": "not found"})

        match = re.fullmatch(r"/knowledge-bases/([^/]+)/knowledge", path)
        if match and request.method == "GET":
            if self.docs_delay_s > 0:
                await asyncio.sleep(self.docs_delay_s)
            docs = self.docs_by_kb.get(match[1], [])
            page = int(request.url.params.get("page", 1))
            size = int(request.url.params.get("page_size", 1000))
            return _ok(docs[(page - 1) * size : page * size], total=len(docs), page=page, page_size=size)

        match = re.fullmatch(r"/knowledge-bases/([^/]+)/knowledge/manual", path)
        if match and request.method == "POST":
            kb_id = match[1]
            body = json.loads(request.content or b"{}")
            self._write_seq += 1
            doc = {
                "id": f"doc_new_{self._write_seq}",
                "knowledge_base_id": kb_id,
                "type": "manual",
                "title": body.get("title") or "合成文档",
                "file_name": f"doc_new_{self._write_seq}.md",
                "file_type": "md",
                "parse_status": "processing",
                "updated_at": "2026-01-02T00:00:00Z",
                "created_at": "2026-01-02T00:00:00Z",
                "description": "",
            }
            self.docs_by_kb[kb_id].append(doc)
            self.kbs[kb_id]["knowledge_count"] = len(self.docs_by_kb[kb_id])
            return _ok(doc)

        if path.startswith("/chunks/"):
            if self.chunks_delay_s > 0:
                await asyncio.sleep(self.chunks_delay_s)
            return _ok([], total=4, page=1, page_size=1)

        return httpx.Response(404, json={"success": False, "error": path})


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _configure_env(monkeypatch: pytest.MonkeyPatch, tmp_path, **extra: str) -> None:
    monkeypatch.setenv("WEKNORA_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("WEKNORA_ADAPTER_KEY", "scale-test-token")
    monkeypatch.setenv("WEKNORA_EMBEDDING_MODEL_ID", "emb")
    monkeypatch.setenv("WEKNORA_CHAT_MODEL_ID", "chat")
    monkeypatch.setenv("WEKNORA_API_BASE", "https://wk.example.com/api/v1")
    monkeypatch.delenv("WEKNORA_TENANT_KEYS", raising=False)
    for key, value in extra.items():
        monkeypatch.setenv(key, value)
    client_mod.get_settings.cache_clear()


async def test_single_list_is_o1_with_zero_fanout_and_zero_to_thread(monkeypatch, tmp_path):
    _configure_env(monkeypatch, tmp_path)
    upstream = SyntheticScaleWeKnora(kb_count=KB_COUNT, docs_per_kb=DOCS_PER_KB)
    weknora = WeKnora.from_settings(transport=httpx.MockTransport(upstream.handle))
    to_thread_calls = 0
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func, /, *args, **kwargs):
        nonlocal to_thread_calls
        to_thread_calls += 1
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)
    app = create_app(weknora)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="https://adapter.example.com",
            headers={"Authorization": "Bearer scale-test-token"},
        ) as client:
            response = await client.get("/v1/kbs")
            assert response.status_code == 200
            items = response.json()["items"]
            assert len(items) == KB_COUNT
            assert items[0]["stats"]["documents"] == DOCS_PER_KB
            assert "chunks" not in items[0]["stats"]

    assert upstream.counts["list_kbs"] == 1
    assert upstream.counts["get_kb"] == 0
    assert upstream.counts["list_docs"] == 0
    assert upstream.counts["chunks"] == 0
    assert to_thread_calls == 0
    client_mod.get_settings.cache_clear()


async def test_concurrent_polling_with_writes_keeps_amplification_and_loop_lag_low(monkeypatch, tmp_path):
    _configure_env(monkeypatch, tmp_path, WEKNORA_KB_LIST_TTL_S="0.2", WEKNORA_KB_DOCS_TTL_S="0.2")
    upstream = SyntheticScaleWeKnora(kb_count=KB_COUNT, docs_per_kb=DOCS_PER_KB, kb_delay_s=0.005)
    weknora = WeKnora.from_settings(transport=httpx.MockTransport(upstream.handle))
    app = create_app(weknora)

    loop_lags_ms: list[float] = []
    stop_monitor = asyncio.Event()

    async def monitor_loop_lag() -> None:
        interval = 0.01
        while not stop_monitor.is_set():
            started = time.perf_counter()
            await asyncio.sleep(interval)
            lag_ms = max(0.0, (time.perf_counter() - started - interval) * 1000.0)
            loop_lags_ms.append(lag_ms)

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="https://adapter.example.com",
            headers={"Authorization": "Bearer scale-test-token"},
        ) as client:
            monitor_task = asyncio.create_task(monitor_loop_lag())
            list_requests = 0

            async def poller() -> None:
                nonlocal list_requests
                for _ in range(8):
                    resp = await client.get("/v1/kbs")
                    assert resp.status_code == 200
                    assert len(resp.json()["items"]) == KB_COUNT
                    list_requests += 1
                    await asyncio.sleep(0.02)

            async def writer() -> None:
                for i in range(6):
                    resp = await client.post(
                        f"/v1/kbs/wk_kb_{i:03d}/documents/text",
                        json={"title": f"写入文档 {i}", "text": "合成正文内容"},
                    )
                    assert resp.status_code == 201
                    await asyncio.sleep(0.03)

            await asyncio.gather(*(poller() for _ in range(10)), writer())
            stop_monitor.set()
            await monitor_task

    sorted_lags = sorted(loop_lags_ms)
    p95_lag_ms = sorted_lags[int(len(sorted_lags) * 0.95)] if sorted_lags else 0.0
    amplification = upstream.counts["list_kbs"] / max(1, list_requests)
    logger.info(
        "[scale-poll] list_requests=%d upstream_list_kbs=%d amplification=%.2fx "
        "p95_loop_lag_ms=%.2f get_kb=%d list_docs=%d",
        list_requests,
        upstream.counts["list_kbs"],
        amplification,
        p95_lag_ms,
        upstream.counts["get_kb"],
        upstream.counts["list_docs"],
    )
    assert upstream.counts["get_kb"] == 0
    assert upstream.counts["list_docs"] == 0
    assert upstream.counts["chunks"] == 0
    assert upstream.counts["list_kbs"] <= 15
    assert p95_lag_ms < 50.0
    client_mod.get_settings.cache_clear()


async def test_healthz_and_capabilities_stay_fast_under_heavy_load_with_uvicorn(monkeypatch, tmp_path):
    upstream_port = _free_port()
    adapter_port = _free_port()
    upstream = SyntheticScaleWeKnora(
        kb_count=KB_COUNT,
        docs_per_kb=DOCS_PER_KB,
        kb_delay_s=0.05,
        docs_delay_s=0.12,
        chunks_delay_s=0.25,
    )

    mock_upstream = FastAPI()

    @mock_upstream.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def proxy_mock(full_path: str, request: Request) -> Response:
        raw_body = await request.body()
        req = httpx.Request(
            request.method,
            f"http://127.0.0.1:{upstream_port}/{full_path}",
            params=list(request.query_params.multi_items()),
            headers=dict(request.headers),
            content=raw_body,
        )
        ans = await upstream.handle(req)
        return Response(content=ans.content, status_code=ans.status_code, media_type="application/json")

    _configure_env(
        monkeypatch,
        tmp_path,
        WEKNORA_API_BASE=f"http://127.0.0.1:{upstream_port}/api/v1",
        WEKNORA_MAX_CONNECTIONS="8",
        WEKNORA_BG_MAX_CONNECTIONS="4",
        WEKNORA_CHUNK_MAX_KBS="3",
        WEKNORA_KB_LIST_TTL_S="1.0",
        WEKNORA_KB_DOCS_TTL_S="1.0",
    )
    monkeypatch.setattr(app_mod, "CHUNK_WAIT_S", 0.05)

    adapter_app = create_app()

    upstream_server = uvicorn.Server(
        uvicorn.Config(mock_upstream, host="127.0.0.1", port=upstream_port, log_level="warning")
    )
    upstream_server.install_signal_handlers = _noop_signal_handlers
    adapter_server = uvicorn.Server(
        uvicorn.Config(adapter_app, host="127.0.0.1", port=adapter_port, log_level="warning")
    )
    adapter_server.install_signal_handlers = _noop_signal_handlers

    upstream_task = asyncio.create_task(upstream_server.serve())
    adapter_task = asyncio.create_task(adapter_server.serve())

    async def wait_ready(url: str) -> None:
        async with httpx.AsyncClient(trust_env=False) as probe:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                try:
                    resp = await probe.get(url, timeout=1.0)
                    if resp.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
        raise RuntimeError(f"server not ready: {url}")

    try:
        await wait_ready(f"http://127.0.0.1:{upstream_port}/health")
        await wait_ready(f"http://127.0.0.1:{adapter_port}/healthz")

        base_url = f"http://127.0.0.1:{adapter_port}"
        headers = {"Authorization": "Bearer scale-test-token"}
        health_latencies_ms: list[float] = []
        cap_latencies_ms: list[float] = []

        async with httpx.AsyncClient(base_url=base_url, headers=headers, trust_env=False, timeout=10.0) as client:
            # warm capabilities once so stale-while-revalidate and probe pool are exercised
            warm = await client.get("/v1/capabilities")
            assert warm.status_code == 200

            stop_load = asyncio.Event()

            async def kb_detail_worker(worker_id: int) -> None:
                idx = worker_id
                while not stop_load.is_set():
                    kb_id = f"wk_kb_{idx % 30:03d}"
                    idx += 1
                    resp = await client.get(f"/v1/kbs/{kb_id}")
                    assert resp.status_code == 200
                    await asyncio.sleep(0.01)

            async def list_and_write_worker() -> None:
                step = 0
                while not stop_load.is_set():
                    resp = await client.get("/v1/kbs")
                    assert resp.status_code == 200
                    write = await client.post(
                        f"/v1/kbs/wk_kb_{step % 10:03d}/documents/text",
                        json={"title": f"压测写入 {step}", "text": "合成正文"},
                    )
                    assert write.status_code == 201
                    step += 1
                    await asyncio.sleep(0.02)

            load_tasks = [
                *(asyncio.create_task(kb_detail_worker(i)) for i in range(6)),
                asyncio.create_task(list_and_write_worker()),
            ]
            # give load tasks a moment to saturate the main and bg connection pools
            await asyncio.sleep(0.15)

            for _ in range(12):
                t0 = time.perf_counter()
                h_resp = await client.get("/healthz")
                health_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                assert h_resp.status_code == 200

                t1 = time.perf_counter()
                c_resp = await client.get("/v1/capabilities")
                cap_latencies_ms.append((time.perf_counter() - t1) * 1000.0)
                assert c_resp.status_code == 200
                await asyncio.sleep(0.03)

            stop_load.set()
            await asyncio.gather(*load_tasks)

        max_health = max(health_latencies_ms)
        max_cap = max(cap_latencies_ms)
        p95_health = sorted(health_latencies_ms)[int(len(health_latencies_ms) * 0.95)]
        p95_cap = sorted(cap_latencies_ms)[int(len(cap_latencies_ms) * 0.95)]
        logger.info(
            "[scale-probe] healthz_p95_ms=%.2f healthz_max_ms=%.2f "
            "capabilities_p95_ms=%.2f capabilities_max_ms=%.2f",
            p95_health,
            max_health,
            p95_cap,
            max_cap,
        )
        assert max_health < 200.0
        assert max_cap < 200.0
    finally:
        adapter_server.should_exit = True
        upstream_server.should_exit = True
        await asyncio.gather(adapter_task, upstream_task, return_exceptions=True)
        client_mod.get_settings.cache_clear()
