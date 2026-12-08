"""Synthetic regressions for resource and process boundaries in hotspot review."""

import asyncio
from pathlib import Path
import secrets

import pytest

from app.api.errors import ApiError
from app.connector_gateway import vault as vault_module
from app.connector_gateway.errors import GatewayError
from app.connector_gateway.vault import Vault
from app.kernel_guards import dependency_check
from app.services import datasources, streams
from app.services.dependencies import materials
from app.services.workspace.errors import WorkspaceError
from tests.artifact_process_policy import child_environment, validated_script


def test_connector_pack_rejects_count_and_payload_before_read(tmp_path, monkeypatch):
    (tmp_path / "manifest.yaml").write_text("{}", encoding="utf-8")
    (tmp_path / "connector.py").write_text("# synthetic\n", encoding="utf-8")
    monkeypatch.setattr(datasources, "MAX_MEMBERS", 1)
    with pytest.raises(ApiError) as error:
        datasources.pack_tar(tmp_path)
    assert error.value.status == 413
    monkeypatch.setattr(datasources, "MAX_MEMBERS", 10)
    monkeypatch.setattr(datasources, "MAX_EXPANDED_BYTES", 1)
    with pytest.raises(ApiError):
        datasources.pack_tar(tmp_path)


def test_connector_pack_rejects_tar_overhead_limit(tmp_path, monkeypatch):
    (tmp_path / "manifest.yaml").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(datasources, "MAX_TAR_BYTES", 100)
    with pytest.raises(ApiError):
        datasources.pack_tar(tmp_path)


def test_subscription_releases_on_exception_and_cancellation():
    channel = streams.Channel("project", "project_alpha")

    async def scenario():
        with pytest.raises(ValueError):
            with channel.subscription("", asyncio.get_running_loop()):
                assert channel.subscriber_count() == 1
                raise ValueError("synthetic failure")
        assert channel.subscriber_count() == 0
        registered = asyncio.Event()

        async def waiting():
            with channel.subscription("", asyncio.get_running_loop()):
                registered.set()
                await asyncio.Future()

        task = asyncio.create_task(waiting())
        await registered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert channel.subscriber_count() == 0

    asyncio.run(scenario())


def test_vault_rejects_combined_field_limit_without_overwriting(tmp_path):
    vault = Vault(tmp_path)
    original = {f"field_{index}": secrets.token_hex(8) for index in range(vault_module.MAX_FIELDS)}
    vault.put("project_alpha", "ds-0123456789ab", original)
    with pytest.raises(GatewayError) as error:
        vault.put("project_alpha", "ds-0123456789ab", {"another": secrets.token_hex(8)})
    assert error.value.code == "bad_request"
    assert vault.read("project_alpha", "ds-0123456789ab") == original


def test_vault_authenticates_nonce_ciphertext_project_and_reference(tmp_path):
    vault = Vault(tmp_path)
    fields = {"password": secrets.token_hex(16)}
    ref = "ds-0123456789ab"
    vault.put("project_alpha", ref, fields)
    path = vault._path("project_alpha", ref)
    original = path.read_bytes()
    vault.put("project_alpha", ref, fields)
    assert path.read_bytes() != original
    for index in (len(vault_module._MAGIC), len(original) - 1):
        changed = bytearray(original)
        changed[index] ^= 1
        path.write_bytes(changed)
        with pytest.raises(GatewayError) as error:
            vault.read("project_alpha", ref)
        assert error.value.code == "secret_undecryptable"
    path.write_bytes(original)
    wrong_ref = vault._path("project_alpha", "ds-fedcba987654")
    wrong_ref.write_bytes(original)
    with pytest.raises(GatewayError) as error:
        vault.read("project_alpha", "ds-fedcba987654")
    assert error.value.code == "secret_undecryptable"


def test_vault_rejects_oversize_corruption_and_preserves_file(tmp_path, monkeypatch):
    vault = Vault(tmp_path)
    ref = "ds-0123456789ab"
    vault.put("project_alpha", ref, {"password": secrets.token_hex(8)})
    path = vault._path("project_alpha", ref)
    original = path.read_bytes()
    monkeypatch.setattr(vault_module, "_MAX_BLOB_BYTES", 1)
    with pytest.raises(GatewayError) as error:
        vault.read("project_alpha", ref)
    assert error.value.code == "secret_corrupt"
    with pytest.raises(GatewayError):
        vault.put("project_alpha", ref, {"password": secrets.token_hex(8)})
    assert path.read_bytes() == original


def test_vault_write_failure_removes_temporary_and_preserves_record(tmp_path, monkeypatch):
    vault = Vault(tmp_path)
    ref = "ds-0123456789ab"
    original = {"password": secrets.token_hex(16)}
    vault.put("project_alpha", ref, original)
    path = vault._path("project_alpha", ref)
    before = path.read_bytes()

    def unavailable(*_args):
        raise OSError("synthetic fsync failure")

    monkeypatch.setattr(vault_module.os, "fsync", unavailable)
    with pytest.raises(GatewayError) as error:
        vault.put("project_alpha", ref, {"password": secrets.token_hex(16)})
    assert error.value.code == "secrets_unavailable"
    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]
    assert vault.read("project_alpha", ref) == original


@pytest.mark.parametrize("args", [("fetch", "https://example.com"), ("cat-file", "blob", "--help"),
                                  ("--literal-pathspecs", "ls-tree", "-r", "-l", "-z", "HEAD", "--", "../x")])
def test_release_reader_rejects_other_git_operations_before_execution(tmp_path, monkeypatch, args):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("process must not start")

    monkeypatch.setattr(materials.subprocess, "run", forbidden)
    with pytest.raises(WorkspaceError):
        materials._git(tmp_path, *args)


def test_release_reader_uses_verified_args_and_ignores_git_environment(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    calls = []

    def execute(argv, **options):
        calls.append((argv, options))
        return SimpleNamespace(returncode=0, stdout=b"synthetic")

    monkeypatch.setattr(materials.shutil, "which", lambda *_args, **_kwargs: "/usr/bin/git")
    monkeypatch.setattr(materials.subprocess, "run", execute)
    commit = "a" * 40
    assert materials._git(tmp_path, "--literal-pathspecs", "ls-tree", "-r", "-l", "-z", commit,
                          "--", ".onto/deps.lock") == b"synthetic"
    assert materials._git(tmp_path, "cat-file", "blob", commit) == b"synthetic"
    assert len(calls) == 2
    for argv, options in calls:
        assert argv[0] == "/usr/bin/git" and options["shell"] is False
        assert options["timeout"] == 60 and options["cwd"] == tmp_path
        assert "GIT_DIR" not in options["env"] and "GIT_CONFIG_COUNT" not in options["env"]


def test_guard_read_failure_is_closed_and_git_overrides_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "other"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "20")
    monkeypatch.setenv("GIT_CONFIG_KEY_19", "alias.synthetic")
    env = dependency_check._git_environment()
    assert "GIT_DIR" not in env and "GIT_CONFIG_KEY_19" not in env

    def unavailable(*_args, **_kwargs):
        raise OSError("synthetic tool failure")

    monkeypatch.setattr(dependency_check.subprocess, "run", unavailable)
    assert dependency_check.check(tmp_path) == ["无法核对继承成员，按拒绝处理"]


def test_script_validation_rejects_unlisted_external_and_symlink(tmp_path):
    directory = tmp_path / "scripts"
    directory.mkdir()
    script = directory / "allowed.py"
    script.write_text("# synthetic\n", encoding="utf-8")
    assert validated_script(script, directory, {"allowed.py"}) == str(script)
    with pytest.raises(ValueError):
        validated_script(script, directory, {"other.py"})
    outside = tmp_path / "external.py"
    outside.write_text("# synthetic\n", encoding="utf-8")
    with pytest.raises(ValueError):
        validated_script(outside, directory, {"external.py"})
    script.unlink()
    script.symlink_to(outside)
    with pytest.raises(ValueError):
        validated_script(script, directory, {"allowed.py"})


def test_child_environment_excludes_host_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_API_TOKEN", secrets.token_hex(16))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("BASH_ENV", str(tmp_path / "startup"))
    env = child_environment(tmp_path)
    assert {"SYNTHETIC_API_TOKEN", "PYTHONPATH", "BASH_ENV"}.isdisjoint(env)
