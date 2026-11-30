import asyncio
import json
import time

import httpx
import pytest

from onto_hub.cards.store import CardStore, card_block
from onto_hub.clients.kbsearch import page_items
from onto_hub.evidence import format as fmt
from onto_hub.evidence.store import summarize_query
from onto_hub.runs.answer import Block, fallback_linking, parse_blocks, validate_linking
from onto_hub.runs.consumer import datasource_summary, keyword_objects
from onto_hub.runs.datasvc import missing_of
from onto_hub.runs.db import Db
from onto_hub.runs.http import parse_sse
from onto_hub.runs.identity import Identity
from onto_hub.runs.manager import Runs
from onto_hub.runs.modeling import build_instruction, check_items, next_version, package_name_for, step_items
from onto_hub.runs.reasoning import EntryIndex, ReasoningPath
from onto_kit.delegation import Delegation
from onto_kit.errors import ApiError
from onto_kit.testing import TokenMinter

from .fakes import CHUNKS_P, RULE_QUOTE, demo_entries, demo_relations, query_log

TOKEN_URL = "https://swarm.example.org/trust/v1/token"  # noqa: S105  an endpoint, not a token


def test_modeling_helpers():
    assert next_version({"latest_version": "1.2.0"}) == "1.3.0"
    assert next_version({"current_version": "2.9.1"}) == "2.10.0"
    assert next_version({}) == "1.0.0"
    assert package_name_for([{"name": "换热站运维知识库"}], "x") == "换热站运维本体"
    assert package_name_for([], "给安全生产本体补充动火作业规则") == "给安全生产本体补充动火作业规则"
    assert build_instruction("", "做") == "做"
    assert build_instruction("系统提示", "做") == "系统提示\n\n做"
    items = check_items([{"id": "mapping", "status": "ok", "value": "18 / 18", "label": "映射", "blocking": False},
                         {"id": "mapping", "status": "fail", "value": "0 / 18", "label": "映射", "blocking": True}])
    assert items[0]["label"] == "映射" and items[0]["value"] == "18 / 18"
    assert items[1]["value"] == "0 / 18" and items[1]["blocking"] is True
    steps = step_items([{"id": "research", "state": "skipped"}], publish_state=None, publish_result=None)
    assert steps == [{"id": "research", "title": "资料分析", "state": "done"},
                     {"id": "publish", "title": "发布", "state": "pending"}]


def test_parse_blocks():
    blocks = parse_blocks(
        "**3 号站失水率 1.40%。** 已超限。\n\n- 补水量 18.6 [ev_0123456789ab]\n1. 循环水量\n\n## 建议\n尽快上报。")
    assert [(b.kind, b.text) for b in blocks] == [
        ("b", "3 号站失水率 1.40%。"), ("p", "已超限。"), ("li", "补水量 18.6"), ("li", "循环水量"), ("p", "建议"),
        ("p", "尽快上报。")]
    assert blocks[2].marks == ["ev_0123456789ab"]
    # a decimal point is not the end of a sentence
    assert parse_blocks("失水率 1.40 超过 1.0")[0].text == "失水率 1.40 超过 1.0"
    assert parse_blocks("- 只有列表")[0].kind == "li"


def test_validate_linking_drops_unknown():
    known = {"ev_aaaaaaaaaaaa"}
    raw = {"conclusions": [{"title": "很长的结论标题超过了十八个字的上限要截断", "sub": "s",
                            "evidence_ids": ["ev_aaaaaaaaaaaa", "ev_bbbbbbbbbbbb"]},
                           {"title": "无据", "evidence_ids": ["ev_bbbbbbbbbbbb"]}, "junk"],
           "blocks": [{"index": 0, "evidence_ids": ["ev_bbbbbbbbbbbb"]}, {"index": "x"}]}
    linking = validate_linking(raw, known, 1)
    assert len(linking.conclusions) == 1 and linking.conclusions[0]["evidence_ids"] == ["ev_aaaaaaaaaaaa"]
    assert len(linking.conclusions[0]["title"]) == 18
    assert linking.blocks == {0: []}
    assert validate_linking({"conclusions": [{"evidence_ids": ["ev_x"]}]}, known, 1) is None
    assert validate_linking("nope", known, 1) is None


def test_fallback_linking_matches_numbers_and_rules():
    records = [{"evidence_id": "ev_q", "kind": "query", "numbers": [18.6, 1330.0]},
               {"evidence_id": "ev_r", "kind": "rule", "title": "失水率超限上报", "aliases": [], "entry_id": "rule:x"},
               {"evidence_id": "ev_s", "kind": "source", "title": "调度规程", "entry_id": "rule:x"}]
    blocks = [Block("b", "补水量 18.6 m³/h，日期 11 月 29 日"), Block("li", "循环水量 1,330"),
              Block("p", "按失水率超限上报执行"), Block("p", "没有依据的话")]
    linking = fallback_linking(blocks, records)
    assert linking.blocks[0] == ["ev_q"] and linking.blocks[2] == ["ev_r", "ev_s"]
    assert [c["evidence_ids"] for c in linking.conclusions] == [["ev_q"], ["ev_r", "ev_s"]]
    assert linking.conclusions[0]["title"] == "补水量 18.6 m³/h" and linking.conclusions[0]["sub"] == "日期 11 月 29 日"


def test_entry_index_and_path():
    pump_room = {"id": "object:泵房", "type": "object", "key": "泵房", "aliases": ["补水装置"]}
    index = EntryIndex(demo_entries() + [pump_room])
    assert index.resolve("object", "一次网") == "object:一次网"
    assert index.resolve(None, "高温网") == "object:一次网"
    assert index.resolve(None, "补水装置") is None  # two entries claim it
    assert index.resolve(None, "calc_loss_rate.py") == "script:calc_loss_rate"
    path = ReasoningPath(index, demo_relations())
    assert path.visit("script:calc_loss_rate", "t1") is True  # lights up its operation
    assert path.visit("operation:失水率计算", "t2") is False
    assert path.visit("object:不存在", "t3") is False
    assert path.state()["nodes"][0]["label"] == "失水率计算"


def test_keyword_objects_and_summary():
    index = EntryIndex(demo_entries())
    assert keyword_objects(index, "补水泵频繁启停可能是什么原因？") == ["object:补水泵"]
    assert keyword_objects(index, "今天天气") == []
    assert datasource_summary({"objects": 3, "pending": 2}, "运行数据库", 2) == (
        "运行数据库 · AI 配置 3 个对象 · 2 处待确认", "AI 已配置 3 个对象 · 2 处待确认")
    assert datasource_summary("已配好", "x", 1) == ("已配好", "已配好")
    assert datasource_summary(None, "", 2) == ("AI 配置 2 个对象", "AI 已配置 2 个对象")


def test_missing_of_accepts_several_shapes():
    asked = ["补水泵", "一次网"]
    assert missing_of({"missing": ["补水泵", "外来"]}, asked) == ["补水泵"]
    mapped = {"objects": [{"key": "补水泵", "mapped": True}, {"key": "一次网", "mapped": False}]}
    assert missing_of(mapped, asked) == ["一次网"]
    assert missing_of({"objects": [{"key": "补水泵", "status": "missing"}, {"key": "一次网", "status": "auto"}]},
                      asked) == ["补水泵"]
    assert missing_of(["一次网"], asked) == ["一次网"]
    assert missing_of(None, asked) == []


def test_format_helpers():
    assert fmt.short_title("一次网运行调度规程（2025 修订）.pdf") == "一次网运行调度规程"
    assert fmt.source_label({"title": "失水补水管理规定.docx", "locator": "第 3 条"}) == "失水补水管理规定 · 第 3 条"
    assert fmt.number(1330) == "1,330" and fmt.number(18.6) == "18.6" and fmt.number(1.4) == "1.4"
    assert fmt.data_as_of("2026-11-30T00:00:00") == "11-29 24:00"
    assert fmt.data_as_of("2026-11-29T18:30:00+08:00") == "11-29 18:30"
    assert fmt.data_as_of("昨天") is None
    assert fmt.table_of("select * from makeup_flow where x") == "makeup_flow"
    assert fmt.table_of("MATCH (p:Pipe) RETURN p") == "Pipe"
    assert fmt.connector_label("sqlserver") == "SQL Server"


def test_summarize_query_truncates_cells():
    entry = query_log("req-2")[0]
    entry["rows"] = [{"circ_m3h": "x" * 500}] * 60
    item = summarize_query(entry)["item"]
    assert len(item["rows"]) == 50 and len(item["rows"][0][0]) == 200
    assert summarize_query(query_log("req-1")[0])["item"]["note"] == "共 24 行 · 均值 18.6"


def test_page_items_marks_the_quote():
    text = page_items([c for c in CHUNKS_P if 12 in [x["page"] for x in c["source_locators"]]], [RULE_QUOTE])
    assert text.section == "第四章　失水与补水"
    assert [i["kind"] for i in text.items] == ["h3", "h4", "p", "h4", "p", "p"]
    assert [i["highlight"] for i in text.items if i["kind"] == "p"] == [False, True, False]
    long = page_items([{"content": "长" * 9000}], [])
    assert sum(len(i["text"]) for i in long.items) == 6000


@pytest.mark.asyncio
async def test_parse_sse():
    async def lines():
        for line in ["retry: 3000", "", ": heartbeat", "", "id: 3", "event: step", 'data: {"a": 1}', "",
                     "id: 4", "data: plain", ""]:
            yield line

    got = [(e.seq, e.type, e.data) async for e in parse_sse(lines())]
    assert got == [(3, "step", {"a": 1}), (4, "message", "plain")]


def test_card_block_and_snapshot():
    async def scenario():
        cards = CardStore(Db(":memory:"))
        card = await cards.create(run_id="run_x", session_id="s", card_type="steps", state={"items": []})
        await cards.update(card["card_id"], lambda s: s["items"].append({"kind": "query_data"}))
        feed = cards.feed("run_x")
        assert [len(e.data["state"]["items"]) for e in feed.events] == [0, 1]
        assert feed.events[0].data["rev"] == 1 and feed.events[1].data["rev"] == 2
        return card

    card = asyncio.run(scenario())
    assert card_block(card) == f'```kb-card\n{{"card": "{card["card_id"]}", "type": "steps"}}\n```'


def test_restart_marks_running_runs_failed(tmp_path):
    db = Db(str(tmp_path))
    db.insert_run({"run_id": "run_a", "session_id": "s", "agent": "consumer", "message_id": "m", "owner": "u",
                   "state": "running", "created_at": time.time()})

    class Services:
        pass

    services = Services()
    services.db = Db(str(tmp_path))
    Runs(services)
    run = Db(str(tmp_path)).get_run("run_a")
    assert run["state"] == "failed" and run["error"]["code"] == "interrupted" and run["finished_at"]


@pytest.mark.asyncio
async def test_identity_renews_and_exchanges():
    minter = TokenMinter()
    verifier = minter.verifier("onto-hub")
    issued = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        issued.append((body, request.headers["authorization"]))
        return httpx.Response(200, json={"token": minter.mint(audience=body["audience"], user="alice",
                                                                scope=body["scope"], actor=body["actor"])})

    old = minter.mint(audience="onto-hub", user="alice", scope="onto:read onto:write data:read",
                      actor="agent:kb-consumer", ttl=60)
    delegation = await verifier.verify(old)
    identity = Identity(user="alice", delegation=delegation, verifier=verifier,
                        token_url=TOKEN_URL, transport=httpx.MockTransport(handler))
    who = await identity.hub()
    assert who.token != old and issued[0][0]["audience"] == "onto-hub" and issued[0][1] == f"Bearer {old}"
    data = await identity.for_audience("onto-data", "data:read")
    assert {k: issued[1][0][k] for k in ("audience", "scope", "actor")} == {
        "audience": "onto-data", "scope": "data:read", "actor": "agent:kb-consumer"}
    assert issued[1][0]["trace"] == identity.delegation.trace
    again = await identity.for_audience("onto-data", "data:read")
    assert again.token == data.token and len(issued) == 2
    assert data.headers() == {"X-Delegation-Token": data.token}


@pytest.mark.asyncio
async def test_identity_without_trust_and_refusals():
    plain = Identity(user="alice")
    assert (await plain.hub()).headers() == {"X-User-Id": "alice"}
    assert (await plain.for_audience("kb-gateway", "kb:read")).headers() == {"X-User-Id": "alice"}
    minter = TokenMinter()
    delegation = Delegation.from_claims({"sub": "alice", "tenant": "t", "exp": time.time() + 600}, "tok")
    refused = Identity(user="alice", delegation=delegation, verifier=minter.verifier("onto-hub"),
                       token_url=TOKEN_URL, transport=httpx.MockTransport(lambda r: httpx.Response(403, json={})))
    with pytest.raises(ApiError) as err:
        await refused.for_audience("kb-gateway", "kb:read")
    assert err.value.code == "auth_required"
    unconfigured = Identity(user="alice", delegation=delegation)
    with pytest.raises(ApiError):
        await unconfigured.for_audience("onto-data", "data:read")
