"""B5b 独立审查修复（A～M 与推断几条；复现脚本见审查报告）：每条一个修复前会失败的用例。

一个节点一个单元：做到提取操作（ONE）是提取对象、提取操作两步，再跟一个校验（TWO）是三步；原来按段的几条改成按单元。
假引擎按消息现做（tests/autobuild_helpers.py），等待一律按条件。测试数据全部为合成内容。
"""

from __future__ import annotations

from tests.studio_client import draft_request
import asyncio
from pathlib import Path

import pytest

from app.api.errors import ApiError
from app.services import agent_sessions
from app.services.autobuild import store
from tests import proc
from tests.autobuild_helpers import (AutoEngine, ab, ask, gate, run_of, start, wait_state,  # noqa: F401
                                     wait_until)
from tests.test_changesets import git, main_write, obj

ONE = {"scope": {"until_node": "core.operation"}}


def _apply(rel: str, text: str):
    def action(ctx):
        path = Path(ctx.cwd) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return action


def _delete(rel: str):
    def action(ctx):
        (Path(ctx.cwd) / rel).unlink(missing_ok=True)
    return action


# ---------------------------------------------------------------------------
# A：运行中别的入口绕过 409（Studio 转助手复核、取消排队、放弃执行、会话池里直接发）
# ---------------------------------------------------------------------------


def test_A_internal_entry_points_cannot_send_during_a_run(ab):
    client, _workspaces, project_id, root = ab
    # 已有对象：对象那一步算做过，运行从操作开始
    main_write(root, "ontology/object/门店.md", obj("门店", "原始描述"), "web: 门店")
    release = gate("/ontology-extract-operation")
    run = start(client, project_id, **ONE)
    wait_until(lambda: store.get(project_id, run["run_id"])["cursor"].get("exec_id"))
    # 执行记录先于步骤消息落下（一轮开始前还要准备副本）：等步骤消息真的交给引擎，再记下发了几条
    wait_until(lambda: "/ontology-extract-operation" in AutoEngine.sent)
    sent = len(AutoEngine.sent)
    base = f"/api/v1/projects/{project_id}/studio/entries/object:门店"
    edited = obj("门店", "用户在 Studio 改的描述") + "\n## 备注\n\n用户补充\n"
    assert draft_request(client, "PUT", f"{base}/draft", json={"content": edited}).status_code == 200
    submitted = draft_request(client, "POST", f"{base}/submit", json={})
    assert submitted.status_code == 409 and submitted.json()["code"] == "autobuild_running"
    cancel = client.post(f"/api/v1/projects/{project_id}/conversations/{run['conversation_id']}/queue/cancel")
    assert cancel.json()["code"] == "autobuild_running"
    exec_id = store.get(project_id, run["run_id"])["cursor"]["exec_id"]
    assert client.post(f"/api/v1/projects/{project_id}/execs/{exec_id}/abandon").json()["code"] == "autobuild_running"

    # 会话池这一关：没有运行器豁免的发送一律 409（新加的内部入口也漏不掉）
    async def direct():
        await agent_sessions.manager.send(project_id, root, "你好", run["conversation_id"], username="employee_0001")

    with pytest.raises(ApiError) as caught:
        client.portal.call(direct)
    assert caught.value.code == "autobuild_running"
    assert len(AutoEngine.sent) == sent
    release.set()
    wait_state(client, project_id, run["run_id"], "completed")
    record = store.get(project_id, run["run_id"])
    files = git(root, "-c", "core.quotePath=false", "show", "--name-only", "--format=",
                record["slices"]["core.operation"]["commit"])
    assert "ontology/object/门店.md" not in files.split()


# ---------------------------------------------------------------------------
# B：硬性不做的「删除已确认内容」、发布标签
# ---------------------------------------------------------------------------


def test_B_autobuild_never_deletes_confirmed_content(ab):
    client, _workspaces, project_id, root = ab
    main_write(root, "ontology/object/门店.md", obj("门店", "已确认的对象"), "web: 门店")
    AutoEngine.hooks["/ontology-validate"] = [_delete("ontology/object/门店.md")]
    run = start(client, project_id, scope={"until_node": "core.validate"})
    wait_state(client, project_id, run["run_id"], "completed")
    # 合入时发现删了主线上已有的条目：这一步不生效，挂起，主线上的文件还在
    assert (root / "ontology/object/门店.md").is_file()
    assert not git(root, "log", "--format=%h", "--diff-filter=D", "--", "ontology/object/门店.md").strip()
    record = store.get(project_id, run["run_id"])
    assert record["slices"]["core.validate"]["state"] == "skipped"
    titles = [item["title"] for item in record["suspensions"]]
    assert titles == ["「校验」要删除已确认的内容"]
    assert record["suspensions"][0]["reason"] == "对象「门店」"  # 按业务名说，不出路径（F4b-paths）


def test_B_policy_refuses_deletes_and_release_tags(ab):
    client, _workspaces, project_id, _root = ab
    decisions: list = []

    def confirm(command: str):
        async def action(ctx):
            decisions.append(await ctx.request_permission("Bash", {"command": command}, None, None))
        return action

    AutoEngine.hooks["/ontology-extract-object"] = [confirm("rm ontology/object/对象9.md"),
                                                      confirm("git tag release/9.9.9"),
                                                      confirm("git tag -a v3-合成 -m 合成")]
    run = start(client, project_id, **ONE)
    wait_state(client, project_id, run["run_id"], "completed")
    assert [item["behavior"] for item in decisions] == ["deny", "deny", "allow"]


def test_B_guard_blocks_release_tags_in_any_mode(tmp_path, monkeypatch):
    import json

    from app import kernel_guards
    from app.kernel_guards import _guard_common as guard

    proc.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))

    def verdict(command: str) -> list:
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}
        return [reason for reason in (guard.check(name, data) for name in guard.GUARDS) if reason]

    for command in ("git tag release/9.9.9", "git tag -a release/1.0.0 -m x", "git tag -d release/0.3.0",
                    "git update-ref refs/tags/release/9.9.9 HEAD", "git push origin release/9.9.9"):
        assert verdict(command), command
    assert verdict("git tag -a v3-合成 -m 合成") == []
    deny = kernel_guards.settings_base()["permissions"]["deny"]
    assert "Bash(git tag release/*)" in deny and json.dumps(deny)


# ---------------------------------------------------------------------------
# C、E、M 与推断：停机、崩溃、并发控制
# ---------------------------------------------------------------------------

TWO = {"scope": {"until_node": "core.validate"}}  # 提取对象、提取操作，后面跟校验


def _restart(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from app.routers import sessions as session_routes
    from app.services.agent_sessions import SessionManager
    from app.services.autobuild.runner import runner

    manager = SessionManager()
    monkeypatch.setattr(manager, "_engine_class_for", lambda pid: AutoEngine)
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(session_routes, "manager", manager)
    runner._tasks.clear()
    return TestClient(app)


def _cancel_driver(project_id: str) -> None:
    from app.services.autobuild.runner import runner

    task = runner._tasks[project_id]
    task.get_loop().call_soon_threadsafe(task.cancel)


def test_C_shutdown_right_after_a_merge_keeps_the_slice_linked(ab, monkeypatch):
    from app.kernel.changesets import service as changesets
    from app.services.autobuild.runner import runner

    client, _workspaces, project_id, root = ab
    real = changesets.merge
    fired: dict = {}

    def merge(*args, **kwargs):
        result = real(*args, **kwargs)
        if "「提取对象」" in (kwargs.get("message") or "") and not fired:
            fired.update(cs=result["record"]["id"], commit=result["commit"])
            _cancel_driver(project_id)  # 停机时取消运行任务：合入已写进主线，运行记录还没记
        return result

    monkeypatch.setattr(changesets, "merge", merge)
    run = start(client, project_id, **TWO)
    wait_until(lambda: fired and not runner.running(project_id))
    client.__exit__(None, None, None)
    with _restart(monkeypatch) as again:
        wait_state(again, project_id, run["run_id"], "completed")
        unit = store.get(project_id, run["run_id"])["slices"]["core.object"]
        assert unit["commit"] == fired["commit"] and unit["changeset_id"] == fired["cs"]
        # 接回合入提交，不再另开变更集重做；后面的提取操作、校验照常做
        assert sum(1 for text in AutoEngine.sent if text.startswith("/ontology-extract-object")) == 1
        assert "/ontology-extract-operation" in AutoEngine.sent and "/ontology-validate" in AutoEngine.sent
        versions = again.get(f"/api/v1/projects/{project_id}/versions", params={"source": "autobuild"}).json()["items"]
        assert next(item for item in versions if item["commit"] == fired["commit"])["run"]["slice_id"] == "core.object"
        # 接回的那一步照样能撤：倒序撤回，先撤后面用到它的校验、提取操作
        base = f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}"
        for unit_id in ("core.validate", "core.operation", "core.object"):
            revert = again.post(f"{base}/slices/{unit_id}/revert")
            assert revert.status_code == 200, (unit_id, revert.text)


def test_C_reconcile_merged_marks_autobuild_slices_for_review(ab):
    from app.kernel.changesets import service as changesets
    from app.kernel.changesets import store as changeset_store
    from app.services.flow import state as node_state

    client, workspaces, project_id, root = ab
    run = start(client, project_id, **ONE)
    wait_state(client, project_id, run["run_id"], "completed")
    cs_id = store.get(project_id, run["run_id"])["slices"]["core.operation"]["changeset_id"]
    # 崩在合入提交之后、记 merged 之前：记录还开着，「需复核」也还没标
    changeset_store.update(root, cs_id, state="pending_confirm", merged=None, needs_review=False, closed_at=None)
    data = changeset_store._load(root)
    data["current"] = cs_id
    changeset_store._save(root, data)
    for item in node_state.reviews(root):
        node_state.accept_review(root, item["node_id"])
    assert changesets.reconcile_merged(workspaces, root) == cs_id
    record = changeset_store.get(root, cs_id)
    assert record["state"] == "merged" and record["needs_review"] is True
    wait_until(lambda: any(item["source"] == "autobuild" for item in node_state.reviews(root)))


def test_E_shutdown_while_pausing_pauses_once(ab, monkeypatch):
    client, _workspaces, project_id, _root = ab
    release = gate("/ontology-extract-object")
    run = start(client, project_id, **TWO)
    base = f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}"
    wait_until(lambda: run_of(client, project_id, run["run_id"])["current"])
    assert client.post(f"{base}/pause").json()["state"] == "pausing"
    client.__exit__(None, None, None)
    release.set()
    with _restart(monkeypatch) as again:
        record = store.get(project_id, run["run_id"])
        assert record["state"] == "paused" and not record["flags"].get("pause")
        assert again.post(f"{base}/resume").status_code == 200
        assert wait_state(again, project_id, run["run_id"], "paused", "completed")["state"] == "completed"


def test_M_shutdown_while_writing_the_report_writes_it_once(ab, monkeypatch):
    from app.services.autobuild.runner import runner

    client, _workspaces, project_id, root = ab
    real = runner._write_report
    fired: dict = {}

    def write_report(run):
        real(run)
        if not fired:
            fired["done"] = True
            _cancel_driver(project_id)

    monkeypatch.setattr(runner, "_write_report", write_report)
    run = start(client, project_id, **ONE)
    wait_until(lambda: fired and not runner.running(project_id))
    client.__exit__(None, None, None)
    with _restart(monkeypatch) as again:
        wait_state(again, project_id, run["run_id"], "completed")
        subjects = git(root, "log", "--format=%s").splitlines()
        assert subjects.count("autobuild: 自主构建运行 #1 报告") == 1


def test_finish_always_reaches_an_end_state(ab, monkeypatch):
    """推断：收尾的某一步出错，运行照样落到结束态，名额放出来。"""
    from app.services.autobuild.runner import runner

    client, _workspaces, project_id, _root = ab

    def broken(run):
        raise RuntimeError("合成故障")

    monkeypatch.setattr(runner, "_end_suggestions", broken)
    monkeypatch.setattr(runner, "_close_exec", lambda *args: (_ for _ in ()).throw(RuntimeError("合成故障")))
    run = start(client, project_id, **ONE)
    assert wait_state(client, project_id, run["run_id"], "completed", "failed")["state"] == "completed"
    assert not runner.running(project_id)


def test_stop_without_a_driver_and_stop_racing_resume(ab, monkeypatch):
    """推断：没有驱动任务的「在跑」运行，停在安全点直接收尾；停止收尾时来了续跑，不再多做一步（提取操作、校验不做）。"""
    from app.services.autobuild.runner import runner

    client, _workspaces, project_id, _root = ab
    real = runner._safe_point
    fired: dict = {}

    async def safe_point(project_id_, run_id_, unit):
        result = await real(project_id_, run_id_, unit)
        if not fired:
            fired["done"] = True
            raise asyncio.CancelledError()  # 驱动任务在两步之间没了
        return result

    monkeypatch.setattr(runner, "_safe_point", safe_point)
    run = start(client, project_id, **TWO)
    wait_until(lambda: fired and not runner.running(project_id))
    assert store.get(project_id, run["run_id"])["state"] == "running"
    base = f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}"

    async def both():
        return await asyncio.gather(runner.control(project_id, run["run_id"], "stop"),
                                    runner.control(project_id, run["run_id"], "resume"), return_exceptions=True)

    results = client.portal.call(both)
    assert not isinstance(results[0], Exception) and isinstance(results[1], ApiError)
    stopped = wait_state(client, project_id, run["run_id"], "stopped")
    assert stopped["slices"] == {"done": 1, "total": 3} and not runner.running(project_id)
    assert "/ontology-extract-operation" not in AutoEngine.sent and "/ontology-validate" not in AutoEngine.sent
    assert client.post(f"{base}/resume").json()["code"] == "autobuild_not_running"


def test_H_two_starts_at_once_make_one_run(ab):
    from app.services.autobuild.runner import runner

    client, _workspaces, project_id, _root = ab
    base = f"/api/v1/projects/{project_id}/autobuild"
    assert client.put(f"{base}/policy", json=ONE).status_code == 200
    release = gate("/ontology-extract-object")
    tokens = [client.post(f"{base}/runs/preview", json={}).json()["preview_token"] for _ in range(2)]

    async def both():
        return await asyncio.gather(*(runner.start(project_id, token, actor="employee_0001", owner="employee_0001")
                                      for token in tokens), return_exceptions=True)

    results = client.portal.call(both)
    errors = [item for item in results if isinstance(item, Exception)]
    assert len(errors) == 1 and errors[0].code == "autobuild_running"
    conversations = [item for item in client.get(f"/api/v1/projects/{project_id}/conversations").json()["items"]
                     if item["kind"] == "autobuild"]
    assert len(conversations) == 1 and len(store.runs(project_id)) == 1
    release.set()


def test_F_concurrent_session_quota_does_not_end_the_run(ab):
    client, workspaces, project_id, _root = ab
    assert client.put("/api/v1/admin/quotas", json={"per_user": {"concurrent_sessions": 1}}).status_code == 200
    other = workspaces.create_project("另一个", owner="employee_0001")["id"]
    conversation = client.get(f"/api/v1/projects/{other}/conversations").json()["items"][0]["id"]
    assert client.post(f"/api/v1/projects/{other}/conversations/{conversation}/messages",
                       json={"text": "你好"}).status_code == 202
    run = start(client, project_id, **ONE)
    assert wait_state(client, project_id, run["run_id"], "completed", "failed")["state"] == "completed"


# ---------------------------------------------------------------------------
# D：置信度解析与「推荐」「保守」标记
# ---------------------------------------------------------------------------


def test_D_confidence_parsing_and_tags():
    from app.services.autobuild import decide
    from app.services.session_host import timeline

    cases = {"置信度 0.85": 0.85, "置信度 12%": 0.12, "置信度 85%": 0.85, "置信度 100%": 1.0, "置信度：.7": 0.7,
             "置信度 15": None, "置信度：1/3": None, "置信度 0.9x": 0.9, "confidence 0.6": 0.6, "置信度 120%": None}
    assert {text: decide.confidence(text) for text in cases} == cases

    def outcome(header: str, labels: list[str], below: str = "suspend") -> dict:
        tool_input = {"questions": [{"question": "临期分级", "header": header,
                                     "options": [{"label": label} for label in labels]}]}
        question = timeline.build_questions("r1", tool_input, conversation_id="c")[0]
        return decide.decide(question, tool_input["questions"][0],
                             {"confidence_threshold": 0.8, "below_threshold": below, "must_suspend_kinds": []})

    assert outcome("置信度 12%", ["四级（推荐）", "三级（保守）"])["kind"] == "suspension"
    chosen = outcome("置信度 0.9", ["拆成两张表（不推荐）", "合成一张表（推荐）"])["option"]["label"]
    assert chosen == "合成一张表（推荐）"
    # 「保守」只认结尾的标记
    low = outcome("置信度 0.6", ["不保守的做法", "按通用做法（保守）"], below="conservative_assumption")
    assert low["option"]["label"] == "按通用做法（保守）" and low["assumption"] is True


# ---------------------------------------------------------------------------
# G、I、K、L 与推断：复核、挂起、撤回（按单元）
# ---------------------------------------------------------------------------

ASK_TWO = [{"question": "临期按几级分", "header": "置信度 0.6", "options": [{"label": "四级（推荐）"},
                                                                       {"label": "三级（保守）"}]},
           {"question": "审批交给谁", "header": "新增对象 · 置信度 0.9", "options": [{"label": "区域（推荐）"},
                                                                            {"label": "门店"}]}]


def test_G_reverted_steps_refuse_rejudge_and_answers(ab):
    client, _workspaces, project_id, _root = ab
    AutoEngine.hooks["/ontology-extract-operation"] = [ask(ASK_TWO)]
    run = start(client, project_id, scope=ONE["scope"],
                advanced={"must_suspend_kinds": ["新增对象"]})
    wait_state(client, project_id, run["run_id"], "completed")
    record = store.get(project_id, run["run_id"])
    entry, suspension = record["ledger"][0], record["suspensions"][0]
    base = f"/api/v1/projects/{project_id}/autobuild"
    assert entry["slice"]["id"] == suspension["slice"]["id"] == "core.operation"
    assert client.post(f"{base}/runs/{run['run_id']}/slices/core.operation/revert").status_code == 200
    sent = len(AutoEngine.sent)
    for response in (client.post(f"{base}/ledger/{entry['id']}/rejudge", json={"option_id": entry["options"][0]["id"]}),
                     client.post(f"{base}/ledger/{entry['id']}/accept"),
                     client.post(f"{base}/suspensions/{suspension['id']}/answer",
                                 json={"option_id": suspension["options"][0]["id"]})):
        assert response.status_code == 409 and response.json()["code"] == "slice_reverted", response.text
    assert len(AutoEngine.sent) == sent


def test_I_defer_to_next_run_keeps_the_answer_and_the_next_run_uses_it(ab):
    client, _workspaces, project_id, _root = ab
    AutoEngine.hooks["/ontology-extract-operation"] = [ask(ASK_TWO[1:])]
    first = start(client, project_id, scope=ONE["scope"],
                  advanced={"must_suspend_kinds": ["新增对象"]})
    wait_state(client, project_id, first["run_id"], "completed")
    item = store.get(project_id, first["run_id"])["suspensions"][0]
    answered = client.post(f"/api/v1/projects/{project_id}/autobuild/suspensions/{item['id']}/answer",
                           json={"option_id": item["options"][1]["id"], "action": "defer_to_next_run"}).json()
    assert answered["suspension"]["state"] == "deferred" and answered["command_task"] is None
    inbox = client.get(f"/api/v1/projects/{project_id}/inbox", params={"filter": "autobuild_review"}).json()
    assert f"suspension:{item['id']}" in [entry["id"] for entry in inbox["items"]]
    AutoEngine.hints.clear()
    # 下一次运行：提取操作做完了，也为它补做挂起的那一步，注入里带上回答
    second = start(client, project_id, scope=ONE["scope"])
    assert [unit["slice_id"] for unit in second["matrix"]] == ["core.operation"]
    wait_state(client, project_id, second["run_id"], "completed")
    assert any("审批交给谁" in hint and "门店" in hint for hint in AutoEngine.hints)
    assert store.get(project_id, first["run_id"])["suspensions"][0]["state"] == "answered"
    inbox = client.get(f"/api/v1/projects/{project_id}/inbox", params={"filter": "autobuild_review"}).json()
    assert f"suspension:{item['id']}" not in [entry["id"] for entry in inbox["items"]]


def test_K_revert_restores_a_stale_step_as_stale(ab):
    client, _workspaces, project_id, root = ab
    first = start(client, project_id, **ONE)
    wait_state(client, project_id, first["run_id"], "completed")
    client.post(f"/api/v1/projects/{project_id}/autobuild/runs/{first['run_id']}/ledger/accept-high-confidence")
    main_write(root, "research/补充资料.md", "# 补充资料\n\n合成\n", "research: 补充")
    main_write(root, "ontology/object/对象1.md", obj("对象1", "用户改过"), "web: 改对象1")

    def stages():
        flow = client.get(f"/api/v1/projects/{project_id}/flow").json()
        states = {node["id"]: node["state"] for node in flow["nodes"]}
        return {"object": states["core.object"], "operation": states["core.operation"]}

    before = stages()
    assert before["object"] == "stale"
    second = start(client, project_id, **ONE)
    wait_state(client, project_id, second["run_id"], "completed")
    # 撤回提取对象：对象回到用户改过的样子，提取对象的确认记录放回运行前的（仍是过期）
    reverted = client.post(f"/api/v1/projects/{project_id}/autobuild/runs/{second['run_id']}/slices/core.object/revert")
    assert reverted.status_code == 200, reverted.text
    assert "用户改过" in (root / "ontology/object/对象1.md").read_text(encoding="utf-8")
    assert stages()["object"] == "stale"


def test_L_revert_removes_extra_entries_and_keeps_the_blueprint(ab):
    """新条目不再记进蓝图（F8），撤回提取对象时这一步顺手建的条目一并撤掉，蓝图不动。"""
    import json

    client, _workspaces, project_id, root = ab

    def extra(ctx):
        (Path(ctx.cwd) / "ontology/object/额外对象.md").write_text(obj("额外对象", "这一次顺手建的"), encoding="utf-8")

    AutoEngine.hooks["/ontology-extract-object"] = [extra]
    before = (root / "research/blueprint.json").read_text(encoding="utf-8")
    run = start(client, project_id, **ONE)
    wait_state(client, project_id, run["run_id"], "completed")
    assert (root / "research/blueprint.json").read_text(encoding="utf-8") == before
    assert (root / "ontology/object/额外对象.md").is_file()
    versions = int(git(root, "rev-list", "--first-parent", "--count", "HEAD").strip())
    base = f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}"
    assert client.post(f"{base}/slices/core.operation/revert").status_code == 200  # 倒序撤回：先撤提取操作
    reverted = client.post(f"{base}/slices/core.object/revert")
    assert reverted.status_code == 200, reverted.text
    assert int(git(root, "rev-list", "--first-parent", "--count", "HEAD").strip()) == versions + 2
    doc = json.loads((root / "research/blueprint.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in doc["slices"]] == ["all"] and "对象1" in doc["slices"][0]["objects"]
    assert "额外对象" not in doc["slices"][0]["objects"]
    assert not (root / "ontology/object/额外对象.md").exists()


def test_revert_interrupted_after_the_commit_is_finished_on_retry(ab, monkeypatch):
    """推断：反向提交已经写进主线、记录还没标撤回时出错；再撤一次把记录补上，不撞 later_changes，也不再写一次。"""
    from app.services.autobuild import review

    client, _workspaces, project_id, root = ab
    run = start(client, project_id, **ONE)
    wait_state(client, project_id, run["run_id"], "completed")
    real = review._after_revert

    def broken(*args, **kwargs):
        raise RuntimeError("合成故障")

    monkeypatch.setattr(review, "_after_revert", broken)
    url = f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}/slices/core.operation/revert"
    with pytest.raises(RuntimeError):
        client.post(url)
    assert git(root, "log", "-1", "--format=%s").startswith("revert: 撤回")
    monkeypatch.setattr(review, "_after_revert", real)
    again = client.post(url)
    assert again.status_code == 200, again.text
    assert sum(1 for line in git(root, "log", "--format=%s").splitlines() if line.startswith("revert: 撤回")) == 1
    assert store.get(project_id, run["run_id"])["slices"]["core.operation"]["reverted"]


def test_revert_interrupted_before_the_changeset_is_marked_is_finished_on_retry(ab, monkeypatch):
    """推断：反向提交写完、变更集还没记「已撤回」就出错；再撤一次认出主线上那个反向提交，不撞 later_changes。"""
    from app.kernel.changesets import store as changeset_store

    client, _workspaces, project_id, root = ab
    run = start(client, project_id, **ONE)
    wait_state(client, project_id, run["run_id"], "completed")
    real = changeset_store.update

    def broken(root_, changeset_id, **fields):
        if "reverted" in fields:
            raise RuntimeError("合成故障")
        return real(root_, changeset_id, **fields)

    monkeypatch.setattr(changeset_store, "update", broken)
    url = f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}/slices/core.operation/revert"
    with pytest.raises(RuntimeError):
        client.post(url)
    monkeypatch.setattr(changeset_store, "update", real)
    again = client.post(url)
    assert again.status_code == 200, again.text
    reverts = [line.split(" ", 1)[0] for line in git(root, "log", "--format=%H %s").splitlines()
               if line.split(" ", 1)[1].startswith("revert: 撤回")]
    assert reverts == [again.json()["commit"]]
    assert store.get(project_id, run["run_id"])["slices"]["core.operation"]["reverted"]


def test_revert_interrupted_by_a_shutdown_is_finished_at_startup(ab, monkeypatch):
    """推断：撤回写完反向提交就停了机——启动恢复按主线上的反向提交补记，这一步记为已撤回、不再提供撤回。"""
    from app.kernel.changesets import store as changeset_store
    from app.services.autobuild import runner as runner_module

    client, workspaces, project_id, root = ab
    run = start(client, project_id, **ONE)
    wait_state(client, project_id, run["run_id"], "completed")
    real = changeset_store.update

    def broken(root_, changeset_id, **fields):
        if "reverted" in fields:
            raise RuntimeError("合成故障")
        return real(root_, changeset_id, **fields)

    monkeypatch.setattr(changeset_store, "update", broken)
    with pytest.raises(RuntimeError):
        client.post(f"/api/v1/projects/{project_id}/autobuild/runs/{run['run_id']}/slices/core.operation/revert")
    monkeypatch.setattr(changeset_store, "update", real)
    report = runner_module.startup_sweep(workspaces)
    assert report is not None and "补完 1 次撤回" in report["detail"], report
    info = store.get(project_id, run["run_id"])["slices"]["core.operation"]
    assert info["reverted"]["commit"] == git(root, "log", "-1", "--format=%H", "--grep", "^revert: 撤回").strip()
    assert runner_module.startup_sweep(workspaces) is None


def test_snapshot_sees_a_same_size_edit_made_in_the_same_second_as_the_checkout(tmp_path):
    """附带（排查 K 的偶发失败时发现）：快照拷索引时没保留时间戳，git 的同秒防护失效；
    同一秒里刚检出又被改成同样长度的文件被当成没改，变更集被悄悄关掉。"""
    import os
    import time

    from app.kernel.changesets import worktree

    repo = tmp_path / "copy"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "core.trustctime", "false")
    target = repo / "ontology/object/对象1.md"
    target.parent.mkdir(parents=True)
    target.write_text(obj("对象1", "用户改过"), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "base")
    head_tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
    second = int(time.time()) - 30
    os.utime(target, (second, second))
    git(repo, "update-index", "--refresh")
    # 检出与写索引在同一秒（一轮开始时跟上主线），助手随后在这一秒里写了同样长度的内容
    os.utime(repo / ".git" / "index", (second, second))
    target.write_text(obj("对象1", "合成对象"), encoding="utf-8")
    os.utime(target, (second, second))
    assert git(repo, "--no-optional-locks", "status", "--porcelain").strip()
    assert worktree.snapshot(repo) != head_tree
