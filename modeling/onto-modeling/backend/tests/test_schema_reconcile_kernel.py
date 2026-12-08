"""对照数据表的接口与提示（设计 schema-modes 第 3、5 节，附录「第二批共用契约」）。

- P-18 GET（有没有结果、过期没有）、P-19 POST（写决定、重写结果、主线提交一次；不合法 400；归档 409；没有引擎 503）；
- 加载器按项目锁定的版本取对照引擎，旧版本没有时用镜像版本；
- FL-01 notices `missing_data`、`reconcile_pending`、`reconcile_mismatch`；PB-01 数据绑定一项的 `missing_data`（现算）。

对照引擎用一个满足签名的假脚本（真脚本由工作区脚本子任务提供，合并后另跑）。项目、表、对象都是合成的。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

import pytest

from app.kernel.writepath import events as write_events
from app.services import schema_reconcile
from app.services.flow import model as flow_model
from app.services.flow import view
from app.services.packs import contracts
from tests.test_changesets import git
from tests.test_flow_states import env  # noqa: F401 - 共用 fixture

P = "/api/v1/projects"


# ---- 对照引擎（假脚本） ----

FAKE = '''
"""合成的对照引擎：满足内核用到的签名，表、对象从 fake-tables.json 读。"""
import json
from pathlib import Path

MARK = "{mark}"
SEEN = []


def _items(root):
    path = Path(root) / "fake-tables.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _decisions(root):
    path = Path(root) / "reports" / "schema-decisions.json"
    return json.loads(path.read_text(encoding="utf-8"))["decisions"] if path.is_file() else {{}}


def fingerprint(root):
    return str(len(_items(root)))


def scan(root, mode=None):
    SEEN.append(mode)
    decided = _decisions(root)
    items = []
    for item in _items(root):
        value = (decided.get(item["id"]) or {{}}).get("value")
        items.append({{**item, "decision": value, "reason": value or item["reason"]}})
    counts = {{name: 0 for name in ("bound", "table_extra", "ontology_extra", "mismatch")}}
    for item in items:
        counts[item["category"]] += 1
    counts["missing_data"] = sum(1 for item in items if item["reason"] == "missing_data")
    counts["pending"] = sum(1 for item in items if item["reason"] == "pending")
    return {{"version": 1, "mode": (mode or {{}}).get("mode", "free"), "fingerprint": fingerprint(root),
            "counts": counts, "items": items}}


def write_report(root, result):
    folder = Path(root) / "reports"
    folder.mkdir(exist_ok=True)
    (folder / "schema-reconcile.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    (folder / "schema-reconcile.md").write_text("# 对照数据表\\n", encoding="utf-8")


def set_decisions(root, items, by):
    known = {{item["id"] for item in _items(root)}}
    decided = _decisions(root)
    for item in items:
        if item["id"] not in known:
            raise ValueError(f"没有这一项：{{item['id']}}")
        if item["value"] is None:
            decided.pop(item["id"], None)
        else:
            decided[item["id"]] = {{"value": item["value"], "fingerprint": fingerprint(root), "by": by}}
    folder = Path(root) / "reports"
    folder.mkdir(exist_ok=True)
    (folder / "schema-decisions.json").write_text(json.dumps({{"version": 1, "decisions": decided}}), encoding="utf-8")
'''

ITEMS = [
    {"id": "column:orders.created_at", "kind": "column", "category": "table_extra", "reason": "pending",
     "table": "orders", "column": "created_at", "object": None, "attribute": None, "label": "created_at",
     "evidence": "合成证据", "candidates": [], "decision": None},
    {"id": "attribute:订单.channel", "kind": "attribute", "category": "ontology_extra", "reason": "missing_data",
     "table": None, "column": None, "object": "订单", "attribute": "channel", "label": "渠道",
     "evidence": "合成证据", "candidates": [], "decision": None},
]


def _fake_dir(base: Path, mark: str) -> Path:
    scripts = base / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "schema_reconcile.py").write_text(FAKE.format(mark=mark), encoding="utf-8")
    return scripts


def _fake_library(base: Path, mark: str) -> contracts.ContractLibrary:
    return contracts.ContractLibrary(_fake_dir(base, mark), f"fake-{uuid.uuid4().hex[:8]}")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """项目用假对照引擎（加载器另有一条测试）：真脚本合并进来后，项目锁定的版本就有对照引擎了，这里不受影响。"""
    fake = _fake_library(tmp_path / f"engine-{uuid.uuid4().hex[:6]}", "fake").load("schema_reconcile")
    monkeypatch.setattr(schema_reconcile, "module", lambda root: fake)
    return fake


@pytest.fixture
def fake_image(tmp_path, monkeypatch):
    """假对照引擎当镜像版本（项目没有装配目录、锁定的版本没有这个脚本时用它）。"""
    library = _fake_library(tmp_path / f"image-{uuid.uuid4().hex[:6]}", "image")
    monkeypatch.setattr(contracts, "default", lambda: library)
    return library.load("schema_reconcile")


def test_loader_uses_the_locked_version_and_falls_back_when_it_lacks_the_engine(tmp_path, monkeypatch, fake_image):
    root = tmp_path / "workspaces" / "p1"
    root.mkdir(parents=True)
    assembled = tmp_path / "assembled" / f"core-{uuid.uuid4().hex[:6]}"
    scripts = _fake_dir(assembled, "locked")
    digest = hashlib.sha256((scripts / "schema_reconcile.py").read_bytes()).hexdigest()
    (assembled / "MANIFEST.json").write_text(json.dumps({
        "packs": [{"name": "core", "version": "9.9.9", "sha256": uuid.uuid4().hex}],
        "files": {"scripts/schema_reconcile.py": digest}}), encoding="utf-8")
    os.symlink(assembled, root / ".claude")
    assert schema_reconcile.module(root).MARK == "locked"
    # 锁定的旧版本里的脚本还没有对照引擎（缺函数）：用镜像版本
    (scripts / "schema_reconcile.py").write_text("MARK = 'old'\n", encoding="utf-8")
    other = tmp_path / "workspaces" / "p2"
    other.mkdir(parents=True)
    assembled2 = tmp_path / "assembled" / f"core-{uuid.uuid4().hex[:6]}"
    old = _fake_dir(assembled2, "x")
    (old / "schema_reconcile.py").write_text("MARK = 'old'\n", encoding="utf-8")
    (assembled2 / "MANIFEST.json").write_text(json.dumps({
        "packs": [{"name": "core", "version": "0.5.0", "sha256": uuid.uuid4().hex}],
        "files": {"scripts/schema_reconcile.py": hashlib.sha256(b"MARK = 'old'\n").hexdigest()}}), encoding="utf-8")
    os.symlink(assembled2, other / ".claude")
    assert schema_reconcile.module(other) is fake_image
    monkeypatch.setattr(contracts, "default", lambda: contracts.ContractLibrary(old, f"old-{uuid.uuid4().hex[:6]}"))
    with pytest.raises(schema_reconcile.Unavailable):
        schema_reconcile.module(other)


def _items_file(root: Path, items=None) -> None:
    (root / "fake-tables.json").write_text(json.dumps(items if items is not None else ITEMS, ensure_ascii=False),
                                           encoding="utf-8")


def test_get_reports_availability_and_staleness(env, engine):  # noqa: F811
    client, _workspaces, _manager, project_id, root = env
    assert client.get(f"{P}/{project_id}/schema-reconcile").json() == {"available": False, "stale": False,
                                                                      "result": None}
    _items_file(root)
    engine.write_report(root, engine.scan(root))
    body = client.get(f"{P}/{project_id}/schema-reconcile").json()
    assert body["available"] and not body["stale"] and body["result"]["counts"]["pending"] == 1
    _items_file(root, ITEMS[:1])
    assert client.get(f"{P}/{project_id}/schema-reconcile").json()["stale"] is True


def test_refresh_replaces_stale_report_and_allows_decisions(env, engine):  # noqa: F811
    client, _workspaces, _manager, project_id, root = env
    endpoint = f"{P}/{project_id}/schema-reconcile"
    _items_file(root)
    engine.write_report(root, engine.scan(root))
    _items_file(root, ITEMS[:1])
    assert client.get(endpoint).json()["stale"] is True

    refreshed = client.post(f"{endpoint}/refresh")
    assert refreshed.status_code == 200
    body = refreshed.json()
    assert body["available"] and not body["stale"]
    assert body["result"]["items"] == [ITEMS[0]]
    assert client.get(endpoint).json() == body
    assert not (root / schema_reconcile.DECISIONS_REL).exists()

    head = git(root, "rev-parse", "HEAD").strip()
    assert client.post(f"{endpoint}/refresh").json() == body
    assert git(root, "rev-parse", "HEAD").strip() == head
    decided = client.post(f"{endpoint}/decisions", json={"items": [{"id": ITEMS[0]["id"], "value": "ignored"}]})
    assert decided.status_code == 200 and decided.json()["result"]["counts"]["pending"] == 0


def test_post_decisions_writes_rewrites_and_commits_once(env, engine):  # noqa: F811
    client, workspaces, _manager, project_id, root = env
    workspaces._update_meta(project_id, schema_mode="free")
    _items_file(root)
    head = git(root, "rev-parse", "HEAD").strip()
    seen = []
    unsubscribe = write_events.subscribe(seen.append)
    try:
        response = client.post(f"{P}/{project_id}/schema-reconcile/decisions",
                               json={"items": [{"id": "column:orders.created_at", "value": "technical"}]})
    finally:
        unsubscribe()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] and not body["stale"]
    assert body["result"]["counts"]["pending"] == 0 and body["result"]["mode"] == "free"
    assert engine.SEEN[-1] == {"mode": "free", "explicit": True}  # 主线元数据里的对象来源带给脚本
    assert git(root, "rev-list", "--count", f"{head}..HEAD").strip() == "1"
    message = git(root, "log", "-1", "--format=%B")
    assert "用户决定" in message and "column:orders.created_at=technical" in message
    written = {"reports/schema-decisions.json", "reports/schema-reconcile.json", "reports/schema-reconcile.md"}
    committed = set(git(root, "show", "--name-only", "--format=", "HEAD").split())
    assert written <= committed <= written | {"reports/index.md"}  # 目录页由写入事务一并刷新
    assert git(root, "status", "--porcelain", "--", "reports").strip() == ""
    assert [event.paths for event in seen if event.project_id == project_id]  # workspace.changed 让前端刷新
    # 撤销
    undo = client.post(f"{P}/{project_id}/schema-reconcile/decisions",
                       json={"items": [{"id": "column:orders.created_at", "value": None}]})
    assert undo.json()["result"]["counts"]["pending"] == 1
    assert "column:orders.created_at=撤销" in git(root, "log", "-1", "--format=%B")


@pytest.mark.parametrize("body, needle", [
    ({}, "items"), ({"items": []}, "items"), ({"items": [{"value": "technical"}]}, "id"),
    ({"items": [{"id": "column:orders.created_at", "value": "keep"}]}, "value"),
    ({"items": [{"id": "column:orders.created_at"}]}, "value"),
])
def test_post_rejects_bad_bodies(env, engine, body, needle):  # noqa: F811
    client, _workspaces, _manager, project_id, root = env
    response = client.post(f"{P}/{project_id}/schema-reconcile/decisions", json=body)
    assert response.status_code == 400 and needle in response.json()["message"]
    assert not (root / "reports" / "schema-decisions.json").exists()


def test_post_script_value_error_is_400_and_leaves_nothing(env, engine):  # noqa: F811
    client, _workspaces, _manager, project_id, root = env
    _items_file(root)
    head = git(root, "rev-parse", "HEAD").strip()
    response = client.post(f"{P}/{project_id}/schema-reconcile/decisions",
                           json={"items": [{"id": "column:orders.unknown", "value": "ignored"}]})
    assert response.status_code == 400 and response.json()["message"] == "没有这一项：column:orders.unknown"
    assert git(root, "rev-parse", "HEAD").strip() == head
    assert not (root / "reports" / "schema-decisions.json").exists()
    assert not (root / "reports" / "schema-reconcile.json").exists()


def test_post_is_refused_on_archived_projects(env, engine):  # noqa: F811
    client, workspaces, _manager, project_id, root = env
    _items_file(root)
    workspaces.set_archived(project_id, True)
    response = client.post(f"{P}/{project_id}/schema-reconcile/decisions",
                           json={"items": [{"id": "column:orders.created_at", "value": "technical"}]})
    assert response.status_code == 409 and response.json()["code"] == "project_archived"
    refresh = client.post(f"{P}/{project_id}/schema-reconcile/refresh")
    assert refresh.status_code == 409 and refresh.json()["code"] == "project_archived"
    assert client.get(f"{P}/{project_id}/schema-reconcile").status_code == 200  # 读照常


def test_post_without_engine_is_503(env, monkeypatch):  # noqa: F811
    client, _workspaces, _manager, project_id, _root = env

    def unavailable(root):
        raise schema_reconcile.Unavailable("x")

    monkeypatch.setattr(schema_reconcile, "module", unavailable)
    response = client.post(f"{P}/{project_id}/schema-reconcile/decisions",
                           json={"items": [{"id": "column:orders.created_at", "value": "technical"}]})
    assert response.status_code == 503 and response.json()["details"] == {"dependency": "schema_reconcile"}


def test_condition_schema_reconciled_means_a_current_result(env, engine):  # noqa: F811
    """「对照数据表」的完成判定：有结果、指纹等于现在的；按给的目录算（助手副本里算副本）。"""
    from app.kernel.changesets import worktree
    from app.services.flow import conditions

    _client, _workspaces, _manager, _project_id, root = env
    assert "schema_reconciled" in conditions.CONDITIONS
    assert not conditions.holds("schema_reconciled", root)  # 没有结果
    _items_file(root)
    engine.write_report(root, engine.scan(root))
    assert conditions.holds("schema_reconciled", root)
    _items_file(root, ITEMS[:1])  # 表或对象变了：结果过时
    assert not conditions.holds("schema_reconciled", root)
    copy_root = worktree.copy_path(root)
    copy_root.mkdir(parents=True)
    assert not conditions.holds("schema_reconciled", copy_root)  # 副本里还没有结果
    _items_file(copy_root)
    engine.write_report(copy_root, engine.scan(copy_root))
    assert conditions.holds("schema_reconciled", copy_root)


# ---- 提示 ----


def _notices(root: Path) -> dict:
    return {item["kind"]: item for item in view.build(root)["notices"]}


def _all_done(monkeypatch) -> None:
    """所有节点都满足完成判定（只为算「必需节点都完成」）。"""
    real = flow_model.flow_state

    class Done:
        def __init__(self, module):
            self._module = module

        def __getattr__(self, name):
            return getattr(self._module, name)

        def node_hits(self, flow, root, probes=None):
            return {node["id"]: True for node in flow.get("nodes") or []}

    monkeypatch.setattr(flow_model, "flow_state", lambda root: Done(real(root)))


def test_notices_follow_the_result_file(env, engine, monkeypatch):  # noqa: F811
    _client, _workspaces, _manager, _project_id, root = env
    assert not {"missing_data", "reconcile_pending", "reconcile_mismatch"} & set(_notices(root))  # 没有结果文件
    _items_file(root)
    engine.write_report(root, engine.scan(root))
    notices = _notices(root)
    assert notices["missing_data"]["count"] == 1  # 必需节点还没做完也提示已有缺口
    assert notices["reconcile_pending"] == {"kind": "reconcile_pending", "count": 1, "text": "1 项待判断",
                                            "actions": [{"label": "处理", "type": "dialog", "dialog": "schema_reconcile"}]}
    _all_done(monkeypatch)
    assert _notices(root)["missing_data"] == {
        "kind": "missing_data", "count": 1, "text": "缺 1 项数据",
        "actions": [{"label": "查看", "type": "dialog", "dialog": "missing_data"},
                    {"label": "导出清单", "type": "export", "export": "missing_data"},
                    {"label": "去发布", "type": "navigate", "page": "publish"}]}
    # 都处理了：提示都消失
    resolved = [{**item, "reason": "technical" if item["reason"] == "pending" else "extension"} for item in ITEMS]
    _items_file(root, resolved)
    engine.write_report(root, engine.scan(root))
    assert not {"missing_data", "reconcile_pending", "reconcile_mismatch"} & set(_notices(root))
    # 结果文件坏了：不出
    (root / schema_reconcile.RESULT_REL).write_text("{", encoding="utf-8")
    assert not {"missing_data", "reconcile_pending", "reconcile_mismatch"} & set(_notices(root))


def test_schema_mode_mentions_still_raise_missing_data(env, engine, monkeypatch):  # noqa: F811
    """schema 模式没有对照这一步，助手记下的「资料里提到、表里没有」照样提示。"""
    _client, workspaces, _manager, project_id, root = env
    workspaces._update_meta(project_id, schema_mode="schema")
    mention = {**ITEMS[1], "id": "mention:渠道", "object": None, "attribute": None, "kind": "object"}
    _items_file(root, [mention])
    engine.write_report(root, engine.scan(root))
    _all_done(monkeypatch)
    notices = _notices(root)
    assert notices["missing_data"]["count"] == 1 and "reconcile_pending" not in notices and "reconcile_mismatch" not in notices


def test_notice_changes_alone_push_flow_updated(env, engine):  # noqa: F811
    """缺数据、待判断只随结果文件变（节点、建议不变）：提示变了也发 flow.updated，带整份 notices。"""
    from app.services import project_events

    _client, _workspaces, _manager, project_id, root = env
    project_events.ensure_baseline(project_id)
    assert project_events.refresh_flow(project_id) is None
    _items_file(root)
    engine.write_report(root, engine.scan(root))
    envelope = project_events.refresh_flow(project_id)
    assert envelope is not None and envelope["type"] == "flow.updated"
    data = envelope["data"]
    assert data["notices_changed"] is True and data["nodes"] == [] and data["suggestions_changed"] is False
    assert [item["kind"] for item in data["notices"]] == ["missing_data", "reconcile_pending"]
    assert project_events.refresh_flow(project_id) is None  # 没再变不发
    (root / schema_reconcile.RESULT_REL).unlink()
    assert project_events.refresh_flow(project_id)["data"]["notices"] == []


# ---- 发布检查 ----


def _binding_gate(client, project_id: str) -> dict:
    check = client.get(f"{P}/{project_id}/publish/check")
    assert check.status_code == 200, check.text
    return next(gate for gate in check.json()["gates"] if gate["id"] == "data_binding")


def test_publish_check_lists_missing_data_computed_now(env, engine, monkeypatch):  # noqa: F811
    client, _workspaces, _manager, project_id, root = env
    _items_file(root)
    # 结果文件里是旧的（没有缺数据）：发布检查不看它，现算
    (root / "reports").mkdir(exist_ok=True)
    (root / schema_reconcile.RESULT_REL).write_text(json.dumps({"version": 1, "counts": {}, "items": []}),
                                                    encoding="utf-8")
    gate = _binding_gate(client, project_id)
    assert gate["missing_data"] == {"count": 1, "items": [{**ITEMS[1], "decision": None}]}
    _items_file(root, [])
    assert _binding_gate(client, project_id)["missing_data"] == {"count": 0, "items": []}

    def broken(root):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(schema_reconcile, "scan", broken)
    assert "missing_data" not in _binding_gate(client, project_id)


def test_missing_data_does_not_change_the_binding_gate_status(env, engine, monkeypatch):  # noqa: F811
    client, _workspaces, _manager, project_id, root = env
    _items_file(root, [])
    before = _binding_gate(client, project_id)
    _items_file(root)
    after = _binding_gate(client, project_id)
    assert {key: after[key] for key in ("status", "blocking", "summary")} == {
        key: before[key] for key in ("status", "blocking", "summary")}
