"""插件数据的读、存、放弃方案，以及多文件打包下载。数据全部合成。

- 插件数据按项目、按包存放在 .ontology-state/packs/，不提交、不产生版本；只有页面保存能改正式数据；
- 助手副本里的视图由页面读取、保存时覆盖，待确认方案客户应用或放弃后删除；平台不判断方案内容，只做文件安全检查；
- 多文件打包下载只收 ontology/ 下的文件，全有或全无。
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.api import deps
from app.main import app
from app.services import auth, pack_data
from app.services.packs import builtin, checks
from app.services.packs import service as pack_service
from app.services.workspace import WorkspaceManager
from tests.artifact_process_policy import child_environment, git_executable
from tests.pack_helpers import make_assets, make_pack
from tests.test_event_streams import buffered

GROUPS = {"format_version": "1", "groups": [{"name": "价格与优惠", "rules": ["满减叠加上限"]}]}


def _git_count(root: Path) -> str:
    import subprocess

    return subprocess.run([git_executable(), "rev-list", "--count", "HEAD"], cwd=root, capture_output=True, text=True, shell=False, timeout=60,
                          check=True, env=child_environment(root)).stdout.strip()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    builtin.clear_cache()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    manager = WorkspaceManager(tmp_path / "data", make_assets(tmp_path))
    monkeypatch.setattr(deps, "workspaces", manager)
    monkeypatch.setattr(auth, "ENABLED", False)
    client = TestClient(app)
    project_id = client.post("/api/v1/projects", json={"name": "插件数据", "goal": "合成场景：网店规则整理"}).json()["id"]
    source = make_pack(tmp_path / "src", "viewpack", "1.0.0", contributes={"data": [{"key": "groups"}]})
    manager.packs.repository.install(source, origin="upload", by="admin")
    manager.packs.repository.set_channel("viewpack", "stable", "1.0.0", by="admin")
    pack_service.enable(manager, project_id, "viewpack")
    copy = tmp_path / "copy"
    copy.mkdir()
    state = {"copy": None}
    monkeypatch.setattr(pack_data, "_existing_copy", lambda root: state["copy"])
    yield client, manager, project_id, copy, state
    builtin.clear_cache()


def url(project_id: str, key: str = "groups", pack: str = "viewpack") -> str:
    return f"/api/v1/projects/{project_id}/packs/{pack}/data/{key}"


def write_proposal(base: Path, value, *, base_revision=0, summary=None) -> Path:
    path = base / pack_data.proposal_rel("viewpack", "groups")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"base_revision": base_revision, "created_at": "2026-11-09T10:00:00+08:00",
                                "value": value, "summary": summary or {"mode": "incremental"}}, ensure_ascii=False),
                    encoding="utf-8")
    return path


# ---- 清单声明 ----


def test_static_check_of_data_declarations(tmp_path):
    good = make_pack(tmp_path / "good", "viewpack", "1.0.1", contributes={"data": [{"key": "groups"}]})
    _manifest, items = checks.run(good, None)
    assert {item["id"]: item["result"] for item in items}["extensions"] == "pass"
    bad = make_pack(tmp_path / "bad", "viewpack", "1.0.2", contributes={
        "data": [{"key": "Groups"}, {"key": "a", "reset_on": ["rule_redo"]}, {"key": "a"}]})
    _manifest, items = checks.run(bad, None)
    result = {item["id"]: item for item in items}["extensions"]
    assert result["result"] == "fail"
    for word in ("Groups", "reset_on", "重复"):
        assert word in result["detail"], word
    many = make_pack(tmp_path / "many", "viewpack", "1.0.3",
                     contributes={"data": [{"key": f"k{index}"} for index in range(21)]})
    _manifest, items = checks.run(many, None)
    assert "最多声明 20 个键" in {item["id"]: item for item in items}["extensions"]["detail"]


# ---- 读写 ----


def test_read_before_any_data(env):
    client, _manager, project_id, _copy, _state = env
    body = client.get(url(project_id)).json()
    assert body == {"revision": 0, "updated_at": None, "updated_by": None, "value": None,
                    "storage": "independent", "proposal": None}


def test_only_enabled_packs_and_declared_keys(env):
    client, _manager, project_id, _copy, _state = env
    assert client.get(url(project_id, pack="otherpack")).json()["code"] == "pack_not_enabled"
    assert client.get(url(project_id, key="unknown")).status_code == 404
    assert client.get(url(project_id, key="Bad_Key")).status_code == 404
    assert client.put(url(project_id, key="unknown"), json={"revision": 0, "value": {}}).status_code == 404


def test_save_bumps_revision_without_a_version(env):
    client, manager, project_id, _copy, _state = env
    root = manager.project_root(project_id)
    before = _git_count(root)
    saved = client.put(url(project_id), json={"revision": 0, "value": GROUPS})
    assert saved.status_code == 200
    body = saved.json()
    assert body["revision"] == 1 and body["value"] == GROUPS and body["updated_by"]
    assert (root / pack_data.data_rel("viewpack", "groups")).is_file()
    assert _git_count(root) == before  # 不提交、不产生版本
    assert client.get(url(project_id)).json()["value"] == GROUPS
    event = buffered(project_id, "pack_data.updated")[-1]["data"]
    assert event == {"pack": "viewpack", "key": "groups", "revision": 1, "by": body["updated_by"]}


def test_stale_revision_is_rejected_with_current_value(env):
    client, _manager, project_id, _copy, _state = env
    client.put(url(project_id), json={"revision": 0, "value": GROUPS})
    stale = client.put(url(project_id), json={"revision": 0, "value": {"format_version": "1", "groups": []}})
    assert stale.status_code == 409
    assert stale.json()["code"] == "pack_data_conflict"
    assert stale.json()["details"]["current"]["value"] == GROUPS
    assert client.put(url(project_id), json={"revision": "1", "value": {}}).status_code == 400
    assert client.put(url(project_id), json={"revision": 1}).status_code == 400


def test_large_value_has_no_old_size_limit(env):
    client, _manager, project_id, _copy, _state = env
    value = {"text": "synthetic" * 40000}
    response = client.put(url(project_id), json={"revision": 0, "value": value})
    assert response.status_code == 200 and response.json()["value"] == value


def test_archived_project_reads_but_cannot_write(env):
    client, _manager, project_id, _copy, _state = env
    client.put(url(project_id), json={"revision": 0, "value": GROUPS})
    client.post(f"/api/v1/projects/{project_id}/archive", json={"archived": True})
    assert client.get(url(project_id)).json()["value"] == GROUPS
    assert client.put(url(project_id), json={"revision": 1, "value": {}}).json()["code"] == "project_archived"
    assert client.delete(f"{url(project_id)}/proposal").json()["code"] == "project_archived"


def test_disabled_pack_keeps_its_data(env):
    client, manager, project_id, _copy, _state = env
    client.put(url(project_id), json={"revision": 0, "value": GROUPS})
    pack_service.disable(manager, project_id, "viewpack")
    assert client.get(url(project_id)).json()["code"] == "pack_not_enabled"
    assert (manager.project_root(project_id) / pack_data.data_rel("viewpack", "groups")).is_file()
    pack_service.enable(manager, project_id, "viewpack")
    assert client.get(url(project_id)).json()["value"] == GROUPS


def test_broken_data_file_reads_as_empty(env):
    client, manager, project_id, _copy, _state = env
    path = manager.project_root(project_id) / pack_data.data_rel("viewpack", "groups")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("不是 JSON", encoding="utf-8")
    assert client.get(url(project_id)).json()["revision"] == 0
    assert client.put(url(project_id), json={"revision": 0, "value": GROUPS}).json()["revision"] == 1


# ---- 助手副本的视图 ----


def test_reading_and_saving_sync_the_view(env):
    client, manager, project_id, copy, state = env
    state["copy"] = copy
    view = copy / pack_data.data_rel("viewpack", "groups")
    client.get(url(project_id))
    assert not view.exists()
    client.put(url(project_id), json={"revision": 0, "value": GROUPS})
    assert json.loads(view.read_text(encoding="utf-8"))["revision"] == 1
    view.write_text("{}", encoding="utf-8")  # 助手改了视图：不影响正式数据，下次读取覆盖回来
    assert client.get(url(project_id)).json()["value"] == GROUPS
    assert json.loads(view.read_text(encoding="utf-8"))["value"] == GROUPS


def test_broken_copy_does_not_block_the_page(env, tmp_path):
    client, _manager, project_id, _copy, state = env
    blocked = tmp_path / "blocked"
    blocked.write_text("不是目录", encoding="utf-8")  # 副本路径是个文件：同步一定失败
    state["copy"] = blocked
    assert client.get(url(project_id)).status_code == 200
    assert client.put(url(project_id), json={"revision": 0, "value": GROUPS}).json()["revision"] == 1


# ---- 待确认方案 ----


def test_proposal_is_shown_but_not_applied(env):
    client, _manager, project_id, copy, state = env
    state["copy"] = copy
    proposed = {"format_version": "1", "groups": [{"name": "履约与库存", "rules": ["超卖拦截", "预售发货时限"]}]}
    write_proposal(copy, proposed, summary={"mode": "incremental", "assigned": 2})
    body = client.get(url(project_id)).json()
    assert body["value"] is None and body["revision"] == 0
    assert body["proposal"]["invalid"] is False and body["proposal"]["value"] == proposed
    assert body["proposal"]["summary"]["assigned"] == 2 and body["proposal"]["stale"] is False


def test_apply_is_a_normal_save_that_clears_the_proposal(env):
    client, _manager, project_id, copy, state = env
    state["copy"] = copy
    path = write_proposal(copy, GROUPS)
    applied = client.put(url(project_id), json={"revision": 0, "value": GROUPS, "clear_proposal": True}).json()
    assert applied["revision"] == 1 and applied["proposal"] is None and not path.exists()


def test_discard_keeps_the_data(env):
    client, manager, project_id, copy, state = env
    client.put(url(project_id), json={"revision": 0, "value": GROUPS})
    state["copy"] = copy
    path = write_proposal(copy, {"format_version": "1", "groups": []}, base_revision=1)
    root_path = write_proposal(manager.project_root(project_id), {"format_version": "1", "groups": []})
    body = client.delete(f"{url(project_id)}/proposal").json()
    assert body["value"] == GROUPS and body["revision"] == 1 and body["proposal"] is None
    assert not path.exists() and not root_path.exists()


def test_proposal_older_than_current_data_is_marked_stale(env):
    client, _manager, project_id, copy, state = env
    state["copy"] = copy
    write_proposal(copy, GROUPS, base_revision=0)
    client.put(url(project_id), json={"revision": 0, "value": {"format_version": "1", "groups": []}})
    assert client.get(url(project_id)).json()["proposal"]["stale"] is True


def test_proposal_in_workspace_when_there_is_no_copy(env):
    client, manager, project_id, _copy, _state = env
    write_proposal(manager.project_root(project_id), GROUPS)
    assert client.get(url(project_id)).json()["proposal"]["value"] == GROUPS


@pytest.mark.parametrize("content", ["不是 JSON", "[1, 2]", '{"base_revision": 0}'])
def test_unusable_proposal_is_reported_not_read(env, content):
    client, _manager, project_id, copy, state = env
    state["copy"] = copy
    path = copy / pack_data.proposal_rel("viewpack", "groups")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    assert client.get(url(project_id)).json()["proposal"] == {"invalid": True}


def test_large_proposal_is_not_truncated(env):
    client, _manager, project_id, copy, state = env
    state["copy"] = copy
    value = {"text": "synthetic" * 40000}
    write_proposal(copy, value)
    assert client.get(url(project_id)).json()["proposal"]["value"] == value


def test_linked_proposal_is_not_followed(env, tmp_path):
    client, _manager, project_id, copy, state = env
    state["copy"] = copy
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"value": "外部文件"}), encoding="utf-8")
    path = copy / pack_data.proposal_rel("viewpack", "groups")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(secret, path)
    except OSError:
        pytest.skip("这台机器不能建符号链接")
    assert client.get(url(project_id)).json()["proposal"] == {"invalid": True}
    client.delete(f"{url(project_id)}/proposal")
    assert not path.is_symlink() and secret.is_file()  # 删的是链接本身


# ---- 多文件打包下载 ----


def _write_rules(root: Path) -> dict[str, bytes]:
    files = {"ontology/rule/满减叠加上限.md": "# 规则描述\n同一订单满减最多叠加两档。\n".encode("utf-8"),
             "ontology/rule/超卖拦截.md": "# 规则描述\n可售库存为 0 时拒绝下单。\n".encode("utf-8")}
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return files


def _download(client, project_id: str, body: dict):
    return client.post(f"/api/v1/projects/{project_id}/files/download", json=body)


def test_download_zips_the_files_as_named(env):
    client, manager, project_id, _copy, _state = env
    files = _write_rules(manager.project_root(project_id))
    response = _download(client, project_id, {"name": "价格与优惠", "items": [
        {"path": "ontology/rule/满减叠加上限.md", "as": "价格与优惠/满减叠加上限.md"},
        {"path": "ontology/rule/超卖拦截.md"}]})
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    assert "%E4%BB%B7%E6%A0%BC%E4%B8%8E%E4%BC%98%E6%83%A0.zip" in response.headers["content-disposition"]
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert sorted(archive.namelist()) == ["价格与优惠/满减叠加上限.md", "超卖拦截.md"]
    assert archive.read("价格与优惠/满减叠加上限.md") == files["ontology/rule/满减叠加上限.md"]


@pytest.mark.parametrize("item, code", [
    ({"path": "resource/others/资料.md"}, "invalid_argument"),
    ({"path": ".git/config"}, "path_forbidden"),
    ({"path": "ontology/../.git/config"}, "path_forbidden"),
    ({"path": "ontology/rule/超卖拦截.md", "as": "../超卖拦截.md"}, "invalid_argument"),
    ({"path": "ontology/rule/超卖拦截.md", "as": "a:b.md"}, "invalid_argument"),
])
def test_download_rejects_bad_paths(env, item, code):
    client, manager, project_id, _copy, _state = env
    _write_rules(manager.project_root(project_id))
    assert _download(client, project_id, {"items": [item]}).json()["code"] == code


def test_download_is_all_or_nothing(env):
    client, manager, project_id, _copy, _state = env
    _write_rules(manager.project_root(project_id))
    response = _download(client, project_id, {"items": [{"path": "ontology/rule/超卖拦截.md"},
                                                         {"path": "ontology/rule/不存在.md"}]})
    assert response.status_code == 404
    assert response.json()["details"] == {"paths": ["ontology/rule/不存在.md"], "total": 1}


def test_download_rejects_duplicate_names_but_accepts_full_selection(env, monkeypatch):
    client, manager, project_id, _copy, _state = env
    _write_rules(manager.project_root(project_id))
    duplicate = _download(client, project_id, {"items": [
        {"path": "ontology/rule/超卖拦截.md", "as": "x.md"}, {"path": "ontology/rule/满减叠加上限.md", "as": "x.md"}]})
    assert duplicate.status_code == 400
    response = _download(client, project_id, {"items": [
        {"path": "ontology/rule/超卖拦截.md", "as": f"alpha/beta/gamma/{index}.md"} for index in range(1001)]})
    assert response.status_code == 200
    assert len(zipfile.ZipFile(io.BytesIO(response.content)).namelist()) == 1001


def test_archived_project_can_still_download(env):
    client, manager, project_id, _copy, _state = env
    _write_rules(manager.project_root(project_id))
    client.post(f"/api/v1/projects/{project_id}/archive", json={"archived": True})
    assert _download(client, project_id, {"items": [{"path": "ontology/rule/超卖拦截.md"}]}).status_code == 200


def test_undeclared_builtin_page_is_rejected(tmp_path):
    page = {"id": "sample-board", "page_api": ">=1.0 <2.0", "nav": {"title": "合成页面", "icon": "layers", "order": 4}}
    pack = make_pack(tmp_path / "p", "pagepack", "1.0.0", contributes={"pages": [page]})
    _manifest, items = checks.run(pack, None)
    assert {item["id"]: item["result"] for item in items}["frontend"] == "fail"
