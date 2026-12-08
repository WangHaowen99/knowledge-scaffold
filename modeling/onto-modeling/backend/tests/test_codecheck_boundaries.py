"""Synthetic boundary regressions for CodeCheck resource and import fixes."""

import asyncio
import io
import importlib.util
from importlib.machinery import PathFinder
import json
import logging
import secrets
import sys
import tarfile
from types import ModuleType, SimpleNamespace
from pathlib import Path

import pytest

from app.connector_gateway import plugins
from app.connector_gateway.source import worker
from app.connector_gateway.errors import GatewayError
from app.connector_gateway.vault import Vault
from app.evidence.sources import SpecError
from app.services.dependencies import operations, storage
from app.services import streams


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


@pytest.mark.parametrize("name", [r"..\escape.txt", r"nested\escape.txt", "../escape.txt", "C:/escape.txt"])
def test_archive_rejects_nonportable_paths_before_writing(tmp_path, name):
    data = archive_bytes([(name, b"synthetic")])
    with pytest.raises(SpecError, match="路径"):
        plugins._extract(data, tmp_path)
    assert not list(tmp_path.iterdir())


def test_archive_rejects_directory_through_existing_symlink(tmp_path):
    staging = tmp_path / "staging"
    staging.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (staging / "linked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:") as archive:
        member = tarfile.TarInfo("linked/nested")
        member.type = tarfile.DIRTYPE
        archive.addfile(member)
    with pytest.raises(SpecError, match="路径"):
        plugins._extract(buffer.getvalue(), staging)
    assert not list(outside.iterdir())


def test_vault_generates_new_nonce_for_each_write_and_rejects_tampering(tmp_path):
    vault = Vault(tmp_path / "secrets")
    project, reference = "project_alpha", "ds-0123456789ab"
    value = secrets.token_hex(16)
    vault.put(project, reference, {"password": value})
    path = vault._path(project, reference)
    first = path.read_bytes()
    vault.put(project, reference, {"password": value})
    second = path.read_bytes()
    assert len(vault._master()) == 32
    assert first[4:16] != second[4:16]
    assert value.encode() not in second
    assert vault.read(project, reference) == {"password": value}
    path.write_bytes(second[:-1] + bytes([second[-1] ^ 1]))
    with pytest.raises(GatewayError) as error:
        vault.read(project, reference)
    assert error.value.code == "secret_undecryptable"


def test_vault_authentication_binds_reference_as_well_as_project(tmp_path):
    vault = Vault(tmp_path / "secrets")
    project, original, moved = "project_alpha", "ds-0123456789ab", "ds-abcdef012345"
    vault.put(project, original, {"password": secrets.token_hex(16)})
    vault._path(project, moved).write_bytes(vault._path(project, original).read_bytes())
    with pytest.raises(GatewayError) as error:
        vault.read(project, moved)
    assert error.value.code == "secret_undecryptable"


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


def test_vendor_import_preserves_original_driver_priority(tmp_path, monkeypatch):
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    fallback = tmp_path / "fallback"
    fallback.mkdir()
    (vendor / "synthetic_driver.py").write_text("VALUE = 'vendor'\n", encoding="utf-8")
    (fallback / "synthetic_driver.py").write_text("VALUE = 'fallback'\n", encoding="utf-8")
    entry = tmp_path / "connector.py"
    entry.write_text("from synthetic_driver import VALUE\n", encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(fallback), *sys.path])
    original_path, original_finders = list(sys.path), list(sys.meta_path)
    saved = sys.modules.get("onto_source_connector")
    try:
        module = worker._load(str(entry), str(vendor))
        assert module.VALUE == "vendor"
        assert sys.path == original_path
        assert sys.meta_path == original_finders
    finally:
        sys.modules.pop("synthetic_driver", None)
        if saved is None:
            sys.modules.pop("onto_source_connector", None)
        else:
            sys.modules["onto_source_connector"] = saved


@pytest.mark.parametrize("module_name", ["json", "app"])
def test_vendor_rejects_platform_and_standard_library_collisions(tmp_path, module_name):
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / f"{module_name}.py").write_text("raise RuntimeError('must not run')\n", encoding="utf-8")
    entry = tmp_path / "connector.py"
    entry.write_text("VALUE = 'synthetic'\n", encoding="utf-8")
    with pytest.raises(worker.SourceError, match="重名"):
        worker._load(str(entry), str(vendor))


def test_vendor_scope_supports_lazy_imports_and_restores_finders(tmp_path):
    vendor = tmp_path / "vendor"
    vendor.mkdir()
    (vendor / "synthetic_lazy_driver.py").write_text("VALUE = 'synthetic'\n", encoding="utf-8")
    entry = tmp_path / "connector.py"
    entry.write_text("def collect():\n    from synthetic_lazy_driver import VALUE\n    return VALUE\n", encoding="utf-8")
    previous = list(sys.meta_path)
    try:
        with worker._vendor_imports(str(entry), str(vendor)):
            position = previous.index(PathFinder)
            assert sys.meta_path[:position] == previous[:position]
            assert isinstance(sys.meta_path[position], worker.MetaPathFinder)
            assert sys.meta_path[position + 1] is PathFinder
            module = worker._load_entry(entry)
            assert module.collect() == "synthetic"
        assert sys.meta_path == previous
    finally:
        sys.modules.pop("synthetic_lazy_driver", None)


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


def test_common_check_loads_adjacent_inventory_without_shadowing_modules(monkeypatch):
    application = Path(__file__).resolve().parents[2]
    path = application / "plugins" / "common-ontology" / "scripts" / "co_check.py"
    shadow = ModuleType("co_inventory")
    monkeypatch.setitem(sys.modules, "co_inventory", shadow)
    previous_path = list(sys.path)
    spec = importlib.util.spec_from_file_location("synthetic_common_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.co.PACK == "common-ontology"
    assert Path(module.co.__file__).resolve() == path.with_name("co_inventory.py").resolve()
    assert sys.modules["co_inventory"] is shadow
    assert sys.path == previous_path


@pytest.mark.parametrize("ending", ["close", "error", "cancel", "expired"])
def test_event_response_releases_subscription_and_slot_immediately(ending, monkeypatch):
    async def scenario():
        channel = streams.Channel("project", "workspace_demo")
        user = f"synthetic_stream_{ending}"
        request = SimpleNamespace(state=SimpleNamespace(user={"exp": 1} if ending == "expired" else {}))
        if ending == "error":
            async def broken(*_args, **_kwargs):
                yield "synthetic frame"
                raise RuntimeError("synthetic stream failure")

            monkeypatch.setattr(streams, "channel_frames", broken)
        response = streams.channel_stream(request, channel, "", user=user, resync=())
        body = response.body_iterator
        try:
            if ending == "error":
                await anext(body)
                with pytest.raises(RuntimeError, match="synthetic"):
                    await anext(body)
            elif ending == "expired":
                async for _chunk in body:
                    pass
            else:
                await anext(body)
                assert channel.subscriber_count() == streams.open_count(user) == 1
                if ending == "cancel":
                    waiting = asyncio.create_task(anext(body))
                    await asyncio.sleep(0)
                    waiting.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await waiting
                else:
                    await body.aclose()
            assert channel.subscriber_count() == 0
            assert streams.open_count(user) == 0
        finally:
            await body.aclose()

    asyncio.run(scenario())
