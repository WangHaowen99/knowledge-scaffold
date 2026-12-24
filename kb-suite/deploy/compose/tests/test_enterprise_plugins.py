"""Synthetic profiles prove retirement touches only the two plugin code directories."""
import importlib.util
import logging
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "swarm/enterprise/migrate_plugins.py"
spec = importlib.util.spec_from_file_location("enterprise_plugin_migration", SCRIPT)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def source_at(root):
    source = root / "image"
    plugin = source / "kb-manager"
    plugin.mkdir(parents=True)
    assets = plugin / "frontend/dist/assets"
    assets.mkdir(parents=True)
    (assets / "entry.js").write_text("void 0", encoding="utf-8")
    (assets / "entry.css").write_text("body{}", encoding="utf-8")
    (assets.parent / "index.html").write_text(
        '<script src="./assets/entry.js"></script><link rel="stylesheet" href="./assets/entry.css">',
        encoding="utf-8",
    )
    (plugin / "extension.yaml").write_text("id: kb-manager\n", encoding="utf-8")
    (plugin / "extension.py").write_text("# synthetic new plugin\n", encoding="utf-8")
    return source


@pytest.mark.parametrize("missing", ["index.html", "assets/entry.js", "assets/entry.css"])
def test_missing_page_asset_preserves_active_plugin(tmp_path, missing):
    source = source_at(tmp_path)
    (source / "kb-manager/frontend/dist" / missing).unlink()
    profile = tmp_path / "profile"
    existing = profile / "kb-manager/frontend/dist/index.html"
    existing.parent.mkdir(parents=True)
    existing.write_text("previous", encoding="utf-8")
    with pytest.raises(ValueError, match="kb-manager"):
        migration.migrate(source, profile)
    assert existing.read_text(encoding="utf-8") == "previous"


def test_migrates_both_profiles_and_preserves_unrelated_data(tmp_path, capsys):
    source = source_at(tmp_path)
    for name in ("execution", "gateway"):
        profile = tmp_path / name / "application_plugins"
        for plugin in ("kb-manager", "da-analyst", "unrelated"):
            (profile / plugin).mkdir(parents=True)
            (profile / plugin / "keep.txt").write_text("synthetic old code", encoding="utf-8")
        document = profile.parent / "session-document.txt"
        document.write_text("synthetic document", encoding="utf-8")
        migration.migrate(source, profile)
        migration.migrate(source, profile)
        assert not (profile / "da-analyst").exists()
        assert not (profile / "kb-manager/keep.txt").exists()
        assert (profile / "kb-manager/extension.py").read_text() == "# synthetic new plugin\n"
        assert (profile / "unrelated/keep.txt").read_text() == "synthetic old code"
        assert document.read_text() == "synthetic document"
        assert any((p / "da-analyst/keep.txt").is_file()
                   for p in profile.parent.glob(".retired-plugin-code-*"))
    assert capsys.readouterr().out == ""


def test_repeated_upgrade_only_replaces_changed_plugin_and_can_restore_previous_image(tmp_path):
    source = source_at(tmp_path)
    profile = tmp_path / 'profile'
    migration.migrate(source, profile)
    installed = profile / 'kb-manager/frontend/dist/assets/entry.js'
    cache = profile / 'kb-manager/__pycache__'
    cache.mkdir()
    (cache / 'extension.pyc').touch()
    migration.migrate(source, profile)
    assert cache.is_dir()
    old = installed.read_bytes()
    asset = source / 'kb-manager/frontend/dist/assets/entry.js'
    asset.write_bytes(b'void 1')
    migration.migrate(source, profile)
    assert installed.read_bytes() == b'void 1'
    assert any(path.read_bytes() == old for path in tmp_path.glob('.retired-plugin-code-*/kb-manager/frontend/dist/assets/entry.js'))
    asset.write_bytes(old)
    migration.migrate(source, profile)
    assert installed.read_bytes() == old


def test_main_reports_once_per_run_without_changing_host_logging(tmp_path, monkeypatch, caplog, capsys):
    source = source_at(tmp_path)
    profile = tmp_path / "profile"
    monkeypatch.setattr("sys.argv", [str(SCRIPT), "--source", str(source), "--profile", str(profile)])
    root = logging.getLogger()
    with caplog.at_level(logging.ERROR):
        before = (root.level, root.handlers[:], root.filters[:], root.disabled)
        migration.main()
        migration.main()
        assert (root.level, root.handlers, root.filters, root.disabled) == before
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "Staged kb-manager; retired standalone plugin is absent from this profile.",
    ] * 2
    assert captured.out == ""
    assert not caplog.records


def test_failed_main_does_not_report_success(tmp_path, monkeypatch, capsys):
    source = tmp_path / "missing-image"
    profile = tmp_path / "profile"
    monkeypatch.setattr("sys.argv", [str(SCRIPT), "--source", str(source), "--profile", str(profile)])
    with pytest.raises(FileNotFoundError):
        migration.main()
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""


def test_invalid_image_does_not_change_existing_profile(tmp_path):
    source = tmp_path / "image"
    source.mkdir()
    profile = tmp_path / "profile"
    (profile / "da-analyst").mkdir(parents=True)
    with pytest.raises(ValueError):
        migration.migrate(source, profile)
    assert (profile / "da-analyst").is_dir()


def test_rejects_symlink_target_without_touching_destination(tmp_path):
    source = source_at(tmp_path)
    profile = tmp_path / "profile"
    profile.mkdir()
    outside = tmp_path / "unrelated"
    outside.mkdir()
    (profile / "da-analyst").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        migration.migrate(source, profile)
    assert outside.is_dir()
    assert (profile / "da-analyst").is_symlink()


def test_copy_failure_leaves_old_plugin_available(tmp_path, monkeypatch):
    source = source_at(tmp_path)
    profile = tmp_path / "profile"
    (profile / "da-analyst").mkdir(parents=True)
    def fail_copy(*args, **kwargs):
        raise OSError("synthetic copy failure")
    monkeypatch.setattr(migration.shutil, "copytree", fail_copy)
    with pytest.raises(OSError):
        migration.migrate(source, profile)
    assert (profile / "da-analyst").is_dir()


def test_install_failure_restores_both_old_directories(tmp_path, monkeypatch):
    source = source_at(tmp_path)
    profile = tmp_path / "profile"
    for name in ("kb-manager", "da-analyst"):
        (profile / name).mkdir(parents=True)
        (profile / name / "old.txt").write_text("synthetic", encoding="utf-8")
    replace = migration.os.replace
    def fail_install(src, dst):
        if Path(src).parent.name.startswith(".plugin-stage-"):
            raise OSError("synthetic install failure")
        return replace(src, dst)
    monkeypatch.setattr(migration.os, "replace", fail_install)
    with pytest.raises(OSError):
        migration.migrate(source, profile)
    assert all((profile / name / "old.txt").is_file() for name in ("kb-manager", "da-analyst"))
