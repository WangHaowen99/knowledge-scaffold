"""Contract run against a real onto-modeling (PR 555) stack: the shortest build sequence through the adapter.

Skipped unless ``MODELING_ADAPTER_REAL_URL`` is set. Runs the adapter in-process with the static identity (the
exchange identity needs Swarm and an auth-server with token exchange, which a bare modeling stack lacks). Install the
adapter first (``pip install -e ../onto-kit -e '.[dev]'``), then:

    MODELING_ADAPTER_REAL_URL=http://<onto-modeling>:8100 \\
    MODELING_ADAPTER_REAL_USERNAME=<account> MODELING_ADAPTER_REAL_PASSWORD=<password> \\
    python tests/contract/run_against_real.py            # or: python -m pytest tests/contract/run_against_real.py

Optional: ``MODELING_ADAPTER_REAL_MODE`` (guided | auto, default guided), ``MODELING_ADAPTER_REAL_MATERIAL`` (a file
to use instead of the built-in synthetic note), ``MODELING_ADAPTER_REAL_RELEASE=1`` (also publish and download; needs
the stack's auth-server and knowledge-hub), ``MODELING_ADAPTER_REAL_TIMEOUT_S`` (default 3600).
Leave the engine without login (local mode) and the username empty to run as the local user.

Every question is answered with its recommended option (or the first one). The script fails on the first contract
violation and prints a one-line JSON summary on success. It creates one project in the engine; delete it afterwards.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from modeling_adapter.app import create_app
from modeling_adapter.config import Settings

REAL_URL = os.environ.get("MODELING_ADAPTER_REAL_URL", "").strip()
STEP_IDS = {"research", "objects", "operations", "rules_metrics", "validate", "publish"}
FINISHED = {"completed", "failed", "cancelled", "waiting_user"}
NOTE = """# 设备巡检规程（合成示例）

1. 巡检员每班对水泵、阀门做一次巡检，结果写进巡检记录。
2. 发现设备异常时，值班长派发维修工单；工单 24 小时内没有关闭的，上报运维主管。
3. 工单完成率 = 已关闭工单数 ÷ 派发工单数，按月统计。
"""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _check_event(event: dict) -> None:
    """The shape rules of contract §6 the adapter must keep."""
    kind, data = event["type"], event["data"]
    if kind == "steps":
        _require({item["id"] for item in data["items"]} == STEP_IDS, f"steps ids: {data}")
    elif kind == "question":
        _require(bool(data["question_id"]) and isinstance(data["options"], list), f"question: {data}")
        _require(all(str(a).startswith("file:") for a in data["anchors"]), f"anchors: {data['anchors']}")
    elif kind == "check":
        _require(isinstance(data["passed"], bool) and isinstance(data["items"], list), f"check: {data}")
    elif kind == "finished":
        _require(data["state"] in FINISHED, f"finished: {data}")


async def shortest_sequence() -> dict:
    key = secrets.token_hex(16)
    os.environ["MODELING_ADAPTER_REAL_HUB_KEY"] = key
    with tempfile.TemporaryDirectory(prefix="modeling-adapter-real-") as data_dir:
        settings = Settings(engine_url=REAL_URL.rstrip("/"), keys="hub=MODELING_ADAPTER_REAL_HUB_KEY:read,write",
                            trust_mode="off", identity="static",
                            static_username=os.environ.get("MODELING_ADAPTER_REAL_USERNAME", ""),
                            static_password=os.environ.get("MODELING_ADAPTER_REAL_PASSWORD", ""),
                            data_dir=data_dir, poll_s=3.0)
        app = create_app(settings)
        headers = {"Authorization": f"Bearer {key}", "X-User-Id": "contract-test"}
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://adapter.example.org", headers=headers,
                                     timeout=120) as client:
            try:
                return await _sequence(app, client)
            finally:
                await app.state.manager.shutdown()


async def _sequence(app, client: httpx.AsyncClient) -> dict:
    health = (await client.get("/v1/health")).json()
    _require(health["ok"], f"engine not reachable: {health}")
    name = f"契约测试-{time.strftime('%m%d%H%M%S')}"
    resp = await client.post("/v1/workspaces", json={"package_id": f"pkg_{secrets.token_hex(6)}", "name": name,
                                                     "goal": "从巡检规程整理设备、工单、巡检记录及其规则和指标"})
    _require(resp.status_code == 201, f"create workspace: {resp.status_code} {resp.text}")
    wid = resp.json()["workspace_id"]

    material = os.environ.get("MODELING_ADAPTER_REAL_MATERIAL", "")
    filename, content = "巡检规程.md", NOTE.encode()
    if material:
        filename, content = Path(material).name, Path(material).read_bytes()
    meta = {"source": {"kind": "upload", "title": filename, "folder": "契约测试"}}
    resp = await client.post(f"/v1/workspaces/{wid}/materials", files={"file": (filename, content)},
                             data={"meta": json.dumps(meta, ensure_ascii=False)})
    _require(resp.status_code == 201 and resp.json()["path"].startswith("resource/"), f"material: {resp.text}")
    listed = (await client.get(f"/v1/workspaces/{wid}/materials")).json()
    _require(len(listed) == 1 and listed[0]["source"]["title"] == filename, f"materials: {listed}")

    mode = os.environ.get("MODELING_ADAPTER_REAL_MODE", "guided")
    resp = await client.post(f"/v1/workspaces/{wid}/runs", json={"mode": mode, "instruction": "按资料建模"})
    _require(resp.status_code == 201, f"run: {resp.text}")
    rid = resp.json()["run_id"]
    events = await _follow(app, client, wid, rid)
    finished = [e["data"] for e in events if e["type"] == "finished"][-1]
    _require(finished["state"] == "completed", f"run ended {finished}")
    kinds = [e["type"] for e in events]
    for needed in ("steps", "materials", "check", "changes", "ready_to_publish"):
        _require(needed in kinds, f"no {needed} event; got {sorted(set(kinds))}")

    summary = {"workspace_id": wid, "run_id": rid, "mode": mode, "events": len(events),
               "messages": [e["data"]["text"] for e in events if e["type"] == "message"],
               "check": [e["data"] for e in events if e["type"] == "check"][-1]}
    if os.environ.get("MODELING_ADAPTER_REAL_RELEASE") == "1":
        resp = await client.post(f"/v1/workspaces/{wid}/releases", json={"request_id": f"contract-{rid}"})
        _require(resp.status_code == 201, f"release: {resp.status_code} {resp.text}")
        ref = resp.json()["release_ref"]
        package = await client.get(f"/v1/workspaces/{wid}/releases/{ref}/package.zip")
        _require(package.status_code == 200 and package.content[:2] == b"PK", "package.zip is not a zip")
        summary["release"] = resp.json()
    return summary


async def _follow(app, client: httpx.AsyncClient, wid: str, rid: str) -> list[dict]:
    """Poll the run's events, answer questions with the recommended option, until it finishes."""
    deadline = time.monotonic() + float(os.environ.get("MODELING_ADAPTER_REAL_TIMEOUT_S", "3600"))
    answered: set[str] = set()
    while time.monotonic() < deadline:
        run = app.state.store.run(rid)
        events = [{"seq": e.seq, "type": e.type, "data": e.data} for e in app.state.manager.log(run).events.events]
        for event in events:
            _check_event(event)
        for question in [e["data"] for e in events if e["type"] == "question"]:
            if question["question_id"] in answered:
                continue
            options = question["options"]
            choice = next((o for o in options if o["recommended"]), options[0] if options else None)
            body = {"option_id": choice["id"]} if choice else {"custom_text": "按资料判断"}
            resp = await client.post(f"/v1/workspaces/{wid}/questions/{question['question_id']}/answer", json=body)
            _require(resp.status_code in (200, 409), f"answer: {resp.status_code} {resp.text}")
            answered.add(question["question_id"])
        if any(e["type"] == "finished" for e in events):
            return events
        await client.get(f"/v1/workspaces/{wid}/runs/{rid}")  # keeps the driver alive across restarts
        await asyncio.sleep(5)
    raise AssertionError("the run did not finish in time")


@pytest.mark.skipif(not REAL_URL, reason="set MODELING_ADAPTER_REAL_URL to run against a real PR 555 stack")
async def test_shortest_sequence_against_real_stack():
    await shortest_sequence()


def _emit(message: str) -> None:
    """Write one line to stdout through logging, unformatted."""
    logger = logging.getLogger("modeling_adapter.contract")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("%s", message)
    finally:
        logger.removeHandler(handler)
        handler.close()


def main() -> int:
    if not REAL_URL:
        _emit("skipped: set MODELING_ADAPTER_REAL_URL to run against a real PR 555 stack")
        return 0
    _emit(json.dumps(asyncio.run(shortest_sequence()), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
