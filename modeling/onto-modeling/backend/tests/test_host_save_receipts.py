"""Synthetic report-only turns: host receipts outlive model text and page reloads."""

import asyncio

import pytest

from app.kernel.changesets import receipts, service, store
from app.services import reports
from tests.test_changesets import agent_write, api, main_write, project  # noqa: F401
from tests.test_f3_flow import OWNER, _round_cards, _session_manager
from tests.test_session_host import FakeEngine, result, settle

REPORT = "reports/synthetic-rule.md"
TEXT = "# 合成检查报告\n\n检查仍有提示。本轮未提交。\n"


@pytest.mark.parametrize("engine_failure", [False, True])
def test_report_only_turn_has_authoritative_receipt_in_chat_and_report(api, monkeypatch, engine_failure):
    client, workspaces, pid, root = api
    manager = _session_manager(monkeypatch)

    def write(ctx):
        agent_write(ctx.cwd, REPORT, TEXT, commit="test: synthetic report")

    FakeEngine.scripts, FakeEngine.sent = [[
        write, {"type": "assistant_message", "blocks": [{"kind": "text", "text": "检查未通过，本轮未提交。"}]},
        {"type": "_engine_end", "reason": "error", "error": "Synthetic engine exit"} if engine_failure else result(),
    ]], []

    async def run():
        await manager.send(pid, root, "检查合成对象", username=OWNER)
        await settle(manager, pid, until=lambda s: s.state in ("idle", "error") and bool(
            _round_cards(manager, pid)[0]), rounds=3000)
        await manager.shutdown()

    asyncio.run(run())
    card = next(iter(_round_cards(manager, pid)[0].values()))
    record = store.get(root, "cs-1")
    receipt = card["save_receipt"]
    assert receipt["state"] == "merged" and receipt["commit"] == record["merged"]["commit"]
    assert "已保存" in receipt["text"] and receipt["version_label"] in receipt["text"]
    history = manager.get_history(pid, "default")
    message = next(e for e in history if e["type"] == "assistant_message")
    assert message["turn_id"] in card["turn_ids"]
    # Keep the original report as evidence; do not create another commit for its status.
    assert (root / REPORT).read_text(encoding="utf-8") == TEXT
    detail = client.get(f"/api/v1/projects/{pid}/reports/synthetic-rule").json()
    assert detail["save_receipt"] == receipt
    assert next(iter(_round_cards(_session_manager(monkeypatch), pid)[0].values()))["save_receipt"] == receipt
    main_write(root, "reports/unrelated.md", "# Synthetic unrelated\n")
    assert reports.detail(workspaces, pid, "synthetic-rule")["save_receipt"] == receipt
    (root / REPORT).write_text(TEXT + "\n未保存的新内容\n", encoding="utf-8")
    assert reports.detail(workspaces, pid, "synthetic-rule")["save_receipt"]["state"] == "pending"


@pytest.mark.parametrize("state", ["conflict", "open", "pending_confirm", "discarded"])
def test_unsaved_candidate_never_borrows_a_mainline_receipt(project, state):
    workspaces, pid, root = project
    copy = service.copy_for_turn(workspaces, pid, root)
    agent_write(copy, REPORT, TEXT, commit="test: synthetic candidate")
    record = service.observe(workspaces, pid, running=True, conversation_id="default")
    record = store.update(root, record["id"], state=state)
    receipt = receipts.of_record(record)
    assert receipt["state"] == state and receipt["commit"] is None
    assert "已保存到项目版本" not in receipt["text"]
    if state in store.OPEN_STATES:
        assert receipts.for_file(root, copy, REPORT) == receipt


def test_missing_commit_does_not_claim_success():
    assert receipts.of_record({"id": "cs-demo", "state": "merged"})["state"] == "unknown"
