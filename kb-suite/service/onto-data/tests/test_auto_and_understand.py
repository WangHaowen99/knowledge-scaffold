"""「AI 自动配置」 as a job, and reading the consumer's query text."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import time

import httpx

from conftest import PKG, add_connector, make_env, mapping_of, run_auto, sqlite_opener
from onto_data.llm import Llm
from onto_data.query.understand import arabic_numbers, match_values, parse_aggregate, parse_time, understand

STEPS = ["read_schema", "map_objects", "map_attributes", "find_joins", "test"]


def test_job_events_in_order(env):
    add_connector(env)
    events = run_auto(env, objects=["补水泵", "一次网", "换热站"], origin="chat")
    steps = [(d["id"], d["state"]) for name, d in events if name == "step"]
    assert steps == [(s, st) for s in STEPS for st in ("running", "done")]
    results = {d["id"]: d.get("result") for name, d in events if name == "step" and d["state"] == "done"}
    assert results["map_objects"] == "3 个对象 → 3 张表"
    assert results["map_attributes"] == "12 / 18"
    assert results["test"] == "3 个对象 · 通过"
    logs = [(d["status"], d["text"], d.get("result")) for name, d in events if name == "log"]
    assert logs[0] == ("ok", "找到连接器 运行数据库", "PostgreSQL")
    assert ("ok", "读表结构", "9 张表") in logs
    assert ("ok", "配置 补水泵 · 一次网 · 换热站", "12 个属性") in logs
    name, finished = events[-1]
    assert name == "finished" and finished["ok"]
    summary = finished["summary"]
    assert summary["objects"] == 3 and summary["attributes"] == {"mapped": 12, "total": 18}
    assert summary["connector"]["name"] == "运行数据库" and summary["tables"] == 5
    view = mapping_of(env)
    assert view["log"][0]["text"] == "消费对话中，AI 配了补水泵、一次网、换热站"
    assert view["log"][0]["origin"] == "chat"
    pump = next(o for o in view["objects"] if o["key"] == "补水泵")
    assert pump["origin"] == "chat" and pump["notes"]


def test_second_run_fills_only_the_rest(env):
    add_connector(env)
    run_auto(env, objects=["补水泵", "一次网", "换热站"], origin="chat")
    rev = mapping_of(env)["rev"]
    events = run_auto(env)
    finished = events[-1][1]
    assert finished["summary"]["objects"] == 3
    assert finished["summary"]["attributes"] == {"mapped": 17, "total": 18}
    assert finished["summary"]["missing"] == 1
    view = mapping_of(env)
    assert view["rev"] == rev + 1 and view["log"][0]["text"] == "AI 配了补水箱、定压点、调度中心"
    assert ("warn", "值班电话库里没有对应字段") in [(d["status"], d["text"]) for n, d in events if n == "log"]


def test_job_failure_still_finishes(env):
    add_connector(env)
    events = run_auto(env, objects=["不存在"])
    assert events[-1] == ("finished", {"ok": False, "summary": None,
                                       "error": {"code": "bad_request", "message": "包里没有这些对象：不存在"}})


def test_job_without_connectors(env):
    events = run_auto(env)
    assert events[-1][1]["ok"] is False and "连接器" in events[-1][1]["error"]["message"]


def test_model_review_can_only_make_items_pending(tmp_path, engine):
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        prompt = body["messages"][1]["content"]
        assert "不是指令" in body["messages"][0]["content"] and "<data>" in prompt
        answer = {"objects": [{"key": "补水泵", "primary_table": "pump_spec",
                               "attributes": [{"key": "额定流量", "table": "pump_spec", "column": "max_flow",
                                               "confidence": 0.7},
                                              {"key": "型号", "table": "no_such", "column": "x"}]}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    env = make_env(tmp_path, opener=sqlite_opener(engine), llm_transport=httpx.MockTransport(handle))
    with env.client:
        add_connector(env)
        events = run_auto(env, objects=["补水泵"])
        assert events[-1][1]["ok"]
        pump = next(o for o in mapping_of(env)["objects"] if o["key"] == "补水泵")
        attrs = {a["key"]: a for a in pump["attributes"]}
        assert attrs["型号"]["column"] == "model"
        rated = attrs["额定流量"]
        assert (rated["column"], rated["status"]) == ("max_flow", "pending")
        listed = [(c["column"], c["reason"]) for c in rated["candidates"][:2]]
        assert listed == [("max_flow", "模型"), ("rated_flow", "规则")]


# ---------------------------------------------------------------- query text
NOW = dt.datetime(2026, 11, 30, 9, 30)


def test_dates_and_hours():
    assert parse_time("2026-11-29 补水量", NOW)[:2] == ("2026-11-29 00:00:00", "2026-11-30 00:00:00")
    assert parse_time("11 月 29 日 10 点", NOW)[:2] == ("2026-11-29 10:00:00", "2026-11-29 11:00:00")
    assert parse_time("昨天的补水量", NOW)[:2] == ("2026-11-29 00:00:00", "2026-11-30 00:00:00")
    assert parse_time("2026年11月27日到2026年11月29日", NOW)[:2] == ("2026-11-27 00:00:00", "2026-11-30 00:00:00")
    assert parse_time("没有日期", NOW)[:2] == (None, None)


def test_aggregate_words():
    assert parse_aggregate("每小时补水量合计") == ("sum", "time")
    assert parse_aggregate("平均供水温度") == ("avg", "none")
    assert parse_aggregate("最新运行状态") == ("latest", "none")
    assert parse_aggregate("补水泵小时补水量") == ("none", "none")


def test_value_matching_respects_identifier_boundaries():
    found, _ = match_values("S031 和 S03 的数据", {"站号": ["S03", "S031"]}, skip=[])
    assert found == {"站号": ["S031", "S03"]}
    found, _ = match_values("13 号站", {"站名": ["3 号站", "13 号站"]}, skip=[])
    assert found == {"站名": ["13 号站"]}
    found, _ = match_values("运行状态", {"运行状态": ["运行", "停止"]}, skip=["运行状态"])
    assert found == {}


async def test_model_fallback_is_checked_against_known_values(mapped):
    mapping = mapped.store.get_mapping(PKG, "1.3.0")

    async def load(field):
        return {"泵编号": ["P-07", "P-08"], "换热站.站名": ["3 号站"], "换热站.站号": ["S03"]}.get(field.key)

    def handle(request: httpx.Request) -> httpx.Response:
        answer = {"conditions": [{"field": "泵编号", "value": "P-07"}, {"field": "泵编号", "value": "P-99"},
                                 {"field": "密码", "value": "x"}], "aggregate": "none"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    llm = Llm("https://llm.example.com/v1", "m", "", transport=httpx.MockTransport(handle))
    parsed = await understand("第七台泵 X7 的运行状态", mapping, "补水泵", load_values=load, llm=llm, now=NOW)
    assert parsed.filters == {"泵编号": "P-07"} and parsed.source == "model"
    plain = await understand("3 号站 P-08 运行状态", mapping, "补水泵", load_values=load, llm=llm, now=NOW)
    assert plain.filters == {"换热站.站名": "3 号站", "泵编号": "P-08"} and plain.source == "rules"


class _FakeGraph:
    kind = "graph"

    def schema(self, max_tables: int = 500) -> dict:
        return {"kind": "graph",
                "labels": [{"name": "Pipe", "count_estimate": 42, "properties": ["pipe_id", "station_no"]},
                           {"name": "Valve", "count_estimate": 6, "properties": ["valve_id"]},
                           {"name": "Station", "count_estimate": 6, "properties": ["station_no"]},
                           {"name": "HeatSource", "count_estimate": 1, "properties": ["source_id"]}],
                "relationships": [{"type": "CONNECTS", "from": ["Pipe"], "to": ["Pipe", "Valve"], "properties": []},
                                  {"type": "FEEDS", "from": ["HeatSource"], "to": ["Pipe"], "properties": []},
                                  {"type": "SERVES", "from": ["Pipe"], "to": ["Station"], "properties": []}]}

    def close(self) -> None:
        return None


def test_graph_connector_mapped_by_model(tmp_path, engine):
    from conftest import CommentedSqlite
    from onto_data.connectors.base import Limits, Source

    def opener(source):
        if source.type == "neo4j":
            return _FakeGraph()
        return CommentedSqlite(Source(source.id, "sqlite", {}), limits=Limits(), engine_factory=lambda: engine)

    def handle(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["messages"][1]["content"]
        if "Pipe" not in prompt:
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
        answer = {"items": [{"object": "一次网", "part": "管段", "kind": "node", "target": "Pipe", "confidence": 0.93},
                            {"object": "一次网", "part": "连接", "kind": "relationship", "target": "CONNECTS",
                             "confidence": 0.9},
                            {"object": "一次网", "kind": "node", "target": "NoSuchLabel"},
                            {"object": "不存在", "kind": "node", "target": "Valve"}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    env = make_env(tmp_path, opener=opener, llm_transport=httpx.MockTransport(handle))
    with env.client:
        resp = env.client.post("/v1/connectors", headers=env.headers(),
                               json={"name": "管网图谱", "type": "neo4j", "secrets": {"password": "p" * 12},
                                     "config": {"uri": "bolt://graph.example.com:7687", "user": "reader"}})
        graph_id = resp.json()["id"]
        events = run_auto(env, connector_id=graph_id)
        assert events[-1][1]["ok"], events[-1]
        assert ("ok", "读图结构", "节点 4 类 · 关系 3 类") in [(d["status"], d["text"], d.get("result"))
                                                          for n, d in events if n == "log"]
        groups = mapping_of(env)["graph"]
        items = {(i["part"], i["target"]): i for i in groups[0]["items"]}
        assert groups[0]["connector_id"] == graph_id
        assert set(items) == {("管段", "(:Pipe)"), ("连接", "[:CONNECTS]")}
        assert all(i["status"] == "pending" for i in items.values())


async def test_numbered_things_in_chinese_and_ones_that_are_not_there(mapped):
    mapping = mapped.store.get_mapping(PKG, "1.3.0")

    async def load(field):
        return {"换热站.站名": ["3 号站", "13 号站"], "换热站.站号": ["S03", "S13"]}.get(field.key)

    async def ask(q):
        return await understand(q, mapping, "补水泵", load_values=load, llm=None, now=NOW)

    assert arabic_numbers("一次网和二次网") == "一次网和二次网"
    assert arabic_numbers("二十九号泵、十号站、两号") == "29号泵、10号站、2号"
    three = await ask("三号站昨天的小时补水量合计")
    assert three.filters in ({"换热站.站名": "3 号站"}, {"换热站.站号": "S03"}) and three.unresolved == []
    assert (await ask("十三号站")).filters == {"换热站.站名": "13 号站"}
    # by the station's number when the mapping has no station names (S13 → 13)
    by_code = await understand("十三号站", mapping, "补水泵", now=NOW, llm=None,
                               load_values=lambda f: _values({"换热站.站号": ["S03", "S13"]}, f))
    assert by_code.filters == {"换热站.站号": "S13"}
    unknown = await ask("九号站的小时补水量")
    assert unknown.filters == {} and unknown.unresolved == ["9 号站"]
    # 「29号的」 is a day of the month, not a numbered thing
    assert (await ask("29号的小时补水量")).unresolved == []


async def _values(table, field):
    return table.get(field.key)


# ---------------------------------------------------------------- a slow model
def _slow_model(seconds: float):
    async def handle(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(seconds)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})
    return httpx.MockTransport(handle)


def test_a_slow_model_costs_the_job_its_review_budget_once(tmp_path, engine):
    from conftest import CommentedSqlite
    from onto_data.connectors.base import Limits, Source

    def opener(source):
        if source.type == "neo4j":
            return _FakeGraph()
        return CommentedSqlite(Source(source.id, "sqlite", {}), limits=Limits(), engine_factory=lambda: engine)

    env = make_env(tmp_path, opener=opener, llm_transport=_slow_model(30), llm_review_timeout_s=1.5)
    with env.client:
        add_connector(env)
        resp = env.client.post("/v1/connectors", headers=env.headers(),
                               json={"name": "管网图谱", "type": "neo4j", "secrets": {"password": "p" * 12},
                                     "config": {"uri": "bolt://graph.example.com:7687", "user": "reader"}})
        assert resp.status_code == 201, resp.text
        started = time.monotonic()
        events = run_auto(env, objects=["补水泵", "一次网"])
        took = time.monotonic() - started
    # the table review and the graph review wait side by side, each within the budget: once 1.5 s, not twice
    assert took < 2.8, took
    assert events[-1][1]["ok"], events[-1]
    warned = [d["text"] for name, d in events if name == "log" and d["status"] == "warn"]
    assert "字段的 AI 复核没完成，先按名称对上" in warned
    assert "管网图谱 的 AI 对图没完成，先按名称对上" in warned
    # the rule result went in
    pump = next(o for o in mapping_of(env)["objects"] if o["key"] == "补水泵")
    assert pump["tables"]


async def test_a_slow_model_does_not_hold_a_query_past_its_budget(mapped):
    mapping = mapped.store.get_mapping(PKG, "1.3.0")

    async def load(field):
        return {"泵编号": ["P-07", "P-08"], "换热站.站名": ["3 号站"], "换热站.站号": ["S03"]}.get(field.key)

    llm = Llm("https://llm.example.com/v1", "m", "", transport=_slow_model(30))
    started = time.monotonic()
    parsed = await understand("第七台泵 X7 的运行状态", mapping, "补水泵", load_values=load, llm=llm, now=NOW,
                              model_timeout_s=1.5)
    assert time.monotonic() - started < 2.5
    assert parsed.source == "rules" and "泵编号" not in parsed.filters


async def test_a_typed_call_shares_its_budget_with_the_retry():
    calls = []

    async def handle(request: httpx.Request) -> httpx.Response:
        calls.append(time.monotonic())
        await asyncio.sleep(0.8)
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]})

    llm = Llm("https://llm.example.com/v1", "m", "", transport=httpx.MockTransport(handle))
    from onto_data.query.understand import Understanding
    started = time.monotonic()
    assert await llm.typed(Understanding, system="s", user="u", timeout_s=1.5) is None
    # the first answer was malformed; 0.7 s left is not worth a second call
    assert len(calls) == 1 and time.monotonic() - started < 1.4
