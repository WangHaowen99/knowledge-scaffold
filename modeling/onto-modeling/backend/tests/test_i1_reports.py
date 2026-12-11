"""I1：报告页（RP-01～RP-06），收录 reports/ 的检查报告、research/ 的资料分析报告与内核算的链接检查；
资料分析小结卡的「看报告」指向资料分析报告。测试数据全部为合成内容，假引擎不起真实 CLI。
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.main import app
from app.routers import sessions as session_routes
from app.services import agent_sessions, auth, streams
from app.services.agent_sessions import SessionManager
from app.services.flow import blueprint as blueprint_service
from app.services.workspace import WorkspaceManager
from tests.test_changesets import main_write
from tests.test_i1_research_view import NOTE, REPORT
from tests.test_session_host import FakeEngine

RULE_REPORT = """# 规则检查报告 · 全量

范围：全部条目

## 错误
- [ ] E-ROUTE-01 操作[[受理补货申请]]的输出没有交接对象
- [x] E-SRC-02 对象「超量清单」缺少数据来源

## 警告
- [ ] W-REF-03 规则引用了未定义的对象
"""


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(auth, "ENABLED", False)
    monkeypatch.setattr(config, "BACKUP_INTERVAL_HOURS", 0)
    workspaces = WorkspaceManager(tmp_path / "data", Path(config.ASSETS_DIR))
    monkeypatch.setattr(deps, "workspaces", workspaces)
    manager = SessionManager()
    monkeypatch.setattr(manager, "_engine_class_for", lambda pid: FakeEngine)
    monkeypatch.setattr(agent_sessions, "manager", manager)
    monkeypatch.setattr(session_routes, "manager", manager)
    FakeEngine.scripts, FakeEngine.sent = [], []
    streams.reset_all()
    with TestClient(app) as client:
        project_id = workspaces.create_project("报告", owner="employee_0001")["id"]
        root = workspaces.project_root(project_id)
        base = f"/api/v1/projects/{project_id}"
        assert client.post(f"{base}/resources", files={"file": ("01-补货说明.md", NOTE.encode())}).status_code == 201
        main_write(root, "reports/20261102-120000-all-rule.md", RULE_REPORT, "validate: 合成报告")
        main_write(root, "ontology/operation/受理补货申请.md", "# 受理补货申请\n\n## 逻辑描述\n\n合成。\n", "web: 合成操作")
        main_write(root, "research/20261102-合成补货.md", REPORT, "research: 合成补货")
        yield client, workspaces, project_id, root, base
    streams.reset_all()


def _sent(prefix: str) -> str:
    for _ in range(300):
        found = [text for text in FakeEngine.sent if text.startswith(prefix)]
        if found:
            return found[-1]
        time.sleep(0.01)
    raise AssertionError(FakeEngine.sent)


def test_list_detail_items_and_raw(env):
    client, _workspaces, _pid, _root, base = env
    listed = client.get(f"{base}/reports").json()
    by_id = {item["id"]: item for item in listed["items"]}
    # 工作区模板自带的 reports/index.md 是占位索引，不算报告
    assert not any(item["path"].endswith("/index.md") for item in listed["items"])
    rule = by_id["20261102-120000-all-rule"]
    assert rule == {"id": "20261102-120000-all-rule", "name": "规则检查报告 · 全量", "type": "rule", "type_label": "规则",
                    "at": rule["at"], "summary": "错误 1 · 警告 1", "path": "reports/20261102-120000-all-rule.md"}
    research = by_id["research:20261102-合成补货"]
    assert research["type"] == "research" and research["path"] == "research/20261102-合成补货.md"
    assert research["summary"] == "核验 2/4"
    assert [item["id"] for item in client.get(f"{base}/reports", params={"type": "research"}).json()["items"]] == [
        "research:20261102-合成补货"]
    detail = client.get(f"{base}/reports/20261102-120000-all-rule").json()
    assert detail["progress"] == {"handled": 1, "total": 3} and detail["mode"] == "full"
    assert detail["scope_text"] == "全部条目" and detail["duration_ms"] is None
    first = detail["items"][0]
    assert first["code"] == "E-ROUTE-01" and first["level"] == "error" and first["status"] == "pending"
    assert first["text"] == "操作[[受理补货申请]]的输出没有交接对象"
    assert first["location"]["target"]["id"] == "operation:受理补货申请" and first["location"]["page"] == "studio-table"
    assert detail["items"][1]["status"] == "fixed" and detail["items"][2]["level"] == "warning"
    assert set(detail) >= {"id", "name", "type", "type_label", "at", "summary", "path", "scope_text", "mode",
                           "duration_ms", "previous", "progress", "items", "items_next_cursor", "repair",
                           "arbitration", "extras"}
    items = client.get(f"{base}/reports/20261102-120000-all-rule/items", params={"level": "error"}).json()
    assert [item["code"] for item in items["items"]] == ["E-ROUTE-01", "E-SRC-02"]
    assert items["counts"] == {"error": 2, "warning": 1, "fixed": 1, "skipped": 0}
    assert client.get(f"{base}/reports/20261102-120000-all-rule/items", params={"status": "x"}).status_code == 400
    raw = client.get(f"{base}/reports/20261102-120000-all-rule/raw").json()
    assert raw == {"path": "reports/20261102-120000-all-rule.md", "content_md": RULE_REPORT, "truncated": False}
    assert client.get(f"{base}/reports/没有").json()["code"] == "not_found"
    assert client.get(f"{base}/reports/../ontology/x").status_code == 404


def test_schema_bound_results_are_not_reported_as_errors(env):
    client, _manager, _pid, root, base = env
    text = "# 数据表对照\n\n已绑定 3 · 对不上 0\n\n## 已绑定\n- 合成对象 ← synthetic_items（2 个属性）\n"
    main_write(root, "reports/schema-reconcile.md", text, "test: synthetic schema report")
    detail = client.get(f"{base}/reports/schema-reconcile").json()
    assert detail["items"] == [] and detail["summary"] == "没有问题"
    main_write(root, "reports/schema-reconcile.md", text + "- ❌ 合成字段类型冲突\n", "test: synthetic schema issue")
    detail = client.get(f"{base}/reports/schema-reconcile").json()
    assert len(detail["items"]) == 1 and detail["summary"] == "错误 1"


def test_research_report_and_summary_card(env):
    client, _workspaces, _pid, root, base = env
    got = client.get(f"{base}/reports/research%3A20261102-合成补货").json()
    assert got["type"] == "research" and got["mode"] == "research" and got["items"] == []
    assert got["progress"] == {"handled": 2, "total": 4}
    extras = got["extras"]
    assert extras["total"] == 1 and extras["read_pct"] == 100
    assert extras["found"] == {"items": 4, "terms": 0, "rule_candidates": 1}
    assert extras["candidates"] == {"objects": 1, "rules": 1}
    assert extras["contradictions"] == {"total": 1, "resolved": 0}
    assert extras["purposes"] == [{"value": "auto", "count": 1}] and extras["verification"]["total"] == 4
    assert client.get(f"{base}/reports/research%3A20261102-合成补货/items").json()["items"] == []
    assert client.get(f"{base}/reports/research%3A20261102-合成补货/raw").json()["content_md"] == REPORT
    card = blueprint_service.research_card(root, "seed-research")
    assert card["report_id"] == "research:20261102-合成补货"
    assert card["open"] == {"kind": "page", "target": "reports", "ref": {"report": "research:20261102-合成补货"}}
    hits = client.get(f"{base}/search", params={"q": "合成补货", "groups": "reports"}).json()
    assert [item["target"]["report_id"] for item in hits["groups"][0]["items"]] == ["research:20261102-合成补货"]


def test_research_summary_counts_materials_and_verified_rows_without_extraction_segments(env, monkeypatch):
    from app.services.packs import contracts

    client, workspaces, pid, root, base = env
    module = contracts.module_for(root, "research_review")
    monkeypatch.setattr(module, "load_review", lambda _root: {
        "source_evidence": {
            "resource/others/01-补货说明.md": {"status": "ok", "anchors": [f"L{i}" for i in range(100)]},
            "resource/text/others/01-补货说明.md.md": {"status": "ok", "anchors": ["L1"]},
            "resource/materials.json": {"status": "ok", "anchors": ["L1"]},
        }
    })
    card = blueprint_service.research_card(root, "seed-research")
    checked = client.get(f"{base}/materials/verification").json()
    assert card["files"] == 1 and card["coverage_pct"] == 100
    assert card["verified_anchors"] == checked["passed"] == 2
    assert card["card_id"] == "seed-research"
    (root / "resource/others/unread.txt").write_text("合成未读资料。", encoding="utf-8")
    assert blueprint_service.research_card(root, "seed-research")["coverage_pct"] == 50


def test_saved_research_summary_is_reprojected_without_rewriting_timeline(env, monkeypatch):
    _client, workspaces, pid, root, _base = env
    monkeypatch.setattr(blueprint_service, "read", lambda *_args: {
        "root": root, "base": root, "doc": {},
    })
    original = [{"id": "event-1", "data": {
        "card_type": "research_summary", "card_id": "kept-card", "files": 99, "verified_anchors": 999,
    }}]
    refreshed = blueprint_service.refresh_cards(workspaces, pid, original)
    assert refreshed[0]["data"]["card_id"] == "kept-card"
    assert refreshed[0]["data"]["files"] == 1 and refreshed[0]["data"]["verified_anchors"] == 2
    assert original[0]["data"]["files"] == 99


def test_fix_and_recheck(env):
    client, _workspaces, _pid, _root, base = env
    fixed = client.post(f"{base}/reports/20261102-120000-all-rule/fix", json={"item_ids": ["1"]})
    assert fixed.status_code == 202, fixed.text
    assert fixed.json()["task"]["origin"]["page"] == "reports"
    text = _sent("/ontology-validate")
    assert "E-ROUTE-01" in text and "W-REF-03" not in text
    none_left = client.post(f"{base}/reports/20261102-120000-all-rule/fix", json={"item_ids": ["2"]})
    assert none_left.status_code == 400 and none_left.json()["code"] == "invalid_argument"
    link = client.post(f"{base}/reports/recheck", json={"kind": "link"})
    assert link.status_code == 200, link.text
    report = link.json()["report"]
    assert report["id"] == "link" and report["type"] == "link" and set(report["extras"]) == {"orphans", "unused", "dangling"}
    assert report["extras"]["orphans"] >= 1
    assert any(item["code"] == "LINK-ORPHAN" for item in report["items"])
    assert "link" in [item["id"] for item in client.get(f"{base}/reports").json()["items"]]
    assert client.get(f"{base}/reports/link").json()["summary"] == report["summary"]
    assert client.get(f"{base}/reports/link/raw").json()["content_md"].startswith("# 链接检查报告")
    again = client.post(f"{base}/reports/recheck", json={"kind": "link"}).json()["report"]
    assert again["previous"] == {"at": report["at"], "summary": report["summary"]}
    bad = client.post(f"{base}/reports/recheck", json={"kind": "bogus"})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_argument"


def test_search_material_preserves_exact_matching_line(env):
    client, _manager, _pid, root, base = env
    path = "resource/others/synthetic_search.md"
    main_write(root, path, "\n".join(["Synthetic prefix"] * 20 + ["synthetic_unique_match"]))
    body = client.get(f"{base}/search", params={"q": "synthetic_unique_match", "groups": "materials"}).json()
    hit = body["groups"][0]["items"][0]
    assert hit["params"] == {"anchor": f"file:{path}#L21"}
    assert hit["target"]["line"] == 21
    named = client.get(f"{base}/search", params={"q": "synthetic_search", "groups": "materials"}).json()["groups"][0]["items"][0]
    assert named["params"] == {"path": path}


@pytest.mark.parametrize("out_of_scope", [False, True])
def test_report_fix_waits_for_review_and_scope_is_enforced(env, monkeypatch, out_of_scope):
    from app.kernel.changesets import service, store, worktree
    from tests.test_changesets import agent_write, obj
    from tests.test_pack_host_wiring import wait
    from tests.test_session_host import result

    client, manager, pid, root, base = env
    main_write(root, "ontology/object/synthetic_selected.md", obj("synthetic_selected", "Synthetic original"))
    main_write(root, "reports/synthetic_repair.md", "# Synthetic check\n### object/synthetic_selected.md\n- ❌ Synthetic issue\n")
    head = worktree.rev(root)
    original = (root / "ontology/object/synthetic_selected.md").read_bytes()

    def write(ctx):
        agent_write(Path(ctx.cwd), "ontology/object/synthetic_selected.md", obj("synthetic_selected", "Synthetic repaired"))
        if out_of_scope:
            agent_write(Path(ctx.cwd), "ontology/object/synthetic_other.md", obj("synthetic_other", "Synthetic unrelated"))

    monkeypatch.setattr(service.repair, "full_checks", lambda *args: {"errors": 0, "warnings": 0, "findings": []})
    FakeEngine.scripts = [[write, result()]]
    response = client.post(f"{base}/reports/synthetic_repair/fix", json={"item_ids": ["1"]})
    assert response.status_code == 202, response.text
    wait(lambda: (store.current(root) or {}).get("state") == "pending_confirm"
         and (store.current(root) or {}).get("checks") is not None
         and not service.activity(pid).get("running"))
    pending = store.current(root)
    assert pending["repair_scope"]["paths"] == ["ontology/object/synthetic_selected.md"]
    assert worktree.rev(root) == head and (root / "ontology/object/synthetic_selected.md").read_bytes() == original
    request = {"expected_head": head, "expected_tree": pending["tree"]}
    applied = client.post(f"{base}/changesets/{pending['id']}/merge", json=request)
    if out_of_scope:
        assert applied.status_code == 422 and applied.json()["code"] == "repair_scope_exceeded"
        assert worktree.rev(root) == head
        assert not (root / "ontology/object/synthetic_other.md").exists()
    else:
        assert applied.status_code == 200, applied.text
        assert "Synthetic repaired" in (root / "ontology/object/synthetic_selected.md").read_text()
        assert client.post(f"{base}/changesets/{pending['id']}/merge", json=request).status_code == 409


def test_report_repair_routes_unlocated_items_to_report_only_review(env, monkeypatch):
    client, _manager, _pid, root, base = env
    captured = []

    async def dispatch(_pid, _root, _request, payload):
        captured.append(payload)
        return {"accepted": True}

    monkeypatch.setattr(session_routes, "dispatch_command", dispatch)
    response = client.post(f"{base}/reports/20261102-120000-all-rule/fix", json={"item_ids": ["3"]})
    assert response.status_code == 200, response.text
    scope = captured[0]["_repair_scope"]
    assert scope["mode"] == "report_review" and scope["paths"] == [] and scope["item_ids"] == ["3"]
    assert scope["report"] == "reports/20261102-120000-all-rule.md"
    assert "不修改本体" in captured[0]["text"]
    assert (root / scope["report"]).read_text(encoding="utf-8") == RULE_REPORT


@pytest.mark.parametrize("scenario_enabled", [True, False])
def test_legacy_report_dispatch_includes_every_resolved_operation(env, monkeypatch, scenario_enabled):
    from types import SimpleNamespace
    from app.kernel.artifacts import registry

    client, _manager, _pid, root, base = env
    for name in ("synthetic_flow_a", "synthetic_flow_b"):
        main_write(root, f"ontology/operation/{name}.md", f"# {name}\nSynthetic operation.\n")
        main_write(root, f"ontology/testcase/{name}.md", f"# Synthetic scenario: {name}\n")
    monkeypatch.setattr(registry, "get_type", lambda *_args: SimpleNamespace(
        path_for=lambda key: f"ontology/testcase/{key}.md") if scenario_enabled else None)
    main_write(root, "reports/synthetic_legacy-semantic.md",
               "## 回归检查\n- [ ] ⚠️ [输入不一致] 对应场景（synthetic_flow_a、synthetic_flow_b）缺少输入。\n")
    captured = []

    async def dispatch(_pid, _root, _request, payload):
        captured.append(payload)
        return {"accepted": True}

    monkeypatch.setattr(session_routes, "dispatch_command", dispatch)
    response = client.post(f"{base}/reports/synthetic_legacy-semantic/fix", json={"item_ids": ["1"]})
    assert response.status_code == 200, response.text
    expected = ["ontology/operation/synthetic_flow_a.md", "ontology/operation/synthetic_flow_b.md"]
    if scenario_enabled:
        expected += ["ontology/testcase/synthetic_flow_a.md", "ontology/testcase/synthetic_flow_b.md"]
    assert captured[0]["_repair_scope"]["paths"] == expected
    assert captured[0]["_repair_scope"]["item_ids"] == ["1"]


@pytest.mark.parametrize("failed", [False, True])
def test_empty_or_failed_report_repair_does_not_auto_apply(env, failed):
    from app.kernel.changesets import service, store, worktree
    from tests.test_changesets import agent_write, obj
    from tests.test_pack_host_wiring import wait
    from tests.test_session_host import result

    client, _manager, pid, root, base = env
    main_write(root, "ontology/object/synthetic_selected.md", obj("synthetic_selected", "Synthetic original"))
    main_write(root, "reports/synthetic_failure.md", "# Synthetic check\n### object/synthetic_selected.md\n- ❌ Synthetic issue\n")
    head = worktree.rev(root)

    def write(ctx):
        agent_write(Path(ctx.cwd), "ontology/object/synthetic_selected.md", obj("synthetic_selected", "Synthetic partial repair"))

    FakeEngine.scripts = [[write, result(is_error=True)] if failed else [result()]]
    response = client.post(f"{base}/reports/synthetic_failure/fix", json={"item_ids": ["1"]})
    assert response.status_code == 202, response.text
    wait(lambda: store.all_records(root) and store.all_records(root)[0].get("state") != "open"
         and not service.activity(pid).get("running"))
    record = store.all_records(root)[0]
    assert worktree.rev(root) == head
    if failed:
        applied = client.post(f"{base}/changesets/{record['id']}/merge", json={"expected_tree": record["tree"]})
        assert applied.status_code == 409 and applied.json()["code"] == "repair_failed"
        session = session_routes.manager.get(pid)
        session.state = "error"
        retried = client.post(f"{base}/conversations/{session.conversation_id}/retry", json={})
        assert retried.status_code == 409 and retried.json()["code"] == "repair_replan_required"
    else:
        assert record["state"] == "discarded" and store.current(root) is None


def test_skipped_items_count_as_handled_and_validation_completes(env):
    """端到端验证发现：用户明确选「跳过」的问题原来留 `[ ]`，校验完成不了、发布一直挡着。跳过记 ⏭️，修好的记 ✅ / 🔧：
    报告页算已处理，流程探针（只认 `[ ]`）算校验完成。"""
    from app.services.flow import view

    client, _workspaces, _pid, root, base = env
    main_write(root, "ontology/object/补货单.md", "# 补货单\n\n合成。\n", "web: 合成对象")
    main_write(root, "reports/20261102-130000-all-rule.md", """## 规则检查结果 2026-11-02 13:00 Asia/Shanghai

### operation/受理补货申请.md
- 🔧 ⚠️ [链接失效] [[补货]] 没有对应文件 → 已自动修复
- ✅ ❌ [逻辑缺陷] 输出没有交接对象
- ⏭️ ❌ [结构缺失] 缺少「输入」章节
""", "validate: 合成报告")
    main_write(root, "reports/20261102-120000-all-rule.md", RULE_REPORT.replace("- [ ]", "- ⏭️"), "validate: 跳过")
    detail = client.get(f"{base}/reports/20261102-130000-all-rule").json()
    assert [item["status"] for item in detail["items"]] == ["fixed", "fixed", "skipped"]
    assert detail["progress"] == {"handled": 3, "total": 3}
    assert detail["summary"] == "没有问题"
    counts = client.get(f"{base}/reports/20261102-130000-all-rule/items").json()["counts"]
    assert counts["skipped"] == 1 and counts["fixed"] == 2
    nodes = {node["id"]: node for node in view.build(root)["nodes"]}
    assert nodes["core.validate"]["state"] == "confirmed"
