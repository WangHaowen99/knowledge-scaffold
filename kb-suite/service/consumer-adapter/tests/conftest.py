"""A whole stack on loopback ports: the adapter, the fake consumer, onto-data's gateway, Swarm + auth-server + onto-hub.

Real HTTP servers (uvicorn in threads), because the consumer calls the adapter's relay and the adapter
follows the consumer's event streams, both over HTTP, like in a deployment.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
import pytest
import uvicorn

from consumer_adapter.app import build_access, build_state, create_app
from consumer_adapter.config import Settings
from onto_kit.testing import TokenMinter

from fake_consumer import FakeConsumer
from fake_services import FakeGateway, FakeIdentity, digest_of, make_package

PACKAGE_ID = "pkg_heatstation01"
SCOPES = "onto:read onto:write data:read ks:act"


def local_url(port: int, path: str = "") -> str:
    return str(httpx.URL(scheme="http", host="127.0.0.1", port=port, path=path or "/"))


class Server:
    def __init__(self, app: Any) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.app = app
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None

    def url(self, path: str = "") -> str:
        return local_url(self.port, path)

    def start(self) -> "Server":
        config = uvicorn.Config(self.app, log_level="warning", lifespan="on", timeout_graceful_shutdown=1)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started and time.time() < deadline:
            time.sleep(0.02)
        return self

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(timeout=5)


@dataclass
class Stack:
    consumer: FakeConsumer
    gateway: FakeGateway
    identity: FakeIdentity
    minter: TokenMinter
    settings: Settings
    adapter_key: str
    servers: dict[str, Server] = field(default_factory=dict)

    @property
    def adapter_url(self) -> str:
        return self.servers["adapter"].url()

    @property
    def state(self):
        return self.servers["adapter"].app.state.adapter

    def delegation(self, user: str = "u1", scope: str = SCOPES, tenant: str = "default") -> str:
        return self.minter.mint(audience="onto-hub", user=user, tenant=tenant, actor="plugin:kb-onto", scope=scope)

    def client(self, user: str | None = "u1", *, scope: str = SCOPES, key: str | None = None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {key or self.adapter_key}"}
        if user:
            headers["X-Delegation-Token"] = self.delegation(user, scope)
        return httpx.AsyncClient(base_url=self.adapter_url, headers=headers, timeout=30, trust_env=False)

    def publish(self, version: str, *, note: str = "") -> dict[str, Any]:
        content = make_package(PACKAGE_ID, version, note=note)
        self.identity.packages[(PACKAGE_ID, version)] = content
        zip_url = self.servers["identity"].url(f"/hub/v1/packages/{PACKAGE_ID}/versions/{version}/package.zip")
        return {"zip_url": zip_url, "digest": digest_of(content),
                "data_gateway": {"url": self.servers["gateway"].url(), "profile": f"{PACKAGE_ID}@{version}",
                                 "token_env": "ONTODATA_GATEWAY_KEY"}}


def build_stack(tmp_path, monkeypatch, **overrides: Any) -> Stack:
    consumer = FakeConsumer()
    gateway = FakeGateway()
    minter = TokenMinter()
    identity = FakeIdentity(minter=minter, consumer=consumer)
    servers = {"consumer": Server(consumer.app), "gateway": Server(gateway.app), "identity": Server(identity.app)}
    adapter_port_holder = Server(None)
    adapter_key = secrets.token_urlsafe(24)
    monkeypatch.setenv("ONTODATA_GATEWAY_KEY", gateway.token)
    values: dict[str, Any] = {
        "engine_url": servers["consumer"].url(), "keys_spec": "hub=T_CONSUMER_ADAPTER_HUB_KEY:read,write,manage",
        "trust_mode": "required", "identity": "exchange",
        "swarm_token_url": servers["identity"].url("/trust/v1/token"),
        "auth_token_url": servers["identity"].url("/token"), "auth_client_secret": identity.client_secret,
        "relay_url": adapter_port_holder.url(), "hub_url": servers["identity"].url("/hub/"),
        "hub_key": identity.hub_key, "data_dir": str(tmp_path / "data"),
    }
    values.update(overrides)
    settings = Settings(**values)
    settings.check()
    env = {"T_CONSUMER_ADAPTER_HUB_KEY": adapter_key}
    verifier = minter.verifier("onto-hub") if settings.trust_mode != "off" else None
    state = build_state(settings, access=build_access(settings, env, verifier=verifier))
    adapter_port_holder.app = create_app(state=state)
    servers["adapter"] = adapter_port_holder
    stack = Stack(consumer, gateway, identity, minter, settings, adapter_key, servers)
    for server in servers.values():
        server.start()
    return stack


@pytest.fixture
def stack(tmp_path, monkeypatch):
    built = build_stack(tmp_path, monkeypatch)
    yield built
    for server in built.servers.values():
        server.stop()


@pytest.fixture
def stack_factory(tmp_path, monkeypatch):
    made: list[Stack] = []

    def make(**overrides: Any) -> Stack:
        built = build_stack(tmp_path / f"s{len(made)}", monkeypatch, **overrides)
        made.append(built)
        return built

    yield make
    for built in made:
        for server in built.servers.values():
            server.stop()


def ends_turn(event: dict) -> bool:
    """Any ``finished``, including ``awaiting_input`` (the run then waits for an answer)."""
    return event["type"] == "finished"


def ends_run(event: dict) -> bool:
    return event["type"] == "finished" and event["data"]["state"] != "awaiting_input"


async def read_events(client: httpx.AsyncClient, run_id: str, *, stop: Callable[[dict], bool] = ends_turn,
                      after: int = 0, timeout: float = 20.0) -> list[dict]:
    """SSE events of an adapter run until ``stop`` says so."""
    events: list[dict] = []

    async def collect() -> None:
        async with client.stream("GET", f"/v1/runs/{run_id}/events", params={"after": after}) as resp:
            if resp.status_code != 200:
                raise AssertionError(await resp.aread())
            current: dict[str, Any] = {}
            async for line in resp.aiter_lines():
                if line.startswith("id:"):
                    current["seq"] = int(line[3:].strip())
                elif line.startswith("event:"):
                    current["type"] = line[6:].strip()
                elif line.startswith("data:"):
                    current["data"] = json.loads(line[5:].strip())
                elif line == "" and "type" in current:
                    events.append(current)
                    if stop(current):
                        return
                    current = {}

    await asyncio.wait_for(collect(), timeout=timeout)
    return events


async def open_session(stack: Stack, client: httpx.AsyncClient, version: str = "1.3.0") -> str:
    resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/{version}", json=stack.publish(version))
    if resp.status_code != 200:
        raise AssertionError(resp.text)
    created = await client.post("/v1/sessions", json={"package_id": PACKAGE_ID, "version": version})
    if created.status_code != 201:
        raise AssertionError(created.text)
    return created.json()["session_id"]
