"""Synthetic boundary regressions for CodeCheck resource and import fixes."""

import io
import importlib.util
import json
import logging
import sys
import tarfile
from pathlib import Path

import pytest

from app.connector_gateway import plugins
from app.connector_gateway.source import worker
from app.evidence.sources import SpecError
from app.services.dependencies import operations, storage


def archive_bytes(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:") as archive:
        for name, value in files:
            member = tarfile.TarInfo(name)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    return buffer.getvalue()


def test_archive_rejects_member_limit_before_writing_extra_file(tmp_path, monkeypatch):
    monkeypatch.setattr(plugins, "MAX_MEMBERS", 1)
    data = archive_bytes([("manifest.yaml", b"{}"), ("extra.txt", b"synthetic")])
    with pytest.raises(SpecError, match="1"):
        plugins._extract(data, tmp_path)
    assert not (tmp_path / "extra.txt").exists()


def test_archive_rejects_expanded_size_before_writing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(plugins, "MAX_EXPANDED_BYTES", 4)
    data = archive_bytes([("manifest.yaml", b"{}"), ("extra.txt", b"synthetic")])
    with pytest.raises(SpecError, match="上限"):
        plugins._extract(data, tmp_path)
    assert not (tmp_path / "extra.txt").exists()


def test_archive_rejects_input_limit_before_parsing(tmp_path, monkeypatch):
    monkeypatch.setattr(plugins, "MAX_TAR_BYTES", 1)
    with pytest.raises(SpecError, match="上限"):
        plugins._extract(b"synthetic", tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_archive_converts_truncated_member_to_validation_error(tmp_path):
    header = tarfile.TarInfo("manifest.yaml")
    header.size = 1024
    with pytest.raises(SpecError, match="tar"):
        plugins._extract(header.tobuf() + b"short", tmp_path)


@pytest.mark.parametrize("failure", ["serialize", "replace"])
def test_state_write_failure_preserves_previous_and_removes_temporary(tmp_path, monkeypatch, failure):
    path = tmp_path / "state.json"
    original = {"format": 1, "value": "synthetic original"}
    storage.write_state(path, original)

    if failure == "replace":
        def unavailable(*_args):
            raise OSError("synthetic replacement failure")

        monkeypatch.setattr(storage.os, "replace", unavailable)
        value, error = {"format": 1}, OSError
    else:
        value, error = {"format": 1, "value": object()}, TypeError
    with pytest.raises(error):
        storage.write_state(path, value)
    assert json.loads(path.read_text(encoding="utf-8")) == original
    assert list(tmp_path.iterdir()) == [path]


def test_vendor_import_keeps_platform_priority_and_loads_unique_driver(tmp_path, monkeypatch):
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / "synthetic_driver.py").write_text("VALUE = 'synthetic'\n", encoding="utf-8")
    (vendor / "json.py").write_text("raise AssertionError('shadowed stdlib')\n", encoding="utf-8")
    entry = tmp_path / "connector.py"
    entry.write_text("import json\nfrom synthetic_driver import VALUE\n", encoding="utf-8")
    monkeypatch.setattr(sys, "path", list(sys.path))
    saved = sys.modules.get("onto_source_connector")
    try:
        module = worker._load(str(entry), str(vendor))
        assert module.json is json and module.VALUE == "synthetic"
        assert sys.path[-1] == str(vendor.resolve())
    finally:
        sys.modules.pop("synthetic_driver", None)
        if saved is None:
            sys.modules.pop("onto_source_connector", None)
        else:
            sys.modules["onto_source_connector"] = saved


@pytest.mark.parametrize("value", [[], {"item": []}, {1: "local"}, {"item": {"action": "other", "key": "a"}}])
def test_invalid_conflict_choices_are_rejected(value):
    assert not operations._valid_choices(value)


def test_conflict_choices_preserve_existing_forms():
    assert operations._valid_choices({"a": "local", "b": "upstream", "c": "manual"})
    assert operations._valid_choices({"a": {"action": "rename", "key": "synthetic"}})


@pytest.mark.parametrize("value", [[], {"item": 1}, {"item": "x" * (512 * 1024 + 1)}])
def test_invalid_manual_candidates_are_rejected(value):
    assert not operations._valid_edits(value)


def test_manual_candidate_total_is_bounded_in_encoded_bytes():
    chunk = "合" * (512 * 1024 // 3)
    assert operations._valid_edits({str(index): chunk for index in range(4)})
    assert not operations._valid_edits({str(index): chunk for index in range(5)})


@pytest.mark.parametrize("relative", [
    "assets/workspace-toolkit/scripts/state_helper.py",
    "plugins/common-ontology/scripts/co_inventory.py",
    "plugins/common-ontology/scripts/co_check.py",
    "plugins/build_pack.py",
])
def test_cli_channels_ignore_root_logging_and_do_not_duplicate(relative, monkeypatch, capsys):
    application = Path(__file__).resolve().parents[2]
    scripts = application / "assets" / "workspace-toolkit" / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("synthetic_cli_output", application / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(logging.getLogger(), "level", logging.CRITICAL)
    for _ in range(2):
        module._output('{"value":"人工合成"}')
        module._output("synthetic diagnostic", stream=sys.stderr)
        output = capsys.readouterr()
        assert json.loads(output.out) == {"value": "人工合成"}
        assert output.err == "synthetic diagnostic\n"
