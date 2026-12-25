"""自主构建遇到登记过的题（ADR-0113）：按登记的把握代答，答案写回决定清单，下一步不再问。

- 把握够取推荐项；不够取登记的最稳妥选项，记为假设；出处取登记的；
- 交回助手的入参不带平台内部的登记信息；
- 答案随这一轮合入主线的决定清单，之后同一落点再登记直接拿到答案、不出卡；
- 已定的决定随消息带给助手。

合成场景，不起真实 CLI。
"""

from __future__ import annotations

from app.services.packs import contracts
from app.services.session_host import injection, question_gate
from tests.autobuild_helpers import AutoEngine, ab_registered, ask_registered, start, wait_state  # noqa: F401

MODEL_ONLY = {"scope": {"until_node": "core.operation"}}


def _draft(title: str, name: str, confidence: float, options: list[str], *, conservative: str = "",
           sources: list[str] | None = None) -> dict:
    item = {"title": title, "background": "资料没有写明。", "target": {"kind": "scope", "name": name},
            "category": "取舍", "sources": sources or [], "recommended": options[0], "confidence": confidence,
            "options": [{"label": label, "effect": f"按{label}建"} for label in options]}
    if conservative:
        item["conservative"] = conservative
    return item


def test_repeated_registered_question_is_suspended_once(monkeypatch):
    from app.services.autobuild import decide, store

    run = {"run_id": "demo", "policy": {"advanced": {"below_threshold": "suspend"}}}
    monkeypatch.setattr(store, "update", lambda _pid, _rid, change: change(run))
    options = [{"id": "1", "label": "范围甲"}, {"id": "2", "label": "范围乙"}]
    question = {"title": "合成范围如何选择？", "options": options}
    raw = {"question": question["title"], question_gate.META_KEY: {"question_id": "q1", "confidence": 0.3}}
    for step in ("one", "two"):
        answers, _, _ = decide.record("project_alpha", "demo", [question], [raw], step)
        assert answers[question["title"]] == decide.SUSPEND_ANSWER
    assert len(run.get("suspensions", [])) == 1


def test_autobuild_answers_registered_questions_into_the_ledger(ab_registered):
    client, _workspaces, project_id, root = ab_registered
    answers: list = []
    first = _draft("促销备货要不要单列", "促销备货", 0.9, ["不单列", "单列一张表"],
                   sources=["file:resource/合成规则.docx#p:7.5"])
    second = _draft("检查项目含不含温度记录", "检查项目", 0.6, ["包含", "不包含"], conservative="不包含")
    AutoEngine.hooks["/ontology-extract-object"] = [ask_registered([first, second], into=answers)]
    # 下一步又想问同一件事：登记直接拿到答案，不出卡
    AutoEngine.hooks["/ontology-extract-operation"] = [ask_registered([first], into=answers, origin="提取操作")]
    run = start(client, project_id, **MODEL_ONLY)
    wait_state(client, project_id, run["run_id"], "completed")

    assert len(answers) == 1
    given = answers[0]["updated_input"]
    assert given["answers"] == {"促销备货要不要单列": "不单列（推荐）", "检查项目含不含温度记录": "不包含（保守）"}
    assert all(question_gate.META_KEY not in question for question in given["questions"])

    ledger = client.get(f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}/ledger").json()
    by_question = {item["question"]: item for item in ledger["items"]}
    high, low = by_question["促销备货要不要单列"], by_question["检查项目含不含温度记录"]
    assert high["confidence"] == 0.9 and high["assumption"] is False and high["chosen"] == "不单列"
    assert [anchor["label"] for anchor in high["anchors"]] == ["合成规则 §7.5"]
    assert low["confidence"] == 0.6 and low["assumption"] is True and low["chosen"] == "不包含"

    doc = contracts.for_project(root).load("blueprint").load(root)
    saved = [(item["title"], item["answer"]["option_id"], item["answer"]["by"]) for item in doc["questions"]]
    assert saved == [("促销备货要不要单列", "A", "auto"), ("检查项目含不含温度记录", "B", "auto")]
    hint = injection.decisions_hint(root)
    assert "决定 1｜促销备货｜不单列（假设）" in hint and "决定 2｜检查项目｜不包含（假设）" in hint
