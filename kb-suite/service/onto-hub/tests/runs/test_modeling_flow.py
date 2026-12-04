import json

import pytest

from onto_hub.runs.llm import StructuredModel
from onto_hub.runs.modeling import NO_DATA_LABEL, wants_build

from .conftest import (KB_CONTEXT, MODELING_CONTEXT, act, card_ids, cards_by_type, events, output_text, start,
                       wait_card, wait_for, wait_state)
from .fakes import MODELING_PHASE_1, PID, url

pytestmark = pytest.mark.asyncio


async def _to_question(hub, **extra):
    response = await start(hub, agent="modeling", text="用新上传的检修记录补充设备对象", context=MODELING_CONTEXT,
                           **extra)
    assert response.status_code == 201, response.text
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"waiting_user"})
    return run_id


async def test_modeling_imports_materials_and_asks(hub):
    run_id = await _to_question(hub)
    fake, registry = hub.services, hub.registry
    # a workspace based on the chosen version, its zip served by onto-hub
    assert fake.workspaces[0]["base"]["version"] == "1.2.0"
    assert fake.workspaces[0]["base"]["zip_url"].endswith(f"/v1/packages/{PID}/versions/1.2.0/package.zip")
    # only the chosen folder's documents, each remembered with its knowledge-base source
    assert sorted(u["source"]["doc_id"] for u in fake.uploads) == ["doc_e", "doc_p"]
    remembered = registry.called("remember_material")
    assert {r["source"]["doc_id"] for r in remembered} == {"doc_e", "doc_p"}
    assert remembered[0]["source"]["kind"] == "kb" and remembered[0]["path"].startswith("resource/")

    cards = await cards_by_type(hub, run_id)
    material = cards["material_analysis"][0]["state"]
    assert material["done"] is True and material["summary"] == "46 份 · 选用 16 份"
    assert [g["name"] for g in material["groups"]] == ["一次网", "应急处置", "二次网"]
    question = cards["question"][0]
    assert question["state"]["selected"] == "o1" and question["state"]["answered"] is False
    assert question["state"]["cite"]["label"] == "一次网运行调度规程 · 第 13 页"
    assert question["state"]["cite"]["doc"]["kb_id"] == "kb_a"

    log = hub.runs.handles[run_id].log.events
    text = "".join(e.data["text"] for e in log if e.type == "output.delta")
    assert "提取对象：18 个，和 v1.2.0 一致；有一处要你确认。" in text
    todo = [e.data for e in log if e.type == "todo"][-1]["items"]
    assert [i["title"] for i in todo] == ["资料分析", "提取对象", "提取操作", "发布"]
    assert todo[2] == {"id": "operations", "title": "提取操作", "state": "waiting", "result": "等你确认"}
    references = [e.data for e in log if e.type == "reference"][-1]["items"]
    assert references[0]["title"] == "换热站运维知识库 / 运行规程" and references[0]["meta"] == "选用 16 份"
    assert references[1] == {"kind": "package", "id": PID, "title": "换热站运维本体 v1.2.0", "meta": "基础版本"}
    assert registry.called("set_building")[-1]["run_id"] == run_id


async def test_a_question_nobody_answered_is_not_shown_as_confirmed(hub):
    # the engine dropped the question (it waited too long); the adapter says so with ``withdrawn``
    hub.services.modeling_phase_1 = [
        *[e for e in MODELING_PHASE_1 if e[0] < 7],
        (7, "question.resolved", {"question_id": "q1", "by": "policy", "withdrawn": True}),
        (8, "finished", {"state": "waiting_user"}),
    ]
    response = await start(hub, agent="modeling", text="用新上传的检修记录补充设备对象", context=MODELING_CONTEXT)
    run_id = response.json()["run_id"]

    async def withdrawn() -> bool:
        cards = await cards_by_type(hub, run_id)
        return bool(cards.get("question")) and bool(cards["question"][0]["state"].get("withdrawn"))

    await wait_for(withdrawn)
    question = (await cards_by_type(hub, run_id))["question"][0]
    assert question["state"]["answered"] is False and "by" not in question["state"]
    assert not any(a["enabled"] for a in question["actions"])
    assert (await act(hub, question["card_id"], "answer", {"option_id": "o1"})).status_code == 409
    assert hub.services.answered == []


async def test_modeling_answer_check_publish(hub):
    run_id = await _to_question(hub, instructions="你是建模专家。")
    cards = await cards_by_type(hub, run_id)
    question_id = cards["question"][0]["card_id"]

    response = await act(hub, question_id, "select", {"option_id": "o2"})
    assert response.json()["state"]["selected"] == "o2"
    response = await act(hub, question_id, "select", {"option_id": "nope"})
    assert response.status_code == 400
    response = await act(hub, question_id, "answer", {"option_id": "o1"})
    assert response.status_code == 200, response.text
    assert response.json()["state"]["answered"] is True
    assert hub.services.answered == [{"option_id": "o1"}]
    assert (await act(hub, question_id, "answer", {"option_id": "o1"})).status_code == 409

    await wait_card(hub, run_id, "publish")
    cards = await cards_by_type(hub, run_id)
    check = cards["check"][0]["state"]
    labels = {i["id"]: (i["label"], i["value"]) for i in check["items"]}
    assert labels["structure"] == ("结构与引用检查", "通过")
    assert labels["mapping"] == (NO_DATA_LABEL, "不挡发布")
    publish = cards["publish"][0]
    assert publish["state"]["version"] == "1.3.0" and publish["state"]["delta"] == {"operations": 3, "rules": 3}
    assert {a["id"]: a["label"] for a in publish["actions"]}["publish"] == "发布 v1.3.0"
    # the version does not exist yet: the card itself carries what it changes
    changes = publish["state"]["changes"]
    assert changes[0] == {"op": "add", "type": "operation", "key": "管网泄漏处置", "title": "管网泄漏处置",
                          "summary": ""}
    assert [(c["op"], c["title"]) for c in changes[6:]] == [
        ("modify", "失水率超限上报"), ("modify", "补水泵"), ("remove", "旧补水指标")]
    assert changes[6]["summary"] == "阈值 1.5% → 1%" and changes[7]["summary"] == ""
    assert publish["state"]["changes_total"] == 9 and publish["state"]["changes_open"] is False
    viewed = await act(hub, publish["card_id"], "view_changes")
    assert viewed.json()["state"]["changes_open"] is True
    assert viewed.json()["state"]["changes"] == changes

    response = await act(hub, publish["card_id"], "publish")
    assert response.status_code == 200, response.text
    assert response.json()["state"]["published"] is True
    await wait_state(hub, run_id, {"completed"})

    release = hub.registry.called("register_release")[0]
    assert release["zip"].startswith(b"PK")
    assert release["origin"]["workspace_id"] == "mw_1" and release["origin"]["release_ref"] == "r-0.1.7"
    assert release["origin"]["hub_ref"]["release_id"] == "rel_1"
    assert release["created_by"]["id"] == "alice"

    frames = await events(hub, run_id)
    text = output_text(frames)
    refs = card_ids(text)
    assert len(refs) == len(set(refs))
    assert [t for _, t in refs] == ["material_analysis", "question", "check", "publish", "published_line"]
    for card_id, card_type in refs:
        block = f"```kb-card\n{json.dumps({'card': card_id, 'type': card_type}, ensure_ascii=False)}\n```"
        before, after = text.split(block)
        assert (before == "" or before.endswith("\n\n")) and after.startswith("\n\n")
    assert text.count("提取规则与指标：新增 3 条规则，修改「失水率超限上报」阈值 1.5% → 1%。") == 1
    assert "提取操作：新增「管网泄漏处置」「分段关阀」「补水量核算」。" in text

    cards = await cards_by_type(hub, run_id)
    line = cards["published_line"][0]["state"]
    assert line["version"] == "1.3.0" and line["default_for_new"] is True and "tab=overview" in line["link"]
    provenance = next(i for i in cards["check"][0]["state"]["items"] if i["id"] == "provenance")
    assert provenance["value"] == "50 / 55"
    todo = [f["data"] for f in frames if f["type"] == "todo"][-1]["items"]
    assert len(todo) == 6 and todo[-1] == {"id": "publish", "title": "发布", "state": "done", "result": "v1.3.0"}
    assert [f["data"] for f in frames if f["type"] == "artifact"][-1]["items"][0]["meta"] == "已发布 · 当前"
    assert frames[-1]["type"] == "finished" and frames[-1]["data"] == {"state": "completed"}
    assert hub.registry.called("set_building")[-1] == {"package_id": PID, "run_id": None, "progress": None}
    # the next turn builds on the new version
    context = (await hub.client.get("/v1/sessions/s1/context", headers=hub.headers())).json()
    assert context["package"]["version"] == "1.3.0"
    # the host's instructions precede the message
    start_body = json.loads(hub.services.seen("modeling", "/runs")[0].content)
    assert start_body["instruction"].startswith("你是建模专家。\n\n")
    # a finished run's publish card cannot be published again
    assert (await act(hub, publish["card_id"], "publish")).status_code == 409


async def test_small_talk_gets_a_hint_and_starts_no_build(hub):
    response = await start(hub, agent="modeling", text="你好", context=KB_CONTEXT)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"completed"})
    assert "我是建模助手" in output_text(await events(hub, run_id))
    assert hub.registry.called("create_package") == []
    assert hub.services.workspaces == []


async def test_the_model_decides_on_a_short_message_and_a_build_wins_when_it_cannot(hub):
    hub.runs.s.model = StructuredModel(url("llm"), "test-model", transport=hub.services.transport())
    hub.services.llm_replies = [{"build": False}]
    response = await start(hub, agent="modeling", text="今天天气怎么样", context=KB_CONTEXT)
    await wait_state(hub, response.json()["run_id"], {"completed"})
    assert hub.services.workspaces == []
    assert json.loads(hub.services.llm_calls[0]["messages"][1]["content"]) == {"message": "今天天气怎么样"}
    # no reply from the model (an error): the message is taken for an instruction
    response = await start(hub, agent="modeling", text="继续", context=KB_CONTEXT, session="s2")
    await wait_state(hub, response.json()["run_id"], {"waiting_user"})
    assert len(hub.services.workspaces) == 1


async def test_a_long_message_is_a_build_without_asking_the_model():
    class Model:
        available = True

        async def ask(self, *args, **kwargs):
            raise AssertionError("not asked")

    instruction = "把 2025 年检修记录里出现过的设备都整理成对象，补上它们之间的关联关系、巡检规则和故障指标"
    assert await wants_build(Model(), instruction)
    assert not await wants_build(Model(), "您好！")
    assert not await wants_build(None, "谢谢")
    assert await wants_build(None, "好的")


async def test_modeling_without_package_creates_one(hub):
    response = await start(hub, agent="modeling", text="构建运维本体", context=KB_CONTEXT)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"waiting_user"})
    created = hub.registry.called("create_package")
    assert created == [{"name": "换热站运维本体", "owner": "alice"}]
    context = (await hub.client.get("/v1/sessions/s1/context", headers=hub.headers())).json()
    assert context["package"]["id"].startswith("pkg_new") and context["package"]["mode"] == "base"
    assert "base" not in hub.services.workspaces[0]
    # the chat message is this run's instruction, not the package's goal: the adapter's default goal is used
    assert "goal" not in hub.services.workspaces[0]


async def test_modeling_needs_write_and_builder(hub):
    body = {"session_id": "s9", "agent": "modeling", "message": {"text": "x", "message_id": "m"}}
    response = await hub.client.post("/v1/runs", json=body, headers=hub.headers("alice", "reader"))
    assert response.status_code == 403
    response = await hub.client.put("/v1/sessions/s8/context", json={"agent": "modeling", **MODELING_CONTEXT},
                                    headers=hub.headers("carol"))
    assert response.status_code == 403


async def test_answer_needs_builder_role_at_action_time(hub):
    run_id = await _to_question(hub)
    cards = await cards_by_type(hub, run_id)
    hub.registry.roles["alice"] = "asker"
    response = await act(hub, cards["question"][0]["card_id"], "answer", {"option_id": "o1"})
    assert response.status_code == 403
    assert hub.services.answered == []


async def test_cancel_stops_the_engine_run(hub):
    run_id = await _to_question(hub)
    response = await hub.client.post(f"/v1/runs/{run_id}/cancel", headers=hub.headers())
    assert response.json()["state"] == "cancelled"
    assert hub.services.seen("modeling", "/cancel")
    frames = await events(hub, run_id)
    assert frames[-1]["data"]["state"] == "cancelled"
    assert hub.registry.called("set_building")[-1]["run_id"] is None


async def test_cancel_ends_the_run_before_the_engine_run(hub, monkeypatch):
    """The engine run's ``finished: cancelled`` must not reach a run still going: it would end it as failed."""
    from onto_hub.runs.modeling import ModelingFlow

    seen = []
    original = ModelingFlow._cancel

    async def watched(self):
        seen.append((self.handle.task.done(), self.handle.state))
        await original(self)

    monkeypatch.setattr(ModelingFlow, "_cancel", watched)
    run_id = await _to_question(hub)
    response = await hub.client.post(f"/v1/runs/{run_id}/cancel", headers=hub.headers())
    assert response.json()["state"] == "cancelled"
    assert seen == [(True, "cancelled")]
    assert hub.services.seen("modeling", "/cancel")
    assert hub.registry.called("set_building")[-1]["run_id"] is None


async def test_steer_goes_to_the_engine(hub):
    run_id = await _to_question(hub)
    response = await hub.client.post(f"/v1/runs/{run_id}/steer", json={"text": "二次网先跳过"}, headers=hub.headers())
    assert response.status_code == 200
    steer = hub.services.seen("modeling", "/steer")
    assert steer and json.loads(steer[0].content) == {"text": "二次网先跳过"}
    other = await hub.client.post(f"/v1/runs/{run_id}/steer", json={"text": "x"}, headers=hub.headers("bob"))
    assert other.status_code == 403


async def test_modeling_without_materials_stops_before_the_engine(hub):
    context = {"package": MODELING_CONTEXT["package"]}
    response = await start(hub, agent="modeling", text="补齐一次网的操作和规则", context=context)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"failed"})
    run = (await hub.client.get(f"/v1/runs/{run_id}", headers=hub.headers())).json()
    assert run["error"]["code"] == "bad_request" and "选择知识库" in run["error"]["message"]
    assert hub.services.seen("modeling", "/runs") == []


async def test_a_restart_lets_go_of_the_package_a_run_was_building(tmp_path, key_env):
    """onto-hub stopped mid-build: the run cannot go on, and the package must not stay「构建中」for good."""
    import dataclasses

    from fastapi import FastAPI

    from onto_hub.runs.api import install
    from onto_kit.caller import Access
    from onto_kit.errors import install_error_handlers
    from onto_kit.keys import KeyRing, parse_keys

    from .conftest import make_settings
    from .fakes import FakeRegistry, FakeServices

    registry = FakeRegistry(tmp_path)
    ring = KeyRing(parse_keys("agent=AGENT_KEY:read,write", ("read", "write", "manage"), key_env))
    settings = dataclasses.replace(make_settings(FakeServices(), Access(keys=ring)), data_dir=str(tmp_path / "runs"))

    def app() -> FastAPI:
        instance = FastAPI()
        install_error_handlers(instance)
        install(instance, registry=registry, settings=settings)
        return instance

    first = app()
    db = first.state.onto_runs.s.db
    db.insert_run({"run_id": "run_cut", "session_id": "s_cut", "agent": "modeling", "message_id": "m1",
                   "owner": "alice", "state": "running", "created_at": 1.0})
    db.set_run_package("run_cut", {"id": PID, "version": "1.2.0"})
    second = app()
    await second.state.onto_runs.release_orphans()
    assert registry.called("set_building")[-1] == {"package_id": PID, "run_id": None, "progress": None}
    assert second.state.onto_runs.s.db.get_run("run_cut")["state"] == "failed"
