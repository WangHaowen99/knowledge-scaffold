"""按项目折算的节点（`need: {required_when, optional_when}`）、内核条件与过期类别 `schema`（设计 schema-modes 第 7、8 节，
附录「第二批共用契约」的流程部分）。

- 新写法按项目折算成必需、可选或不出现；导航栏、进度、推荐、自主构建按折算后的走；内核 need.py 与助手副本 flow_state
  两边对齐（助手副本按 flow-state.json 的 context.needs 折算）；
- 内核条件 `schema_reconcile`（显式 free 且有表）、`tables_present`（不是 schema 且有表）；
- 过期类别 `schema`：用途为 schema 的资料、Sheet 范围、文本版、数据源资料变了才变。

真流程里的「对照数据表」由工作区脚本子任务加进 core 的 flow.yaml，这里用一个合成包的同写法节点。项目、表、对象都是合成的。
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

from app import config
from app.services import schema_mode
from app.services.autobuild import plan as autobuild_plan
from app.services.flow import assemble, conditions, need, view
from app.services.flow import model as flow_model
from app.services.flow import state as node_state
from app.services.workspace import META_FILE
from tests.test_changesets import git, main_write, obj
from tests.test_flow_states import env  # noqa: F401 - 共用 fixture

TOOLKIT = Path(config.ASSETS_DIR) / "workspace-toolkit"
NODE = "x.reconcile"
NEED = {"required_when": "schema_reconcile", "optional_when": "tables_present"}


def _flow_state():
    spec = importlib.util.spec_from_file_location("flow_state_reconcile", TOOLKIT / "scripts" / "flow_state.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


flow_state = _flow_state()


def _core() -> tuple[str, str, dict]:
    """core 的流程。core 自己的「对照数据表」（core.reconcile）去掉，只用合成节点：挂在它后面的改挂到它的上游。"""
    data = yaml.safe_load((TOOLKIT / "flow.yaml").read_text(encoding="utf-8"))
    removed = {node["id"]: node.get("after") for node in data["nodes"]
               if isinstance(node.get("need"), dict) and "required_when" in node["need"]}
    data["nodes"] = [{**node, "after": removed[node["after"]]} if isinstance(node.get("after"), str)
                     and node["after"] in removed else node for node in data["nodes"] if node["id"] not in removed]
    data["commands"] = {name: spec for name, spec in (data.get("commands") or {}).items()
                        if not (isinstance(spec, dict) and spec.get("node") in removed)}
    return ("core", "0.6.0", data)


def _node(**fields) -> dict:
    return {"id": NODE, "title": "对照数据表", "kind": "agent", "after": "core.object", "before": "core.operation",
            "done": ["x_reconciled"], "stale_on": ["object_set", "schema"],
            "produces": ["reports/schema-reconcile.*"],
            "actions": [{"label": "对照数据表", "command": "/x-reconcile"}], **fields}


def _assembled(node_need=None) -> dict:
    contribution = ("x", "0.1.0", {"probes": {"x_reconciled": {"files": ["reports"], "glob": "schema-reconcile.json"}},
                                   "nodes": [_node(need=node_need or NEED)]})
    return assemble.assemble([_core(), contribution], trusted={"x"})


@pytest.fixture
def reconcile_flow(monkeypatch):
    """项目的装配流程多一个按项目折算的节点（真流程里是 core.reconcile，由工作区脚本子任务加进 flow.yaml）。"""
    flow = _assembled()
    monkeypatch.setattr(flow_model, "_assembled", lambda root: copy.deepcopy(flow))
    return flow


def _tables(root: Path, *, commit: bool = False) -> None:
    rel = "resource/db/订单库.datasource"
    if commit:
        main_write(root, rel, "{}\n", "web: 合成数据源")
    else:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("{}\n", encoding="utf-8")


# ---- need 写法与两边对齐 ----


@pytest.mark.parametrize("declared, expected", [
    ({"required_when": " schema_reconcile "}, {"required_when": "schema_reconcile"}),
    ({"optional_when": "tables_present", "required_when": "schema_reconcile"}, NEED),
])
def test_conditional_need_reads_the_same_on_both_sides(declared, expected):
    node = _node(need=declared)
    assert need.need_of(node) == flow_state.need_of(node) == expected
    assert list(need.need_of(node)) == list(expected)  # required_when 在前
    assert need.need_kind(node) == flow_state.need_kind(node) == need.CONDITIONAL == "conditional"
    assert need.when_of(node) is None and not need.need_problems(node)
    assert need.condition_names(node) == list(expected.values())


@pytest.mark.parametrize("value", [{"optional_when": "tables_present"}, {"required_when": ""},
                                   {"required_when": "a", "when": "b"}, {"required_when": "a", "also": "b"},
                                   {"required_when": "a", "optional_when": 1}])
def test_bad_conditional_need_is_rejected_and_both_sides_fall_back_alike(value):
    node = _node(need=value, placement="branch")
    assert need.need_problems(node) and "required_when" in need.need_problems(node)[0]
    assert need.need_of(node) == flow_state.need_of(node) == "optional"  # 按旧写法（branch）折算
    with pytest.raises(assemble.FlowAssemblyError):
        assemble.assemble([_core(), ("x", "0.1.0", {"nodes": [node]})])


def test_conditional_node_assembles_like_a_required_one_and_normalizes_idempotently():
    node = next(item for item in _assembled()["nodes"] if item["id"] == NODE)
    assert node["need"] == NEED
    assert (node["placement"], node["section"]) == ("spine", "required")
    assert not {"optional", "progress", "visible_if", "preempt"} & set(node)
    assert need.normalize_node(node) == node
    # 锁定旧 core 的 flow_state 不认识新写法：按补齐的旧字段读成必需
    assert flow_state.need_of({key: value for key, value in node.items() if key != "need"}) == "required"


@pytest.mark.parametrize("required, optional, expected", [
    (True, True, "required"), (True, False, "required"), (False, True, "optional"), (False, False, None),
])
def test_fold_table(required, optional, expected):
    answers = {"schema_reconcile": required, "tables_present": optional}
    assert need.fold(NEED, answers.__getitem__) == expected
    only = need.fold({"required_when": "schema_reconcile"}, answers.__getitem__)
    assert only == ("required" if required else None)  # 只写 required_when：不成立就不出现
    assert need.fold("optional", answers.__getitem__) == "optional"


# ---- 折算：三种组合 × 导航、进度、推荐、自主构建 ----


def _project(workspaces, project_id: str, root: Path, case: str) -> None:
    """required：显式 free + 有表；optional：旧项目 + 有表；hidden：显式 free、没有表。"""
    if case in ("required", "hidden"):
        workspaces._update_meta(project_id, schema_mode="free")
    if case != "hidden":
        _tables(root)


def _done_through_object(root: Path) -> None:
    main_write(root, "research/订单.md", "# 合成资料分析\n")
    main_write(root, "ontology/object/订单.md", obj("订单", "合成订单"))


@pytest.mark.parametrize("case", ["required", "optional", "hidden"])
def test_folded_need_drives_nav_progress_suggestions_and_autobuild(env, reconcile_flow, case):  # noqa: F811
    _client, workspaces, _manager, project_id, root = env
    _project(workspaces, project_id, root, case)
    baseline = len([node for node in reconcile_flow["nodes"] if need.need_kind(node) == need.REQUIRED])
    _done_through_object(root)
    built = view.build(root)
    nodes = {node["id"]: node for node in built["nodes"]}
    flow = flow_model.load_for(root)
    policy = {"scope": {"include_optional": False, "until_node": None}}
    candidates = [node["id"] for node in autobuild_plan.candidates(flow, policy)]
    with_optional = [node["id"] for node in autobuild_plan.candidates(flow, {"scope": {"include_optional": True}})]
    primary = (built["suggestions"].get("primary") or {}).get("id", "")
    context = json.loads((root / view.FLOW_STATE_REL).read_text(encoding="utf-8"))["context"]
    if case == "hidden":
        assert NODE not in nodes and NODE in flow["hidden_nodes"] and NODE not in candidates + with_optional
        assert context["needs"] == {}
        return
    item = nodes[NODE]
    assert item["need"] == case and context["needs"] == {NODE: case}
    assert NEED not in [node.get("need") for node in flow["nodes"]]  # load_for 之后都折算过
    if case == "required":
        assert (item["nav"], item["section"], item["counts_in_progress"]) == (True, "required", True)
        assert built["progress"]["total"] == baseline + 1
        assert primary.startswith(f"{NODE}#")  # 第 3 级「下一步」
        assert NODE in candidates
        assert not [action for action in item["actions"] if action["kind"] == "skip"]
    else:
        assert (item["nav"], item["section"], item["counts_in_progress"]) == (False, "optional", False)
        assert item["under"] == "core.object"
        assert built["progress"]["total"] == baseline  # 旧项目的进度不因为多了这一步掉下来
        assert primary.startswith("core.operation#")
        assert NODE not in candidates and NODE in with_optional
        assert [action for action in item["actions"] if action["kind"] == "skip"]


@pytest.mark.parametrize("case", ["required", "optional"])
def test_assistant_copy_folds_the_same_way_from_flow_state_json(env, reconcile_flow, case):  # noqa: F811
    """助手副本读没折算的装配流程，按后端写的 context.needs 折算：推荐和后端同一条。"""
    _client, workspaces, _manager, project_id, root = env
    _project(workspaces, project_id, root, case)
    _done_through_object(root)
    built = view.build(root)
    data = json.loads((root / view.FLOW_STATE_REL).read_text(encoding="utf-8"))
    states = {key: dict(value) for key, value in data["nodes"].items()}
    local = flow_state.suggest(copy.deepcopy(reconcile_flow), states, dict(data["context"]))
    assert (local["primary"] or {}).get("id") == (built["suggestions"]["primary"] or {}).get("id")
    folded = flow_state.fold_needs(reconcile_flow, data["context"]["needs"])
    kernel = flow_model.load_for(root)
    visible = {}
    for node in folded['nodes']:
        if node['id'] in states and not states[node['id']].get('flags', {}).get('hidden'):
            visible[node['id']] = flow_state.need_kind(node)
    assert visible == {node['id']: need.need_kind(node) for node in kernel['nodes']}
    # 没记的节点保持没折算：不推、不计进度
    raw = flow_state.fold_needs(reconcile_flow, {})
    assert raw is reconcile_flow and NODE not in [node["id"] for node in flow_state.progress_nodes(raw)]


def test_unfolded_conditional_node_is_not_autobuild_eligible():
    node = need.normalize_node(_node(need=NEED))
    assert not autobuild_plan.eligible(node, True)


def test_disabled_pack_lists_only_nodes_that_would_appear(env, monkeypatch):  # noqa: F811
    from app.services.flow import overlay

    _client, workspaces, _manager, project_id, root = env
    monkeypatch.setattr(overlay, "_declared_nodes", lambda runtime, name, version: [_node(need=NEED)])

    class Entry:
        name, version, enabled = "x", "0.1.0", False

    monkeypatch.setattr("app.services.packs.lockfile.read", lambda root: type("L", (), {"packs": [Entry()]})())
    assert overlay.disabled_nodes(root, flow_model.load_for(root)) == []
    _tables(root)
    listed = overlay.disabled_nodes(root, flow_model.load_for(root))
    assert [node["id"] for node in listed] == [NODE]
    # 已停用的节点也按折算结果给前端（旧项目、有表：可选）
    monkeypatch.setattr(view, "_plugin_ref", lambda node: {"name": "x", "label": "x"})
    assert view._disabled_view(listed[0], {})["need"] == "optional"


def _needs_shown(nodes: list[dict]) -> set:
    """前端只认 required、optional、{when}。"""
    out = set()
    for node in nodes:
        value = node["need"]
        assert value in ("required", "optional") or (isinstance(value, dict) and set(value) == {"when"}), node["id"]
        out.add(value if isinstance(value, str) else "when")
    return out


@pytest.mark.parametrize("case", ["required", "optional", "hidden"])
def test_flow_api_never_returns_the_unfolded_need(env, reconcile_flow, case):  # noqa: F811
    client, workspaces, _manager, project_id, root = env
    _project(workspaces, project_id, root, case)
    body = client.get(f"/api/v1/projects/{project_id}/flow")
    assert body.status_code == 200, body.text
    nodes = {node["id"]: node for node in body.json()["nodes"]}
    _needs_shown(list(nodes.values()))
    assert (nodes.get(NODE) or {}).get("need") == (None if case == "hidden" else case)


@pytest.mark.parametrize("case, expected", [("required", "required"), ("optional", "optional"),
                                            ("hidden", {"when": "schema_reconcile"})])
def test_shown_need_folds_for_the_frontend(env, case, expected):  # noqa: F811
    """插件开发模式的包内容（草稿）等直接读包声明的地方也按本项目折算；不出现的按没成立的条件节点给。"""
    _client, workspaces, _manager, project_id, root = env
    _project(workspaces, project_id, root, case)
    assert conditions.shown_need(_node(need=NEED), root) == expected
    assert conditions.shown_need(_node(need="optional"), root) == "optional"
    assert conditions.shown_need(_node(need={"when": "materials_added"}), root) == {"when": "materials_added"}


def test_plugin_draft_contents_fold_the_need(env, tmp_path):  # noqa: F811
    from app.services.packs import manifest as mf
    from app.services.plugin_mode import drafts
    from tests.pack_helpers import make_node_pack

    _client, workspaces, _manager, project_id, root = env
    _project(workspaces, project_id, root, "optional")
    node = _node(id="naming.check", need=NEED, actions=[{"label": "检查", "command": "/naming-check"}])
    directory = make_node_pack(tmp_path / "draft", flow={"nodes": [node]})
    shown = drafts.contents(root, directory, mf.load(directory))
    assert [item["need"] for item in shown["nodes"]] == ["optional"]


def test_pack_check_accepts_conditional_need_and_requires_activation_for_activated(tmp_path):
    from app.services.packs import checks
    from tests.pack_helpers import make_node_pack

    base = _node(id="naming.check", need={"required_when": "schema_reconcile"}, done=[], stale_on=["schema"],
                 actions=[{"label": "检查", "command": "/naming-check"}])
    base.pop("before")
    items = checks.run(make_node_pack(tmp_path / "ok", flow={"nodes": [base]}), core_names={})[1]
    assert next(item for item in items if item["id"] == "node_pack")["result"] == "pass"
    assert not [item for item in items if item["id"] == "node_need" and item["result"] == "fail"]
    activated = {**base, "need": {"required_when": "activated"}}
    items = checks.run(make_node_pack(tmp_path / "act", flow={"nodes": [activated]}), core_names={})[1]
    assert any("activation" in str(item.get("detail")) for item in items if item["result"] == "fail")
    with pytest.raises(assemble.FlowAssemblyError) as caught:
        assemble.assemble([_core(), ("x", "0.1.0", {"nodes": [{**_node(need={"required_when": "activated"})}]})])
    assert any("activation" in problem for problem in caught.value.problems)


# ---- 内核条件 ----


def _seed(tmp_path: Path, mode: str | None, tables: bool) -> Path:
    root = tmp_path / "workspaces" / f"p-{mode}-{tables}"
    root.mkdir(parents=True)
    meta = {"id": root.name} if mode is None else {"id": root.name, "schema_mode": mode}
    (root / META_FILE).write_text(json.dumps(meta), encoding="utf-8")
    if tables:
        _tables(root)
    return root


@pytest.mark.parametrize("mode, tables, reconcile, present", [
    ("free", True, True, True), ("free", False, False, False),
    (None, True, False, True), (None, False, False, False),
    ("schema", True, False, False), ("schema", False, False, False),
])
def test_conditions_schema_reconcile_and_tables_present(tmp_path, mode, tables, reconcile, present):
    root = _seed(tmp_path, mode, tables)
    assert conditions.holds("schema_reconcile", root) is reconcile
    assert conditions.holds("tables_present", root) is present


def test_conditions_read_the_mainline_from_the_assistant_copy(tmp_path):
    from app.kernel.changesets import worktree

    root = _seed(tmp_path, "free", True)
    copy_root = worktree.copy_path(root)
    copy_root.mkdir(parents=True)
    assert conditions.holds("schema_reconcile", copy_root) and conditions.holds("tables_present", copy_root)


# ---- 过期类别 schema ----


def test_schema_fingerprint_at_old_revision_keeps_the_old_table_baseline(tmp_path):
    """合成资料：合并两条指纹逻辑后，迁移旧基线不能混入当前数据表内容。"""
    root = tmp_path / "workspace_demo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "operator_a")
    git(root, "config", "user.email", "user@example.com")
    main_write(root, "resource/excel/table_demo.csv", "id,value\n1,2\n")
    main_write(root, "resource/materials.json", json.dumps({
        "resource/excel/table_demo.csv": {"purpose": "schema"},
    }))
    base = git(root, "rev-parse", "HEAD").strip()
    kinds = ["research", "schema"]
    expected = node_state.fingerprint(root, kinds)
    expected_kinds = node_state.kind_fingerprints(root, kinds)
    main_write(root, "resource/excel/table_demo.csv", "id,value\n1,3\n")
    assert node_state.fingerprint(root, kinds) != expected
    assert node_state.fingerprint(root, kinds, rev=base) == expected
    assert node_state.kind_fingerprints(root, kinds, rev=base) == expected_kinds


def test_schema_fingerprint_watches_tables_only(env):  # noqa: F811
    _client, _workspaces, _manager, _project_id, root = env
    kinds = ["object_set", "schema"]
    before = node_state.fingerprint(root, ["object_set"])
    empty = node_state.fingerprint(root, ["schema"])
    assert empty and node_state.schema_text(root) == ""
    # 不相关的资料、对象内容不算
    main_write(root, "resource/others/说明.md", "合成说明\n")
    main_write(root, "resource/materials.json", json.dumps({"resource/others/说明.md": {"purpose": "evidence"}}))
    assert node_state.fingerprint(root, ["schema"]) == empty
    assert node_state.fingerprint(root, ["object_set"]) == before  # 没声明 schema 的摘要不受影响
    steps = [
        ("resource/excel/订单.csv", "id,amount\n1,2\n"),
        ("resource/materials.json", json.dumps({"resource/others/说明.md": {"purpose": "evidence"},
                                                "resource/excel/订单.csv": {"purpose": "schema"}})),
        ("resource/materials.json", json.dumps({"resource/others/说明.md": {"purpose": "evidence"},
                                                "resource/excel/订单.csv": {"purpose": "schema", "schema_selection": {
                                                    "version": 1, "mode": "manual", "included_sheets": ["订单"]}}})),
        ("resource/text/excel/订单.csv.md", "| id | amount |\n"),
        ("resource/db/订单库.datasource", "{}\n"),
        ("resource/text/db/订单库.datasource.md", "# 订单库\n"),
    ]
    seen = {empty}
    for index, (rel, text) in enumerate(steps):
        main_write(root, rel, text, f"web: 合成 {index}")
        current = node_state.fingerprint(root, ["schema"])
        if index == 0:
            assert current == empty  # 还没标 schema 的表格资料不算
            continue
        assert current not in seen, rel
        seen.add(current)
    assert node_state.fingerprint(root, kinds) != node_state.fingerprint(root, ["object_set"])
    assert node_state.kind_fingerprints(root, kinds)["schema"] == node_state.fingerprint(root, ["schema"])


def test_schema_change_makes_the_node_stale_and_says_tables_changed(env, reconcile_flow, monkeypatch):  # noqa: F811
    _client, workspaces, _manager, project_id, root = env
    workspaces._update_meta(project_id, schema_mode="free")
    _tables(root, commit=True)
    _done_through_object(root)
    main_write(root, "reports/schema-reconcile.json", json.dumps({"version": 1, "items": []}))
    assert {node["id"]: node["state"] for node in view.build(root)["nodes"]}[NODE] == "confirmed"
    record = node_state.load(root)["nodes"][NODE]
    base = git(root, "rev-parse", "HEAD").strip()
    main_write(root, "resource/text/db/订单库.datasource.md", "# 订单库\n| id |\n", "web: 合成表结构")
    node = next(node for node in view.build(root)["nodes"] if node["id"] == NODE)
    assert node["state"] == "stale"
    assert node["actions"][0]["kind"] == "refresh" and node["actions"][0]["reason"] == "数据表有变化"
    assert node_state.changed_kinds(root, record, ["object_set", "schema"]) == ["schema"]
    # 老记录没存分类指纹时按确认那一刻的提交比（同一秒内的提交 rev-list --before 分不清，直接给提交）
    monkeypatch.setattr(node_state, "_rev_at", lambda _root, _at: base)
    assert node_state.changed_since(root, record["at"], ["schema", "object_set"]) == ["schema"]




def test_schema_mode_module_is_untouched_by_reconcile_conditions(tmp_path):
    """条件复用第一批的 has_tables：表的判断只有一份。"""
    root = _seed(tmp_path, "free", True)
    assert schema_mode.has_tables(root) is conditions.holds("tables_present", root) is True
