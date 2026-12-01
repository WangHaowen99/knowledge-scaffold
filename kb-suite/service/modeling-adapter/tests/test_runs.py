"""Build runs against the fake engine.

The event translation for guided and auto, questions, steer, cancel, replay and pick-up after a restart.
"""

from __future__ import annotations

import json

import httpx

from onto_kit.errors import ApiError

from modeling_adapter.app import _frames, create_app

from .conftest import Adapter, of_type, settings_for
from .fake_onto_modeling import package_zip

SOURCE = {"kind": "kb", "kb_id": "kb1", "doc_id": "d1", "folder": "运行规程/巡检", "title": "巡检规程"}


async def _workspace(adapter: Adapter, **body) -> str:
    resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "pkg_demo", "name": "设备运维本体", **body})
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["workspace_id"]


async def _material(adapter: Adapter, wid: str, filename: str, source: dict) -> dict:
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/materials",
                              files={"file": (filename, b"%PDF-1.4 synthetic", "application/pdf")},
                              data={"meta": json.dumps({"source": source}, ensure_ascii=False)})
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _run(adapter: Adapter, wid: str, mode: str = "guided", instruction: str = "用巡检规程更新本体") -> str:
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": mode, "instruction": instruction})
    assert resp.status_code == 201, resp.text
    return resp.json()["run_id"]


def _last_steps(events: list[dict]) -> dict:
    steps = of_type(events, "steps")
    return {item["id"]: item for item in steps[-1]["items"]} if steps else {}


def _step(events: list[dict], step: str) -> str:
    return (_last_steps(events).get(step) or {}).get("state", "")


async def test_guided_run_translates_the_mainline(adapter, engine):
    engine.node_questions["core.object"] = {"title": "「巡检点」和已有对象「设备」是同一个吗？",
                                            "background": "见 file:resource/others/巡检规程.pdf#p:13",
                                            "options": ["同一个，作为别名合并（推荐）", "不同，新建对象", "先跳过"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    await _material(adapter, wid, "应急预案.pdf", {**SOURCE, "doc_id": "d2", "folder": "运行规程/应急处置"})
    rid = await _run(adapter, wid)

    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    question = of_type(events, "question")[0]
    assert question["title"] == "「巡检点」和已有对象「设备」是同一个吗？"
    assert [o["label"] for o in question["options"]] == ["同一个，作为别名合并", "不同，新建对象", "先跳过"]
    assert question["options"][0]["recommended"] is True
    assert question["allow_custom"] is True
    assert question["anchors"] == ["file:resource/others/巡检规程.pdf#p:13"]
    steps = _last_steps(await adapter.wait_for(rid, lambda evs: _step(evs, "objects") == "waiting_user"))
    assert steps["research"]["state"] == "done" and steps["research"]["result"] == "2 份"
    assert of_type(adapter.events(rid), "state")[-1]["state"] == "waiting_user"

    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{question['question_id']}/answer",
                              json={"option_id": question["options"][0]["id"]})
    assert resp.status_code == 200, resp.text
    events = await adapter.wait_finished(rid)

    assert of_type(events, "finished")[-1] == {"state": "completed"}
    resolved = of_type(events, "question.resolved")
    assert resolved == [{"question_id": question["question_id"], "by": "user", "option_id": "0.0"}]
    messages = [m["text"] for m in of_type(events, "message")]
    assert messages[0] == "资料分析：2 份资料，选用 2 份。"
    # names in the engine's entry order (ST-03 sorts by name)
    assert messages[1] == "提取对象：3 个，新增" + "".join(f"「{n}」" for n in sorted(engine.objects)) + "。"
    assert messages[2] == "提取操作：新增" + "".join(f"「{n}」" for n in sorted(engine.operations)) + "。"
    assert messages[3] == "提取规则与指标：新增 1 条规则，新增 1 个指标。"
    materials = of_type(events, "materials")
    assert materials[0]["done"] is False
    assert materials[-1] == {"groups": [{"name": "运行规程/巡检", "used": 1, "total": 1},
                                        {"name": "运行规程/应急处置", "used": 1, "total": 1}],
                             "read_pct": 100, "done": True}
    check = of_type(events, "check")[-1]
    assert check["passed"] is True
    assert [(i["id"], i["status"], i["value"], i["blocking"]) for i in check["items"]] == [
        ("structure", "ok", "通过", False),
        ("provenance", "ok", "7 / 8", False),
        ("mapping", "warn", "不挡发布", False),
    ]
    assert of_type(events, "changes")[-1]["added"] == {"objects": 3, "operations": 3, "rules": 1, "metrics": 1}
    assert of_type(events, "ready_to_publish")[-1] == {
        "counts": {"objects": 3, "operations": 3, "rules": 1, "metrics": 1, "scripts": 0}, "delta": {}}
    final = _last_steps(events)
    order = ("research", "objects", "operations", "rules_metrics", "validate", "publish")
    assert [final[s]["state"] for s in order] == ["done", "done", "done", "done", "done", "waiting_user"]
    assert final["validate"]["result"] == "通过" and final["operations"]["result"] == "+3"
    # the instruction went with the first command; the assistant's prose was not forwarded
    project = next(iter(engine.projects.values()))
    first = next(iter(project.conversations.values())).history
    assert any("用巡检规程更新本体" in e["data"].get("text", "") for e in first if e["type"] == "message.user")
    assert not any("写入" in text for text in messages)
    workspace = (await adapter.call("GET", f"/v1/workspaces/{wid}")).json()
    assert workspace["state"] == "idle" and workspace["counts"]["objects"] == 3


async def test_guided_run_follows_the_engine_next_step_for_verification(adapter, engine):
    engine.research_needs_verify = True
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid, instruction="")
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1]["state"] == "completed"
    project = next(iter(engine.projects.values()))
    sent = []
    for conversation in project.conversations.values():
        sent += [e["data"]["text"] for e in conversation.history if e["type"] == "message.user"]
    assert any(text.startswith("运行 python3") for text in sent)


async def test_base_import_and_new_materials_rerun_the_mainline(engine, service_key, tmp_path):
    zip_bytes = package_zip(["设备", "工单", "巡检记录"], ["派发工单"])

    def hub(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/packages/pkg_demo/versions/1.2.0/package.zip"
        assert request.headers["authorization"] == "Bearer hub-key-for-tests"
        return httpx.Response(200, content=zip_bytes)

    settings = settings_for(engine.url, tmp_path, ontohub_key="hub-key-for-tests")
    other = Adapter(create_app(settings, hub_transport=httpx.MockTransport(hub)), service_key)
    try:
        wid = await _workspace(other, base={"version": "1.2.0",
                                            "zip_url": "/v1/packages/pkg_demo/versions/1.2.0/package.zip"})
        project = next(iter(engine.projects.values()))
        assert project.imported and project.goal.startswith("用上传的资料构建")
        await _material(other, wid, "巡检规程.pdf", SOURCE)
        assert "core.update" in project.nodes
        rid = await _run(other, wid)
        events = await other.wait_finished(rid)
        assert of_type(events, "finished")[-1]["state"] == "completed"
        assert "core.update" not in project.nodes
        messages = [m["text"] for m in of_type(events, "message")]
        assert "提取对象：3 个，和 v1.2.0 一致。" in messages
        assert of_type(events, "ready_to_publish")[-1]["delta"] == {"operations": 2, "rules": 1, "metrics": 1}
        start = of_type(events, "steps")[0]["items"]
        assert {i["id"]: i["state"] for i in start}["objects"] == "pending"  # imported, not yet reviewed
        # the materials bring no new object: one extract round that saved nothing is enough, though the engine
        # keeps the node stale (only a merged change confirms it) and FL-02 keeps offering its refresh
        assert len(_commands(engine, "/ontology-extract-object")) == 1
        assert project.nodes["core.object"]["state"] == "stale"
        assert _step(events, "objects") == "done"
    finally:
        await other.close()


async def test_a_run_after_a_published_build_runs_every_step_again(adapter, engine):
    """The workspace an earlier build finished and published: every node is confirmed, and new materials leave it
    so. The next run still sends every step's command and counts a step done only after that."""
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    first = await _run(adapter, wid)
    assert of_type(await adapter.wait_finished(first), "finished")[-1] == {"state": "completed"}
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/releases", json={"request_id": "r1"})
    assert resp.status_code == 201, resp.text
    project = next(iter(engine.projects.values()))
    earlier = set(project.conversations)
    await _material(adapter, wid, "定压规程.pdf", {**SOURCE, "doc_id": "d2", "title": "定压规程"})
    assert project.nodes["core.update"]["state"] == "ready"
    assert all(project.nodes[node]["state"] == "confirmed" for node in
               ("core.research", "core.object", "core.operation", "core.metric", "core.validate"))

    instruction = "补充定压规程里的规则和指标，对象保持不变"
    second = await _run(adapter, wid, instruction=instruction)
    events = await adapter.wait_finished(second)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    start = of_type(events, "steps")[0]["items"]
    assert {item["id"]: item["state"] for item in start} == {
        "research": "pending", "objects": "pending", "operations": "pending", "rules_metrics": "pending",
        "validate": "pending", "publish": "pending"}

    # every step sent its command in this run's own conversation, research as 「追加资料分析」
    conversation = next(conv for cid, conv in project.conversations.items() if cid not in earlier)
    sent = [e["data"]["text"] for e in conversation.history if e["type"] == "message.user"]
    assert [text.split("\n")[0].strip() for text in sent] == [
        "/ontology-research 追加", "/ontology-extract-object", "/ontology-extract-operation",
        "/ontology-extract-rule-metric", "/ontology-validate"]
    assert [instruction in text for text in sent] == [True, True, True, True, False]
    # the new material was read into the analysis, named in the command
    assert project.read == {"resource/others/巡检规程.pdf", "resource/others/定压规程.pdf"}
    assert "resource/others/定压规程.pdf" in project.research_texts[-1]
    assert "core.update" not in project.nodes

    # nothing new for objects (the node stays stale) nor for rules and metrics (it stays confirmed): done all the same
    assert project.nodes["core.object"]["state"] == "stale"
    final = _last_steps(events)
    assert [final[s]["state"] for s in ("research", "objects", "operations", "rules_metrics", "validate")] == \
        ["done"] * 5
    assert final["publish"]["state"] == "waiting_user"
    # each step was done only after its command: one sentence per step, in step order, before the publish card
    messages = [m["text"] for m in of_type(events, "message")]
    assert [text.split("：")[0] for text in messages] == ["资料分析", "提取对象", "提取操作", "提取规则与指标"]
    assert messages[1] == "提取对象：3 个。"
    order = [e["type"] for e in events if e["type"] in ("check", "ready_to_publish")]
    assert order == ["check", "ready_to_publish"]


async def test_a_rerun_picked_up_after_a_restart_neither_repeats_nor_skips_steps(engine, service_key, tmp_path):
    first = Adapter(create_app(settings_for(engine.url, tmp_path)), service_key)
    try:
        wid = await _workspace(first)
        await _material(first, wid, "巡检规程.pdf", SOURCE)
        assert of_type(await first.wait_finished(await _run(first, wid)), "finished")[-1]["state"] == "completed"
        resp = await first.call("POST", f"/v1/workspaces/{wid}/releases", json={"request_id": "r1"})
        assert resp.status_code == 201, resp.text
        await _material(first, wid, "定压规程.pdf", {**SOURCE, "doc_id": "d2", "title": "定压规程"})
        engine.node_questions["core.operation"] = {"title": "「定压」要单独建操作吗？", "options": ["要（推荐）", "不要"]}
        rid = await _run(first, wid)
        await first.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    finally:
        await first.close()
    project = next(iter(engine.projects.values()))
    conversation = list(project.conversations.values())[-1]
    second = Adapter(create_app(settings_for(engine.url, tmp_path)), service_key)
    try:
        qid = of_type(second.events(rid), "question")[0]["question_id"]
        resp = await second.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer", json={"option_id": "0.0"})
        assert resp.status_code == 200, resp.text
        events = await second.wait_finished(rid)
        assert of_type(events, "finished")[-1] == {"state": "completed"}
        heads = [e["data"]["text"].split("\n")[0].strip() for e in conversation.history if e["type"] == "message.user"]
        assert heads == ["/ontology-research 追加", "/ontology-extract-object", "/ontology-extract-operation",
                         "/ontology-extract-rule-metric", "/ontology-validate"]
        assert all(item["state"] == "done" for item in _last_steps(events).values() if item["id"] != "publish")
    finally:
        await second.close()


def _commands(engine, command: str) -> list[str]:
    project = next(iter(engine.projects.values()))
    texts = [e["data"]["text"] for conv in project.conversations.values() for e in conv.history
             if e["type"] == "message.user"]
    return [text for text in texts if text.startswith(command)]


async def test_a_step_settled_without_changes_stays_done_after_a_restart(engine, service_key, tmp_path):
    zip_bytes = package_zip(["设备", "工单", "巡检记录"], ["派发工单"])
    hub = httpx.MockTransport(lambda request: httpx.Response(200, content=zip_bytes))
    settings = settings_for(engine.url, tmp_path, ontohub_key="hub-key-for-tests")
    first = Adapter(create_app(settings, hub_transport=hub), service_key)
    engine.node_questions["core.operation"] = {"title": "「派发工单」要拆开吗？", "options": ["不拆（推荐）", "拆开"]}
    try:
        wid = await _workspace(first, base={"version": "1.2.0",
                                            "zip_url": "/v1/packages/pkg_demo/versions/1.2.0/package.zip"})
        await _material(first, wid, "巡检规程.pdf", SOURCE)
        rid = await _run(first, wid)
        await first.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    finally:
        await first.close()
    second = Adapter(create_app(settings, hub_transport=hub), service_key)
    try:
        qid = of_type(second.events(rid), "question")[0]["question_id"]
        resp = await second.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer", json={"option_id": "0.0"})
        assert resp.status_code == 200, resp.text
        events = await second.wait_finished(rid)
        assert of_type(events, "finished")[-1] == {"state": "completed"}
        assert len(_commands(engine, "/ontology-extract-object")) == 1
        assert [m["text"] for m in of_type(events, "message")].count("提取对象：3 个，和 v1.2.0 一致。") == 1
    finally:
        await second.close()


async def test_an_optional_step_with_nothing_to_extract_is_skipped(adapter, engine):
    engine.metrics = ()
    engine.rules = ()
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    assert _step(events, "rules_metrics") == "skipped"
    assert len(_commands(engine, "/ontology-extract-rule-metric")) == 1
    project = next(iter(engine.projects.values()))
    assert project.nodes["core.metric"]["state"] == "skipped"


async def test_a_required_step_that_writes_nothing_fails_and_says_so(adapter, engine):
    engine.objects = ()
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {
        "state": "failed", "error": {"code": "step_failed", "message": "「提取对象」没能完成：这一步跑完了，但没有写出内容"}}


async def test_auto_run_goal_question_and_suspension(adapter, engine):
    engine.goal_question = True
    engine.suspension_at = "core.operation"
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid, mode="auto")

    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    goal = of_type(events, "question")[0]
    assert goal["title"] == "资料只讲了巡检，目标里的工单还要建吗？"
    assert goal["options"][0] == {"id": "keep", "label": "保持原目标", "recommended": True}
    assert goal["anchors"] == ["file:resource/others/巡检规程.pdf#p:3"]
    project = next(iter(engine.projects.values()))
    assert project.build_mode == "L4"
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{goal['question_id']}/answer",
                              json={"custom_text": "两样都建"})
    assert resp.status_code == 200, resp.text
    assert project.blueprint["questions"][0]["answer"] == {"custom_text": "两样都建"}

    events = await adapter.wait_for(rid, lambda evs: len(of_type(evs, "question")) == 2)
    suspension = of_type(events, "question")[1]
    assert suspension["title"] == "「巡检记录」要不要按班次拆开？"
    assert "跳过这一项" in suspension["background"]
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{suspension['question_id']}/answer",
                              json={"option_id": "0.0"})
    assert resp.status_code == 200, resp.text
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1]["state"] == "completed"
    run = next(r for r in project.runs.values() if r.get("run_id"))
    assert run["units"] == ["core.object", "core.operation", "core.metric", "core.validate"]
    assert run["suspensions"][0]["state"] == "answered"
    assert [r["by"] for r in of_type(events, "question.resolved")] == ["user", "user"]
    assert project.build_mode == "L2"  # acknowledged after the run
    assert of_type(events, "ready_to_publish")


async def test_steer_forwards_the_reply_and_cancel_ends_the_run(adapter, engine):
    engine.node_questions["core.object"] = {"title": "要不要合并？", "options": ["合并（推荐）", "不合并"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs/{rid}/steer", json={"text": "为什么要合并"})
    assert resp.status_code == 200, resp.text
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs/{rid}/cancel")
    assert resp.status_code == 200 and resp.json()["state"] == "cancelled"
    events = adapter.events(rid)
    assert of_type(events, "finished")[-1] == {"state": "cancelled"}
    assert any(path.endswith("/interrupt") for _, path, _ in engine.requests)
    workspace = (await adapter.call("GET", f"/v1/workspaces/{wid}")).json()
    assert workspace["state"] == "idle" and workspace["current_run"] is None
    # a new run may start now
    assert (await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "guided"})).status_code == 201


async def test_steer_reply_is_forwarded(adapter, engine):
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    engine.round_delay = 0.3
    rid = await _run(adapter, wid)
    await adapter.wait_for(rid, lambda evs: _step(evs, "research") == "running")
    project = next(iter(engine.projects.values()))
    await adapter.wait_for(rid, lambda evs: any(c.state != "idle" for c in project.conversations.values()))
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs/{rid}/steer", json={"text": "先看巡检"})
    assert resp.status_code == 200 and resp.json()["delivery"] == "deferred"
    def replied(evs: list[dict]) -> bool:
        return any("已完成资料分析" in m["text"] for m in of_type(evs, "message"))

    events = await adapter.wait_for(rid, replied)
    forwarded = [m["text"] for m in of_type(events, "message") if "已完成" in m["text"]]
    assert forwarded == ["已完成资料分析，写入 设备 等条目。"]  # [[links]] become names
    assert not of_type(events, "message.delta")  # raw fragments would carry the engine's markup
    await adapter.wait_finished(rid, timeout=30)


async def test_one_active_run_per_workspace(adapter, engine):
    engine.node_questions["core.research"] = {"title": "还有别的资料吗？", "options": ["没有了"]}
    wid = await _workspace(adapter)
    rid = await _run(adapter, wid)
    await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "guided"})
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "conflict"
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/releases", json={"request_id": "r1"})
    assert resp.status_code == 409


async def test_events_replay_after_and_last_event_id(adapter, engine):
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_finished(rid)
    resp = await adapter.call("GET", f"/v1/workspaces/{wid}/runs/{rid}/events", params={"after": 3})
    assert resp.status_code == 200
    frames = [f for f in resp.text.split("\n\n") if f.startswith("id: ")]
    assert [int(f.split("\n")[0][4:]) for f in frames] == [e["seq"] for e in events if e["seq"] > 3]
    assert "event: finished" in frames[-1]
    resp = await adapter.call("GET", f"/v1/workspaces/{wid}/runs/{rid}/events",
                              headers={"Last-Event-ID": str(len(events) - 1)})
    assert [f for f in resp.text.split("\n\n") if f.startswith("id: ")] == [frames[-1]]


async def test_a_new_adapter_picks_up_an_active_run(engine, service_key, tmp_path):
    engine.node_questions["core.object"] = {"title": "要不要合并？", "options": ["合并（推荐）", "不合并"]}
    first = Adapter(create_app(settings_for(engine.url, tmp_path)), service_key)
    wid = await _workspace(first)
    await _material(first, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(first, wid)
    events = await first.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    seen = len(events)
    question = of_type(events, "question")[0]
    await first.close()  # the process goes away while the run waits for the user

    second = Adapter(create_app(settings_for(engine.url, tmp_path)), service_key)
    try:
        # answering through the new process forwards to the engine and restarts the driver
        resp = await second.call("POST", f"/v1/workspaces/{wid}/questions/{question['question_id']}/answer",
                                 json={"option_id": "0.1"})
        assert resp.status_code == 200, resp.text
        events = await second.wait_finished(rid)
        assert of_type(events, "finished")[-1]["state"] == "completed"
        assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
        assert len(events) > seen
        assert len(of_type(events, "question")) == 1  # not asked again after the restart
    finally:
        await second.close()


async def test_a_question_dropped_by_the_engine_is_withdrawn_and_the_step_recovers(adapter, engine):
    engine.node_questions["core.object"] = {"title": "要不要合并？", "options": ["合并（推荐）", "不合并"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    qid = of_type(events, "question")[0]["question_id"]
    # someone interrupts the round in the engine's own UI: the question goes away without an event
    project = next(iter(engine.projects.values()))
    cid = next(iter(project.conversations))
    async with httpx.AsyncClient(base_url=engine.url, trust_env=False) as client:
        resp = await client.post(f"/api/v1/projects/{project.id}/conversations/{cid}/interrupt")
        assert resp.status_code == 200
    events = await adapter.wait_finished(rid)
    assert of_type(events, "question.resolved") == [{"question_id": qid, "by": "policy", "withdrawn": True}]
    assert of_type(events, "finished")[-1]["state"] == "completed"
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer", json={"option_id": "0.0"})
    assert resp.status_code == 409


class FlakyIdentity:
    """The static identity, except that it can be told the user's delegation has run out."""

    mode = "exchange"

    def __init__(self) -> None:
        self.lapsed = False

    def remember(self, caller) -> None:
        if caller.user:
            self.lapsed = False  # a fresh request brings a fresh delegation

    async def token(self, principal):
        if self.lapsed:
            raise ApiError("auth_required", "委托令牌已过期，需要新的委托")
        return None

    def invalidate(self, principal) -> None:
        return None


async def test_a_lapsed_delegation_detaches_the_run_until_the_next_request(engine, service_key, tmp_path):
    engine.node_questions["core.object"] = {"title": "要不要合并？", "options": ["合并（推荐）", "不合并"]}
    identity = FlakyIdentity()
    adapter = Adapter(create_app(settings_for(engine.url, tmp_path), identity=identity), service_key)
    try:
        wid = await _workspace(adapter)
        await _material(adapter, wid, "巡检规程.pdf", SOURCE)
        rid = await _run(adapter, wid)
        events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
        identity.lapsed = True
        events = await adapter.wait_for(rid, lambda evs: {"state": "waiting_user", "reason": "delegation_expired"}
                                        in of_type(evs, "state"))
        # the driver lets go of the run right after that event (it stops its engine streams first)
        await adapter.wait_for(rid, lambda _: rid not in adapter.app.state.manager.drivers, timeout=2)
        log = adapter.app.state.manager.log(adapter.app.state.store.run(rid))
        assert log.detached and not log.closed
        frames = [frame async for frame in _frames(log, len(events), heartbeat_s=0.05)]
        assert frames == ["retry: 3000\n\n"]  # the open stream lets go, so onto-hub reconnects
        # the answer comes with a fresh delegation: the run carries on
        qid = of_type(events, "question")[0]["question_id"]
        resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer", json={"option_id": "0.0"})
        assert resp.status_code == 200, resp.text
        events = await adapter.wait_finished(rid)
        assert of_type(events, "finished")[-1] == {"state": "completed"}
    finally:
        await adapter.close()


DECISION = {"id": "q2", "title": "工单超时上报线按哪个口径？", "category": "冲突",
            "background": "现有规则写 4 小时，修订版规程写 2 小时。",
            "options": [{"id": "A", "label": "按修订版 2 小时", "effect": "改现有规则"},
                        {"id": "B", "label": "保留 4 小时", "effect": "不改"}],
            "recommended": "A", "confidence": 0.8,
            "sources": ["resource/others/巡检规程（修订版）.pdf 第 7 页：超过 2 小时上报",
                        "ontology/rule/工单超时上报.md：超过 4 小时上报"]}


async def test_guided_run_asks_a_registered_decision_before_going_on(adapter, engine):
    engine.decisions = [DECISION]
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程（修订版）.pdf", SOURCE)
    rid = await _run(adapter, wid)

    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    question = of_type(events, "question")[0]
    assert question["title"] == "工单超时上报线按哪个口径？"
    assert question["options"] == [{"id": "A", "label": "按修订版 2 小时", "recommended": True},
                                   {"id": "B", "label": "保留 4 小时", "recommended": False}]
    # the place in the material, not the ontology entry it conflicts with
    assert question["anchors"] == ["file:resource/others/巡检规程（修订版）.pdf#p:7"]
    events = await adapter.wait_for(rid, lambda evs: _step(evs, "objects") == "waiting_user")
    assert of_type(events, "state")[-1]["state"] == "waiting_user"
    project = next(iter(engine.projects.values()))
    assert project.nodes["core.object"]["state"] != "confirmed"  # the answer comes before the next step

    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{question['question_id']}/answer",
                              json={"option_id": "A"})
    assert resp.status_code == 200, resp.text
    assert project.blueprint["questions"][0]["answer"] == {"option_id": "A"}
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    assert of_type(events, "question.resolved") == [{"question_id": question["question_id"], "by": "user",
                                                     "option_id": "A"}]
    assert len(of_type(events, "question")) == 1


async def test_auto_run_leaves_registered_decisions_to_the_engine(adapter, engine):
    engine.decisions = [DECISION]
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid, mode="auto")
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1]["state"] == "completed"
    assert not of_type(events, "question")


async def test_a_card_for_a_registered_decision_gets_the_registered_sources(adapter, engine):
    engine.node_questions["core.object"] = {
        "title": "「巡检点」和已有对象「设备」是同一个吗？", "options": ["同一个（推荐）", "不同"],
        "sources": ["resource/others/巡检规程（修订版）.pdf#page:13 写的是设备上的检查位置"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程（修订版）.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    question = of_type(events, "question")[0]
    assert question["anchors"] == ["file:resource/others/巡检规程（修订版）.pdf#p:13"]
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{question['question_id']}/answer",
                              json={"option_id": "0.0"})
    assert resp.status_code == 200, resp.text
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1]["state"] == "completed"
    assert len(of_type(events, "question")) == 1  # answered on the card: not asked again from the blueprint


async def test_a_decision_card_the_engine_drops_stays_the_one_card_and_its_answer_reaches_the_list(adapter, engine):
    # the engine waits for a card a while, then goes on without the answer; the decision stays open in its list
    engine.question_timeout_s = 0.3
    engine.node_questions["core.object"] = {
        "title": "「巡检点」和已有对象「设备」是同一个吗？", "options": ["同一个（推荐）", "不同"],
        "sources": ["resource/others/巡检规程.pdf 第 13 页：设备上的检查位置"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    question = of_type(events, "question")[0]
    project = next(iter(engine.projects.values()))
    # the round went on after the engine dropped the card; before the next step the run waits for the decision
    events = await adapter.wait_for(rid, lambda evs: _step(evs, "objects") == "done"
                                    and of_type(evs, "state")[-1]["state"] == "waiting_user")
    assert _step(events, "operations") in ("pending", "waiting_user")
    assert not of_type(events, "question.resolved")  # not shown as answered: nobody answered it
    assert len(of_type(events, "question")) == 1  # and not asked a second time from the decision list
    assert project.blueprint["questions"][0]["answer"] is None

    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{question['question_id']}/answer",
                              json={"option_id": "0.0"})
    assert resp.status_code == 200, resp.text
    # the card's option goes to the decision list as the list's own option
    assert project.blueprint["questions"][0]["answer"] == {"option_id": "A"}
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    assert of_type(events, "question.resolved") == [{"question_id": question["question_id"], "by": "user",
                                                     "option_id": "0.0"}]
    assert len(of_type(events, "question")) == 1


async def test_a_dropped_card_answered_late_still_reaches_the_decision_list(adapter, engine):
    engine.question_timeout_s = 0.3
    engine.node_questions["core.object"] = {"title": "要不要合并？", "options": ["合并（推荐）", "不合并"],
                                            "sources": ["resource/others/巡检规程.pdf 第 2 页"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    question = of_type(events, "question")[0]
    project = next(iter(engine.projects.values()))
    store, manager = adapter.app.state.store, adapter.app.state.manager
    linked = lambda _: (store.question(question["question_id"]) or {}).get("data", {}).get("decision")  # noqa: E731
    await adapter.wait_for(rid, linked)
    # the answer was read before the adapter saw the engine drop the card: S-11 says the card is gone
    stale = store.question(question["question_id"])
    stale = {**stale, "data": {k: v for k, v in stale["data"].items() if k != "decision"}}
    result = await manager.answer(stale, store.workspace(wid), ("default", "alice"), {"option_id": "0.1"})
    assert result == {"question_id": question["question_id"], "state": "resolved"}
    assert project.blueprint["questions"][0]["answer"] == {"option_id": "B"}
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    assert len(of_type(events, "question")) == 1


async def test_an_answer_given_while_the_assistant_still_writes_goes_in_before_the_next_step(adapter, engine):
    engine.question_timeout_s = 0.3
    engine.after_drop_s = 1.0  # the round goes on a while after the card was dropped
    engine.node_questions["core.object"] = {"title": "要不要合并？", "options": ["合并（推荐）", "不合并"],
                                            "sources": ["resource/others/巡检规程.pdf 第 2 页"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    qid = of_type(events, "question")[0]["question_id"]
    store = adapter.app.state.store
    project = next(iter(engine.projects.values()))
    await adapter.wait_for(rid, lambda _: (store.question(qid) or {}).get("data", {}).get("decision"))
    # the decision list is locked while the round runs: the answer is taken and kept
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer", json={"option_id": "0.1"})
    assert resp.status_code == 200, resp.text
    assert project.blueprint["questions"][0]["answer"] is None
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    assert project.blueprint["questions"][0]["answer"] == {"option_id": "B"}
    assert project.blueprint["questions"][0].get("applied")  # a later round applied it
    assert of_type(events, "question.resolved") == [{"question_id": qid, "by": "user", "option_id": "0.1"}]
    assert not store.deferred_answers(rid)


async def test_a_dropped_card_without_a_registered_decision_is_withdrawn(adapter, engine):
    engine.question_timeout_s = 0.2
    engine.node_questions["core.object"] = {"title": "要不要合并？", "options": ["合并（推荐）", "不合并"]}
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_finished(rid)
    qid = of_type(events, "question")[0]["question_id"]
    assert of_type(events, "question.resolved") == [{"question_id": qid, "by": "policy", "withdrawn": True}]
    assert of_type(events, "finished")[-1]["state"] == "completed"


def _validate_commands(engine) -> list[str]:
    project = next(iter(engine.projects.values()))
    texts = [e["data"]["text"] for conv in project.conversations.values() for e in conv.history
             if e["type"] == "message.user"]
    return [text for text in texts if text.startswith("/ontology-validate")]


async def test_validate_asks_for_the_report_items_earlier_rounds_left(adapter, engine):
    engine.pending_report = "clears"
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    first, second = _validate_commands(engine)
    assert first.strip() == "/ontology-validate"
    assert "[ ]" in second and "之前几轮" in second


async def test_validate_that_cannot_finish_says_why_and_passes_on_the_last_words(adapter, engine):
    engine.pending_report = "stays"
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {
        "state": "failed", "error": {"code": "step_failed", "message": "「校验」没能完成：检查报告里还有没处理的问题"}}
    assert len(_validate_commands(engine)) == 4
    # the assistant's last words say what it waits for; markup removed
    assert of_type(events, "message")[-1] == {"text": "校验做完了。还要你定：巡检点要不要并到 设备？报告里留着这一条。"}
    assert _step(events, "validate") == "failed"


async def test_an_unanswered_decision_is_asked_again_by_the_next_run(adapter, engine):
    engine.decisions = [DECISION]
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    first = await _run(adapter, wid)
    events = await adapter.wait_for(first, lambda evs: bool(of_type(evs, "question")))
    asked = of_type(events, "question")[0]
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs/{first}/cancel")
    assert resp.status_code == 200, resp.text

    second = await _run(adapter, wid)
    events = await adapter.wait_for(second, lambda evs: bool(of_type(evs, "question")))
    again = of_type(events, "question")[0]
    assert again["question_id"] == asked["question_id"] and again["title"] == asked["title"]
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{again['question_id']}/answer",
                              json={"option_id": "B"})
    assert resp.status_code == 200, resp.text
    events = await adapter.wait_finished(second)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    assert of_type(events, "question.resolved")[-1]["option_id"] == "B"


# registered by the validate round while it runs; its sources are ontology entries, not materials
LATE_DECISION = {"id": "q1", "title": "「巡检点」归属设备还是工单？", "category": "冲突",
                 "background": "对象描述说是设备上的检查位置，关联对象却指向工单。",
                 "options": [{"id": "A", "label": "归属设备", "effect": "保留归属→设备"},
                             {"id": "B", "label": "归属工单", "effect": "归属改为→工单"}],
                 "recommended": "A", "confidence": 0.7,
                 "sources": ["object/巡检点.md#对象描述", "object/设备.md#关联对象"]}


async def test_a_decision_the_last_step_registers_is_asked_before_publishing(adapter, engine):
    engine.late_decisions["core.validate"] = LATE_DECISION
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)

    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    question = of_type(events, "question")[0]
    assert question["title"] == "「巡检点」归属设备还是工单？"
    assert question["options"][0] == {"id": "A", "label": "归属设备", "recommended": True}
    assert question["anchors"] == []  # entry files are not materials: no anchor, the question is asked all the same
    # the assistant's words that wait for the answer go out before the card; no publish card yet
    message = of_type(events, "message")[-1]["text"]
    assert message == "还有 1 个要你定：「巡检点」归属设备还是工单？等你回答后我照着改。"
    order = [e["type"] for e in events if e["type"] in ("check", "message", "question")]
    assert order[-3:] == ["check", "message", "question"]
    assert not of_type(events, "ready_to_publish")
    events = await adapter.wait_for(rid, lambda evs: _step(evs, "validate") == "waiting_user")
    assert of_type(events, "state")[-1]["state"] == "waiting_user"

    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{question['question_id']}/answer",
                              json={"option_id": "B"})
    assert resp.status_code == 200, resp.text
    events = await adapter.wait_finished(rid)
    assert of_type(events, "finished")[-1] == {"state": "completed"}
    assert of_type(events, "question.resolved") == [{"question_id": question["question_id"], "by": "user",
                                                     "option_id": "B"}]
    assert len(of_type(events, "ready_to_publish")) == 1
    # one more validate round applied the answer (A5.4) before the publish card
    first, second = _validate_commands(engine)
    assert first.strip() == "/ontology-validate"
    assert second.startswith("/ontology-validate") and "决定 1" in second
    project = next(iter(engine.projects.values()))
    decision = project.blueprint["questions"][0]
    assert decision["answer"] == {"option_id": "B"} and decision["applied"] is True
    assert _step(events, "validate") == "done" and _step(events, "publish") == "waiting_user"
    assert len(of_type(events, "question")) == 1


async def test_cancel_stops_the_driver_before_it_interrupts_the_engine(adapter, engine, monkeypatch):
    """Interrupted, the conversation reads idle: a driver still going would send the next step's command."""
    from modeling_adapter.engine import EngineClient

    engine.round_delay = 0.3
    wid = await _workspace(adapter)
    await _material(adapter, wid, "巡检规程.pdf", SOURCE)
    rid = await _run(adapter, wid)
    await adapter.wait_for(rid, lambda evs: _step(evs, "research") == "running")
    driving: list[bool] = []
    interrupt = EngineClient.interrupt

    async def watched(self, pid, cid):
        driving.append(rid in adapter.app.state.manager.drivers)
        return await interrupt(self, pid, cid)

    monkeypatch.setattr(EngineClient, "interrupt", watched)
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs/{rid}/cancel")
    assert resp.status_code == 200 and resp.json()["state"] == "cancelled"
    assert driving == [False]
