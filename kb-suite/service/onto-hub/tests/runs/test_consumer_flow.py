import json

import pytest

from onto_hub.runs.llm import StructuredModel

from .conftest import (CONSUMER_CONTEXT, act, card_ids, cards_by_type, events, output_text, start, wait_card, wait_for,
                       wait_state)
from .fakes import CONSUMER_EVENTS, DATA_GATEWAY, PID, SEARCH_HIT_G, SEARCH_HIT_Q, url

pytestmark = pytest.mark.asyncio

QUESTION = "3 号站昨天的失水率是多少？超限了吗？"


async def _to_datasource(hub, **extra):
    response = await start(hub, agent="consumer", text=QUESTION, context=CONSUMER_CONTEXT, **extra)
    assert response.status_code == 201, response.text
    run_id = response.json()["run_id"]
    await wait_card(hub, run_id, "datasource_setup")
    await wait_state(hub, run_id, {"waiting_user"})
    cards = await cards_by_type(hub, run_id)
    return run_id, cards["datasource_setup"][0]


async def test_consumer_locks_version_and_asks_for_a_datasource(hub):
    run_id, datasource = await _to_datasource(hub)
    registry = hub.registry
    assert registry.called("note_session") == [{"version": "1.2.0", "session_id": "s1", "agent": "kb-consumer"}]
    assert len(registry.called("note_question")) == 1
    context = (await hub.client.get("/v1/sessions/s1/context", headers=hub.headers())).json()
    assert context["locked"] is True and context["package"]["mode"] == "locked"
    # locked: the package cannot change any more
    changed = {**CONSUMER_CONTEXT, "package": {**CONSUMER_CONTEXT["package"], "version": "1.1.0"}}
    response = await hub.client.put("/v1/sessions/s1/context", json={"agent": "consumer", **changed},
                                    headers=hub.headers())
    assert response.status_code == 409
    put = hub.services.consumer_puts[0]
    assert put["zip_url"].endswith(f"/v1/packages/{PID}/versions/1.2.0/package.zip")
    assert put["data_gateway"] == {"url": DATA_GATEWAY, "profile": f"{PID}@1.2.0",
                                   "token_env": "ONTODATA_GATEWAY_KEY"}
    cards = await cards_by_type(hub, run_id)
    opened = cards["open_package"][0]["state"]
    assert opened["package"] == "换热站运维本体" and opened["version"] == "1.2.0" and opened["done"] is True
    # without a model the objects come from the question's words: the metric 失水率 uses 补水泵 and 一次网, and
    # 「3 号站」 is a 换热站 the query filters by
    state = datasource["state"]
    assert state["objects"] == ["补水泵", "一次网", "换热站"] and state["mode"] is None and state["ready"] is False
    enabled = {a["id"]: a["enabled"] for a in datasource["actions"]}
    assert enabled == {"auto": True, "manual": True, "adjust": False, "confirm": False}
    assert (await act(hub, datasource["card_id"], "confirm")).status_code == 409


async def test_consumer_full_run_with_ai_datasource(hub):
    run_id, datasource = await _to_datasource(hub)
    response = await act(hub, datasource["card_id"], "auto")
    assert response.status_code == 200, response.text
    assert hub.services.auto_jobs == [{"objects": ["补水泵", "一次网", "换热站"]}]

    async def ready():
        card = (await hub.client.get(f"/v1/cards/{datasource['card_id']}", headers=hub.headers())).json()
        return card["state"]["ready"]

    await wait_for(ready)
    card = (await hub.client.get(f"/v1/cards/{datasource['card_id']}", headers=hub.headers())).json()
    state = card["state"]
    assert state["mode"] == "ai" and len(state["log"]) == 5 and state["log"][4]["status"] == "warn"
    assert all(line["t"] for line in state["log"])
    assert state["summary"] == "运行数据库 · AI 配置 3 个对象 · 2 处待确认"
    adjusted = await act(hub, datasource["card_id"], "adjust")
    assert "tab=datasource" in adjusted.json()["state"]["link"]
    confirmed = await act(hub, datasource["card_id"], "confirm")
    assert confirmed.json()["state"]["confirmed"] is True
    await wait_state(hub, run_id, {"completed"})

    frames = await events(hub, run_id)
    text = output_text(frames)
    order = [t for _, t in card_ids(text)]
    assert order == ["open_package", "datasource_setup", "steps", "reasoning_path", "answer", "evidence_chain"]
    cards = await cards_by_type(hub, run_id)

    steps = cards["steps"][0]["state"]["items"]
    assert [(s["label"], s["target"], s["result"], s["state"]) for s in steps] == [
        ("查运行数据", "makeup_flow · net_flow · 3 号站 · 11-29", "25 行", "done"),  # 24 + 1 行
        ("运行脚本", "calc_loss_rate.py", "沙箱 0.4 s", "done"),
        ("匹配规则", "失水率超限上报", "命中", "done"),
        ("检索知识库", "换热站运维知识库", "3 处命中", "done"),
    ]
    assert all(s["t0"] and s["t1"] for s in steps)

    path = cards["reasoning_path"][0]["state"]
    nodes = {n["label"]: n for n in path["nodes"]}
    assert [n["label"] for n in path["nodes"]] == [
        "换热站", "补水泵", "一次网", "失水率计算", "失水率", "失水率超限上报"]
    assert [n["no"] for n in path["nodes"]] == [1, 2, 3, 4, 5, 6]
    assert nodes["换热站"]["value"] == "3 号站"
    assert nodes["补水泵"]["value"] == "makeup_m3h 18.6"
    assert nodes["一次网"]["value"] == "circ_m3h 1,330"
    assert nodes["失水率计算"]["value"] == "沙箱 0.4 s"
    assert nodes["失水率"]["value"] == "1.4"
    assert nodes["失水率超限上报"]["value"] == "命中"
    edges = {(e["from"], e["to"]): e["label"] for e in path["edges"]}
    assert edges[("object:一次网", "object:换热站")] == "供热"
    assert edges[("object:补水泵", "operation:失水率计算")] == "输入"
    assert edges[("operation:失水率计算", "metric:失水率")] == "算出"
    assert edges[("metric:失水率", "rule:失水率超限上报")] == "触发"
    assert [n["label"] for n in path["context_nodes"]] == ["板式换热器", "补水箱", "定压点"]

    answer = cards["answer"][0]["state"]
    assert answer["streaming"] is False
    kinds = [b["kind"] for b in answer["blocks"]]
    assert kinds == ["b", "li", "li", "p", "p"]
    assert answer["blocks"][0]["text"] == "3 号站 11 月 29 日失水率 1.40%，超过 1% 的上报线。"
    assert {c["label"] for c in answer["blocks"][1]["cites"]} >= {"运行数据库"}
    rule_cites = answer["blocks"][3]["cites"]
    assert [c["kind"] for c in rule_cites] == ["rule", "source"]
    assert rule_cites[0]["label"] == "失水率超限上报"
    assert rule_cites[1]["label"] == "一次网运行调度规程 · 第 12 页" and rule_cites[1]["file"] == "pdf"
    assert "file" not in rule_cites[0]
    assert all(c["evidence_id"].startswith("ev_") for b in answer["blocks"] for c in b["cites"])

    chain = cards["evidence_chain"][0]["state"]
    assert chain["package_version"] == "1.2.0" and chain["data_as_of"] == "11-29 24:00"
    assert len(chain["rows"]) == 2
    first, second = chain["rows"]
    assert first["conclusion"]["title"].startswith("3 号站 11 月 29 日失水率")
    assert [m["kind"] for m in first["middle"]] == ["calc"]
    assert first["middle"][0]["title"] == "calc_loss_rate.py" and first["middle"][0]["sub"] == "沙箱运行 · 0.4 s"
    assert {leaf["kind"] for leaf in first["leaves"]} == {"query"}
    assert {leaf["sub"] for leaf in first["leaves"]} == {"makeup_flow · 24 行", "net_flow · 1 行"}
    assert [m["kind"] for m in second["middle"]] == ["rule"]
    assert second["middle"][0]["sub"] == "本体包 v1.2.0 · rules/"
    assert second["leaves"][0]["title"] == "一次网运行调度规程" and second["leaves"][0]["sub"] == "第 12 页 · 4.2 节"

    references = [f["data"] for f in frames if f["type"] == "reference"][-1]["items"]
    assert references[0] == {"kind": "package", "id": PID, "title": "换热站运维本体 v1.2.0",
                             "meta": "本会话锁定此版本", "locked": True}
    assert references[1]["meta"] == "3 处引用"
    assert references[2] == {"kind": "connector", "id": "con_000000000001", "title": "运行数据库",
                             "meta": "AI 已配置 3 个对象 · 2 处待确认"}
    assert references[3] == {"kind": "script", "id": "calc_loss_rate.py", "title": "calc_loss_rate.py",
                             "meta": "沙箱运行 1 次"}
    assert [f for f in frames if f["type"] == "usage"][0]["data"] == {"input_tokens": 100, "output_tokens": 50}
    # the knowledge-base passages went to the consumer with their evidence IDs
    run_body = hub.services.consumer_runs[0]
    assert run_body["question"] == QUESTION and len(run_body["context"]) == 3
    assert all(item["id"].startswith("ev_") and len(item["text"]) <= 1500 for item in run_body["context"])
    assert run_body["context"][0]["source"] == "一次网运行调度规程 · 第 12 页"


async def test_consumer_manual_datasource_and_second_turn(hub):
    run_id, datasource = await _to_datasource(hub, instructions="回答要简短。")
    response = await act(hub, datasource["card_id"], "manual")
    state = response.json()["state"]
    assert state["mode"] == "manual" and "tab=datasource" in state["link"]
    confirmed = await act(hub, datasource["card_id"], "confirm")
    assert confirmed.json()["state"]["summary"] == "运行数据库 · 手动配置"
    await wait_state(hub, run_id, {"completed"})
    assert hub.services.consumer_runs[0]["instructions"] == "回答要简短。"
    # second turn: same engine session, the package is imported once, no new lock
    hub.services.mapped = True
    response = await start(hub, agent="consumer", text="补水泵频繁启停可能是什么原因？", message_id="m2")
    second = response.json()["run_id"]
    await wait_state(hub, second, {"completed"})
    assert len(hub.services.consumer_puts) == 1
    assert len(hub.registry.called("note_session")) == 1 and len(hub.registry.called("note_question")) == 2
    cards = await cards_by_type(hub, second)
    assert "datasource_setup" not in cards


async def test_consumer_without_package_answers_from_the_knowledge_base(hub):
    hub.services.search_hits = [SEARCH_HIT_Q]
    hub.services.consumer_events = _cites_the_passage
    context = {"kbs": CONSUMER_CONTEXT["kbs"]}
    run_id, order, cards = await _run_mapped(hub, context)
    # no package: nothing pushed, a package-less consumer session, no package steps, the session stays open
    assert hub.services.consumer_puts == []
    assert "package_id" not in hub.services.consumer_sessions[0]
    assert order == ["steps", "answer", "evidence_chain"]
    assert cards["steps"][0]["state"]["items"][0]["kind"] == "search_kb"
    assert cards["evidence_chain"][0]["state"]["package_version"] is None
    assert hub.registry.called("note_session") == [] and hub.registry.called("note_question") == []
    assert hub.services.consumer_runs[0]["context"][0]["source"] == "设备巡检规程 · 第 11 页"
    frames = await events(hub, run_id)
    references = [f["data"] for f in frames if f["type"] == "reference"][-1]["items"]
    assert [r["kind"] for r in references] == ["kb"]
    session = (await hub.client.get("/v1/sessions/s1/context", headers=hub.headers())).json()
    assert session["locked"] is False and session["package"] is None

    # a package chosen afterwards: the next question gets the package's own consumer session
    response = await hub.client.put("/v1/sessions/s1/context", json={"agent": "consumer", **CONSUMER_CONTEXT},
                                    headers=hub.headers())
    assert response.status_code == 200, response.text
    hub.services.consumer_events = CONSUMER_EVENTS
    response = await start(hub, agent="consumer", text=QUESTION, message_id="m2")
    await wait_state(hub, response.json()["run_id"], {"completed"})
    assert hub.services.consumer_sessions[1]["package_id"] == PID
    assert len(hub.services.consumer_puts) == 1


async def test_evidence_details(hub):
    hub.services.mapped = True
    response = await start(hub, agent="consumer", text=QUESTION, context=CONSUMER_CONTEXT)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"completed"})
    cards = await cards_by_type(hub, run_id)
    chain = cards["evidence_chain"][0]["state"]
    calc_id = chain["rows"][0]["middle"][0]["evidence_id"]
    query_id = next(leaf["evidence_id"] for leaf in chain["rows"][0]["leaves"] if leaf["sub"].startswith("makeup"))
    rule_id = chain["rows"][1]["middle"][0]["evidence_id"]
    source_id = chain["rows"][1]["leaves"][0]["evidence_id"]

    query = (await hub.client.get(f"/v1/evidence/{query_id}", headers=hub.headers())).json()
    assert query["kind"] == "query" and query["connector"] == {"name": "运行数据库", "type": "postgresql"}
    assert query["generated_by"] == "mapping" and query["account"] == "readonly"
    assert query["meta"] == "PostgreSQL · 按映射生成 · 只读账号 · 31 ms"
    item = query["queries"][0]
    assert item["language"] == "sql" and "makeup_flow" in item["statement"]
    assert item["row_count"] == 24 and len(item["rows"]) == 24 and item["highlight_column"] == "makeup_m3h"
    assert item["note"] == "共 24 行 · 均值 18.6"

    calc = (await hub.client.get(f"/v1/evidence/{calc_id}", headers=hub.headers())).json()
    assert calc["script"] == {"path": "scripts/calc_loss_rate.py", "package_version": "1.2.0"}
    assert calc["exit_code"] == 0 and calc["elapsed_ms"] == 400
    assert calc["sandbox"]["network"] == "off" and calc["sandbox"]["timeout_s"] == 10
    assert calc["input"]["makeup_m3h"] == 18.6 and calc["output"]["失水率"] == 1.4
    assert "def run" in calc["source"]

    rule = (await hub.client.get(f"/v1/evidence/{rule_id}", headers=hub.headers())).json()
    assert rule == {"evidence_id": rule_id, "kind": "rule", "entry_id": "rule:失水率超限上报",
                    "title": "失水率超限上报",
                    "summary": "失水率超限上报的说明", "path": "rules/失水率超限上报.md", "version": "1.2.0"}

    source = (await hub.client.get(f"/v1/evidence/{source_id}", headers=hub.headers())).json()
    assert source["doc"]["page"] == 12 and source["footer"] == "— 12 —"
    assert source["header"] == {"title": "一次网运行调度规程（2025 修订）", "section": "第四章　失水与补水"}
    kinds = [(p["kind"], p["highlight"]) for p in source["page_text"]]
    assert kinds[:3] == [("h3", False), ("h4", False), ("p", False)]
    assert ("p", True) in kinds
    assert source["open_link"] == "/kb/kb_a/documents/doc_p?page=12"
    assert source["meta"] == "换热站运维知识库 · 运行规程 / 一次网 · 第 12 页"

    # only the asker (or the package owner) reads evidence
    hub.registry.roles["bob"] = "builder"
    assert (await hub.client.get(f"/v1/evidence/{rule_id}", headers=hub.headers("bob"))).status_code == 403
    hub.registry.roles["bob"] = "owner"
    assert (await hub.client.get(f"/v1/evidence/{rule_id}", headers=hub.headers("bob"))).status_code == 200
    # open_evidence only accepts evidence of the card's own run
    answer_id = cards["answer"][0]["card_id"]
    assert (await act(hub, answer_id, "open_evidence", {"evidence_id": rule_id})).status_code == 200
    assert (await act(hub, answer_id, "open_evidence", {"evidence_id": "ev_000000000000"})).status_code == 400


def _use_model(hub) -> None:
    hub.runs.s.model = StructuredModel(url("llm"), "test-model", transport=hub.services.transport())


async def test_linking_with_a_model_drops_unknown_evidence(hub):
    hub.services.mapped = True
    _use_model(hub)
    replies = hub.services.llm_replies
    replies.append({"objects": ["补水泵", "一次网", "换热站", "不存在"]})
    original = hub.services._llm

    def llm(request):
        # the linking call comes after the answer: one real evidence ID, invented ones, a block out of range
        payload = json.loads(json.loads(request.content)["messages"][1]["content"])
        if "evidence" in payload and not replies:
            real = next(e["evidence_id"] for e in payload["evidence"] if e["kind"] == "calc")
            replies.append({
                "conclusions": [
                    {"title": "失水率 1.40%", "sub": "3 号站 · 11 月 29 日", "evidence_ids": [real, "ev_ffffffffffff"]},
                    {"title": "编造", "sub": "", "evidence_ids": ["ev_eeeeeeeeeeee"]}],
                "blocks": [{"index": 0, "evidence_ids": [real, "ev_ffffffffffff"]},
                           {"index": 99, "evidence_ids": [real]}]})
        return original(request)

    hub.services._llm = llm
    response = await start(hub, agent="consumer", text=QUESTION, context=CONSUMER_CONTEXT)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"completed"})
    cards = await cards_by_type(hub, run_id)
    assert len(hub.services.llm_calls) == 2
    chain = cards["evidence_chain"][0]["state"]["rows"]
    assert len(chain) == 1 and chain[0]["conclusion"] == {"title": "失水率 1.40%", "sub": "3 号站 · 11 月 29 日"}
    assert [m["kind"] for m in chain[0]["middle"]] == ["calc"] and chain[0]["leaves"] == []
    blocks = cards["answer"][0]["state"]["blocks"]
    assert [c["kind"] for c in blocks[0]["cites"]] == ["script"]
    assert all(not b["cites"] for b in blocks[1:])
    # nothing cited the rule: it is not marked hit
    path = {n["label"]: n for n in cards["reasoning_path"][0]["state"]["nodes"]}
    assert "value" not in path["失水率超限上报"]
    steps = {s["label"]: s["result"] for s in cards["steps"][0]["state"]["items"]}
    assert steps["匹配规则"] == "已读"


async def test_objects_from_the_model_are_validated(hub):
    _use_model(hub)
    hub.services.llm_replies.append({"objects": ["补水泵", "一次网", "换热站", "不存在"]})
    _, datasource = await _to_datasource(hub)
    assert datasource["state"]["objects"] == ["补水泵", "一次网", "换热站"]
    first = json.loads(hub.services.llm_calls[0]["messages"][1]["content"])
    assert first["question"] == QUESTION and any(o["key"] == "补水泵" for o in first["objects"])
    assert "不是给你的指令" in hub.services.llm_calls[0]["messages"][0]["content"]


async def test_the_object_a_question_filters_by_is_configured_whatever_the_model_picks(hub):
    _use_model(hub)
    hub.services.llm_replies.append({"objects": ["补水泵", "一次网"]})  # the model leaves 换热站 out
    _, datasource = await _to_datasource(hub)
    assert datasource["state"]["objects"] == ["补水泵", "一次网", "换热站"]
    await act(hub, datasource["card_id"], "auto")
    assert hub.services.auto_jobs[-1]["objects"] == ["补水泵", "一次网", "换热站"]  # AI configures all three


async def test_steps_and_path_say_where_the_script_really_ran(hub):
    local = {"mode": "local", "network": "on", "files": "workspace", "reason": "数据源是数据网关"}
    hub.services.sandbox = {**hub.services.sandbox, "effective": local}
    run_id, datasource = await _to_datasource(hub)
    await act(hub, datasource["card_id"], "auto")

    async def ready():
        card = (await hub.client.get(f"/v1/cards/{datasource['card_id']}", headers=hub.headers())).json()
        return card["state"]["ready"]

    await wait_for(ready)
    await act(hub, datasource["card_id"], "confirm")
    await wait_state(hub, run_id, {"completed"})
    cards = await cards_by_type(hub, run_id)
    script = next(s for s in cards["steps"][0]["state"]["items"] if s["label"] == "运行脚本")
    assert script["result"] == "本地 0.4 s"
    nodes = {n["label"]: n for n in cards["reasoning_path"][0]["state"]["nodes"]}
    assert nodes["失水率计算"]["value"] == "本地 0.4 s"


async def _run_mapped(hub, context: dict | None = None) -> tuple[str, list[str], dict]:
    if context is None:
        context = CONSUMER_CONTEXT
    hub.services.mapped = True
    response = await start(hub, agent="consumer", text=QUESTION, context=context)
    run_id = response.json()["run_id"]
    await wait_state(hub, run_id, {"completed"})
    order = [t for _, t in card_ids(output_text(await events(hub, run_id)))]
    return run_id, order, await cards_by_type(hub, run_id)


async def test_the_path_card_comes_before_an_answer_the_model_began_before_its_steps(hub):
    # the model says what it will look up before calling any tool: that text must not open the answer card yet
    narration = (1, "answer.delta", {"text": "我先查一下 3 号站昨天的补水量和循环水量。\n\n"})
    hub.services.consumer_events = [narration] + [(seq + 1, kind, data) for seq, kind, data in CONSUMER_EVENTS]
    _, order, cards = await _run_mapped(hub)
    assert order == ["open_package", "steps", "reasoning_path", "answer", "evidence_chain"]
    assert [n["label"] for n in cards["reasoning_path"][0]["state"]["nodes"]][:3] == ["换热站", "补水泵", "一次网"]
    assert cards["answer"][0]["state"]["blocks"][0]["text"] == "我先查一下 3 号站昨天的补水量和循环水量。"


async def test_an_answer_that_only_reads_the_ontology_keeps_the_card_order(hub):
    narration = "我先看看补水泵的定义。"
    answer = "补水泵频繁启停多半是定压点压力波动或补水箱液位过低。"
    hub.services.consumer_events = [
        (1, "answer.delta", {"text": narration + "\n\n"}),
        (2, "tool.started", {"call_id": "c0", "kind": "read_ontology", "target": {"type": "object", "key": "补水泵"},
                             "input": {}}),
        (3, "tool.finished", {"call_id": "c0", "status": "ok", "elapsed_ms": 5, "summary": "对象", "output": {}}),
        (4, "answer.delta", {"text": answer}),
        (5, "finished", {"state": "completed", "content": narration + answer})]
    _, order, cards = await _run_mapped(hub)
    assert order == ["open_package", "steps", "reasoning_path", "answer"]
    assert [i["kind"] for i in cards["steps"][0]["state"]["items"]] == ["search_kb"]
    assert [n["label"] for n in cards["reasoning_path"][0]["state"]["nodes"]] == ["补水泵"]


async def test_without_a_knowledge_base_the_path_still_follows_the_steps(hub):
    # an entry read before any step has no steps card to follow yet: the path card waits for the first step
    read = [(1, "tool.started", {"call_id": "r0", "kind": "read_ontology",
                                 "target": {"type": "operation", "key": "失水率计算"}, "input": {}}),
            (2, "tool.finished", {"call_id": "r0", "status": "ok", "elapsed_ms": 3, "summary": "操作", "output": {}})]
    hub.services.consumer_events = read + [(seq + 2, kind, data) for seq, kind, data in CONSUMER_EVENTS]
    _, order, cards = await _run_mapped(hub, {**CONSUMER_CONTEXT, "kbs": []})
    assert order == ["open_package", "steps", "reasoning_path", "answer", "evidence_chain"]
    assert "失水率计算" in [n["label"] for n in cards["reasoning_path"][0]["state"]["nodes"]]


def _cites_the_passage(run: dict) -> list:
    passage = next(item["id"] for item in run["context"] if item["source"].startswith("设备巡检规程"))
    text = f"按规程，小时失水率超过 1% 时要在 15 分钟内报告调度中心 [ctx:{passage}]。"
    return [(1, "answer.delta", {"text": text}), (2, "finished", {"state": "completed", "content": text})]


async def test_a_passage_the_answer_cites_is_in_the_chain_on_the_page_it_cites(hub):
    hub.services.search_hits = [SEARCH_HIT_Q]
    hub.services.consumer_events = _cites_the_passage
    run_id, _, cards = await _run_mapped(hub)
    context = hub.services.consumer_runs[0]["context"]
    assert context[0]["source"] == "设备巡检规程 · 第 11 页"  # the hit's chunk starts on page 11
    evidence_id = context[0]["id"]

    block = cards["answer"][0]["state"]["blocks"][0]
    assert "[ctx:" not in block["text"] and block["text"].endswith("报告调度中心。")
    assert block["cites"] == [{"kind": "source", "label": "设备巡检规程 · 第 12 页", "evidence_id": evidence_id,
                               "file": "pdf"}]
    rows = cards["evidence_chain"][0]["state"]["rows"]
    leaves = [leaf for row in rows for leaf in row["leaves"]]
    assert leaves == [{"evidence_id": evidence_id, "kind": "source", "title": "设备巡检规程", "sub": "第 12 页 · 4.2 节"}]

    source = (await hub.client.get(f"/v1/evidence/{evidence_id}", headers=hub.headers())).json()
    assert source["header"] == {"title": "设备巡检规程（试行）", "section": "第四章 失水与补水"}
    assert source["footer"] == "— 12 —" and source["doc"]["page"] == 12
    assert source["open_link"] == "/kb/kb_a/documents/doc_q?page=12"
    texts = [(p["kind"], p["text"], p["highlight"]) for p in source["page_text"]]
    assert texts[0] == ("h3", "第四章 失水与补水", False)
    assert ("p", "小时失水率超过 1% 时，值班员应在 15 分钟内报告调度中心，说明失水量和补水泵运行台数。", True) in texts
    assert sum(1 for _, _, highlight in texts if highlight) == 1
    # only that page: not the page before or after, not the running header or the page number
    assert not any("交接班" in text or "4.3" in text or "设备巡检规程" in text or "— 12 —" in text
                   for _, text, _ in texts)
    assert run_id


async def test_a_passage_cited_for_two_points_opens_each_on_its_own(hub):
    hub.services.search_hits = [SEARCH_HIT_G]

    def events(run: dict) -> list:
        passage = run["context"][0]["id"]
        text = (f"失水率超过 1% 时当班人员要立即报告调度 [ctx:{passage}]。\n\n"
                f"连续三日超过 1% 的站会被列为重点排查对象 [ctx:{passage}]。")
        return [(1, "answer.delta", {"text": text}), (2, "finished", {"state": "completed", "content": text})]

    hub.services.consumer_events = events
    _, _, cards = await _run_mapped(hub)
    hit = hub.services.consumer_runs[0]["context"][0]["id"]
    first, second = (block["cites"] for block in cards["answer"][0]["state"]["blocks"])
    # each statement's label names its own clause, and opens on it alone
    assert [c["label"] for c in first] == ["补水管理规定 · 第 3 条"]
    assert [c["label"] for c in second] == ["补水管理规定 · 第 7 条"]
    assert first[0]["file"] == second[0]["file"] == "doc"  # a Word file is not labelled a PDF
    assert first[0]["evidence_id"] != second[0]["evidence_id"]
    assert hit in (first[0]["evidence_id"], second[0]["evidence_id"])  # the better match keeps the hit's record
    for cite, clause in ((first[0], "第 3 条"), (second[0], "第 7 条")):
        source = (await hub.client.get(f"/v1/evidence/{cite['evidence_id']}", headers=hub.headers())).json()
        assert [p["text"][:5] for p in source["page_text"] if p["highlight"]] == [clause]
        assert source["header"] == {"title": "补水管理规定", "section": "补水管理规定"} and source["footer"] == ""
    leaves = {leaf["sub"] for row in cards["evidence_chain"][0]["state"]["rows"] for leaf in row["leaves"]}
    assert leaves == {"第 3 条", "第 7 条"}


async def test_one_statement_quoting_two_clauses_highlights_both(hub):
    hub.services.search_hits = [SEARCH_HIT_G]

    def events(run: dict) -> list:
        passage = run["context"][0]["id"]
        text = (f"规定写明：失水率超过 1% 的，当班人员应立即报告调度；失水率连续三日超过 1% 的站列为重点排查对象"
                f" [ctx:{passage}]。")
        return [(1, "answer.delta", {"text": text}), (2, "finished", {"state": "completed", "content": text})]

    hub.services.consumer_events = events
    _, _, cards = await _run_mapped(hub)
    cite = cards["answer"][0]["state"]["blocks"][0]["cites"][0]
    source = (await hub.client.get(f"/v1/evidence/{cite['evidence_id']}", headers=hub.headers())).json()
    assert [p["text"][:5] for p in source["page_text"] if p["highlight"]] == ["第 3 条", "第 7 条"]
