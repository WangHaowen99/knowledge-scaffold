"""Synthetic inheritance publication keeps source analysis pinned and local checks required."""

import subprocess

import pytest

from app.services.dependencies import dump_lock
from app.services.dependencies.research import inherited_analysis
from app.services.publish.stages import readiness
from app.services.workspace.gitops import _git
from tests.test_reuse_import_fields import published


@pytest.fixture
def scene(published):
    manager, _, source, publish = published
    report = source / "research/report_demo.md"
    report.write_text("# 合成资料分析\n固定版本输入已核对。\n", encoding="utf-8")
    _git(source, "add", "research")
    reference, _ = publish()
    reference["pack"] = "scenario-builder"
    pid = manager.create_project("workspace_demo_child", owner="operator_a")["id"]
    root = manager.project_root(pid)
    (root / ".onto/deps.lock").write_text(dump_lock({"public": reference}), encoding="utf-8")
    return manager, pid, root, source, reference


def test_pinned_report_completes_only_inherited_research(scene):
    manager, pid, root, source, _ = scene
    (source / "research/report_demo.md").unlink()
    assert inherited_analysis(manager, pid, root)
    stages = {row["key"]: row["finished"] for row in readiness(manager, pid)["stages"]}
    assert stages["research"] and not stages["validate"]
    assert not (root / "research/report_demo.md").exists()
    assert not any((root / "resource").rglob("*.md"))


def test_current_local_inputs_still_require_local_analysis(scene):
    manager, pid, root, _, _ = scene
    (root / "resource/others/local_delta.md").write_text("合成增量输入", encoding="utf-8")
    assert not inherited_analysis(manager, pid, root)
    assert not next(row for row in readiness(manager, pid)["stages"] if row["key"] == "research")["finished"]


def test_empty_material_directives_do_not_require_reupload(scene):
    manager, pid, root, _, _ = scene
    (root / "resource/materials.json").write_text("{}", encoding="utf-8")
    assert inherited_analysis(manager, pid, root)


@pytest.mark.parametrize("field,value", [("digest", "sha256:" + "f" * 64), ("release_id", "release_other")])
def test_changed_release_identity_fails_closed(scene, field, value):
    manager, pid, root, _, reference = scene
    (root / ".onto/deps.lock").write_text(dump_lock({"public": {**reference, field: value}}), encoding="utf-8")
    assert not inherited_analysis(manager, pid, root)


def test_different_source_owner_cannot_supply_analysis(scene, monkeypatch):
    manager, pid, root, _, reference = scene
    get_project = manager.get_project
    monkeypatch.setattr(manager, "get_project", lambda project_id: (
        {**get_project(project_id), "owner": "operator_b"}
        if project_id == reference["source_project_id"] else get_project(project_id)))
    assert not inherited_analysis(manager, pid, root)


def test_unpublished_report_cannot_complete_research(published):
    manager, _, source, publish = published
    reference, _ = publish()
    reference["pack"] = "scenario-builder"
    (source / "research/report_demo.md").write_text("# 合成未发布报告", encoding="utf-8")
    pid = manager.create_project("workspace_demo_child", owner="operator_a")["id"]
    root = manager.project_root(pid)
    (root / ".onto/deps.lock").write_text(dump_lock({"public": reference}), encoding="utf-8")
    assert not inherited_analysis(manager, pid, root)


def test_missing_dependency_lock_keeps_original_stage_rules(scene):
    manager, pid, root, _, _ = scene
    (root / ".onto/deps.lock").unlink()
    assert not inherited_analysis(manager, pid, root)
    assert not next(row for row in readiness(manager, pid)["stages"] if row["key"] == "research")["finished"]


def test_source_read_timeout_keeps_analysis_incomplete(scene, monkeypatch):
    from app.services.dependencies import research

    manager, pid, root, _, _ = scene

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("git", 60)

    monkeypatch.setattr(research, "_git", timeout)
    assert not inherited_analysis(manager, pid, root)
