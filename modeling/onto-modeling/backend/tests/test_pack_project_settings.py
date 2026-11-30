"""插件项目设置与保护声明测试；包、项目及操作者均为人工合成。"""

from __future__ import annotations

import copy
import json
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.services.packs import checks, manifest as mf, project_settings as settings
from app.services.workspace.errors import WorkspaceError
from tests.pack_helpers import make_pack


def _declarations() -> dict:
    return {
        "commands": ["reuse-demo-init"],
        "settings": [
            {"key": "mode", "type": "enum", "choices": ["extend_only", "customizable"],
             "default": "extend_only", "one_way": True},
            {"key": "caption", "type": "str", "default": "合成项目"},
            {"key": "show_details", "type": "bool", "default": False},
        ],
        "protect": {"dependency": "public", "level_from": "mode",
                    "levels": {"extend_only": "readonly", "customizable": "retain"}, "state_format": 1},
        "create_options": [{"id": "inherit", "title": "继承公共本体", "dependency": "public",
                            "init": "/reuse-demo-init"}],
    }


def _manifest(contributes=None):
    return mf.parse({"name": "reuse-demo", "version": "0.1.0", "kind": "capability", "kernel_api": ">=1.0 <2.0",
                     "contributes": _declarations() if contributes is None else contributes})


class SyntheticManager:
    def __init__(self, path: Path):
        self.data_dir = path
        self.root = path / "workspaces" / "project_alpha"
        self.root.mkdir(parents=True)
        self.lock = threading.RLock()

    def project_root(self, project_id):
        if project_id != "project_alpha":
            raise WorkspaceError("合成项目不存在", 404, "not_found")
        return self.root

    def _project_lock(self, project_id):
        self.project_root(project_id)
        return self.lock


def test_legacy_manifest_has_no_new_constraints():
    manifest = _manifest({"commands": ["reuse-demo-init"]})
    assert manifest.settings() == []
    assert manifest.protection() is None
    assert manifest.create_options() == []
    assert "settings" not in manifest.contributes


def test_valid_declarations_and_defensive_accessors():
    manifest = _manifest()
    assert manifest.protection()["levels"]["extend_only"] == "readonly"
    manifest.protection()["levels"]["extend_only"] = "retain"
    manifest.settings()[0]["choices"].reverse()
    assert manifest.protection()["levels"]["extend_only"] == "readonly"
    assert manifest.settings()[0]["choices"][0] == "extend_only"


@pytest.mark.parametrize("mutate", [
    lambda data: data.update(settings={}),
    lambda data: data["settings"].append(dict(data["settings"][0])),
    lambda data: data["settings"][0].update(default="unknown"),
    lambda data: data["settings"][0].update(choices=["same", "same"]),
    lambda data: data["settings"][0].update(choices=[{"nested": True}]),
    lambda data: data["settings"][1].update(one_way=True),
    lambda data: data["settings"][2].update(default=1),
    lambda data: data["protect"].update(level_from="caption"),
    lambda data: data["protect"].update(levels={"extend_only": "readonly"}),
    lambda data: data["protect"].update(dependency="../public"),
    lambda data: data["protect"].update(state_format=True),
    lambda data: data["create_options"][0].update(dependency="different"),
    lambda data: data["create_options"][0].update(init="/other-init"),
    lambda data: data["create_options"][0].update(title=""),
])
def test_invalid_declarations_fail_with_manifest_error(mutate):
    data = _declarations()
    mutate(data)
    with pytest.raises(mf.ManifestError):
        _manifest(data)


def test_private_pack_cannot_claim_strong_declarations(tmp_path):
    source = make_pack(tmp_path, "reuse-demo", "0.1.0", files={"commands/reuse-demo-init.md": "合成初始化\n"},
                       contributes=_declarations())
    _, private = checks.run(source, tenant=True, private=True)
    _, reviewed = checks.run(source, tenant=True, private=False)
    assert next(item for item in private if item["id"] == "declaration_not_allowed")["result"] == "fail"
    assert checks.summary(reviewed)["fail"] == 0


def test_ordinary_private_pack_static_checks_are_unchanged(tmp_path):
    source = make_pack(tmp_path, "reuse-demo", "0.1.0")
    _, private = checks.run(source, tenant=True, private=True)
    assert checks.summary(private)["fail"] == 0
    assert not any(item["id"] == "declaration_not_allowed" for item in private)


@pytest.mark.parametrize("private", [False, True])
def test_upload_path_passes_private_scope_to_static_check(tmp_path, private):
    from app.services.packs.repository import PackRepository
    from app.services.packs.uploads import UploadError, UploadStore

    source = make_pack(tmp_path / "source", "reuse-demo", "0.1.0",
                       files={"commands/reuse-demo-init.md": "合成初始化\n"}, contributes=_declarations())
    archive = tmp_path / "synthetic-package.zip"
    with zipfile.ZipFile(archive, "w") as package:
        for path in source.rglob("*"):
            if path.is_file():
                package.write(path, path.relative_to(source).as_posix())
    store = UploadStore(PackRepository(tmp_path / "data"), tmp_path / "assets")
    record = store.create(archive, "synthetic-package.zip", by="operator_a",
                          tenant_label="customer_a", private=private)
    checked = store.run_checks(record["id"])
    assert checked["state"] == ("failed" if private else "passed")
    if private:
        with pytest.raises(UploadError) as exc:
            store.install_private(record["id"], by="operator_a")
        assert exc.value.code == "static_check_failed"


@pytest.mark.parametrize("mutate", [
    lambda data: data.pop("protect"),
    lambda data: data["protect"].update(dependency="other"),
    lambda data: data["protect"].update(state_format=2),
    lambda data: data["protect"]["levels"].update(extend_only="retain"),
    lambda data: data["settings"][0].update(one_way=False),
    lambda data: data["settings"][0]["choices"].reverse(),
    lambda data: data["settings"][0].update(default="customizable"),
])
def test_compatibility_rejects_changed_protection_semantics(mutate):
    old = _manifest()
    data = _declarations()
    data.pop("create_options")
    mutate(data)
    assert settings.protection_compatibility(old, _manifest(data))


def test_compatibility_allows_nonsemantic_release_change():
    old = _manifest()
    new_data = copy.deepcopy(old.raw)
    new_data.update(version="0.2.0", description="合成界面文案更新")
    assert settings.protection_compatibility(old, mf.parse(new_data)) == []


def test_defaults_are_read_only_and_unknown_project_fails(tmp_path):
    manager = SyntheticManager(tmp_path)
    assert settings.get(manager, "project_alpha", _manifest())["values"]["mode"] == "extend_only"
    assert not (tmp_path / "pack-project-settings").exists()
    with pytest.raises(WorkspaceError) as exc:
        settings.get(manager, "missing", _manifest())
    assert exc.value.code == "not_found"


def test_change_is_atomic_idempotent_and_outside_project_history(tmp_path):
    manager = SyntheticManager(tmp_path)
    manifest = _manifest()
    kwargs = {"actor": "operator_a", "request_id": "synthetic-request-1"}
    first = settings.update(manager, "project_alpha", manifest, {"mode": "customizable"}, **kwargs)
    assert first["changed"] is True
    assert settings.update(manager, "project_alpha", manifest, {"mode": "customizable"}, **kwargs) == first
    assert list(manager.root.iterdir()) == []
    stored = json.loads(next((tmp_path / "pack-project-settings").glob("*.json")).read_text(encoding="utf-8"))
    assert len(stored["packs"][manifest.name]["history"]) == 1
    assert stored["packs"][manifest.name]["values"]["mode"] == "customizable"
    with pytest.raises(WorkspaceError) as exc:
        settings.update(manager, "project_alpha", manifest, {"mode": "extend_only"}, **kwargs)
    assert exc.value.code == "request_conflict"


def test_one_way_mode_cannot_be_downgraded_or_reset_by_initialize(tmp_path):
    manager = SyntheticManager(tmp_path)
    manifest = _manifest()
    settings.update(manager, "project_alpha", manifest, {"mode": "customizable"},
                    actor="operator_a", request_id="synthetic-request-1")
    with pytest.raises(WorkspaceError) as exc:
        settings.update(manager, "project_alpha", manifest, {"mode": "extend_only"},
                        actor="operator_a", request_id="synthetic-request-2")
    assert exc.value.code == "setting_one_way"
    with pytest.raises(WorkspaceError) as exc:
        settings.update(manager, "project_alpha", manifest, {"mode": "extend_only"},
                        actor="operator_a", request_id="synthetic-request-3", initializing=True)
    assert exc.value.code == "project_settings_initialized"


def test_noop_does_not_duplicate_success_history(tmp_path):
    manager = SyntheticManager(tmp_path)
    manifest = _manifest()
    result = settings.update(manager, "project_alpha", manifest, {"mode": "extend_only"},
                             actor="operator_a", request_id="synthetic-request-1")
    assert result["changed"] is False and result["revision"] == 0
    stored = json.loads(next((tmp_path / "pack-project-settings").glob("*.json")).read_text(encoding="utf-8"))
    assert stored["packs"][manifest.name]["history"] == []


def test_parallel_settings_updates_preserve_other_keys(tmp_path):
    manager = SyntheticManager(tmp_path)
    manifest = _manifest()
    def change(values, request_id):
        settings.update(manager, "project_alpha", manifest, values, actor="operator_a", request_id=request_id)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(change, {"caption": "合成说明"}, "synthetic-request-1")
        second = executor.submit(change, {"show_details": True}, "synthetic-request-2")
        first.result()
        second.result()
    values = settings.get(manager, "project_alpha", manifest)["values"]
    assert values["caption"] == "合成说明" and values["show_details"] is True


def test_failed_storage_does_not_apply_setting(tmp_path, monkeypatch):
    from app.services.packs import repository

    manager = SyntheticManager(tmp_path)
    def fail_write(*_args):
        raise OSError("synthetic storage failure")
    monkeypatch.setattr(repository, "_atomic_write_json", fail_write)
    with pytest.raises(OSError):
        settings.update(manager, "project_alpha", _manifest(), {"mode": "customizable"},
                        actor="operator_a", request_id="synthetic-request-1")
    assert settings.get(manager, "project_alpha", _manifest())["values"]["mode"] == "extend_only"


def test_invalid_persisted_state_fails_closed(tmp_path):
    manager = SyntheticManager(tmp_path)
    manifest = _manifest()
    settings.update(manager, "project_alpha", manifest, {}, actor="operator_a", request_id="synthetic-request-1")
    path = next((tmp_path / "pack-project-settings").glob("*.json"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["packs"][manifest.name]["values"]["mode"] = "unknown"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(WorkspaceError) as exc:
        settings.get(manager, "project_alpha", manifest)
    assert exc.value.code == "project_settings_invalid"
