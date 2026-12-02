"""Shared fixtures: the fake onto-modeling on a local port, and an adapter app pointed at it."""

from __future__ import annotations

import asyncio
import secrets
import threading
import time

import httpx
import pytest
import uvicorn

from modeling_adapter.app import create_app
from modeling_adapter.config import Settings

from .fake_onto_modeling import Fake, create_fake_app

KEY_VAR = "TEST_ONTOHUB_MODELING_KEY"


class FakeEngine:
    def __init__(self) -> None:
        self.fake = Fake()
        config = uvicorn.Config(create_fake_app(self.fake), host="127.0.0.1", port=0, log_level="warning",
                                lifespan="off", timeout_graceful_shutdown=1)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> str:
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("fake onto-modeling did not start")
            time.sleep(0.02)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(5)
        if self.thread.is_alive():
            self.server.force_exit = True
            self.thread.join(5)


@pytest.fixture
def engine():
    server = FakeEngine()
    url = server.start()
    server.fake.url = url
    yield server.fake
    server.stop()


@pytest.fixture
def service_key(monkeypatch):
    value = secrets.token_hex(16)
    monkeypatch.setenv(KEY_VAR, value)
    return value


def settings_for(engine_url: str, data_dir, **overrides) -> Settings:
    values = dict(engine_url=engine_url, keys=f"hub={KEY_VAR}:read,write", trust_mode="off", identity="static",
                  data_dir=str(data_dir), poll_s=0.05, ontohub_url="https://onto-hub.example.org")
    values.update(overrides)
    return Settings(**values)


class Adapter:
    def __init__(self, app, key: str) -> None:
        self.app = app
        self.key = key
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://adapter.example.org")

    def headers(self, user: str = "alice", **extra: str) -> dict:
        return {"Authorization": f"Bearer {self.key}", "X-User-Id": user, **extra}

    async def call(self, method: str, path: str, *, user: str = "alice", headers: dict | None = None, **kwargs):
        return await self.client.request(method, path, headers={**self.headers(user), **(headers or {})}, **kwargs)

    def events(self, run_id: str) -> list[dict]:
        run = self.app.state.store.run(run_id)
        log = self.app.state.manager.log(run)
        return [{"seq": e.seq, "type": e.type, "data": e.data} for e in log.events.events]

    async def wait_finished(self, run_id: str, timeout: float = 15.0) -> list[dict]:
        return await self.wait_for(run_id, lambda events: any(e["type"] == "finished" for e in events), timeout)

    async def wait_for(self, run_id: str, predicate, timeout: float = 15.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        while True:
            events = self.events(run_id)
            if predicate(events):
                return events
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out; events so far: {[e['type'] for e in events]}")
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        await self.app.state.manager.shutdown()
        await self.client.aclose()
        self.app.state.store.close()


@pytest.fixture
async def adapter(engine, service_key, tmp_path):
    instance = Adapter(create_app(settings_for(engine.url, tmp_path)), service_key)
    yield instance
    await instance.close()


def of_type(events: list[dict], type_: str) -> list[dict]:
    return [event["data"] for event in events if event["type"] == type_]
