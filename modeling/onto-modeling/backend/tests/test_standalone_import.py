"""Standalone imports use synthetic content and independent plugin repositories."""

import zipfile

import pytest

from app import config
from app.services.dependencies import dump_lock, load_lock
from app.services.packs import lockfile
from app.services.version_views import revert_preview
from app.services.workspace import WorkspaceManager, _git
from tests.pack_helpers import make_assets, make_pack


REL = "ontology/object/item_a.md"
CONTENT = "# Synthetic object\n\nSynthetic item description.\n"
FLOW = "flow_api: 1\nnodes:\n  - {id: core.research, title: Synthetic research, need: required, done: []}\n"


@pytest.fixture
def environments(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "settings")
    source = WorkspaceManager(tmp_path / "source-data", make_assets(tmp_path / "source", version="0.7.1", flow=FLOW))
    target = WorkspaceManager(tmp_path / "target-data", make_assets(tmp_path / "target", version="0.7.2", flow=FLOW))
    plugin = make_pack(tmp_path / "plugins", "synthetic-builder", "1.0.0")
    source.packs.repository.install(plugin, origin="upload", by="operator_a")
    source.packs.repository.set_channel("synthetic-builder", "stable", "1.0.0")
    meta = source.create_project("project_alpha", owner="operator_a", packs=["synthetic-builder"], created_from="inherit")
    root = source.project_root(meta["id"])
    (root / REL).write_text(CONTENT, encoding="utf-8")
    reference = {"pack": "synthetic-builder", "ontology_id": "package_demo", "release_id": "release_a",
                 "source_project_id": "project_demo", "version": "0.1.0", "digest": "sha256:" + "a" * 64}
    records = {
        ".onto/deps.lock": dump_lock({"public": reference}),
        ".onto/base/public/object/item_a.md": CONTENT,
        ".onto/bindings/public.json": "{}\n",
        ".onto/member-changes.json": "{}\n",
        ".onto/dependency-update.json": "{}\n",
        ".onto/dependency-history/update_a.json": "{}\n",
        "research/note.md": "# Synthetic research\n",
        "resource/others/material.md": "# Synthetic material\n",
    }
    for rel, content in records.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "test: synthetic inherited content")
    return source, target, meta, root


@pytest.mark.parametrize("plugin_state", ["missing", "different_version", "same_version"])
def test_transfer_import_is_editable_without_source_plugin_constraints(environments, tmp_path, plugin_state):
    source, target, meta, root = environments
    if plugin_state != "missing":
        version = "2.0.0" if plugin_state == "different_version" else "1.0.0"
        plugin = make_pack(tmp_path / "target-plugins", "synthetic-builder", version)
        target.packs.repository.install(plugin, origin="upload", by="operator_a")
        target.packs.repository.set_channel("synthetic-builder", "stable", version)
    archive = source.export_zip(meta["id"], "workspace", tmp_path / "transfer.zip")
    source_lock = (root / ".onto/packs.lock").read_bytes()
    source_commit = _git(root, "rev-parse", "HEAD").strip()

    imported = target.import_transfer_zip(archive, owner="operator_b", name="project_beta")
    restored = target.project_root(imported["id"])

    assert imported["created_from"] == "import"
    assert load_lock(restored)["deps"] == {}
    assert {entry.name for entry in lockfile.read(restored).packs} == {"core"}
    assert lockfile.read(restored).get("core").version == target.packs.repository.latest("core", "stable")
    assert not (restored / ".onto/base").exists()
    assert not (restored / ".onto/bindings").exists()
    assert not (restored / ".onto/member-changes.json").exists()
    assert not (restored / ".onto/dependency-update.json").exists()
    assert not (restored / ".onto/dependency-history").exists()
    assert (restored / REL).read_text(encoding="utf-8") == CONTENT
    assert (restored / "research/note.md").read_bytes() == (root / "research/note.md").read_bytes()
    assert (restored / "resource/others/material.md").read_bytes() == (root / "resource/others/material.md").read_bytes()
    assert _git(restored, "show", f"{source_commit}:{REL}") == CONTENT
    assert _git(restored, "status", "--porcelain").strip() == ""
    assert (root / ".onto/packs.lock").read_bytes() == source_lock
    assert load_lock(root)["deps"]
    target.write_file(imported["id"], REL, "# Synthetic object\n\nEditable local content.\n")
    assert "Editable local content" in (restored / REL).read_text(encoding="utf-8")
    target.packs.ensure_lock(restored)


@pytest.mark.parametrize("has_history", [False, True])
def test_legacy_import_ignores_broken_plugin_locks_and_runtime_state(environments, tmp_path, has_history):
    source, target, meta, root = environments
    archive = source.export_zip(meta["id"], "workspace", tmp_path / "transfer.zip")
    legacy = tmp_path / "legacy-transfer.zip"
    with zipfile.ZipFile(archive) as original, zipfile.ZipFile(legacy, "w") as output:
        for info in original.infolist():
            if info.filename in (".onto/deps.lock", ".onto/packs.lock"):
                continue
            if not has_history and info.filename.startswith(".git/"):
                continue
            output.writestr(info, original.read(info))
        output.writestr(".onto/deps.lock", "invalid synthetic dependency lock")
        output.writestr(".onto/packs.lock", "invalid synthetic plugin lock")
        output.writestr(".onto/run/dependency-protection.json", '{"levels":{"public":"readonly"}}')
        output.writestr(".ontology-state/progress.json", "{}")

    imported = target.import_transfer_zip(legacy, owner="operator_b")
    restored = target.project_root(imported["id"])
    assert (restored / REL).read_text(encoding="utf-8") == CONTENT
    assert not (restored / ".onto/run/dependency-protection.json").exists()
    assert not (restored / ".ontology-state/progress.json").exists()
    assert load_lock(restored)["deps"] == {}
    assert lockfile.read(restored).get("core") is not None


@pytest.mark.parametrize("clone_with_history", [False, True])
def test_restoring_old_content_does_not_restore_source_dependency_constraints(environments, tmp_path, clone_with_history):
    source, target, meta, root = environments
    before = _git(root, "rev-parse", "HEAD").strip()
    (root / REL).write_text(CONTENT + "\nSynthetic revision.\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "test: synthetic revision")
    archive = source.export_zip(meta["id"], "workspace", tmp_path / "transfer.zip")
    imported = target.import_transfer_zip(archive, owner="operator_b")
    if clone_with_history:
        imported = target.clone_project(imported["id"], owner="operator_b", name="project_beta", include_history=True)
    restored = target.project_root(imported["id"])
    local_locks = {name: (restored / f".onto/{name}.lock").read_bytes() for name in ("packs", "flow")}
    preview = revert_preview(restored, before, _git(restored, "rev-parse", "HEAD").strip())
    assert preview["packs_lock_changes"] == []
    assert all(not item["path"].startswith(".onto/") for item in preview["files"])

    target.revert_to(imported["id"], before, author="operator_b")

    assert (restored / REL).read_text(encoding="utf-8") == CONTENT
    assert load_lock(restored)["deps"] == {}
    assert all((restored / f".onto/{name}.lock").read_bytes() == content for name, content in local_locks.items())
    target.packs.ensure_lock(restored)
    target.write_file(imported["id"], REL, CONTENT + "\nSynthetic local edit.\n")
    assert _git(restored, "status", "--porcelain").strip() == ""


def test_project_import_api_accepts_transfer_without_source_plugin(environments, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api import deps
    from app.main import app
    from app.services import auth

    source, target, meta, _ = environments
    monkeypatch.setattr(deps, "workspaces", target)
    monkeypatch.setattr(auth, "ENABLED", False)
    archive = source.export_zip(meta["id"], "workspace", tmp_path / "transfer.zip")
    client = TestClient(app)
    upload = client.post("/api/v1/uploads", data={"purpose": "project_import"},
                         files={"file": ("transfer.zip", archive.read_bytes(), "application/zip")})
    assert upload.status_code == 201
    body = {"upload_id": upload.json()["upload_id"], "name": "project_beta"}
    preview = client.post("/api/v1/projects/import/inspect", json=body)
    assert preview.status_code == 200
    assert preview.json()["kind"] == "transfer"
    imported = client.post("/api/v1/projects/import", json=body)
    assert imported.status_code == 201, imported.text
    assert imported.json()["landing_page"] == "studio"
    restored = target.project_root(imported.json()["id"])
    assert load_lock(restored)["deps"] == {}
    assert (restored / REL).read_text(encoding="utf-8") == CONTENT
