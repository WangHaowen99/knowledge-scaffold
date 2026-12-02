from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import dataclass

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from onto_hub.runs.api import install
from onto_hub.runs.settings import RunsSettings
from onto_kit.caller import Access
from onto_kit.errors import install_error_handlers
from onto_kit.keys import KeyRing, parse_keys

from .fakes import DATA_GATEWAY, PID, FakeRegistry, FakeServices, url

CAPS = ("read", "write", "manage")


@dataclass
class Hub:
    app: FastAPI
    client: httpx.AsyncClient
    registry: FakeRegistry
    services: FakeServices
    keys: dict

    def headers(self, user: str = "alice", key: str = "agent") -> dict:
        return {"Authorization": f"Bearer {self.keys[key]}", "X-User-Id": user}

    @property
    def runs(self):
        return self.app.state.onto_runs


def make_settings(fake: FakeServices, access: Access, **extra) -> RunsSettings:
    return RunsSettings(
        access=access, data_dir=":memory:", modeling_url=url("modeling"), modeling_key=secrets.token_hex(8),
        consumer_url=url("consumer"), consumer_key=secrets.token_hex(8), data_url=url("data"),
        data_key=secrets.token_hex(8), data_gateway_url=DATA_GATEWAY, kbgw_url=url("kbgw"),
        kbgw_key=secrets.token_hex(8), public_url="https://hub.example.org", transport=fake.transport(), **extra)


@pytest.fixture
def key_env() -> dict:
    return {name: secrets.token_hex(12) for name in ("AGENT_KEY", "PLUGIN_KEY", "READER_KEY")}


@pytest_asyncio.fixture
async def hub(tmp_path, key_env):
    registry = FakeRegistry(tmp_path)
    fake = FakeServices()
    ring = KeyRing(parse_keys("agent=AGENT_KEY:read,write;plugin=PLUGIN_KEY:read,write,manage;reader=READER_KEY:read",
                              CAPS, key_env))
    app = FastAPI()
    install_error_handlers(app)
    install(app, registry=registry, settings=make_settings(fake, Access(keys=ring)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://hub.example.org") as client:
        keys = {"agent": key_env["AGENT_KEY"], "plugin": key_env["PLUGIN_KEY"], "reader": key_env["READER_KEY"]}
        yield Hub(app, client, registry, fake, keys)
        for handle in list(app.state.onto_runs.handles.values()):
            if handle.task and not handle.task.done():
                handle.task.cancel()


async def wait_for(predicate, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not await predicate():
        if loop.time() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


async def wait_state(hub: Hub, run_id: str, states: set[str], user: str = "alice") -> dict:
    found = {}

    async def check() -> bool:
        response = await hub.client.get(f"/v1/runs/{run_id}", headers=hub.headers(user))
        found.update(response.json())
        return found.get("state") in states

    await wait_for(check)
    return found


async def wait_card(hub: Hub, run_id: str, card_type: str) -> None:
    async def check() -> bool:
        log = hub.runs.handles[run_id].log.events
        text = "".join(e.data["text"] for e in log if e.type == "output.delta")
        return any(t == card_type for _, t in card_ids(text))

    await wait_for(check)


def parse_frames(text: str) -> list[dict]:
    out = []
    for block in text.split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if line.startswith(":") or ":" not in line:
                continue
            name, _, value = line.partition(": ")
            fields[name] = value
        event = fields.get("event")
        if event is not None:
            out.append({"seq": int(fields.get("id", "")), "type": event, "data": json.loads(fields.get("data", ""))})
    return out


async def events(hub: Hub, run_id: str, user: str = "alice", **params) -> list[dict]:
    response = await hub.client.get(f"/v1/runs/{run_id}/events", params=params, headers=hub.headers(user))
    if response.status_code != 200:
        raise AssertionError(response.text)
    return parse_frames(response.text)


def output_text(frames: list[dict]) -> str:
    return "".join(f["data"]["text"] for f in frames if f["type"] == "output.delta")


def card_ids(text: str) -> list[tuple[str, str]]:
    out = []
    for block in text.split("```kb-card\n")[1:]:
        ref = json.loads(block.split("\n```", 1)[0])
        out.append((ref["card"], ref["type"]))
    return out


async def card(hub: Hub, card_id: str, user: str = "alice") -> dict:
    response = await hub.client.get(f"/v1/cards/{card_id}", headers=hub.headers(user, "plugin"))
    if response.status_code != 200:
        raise AssertionError(response.text)
    return response.json()


async def act(hub: Hub, card_id: str, action: str, args: dict | None = None, user: str = "alice",
              key: str = "plugin") -> httpx.Response:
    return await hub.client.post(f"/v1/cards/{card_id}/actions/{action}", json={"args": args or {}},
                                 headers=hub.headers(user, key))


async def cards_by_type(hub: Hub, run_id: str, user: str = "alice") -> dict[str, list[dict]]:
    text = output_text(await events(hub, run_id, user)) if hub.runs.handles[run_id].done else ""
    if not text:
        text = "".join(e.data["text"] for e in hub.runs.handles[run_id].log.events if e.type == "output.delta")
    out: dict[str, list[dict]] = {}
    for card_id, card_type in card_ids(text):
        out.setdefault(card_type, []).append(await card(hub, card_id, user))
    return out


async def start(hub: Hub, *, agent: str, text: str, session: str = "s1", user: str = "alice",
                context: dict | None = None, message_id: str = "m1", **extra) -> httpx.Response:
    if context is not None:
        response = await hub.client.put(f"/v1/sessions/{session}/context", json={"agent": agent, **context},
                                        headers=hub.headers(user))
        if response.status_code != 200:
            raise AssertionError(response.text)
    body = {"session_id": session, "agent": agent, "message": {"text": text, "message_id": message_id}, "turn": 1,
            **extra}
    return await hub.client.post("/v1/runs", json=body, headers=hub.headers(user))


KB_CONTEXT = {"kbs": [{"kb_id": "kb_a", "name": "换热站运维知识库",
                       "folder": {"path": "运行规程", "name": "运行规程", "documents": 46}}]}
MODELING_CONTEXT = {**KB_CONTEXT, "package": {"id": PID, "name": "换热站运维本体", "version": "1.2.0", "mode": "base"}}
CONSUMER_CONTEXT = {"kbs": [{"kb_id": "kb_a", "name": "换热站运维知识库"}],
                    "package": {"id": PID, "name": "换热站运维本体", "version": "1.2.0", "mode": "locked"}}
