"""The data gateway against the consumer's own checks (``consumer_rules.py``): catalog, planning, query."""

from __future__ import annotations

import uuid

import pytest

from conftest import PKG, add_connector, run_auto
from consumer_rules import Refused, check_catalog, check_query, plan, project, requested_fields

PROFILE = f"{PKG}@1.3.0"


def _catalog(env):
    resp = env.client.get("/v1/catalog", params={"profile": PROFILE}, headers=env.headers("gateway", user=None))
    assert resp.status_code == 200, resp.text
    return check_catalog(resp.json(), PROFILE)


def _fields(env, resource: str) -> tuple[list[str], list[str]]:
    resp = env.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping/object-data-mappings.json",
                          headers=env.headers("hub", user=None))
    assert resp.status_code == 200, resp.text
    entry = resp.json()["objects"][resource]
    assert entry["resource"] == resource and entry["provider_alias"] == "data"
    return list(entry["fields"]), list(entry["primary_key"])


def _ask(env, resource: str, question: str, *, max_rows: int = 100):
    catalog = _catalog(env)
    field_keys, primary_key = _fields(env, resource)
    requested = requested_fields(field_keys, question)
    planned = plan(catalog, resource, requested, field_keys, question, max_rows)
    request_id = "request_" + uuid.uuid4().hex[:16]
    body = {"protocol_version": "1.0", "request_id": request_id, "profile": PROFILE,
            "catalog_revision": planned["revision"], "resource": planned["resource"],
            "operation": planned["operation"], "arguments": planned["arguments"],
            "page": {"limit": planned["max_rows"], "cursor": None}}
    resp = env.client.post("/v1/query", json=body,
                           headers=env.headers("gateway", user=None, **{"Idempotency-Key": request_id}))
    data = check_query(resp.status_code, resp.json(), request_id=request_id, revision=planned["revision"],
                       max_rows=max_rows)
    return project(data, primary_key, requested), resp.json(), request_id


def test_catalog_shape_matches_planner(mapped):
    catalog = _catalog(mapped)
    assert catalog["revision"] == "r1"
    by_id = {r["id"]: r for r in catalog["resources"]}
    assert set(by_id) == {"补水泵", "一次网", "换热站", "补水箱", "定压点", "调度中心"}
    for resource in catalog["resources"]:
        assert [op["id"] for op in resource["operations"]] == ["query"]
        op = resource["operations"][0]
        assert op["input_schema"]["required"] == ["q"]
        assert all(isinstance(f, str) for f in op["output_fields"])
        field_keys, _ = _fields(mapped, resource["id"])
        assert op["output_fields"] == field_keys
    assert "值班电话" not in by_id["调度中心"]["operations"][0]["output_fields"]


@pytest.mark.parametrize("question,resource,expect", [
    ("3 号站 2026-11-29 10 点 补水泵 小时补水量", "补水泵", {"P-07": 6.2, "P-08": 0.0, "P-09": 6.4}),
    ("P-07 的运行状态和运行频率", "补水泵", None),
    ("一次网 S03 11 月 29 日 循环水量", "一次网", None),
])
def test_planned_queries_pass_consumer_checks(mapped, question, resource, expect):
    data, payload, _ = _ask(mapped, resource, question)
    assert payload["metadata"]["row_count"] == len(payload["data"]["rows"])
    assert data["rows"], payload
    if expect is not None:
        got = {r["泵编号"]: r["小时补水量"] for r in data["rows"]}
        assert got == expect
        assert "3 号站" in payload["metadata"]["filters"] and "11-29 10:00" in payload["metadata"]["filters"]


def test_identity_value_filters_to_one_pump(mapped):
    data, payload, _ = _ask(mapped, "补水泵", "P-07 的运行状态和运行频率")
    assert {r["泵编号"] for r in data["rows"]} == {"P-07"}
    assert payload["metadata"]["filters"].startswith("泵编号 = P-07")


def test_sum_per_hour(mapped):
    data, payload, _ = _ask(mapped, "补水泵", "3 号站 11 月 29 日每小时小时补水量合计")
    sums = [r["小时补水量"] for r in data["rows"]]
    assert sums == [pytest.approx(15.6), pytest.approx(12.6)]
    assert "合计" in payload["metadata"]["filters"]


def test_state_word_inside_field_name_is_not_a_filter(mapped):
    _, payload, _ = _ask(mapped, "补水泵", "3 号站 运行状态")
    assert "运行状态 =" not in payload["metadata"]["filters"]
    _, payload, _ = _ask(mapped, "补水泵", "3 号站 停止 的泵 运行状态")
    assert "运行状态 = 停止" in payload["metadata"]["filters"]


def test_revision_mismatch_keeps_protocol_shape(mapped):
    request_id = "request_x"
    body = {"protocol_version": "1.0", "request_id": request_id, "profile": PROFILE, "catalog_revision": "r0",
            "resource": "补水泵", "operation": "query", "arguments": {"q": "补水泵 型号"}, "page": {"limit": 10}}
    resp = mapped.client.post("/v1/query", json=body, headers=mapped.headers("gateway", user=None))
    assert resp.status_code == 409
    assert resp.json()["status"] == "failed" and resp.json()["request_id"] == request_id
    with pytest.raises(Refused) as info:
        check_query(resp.status_code, resp.json(), request_id=request_id, revision="r0", max_rows=10)
    assert info.value.code == "revision_mismatch"


def test_bad_arguments_and_unknown_resource(mapped):
    base = {"protocol_version": "1.0", "request_id": "r1", "profile": PROFILE, "catalog_revision": "r1",
            "operation": "query", "page": {"limit": 10}}
    resp = mapped.client.post("/v1/query", json={**base, "resource": "补水泵", "arguments": {}},
                              headers=mapped.headers("gateway", user=None))
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_arguments"
    resp = mapped.client.post("/v1/query", json={**base, "resource": "不存在", "arguments": {"q": "x"}},
                              headers=mapped.headers("gateway", user=None))
    assert resp.status_code == 404 and resp.json()["protocol_version"] == "1.0"


def test_truncation_and_cursor(mapped):
    data, payload, _ = _ask(mapped, "补水泵", "补水泵 小时补水量", max_rows=3)
    assert len(data["rows"]) == 3
    assert payload["page"] == {"truncated": True, "next_cursor": "o:3"}


def test_gateway_key_only(mapped):
    resp = mapped.client.get("/v1/catalog", params={"profile": PROFILE}, headers=mapped.headers())
    assert resp.status_code == 403
    resp = mapped.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=mapped.headers("gateway"))
    assert resp.status_code == 403
    assert mapped.client.get("/v1/health").json()["protocol_version"] == "1.0"


def test_query_log_records_statement_and_conditions(mapped):
    _, payload, request_id = _ask(mapped, "补水泵", "3 号站 2026-11-29 10 点 补水泵 小时补水量")
    resp = mapped.client.get("/v1/queries", params={"request_id": request_id}, headers=mapped.headers("hub", user=None))
    assert resp.status_code == 200
    [entry] = resp.json()
    assert entry["query_id"] == payload["metadata"]["query_id"]
    assert entry["statements"][0]["language"] == "sql" and "makeup_flow" in entry["statements"][0]["text"]
    assert entry["account"] == "readonly" and entry["row_count"] == 3
    assert entry["q"].startswith("3 号站") and "3 号站" in entry["filters"]
    one = mapped.client.get(f"/v1/queries/{entry['query_id']}", headers=mapped.headers("hub", user=None))
    assert one.json()["query_id"] == entry["query_id"]
    hidden = mapped.client.get(f"/v1/queries/{entry['query_id']}", headers=mapped.headers(user="u-builder"))
    assert hidden.status_code == 404


def test_chinese_station_number_filters_like_digits(mapped):
    digits, _, _ = _ask(mapped, "补水泵", "3 号站 11 月 29 日小时补水量合计")
    chinese, payload, _ = _ask(mapped, "补水泵", "三号站 11 月 29 日小时补水量合计")
    assert chinese["rows"] == digits["rows"] and chinese["rows"]
    assert "3 号站" in payload["metadata"]["filters"]


def test_a_numbered_station_that_is_not_there_is_reported_not_dropped(mapped):
    catalog = _catalog(mapped)
    field_keys, _ = _fields(mapped, "补水泵")
    question = "9 号站 11 月 29 日小时补水量合计"
    planned = plan(catalog, "补水泵", requested_fields(field_keys, question), field_keys, question, 100)
    body = {"protocol_version": "1.0", "request_id": "request_nomatch", "profile": PROFILE,
            "catalog_revision": planned["revision"], "resource": planned["resource"],
            "operation": planned["operation"], "arguments": planned["arguments"],
            "page": {"limit": 100, "cursor": None}}
    resp = mapped.client.post("/v1/query", json=body,
                              headers=mapped.headers("gateway", user=None, **{"Idempotency-Key": "request_nomatch"}))
    assert resp.status_code == 404
    assert resp.json()["status"] == "failed" and resp.json()["error"]["code"] == "no_match"
    assert "9 号" in resp.json()["error"]["message"]


def test_a_station_the_mapping_cannot_reach_yet_says_what_to_configure(env):
    env.connector_id = add_connector(env)
    assert run_auto(env, objects=["补水泵", "一次网"])[-1][1]["ok"]  # 换热站 left out
    catalog = _catalog(env)
    field_keys, _ = _fields(env, "补水泵")
    question = "3 号站 11 月 29 日小时补水量合计"
    planned = plan(catalog, "补水泵", requested_fields(field_keys, question), field_keys, question, 100)
    body = {"protocol_version": "1.0", "request_id": "request_unmapped", "profile": PROFILE,
            "catalog_revision": planned["revision"], "resource": planned["resource"],
            "operation": planned["operation"], "arguments": planned["arguments"],
            "page": {"limit": 100, "cursor": None}}
    resp = env.client.post("/v1/query", json=body,
                           headers=env.headers("gateway", user=None, **{"Idempotency-Key": "request_unmapped"}))
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "no_match"
    assert resp.json()["error"]["message"] == ("按3 号站查「补水泵」要经过「换热站」，「换热站」还没配好数据；"
                                               "先在本体包的数据源里配上再查")


def _request(question: str, instructions: str = "", passages: tuple[str, ...] = ()) -> str:
    """The user message the consumer plans from: consumer-adapter's ``normalize.render_question`` layout."""
    head = f"【回答要求】\n{instructions}\n\n【问题】\n{question}" if instructions else question
    if not passages:
        return head
    lead = "以下是从知识库检索到的参考资料。回答用到某一段时，在相关句子末尾写上它的编号，例如 [ctx:k1]；没用到的不要写，也不要编造编号。"
    parts = [head, "", "---", lead]
    for index, text in enumerate(passages, 1):
        parts.extend(["", f"[ctx:k{index}]（来源：调度规程）", text])
    return "\n".join(parts)


# knowledge-base passages name other stations and dates; with them the request runs past 2000 characters
PASSAGES = tuple(f"第 {n} 条：1 号站 2025-12-0{n} 失水率超过 1% 时 15 分钟内上报调度中心，【问题】\n补水量以流量计为准。" * 12
                 for n in range(1, 4))
QUESTION = "3 号站 2026-11-29 10 点 补水泵 小时补水量"


@pytest.mark.parametrize("message", [
    QUESTION,
    _request(QUESTION, instructions="先查数据再作答。\n\n---\n每个结论给出依据。"),
    _request(QUESTION, instructions="先查数据再作答。", passages=PASSAGES),
    _request(QUESTION, passages=PASSAGES),
    _request(f"【问题】\n{QUESTION}"),
], ids=["bare", "instructions", "instructions+passages", "passages", "marker-typed-by-user"])
def test_q_is_the_question_out_of_the_rendered_request(mapped, message):
    catalog = _catalog(mapped)
    field_keys, _ = _fields(mapped, "补水泵")
    planned = plan(catalog, "补水泵", requested_fields(field_keys, message), field_keys, message)
    assert planned["arguments"] == {"q": QUESTION}


def test_a_question_over_the_limit_is_still_refused(mapped):
    catalog = _catalog(mapped)
    field_keys, _ = _fields(mapped, "补水泵")
    message = _request("小时补水量" + "很" * 2000, instructions="先查数据再作答。", passages=PASSAGES)
    with pytest.raises(Refused) as info:
        plan(catalog, "补水泵", requested_fields(field_keys, message), field_keys, message)
    assert info.value.code == "MISSING_ARGUMENTS"


def test_passages_do_not_change_the_conditions(mapped):
    bare, _, _ = _ask(mapped, "补水泵", QUESTION)
    message = _request(QUESTION, instructions="先查数据再作答。", passages=PASSAGES)
    assert len(message) > 2000
    rendered, payload, _ = _ask(mapped, "补水泵", message)
    assert rendered["rows"] == bare["rows"] and rendered["rows"]
    assert "3 号站" in payload["metadata"]["filters"] and "1 号站" not in payload["metadata"]["filters"]


def test_a_total_still_answers_every_field_the_request_names(mapped):
    # the passages name 型号、运行状态、额定流量, so the consumer asks for them too and checks the schema has them
    passages = ("补水泵按型号登记，运行状态每班巡检，额定流量见铭牌。" + "补水量以流量计为准。" * 120,)
    message = _request("3 号站 11 月 29 日小时补水量合计", instructions="先查数据再作答。", passages=passages)
    field_keys, _ = _fields(mapped, "补水泵")
    assert {"型号", "运行状态", "额定流量", "小时补水量"} <= set(requested_fields(field_keys, message))
    hourly, _, _ = _ask(mapped, "补水泵", "3 号站 11 月 29 日每小时小时补水量合计")
    data, payload, _ = _ask(mapped, "补水泵", message)
    [row] = data["rows"]
    assert row["小时补水量"] == pytest.approx(sum(r["小时补水量"] for r in hourly["rows"]))
    assert row["型号"] is None and row["运行状态"] is None and row["额定流量"] is None
    assert "小时补水量合计" in payload["metadata"]["filters"]


def test_a_total_totals_the_numbers_named_or_else_all_of_them(mapped):
    _, payload, _ = _ask(mapped, "补水泵", "3 号站 11 月 29 日 小时补水量 运行频率 汇总")
    [row] = payload["data"]["rows"]
    assert row["小时补水量"] is not None and row["运行频率"] is not None and row["额定流量"] is None
    _, payload, _ = _ask(mapped, "补水泵", "3 号站 11 月 29 日补水泵 型号 合计")
    [row] = payload["data"]["rows"]
    numbers = [f["name"] for f in payload["data"]["schema"] if f["type"] == "number"]
    assert numbers and all(row[name] is not None for name in numbers) and row["型号"] is None
