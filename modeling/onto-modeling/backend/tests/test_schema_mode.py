"""项目的对象来源（schema 模式 / schema free 模式，设计 schema-modes.md 第一批的后端部分）。

- 建项目（P-02）收 `schema_mode`，缺省 free、非法值 400；示例、导入一律 free；克隆照抄；项目元数据带生效值；
- P-17 GET/PUT：schema → free 总能改，free → schema 只在主线没有对象文档时能改，同值幂等，旧项目写 free 变成显式，
  其余 409 `schema_mode_irreversible`；
- 内核条件 `schema_mode`（副本映射回主线）；写给助手的 flow-state.json 的 context 带 `schema_mode`；
- schema 模式、项目里一张表都没有、提取对象没做完时出 `schema_tables_missing` 提示；
- 宿主注入按对象来源带一行规则。

项目、资料、对象都是合成的。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.main import app
from app.services import auth, schema_mode
from app.services.flow import conditions, view
from app.services.session_host import injection
from app.services.workspace import META_FILE, WorkspaceManager
from tests.autobuild_helpers import project_events
from tests.test_changesets import main_write, obj
from tests.test_flow_states import env  # noqa: F401 - 共用 fixture
from tests.test_name_conflict import _import, _transfer, _zip

P = "/api/v1/projects"
SCHEMA_HINT = injection.SCHEMA_MODE_HINTS["schema"]
FREE_HINT = injection.SCHEMA_MODE_HINTS["free"]


@pytest.fixture()
def manager(tmp_path, monkeypatch) -> WorkspaceManager:
    workspaces = WorkspaceManager(tmp_path / "data", tmp_path / "assets")
    monkeypatch.setattr(deps, "workspaces", workspaces)
    return workspaces


@pytest.fixture()
def client(manager, monkeypatch) -> TestClient:
    monkeypatch.setattr(auth, "ENABLED", False)
    return TestClient(app)


def _seed(manager, project_id: str, mode: str | None = None) -> Path:
    """手写元数据代替建项目流程；mode 为 None 是没有这个字段的旧项目。"""
    root = manager.workspaces_dir / project_id
    (root / "ontology" / "object").mkdir(parents=True)
    meta = {"id": project_id, "name": project_id, "owner": ""}
    if mode is not None:
        meta["schema_mode"] = mode
    (root / META_FILE).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return root


def _meta(manager, project_id: str) -> dict:
    return json.loads((manager.project_root(project_id) / META_FILE).read_text(encoding="utf-8"))


def _put(client, project_id: str, mode):
    return client.put(f"{P}/{project_id}/schema-mode", json={"mode": mode})


# ---- 建项目、示例、导入、克隆 ----


def test_create_defaults_to_free_and_accepts_schema(client, manager):
    default = client.post(P, json={"name": "订单建模", "goal": "合成目标"})
    assert default.status_code == 201 and default.json()["schema_mode"] == "free"
    assert _meta(manager, default.json()["id"])["schema_mode"] == "free"
    assert client.get(f"{P}/{default.json()['id']}/schema-mode").json() == {
        "mode": "free", "explicit": True, "switchable_to": "schema"}

    # 改了发 EP-20，同值不发
    project_id = default.json()["id"]
    assert _put(client, project_id, "schema").status_code == 200
    _put(client, project_id, "schema")
    updated = [event["data"] for event in project_events(project_id, "project.updated")]
    assert len(updated) == 1 and updated[0]["fields"] == ["schema_mode"] and updated[0]["meta"]["schema_mode"] == "schema"

    chosen = client.post(P, json={"name": "表建模", "goal": "合成目标", "schema_mode": "schema"})
    assert chosen.status_code == 201 and chosen.json()["schema_mode"] == "schema"
    assert _meta(manager, chosen.json()["id"])["schema_mode"] == "schema"


def test_create_rejects_unknown_schema_mode(client, manager):
    bad = client.post(P, json={"name": "订单建模", "goal": "合成目标", "schema_mode": "table"})
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_argument"
    assert bad.json()["details"]["fields"] == {"schema_mode": "enum"}
    assert manager.list_projects() == []


def test_example_is_free_and_import_stays_legacy(client, manager, monkeypatch):
    """示例写 free；导入不写对象来源，按没选过的旧项目处理（有表时对照按可选出现，带进来的进度不掉）。"""
    monkeypatch.setattr(manager, "seed_example", lambda *args, **kwargs: None)
    example = client.post(P, json={"name": "示例", "goal": "合成目标", "example": "orders", "schema_mode": "schema"})
    assert example.status_code == 201 and example.json()["schema_mode"] == "free"
    assert _meta(manager, example.json()["id"])["schema_mode"] == "free"

    imported = _import(client, "导入的包", _zip({"ontology/object/订单.md": "# 订单\n\n一笔订单\n"}))
    assert imported.status_code == 201 and imported.json()["schema_mode"] == "free"  # 生效值
    assert "schema_mode" not in _meta(manager, imported.json()["id"])
    assert client.get(f"{P}/{imported.json()['id']}/schema-mode").json()["explicit"] is False


@pytest.mark.parametrize("source_mode", [None, "schema"])
def test_transfer_import_keeps_the_source_meta_and_writes_nothing_new(client, manager, tmp_path, source_mode):
    """迁移包原样迁移：原项目写过对象来源就沿用，没写过的仍是旧项目。"""
    source = manager.create_project("迁移源")
    if source_mode:
        manager._update_meta(source["id"], schema_mode=source_mode)
    archive = tmp_path / "transfer.zip"
    manager.export_zip(source["id"], "workspace", archive)
    manager.delete_project(source["id"])
    imported = _transfer(client, archive.read_bytes())
    assert imported.status_code == 201, imported.text
    assert _meta(manager, imported.json()["id"]).get("schema_mode") == source_mode


def test_clone_copies_schema_mode_and_keeps_legacy_implicit(client, manager):
    _seed(manager, "p1", "schema")
    _seed(manager, "p2")
    cloned = client.post(f"{P}/p1/clone").json()
    assert cloned["schema_mode"] == "schema" and _meta(manager, cloned["id"])["schema_mode"] == "schema"
    legacy = client.post(f"{P}/p2/clone").json()
    assert "schema_mode" not in _meta(manager, legacy["id"])
    assert client.get(f"{P}/{legacy['id']}/schema-mode").json()["explicit"] is False


# ---- P-17 GET/PUT ----


def test_legacy_project_reads_free_and_put_free_makes_it_explicit(client, manager):
    _seed(manager, "p1")
    assert client.get(f"{P}/p1").json()["schema_mode"] == "free"
    assert client.get(f"{P}/p1/schema-mode").json() == {"mode": "free", "explicit": False, "switchable_to": "schema"}
    put = _put(client, "p1", "free")
    assert put.status_code == 200 and put.json() == {"mode": "free", "explicit": True, "switchable_to": "schema"}
    assert _meta(manager, "p1")["schema_mode"] == "free"


def test_free_to_schema_only_without_objects_and_back_is_always_allowed(client, manager):
    root = _seed(manager, "p1", "free")
    (root / "ontology" / "object" / "index.md").write_text("# 对象\n", encoding="utf-8")  # 目录页不算对象
    to_schema = _put(client, "p1", "schema")
    assert to_schema.status_code == 200
    assert to_schema.json() == {"mode": "schema", "explicit": True, "switchable_to": "free"}
    assert _put(client, "p1", "schema").json()["mode"] == "schema"  # 同值幂等

    (root / "ontology" / "object" / "订单.md").write_text(obj("订单", "合成订单"), encoding="utf-8")
    assert client.get(f"{P}/p1/schema-mode").json()["switchable_to"] == "free"  # schema 恒能改成 free
    to_free = _put(client, "p1", "free")
    assert to_free.status_code == 200
    assert to_free.json() == {"mode": "free", "explicit": True, "switchable_to": None}

    back = _put(client, "p1", "schema")
    assert back.status_code == 409 and back.json()["code"] == "schema_mode_irreversible"
    assert _meta(manager, "p1")["schema_mode"] == "free"
    assert _put(client, "p1", "free").status_code == 200  # 同值照样幂等


def test_legacy_project_with_objects_cannot_switch_to_schema(client, manager):
    root = _seed(manager, "p1")
    (root / "ontology" / "object" / "订单.md").write_text(obj("订单", "合成订单"), encoding="utf-8")
    assert client.get(f"{P}/p1/schema-mode").json() == {"mode": "free", "explicit": False, "switchable_to": None}
    assert _put(client, "p1", "schema").status_code == 409
    assert "schema_mode" not in _meta(manager, "p1")


@pytest.mark.parametrize("body", [{"mode": "table"}, {"mode": None}, {}])
def test_put_rejects_unknown_mode(client, manager, body):
    _seed(manager, "p1", "free")
    bad = client.put(f"{P}/p1/schema-mode", json=body)
    assert bad.status_code == 400 and bad.json()["details"]["fields"] == {"mode": "enum"}


def test_archived_project_cannot_change_schema_mode(client, manager):
    _seed(manager, "p1", "schema")
    manager.set_archived("p1", True)
    assert _put(client, "p1", "free").status_code == 409
    assert _meta(manager, "p1")["schema_mode"] == "schema"


# ---- 内核条件、注入 ----


def test_condition_holds_only_in_schema_mode_and_reads_mainline_from_copy(manager):
    from app.kernel.changesets import worktree

    schema_root, free_root, legacy_root = _seed(manager, "p1", "schema"), _seed(manager, "p2", "free"), _seed(manager, "p3")
    assert "schema_mode" in conditions.CONDITIONS
    assert conditions.holds("schema_mode", schema_root)
    assert not conditions.holds("schema_mode", free_root) and not conditions.holds("schema_mode", legacy_root)
    copy = worktree.copy_path(schema_root)
    copy.mkdir(parents=True)  # 副本里没有元数据文件
    assert conditions.holds("schema_mode", copy)


def test_injection_hint_follows_schema_mode(manager, tmp_path):
    from app.kernel.changesets import worktree

    schema_root = _seed(manager, "p1", "schema")
    assert injection.schema_mode_hint(schema_root) == SCHEMA_HINT
    assert injection.schema_mode_hint(_seed(manager, "p2", "free")) == FREE_HINT
    assert injection.schema_mode_hint(_seed(manager, "p3")) == FREE_HINT
    assert injection.schema_mode_hint(tmp_path / "not-a-project") == ""
    copy = worktree.copy_path(schema_root)
    copy.mkdir(parents=True)
    assert injection.schema_mode_hint(copy) == SCHEMA_HINT


def test_build_context_carries_the_schema_mode_line_with_the_goal(manager, monkeypatch):
    root = _seed(manager, "p1", "schema")
    meta = json.loads((root / META_FILE).read_text(encoding="utf-8"))
    (root / META_FILE).write_text(json.dumps({**meta, "goal": "合成目标"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(injection, "stage_hint", lambda project_root: None)
    result = injection.build_context(root, user_text="你好", session_start=True, last_injected=None)
    lines = result.text.splitlines()
    assert lines[0].endswith("合成目标") and lines[1] == SCHEMA_HINT


# ---- flow-state、提示 ----


def _tables_notice(root: Path) -> list[dict]:
    return [item for item in view.build(root)["notices"] if item["kind"] == "schema_tables_missing"]


def _context(root: Path) -> dict:
    return json.loads((root / view.FLOW_STATE_REL).read_text(encoding="utf-8"))["context"]


def test_flow_state_context_carries_schema_mode(env):  # noqa: F811
    _client, workspaces, _manager, project_id, root = env
    view.build(root)
    assert _context(root)["schema_mode"] == {"mode": "free", "explicit": False}
    workspaces._update_meta(project_id, schema_mode="schema")
    view.build(root)
    assert _context(root)["schema_mode"] == {"mode": "schema", "explicit": True}


def test_tables_missing_notice_only_in_schema_mode_without_tables(env):  # noqa: F811
    _client, workspaces, _manager, project_id, root = env
    assert _tables_notice(root) == []  # 旧项目按 free
    workspaces._update_meta(project_id, schema_mode="schema")
    assert _tables_notice(root) == [{
        "kind": "schema_tables_missing", "count": 1, "text": "还没有数据表",
        "action": {"type": "navigate", "page": "resources"},
        "actions": [{"label": "上传数据表", "type": "navigate", "page": "resources", "open": "upload"},
                    {"label": "接入数据源", "type": "navigate", "page": "resources", "open": "datasource"}],
    }]

    # 数据源资料算表
    source = root / "resource" / "db" / "订单库.datasource"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("{}", encoding="utf-8")
    assert _tables_notice(root) == []
    source.unlink()

    # 用途为 schema 的资料算表；别的用途、文件已经不在的不算
    sheet = root / "resource" / "excel" / "业务数据.xlsx"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    directives = root / "resource" / "materials.json"
    directives.write_text(json.dumps({"resource/excel/业务数据.xlsx": {"purpose": "evidence"},
                                      "resource/excel/已删除.xlsx": {"purpose": "schema"}}), encoding="utf-8")
    sheet.write_bytes(b"synthetic")
    assert len(_tables_notice(root)) == 1
    directives.write_text(json.dumps({"resource/excel/业务数据.xlsx": {"purpose": "schema"}}), encoding="utf-8")
    assert _tables_notice(root) == []


def test_tables_missing_notice_goes_away_once_objects_are_extracted(env):  # noqa: F811
    _client, workspaces, _manager, project_id, root = env
    workspaces._update_meta(project_id, schema_mode="schema")
    assert len(_tables_notice(root)) == 1
    main_write(root, "research/订单.md", "# 合成资料分析\n")
    main_write(root, "ontology/object/订单.md", obj("订单", "合成订单"))
    built = view.build(root)
    assert next(node for node in built["nodes"] if node["id"] == "core.object")["state"] in ("done", "confirmed")
    assert not [item for item in built["notices"] if item["kind"] == "schema_tables_missing"]


def test_has_tables_tolerates_missing_or_malformed_directives(tmp_path):
    root = tmp_path / "workspaces" / "p1"
    (root / "resource").mkdir(parents=True)
    (root / META_FILE).write_text("{}", encoding="utf-8")
    assert not schema_mode.has_tables(root)
    (root / "resource" / "materials.json").write_text("[]", encoding="utf-8")
    assert not schema_mode.has_tables(root)
    shutil.rmtree(root / "resource")
    assert not schema_mode.has_tables(root)


def _write_meta(root: Path, **fields) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / META_FILE).write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize(("fields", "expected"), [
    ({"schema_mode": "schema"}, "schema"), ({"schema_mode": "free"}, "free"), ({}, "legacy"),
])
def test_checker_env_value_marks_legacy_projects(tmp_path, fields, expected):
    _write_meta(tmp_path / "p", **fields)
    assert schema_mode.checker_env_value(tmp_path / "p") == expected


def test_merge_gate_passes_schema_mode_to_the_checker_and_rechecks_after_a_switch(tmp_path, monkeypatch):
    """合入门禁在导出的临时目录里跑检查器，那里没有 flow-state.json：模式靠环境变量带过去；改了模式不用缓存的旧结果。"""
    from app.kernel.changesets import gates

    root = tmp_path / "p"
    _write_meta(root, schema_mode="schema")
    script = tmp_path / "ontology_checker.py"
    script.write_text("", encoding="utf-8")
    seen: list[str] = []

    def fake_run(cmd, **kwargs):
        seen.append(kwargs["env"].get(schema_mode.CHECKER_ENV))
        return type("R", (), {"stdout": "[]", "stderr": ""})()

    monkeypatch.setattr(gates, "_checker", lambda _root: script)
    monkeypatch.setattr(gates, "_export", lambda *_args: None)
    monkeypatch.setattr(gates.subprocess, "run", fake_run)
    tree = "t-schema-mode-gate"
    assert gates.run(root, tree) == []
    _write_meta(root, schema_mode="free")
    gates.run(root, tree)
    assert seen == ["schema", "free"]


def test_flywheel_checks_pass_schema_mode_to_toolkit_scripts(tmp_path, monkeypatch):
    from app.services.flywheel import checks

    root = tmp_path / "p"
    _write_meta(root)
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs["env"])
        return type("R", (), {"stdout": "[]"})()

    monkeypatch.setattr(checks.subprocess, "run", fake_run)
    checks._script(root, "ontology_checker.py", "ontology", "--json")
    assert captured[schema_mode.CHECKER_ENV] == "legacy"


def test_reconcile_done_requires_a_result_for_the_current_object_source(tmp_path):
    """从「数据表」改成「业务资料」后，提取对象时留下的对照结果不算对照过。"""
    root = tmp_path / "p"
    _write_meta(root, schema_mode="free")
    assert conditions.holds("schema_reconcile_done", root) is False
    (root / "reports").mkdir()
    report = root / "reports" / "schema-reconcile.json"
    report.write_text(json.dumps({"version": 1, "mode": "schema"}), encoding="utf-8")
    assert conditions.holds("schema_reconcile_done", root) is False
    report.write_text(json.dumps({"version": 1, "mode": "free"}), encoding="utf-8")
    assert conditions.holds("schema_reconcile_done", root) is True
