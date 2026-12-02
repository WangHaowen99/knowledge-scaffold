"""Contract check of a deployed consumer-adapter in front of a real agent-solution consumer.

Not collected by pytest (the file name has no ``test_`` prefix) and a no-op without configuration, so it
never runs by default. Run it by hand against a deployment:

    CA_CONTRACT_URL=<adapter base URL> CA_CONTRACT_KEY=<service key> \
    CA_CONTRACT_DELEGATION=<delegation token, aud=onto-hub, scope incl. ks:act> \
    CA_CONTRACT_PACKAGE_ID=pkg_… CA_CONTRACT_VERSION=1.3.0 \
    CA_CONTRACT_ZIP_URL=<onto-hub package.zip URL> CA_CONTRACT_DIGEST=sha256:… \
    CA_CONTRACT_GATEWAY_URL=<onto-data base URL> [CA_CONTRACT_QUESTION=…] \
    python tests/contract/run_against_real.py

It pushes the package, opens a session, asks one question (answering a follow-up with its first option),
and checks the event stream against consumer-agent/v1 §5: known event types, tool kinds, ``request_ids``
on every successful ``query_data``, a terminal ``finished``. Exit code 0 = all checks passed.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import uuid
from typing import Any

import httpx

EVENT_TYPES = {"tool.started", "tool.progress", "tool.finished", "answer.delta", "interaction", "finished"}
KINDS = {"read_ontology", "search_evidence", "query_data", "run_script", "other"}
REQUIRED = ("CA_CONTRACT_URL", "CA_CONTRACT_KEY", "CA_CONTRACT_DELEGATION", "CA_CONTRACT_PACKAGE_ID",
            "CA_CONTRACT_VERSION", "CA_CONTRACT_ZIP_URL", "CA_CONTRACT_DIGEST", "CA_CONTRACT_GATEWAY_URL")


def say(text: str) -> None:
    """Write one line through logging, unformatted, to stdout."""
    logger = logging.getLogger("consumer_adapter.contract")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("%s", text)
    finally:
        logger.removeHandler(handler)
        handler.close()


class Check:
    def __init__(self) -> None:
        self.failures: list[str] = []

    def that(self, ok: bool, what: str) -> None:
        say(("  ok   " if ok else "  FAIL ") + what)
        if not ok:
            self.failures.append(what)


def read_until(client: httpx.Client, run_id: str, after: int, final: bool) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with client.stream("GET", f"/v1/runs/{run_id}/events", params={"after": after}, timeout=None) as resp:
        resp.raise_for_status()
        current: dict[str, Any] = {}
        for line in resp.iter_lines():
            if line.startswith("id:"):
                current["seq"] = int(line[3:].strip())
            elif line.startswith("event:"):
                current["type"] = line[6:].strip()
            elif line.startswith("data:"):
                current["data"] = json.loads(line[5:].strip())
            elif not line and "type" in current:
                events.append(current)
                done = current["type"] == "finished"
                if done and (not final or current["data"].get("state") != "awaiting_input"):
                    return events
                current = {}
    return events


def check_events(check: Check, events: list[dict[str, Any]]) -> None:
    for event in events:
        check.that(event["type"] in EVENT_TYPES, f"event type {event['type']} is in the contract")
        data = event["data"]
        if event["type"] == "tool.started":
            check.that(data.get("kind") in KINDS, f"tool kind {data.get('kind')}")
        if event["type"] == "tool.finished" and "request_ids" in data.get("output", {}) and data["status"] == "ok":
            check.that(bool(data["output"]["request_ids"]), f"query_data {data['call_id']} carries request_ids")


def main() -> int:
    env = os.environ
    missing = [name for name in REQUIRED if not env.get(name)]
    if missing:
        say("skipped: set " + ", ".join(missing))
        return 0
    check = Check()
    headers = {"Authorization": f"Bearer {env['CA_CONTRACT_KEY']}", "X-Delegation-Token": env["CA_CONTRACT_DELEGATION"]}
    package_id, version = env["CA_CONTRACT_PACKAGE_ID"], env["CA_CONTRACT_VERSION"]
    with httpx.Client(base_url=env["CA_CONTRACT_URL"], headers=headers, timeout=120, trust_env=False) as client:
        caps = client.get("/v1/capabilities").json()
        check.that(caps.get("contract") == "consumer-agent/v1", "capabilities name the contract")
        check.that(client.get("/v1/health").json().get("ok") is True, "health: consumer reachable")
        body = {"zip_url": env["CA_CONTRACT_ZIP_URL"], "digest": env["CA_CONTRACT_DIGEST"],
                "data_gateway": {"url": env["CA_CONTRACT_GATEWAY_URL"], "profile": f"{package_id}@{version}"}}
        pushed = client.put(f"/v1/packages/{package_id}/versions/{version}", json=body)
        check.that(pushed.status_code == 200 and pushed.json().get("ready") is True, f"package pushed: {pushed.text}")
        session = client.post("/v1/sessions", json={"package_id": package_id, "version": version},
                              headers={"Idempotency-Key": uuid.uuid4().hex})
        check.that(session.status_code == 201, f"session created: {session.text}")
        session_id = session.json()["session_id"]
        question = env.get("CA_CONTRACT_QUESTION") or "这个本体包里有哪些对象？"
        run = client.post(f"/v1/sessions/{session_id}/runs", json={"question": question, "context": []},
                          headers={"Idempotency-Key": uuid.uuid4().hex})
        check.that(run.status_code == 201, f"run started: {run.text}")
        run_id = run.json()["run_id"]
        events = read_until(client, run_id, 0, final=False)
        asks = [e["data"] for e in events if e["type"] == "interaction"]
        if asks and asks[0].get("options"):
            answer = client.post(f"/v1/runs/{run_id}/interactions/{asks[0]['interaction_id']}",
                                 json={"option_id": asks[0]["options"][0]["id"]})
            check.that(answer.status_code == 200, "follow-up answered")
            events += read_until(client, run_id, events[-1]["seq"], final=True)
        check_events(check, events)
        finished = [e["data"] for e in events if e["type"] == "finished"]
        check.that(bool(finished) and finished[-1]["state"] in {"completed", "failed", "cancelled", "awaiting_input"},
                   f"run finished: {finished[-1] if finished else None}")
        hits: list[dict[str, Any]] = []
        for event in events:
            if event["type"] == "tool.finished":
                hits.extend(event["data"]["output"].get("hits", []))
        if hits:
            found = client.get(f"/v1/evidence/{hits[0]['evidence_id']}")
            check.that(found.status_code == 200 and "content" in found.json(), "evidence lookup")
        runtime = client.get("/v1/runtime").json()
        check.that(runtime.get("sandbox", {}).get("mode") in {"jiuwenbox", "local"}, f"runtime: {runtime}")
        client.delete(f"/v1/sessions/{session_id}")
    say(f"{len(check.failures)} failure(s)")
    return 1 if check.failures else 0


if __name__ == "__main__":
    sys.exit(main())
