"""Pure parts of the evaluation module.

Question sets, verdicts, the attribution table, Hub references and settings. All questions, answers and
attributions are synthetic.
"""

from __future__ import annotations

import secrets

import pytest
from onto_kit.errors import ApiError

from onto_hub.evaluation import cases as case_sets
from onto_hub.evaluation import results as res
from onto_hub.evaluation.config import EvalConfig
from onto_hub.evaluation.credentials import token_expiry
from onto_hub.evaluation.service import failed_count, hub_ref_of

SUGGESTIONS = """# 评测优化建议 — 2027-01-15 16:00

> 依据评测报告：reports/eval-20270115-160000-abcdef.md

## 总体判断

合成的总体判断。

## 失分归因与修订建议

| # | 用例 | 归因 | 依据 | 建议修订 | 落点 |
|---|---|---|---|---|---|
| 1 | 1、3 | A 知识缺失 | 缺规则 | 补规则 | `ontology/rule/失水率.md`（新建）、`ontology/object/管网.md` |
| 2 | 2 | B 语义模糊 | 别名不足，检索到「补水量」\\|「失水量」 | 补充别名 | — |
| 3 | 4、建议 2 | C 数据映射 | 列不存在 | 改映射 | — |
| 4 | 5 | 证据不足 | 无 | 人工复核 | — |

## 历史未处理建议（共 1 条，来自 1 个评测轮次）

### 评测轮次 abcdef（版本 1.2.0）

| # | 用例 | 归因 | 依据 | 建议修订 | 落点 |
|---|---|---|---|---|---|
| 5 | 9 | A 知识缺失 | 历史 | 历史 | — |

## 说明

- 合成说明。
"""


def test_a_question_set_imports_from_an_array_or_an_object_and_keeps_its_ids():
    second = {"question": "问 2", "groundTruth": "答 2", "execution_mode": "business_query", "case_id": "flow-02"}
    name, cases = case_sets.parse_import([{"question": "问 1", "reference": "答 1"}, second])
    assert name == case_sets.DEFAULT_NAME
    assert cases[0] == {"case_id": "q1", "question": "问 1", "reference": "答 1"}
    assert cases[1] == {"case_id": "flow-02", "question": "问 2", "reference": "答 2",
                        "execution_mode": "business_query"}
    named, again = case_sets.parse_import({"name": "合成题集", "cases": [{"question": "问 1"}]})
    assert named == "合成题集" and again == [{"case_id": "q1", "question": "问 1", "reference": ""}]
    assert case_sets.remote_cases(cases)[1] == {"question": "问 2", "reference": "答 2",
                                                 "execution_mode": "business_query"}


@pytest.mark.parametrize("raw", [
    None, [], {"cases": []}, "not a set", [{"question": ""}], [{"question": 3}], [{"reference": "答"}],
    [{"question": "问", "reference": 7}], [{"question": "问", "execution_mode": "free"}],
    [{"question": "问", "case_id": "bad id"}], [{"question": "问", "case_id": "x"}, {"question": "问", "case_id": "x"}],
    [{"question": "问" * (case_sets.MAX_QUESTION + 1)}], [{"question": "问"}] * (case_sets.MAX_CASES + 1),
    {"name": 5, "cases": [{"question": "问"}]}])
def test_bad_question_sets_are_refused_with_a_reason(raw):
    with pytest.raises(ApiError) as caught:
        case_sets.parse_import(raw)
    assert caught.value.code == "bad_request" and caught.value.message


def test_the_set_digest_changes_with_content_and_order_only():
    _, cases = case_sets.parse_import([{"question": "问 1"}, {"question": "问 2"}])
    assert case_sets.digest(cases) == case_sets.digest([dict(c) for c in cases])
    assert case_sets.digest(cases) != case_sets.digest(list(reversed(cases)))


@pytest.mark.parametrize("case, verdict, reason", [
    ({"answer": "答", "judgement": {"verdict": "pass", "reason": "一致"}}, "pass", "一致"),
    ({"answer": "答", "judgement": {"verdict": "fail", "reason": "错"},
      "override": {"verdict": "partial", "reason": "人工"}}, "partial", "人工（人工改判）"),
    ({"answer": "答", "status": "manual", "execution_verification": {"reason": "无法核实"}}, "manual", "无法核实"),
    ({"status": "judge_error", "error": {"message": "超时"}}, "error", "判分失败：超时"),
    ({"status": "execution_error", "error": {"message": "消费服务超时"}}, "error", "消费服务超时"),
    ({"status": "cancelled"}, "error", "本用例已随评测停止而取消"),
    ({"judgement": {"verdict": "pass", "reason": "没有回答"}, "status": "pending"}, "error",
     "本用例未执行（轮次已结束）"),
])
def test_verdicts_follow_the_evaluation_report(case, verdict, reason):
    assert res.verdict_of(case) == (verdict, reason)


def test_case_results_and_summary_keep_the_service_score():
    results = [res.case_result("q1", {"question": "问", "reference": "答", "answer": "长" * 3000, "status": "settled",
                                      "judgement": {"verdict": "fail", "reason": "错"}}),
               res.case_result("q2", None)]
    assert results[0]["actual"].endswith("…") and len(results[0]["actual"]) == res.ANSWER_CHARS + 1
    assert results[1] == {"case_id": "q2", "question": "", "expected": "", "actual": "", "verdict": "error",
                          "reason": res.UNREAD, "status": "unread", "verification": None}
    summary = res.summary_of(37, results)
    assert summary == {"score": 37, "total": 2, "pass": 0, "partial": 0, "fail": 1, "error": 1, "manual": 0}
    assert res.summary_of(True, results)["score"] is None and res.has_failures(summary)
    assert failed_count(summary) == 2


def test_only_the_runs_own_attribution_rows_are_read():
    rows = res.parse_suggestions(SUGGESTIONS)
    assert [row["code"] for row in rows] == ["A", "B", "C", "unknown"]
    assert rows[0]["cases"] == [1, 3]
    assert rows[0]["targets"] == ["ontology/rule/失水率.md", "ontology/object/管网.md"]
    assert rows[1]["evidence"] == "别名不足，检索到「补水量」|「失水量」" and rows[1]["targets"] == []
    # "建议 n" names a user suggestion of a feedback run, not a case
    assert rows[2]["cases"] == [4] and rows[3]["label"] == "证据不足"
    assert res.parse_suggestions("") == [] and res.parse_suggestions("# 没有失分\n\n本轮评测没有失败") == []


def test_categories_prefer_knowledge_then_data():
    rows = res.parse_suggestions(SUGGESTIONS)
    found = res.attribution_by_case(rows, ["q1", "q2", "q3", "q4", "q5"])
    assert sorted(found) == ["q1", "q2", "q3", "q4", "q5"]
    assert res.category_of(found["q1"]) == "knowledge" and res.category_of(found["q4"]) == "data"
    assert res.category_of(found["q5"]) == "usage" and res.category_of([]) == "usage"
    assert res.category_of(found["q4"] + found["q2"]) == "knowledge"
    assert res.attribution_by_case(rows, ["q1"]) == {"q1": [rows[0]]}


def test_hub_references_are_normalized_for_the_evaluation_service():
    digest = "B" * 64
    assert hub_ref_of({"ontology_id": "o", "release_id": "r", "package_digest": f"sha256:{digest}"}) == {
        "ontology_id": "o", "release_id": "r", "package_digest": digest.lower()}
    assert hub_ref_of({"ontology_id": "o", "release_id": "r", "package_digest": "short"})["package_digest"] == ""
    assert hub_ref_of({"ontology_id": "o"}) is None and hub_ref_of("o") is None


def test_settings_come_from_the_environment_and_onto_hub_settings():
    key = secrets.token_urlsafe(16)
    settings = type("Settings", (), {"state_dir": "/tmp/onto-hub-test", "swarm_token_url": "https://swarm.example.com/t",
                                     "data_url": "https://data.example.com", "consumer_url": "https://c.example.com",
                                     "consumer_key": key})()
    env = {"ONTOHUB_EVAL_URL": "https://eval.example.com", "ONTOHUB_EVAL_GATEWAY_TOKEN_ENV": "GATEWAY_KEY_FOR_TEST",
           "GATEWAY_KEY_FOR_TEST": key, "ONTOHUB_EVAL_AUTH_TOKEN_URL": "https://auth.example.com/token",
           "ONTOHUB_EVAL_AUTH_CLIENT_SECRET": key, "ONTOHUB_EVAL_POLL_S": "5"}
    config = EvalConfig.from_env(env, settings)
    assert config.missing() == []
    assert (config.gateway_url, config.gateway_token, config.consumer_key) == ("https://data.example.com", key, key)
    assert (config.state_dir, config.poll_s, config.auth_client_id) == ("/tmp/onto-hub-test", 5.0, "onto-hub")
    assert key not in repr(config)
    assert EvalConfig.from_env({}, None).missing()[0] == "ONTOHUB_EVAL_URL"
    for bad in ({"ONTOHUB_EVAL_POLL_S": "soon"}, {"ONTOHUB_EVAL_POLL_S": "-1"}, {"ONTOHUB_EVAL_CONCURRENCY": "17"}):
        with pytest.raises(ValueError):
            EvalConfig.from_env(bad, None)


def test_token_expiry_is_read_only_for_scheduling():
    from onto_kit.testing import TokenMinter

    token = TokenMinter().mint(audience="ks-auth", ttl=600, now=1_000)
    assert token_expiry(token) == 1_600
    assert token_expiry("opaque") == 0 and token_expiry("a.!!!.c") == 0
