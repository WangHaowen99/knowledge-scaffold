import pytest

from .conftest import (CONSUMER_CONTEXT, MODELING_CONTEXT, act, card_ids, events, output_text, parse_frames, start,
                       wait_card, wait_state)

pytestmark = pytest.mark.asyncio

QUESTION = "3 号站昨天的失水率是多少？超限了吗？"


async def _finished_consumer_run(hub):
    hub.services.mapped = True
    response = await start(hub, agent="consumer", text=QUESTION, context=CONSUMER_CONTEXT)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"completed"})
    return run_id


async def test_session_context_belongs_to_its_user(hub):
    response = await hub.client.put("/v1/sessions/s1/context", json={"agent": "consumer", **CONSUMER_CONTEXT},
                                    headers=hub.headers("alice"))
    assert response.status_code == 200
    body = response.json()
    assert body["agent"] == "consumer" and body["locked"] is False and body["kbs"][0]["kb_id"] == "kb_a"
    assert (await hub.client.get("/v1/sessions/s1/context", headers=hub.headers("bob"))).status_code == 403
    assert (await hub.client.put("/v1/sessions/s1/context", json={"agent": "consumer"},
                                 headers=hub.headers("bob"))).status_code == 403
    empty = (await hub.client.get("/v1/sessions/other/context", headers=hub.headers("bob"))).json()
    assert empty == {"agent": None, "kbs": [], "package": None, "connectors": [], "locked": False}
    missing = {"agent": "consumer", "package": {"id": "pkg_missing00001", "mode": "locked"}}
    assert (await hub.client.put("/v1/sessions/s2/context", json=missing, headers=hub.headers())).status_code == 404
    no_key = await hub.client.get("/v1/sessions/s1/context", headers={"X-User-Id": "alice"})
    assert no_key.status_code == 401
    bad = await hub.client.put("/v1/sessions/s1/context", json={"agent": "nobody"}, headers=hub.headers())
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "bad_request"


async def test_run_rules(hub):
    run_id = await _finished_consumer_run(hub)
    # the same message again returns the same run
    again = await start(hub, agent="consumer", text=QUESTION)
    assert again.json()["run_id"] == run_id
    # a session belongs to one agent
    other = await start(hub, agent="modeling", text="x", message_id="m2")
    assert other.status_code == 409
    # another user cannot read the run, its events or its cards
    assert (await hub.client.get(f"/v1/runs/{run_id}", headers=hub.headers("bob"))).status_code == 403
    assert (await hub.client.get(f"/v1/runs/{run_id}/events", headers=hub.headers("bob"))).status_code == 403
    text = output_text(await events(hub, run_id))
    first_card = card_ids(text)[0][0]
    assert (await hub.client.get(f"/v1/cards/{first_card}", headers=hub.headers("bob"))).status_code == 403
    # finished runs take no steer or cancel
    assert (await hub.client.post(f"/v1/runs/{run_id}/steer", json={"text": "再看看"},
                                  headers=hub.headers())).status_code == 409
    assert (await hub.client.post(f"/v1/runs/{run_id}/cancel", headers=hub.headers())).status_code == 409
    run = (await hub.client.get(f"/v1/runs/{run_id}", headers=hub.headers())).json()
    assert run["state"] == "completed" and run["created_at"] and run["finished_at"] and run["agent"] == "consumer"


async def test_one_open_run_per_session(hub):
    response = await start(hub, agent="consumer", text=QUESTION, context=CONSUMER_CONTEXT)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"waiting_user"})
    second = await start(hub, agent="consumer", text="再问一个", message_id="m2")
    assert second.status_code == 409
    steer = await hub.client.post(f"/v1/runs/{run_id}/steer", json={"text": "只看 3 号站"}, headers=hub.headers())
    assert steer.status_code == 200
    cancelled = await hub.client.post(f"/v1/runs/{run_id}/cancel", headers=hub.headers())
    assert cancelled.json()["state"] == "cancelled"


async def test_events_resume(hub):
    run_id = await _finished_consumer_run(hub)
    frames = await events(hub, run_id)
    assert [f["seq"] for f in frames] == list(range(1, len(frames) + 1))
    assert frames[0]["data"] == {"state": "running"}
    assert frames[-1]["type"] == "finished"
    tail = await events(hub, run_id, after=frames[-3]["seq"])
    assert [f["seq"] for f in tail] == [frames[-2]["seq"], frames[-1]["seq"]]
    response = await hub.client.get(f"/v1/runs/{run_id}/events", headers={**hub.headers(), "Last-Event-ID": "5"})
    assert parse_frames(response.text)[0]["seq"] == 6
    # card feed: every change pushes the whole card, with a rising rev
    response = await hub.client.get(f"/v1/runs/{run_id}/cards/events", headers=hub.headers())
    card_frames = parse_frames(response.text)
    assert all(f["type"] == "card" for f in card_frames)
    revs: dict = {}
    for frame in card_frames:
        assert frame["data"]["rev"] > revs.get(frame["data"]["card_id"], 0)
        revs[frame["data"]["card_id"]] = frame["data"]["rev"]
    streamed = [f["data"]["state"]["streaming"] for f in card_frames if "streaming" in f["data"]["state"]]
    assert streamed[0] is True and streamed[-1] is False
    # after the live feed is gone, the feed replays each card's last state once
    hub.runs.s.cards.forget_run(run_id)
    response = await hub.client.get(f"/v1/runs/{run_id}/cards/events", params={"after": 1}, headers=hub.headers())
    replay = parse_frames(response.text)
    assert len(replay) == len(revs) - 1 and all(f["data"]["rev"] == revs[f["data"]["card_id"]] for f in replay)
    # run events expire with the handle
    hub.runs.handles.pop(run_id)
    assert (await hub.client.get(f"/v1/runs/{run_id}/events", headers=hub.headers())).status_code == 404


async def test_card_action_permissions(hub):
    response = await start(hub, agent="modeling", text="补充设备对象", context=MODELING_CONTEXT)
    run_id = response.json()["run_id"]
    await wait_card(hub, run_id, "question")
    text = "".join(e.data["text"] for e in hub.runs.handles[run_id].log.events if e.type == "output.delta")
    question = next(c for c, t in card_ids(text) if t == "question")
    material = next(c for c, t in card_ids(text) if t == "material_analysis")
    # another user, a read-only key, an unknown action, a card without actions
    assert (await act(hub, question, "answer", {"option_id": "o1"}, user="bob")).status_code == 403
    assert (await act(hub, question, "answer", {"option_id": "o1"}, key="reader")).status_code == 403
    assert (await act(hub, question, "fly")).status_code == 404
    assert (await act(hub, material, "answer")).status_code == 404
    assert (await act(hub, "crd_000000000000", "answer")).status_code == 404
    assert hub.services.answered == []
    # the admin of a trust-off deployment acts for anyone
    assert (await act(hub, question, "select", {"option_id": "o3"}, user="local")).status_code == 200


async def test_agents_and_shared_settings(hub):
    agents = (await hub.client.get("/v1/agents", headers=hub.headers())).json()
    assert [(a["id"], a["name"], a["description"], a["enabled"]) for a in agents] == [
        ("kb-modeling", "建模", "本体包构建", True), ("kb-consumer", "消费", "本体包消费", True),
        ("deepanalyze", "DeepAnalyze", "长程分析", True)]
    assert agents[2]["backend"]["healthy"] is None
    assert agents[0]["backend"] == {"contract": "modeling-agent/v1", "provider": "建模", "version": "0.9.0",
                                    "healthy": True}
    assert agents[0]["version"] == "0.9.0"
    denied = await hub.client.put("/v1/agents/kb-consumer", json={"enabled": False}, headers=hub.headers("alice"))
    assert denied.status_code == 403
    done = await hub.client.put("/v1/agents/kb-consumer", json={"enabled": False}, headers=hub.headers("local"))
    assert done.status_code == 200 and done.json()["enabled"] is False
    blocked = await start(hub, agent="consumer", text=QUESTION, context=CONSUMER_CONTEXT)
    assert blocked.status_code == 503
    assert (await hub.client.put("/v1/agents/kb-nobody", json={"enabled": True},
                                 headers=hub.headers("local"))).status_code == 404

    # a draft (a build that has not published) is not counted
    hub.registry.packages["draft"] = {"id": "draft", "name": "草稿", "status": "draft", "current_version": None}
    shared = (await hub.client.get("/v1/shared-settings", headers=hub.headers())).json()
    assert shared == {"model": {"name": "qwen-plus"}, "knowledge": {"kbs": 4, "packages": 1},
                      "datasources": {"connectors": 2}, "sandbox": {"enabled": True}}
    denied = await hub.client.put("/v1/shared-settings", json={"model": {"name": "m2"}}, headers=hub.headers())
    assert denied.status_code == 403
    changed = await hub.client.put("/v1/shared-settings", json={"model": {"name": "m2"}, "sandbox": {"enabled": False}},
                                   headers=hub.headers("local"))
    assert changed.json()["model"] == {"name": "m2"} and changed.json()["sandbox"] == {"enabled": False}
    pushed = hub.services.seen("consumer", "/v1/runtime/model")
    assert pushed and pushed[-1].method == "PUT"


async def test_finished_runs_expire_but_cards_stay(hub):
    run_id = await _finished_consumer_run(hub)
    text = output_text(await events(hub, run_id))
    runs = hub.runs
    runs.handles[run_id].finished_at -= 2 * 86400
    runs._swept = 0  # pylint: disable=protected-access
    runs.sweep()
    assert run_id not in runs.handles
    assert (await hub.client.get(f"/v1/runs/{run_id}/events", headers=hub.headers())).status_code == 404
    for card_id, _ in card_ids(text):
        assert (await hub.client.get(f"/v1/cards/{card_id}", headers=hub.headers())).status_code == 200
