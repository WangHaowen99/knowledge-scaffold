import asyncio
import json
import time

import httpx
import pytest

from onto_hub.cards.store import CardStore, card_block
from onto_hub.clients.kbsearch import page_items
from onto_hub.evidence import format as fmt
from onto_hub.evidence.store import summarize_query
from onto_hub.evidence import pagetext
from onto_hub.runs.answer import Block, fallback_linking, link, parse_blocks, validate_linking
from onto_hub.runs.consumer import datasource_summary, keyword_objects, numbered_objects
from onto_hub.runs.datasvc import missing_of
from onto_hub.runs.db import Db
from onto_hub.runs.http import parse_sse
from onto_hub.runs.identity import Identity
from onto_hub.runs.manager import Runs
from onto_hub.runs.modeling import (build_instruction, change_rows, check_items, next_version, package_name_for,
                                    step_items)
from onto_hub.runs.reasoning import EntryIndex, ReasoningPath
from onto_kit.delegation import Delegation
from onto_kit.errors import ApiError
from onto_kit.testing import TokenMinter

from .fakes import CHUNKS_P, CHUNKS_Q, RULE_QUOTE, demo_entries, demo_relations, query_log

TOKEN_URL = "https://swarm.example.org/trust/v1/token"  # noqa: S105  an endpoint, not a token


def test_modeling_helpers():
    assert next_version({"latest_version": "1.2.0"}) == "1.3.0"
    assert next_version({"current_version": "2.9.1"}) == "2.10.0"
    assert next_version({}) == "1.0.0"
    assert package_name_for([{"name": "换热站运维知识库"}], "x") == "换热站运维本体"
    assert package_name_for([], "给安全生产本体补充动火作业规则") == "给安全生产本体补充动火作业规则"
    # a name the user gave in 「」 wins over the knowledge base's
    kb = [{"name": "建模小样"}]
    assert package_name_for(kb, "用这份资料构建「补水系统」本体包") == "补水系统"
    assert package_name_for(kb, "新建一个本体包，名为「定压补水」") == "定压补水"
    assert package_name_for(kb, "建「补水系统」的本体") == "补水系统"
    # a quoted object is not a package name
    assert package_name_for(kb, "给对象「运行班组」补出处") == "建模小样本体"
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


def test_a_tool_error_object_in_the_answer_shows_as_its_message():
    text = ("⚠️ 同一个工具错误已重复出现 4 次，已自动停止。\n\n"
            '阻塞原因：{"success":false,"status":"error","provider":"api_gateway","error_code":"no_match",'
            '"message":"「补水泵」的数据里没有找到3 号站对应的记录；请用库里的名称或编号再查","retryable":false,"resource":')
    blocks = parse_blocks(text)
    assert blocks[-1].text == "阻塞原因：「补水泵」的数据里没有找到3 号站对应的记录；请用库里的名称或编号再查"
    assert "{" not in "".join(b.text for b in blocks)
    # an error without words is left out; other JSON the answer quotes stays
    assert parse_blocks('查数失败：{"error_code":"timeout"}')[0].text == "查数失败："
    assert parse_blocks('脚本输出 {"loss_rate": 1.26}。')[0].text == '脚本输出 {"loss_rate": 1.26}。'


def test_a_table_is_a_block_of_its_own_with_its_rows():
    text = ("数据已查到：\n| 项目 | 数值 | 数据来源 |\n|---|---|---|\n"
            "| 补水量合计 | 403.0 m³ | 补水泵查询（evidence_id: ev_a252d799d0374a88b1798db4a0b0761c） |\n"
            "| 失水率 | 1.27% | 计算 [ctx:ev_0123456789ab] |\n以上为结果。")
    blocks = parse_blocks(text)
    assert [(b.kind, b.table) for b in blocks] == [("b", False), ("p", True), ("p", False)]
    assert blocks[1].text == ("| 项目 | 数值 | 数据来源 |\n|---|---|---|\n| 补水量合计 | 403.0 m³ | 补水泵查询 |\n"
                              "| 失水率 | 1.27% | 计算 |")
    assert blocks[1].marks == ["ev_a252d799d0374a88b1798db4a0b0761c", "ev_0123456789ab"]


def test_evidence_ids_the_answer_writes_are_taken_out():
    cases = {
        "合计 403.0 m³（运行证据 ev_2dcc7e19162a48f9a7641d8c2c3e9caf）": "合计 403.0 m³",
        "循环水量 31,818 m³，证据 ev_f127e7ec3e3c4ad2861162c68f5cc9a5。": "循环水量 31,818 m³。",
        "见 ev_0123456789ab 与 ev_aaaaaaaaaaaa": "",
        "超过 1% 要上报（evidence_id: ev_0123456789ab，规程 4.2）": "超过 1% 要上报（规程 4.2）",
        "level_ev_0123456789ab 不是证据号": "level_ev_0123456789ab 不是证据号",
    }
    for written, shown in cases.items():
        blocks = parse_blocks(written)
        assert (blocks[0].text if blocks else "") == shown, written
    assert parse_blocks("上报线 1%，见 ev_0123456789ab。")[0].marks == ["ev_0123456789ab"]


def test_a_conclusion_from_a_table_names_its_result():
    table = "| 项目 | 数值 |\n|---|---|\n| 补水量合计 | 403.0 m³ |\n| 循环水量合计 | 31,818 m³ |\n| 失水率 | 1.27% |"
    records = [{"evidence_id": "ev_q", "kind": "query", "numbers": [403.0]}]
    linking = fallback_linking([Block("p", table, table=True)], records)
    assert linking.conclusions[0]["title"] == "失水率 1.27%"
    assert linking.conclusions[0]["sub"] == "补水量合计 403.0 m³"
    raw = {"conclusions": [{"title": "| 失水率 | 1.27% |", "sub": "|---|---|", "evidence_ids": ["ev_q"]}]}
    model = validate_linking(raw, {"ev_q"}, 1)
    assert model.conclusions[0]["title"] == "失水率 1.27%" and model.conclusions[0]["sub"] == ""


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


def test_citations_the_answer_writes_itself():
    blocks = parse_blocks("上报线 1% [ctx:ev_0123456789ab]；查漏线 2%【ctx：ev_aaaaaaaaaaaa、ctx:ev_bbbbbbbbbbbb】。")
    assert blocks[0].text == "上报线 1%；查漏线 2%。"
    assert blocks[0].marks == ["ev_0123456789ab", "ev_aaaaaaaaaaaa", "ev_bbbbbbbbbbbb"]
    # without a model: a block that only cites a passage still makes a conclusion resting on it
    records = [{"evidence_id": "ev_0123456789ab", "kind": "source", "title": "调度规程"}]
    linking = fallback_linking([Block("p", "超过 1% 要报告调度中心", ["ev_0123456789ab"])], records)
    assert linking.conclusions[0]["evidence_ids"] == ["ev_0123456789ab"]


class _Model:
    available = True

    def __init__(self, reply: dict) -> None:
        self.reply = reply
        self.payload: dict | None = None

    async def ask(self, system: str, payload: dict) -> dict:
        self.payload = payload
        return self.reply


@pytest.mark.asyncio
async def test_a_model_linking_keeps_what_the_answer_cited():
    records = [{"evidence_id": "ev_" + "0" * 12, "kind": "rule", "title": "失水率超限上报"},
               {"evidence_id": "ev_" + "1" * 12, "kind": "source", "title": "调度规程"},
               {"evidence_id": "ev_" + "2" * 12, "kind": "source", "title": "管理规定"}]
    rule, source, other = (r["evidence_id"] for r in records)
    blocks = [Block("p", "超过 1% 要上报", [source]), Block("p", "连续三日超限重点排查", [other])]
    model = _Model({"conclusions": [{"title": "要上报", "sub": "", "evidence_ids": [rule]}],
                    "blocks": [{"index": 0, "evidence_ids": [rule]}]})
    linking = await link(model, blocks, records)
    assert model.payload["answer_blocks"][0]["cited"] == [source]
    # the block shares the rule with the first conclusion; the second block gets a conclusion of its own
    assert linking.conclusions[0]["evidence_ids"] == [rule, source]
    assert linking.conclusions[1] == {"title": "连续三日超限重点排查", "sub": "", "evidence_ids": [other]}
    assert linking.blocks[0] == [rule, source] and linking.blocks[1] == [other]


def test_pages_of_a_chunk_and_the_cited_paragraph():
    chunk = CHUNKS_Q[0]
    pages = pagetext.split_pages(chunk["content"], pagetext.chunk_pages(chunk))
    assert [number for number, _ in pages] == [11, 12, 13]
    # without page-number lines, blocks match pages by order; otherwise the chunk stays on its first page
    assert [n for n, _ in pagetext.split_pages("甲\n\n乙", [3, 4])] == [3, 4]
    assert pagetext.split_pages("甲\n\n乙\n\n丙", [3, 4]) == [(3, "甲"), (3, "乙"), (3, "丙")]
    assert pagetext.split_pages("甲", [5]) == [(5, "甲")]
    found = pagetext.cite(chunk["content"], [11, 12, 13], ["失水率超过 1% 要在 15 分钟内报告调度中心"],
                          "设备巡检规程（试行）.pdf")
    assert found.page == 12 and found.section == "第四章 失水与补水" and found.locator == "4.2 节"
    assert found.quote == "小时失水率超过 1% 时，值班员应在 15 分钟内报告调度中心，说明失水量和补水泵运行台数。"
    assert pagetext.cite(chunk["content"], [11, 12, 13], ["完全无关的话"], "") is None
    article = pagetext.cite("# 管理规定\n\n第 3 条　失水率超过 1% 的应立即报告。\n\n第 4 条　按日汇总。", [],
                            ["超过 1% 立即报告"])
    assert article.page is None and article.locator == "第 3 条"


def test_page_text_of_the_page_a_quote_is_on():
    quote = "小时失水率超过 1% 时，值班员应在 15 分钟内报告调度中心，说明失水量和补水泵运行台数。"
    # asked for the hit's first page; the quote is on the next one
    number, blocks = pagetext.page_blocks(CHUNKS_Q, 11, [quote])
    assert number == 12 and len(blocks) == 1
    text = pagetext.page_items([{"content": b} for b in blocks], [quote], title="设备巡检规程（试行）.pdf",
                               page=number)
    assert text.section == "第四章 失水与补水" and text.page == 12
    assert [(i["kind"], i["highlight"]) for i in text.items] == [
        ("h3", False), ("h4", False), ("p", False), ("h4", False), ("p", True)]
    # chunks overlap: the same page in two chunks shows once
    twice = [*CHUNKS_Q, {"content": CHUNKS_Q[0]["content"].split("\n\n")[2], "source_locators": [{"page": 13}]}]
    assert len(pagetext.page_blocks(twice, 13, [])[1]) == 1
    # a page without a chapter heading takes the running header's
    page13 = pagetext.page_items([{"content": pagetext.page_blocks(CHUNKS_Q, 13, [])[1][0]}], [],
                                 title="设备巡检规程（试行）.pdf")
    assert page13.section == "第四章 失水与补水" and page13.items[0]["text"] == "4.3 补水与定压"


def test_change_rows():
    rows = change_rows({"added": {"objects": 2, "rules": 1}, "modified": [{"type": "rule", "key": "k",
                                                                          "summary": "修改「k」"}]})
    assert rows == [{"op": "add", "type": "object", "key": "", "title": "2 个对象", "summary": ""},
                    {"op": "add", "type": "rule", "key": "", "title": "1 条规则", "summary": ""},
                    {"op": "modify", "type": "rule", "key": "k", "title": "k", "summary": ""}]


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
    # a thing named by its number is of the object its name ends like
    assert numbered_objects(index, "三号站昨天的失水率是多少？") == ["object:换热站"]
    assert numbered_objects(index, "3 号站和 7号补水泵") == ["object:换热站", "object:补水泵"]
    assert numbered_objects(index, "11 月 29 号的失水率") == []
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


def test_a_mark_lights_one_paragraph():
    content = "第一段说失水率怎么算。\n\n第二段说超过 1% 要报告调度中心。\n\n第三段说超过 2% 要查漏。"
    # a quote longer than a paragraph (a hit's opening text): only the paragraph it starts in
    whole = page_items([{"content": content}], ["第一段说失水率怎么算。第二段说超过 1% 要报告调度中心。"])
    assert [i["highlight"] for i in whole.items] == [True, False, False]
    # each quoted paragraph once, and only those
    two = page_items([{"content": content}], ["第二段说超过 1% 要报告调度中心。", "第三段说超过 2% 要查漏。"])
    assert [i["highlight"] for i in two.items] == [False, True, True]
    # the same paragraph twice (overlapping chunks): lit once
    twice = page_items([{"content": content}, {"content": content}], ["第二段说超过 1% 要报告调度中心。"])
    assert sum(i["highlight"] for i in twice.items) == 1


def test_a_citation_rests_on_a_second_paragraph_only_when_it_copies_from_it():
    passage = ("第 3 条　失水率超过 1% 的，当班人员应立即报告调度并记录补水量。\n\n"
               "第 7 条　调度中心每月汇总各站补水量和失水率。失水率连续三日超过 1% 的换热站列为重点排查对象。")
    one = pagetext.cite(passage, [], ["已超过 1% 上报线，按规定当班人员要立即报告调度。"])
    assert one.locator == "第 3 条" and len(one.quotes) == 1
    both = pagetext.cite(passage, [], ["当班人员应立即报告调度并记录补水量；失水率连续三日超过 1% 的换热站列为重点排查对象。"])
    assert len(both.quotes) == 2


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
