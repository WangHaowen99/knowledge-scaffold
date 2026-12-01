"""The data gateway against the consumer's own checks (``consumer_rules.py``): catalog, planning, query."""

from __future__ import annotations

import uuid

import pytest

from conftest import PKG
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
            "operation": planned["operation"], "arguments": planned["arguments"], "page": {"limit": 100, "cursor": None}}
    resp = mapped.client.post("/v1/query", json=body,
                              headers=mapped.headers("gateway", user=None, **{"Idempotency-Key": "request_nomatch"}))
    assert resp.status_code == 404
    assert resp.json()["status"] == "failed" and resp.json()["error"]["code"] == "no_match"
    assert "9 号" in resp.json()["error"]["message"]
