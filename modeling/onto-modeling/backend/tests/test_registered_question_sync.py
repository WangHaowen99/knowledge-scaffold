"""Synthetic registered decisions asked outside the mandatory modeling gate."""

import asyncio
import copy
from types import SimpleNamespace

import pytest

from app import config
from app.services import agent_sessions, project_events
from app.services.agent_sessions import Session, SessionManager
from app.services.flow import blueprint, inbox
from app.services.packs import contracts
from app.services.session_host import exec_records, question_gate


@pytest.fixture()
def registered(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "runtime")
    module = contracts.default().load("decisions")
    draft = {"title": "合成场景采用哪种口径？", "background": "合成资料存在两种口径，需要确定本次范围。",
             "target": {"kind": "scope", "name": "合成范围"}, "category": "取舍",
             "sources": ["resource/synthetic.md#p:1"],
             "options": [{"label": "口径甲", "effect": "按第一种合成口径生成场景"},
                         {"label": "口径乙", "effect": "按第二种合成口径生成场景"}],
             "recommended": "口径甲", "confidence": 0.9}
    results, failed = module.register(tmp_path, {"origin": "场景模拟", "questions": [draft]})
    assert not failed, results
    card = results[0][2]
    monkeypatch.setattr(question_gate, "ledger", lambda _root: module)
    monkeypatch.setattr(blueprint, "effective_doc", lambda *_: module.blueprint.load(tmp_path))
    return tmp_path, module, card


def test_legacy_toolkit_does_not_auto_record_numbered_chat(registered, monkeypatch):
    from app.kernel.changesets import worktree

    root, module, _ = registered
    monkeypatch.setattr(worktree, "is_copy", lambda _root: True)
    monkeypatch.delattr(module, "CHAT_CHOICE_ONLY")
    monkeypatch.setattr(module, "record_chat_reply", lambda *_: pytest.fail("旧脚本不应解析编号答复"))
    assert not question_gate.record_chat_reply(root, "决定 1：这两种口径有什么区别？")


def test_registered_question_links_without_expanding_the_mandatory_gate(registered):
    root, _module, card = registered
    assert not question_gate.applies_to({"node": {"id": "trace.trace"}})
    gate = question_gate.registered(root, {"questions": [card]})
    assert not gate.deny and gate.tickets == {card["question"]: "q1"}
    assert gate.display["questions"][0][question_gate.META_KEY]["question_id"] == "q1"


def test_matching_question_without_ticket_links_only_when_its_options_are_exact(registered):
    root, _module, original = registered
    card = {key: value for key, value in copy.deepcopy(original).items() if key != "header"}
    gate = question_gate.registered(root, {"questions": [card]})
    assert gate.tickets == {card["question"]: "q1"}
    assert "header" not in gate.display["questions"][0]
    changed = {**card, "options": [{"label": "普通选项甲"}, {"label": "普通选项乙"}]}
    assert question_gate.registered(root, {"questions": [changed]}) is None


def synthetic_answer_events(card):
    return [
        {"type": "question_asked", "payload": {"question_id": "session_question", "title": card["question"],
                                                   "background_md": card.get("header") or "",
                                                   "options": [{"id": "0.0", "label": "口径甲"},
                                                               {"id": "0.1", "label": "口径乙"},
                                                               {"id": "0.custom", "label": "其他", "custom": True}]}},
        {"type": "question_answered", "payload": {"question_id": "session_question",
                                                       "answer": {"option_id": "0.1"}}},
    ]


def test_historical_answer_matches_an_unlinked_chat_question(registered):
    root, module, card = registered
    question = module.blueprint.load(root)["questions"][0]
    assert question_gate.history_decision(root, question, synthetic_answer_events(card))["state"] == "answered"


@pytest.mark.parametrize("active_session", [False, True])
def test_inbox_suppresses_an_answered_blueprint_copy_after_restart(registered, monkeypatch, active_session):
    root, module, card = registered
    question = module.blueprint.load(root)["questions"][0]
    events = synthetic_answer_events(card)
    session = SimpleNamespace(events=events, conversation_id="default", pending_permissions={}) if active_session else None
    manager = SimpleNamespace(project_root=lambda *_: root)
    monkeypatch.setattr(blueprint, "effective_doc", lambda *_: {"questions": [question]})
    monkeypatch.setattr(agent_sessions, "manager", SimpleNamespace(get=lambda *_: session))
    for event in events:
        agent_sessions.append_history("project_alpha", "default", event)
    assert inbox._blueprint_questions(manager, "project_alpha") == []
    from app.services.autobuild.runner import _blueprint_unanswered

    doc = blueprint.with_answers(root, "project_alpha", {"questions": [question]})
    assert doc["questions"][0]["answer"]["option_id"] == "B"
    assert not question["answer"] and _blueprint_unanswered(manager, "project_alpha") == 0


def test_a_new_decision_with_the_same_words_is_not_hidden_by_an_old_answer(registered):
    root, module, card = registered
    question = {**module.blueprint.load(root)["questions"][0], "id": "q2"}
    # An explicit prior ticket identifies its ledger row and cannot hide a later registration.
    assert question_gate.history_decision(root, question, synthetic_answer_events(card)) is None
    doc = module.blueprint.load(root)
    doc["questions"].append(question)
    unticketed = synthetic_answer_events({**card, "header": ""})
    assert question_gate.recover_answers(root, doc, [unticketed]) == doc


@pytest.mark.parametrize("state", ["open", "answered", "withdrawn"])
def test_latest_occurrence_keeps_its_own_state_when_an_older_question_closes(registered, state):
    root, module, card = registered
    question = module.blueprint.load(root)["questions"][0]
    old = synthetic_answer_events(card)
    new = copy.deepcopy(old[0])
    new["payload"]["question_id"] = "new_session_question"
    events = [old[0], new, old[1]]
    if state != "open":
        events.append({"type": "question_answered" if state == "answered" else "question_withdrawn",
                       "payload": {"question_id": "new_session_question"}})
    assert question_gate.history_decision(root, question, events)["state"] == state


def test_mandatory_steps_still_reject_unregistered_or_mismatched_questions(registered):
    root, _module, original = registered
    card = copy.deepcopy(original)
    card["header"] = "普通合成问题"
    assert "没有登记号" in question_gate.check(root, {"questions": [card]}).deny
    card = {**original, "question": "另一道合成问题？"}
    assert "问题文字要和登记时一样" in question_gate.check(root, {"questions": [card]}).deny


@pytest.mark.parametrize("saved_answer", [False, True])
@pytest.mark.parametrize("changed_field", ["question", "options"])
def test_mismatched_mandatory_questions_cannot_reuse_saved_or_historical_answers(
        registered, saved_answer, changed_field):
    root, module, original = registered
    if saved_answer:
        module.record_answer(root, "q1", label="口径乙")
    card = copy.deepcopy(original)
    if changed_field == "question":
        card["question"] = "另一道合成问题？"
    else:
        card["options"][0]["label"] = "另一种合成口径"
    gate = question_gate.check(root, {"questions": [card]}, events=synthetic_answer_events(original))
    assert gate.deny and not gate.preset
    if not saved_answer:
        assert not module.blueprint.load(root)["questions"][0].get("answer")


def test_orphaned_open_history_keeps_the_blueprint_question_actionable(registered, monkeypatch):
    root, module, card = registered
    agent_sessions.append_history("project_alpha", "default", synthetic_answer_events(card)[0])
    monkeypatch.setattr(agent_sessions, "manager", SimpleNamespace(get=lambda *_: None))
    manager = SimpleNamespace(project_root=lambda *_: root)
    items = inbox._blueprint_questions(manager, "project_alpha")
    assert [item["id"] for item in items] == ["decision:bq-q1"]


@pytest.mark.parametrize("change", ["no_ticket", "unknown_ticket", "changed_title", "changed_options"])
def test_ordinary_or_mismatched_questions_are_not_linked_or_rejected(registered, change):
    root, _module, original = registered
    card = copy.deepcopy(original)
    if change == "no_ticket":
        card["header"] = "普通合成问题"
        card["question"] = "另一道普通合成问题？"
    elif change == "unknown_ticket":
        card["header"] = "决定 99"
    elif change == "changed_title":
        card["question"] = "另一道合成问题？"
    else:
        card["options"][0]["label"] = "另一种合成口径"
    assert question_gate.registered(root, {"questions": [card]}) is None


@pytest.mark.parametrize("has_ticket", [False, True])
def test_answered_registered_question_reuses_the_answer_in_an_ordinary_step(registered, has_ticket):
    root, module, card = registered
    module.record_answer(root, "q1", label="口径乙")
    if not has_ticket:
        card = {key: value for key, value in copy.deepcopy(card).items() if key != "header"}
    gate = question_gate.registered(root, {"questions": [card]})
    assert gate.display is None and gate.preset == {card["question"]: "口径乙"}


@pytest.mark.parametrize("ledger_answered", [False, True])
@pytest.mark.parametrize("has_ticket", [False, True])
def test_same_answered_question_in_a_later_turn_does_not_ask_again(registered, monkeypatch, has_ticket, ledger_answered):
    root, module, card = registered
    if ledger_answered:
        module.record_answer(root, "q1", label="口径乙")
    events = synthetic_answer_events(card)
    if not has_ticket:
        card = {key: value for key, value in copy.deepcopy(card).items() if key != "header"}
    manager = SessionManager()
    session = Session(id="synthetic_session", project_id="project_alpha", cwd=root, state="running",
                      events=events)
    manager._sessions[session.project_id] = session
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(agent_sessions, "_policy_responder", None)
    monkeypatch.setattr(Session, "broadcast", lambda self, event, **_kw: self.events.append(event))
    monkeypatch.setattr(Session, "show_state", lambda *_: None)
    monkeypatch.setattr(project_events, "schedule_flow_refresh", lambda *_: None)

    async def scenario():
        return await asyncio.wait_for(manager._request_permission(
            session, "AskUserQuestion", {"questions": [card]}, None, None), 3)

    result = asyncio.run(scenario())
    assert result == {"behavior": "allow", "updated_input": {
        "questions": [card], "answers": {card["question"]: "口径乙"}}}
    assert not session.pending_permissions
    assert session.events == events
    saved = module.blueprint.load(root)["questions"][0].get("answer")
    assert saved["option_id"] == "B"


def test_an_answer_in_another_conversation_is_reused_and_written_to_the_ledger(registered, monkeypatch):
    root, module, card = registered
    for event in synthetic_answer_events({**card, "header": ""}):
        agent_sessions.append_history("project_alpha", "default", event)
    manager = SessionManager()
    session = Session(id="synthetic_session", project_id="project_alpha", conversation_id="abcdef123456",
                      cwd=root, state="running")
    manager._sessions[session.project_id] = session
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(agent_sessions, "_policy_responder", None)
    monkeypatch.setattr(project_events, "schedule_flow_refresh", lambda *_: None)
    question = {key: value for key, value in card.items() if key != "header"}

    result = asyncio.run(manager._request_permission(
        session, "AskUserQuestion", {"questions": [question]}, None, None))

    assert result == {"behavior": "allow", "updated_input": {
        "questions": [question], "answers": {card["question"]: "口径乙"}}}
    assert module.blueprint.load(root)["questions"][0]["answer"]["option_id"] == "B"
    assert not session.pending_permissions


def test_mixed_card_keeps_unregistered_questions_and_only_links_matching_ones(registered):
    root, _module, card = registered
    plain = {"question": "普通合成问题？", "options": [{"label": "甲"}, {"label": "乙"}]}
    gate = question_gate.registered(root, {"questions": [card, plain]})
    assert gate.display["questions"][1] == plain
    assert gate.tickets == {card["question"]: "q1"}


@pytest.mark.parametrize("exec_id", [None, "synthetic_exec"])
@pytest.mark.parametrize("has_ticket", [False, True])
def test_chat_answer_is_written_back_and_removed_from_inbox(registered, monkeypatch, exec_id, has_ticket):
    root, module, card = registered
    if not has_ticket:
        card = {key: value for key, value in copy.deepcopy(card).items() if key != "header"}
    pid = "project_alpha"
    manager = SessionManager()
    session = Session(id="synthetic_session", project_id=pid, cwd=root, exec_id=exec_id, state="running")
    manager._sessions[pid] = session
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(agent_sessions, "_policy_responder", None)
    monkeypatch.setattr(exec_records, "get", lambda *_: {"node": {"id": "trace.trace"}})
    monkeypatch.setattr(Session, "broadcast", lambda self, event, **_kw: self.events.append(event))
    monkeypatch.setattr(Session, "show_state", lambda *_: None)
    snapshots = []
    monkeypatch.setattr(project_events, "schedule_flow_refresh",
                        lambda *_: snapshots.append(bool(module.blueprint.load(root)["questions"][0].get("answer"))))

    async def scenario():
        waiting = asyncio.create_task(manager._request_permission(
            session, "AskUserQuestion", {"questions": [card]}, None, None))

        async def ready():
            while not session.pending_permissions or not next(iter(session.pending_permissions.values())).questions:
                await asyncio.sleep(0.001)

        await asyncio.wait_for(ready(), 3)
        pending = next(iter(session.pending_permissions.values()))
        assert pending.tickets == {card["question"]: "q1"}
        manager.answer_question(pid, pending.questions[0]["question_id"], {"option_id": "0.1"})
        return await asyncio.wait_for(waiting, 3)

    result = asyncio.run(scenario())
    assert result["updated_input"] == {"questions": [card], "answers": {card["question"]: "口径乙"}}
    assert module.blueprint.load(root)["questions"][0]["answer"]["option_id"] == "B"
    assert snapshots[-1] is True, "The final inbox notification must follow the ledger write"
    assert inbox._decisions(pid) == []
    assert inbox._blueprint_questions(None, pid) == []


def test_automatic_registered_answer_also_refreshes_after_the_ledger_write(registered, monkeypatch):
    root, module, card = registered
    manager = SessionManager()
    session = Session(id="synthetic_session", project_id="project_alpha", cwd=root)
    snapshots = []

    async def responder(*_args):
        return {"behavior": "allow", "updated_input": {"answers": {card["question"]: "口径甲"}}}

    monkeypatch.setattr(agent_sessions, "_policy_responder", responder)
    monkeypatch.setattr(project_events, "schedule_flow_refresh",
                        lambda *_: snapshots.append(bool(module.blueprint.load(root)["questions"][0].get("answer"))))
    result = asyncio.run(manager._request_permission(session, "AskUserQuestion", {"questions": [card]}, None, None))
    assert result["behavior"] == "allow"
    assert snapshots == [True]
    assert module.blueprint.load(root)["questions"][0]["answer"]["by"] == "auto"
