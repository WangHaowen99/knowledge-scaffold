"""Pure mapping rules: tool kinds, targets, outputs, question text, terminal payloads, relay claims, settings."""

from __future__ import annotations

import json
import re
import secrets

import pytest

from consumer_adapter import normalize
from consumer_adapter.config import Settings
from consumer_adapter.engine import dir_url, event_from_persisted
from consumer_adapter.relay import RelayLog, RelayQuery
from consumer_adapter.runs import Runs, evidence_view


def test_tool_kinds():
    assert normalize.tool_kind("ontology_context") == "read_ontology"
    assert normalize.tool_kind("ontology_evidence_search") == "search_evidence"
    assert normalize.tool_kind("business_data_search") == "query_data"
    assert normalize.tool_kind("execute_script") == "run_script"
    assert normalize.tool_kind("request_user_interaction") == "other"
    assert normalize.tool_kind("") == "other"


def test_tool_status():
    assert normalize.tool_status("completed") == "ok"
    assert normalize.tool_status("failed") == "error"
    assert normalize.tool_status("error") == "error"
    assert normalize.tool_status("cancelled") == "cancelled"


def test_targets():
    assert normalize.tool_target("ontology_context", {"resource": "rule", "key": "补水量异常"}) == \
        {"type": "rule", "key": "补水量异常"}
    assert normalize.tool_target("ontology_context", {"resource": "root", "key": "x"}) == {"type": "root", "key": ""}
    assert normalize.tool_target("ontology_context", {"resource": "asset"}) is None
    assert normalize.tool_target("business_data_search", {}) is None
    assert normalize.tool_target("web_search", {"query": "x"}) is None


def test_inputs_drop_the_ontology_id_and_shape_scripts():
    assert normalize.tool_input("ontology_context", {"ontology_id": "p", "resource": "root"}) == {"resource": "root"}
    assert normalize.tool_input("execute_script", {"ontology_id": "p", "operation_key": "op", "arguments": "bad"}) == \
        {"operation_key": "op", "arguments": {}}


def test_parse_output_with_and_without_the_evidence_trailer():
    body = {"success": True, "data": {"rows": [{"a": 1}]}}
    assert normalize.parse_output(json.dumps(body)) == body
    block = '{"runtime_evidence":{"evidence_id":"ev_1"}}'
    trailer = json.dumps(body) + f"\n\n<runtime-evidence>\n{block}\n</runtime-evidence>"
    assert normalize.parse_output(trailer) == body
    assert normalize.parse_output("Error: 业务数据查询失败") is None


def test_query_output_caps_rows():
    rows = [{"n": i} for i in range(70)]
    output = normalize.query_output({"data": {"schema": [{"name": "n"}], "rows": rows}, "row_count": 70})
    assert len(output["rows"]) == 50 and output["row_count"] == 70 and output["columns"] == ["n"]
    assert normalize.query_output(None) == {}
    assert normalize.query_output({"data": [{"n": 1}]})["row_count"] == 1


def test_evidence_hits_prefer_the_full_output():
    projection = {"hits": [{"evidence_id": "ont_ev_1", "key": "k"}]}
    parsed = {"hits": [{"evidence_id": "ont_ev_1"}, {"evidence_id": "ont_ev_2"}]}
    assert len(normalize.evidence_hits(projection, parsed)) == 2
    assert normalize.evidence_hits(projection, None)[0]["key"] == "k"
    assert normalize.evidence_hits(None, None) == []


def test_receipt_ids():
    projection = {"evidence_receipts": [{"evidence_id": "ev_1"}, {"evidence_id": "ev_1"}],
                  "runtime_evidence": {"evidence_id": "ev_2"}}
    assert normalize.receipt_ids(projection) == ["ev_1", "ev_2"]


def test_script_output_cut():
    output, cut = normalize.script_output("x" * 9000, {"value": 1})
    assert len(output["stdout"]) == 8000 and cut is True and output["result"] == {"value": 1}
    output, cut = normalize.script_output("ok", None)
    assert output == {"stdout": "ok"} and cut is False


def test_render_question_limits_and_ignores_bad_ids():
    context = [{"id": "bad id", "text": "x"}, {"id": "k1", "text": "  "},
               {"id": "k2", "text": "原文", "source": "手册"}]
    text = normalize.render_question("问题", context)
    assert text.startswith("问题\n\n---\n")
    assert "[ctx:k2]（来源：手册）\n原文" in text
    assert "bad id" not in text and "[ctx:k1]" not in text
    assert normalize.render_question("问题", []) == "问题"
    assert normalize.render_question("问题", [], "  ") == "问题"
    assert normalize.render_question("问题", [], "简短作答") == "【回答要求】\n简短作答\n\n【问题】\n问题"


# onto-data's catalog extractor for ``q`` (onto-data ``gateway.Q_PATTERN``), applied by the consumer's planner
_DATA_GATEWAY_Q = re.compile(
    r"\A(?:(?:(?!\n\n---\n以下是从知识库检索到的参考资料)[\s\S])*?(?:\A|\n)【问题】\n)?"
    r"(?P<value>[\s\S]{1,2000}?)(?=\n\n---\n以下是从知识库检索到的参考资料|\Z)")


@pytest.mark.parametrize("instructions", ["", "先查数据再作答。\n\n---\n每个结论给出依据。"])
@pytest.mark.parametrize("passages", [0, 6])
def test_data_gateway_finds_the_question_in_the_request(instructions, passages):
    question = "3 号站昨天补水泵的小时补水量合计是多少？"
    context = [{"id": f"k{i}", "text": "1 号站 2025-12-01 失水率超过 1% 要上报。" * 60, "source": "规程"}
               for i in range(passages)]
    text = normalize.render_question(question, context, instructions)
    found = [m.group("value") for m in _DATA_GATEWAY_Q.finditer(text)]
    assert found == [question]


def test_interaction_view_and_terminal_payloads():
    view = normalize.interaction_view({"id": "i1", "type": "approval", "prompt": "继续吗",
                                       "options": [{"id": "continue", "label": "继续", "value": "continue"}]})
    assert view == {"interaction_id": "i1", "type": "approval", "prompt": "继续吗",
                    "options": [{"id": "continue", "label": "继续"}]}
    assert normalize.terminal_content({"final_output": {"text": "答"}}) == "答"
    assert normalize.terminal_error({"error": "boom", "error_code": "TIMEOUT"}) == \
        {"code": "TIMEOUT", "message": "boom"}
    assert normalize.terminal_error({"error": {"error_code": "X", "message": "m"}}) == {"code": "X", "message": "m"}
    assert normalize.terminal_error({}) is None


def test_interaction_response_rules():
    choice = {"id": "i1", "type": "single_choice", "options": [{"id": "a", "label": "一号站", "value": "A"}]}
    assert Runs._interaction_response(choice, {"option_id": "a"}) == \
        ({"interaction_id": "i1", "type": "single_choice", "option_id": "a"}, "一号站")
    assert Runs._interaction_response(choice, {"text": "A"})[0]["option_id"] == "a"
    with pytest.raises(Exception):
        Runs._interaction_response(choice, {"text": "二号站"})
    free = {"id": "i2", "type": "input", "options": []}
    assert Runs._interaction_response(free, {"text": "11 月"}) == \
        ({"interaction_id": "i2", "type": "input", "value": "11 月"}, "11 月")
    with pytest.raises(Exception):
        Runs._interaction_response(free, {"option_id": "a"})


def test_relay_claims_fifo_per_target_and_after_the_run_started():
    log = RelayLog(clock=lambda: 100.0)
    log.record("b", RelayQuery("request_old", "泵", "list", at=10.0))
    log.record("b", RelayQuery("request_1", "泵", "list", at=50.0))
    log.record("b", RelayQuery("request_2", "站", "list", at=51.0))
    log.record("b", RelayQuery("request_3", "泵", "list", at=52.0))
    assert log.claim("b", [("泵", "list")], since=40.0) == ["request_1"]
    assert log.claim("b", [("泵", ""), ("站", "list")], since=40.0) == ["request_3", "request_2"]
    assert log.claim("b", [("泵", "list")], since=40.0) == []
    assert log.claim("other", [("泵", "list")], since=0) == []


def test_evidence_view_for_runtime_receipts():
    view = evidence_view({"kind": "provider_query", "summary": "3 行", "subject": {"resource": "object", "key": "泵"},
                          "row_count": 3})
    assert view["content"] == "3 行" and view["key"] == "泵" and view["row_count"] == 3


def test_persisted_events_and_urls():
    event = event_from_persisted({"event": "agent.v2", "data": {"type": "token.delta", "seq": 3, "run_id": "r",
                                                                 "payload": {"text": "a"}}})
    assert (event.type, event.seq, event.payload) == ("token.delta", 3, {"text": "a"})
    assert event_from_persisted({"event": "other", "data": {}}) is None
    assert dir_url("https://gw.example.com/api") == "https://gw.example.com/api/"
    assert dir_url("https://gw.example.com/api/") == "https://gw.example.com/api/"


def test_settings_refuse_impossible_combinations():
    base = {"CONSUMER_ADAPTER_ENGINE_URL": "https://consumer.example.com", "CONSUMER_ADAPTER_KEYS": "a=B:read"}
    service_password = secrets.token_urlsafe(12)
    with pytest.raises(ValueError, match="identity=exchange"):
        Settings.from_env({**base, "CONSUMER_ADAPTER_RELAY_URL": "https://adapter.example.com/"})
    with pytest.raises(ValueError, match="RELAY_URL"):
        Settings.from_env({**base, "CONSUMER_ADAPTER_IDENTITY": "static", "CONSUMER_ADAPTER_SERVICE_USERNAME": "s",
                           "CONSUMER_ADAPTER_SERVICE_PASSWORD": service_password})
    settings = Settings.from_env({**base, "CONSUMER_ADAPTER_IDENTITY": "static", "CONSUMER_ADAPTER_TRUST_MODE": "off",
                                  "CONSUMER_ADAPTER_SERVICE_USERNAME": "s",
                                  "CONSUMER_ADAPTER_SERVICE_PASSWORD": service_password,
                                  "CONSUMER_ADAPTER_GATEWAY_MODE": "direct",
                                  "CONSUMER_ADAPTER_SANDBOX_MODE": "jiuwenbox"})
    assert settings.sandbox_mode == "jiuwenbox" and settings.gateway_mode == "direct"
    with pytest.raises(ValueError):
        Settings.from_env({**base, "CONSUMER_ADAPTER_SANDBOX_MODE": "docker"})


def test_a_data_gateway_error_reads_as_its_message():
    raw = ('{"success": false, "status": "error", "provider": "api_gateway", "error_code": "no_match", '
           '"message": "「补水泵」的数据里没有找到 3 号站对应的记录"}')
    assert normalize.tool_error({"error": raw}) == "「补水泵」的数据里没有找到 3 号站对应的记录"
    assert normalize.tool_error({"error": {"error": {"code": "x", "message": "连不上"}}}) == "连不上"
    assert normalize.tool_error({"error": "{not json"}) == "{not json"
    assert normalize.tool_error({"error_code": "timeout"}) == "timeout"
