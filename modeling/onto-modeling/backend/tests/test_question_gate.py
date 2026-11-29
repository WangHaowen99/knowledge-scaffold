"""提问门槛（ADR-0113）：建模命令运行中的决策卡，每题都要先在决定清单里登记。

- 没登记、登记号对不上、问题文字或选项和登记的不一样 → 退回给助手，说明先登记；
- 答过的题不出卡，答案直接交回；没答的照常出卡，小标题位置显示登记时写的背景；
- 用户回答、自主构建代答后答案写回清单（代答用登记的把握）；交回引擎的入参不带平台内部的登记信息；
- 不在命令里（没有执行记录）的提问、主线五步以外的命令（场景模拟、插件包的命令）不设门槛；
- 待处理：清单里没答的问题带着步骤名、选项改动出现；正在对话里问的那一题不重复列；
- 已定的决定随消息带给助手。

合成场景，不起真实模型。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.main import app
from app.routers import sessions as session_routes
from app.services import agent_sessions, auth, streams
from app.services.agent_sessions import Session, SessionManager
from app.services.autobuild import decide
from app.services.packs import contracts
from app.services.session_host import injection, question_gate
from app.services.workspace import WorkspaceManager

OBJECT = """# 对象描述
合成门店

# 对象属性清单
| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |
| --- | --- | --- | --- | --- | --- | --- |
| 门店编号 | store_id | 编号 | 是 | 字符串 | | |
| 月销售额 | month_sales | 每天销售额加总 | 否 | 数字 | | |

# 关联对象
无
"""


def _draft(title: str = "门店月销售额要建成指标，还是留作门店的属性？", category: str = "取舍") -> dict:
    return {"title": title, "background": "资料只写了怎么算，没写在哪里用。",
            "target": {"kind": "attribute", "name": "门店", "attribute": "月销售额"}, "category": category,
            "sources": ["resource/补货管理办法.docx#p:3"],
            "options": [{"label": "建成指标", "effect": "删掉这个属性，新建一个指标"},
                        {"label": "留作属性", "effect": "属性加派生标签，公式不变"}],
            "recommended": "建成指标", "confidence": 0.9}


@pytest.fixture()
def api(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "BACKUP_INTERVAL_HOURS", 0)
    workspaces = WorkspaceManager(tmp_path / "data", Path(config.ASSETS_DIR))
    monkeypatch.setattr(deps, "workspaces", workspaces)
    monkeypatch.setattr(auth, "ENABLED", False)
    monkeypatch.setattr(agent_sessions, "_policy_responder", None)
    # 合成会话的执行记录不落盘：按主线五步之一处理（哪些节点过门槛见 test_only_main_modeling_steps_are_gated）
    monkeypatch.setattr(question_gate, "applies_to", lambda record: True)
    manager = SessionManager()
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(session_routes, "manager", manager)
    streams.reset_all()
    with TestClient(app) as client:
        project_id = client.post("/api/v1/projects", json={"name": "提问门槛", "goal": "合成场景：门店补货"}).json()["id"]
        root = workspaces.project_root(project_id)
        (root / "ontology" / "object").mkdir(parents=True, exist_ok=True)
        (root / "ontology" / "object" / "门店.md").write_text(OBJECT, encoding="utf-8")
        yield client, manager, project_id, root
    streams.reset_all()


def _ledger(root: Path):
    return contracts.for_project(root).load("decisions")


def _register(root: Path, *items: dict) -> list:
    results, failed = _ledger(root).register(root, {"origin": "提取对象", "questions": list(items)})
    assert not failed, results
    return results


def _session(manager: SessionManager, project_id: str, root: Path, exec_id: str | None = "exec_demo") -> Session:
    session = Session(id="session_demo", project_id=project_id, cwd=root, exec_id=exec_id)
    manager._sessions[project_id] = session
    return session


def _answer(client, project_id: str, session: Session, question_id: str, body: dict) -> None:
    base = f"/api/v1/projects/{project_id}/conversations/{session.conversation_id}"
    answered = client.post(f"{base}/questions/{question_id}/answer", json=body)
    assert answered.status_code == 200, answered.text


def _ask(client, manager, session, tool_input):
    pending = client.portal.start_task_soon(manager._request_permission, session, "AskUserQuestion", tool_input,
                                            None, None)
    deadline = time.time() + 5
    while not session.pending_permissions and not pending.done() and time.time() < deadline:
        time.sleep(0.02)
    return pending


def test_unregistered_card_goes_back_with_how_to_register(api):
    client, manager, project_id, root = api
    session = _session(manager, project_id, root)
    plain = {"questions": [{"question": "要不要建补货单？", "options": [{"label": "要"}, {"label": "不要"}]}]}
    decision = _ask(client, manager, session, plain).result(timeout=5)
    assert decision["behavior"] == "deny" and "没有登记号" in decision["message"]
    assert "blueprint.py ask" in decision["message"] and not session.pending_permissions
    card = json.loads(json.dumps(_register(root, _draft())[0][2]))
    for broken, reason in [({**card, "header": "决定 9"}, "决定 9不在决定清单里"),
                           ({**card, "question": "换个说法"}, "问题文字要和登记时一样"),
                           ({**card, "options": card["options"][:1] + [{"label": "删掉"}]}, "选项要和登记时一样")]:
        decision = _ask(client, manager, session, {"questions": [broken]}).result(timeout=5)
        assert decision["behavior"] == "deny" and reason in decision["message"], decision


def test_registered_card_is_asked_and_the_answer_lands_in_the_ledger(api):
    client, manager, project_id, root = api
    session = _session(manager, project_id, root)
    card = _register(root, _draft())[0][2]
    tool_input = {"questions": [card]}
    pending = _ask(client, manager, session, tool_input)
    request = next(iter(session.pending_permissions.values()))
    shown = request.questions[0]
    # 小标题位置显示登记的背景，不显示登记号；推荐项带标记
    assert shown["background_md"] == "资料只写了怎么算，没写在哪里用。"
    assert [option["label"] for option in shown["options"][:2]] == ["建成指标（推荐）", "留作属性"]
    assert shown["options"][0]["recommended"] and shown["options"][0]["consequence"] == "删掉这个属性，新建一个指标"
    # 正在问的这一题，待处理里只列一项（不重复列清单里的）
    inbox = client.get(f"/api/v1/projects/{project_id}/inbox").json()["items"]
    assert [item["title"] for item in inbox if item["kind"] == "decision"] == [card["question"]]
    _answer(client, project_id, session, shown["question_id"], {"option_id": shown["options"][1]["id"]})
    decision = pending.result(timeout=5)
    # 交回引擎的是原样的入参加答案，不带平台内部的登记信息
    assert decision == {"behavior": "allow", "updated_input": {**tool_input, "answers": {card["question"]: "留作属性"}}}
    saved = _ledger(root).blueprint.load(root)["questions"][0]
    assert saved["answer"]["option_id"] == "B" and saved["answer"]["by"] == "user"
    # 再问同一题：不出卡，直接交回答案
    again = _ask(client, manager, session, tool_input).result(timeout=5)
    assert again == {"behavior": "allow", "updated_input": {**tool_input, "answers": {card["question"]: "留作属性"}}}
    assert not session.pending_permissions


def test_answered_questions_are_dropped_from_a_mixed_card(api):
    client, manager, project_id, root = api
    session = _session(manager, project_id, root)
    first, second = (item[2] for item in _register(root, _draft(), _draft("月销售额指的是含税还是不含税？", "含义")))
    _ledger(root).record_answer(root, "q1", label="建成指标", by="user")
    tool_input = {"questions": [first, second]}
    pending = _ask(client, manager, session, tool_input)
    request = next(iter(session.pending_permissions.values()))
    assert [question["title"] for question in request.questions] == [second["question"]]
    _answer(client, project_id, session, request.questions[0]["question_id"],
            {"option_id": "0.custom", "custom_text": "不含税"})
    decision = pending.result(timeout=5)
    assert decision["updated_input"] == {**tool_input, "answers": {first["question"]: "建成指标",
                                                                   second["question"]: "不含税"}}
    assert _ledger(root).blueprint.load(root)["questions"][1]["answer"]["custom_text"] == "不含税"


def test_no_gate_outside_a_command(api):
    client, manager, project_id, root = api
    session = _session(manager, project_id, root, exec_id=None)
    plain = {"questions": [{"question": "你说的是哪个对象？", "options": [{"label": "门店"}, {"label": "商品"}]}]}
    pending = _ask(client, manager, session, plain)
    assert session.pending_permissions and not pending.done()
    request = next(iter(session.pending_permissions.values()))
    _answer(client, project_id, session, request.questions[0]["question_id"], {"option_id": "0.0"})
    assert pending.result(timeout=5)["behavior"] == "allow"


def test_autobuild_answers_with_the_registered_confidence(api, monkeypatch):
    client, manager, project_id, root = api
    session = _session(manager, project_id, root)
    card = _register(root, _draft())[0][2]
    seen = {}

    async def responder(session, tool_name, tool_input, title, description):
        raw = tool_input["questions"][0]
        seen["raw"] = raw
        outcome = decide.decide({"title": raw["question"], "options": [
            {"id": "0.0", "label": raw["options"][0]["label"]}, {"id": "0.1", "label": raw["options"][1]["label"]}]},
            raw, {"confidence_threshold": 0.8})
        seen["outcome"] = outcome
        return {"behavior": "allow", "updated_input": {**tool_input, "answers": {
            raw["question"]: outcome["option"]["label"]}}}

    monkeypatch.setattr(agent_sessions, "_policy_responder", responder)
    tool_input = {"questions": [card]}
    decision = _ask(client, manager, session, tool_input).result(timeout=5)
    # 把握取登记的 0.9（高于阈值，选推荐项、不算假设）；登记信息只在平台内部
    assert seen["outcome"]["confidence"] == 0.9 and not seen["outcome"]["assumption"]
    assert seen["raw"][question_gate.META_KEY]["question_id"] == "q1"
    assert decision == {"behavior": "allow", "updated_input": {**tool_input, "answers": {
        card["question"]: "建成指标（推荐）"}}}
    saved = _ledger(root).blueprint.load(root)["questions"][0]
    assert saved["answer"] == {**saved["answer"], "option_id": "A", "by": "auto"}


def test_pending_ledger_questions_in_inbox_and_decisions_in_injection(api):
    client, manager, project_id, root = api
    _register(root, _draft())
    inbox = client.get(f"/api/v1/projects/{project_id}/inbox").json()["items"]
    item = next(item for item in inbox if item["kind"] == "decision")
    detail = client.get(f"/api/v1/projects/{project_id}/inbox/{item['id']}").json()
    assert detail["detail"]["step_label"] == "提取对象"
    assert detail["detail"]["options"][0]["consequence"] == "删掉这个属性，新建一个指标"
    assert detail["detail"]["options"][0]["recommended"]
    answered = client.post(f"/api/v1/projects/{project_id}/inbox/{item['id']}/actions",
                           json={"action": "answer", "option_id": "A"})
    assert answered.status_code == 200, answered.text
    hint = injection.decisions_hint(root)
    assert "决定 1｜门店 · 月销售额｜建成指标" in hint and "还没落到文档里：决定 1" in hint
    _ledger(root).mark_applied(root, ["决定1"])
    assert "还没落到文档里" not in injection.decisions_hint(root)


def test_only_main_modeling_steps_are_gated():
    for node in ("core.research", "core.object", "core.operation", "core.metric", "core.validate"):
        assert question_gate.applies_to({"node": {"id": node}})
    for record in (None, {}, {"node": {"id": "core.update"}}, {"node": {"id": "sim.trace"}}):
        assert not question_gate.applies_to(record)


def test_old_toolkit_without_ledger_has_no_gate(tmp_path):
    (tmp_path / ".claude" / "scripts").mkdir(parents=True)
    assert question_gate.ledger(tmp_path) is None
    assert question_gate.check(tmp_path, {"questions": [{"question": "合成"}]}) is None
    assert injection.decisions_hint(tmp_path) == ""


def test_decide_reads_registered_confidence_before_header():
    raw = {"question": "合成", "header": "置信度 0.3", question_gate.META_KEY: {"confidence": 0.95}}
    question = {"title": "合成", "options": [{"id": "0.0", "label": "甲（推荐）"}, {"id": "0.1", "label": "乙"}]}
    assert decide.decide(question, raw, {"confidence_threshold": 0.8})["confidence"] == 0.95
    assert decide.decide(question, {"question": "合成", "header": "置信度 0.3"},
                         {"confidence_threshold": 0.8})["confidence"] == 0.3
