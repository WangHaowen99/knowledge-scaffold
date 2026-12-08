"""Version, permission and citation isolation using entirely synthetic sources."""

import json

from tests.artifact_process_policy import child_environment, validated_script

import pytest

from app.services.dependencies import base_writes, dump_lock
from app.services.dependencies.agent_materials import prepare
from app.services.dependencies.materials import list_materials, raw_material, read_material
from app.services.workspace import WorkspaceError, _git
from tests.test_reuse_import_fields import published

ENTRY = "ontology/rule/rule_a.md"
SOURCE = "resource/others/source_demo.md"
RULE = "# 规则描述\n合成规则\n\n# 原始资料来源\nresource/others/source_demo.md#L2\n"
REPORT_TEXT = ("# 合成报告\n\n## 范围扩展\n合成旁证\n\n## 范围\n固定版本依据\n"
               "```markdown\n# 代码里的标题\n```\n### 子节\n合成补充\n\n## 其他\n不应混入当前节\n")


@pytest.fixture
def inherited(published):
    manager, _, upstream, publish = published
    (upstream / SOURCE).write_text("合成资料\n固定版本依据\n", encoding="utf-8")
    (upstream / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    (upstream / ENTRY).write_text(RULE, encoding="utf-8")
    _git(upstream, "add", SOURCE, ENTRY)
    reference, _ = publish()
    reference["pack"] = "scenario-builder"
    pid = manager.create_project("workspace_demo_child", owner="operator_a")["id"]
    root = manager.project_root(pid)
    (root / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    (root / ENTRY).write_text(RULE, encoding="utf-8")
    for rel, data in base_writes("public", {"rule/rule_a.md": RULE}).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (root / ".onto/deps.lock").write_text(dump_lock({"public": reference}), encoding="utf-8")
    return manager, pid, root, upstream, reference


@pytest.fixture(params=["research", "reports"])
def inherited_report(published, request):
    manager, _, upstream, publish = published
    rel = f"{request.param}/report_demo.md"
    (upstream / rel).parent.mkdir(parents=True, exist_ok=True)
    (upstream / rel).write_text(REPORT_TEXT, encoding="utf-8")
    rule = f"# 规则描述\n合成规则\n\n# 来源\n`{rel}#范围`\n"
    (upstream / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    (upstream / ENTRY).write_text(rule, encoding="utf-8")
    _git(upstream, "add", rel, ENTRY)
    reference, _ = publish()
    reference["pack"] = "scenario-builder"
    pid = manager.create_project("workspace_demo_child", owner="operator_a")["id"]
    root = manager.project_root(pid)
    for path, data in {ENTRY: rule.encode(), **base_writes("public", {"rule/rule_a.md": rule})}.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (root / ".onto/deps.lock").write_text(dump_lock({"public": reference}), encoding="utf-8")
    return manager, pid, root, upstream, reference


def test_report_heading_reads_fixed_release_without_copying(inherited_report):
    manager, pid, root, upstream, reference = inherited_report
    item = list_materials(manager, pid, ENTRY, actor="operator_a")["items"][0]
    rel = item["path"]
    assert item["available"] and item["fragments"] == ["范围"]
    assert not (root / rel).exists()
    (upstream / rel).write_text("# 范围\n未发布内容\n", encoding="utf-8")
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text("# 范围\n本地同名内容\n", encoding="utf-8")
    result = read_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a", anchor="范围")
    assert result["anchor_found"] is True
    assert [s["text"] for s in result["segments"]] == [
        "## 范围", "固定版本依据", "```markdown", "# 代码里的标题", "```", "### 子节", "合成补充"]
    assert result["source"]["project_id"] == reference["source_project_id"]
    assert result["source"]["version"] == "0.1.1"
    assert raw_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a")["data"].decode() == REPORT_TEXT
    missing = read_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a", anchor="不存在的小节")
    assert missing["anchor_found"] is False and missing["segments"] == []
    partial = read_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a", anchor="扩展")
    assert [s["text"] for s in partial["segments"]] == ["## 范围扩展", "合成旁证"]


def test_report_read_is_bounded_and_checks_citation_and_owner(inherited_report):
    manager, pid, root, _, reference = inherited_report
    rel = list_materials(manager, pid, ENTRY, actor="operator_a")["items"][0]["path"]
    first = read_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a", anchor="范围", limit=2)
    assert first["total"] == 7 and first["next_offset"] == 2
    second = read_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a", anchor="范围", offset=2, limit=2)
    assert second["segments"][0]["text"] == "```markdown"
    for path in ("research/private.md", "reports/private.md", "research/../private.md", "research/private.json", ".onto/private.md"):
        with pytest.raises(WorkspaceError):
            read_material(manager, pid, ENTRY, path, dependency="public", actor="operator_a")
    manager._update_meta(reference["source_project_id"], owner="operator_b")
    assert not list_materials(manager, pid, ENTRY, actor="operator_a")["items"][0]["available"]
    with pytest.raises(WorkspaceError):
        read_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a")
    manager._update_meta(reference["source_project_id"], owner="operator_a")
    (root / ENTRY).write_text("# 规则描述\n合成本地条目，没有上游引用\n", encoding="utf-8")
    assert list_materials(manager, pid, ENTRY, actor="operator_a")["items"] == []
    with pytest.raises(WorkspaceError):
        raw_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a")


def test_fixed_release_beats_upstream_head_and_local_same_path(inherited):
    manager, pid, root, upstream, _ = inherited
    (upstream / SOURCE).write_text("合成资料\n上游未发布替换\n", encoding="utf-8")
    (root / SOURCE).write_text("本地同名资料\n", encoding="utf-8")
    listing = list_materials(manager, pid, ENTRY, actor="operator_a")
    assert listing["items"][0]["available"]
    result = read_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a", anchor="L2")
    assert result["segments"][0]["text"] == "固定版本依据"
    assert result["source"]["version"] == "0.1.1"
    assert raw_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a")["data"].endswith("固定版本依据\n".encode())


def test_each_request_rechecks_source_ownership_and_never_falls_back(inherited):
    manager, pid, root, _, reference = inherited
    prepare(manager, pid, root)
    assert list((root / ".onto/run/upstream-materials").rglob("source_demo.md"))
    manager._update_meta(reference["source_project_id"], owner="operator_b")
    assert not list_materials(manager, pid, ENTRY, actor="operator_a")["items"][0]["available"]
    with pytest.raises(WorkspaceError):
        read_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a")
    prepare(manager, pid, root)
    assert not list((root / ".onto/run/upstream-materials").rglob("source_demo.md"))


def test_only_current_inherited_citations_are_exposed(inherited):
    manager, pid, root, _, _ = inherited
    with pytest.raises(WorkspaceError):
        read_material(manager, pid, ENTRY, "resource/others/unreferenced.md", dependency="public", actor="operator_a")
    (root / ENTRY).write_text(RULE.replace(SOURCE, "resource/others/local_demo.md"), encoding="utf-8")
    assert list_materials(manager, pid, ENTRY, actor="operator_a")["items"] == []
    with pytest.raises(WorkspaceError):
        list_materials(manager, pid, ENTRY, actor="operator_b")
    for rel in ("../source.md", "resource/others/../source.md", "resource/systems/record.md", "resource/others/source.md:config"):
        with pytest.raises(WorkspaceError):
            read_material(manager, pid, ENTRY, rel, dependency="public", actor="operator_a")


def test_missing_release_record_is_reported_without_reading_latest(inherited):
    manager, pid, _, _, reference = inherited
    (manager.data_dir / "releases" / reference["source_project_id"] / "0.1.1.json").unlink()
    result = list_materials(manager, pid, ENTRY, actor="operator_a")["items"][0]
    assert not result["available"] and "发布记录" in result["reason"]


def test_pagination_and_long_segments_are_bounded(inherited, monkeypatch):
    from app.services.dependencies import materials

    manager, pid, _, _, _ = inherited
    monkeypatch.setattr(materials.source_extract, "extract", lambda _: {
        "status": "ok", "segments": [{"anchor": f"L{i}", "text": "x" * 2100} for i in range(100)]})
    result = read_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a", limit=100)
    assert len(result["segments"]) == 50 and result["next_offset"] == 50
    assert len(result["segments"][0]["text"]) == 1000
    assert result["segments"][0]["next_text_offset"] == 1000


def test_line_range_citation_reads_the_inclusive_upstream_segments(inherited, monkeypatch):
    from app.services.dependencies import materials

    manager, pid, _, _, _ = inherited
    monkeypatch.setattr(materials.source_extract, "extract", lambda _: {
        "status": "ok", "segments": [{"anchor": f"L{i}", "text": f"合成内容 {i}"} for i in range(1, 20)]})
    result = read_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a", anchor="L10-L12")
    assert result["anchor_found"] is True
    assert [segment["anchor"] for segment in result["segments"]] == ["L10", "L11", "L12"]
    assert result["total"] == 3 and result["next_offset"] is None


def test_agent_cache_is_not_versioned_and_contains_source_identity(inherited):
    manager, pid, root, _, _ = inherited
    prepare(manager, pid, root)
    index = json.loads((root / ".onto/run/upstream-materials/index.json").read_text())
    assert index["items"][0]["source"]["commit"]
    assert index["items"][0]["entry"] == ENTRY
    assert not _git(root, "ls-files", ".onto/run/upstream-materials").strip()
    snapshot = root / ".onto/run/upstream-materials" / index["items"][0]["snapshot"]
    assert snapshot.stat().st_mode & 0o005 == 0o005
    assert (snapshot / SOURCE).stat().st_mode & 0o004
    assert not snapshot.stat().st_mode & 0o022


@pytest.mark.parametrize("anchor", ["L2", "L1-L2"])
def test_agent_cli_reads_the_authorized_snapshot_by_id(inherited, anchor):
    import subprocess
    import sys
    from pathlib import Path
    from app import config

    manager, pid, root, _, _ = inherited
    prepare(manager, pid, root)
    script_dir = Path(__file__).resolve().parents[2] / "assets/packs/scenario-builder/scripts"
    script = validated_script(script_dir / "upstream_materials.py", script_dir, {"upstream_materials.py"})
    scripts = Path(config.ASSETS_DIR) / "workspace-toolkit/scripts"
    import os
    env = child_environment(root)
    env["PYTHONPATH"] = str(scripts)
    listing = subprocess.run([sys.executable, str(script), "--entry", ENTRY], cwd=root, env=env,
                             capture_output=True, text=True, check=True, shell=False, timeout=60)
    item = json.loads(listing.stdout)["items"][0]
    read = subprocess.run([sys.executable, str(script), "--id", item["id"], "--anchor", anchor],
                          cwd=root, env=env, capture_output=True, text=True, check=True, shell=False, timeout=60)
    result = json.loads(read.stdout)
    expected = read_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a", anchor=anchor)
    for key in ("segments", "anchor_found", "total", "offset", "next_offset"):
        assert result[key] == expected[key]


def test_agent_cli_report_heading_and_pagination_match_page(inherited_report):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from app import config

    manager, pid, root, _, _ = inherited_report
    prepare(manager, pid, root)
    item = json.loads((root / ".onto/run/upstream-materials/index.json").read_text())["items"][0]
    script_dir = Path(__file__).resolve().parents[2] / "assets/packs/scenario-builder/scripts"
    script = validated_script(script_dir / "upstream_materials.py", script_dir, {"upstream_materials.py"})
    env = child_environment(root)
    env["PYTHONPATH"] = str(Path(config.ASSETS_DIR) / "workspace-toolkit/scripts")
    read = subprocess.run([sys.executable, str(script), "--id", item["id"], "--anchor", "范围",
                           "--offset", "2", "--limit", "3"], cwd=root, env=env,
                          capture_output=True, text=True, encoding="utf-8", check=True, shell=False, timeout=60)
    result = json.loads(read.stdout)
    expected = read_material(manager, pid, ENTRY, item["path"], dependency="public", actor="operator_a",
                             anchor="范围", offset=2, limit=3)
    for key in ("segments", "anchor_found", "total", "offset", "next_offset"):
        assert result[key] == expected[key]


def test_agent_cli_long_segment_continuation_matches_page(inherited, monkeypatch):
    import os
    import subprocess
    import sys
    from pathlib import Path
    from app import config
    from app.services.dependencies import materials

    manager, pid, root, _, _ = inherited
    prepare(manager, pid, root)
    item = json.loads((root / ".onto/run/upstream-materials/index.json").read_text())["items"][0]
    target = root / ".onto/run/upstream-materials" / item["snapshot"] / SOURCE
    original = "synthetic evidence " * 150
    target.write_text(original + "\nsecond segment\n", encoding="utf-8")
    monkeypatch.setattr(materials.source_extract, "extract", lambda _: {
        "status": "ok", "segments": [{"anchor": "L1", "text": original},
                                       {"anchor": "L2", "text": "second segment"}]})
    script_dir = Path(__file__).resolve().parents[2] / "assets/packs/scenario-builder/scripts"
    script = validated_script(script_dir / "upstream_materials.py", script_dir, {"upstream_materials.py"})
    env = child_environment(root)
    env["PYTHONPATH"] = str(Path(config.ASSETS_DIR) / "workspace-toolkit/scripts")
    read = subprocess.run([sys.executable, str(script), "--id", item["id"], "--text-offset", "1000"],
                          cwd=root, env=env, capture_output=True, text=True, encoding="utf-8", check=True, shell=False, timeout=60)
    result = json.loads(read.stdout)
    expected = read_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a", text_offset=1000)
    for key in ("segments", "total", "offset", "next_offset"):
        assert result[key] == expected[key]
    assert len(result["segments"]) == 1
    assert result["segments"][0]["text"] == original[1000:2000]
    assert result["segments"][0]["next_text_offset"] == 2000
    assert result["next_offset"] == 1


@pytest.mark.parametrize("different_commit", [False, True])
def test_agent_snapshot_shares_bytes_only_after_each_entry_authorization(tmp_path, monkeypatch, different_commit):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from app.services.dependencies import agent_materials as service

    root = tmp_path / "workspace"
    root.mkdir()
    source = tmp_path / "source"
    target = source / SOURCE
    target.parent.mkdir(parents=True)
    target.write_text("synthetic evidence\n", encoding="utf-8")
    manager = SimpleNamespace(project_root=lambda _: root, get_project=lambda _: {"owner": "operator_a"})
    monkeypatch.setattr(service, "load_lock", lambda _: {"deps": {"public": {}}})
    monkeypatch.setattr(service, "base_files", lambda *_: {f"rule/rule_{i}.md": b"synthetic" for i in range(3)})
    checked, copies = [], []

    def listing(_manager, _pid, entry, *, actor):
        checked.append((entry, actor))
        commit = "b" * 40 if different_commit and entry.endswith("rule_1.md") else "a" * 40
        return {"items": [{"path": SOURCE, "dependency": "public", "available": not entry.endswith("rule_2.md"),
                           "source": {"project_id": "project_alpha", "commit": commit, "version": "0.1.0"}}]}

    @contextmanager
    def snapshot(*args, **kwargs):
        copies.append(args[2])
        yield {"root": source}

    monkeypatch.setattr(service.materials, "list_materials", listing)
    monkeypatch.setattr(service.materials, "material_snapshot", snapshot)
    monkeypatch.setattr(service.agent_identity, "share_read_only", lambda _: None)
    if not different_commit:
        monkeypatch.setattr(service, "MAX_TOTAL_BYTES", target.stat().st_size)
    prepare(manager, "project_alpha", root)
    items = json.loads((root / service.CACHE / "index.json").read_text())["items"]
    assert len(checked) == 3 and all(actor == "operator_a" for _, actor in checked)
    assert len(copies) == (2 if different_commit else 1)
    assert items[0]["available"] and items[1]["available"]
    assert (items[0]["snapshot"] == items[1]["snapshot"]) is not different_commit
    assert not items[2]["available"] and "snapshot" not in items[2]
    assert len(list((root / service.CACHE).glob("*/" + SOURCE))) == len(copies)


def test_material_routes_keep_owner_scope_and_download_headers(inherited, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api import deps
    from app.main import app
    from app.services import auth

    manager, pid, _, _, _ = inherited
    monkeypatch.setattr(deps, "workspaces", manager)
    monkeypatch.setattr(deps, "actor", lambda _: "operator_a")
    monkeypatch.setattr(auth, "ENABLED", False)
    api = TestClient(app)
    prefix = f"/api/v1/projects/{pid}/deps/materials"
    assert api.get(prefix, params={"entry": ENTRY}).json()["items"][0]["available"]
    params = {"entry": ENTRY, "path": SOURCE, "dependency": "public"}
    assert api.get(f"{prefix}/read", params={**params, "anchor": "L2"}).json()["anchor_found"]
    raw = api.get(f"{prefix}/raw", params=params)
    assert raw.status_code == 200 and raw.headers["cache-control"] == "no-store"
    assert "attachment" in raw.headers["content-disposition"]
    evidence = api.get(f"/api/v1/projects/{pid}/studio/entries/rule:rule_a/evidence").json()
    assert evidence["items"][0]["resolved"]["upstream"]


def test_report_routes_read_heading_and_download_fixed_file(inherited_report, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api import deps
    from app.main import app
    from app.services import auth

    manager, pid, _, _, _ = inherited_report
    monkeypatch.setattr(deps, "workspaces", manager)
    monkeypatch.setattr(deps, "actor", lambda _: "operator_a")
    monkeypatch.setattr(auth, "ENABLED", False)
    api = TestClient(app)
    prefix = f"/api/v1/projects/{pid}/deps/materials"
    item = api.get(prefix, params={"entry": ENTRY}).json()["items"][0]
    params = {"entry": ENTRY, "path": item["path"], "dependency": "public"}
    read = api.get(f"{prefix}/read", params={**params, "anchor": "范围"})
    assert read.status_code == 200 and read.json()["anchor_found"] is True
    assert read.json()["segments"][0]["text"] == "## 范围"
    raw = api.get(f"{prefix}/raw", params=params)
    assert raw.status_code == 200 and raw.text == REPORT_TEXT
    assert raw.headers["cache-control"] == "no-store"
    assert api.get(f"{prefix}/read", params={**params, "path": "research/private.md"}).status_code == 404


def _assert_multilevel_source(inherited, tmp_path):
    import hashlib
    from app.services import release_store
    from app.services.publish.ontology_package import ADAPTER
    from app.services.publish.spi import ReleaseSource

    manager, pid, root, _, first = inherited
    item = list_materials(manager, pid, ENTRY, actor="operator_a")["items"][0]
    rel, anchor = item["path"], item["fragments"][0]
    rule = (root / ENTRY).read_text(encoding="utf-8")
    _git(root, "add", "ontology", ".onto/deps.lock", ".onto/base")
    _git(root, "commit", "-qm", "test: synthetic inherited release")
    commit = _git(root, "rev-parse", "HEAD").strip()
    archive = tmp_path / "synthetic_parent.zip"
    ADAPTER.render(ReleaseSource(project_id=pid, commit=commit, tree=root, state_root=root,
        meta={"id": "package_parent", "name": "workspace_demo_parent"}, version="0.1.1"), archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    reference = {"ontology_id": "package_parent", "release_id": "release_parent", "version": "0.1.1",
                 "digest": "sha256:" + digest, "source_project_id": pid, "pack": "scenario-builder"}
    release_store.save(manager.data_dir, pid, "0.1.1", archive,
        {"commit": commit, "ontology_id": "package_parent", "release_id": "release_parent", "package_digest": digest})
    child = manager.create_project("workspace_demo_leaf", owner="operator_a")["id"]
    leaf = manager.project_root(child)
    for path, data in {ENTRY: rule.encode(), **base_writes("public", {"rule/rule_a.md": rule})}.items():
        target = leaf / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (leaf / ".onto/deps.lock").write_text(dump_lock({"public": reference}), encoding="utf-8")
    result = read_material(manager, child, ENTRY, rel, dependency="public", actor="operator_a", anchor=anchor)
    assert result["source"]["project_id"] == first["source_project_id"]
    manager._update_meta(first["source_project_id"], owner="operator_b")
    with pytest.raises(WorkspaceError):
        read_material(manager, child, ENTRY, rel, dependency="public", actor="operator_a")


def test_multilevel_source_uses_ancestor_version_and_checks_every_owner(inherited, tmp_path):
    _assert_multilevel_source(inherited, tmp_path)


def test_multilevel_report_uses_ancestor_version_and_checks_every_owner(inherited_report, tmp_path):
    _assert_multilevel_source(inherited_report, tmp_path)


def test_historical_symlink_and_missing_conversion_do_not_escape(published):
    manager, _, upstream, publish = published
    binary = "resource/others/source_demo.docx"
    link = upstream / SOURCE
    link.symlink_to("/etc/passwd")
    (upstream / binary).write_bytes(b"synthetic-original")
    (upstream / ENTRY).parent.mkdir(parents=True, exist_ok=True)
    rule = RULE + "\n" + binary + "#p:1\n"
    (upstream / ENTRY).write_text(rule, encoding="utf-8")
    _git(upstream, "add", SOURCE, binary, ENTRY)
    reference, _ = publish()
    reference["pack"] = "scenario-builder"
    pid = manager.create_project("workspace_demo_binary", owner="operator_a")["id"]
    root = manager.project_root(pid)
    for rel, data in {ENTRY: rule.encode(), **base_writes("public", {"rule/rule_a.md": rule})}.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (root / ".onto/deps.lock").write_text(dump_lock({"public": reference}), encoding="utf-8")
    with pytest.raises(WorkspaceError, match="普通文件"):
        raw_material(manager, pid, ENTRY, SOURCE, dependency="public", actor="operator_a")
    result = read_material(manager, pid, ENTRY, binary, dependency="public", actor="operator_a")
    assert result["status"] == "unverifiable" and "文本版" in result["reason"]
