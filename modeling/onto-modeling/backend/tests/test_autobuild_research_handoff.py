"""资料分析完成后接续自主构建；项目、引擎输出和规则均为合成数据。"""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.services.autobuild import plan, store
from app.services.autobuild.runner import runner
from app.services.session_host import exec_records
from tests.autobuild_helpers import DRAFT, AutoEngine, ab, history, wait_state, wait_until  # noqa: F401
from tests.test_research_review import workspace  # noqa: F401


def research_states(monkeypatch):
    original = plan.node_states

    def accepted(root, flow):
        return {**original(root, flow), "core.research": "confirmed"}

    monkeypatch.setattr(plan, "node_states", accepted)


def send_research(client, project_id):
    cid = client.get(f"/api/v1/projects/{project_id}/conversations").json()["items"][0]["id"]
    sent = client.post(f"/api/v1/projects/{project_id}/conversations/{cid}/messages",
                       json={"text": "/ontology-research 仅使用合成资料"})
    assert sent.status_code == 202, sent.text
    return cid


def test_completed_research_starts_run_without_an_open_page_and_only_once(ab, monkeypatch):
    client, workspaces, pid, root = ab
    research_states(monkeypatch)
    workspaces._update_meta(pid, build_mode="L4")
    assert client.put(f"/api/v1/projects/{pid}/autobuild/policy",
                      json={"scope": {"until_node": "core.operation"}}).status_code == 200
    cid = send_research(client, pid)
    run = wait_until(lambda: next(iter(store.runs(pid)), None))
    wait_state(client, pid, run["run_id"], "completed")
    assert run["conversation_id"] != cid
    assert [unit["id"] for unit in run["units"]] == ["core.object", "core.operation"]
    assert list((root / "ontology/object").glob("*.md"))
    assert list((root / "ontology/operation").glob("*.md"))
    research = next(row for row in exec_records.all_records(pid) if row["command"] == "/ontology-research")
    wait_until(lambda: exec_records.get(pid, research["id"]).get("autobuild_handoff_pending") is False)
    asyncio.run(runner.start_after_research(pid, research["id"]))
    assert len(store.runs(pid)) == 1
    assert any(event["type"] == "session.state" for event in history(client, pid, cid))


def test_verified_research_outputs_on_mainline_trigger_the_next_node(ab, workspace):
    from pathlib import Path
    from app.services.packs import contracts
    from tests.autobuild_helpers import main_write
    from tests.test_research_review import GOOD_ROWS, make_report

    client, workspaces, pid, root = ab
    workspaces._update_meta(pid, build_mode="L4")
    assert client.put(f"/api/v1/projects/{pid}/autobuild/policy",
                      json={"scope": {"until_node": "core.object"}}).status_code == 200
    for source in (workspace / "resource").rglob("*"):
        if source.is_file():
            main_write(root, source.relative_to(workspace).as_posix(), source.read_text(encoding="utf-8"),
                       "test: synthetic research material")

    def finish_research(ctx):
        copy = Path(ctx.cwd)
        (copy / "research/report.md").write_text(make_report(GOOD_ROWS), encoding="utf-8")
        result = contracts.for_project(copy).load("research_checker").run_check(copy)
        assert result["status"] == "passed", result

    AutoEngine.hooks["/ontology-research"] = [finish_research]
    send_research(client, pid)
    run = wait_until(lambda: next(iter(store.runs(pid)), None))
    wait_state(client, pid, run["run_id"], "completed")
    assert (root / "research/report.md").is_file()
    assert list((root / "ontology/object").glob("*.md"))
    assert plan.node_states(root, plan.flow(root))["core.research"] == "confirmed"


@pytest.mark.parametrize("mode", ["L2", "L4"])
def test_incomplete_research_does_not_start_a_run(ab, mode):
    client, workspaces, pid, _root = ab
    workspaces._update_meta(pid, build_mode=mode)
    cid = send_research(client, pid)
    wait_until(lambda: any(row.get("state") == "done" for row in exec_records.all_records(pid)))
    wait_until(lambda: any(event["type"] == "session.state" and event["data"].get("state") == "idle"
                           for event in history(client, pid, cid)))
    assert store.runs(pid) == []


def pending_research(pid):
    record = exec_records.all_records(pid)[0]
    return exec_records.update(pid, record["id"], state="done", ended_at=record["started_at"] + 1,
                               node={"id": "core.research"}, autobuild_handoff_pending=True)


def questioned_research(ab_env, monkeypatch):
    from pathlib import Path
    from app.services.packs import contracts

    client, workspaces, pid, _root = ab_env
    research_states(monkeypatch)
    workspaces._update_meta(pid, build_mode="L4")
    assert client.put(f"/api/v1/projects/{pid}/autobuild/policy",
                      json={"scope": {"until_node": "core.operation"}}).status_code == 200

    def write_questions(ctx):
        module = contracts.for_project(Path(ctx.cwd)).load("blueprint")
        module.save(Path(ctx.cwd), module.from_draft({**DRAFT, "questions": [
            {"kind": "goal", "title": "合成资料与目标不同，以哪个为准？", "suggested_goal": "合成建模目标"},
            {"title": "合成业务口径选哪个？", "options": ["合成方案甲", "合成方案乙"]},
        ]}))

    AutoEngine.hooks["/ontology-research"] = [write_questions]
    cid = send_research(client, pid)
    record = wait_until(lambda: next((row for row in exec_records.all_records(pid)
                                     if row.get("state") == "done"), None))
    wait_until(lambda: any(event["type"] == "session.state" and event["data"].get("state") == "idle"
                           for event in history(client, pid, cid)))
    client.portal.call(runner.start_after_research, pid, record["id"])
    return record


@pytest.mark.parametrize(("answer_from", "goal_answer"), [
    ("blueprint", "keep"), ("blueprint", "adopt"), ("inbox", "keep"), ("inbox", "custom"),
])
def test_answering_all_research_questions_resumes_autobuild_once(ab, monkeypatch, answer_from, goal_answer):
    client, workspaces, pid, root = ab
    record = questioned_research(ab, monkeypatch)
    assert store.runs(pid) == []
    base = f"/api/v1/projects/{pid}"
    questions = client.get(f"{base}/blueprint").json()["questions"]
    for index, question in enumerate(questions):
        answer = {"question_id": question["id"], "option_id": question["options"][-1]["id"]}
        if question.get("kind") == "goal":
            if goal_answer == "adopt":
                answer["option_id"] = question["options"][0]["id"]
            elif goal_answer == "custom":
                answer = {"question_id": question["id"], "custom_text": "用户填写的合成目标"}
        if answer_from == "blueprint":
            current = client.get(f"{base}/blueprint").json()
            response = client.put(f"{base}/blueprint", json={"mode": "draft", "base_revision": current["revision"],
                                                           "answers": [answer]})
        else:
            item = next(item for item in client.get(f"{base}/inbox", params={"filter": "decision"}).json()["items"]
                        if item["id"] == f"decision:bq-{question['id']}")
            response = client.post(f"{base}/inbox/{item['id']}/actions", json={"action": "answer", **answer})
        assert response.status_code == 200, response.text
        if index == 0:
            assert store.runs(pid) == []
            assert exec_records.get(pid, record["id"])["autobuild_handoff_pending"] is True

    if goal_answer in ("adopt", "custom"):
        expected_goal = "合成建模目标" if goal_answer == "adopt" else "用户填写的合成目标"
        assert workspaces.get_project(pid)["goal"] == expected_goal
    run = wait_until(lambda: next(iter(store.runs(pid)), None), timeout=15)
    wait_state(client, pid, run["run_id"], "completed")
    assert list((root / "ontology/object").glob("*.md"))
    assert list((root / "ontology/operation").glob("*.md"))
    client.portal.call(runner.start_after_research, pid, record["id"])
    assert len(store.runs(pid)) == 1


@pytest.mark.parametrize("block", ["companion", "archived", "newer_execution", "existing_run", "unanswered", "candidate"])
def test_handoff_rechecks_current_state_before_starting(ab, monkeypatch, block):
    client, workspaces, pid, root = ab
    from app.services.flow import model
    from app.kernel.changesets import store as changeset_store
    from app.services.autobuild import runner as runner_module

    workspaces._update_meta(pid, build_mode="L4")
    research_states(monkeypatch)
    record = exec_records.start(pid, "default", root=root, flow=model.load_for(root),
                                command="/ontology-research", command_name="research")
    record = pending_research(pid)
    if block == "companion":
        workspaces._update_meta(pid, build_mode="L2")
    elif block == "archived":
        workspaces._update_meta(pid, archived=True)
    elif block == "newer_execution":
        newer = exec_records.start(pid, "default", root=root, flow=model.load_for(root),
                                   command="/ontology-extract-object", command_name="extract-object")
        exec_records.update(pid, newer["id"], started_at=record["ended_at"] + 1)
    elif block == "existing_run":
        monkeypatch.setattr(store, "runs", lambda _pid: [{"state": "stopped", "created_at": record["ended_at"] + 1}])
    elif block == "unanswered":
        monkeypatch.setattr(runner_module, "_blueprint_unanswered", lambda *_args: 1)
    elif block == "candidate":
        monkeypatch.setattr(changeset_store, "current", lambda _root: {"state": "conflict"})
    start = AsyncMock()
    monkeypatch.setattr(runner, "_start", start)
    asyncio.run(runner.start_after_research(pid, record["id"]))
    start.assert_not_awaited()
    assert exec_records.get(pid, record["id"])["autobuild_handoff_pending"] is (block == "unanswered")


def test_restart_recovers_pending_handoff_without_replaying_old_research(ab, monkeypatch):
    _client, _workspaces, pid, root = ab
    from app.services.flow import model

    record = exec_records.start(pid, "default", root=root, flow=model.load_for(root),
                                command="/ontology-research", command_name="research")
    exec_records.update(pid, record["id"], state="done")
    handoff = AsyncMock()
    monkeypatch.setattr(runner, "start_after_research", handoff)
    asyncio.run(runner.resume_after_restart())
    handoff.assert_not_awaited()
    exec_records.update(pid, record["id"], autobuild_handoff_pending=True)
    asyncio.run(runner.resume_after_restart())
    handoff.assert_awaited_once_with(pid, record["id"])


def test_handoff_waits_for_cli_idle_and_for_result_cleanup(monkeypatch, tmp_path):
    from app.services.agent_sessions import Session, SessionManager

    manager = SessionManager()
    session = Session(id="session_demo", project_id="project_alpha", cwd=tmp_path,
                      state="running", finishing=True, autobuild_handoff_exec="ex-demo")
    handoff = AsyncMock()
    monkeypatch.setattr(runner, "start_after_research", handoff)

    async def exercise():
        manager._maybe_start_autobuild(session)
        session.finishing = False
        manager._maybe_start_autobuild(session)
        handoff.assert_not_awaited()
        session.state = "idle"
        manager._maybe_start_autobuild(session)
        manager._maybe_start_autobuild(session)
        await asyncio.gather(*manager._tasks)

    asyncio.run(exercise())
    handoff.assert_awaited_once_with("project_alpha", "ex-demo")
