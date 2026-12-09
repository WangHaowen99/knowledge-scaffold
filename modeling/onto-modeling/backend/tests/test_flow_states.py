"""节点状态与统一下一步（详设 6.6、6.9、6.10；方案 D13、D15、D16；契约 FL-01～FL-05、7.8）。

- 8 种状态：未就绪、可开始、进行中、待确认、已确认、过期、已跳过、被挡住；需复核（节点升级、导入）；
- 进度不再因为文件落盘就打勾：助手副本里的改动确认生效之后才算；
- FL-03～FL-05：跳过、恢复（只对可选节点）、开始节点（等价于 S-20）；
- `state_helper suggest` 与 FL-02、宿主注入给出同一个下一步。

测试数据全部为合成内容；假引擎不起真实 CLI。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.kernel.changesets import service as changesets
from app.main import app
from app.routers import sessions as session_routes
from app.services import agent_sessions, auth, streams
from app.services.agent_sessions import SessionManager
from app.services.flow import model as flow_model
from app.services.flow import state as node_state
from app.services.flow import view
from app.services.session_host import exec_records, injection, next_steps
from app.services.workspace import WorkspaceManager
from tests import proc
from tests.test_changesets import agent_write, main_write, obj
from tests.test_session_host import FakeEngine, lock, release, result, settle

@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ENABLED", False)
    monkeypatch.setattr(config, "BACKUP_INTERVAL_HOURS", 0)
    workspaces = WorkspaceManager(tmp_path / "data", Path(config.ASSETS_DIR))
    monkeypatch.setattr(deps, "workspaces", workspaces)
    monkeypatch.setattr(changesets, "_activity_provider", None)
    manager = SessionManager()
    monkeypatch.setattr(manager, "_engine_class_for", lambda pid: FakeEngine)
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(session_routes, "manager", manager)
    FakeEngine.scripts, FakeEngine.sent = [], []
    streams.reset_all()
    with TestClient(app) as client:
        monkeypatch.setattr(changesets, "_activity_provider", None)
        project_id = workspaces.create_project("节点状态", owner="employee_0001")["id"]
        root = workspaces.project_root(project_id)
        yield client, workspaces, manager, project_id, root
    streams.reset_all()


def states(root: Path) -> dict:
    return {node["id"]: node["state"] for node in view.build(root)["nodes"]}


def test_states_follow_exec_records_changesets_and_mainline(env, monkeypatch):
    _client, workspaces, _manager, project_id, root = env
    first = states(root)
    assert first["core.research"] == "ready" and first["core.object"] == "not_ready"
    assert first["core.operation"] == "not_ready"
    # 进行中：有没结束的执行记录（提取对象的命令记在提取对象上；不再记分段与步骤）
    flow = flow_model.load_for(root)
    record = exec_records.start(project_id, "default", root=root, flow=flow, command="/ontology-extract-object",
                                command_name="extract-object")
    assert record["node"]["id"] == "core.object" and record["command_label"] == "提取对象"
    assert not {"slice", "step"} & set(record)
    assert states(root)["core.object"] == "running" and states(root)["core.operation"] == "not_ready"
    exec_records.update(project_id, record["id"], state="done")
    # 待确认：节点的改动在这一轮还没合入的变更集里（合入前的一瞬）；主线上还没有，进度不打勾
    copy = changesets.copy_for_turn(workspaces, project_id, root)
    agent_write(copy, "ontology/object/门店.md", obj("门店", "合成门店"), commit="agent: 门店")
    agent_write(copy, "ontology/operation/补货.md", "# 补货\n\n## 业务描述\n\n合成\n", commit="agent: 补货")
    changesets.observe(workspaces, project_id, running=False, conversation_id="default", exec_record=record)
    built = view.build(root)
    node = next(item for item in built["nodes"] if item["id"] == "core.object")
    assert node["state"] == "pending_confirm" and node["display_state"] == "pending"
    progress_before = built["progress"]["done"]
    # F3：没有「修改待确认」的提示，建议条也不出「确认生效」
    assert not [item for item in built["notices"] if item["kind"] in ("pending_changeset", "changeset_conflict")]
    assert built["suggestions"]["mode"] != "pending_confirm"
    assert (built["suggestions"].get("primary") or {}).get("action", {}).get("type") != "merge_changeset"
    # 已确认：合入之后主线满足完成判定，进度才打勾
    monkeypatch.setattr(changesets.gates, "compare", lambda *args, **kwargs: {"errors": 0, "warnings": 0, "findings": []})
    changesets.merge(workspaces, project_id, "cs-1", actor="employee_0001")
    from app import wiring

    merged = changesets.get(workspaces, project_id, "cs-1")
    assert merged["nodes"] == ["core.object"] and "slice_steps" not in merged
    wiring._confirm_nodes(project_id, merged["nodes"], merged)
    after = view.build(root)
    found = {item["id"]: item["state"] for item in after["nodes"]}
    # 这一轮顺带写的操作也在主线上了：提取操作第一次看到就记基线
    assert found["core.object"] == "confirmed" and found["core.operation"] == "confirmed"
    assert after["slices"] == []
    assert after["progress"]["done"] == progress_before + 2


def test_autobuild_confirmation_keeps_baseline_during_refresh(env, monkeypatch):
    """合成场景：合入后的刷新仍拿到旧完成判定时，不能删掉自主构建的确认基线。"""
    from app import wiring

    _client, _workspaces, _manager, project_id, root = env
    main_write(root, "ontology/object/object_a.md", obj("object_a", "合成对象"))
    flow = flow_model.load_for(root)
    confirm = node_state.confirm

    def refresh_after_confirmation(*args, **kwargs):
        confirm(*args, **kwargs)
        node_state.compute(root, flow, {}, project_id=project_id)

    monkeypatch.setattr(node_state, "confirm", refresh_after_confirmation)
    wiring._confirm_nodes(project_id, ["core.object"], {
        "needs_review": True, "run_id": "run-1", "slice_id": "core.object", "paths": [],
    })
    saved = node_state.load(root)["nodes"]["core.object"]
    assert isinstance(saved["fp"], str) and saved["sig"] and saved["rev"]
    built = node_state.compute(root, flow, {"core.object": True}, project_id=project_id)
    assert built["core.object"]["display_state"] == "auto"
    assert saved["needs_review"]["source"] == "autobuild"
    # 后来真的改了输入，仍须显示过期，不能靠复核标记掩盖变化。
    main_write(root, "research/update.md", "# 合成资料\n\n新增合成要求。\n")
    built = node_state.compute(root, flow, {"core.object": True}, project_id=project_id)
    assert built["core.object"]["display_state"] == "stale"


def test_stale_when_upstream_fingerprint_changes(env):
    _client, workspaces, _manager, project_id, root = env
    main_write(root, "ontology/object/门店.md", obj("门店", "合成门店"))
    main_write(root, "ontology/operation/补货.md", "# 补货\n\n## 业务描述\n\n合成\n")
    assert states(root)["core.operation"] == "confirmed"  # 存量：第一次看到直接记基线
    main_write(root, "ontology/object/仓库.md", obj("仓库", "上游变了"))
    built = view.build(root)
    model = next(item for item in built["nodes"] if item["id"] == "core.operation")
    assert model["state"] == "stale" and model["actions"][0]["kind"] == "refresh"
    # 过期的按钮也叫节点名（和建议条、全部命令一个叫法），哪类变了写在 reason
    assert (model["actions"][0]["label"], model["actions"][0]["reason"]) == ("提取操作", "对象清单有变化")
    assert next(item for item in built["nodes"] if item["id"] == "core.object")["state"] == "confirmed"
    stale = [item for item in [built["suggestions"]["primary"], *built["suggestions"]["secondary"]]
             if item["id"].startswith("refresh:core.operation")]
    assert stale and stale[0]["priority"] == 2
    assert stale[0]["action"]["command"] == "/ontology-extract-operation"  # 刷新过期的节点
    # 按钮叫节点名，哪类变了写在说明行；新增对象是对象清单变了（ADR-0102）
    assert stale[0]["label"] == "提取操作" and built["suggestions"]["note"] == stale[0]["reason"] == "对象清单有变化"
    # 重新跑过（这一轮合入）：按新的上游重记基线
    node_state.confirm(root, flow_model.load_for(root), ["core.operation"])
    assert states(root)["core.operation"] == "confirmed"


def test_validation_fixing_an_object_does_not_push_re_extraction(env):
    """端到端验证发现：校验自动修复改了对象，提取操作过期，建议条主推刷新提取操作（整段重新提取）而不是主线下一步。
    校验在改动之后确认（报告写完、没有待处理），说明这批改动核对过了：不再推上游刷新。
    ADR-0102 起只改对象内容不再让提取操作过期。"""
    _client, _workspaces, _manager, _project_id, root = env
    main_write(root, "ontology/object/门店.md", obj("门店", "合成门店"))
    main_write(root, "ontology/operation/补货.md", "# 补货\n\n## 业务描述\n\n合成\n")
    assert states(root)["core.operation"] == "confirmed"
    main_write(root, "ontology/object/门店.md", obj("门店", "校验补了单位字段"), "fix: address rule check issues")
    main_write(root, "reports/20261102-120000-all-rule.md", "## 规则检查结果\n\n- ✅ ❌ [结构缺失] 门店缺单位\n",
               "fix: address rule check issues")
    built = view.build(root)
    got = {item["id"]: item["state"] for item in built["nodes"]}
    assert got["core.operation"] == "confirmed" and got["core.validate"] == "confirmed"
    assert got["core.object"] == "confirmed"  # 提取对象的上游是资料，校验改对象不让它过期
    suggested = [item["id"] for item in [built["suggestions"]["primary"], *built["suggestions"]["secondary"]] if item]
    assert not any(item.startswith("refresh:core.") and item != "refresh:core.validate" for item in suggested), suggested


def test_skip_restore_and_start_nodes(env):
    client, _workspaces, _manager, project_id, root = env
    base = f"/api/v1/projects/{project_id}/flow/nodes"
    assert client.post(f"{base}/core.object/skip", json={}).json()["code"] == "node_not_skippable"
    assert client.post(f"{base}/core.operation/skip", json={}).json()["code"] == "node_not_skippable"
    assert client.post(f"{base}/nope/skip", json={}).json()["code"] == "node_not_found"
    skipped = client.post(f"{base}/core.metric/skip", json={"reason": "没有指标"})
    assert skipped.status_code == 200 and skipped.json()["node"]["state"] == "skipped"
    assert skipped.json()["node"]["display_state"] == "skipped" and skipped.json()["flow_hash"]
    restored = client.post(f"{base}/core.metric/restore", json={})
    assert restored.json()["node"]["state"] != "skipped"
    assert client.post(f"{base}/core.metric/restore", json={}).json()["code"] == "node_not_skipped"
    started = client.post(f"{base}/core.research/start", json={"origin": {"page": "wb-l2", "label": "开始"}})
    assert started.status_code == 202, started.text
    assert started.json()["task"]["title"].startswith("助手正在执行「")


def test_blocked_by_an_unconfirmed_gate(tmp_path):
    root = tmp_path / "data" / "workspaces" / "gate"
    root.mkdir(parents=True)
    proc.run(["git", "init", "-q"], cwd=root, check=True)
    flow = {"nodes": [
        {"id": "core.a", "title": "甲", "done": ["a"]},
        {"id": "x.gate", "title": "关卡", "placement": "gate", "after": "core.a", "done": ["g"],
         "blocks": ["core.b"]},
        {"id": "core.b", "title": "乙", "after": "core.a", "done": ["b"]},
    ], "probes": {}}
    result = node_state.compute(root, flow, {"core.a": True, "x.gate": False, "core.b": False}, persist=False)
    assert result["core.b"]["state"] == "blocked" and result["x.gate"]["state"] == "ready"
    result = node_state.compute(root, flow, {"core.a": True, "x.gate": True, "core.b": False}, persist=False)
    assert result["core.b"]["state"] == "ready"


def _gate_root(tmp_path: Path) -> Path:
    root = tmp_path / "data" / "workspaces" / "gate-stale"
    (root / "ontology" / "object").mkdir(parents=True)
    proc.run(["git", "init", "-q"], cwd=root, check=True)
    _commit_file(root, "ontology/object/甲.md", "# 甲\n")
    return root


def _commit_file(root: Path, rel: str, text: str) -> None:
    (root / rel).write_text(text, encoding="utf-8")
    proc.run(["git", "add", rel], cwd=root, check=True)
    proc.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", rel], cwd=root, check=True)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("report_changed", [False, True])
def test_research_index_refresh_preserves_real_report_changes(tmp_path, legacy, report_changed):
    """合成报告：目录和蓝图更新不让提取过期，旧基线迁移也不能掩盖正文变更。"""
    root = _gate_root(tmp_path)
    (root / "research").mkdir()
    _commit_file(root, "research/index.md", "# 合成资料分析目录\n")
    _commit_file(root, "research/report_a.md", "# 合成资料分析\n原始合成要求。\n")
    flow = {"nodes": [{"id": "core.object", "done": ["object"], "stale_on": ["research"]}], "probes": {}}
    hits = {"core.object": True}
    node_state.compute(root, flow, hits)
    stored = node_state.load(root)
    if legacy:
        tree = proc.git(root, "ls-tree", "-r", "HEAD", "--", "research")
        old_fp = hashlib.sha256(tree.encode("utf-8")).hexdigest()[:16]
        stored["nodes"]["core.object"].update(fp=old_fp, kinds={"research": old_fp})
        stored["nodes"]["core.object"].pop("fp_version")
        node_state.save(root, stored)
    baseline = stored["nodes"]["core.object"]["rev"]
    _commit_file(root, "research/blueprint.json", '{"questions": []}\n')
    _commit_file(root, "research/index.md", "# 合成资料分析目录\n- report_a.md\n- blueprint.json\n")
    if report_changed:
        _commit_file(root, "research/report_a.md", "# 合成资料分析\n新增合成要求。\n")
    result = node_state.compute(root, flow, hits)["core.object"]
    assert result["state"] == ("stale" if report_changed else "confirmed")
    if report_changed:
        assert result["changed"] == ["research"]
    saved = node_state.load(root)["nodes"]["core.object"]
    assert saved["rev"] == baseline
    assert saved["fp_version"] == node_state.FINGERPRINT_VERSION
    assert node_state.fingerprint(root, ["research"], rev=baseline) == saved["fp"]


def test_stale_gate_blocks_publish_but_not_modeling_steps(tmp_path):
    """关卡过期：发布前的关卡按没过算，发布被挡（网页、MCP 的发布检查本来就挡，导航栏跟着一致）；
    挂在建模中间步骤前的关卡过期照旧不挡，免得改一个对象就卡住后面的建模（发布前还会再挡）。"""
    root = _gate_root(tmp_path)
    flow = {"nodes": [
        {"id": "core.a", "title": "甲", "done": ["a"]},
        {"id": "x.gate", "title": "发布前检查", "after": "core.a", "done": ["g"], "stale_on": ["object"],
         "blocks": ["core.publish"]},
        {"id": "x.mid", "title": "中间检查", "after": "core.a", "done": ["m"], "stale_on": ["object"],
         "blocks": ["core.b"]},
        {"id": "core.b", "title": "乙", "after": "core.a", "done": ["b"]},
        {"id": "core.publish", "title": "发布", "after": "core.b", "done": ["p"]},
    ], "probes": {}}
    hits = {"core.a": True, "x.gate": True, "x.mid": True, "core.b": True, "core.publish": False}
    result = node_state.compute(root, flow, hits)
    assert result["core.publish"]["state"] == "ready" and result["x.gate"]["state"] == "confirmed"
    _commit_file(root, "ontology/object/乙.md", "# 乙\n")
    result = node_state.compute(root, flow, {**hits, "core.b": False})
    assert result["x.gate"]["state"] == "stale" and result["x.mid"]["state"] == "stale"
    assert result["core.publish"]["state"] == "blocked"
    assert result["core.b"]["state"] == "ready"


def test_plugin_node_method_change_makes_it_stale_core_untouched(tmp_path):
    """插件节点的做法（脚本、主命令内容）变了：结论作废、按过期处理，原因第一类是「做法」；只改节点名不算；
    core 节点不比（core 升级照旧按完成判定签名标需复核）；签名上线前的老记录第一次只记基线。"""
    root = _gate_root(tmp_path)
    scripts, commands = root / ".claude" / "scripts", root / ".claude" / "commands"
    scripts.mkdir(parents=True)
    commands.mkdir(parents=True)
    (scripts / "lint.py").write_text("print('ok')\n", encoding="utf-8")
    (commands / "x-review.md").write_text("按规则复核\n", encoding="utf-8")
    (commands / "ontology-a.md").write_text("做甲\n", encoding="utf-8")
    flow = {"nodes": [
        {"id": "core.a", "title": "甲", "done": ["a"], "actions": [{"label": "甲", "command": "/ontology-a"}]},
        {"id": "x.lint", "title": "检查", "pack": "x", "kind": "script", "after": "core.a", "done": ["l"],
         "script": {"name": "lint.py", "inputs": ["ontology/object/*.md"], "output": "reports/lint.md"}},
        {"id": "x.review", "title": "复核", "pack": "x", "after": "core.a", "done": ["r"],
         "actions": [{"label": "复核", "command": "/x-review 全部"}]},
    ], "probes": {}}
    hits = {"core.a": True, "x.lint": True, "x.review": True}
    node_state.compute(root, flow, hits)
    stored = node_state.load(root)["nodes"]
    assert stored["x.lint"]["def"] and stored["x.review"]["def"] and "def" not in stored["core.a"]

    renamed = {**flow, "nodes": [{**node, "title": node["title"] + "（新）"} for node in flow["nodes"]]}
    assert {k: v["state"] for k, v in node_state.compute(root, renamed, hits).items()} == {
        "core.a": "confirmed", "x.lint": "confirmed", "x.review": "confirmed"}

    (scripts / "lint.py").write_text("print('新规则')\n", encoding="utf-8")
    (commands / "x-review.md").write_text("按新规则复核\n", encoding="utf-8")
    (commands / "ontology-a.md").write_text("换个说法做甲\n", encoding="utf-8")
    result = node_state.compute(root, flow, hits)
    assert result["x.lint"]["state"] == "stale" and result["x.lint"]["changed"][0] == node_state.DEFINITION
    assert result["x.review"]["state"] == "stale" and result["core.a"]["state"] == "confirmed"

    node_state.confirm(root, flow, ["x.lint", "x.review"])  # 重跑合入后放行
    assert {node_state.compute(root, flow, hits)[k]["state"] for k in ("x.lint", "x.review")} == {"confirmed"}

    # 老记录没有签名：第一次只记基线
    stored = node_state.load(root)
    stored["nodes"]["x.lint"].pop("def")
    node_state.save(root, stored)
    assert node_state.compute(root, flow, hits)["x.lint"]["state"] == "confirmed"
    assert node_state.load(root)["nodes"]["x.lint"]["def"]


def test_plugin_confirmation_keeps_definition_and_autobuild_review(tmp_path):
    """合成插件：自主构建确认须同时保存做法签名和复核标记；做法更新后仍须过期。"""
    root = _gate_root(tmp_path)
    command = root / ".claude" / "commands" / "x-review.md"
    command.parent.mkdir(parents=True)
    command.write_text("合成复核规则\n", encoding="utf-8")
    flow = {"nodes": [{"id": "x.review", "pack": "x", "done": ["r"],
                       "actions": [{"command": "/x-review"}]}], "probes": {}}
    review = {"source": "autobuild", "run_id": "run-1"}
    node_state.confirm(root, flow, ["x.review"], review=review)
    saved = node_state.load(root)["nodes"]["x.review"]
    assert saved["def"] == node_state.definition_signature(root, flow["nodes"][0])
    assert saved["needs_review"] == review
    assert node_state.compute(root, flow, {"x.review": True})["x.review"]["display_state"] == "auto"

    command.write_text("更新后的合成复核规则\n", encoding="utf-8")
    changed = node_state.compute(root, flow, {"x.review": True})["x.review"]
    assert changed["state"] == "stale" and node_state.DEFINITION in changed["changed"]
    node_state.confirm(root, flow, ["x.review"])
    assert "needs_review" not in node_state.load(root)["nodes"]["x.review"]
    assert node_state.compute(root, flow, {"x.review": True})["x.review"]["state"] == "confirmed"


def test_needs_review_after_upgrade_and_import(env):
    _client, _workspaces, _manager, _project_id, root = env
    main_write(root, "ontology/object/门店.md", obj("门店", "合成门店"))
    main_write(root, "ontology/operation/补货.md", "# 补货\n\n## 业务描述\n\n合成\n")
    flow = flow_model.load_for(root)
    hits = flow_model.flow_state(root).node_hits(flow, root)
    assert node_state.compute(root, flow, hits)["core.operation"]["flags"]["needs_review"] is False
    # 节点升级：完成判定变了，旧的「已确认」标需复核
    upgraded = json.loads(json.dumps(flow))
    next(node for node in upgraded["nodes"] if node["id"] == "core.operation")["done"] = ["operation", "rule"]
    upgraded_hits = {**hits, "core.operation": True}
    item = node_state.compute(root, upgraded, upgraded_hits)["core.operation"]
    assert item["flags"] == {"needs_review": True, "review_source": "upgrade", "disabled": False, "backfill": False}
    assert item["display_state"] == "needs_review"
    assert node_state.reviews(root)[0]["source"] == "upgrade"
    assert node_state.accept_review(root, "core.operation") is True
    # 导入的产物
    assert node_state.mark_imported(root) == ["core.object", "core.operation"]
    assert node_state.reviews(root)[0]["source"] == "import"
    # 自主构建（P3 调）：显示为「自主完成」
    node_state.mark_needs_review(root, ["core.operation"], "autobuild", run_id="run-1", slice_id="s1")
    assert node_state.compute(root, flow, hits)["core.operation"]["display_state"] == "auto"
    with pytest.raises(ValueError):
        node_state.mark_needs_review(root, ["core.operation"], "bogus")


def test_state_helper_suggest_matches_flow_and_host_injection(env):
    """D16：一轮结束后，界面建议条（FL-02）、宿主注入、助手收尾的 state_helper suggest 给同一个下一步。"""
    client, workspaces, manager, project_id, root = env

    def work(ctx):
        agent_write(Path(ctx.cwd), "ontology/object/门店.md", obj("门店", "合成门店"), commit="agent: 门店")

    FakeEngine.scripts = [[lock("extract-object", "objects"), work, release("extract-object"), result()]]

    async def turn():
        await manager.send(project_id, root, "/ontology-extract-object", username="employee_0001")
        await settle(manager, project_id)
        await manager.shutdown()

    asyncio.run(turn())
    copy = changesets.existing_copy(root)
    assert copy is not None and (copy / ".onto" / "run" / "flow-state.json").is_file()
    from_ui = client.get(f"/api/v1/projects/{project_id}/flow/suggestions").json()
    from_helper = next_steps.suggest(copy)
    assert from_helper == {key: value for key, value in from_ui.items() if key != "rev"}  # 版本号只有后端给
    # F3：这一轮结束已经合入，建议条直接给下一步
    assert from_ui["mode"] == "normal" and from_ui["primary"]["label"] != "确认生效"
    assert len([from_ui["primary"], *from_ui["secondary"]]) <= 3
    hint = injection.next_step_hint(copy)
    labels = [item["label"] for item in [from_ui["primary"], *from_ui["secondary"]]]
    assert hint and all(label in hint for label in labels)
    # 命令行接口不变：detect-stage、check-prereq 仍输出旧阶段名与 ok/missing
    helper = ["python3", str(copy / ".claude" / "scripts" / "state_helper.py")]
    stage = proc.run([*helper, "detect-stage"], cwd=copy, capture_output=True, text=True).stdout.strip()
    assert stage in flow_model.flow_state(root).stage_names(flow_model.load_for(root))
    prereq = proc.run([*helper, "check-prereq", "extract-operation"], cwd=copy, capture_output=True,
                      text=True).stdout.strip()
    assert prereq == "ok" or prereq.startswith("missing:")
