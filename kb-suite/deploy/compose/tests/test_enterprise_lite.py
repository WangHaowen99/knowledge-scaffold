"""Ensure a Lite checkout cannot replace a running development instance or its binding."""

import sqlite3
import sys
import tarfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest


ENTERPRISE = Path(__file__).resolve().parents[1] / "swarm/enterprise"
with patch.object(sys, "path", [str(ENTERPRISE), *sys.path]):
    import bind_lite
    import prepare_lite


@pytest.mark.parametrize("revision, message", [
    ("0" * 40, "official Lite tools"), (prepare_lite.LITE_REVISION, "service library"),
])
def test_wrong_or_incomplete_launcher_leaves_no_checkout(tmp_path, revision, message):
    launcher = tmp_path / "lite.tar"
    with tarfile.TarFile(launcher, mode="w", pax_headers={"comment": revision}) as archive:
        archive.addfile(tarfile.TarInfo("deploy/jiuwenswarm-ee-lite/config/env.sh"))
    checkout = tmp_path / "checkout"
    with pytest.raises(ValueError, match=message):
        prepare_lite.prepare(tmp_path, launcher, checkout)
    assert not checkout.exists()


@pytest.mark.parametrize("problem", ["duplicate", "oversize"])
def test_invalid_script_rejected_before_lite_files_are_written(tmp_path, problem):
    launcher = tmp_path / "lite.tar"
    headers = {"comment": prepare_lite.LITE_REVISION}
    with tarfile.TarFile(launcher, mode="w", pax_headers=headers) as archive:
        for name in ("lib/process.sh", "config/env.sh", "lib/services.sh"):
            item = tarfile.TarInfo((prepare_lite.LITE_DIR / name).as_posix())
            if problem == "oversize" and name == "lib/services.sh":
                item.size = prepare_lite.MAX_SCRIPT_BYTES + 1
            archive.addfile(item, BytesIO(bytes(item.size)))
        if problem == "duplicate":
            archive.addfile(tarfile.TarInfo((prepare_lite.LITE_DIR / "config/env.sh").as_posix()))
    with pytest.raises(ValueError, match="service library entry"):
        prepare_lite.stage_launcher(launcher, tmp_path)
    assert not (tmp_path / prepare_lite.LITE_DIR).exists()


def test_existing_checkout_survives_repeated_preparation(tmp_path):
    checkout = tmp_path / "checkout"
    data = checkout / "run/data"
    data.mkdir(parents=True)
    (data / "manager.db").write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        prepare_lite.prepare(tmp_path, tmp_path / "lite.tar", checkout)
    assert (data / "manager.db").read_bytes() == b"existing"


def test_lite_plugin_works_without_chat_sdk_and_keeps_transport_requirement(tmp_path):
    source = ENTERPRISE.parents[3] / "swarm-kb-plugin/plugin/kb-manager/extension.yaml"
    plugins = tmp_path / "plugins"
    manifest = plugins / "kb-manager/extension.yaml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    prepare_lite.apply_series(plugins, (ENTERPRISE / "patches/lite-plugins").glob("*.patch"))
    lines = manifest.read_text(encoding="utf-8").splitlines()
    assert "requires_sdk: false" in lines
    assert "requires_transport: true" in lines


LOCAL = "http://127.0.0.1:29000/"


def initialize(data, hosts, binding=None):
    with sqlite3.connect(data / "manager.db") as conn:
        conn.execute("CREATE TABLE instance_info (cluster_id TEXT, cluster_name TEXT, gateway_host TEXT)")
        conn.executemany(
            "INSERT INTO instance_info VALUES (?, 'lite', ?)", [(str(i), host) for i, host in enumerate(hosts)],
        )
    with sqlite3.connect(data / "gateway.db") as conn:
        conn.execute("CREATE TABLE cluster_identity (cluster_id TEXT, cluster_name TEXT, namespace TEXT, "
                     "revision INTEGER, data TEXT, created_at TEXT, updated_at TEXT)")
        if binding:
            conn.execute("INSERT INTO cluster_identity (cluster_id, revision) VALUES (?, 7)", (binding,))


def read_binding(data):
    with sqlite3.connect(data / "gateway.db") as conn:
        return conn.execute("SELECT cluster_id, revision FROM cluster_identity").fetchall()


@pytest.mark.parametrize("hosts", [[], [None], [LOCAL, LOCAL], ["http://127.0.0.1:19000"]])
def test_manager_must_have_one_matching_local_instance(tmp_path, hosts):
    initialize(tmp_path, hosts)
    with pytest.raises(ValueError, match="one local Lite cluster"):
        bind_lite.bind(tmp_path)
    assert read_binding(tmp_path) == []


def test_bind_once_and_keep_the_current_revision(tmp_path):
    initialize(tmp_path, [LOCAL])
    bind_lite.bind(tmp_path)
    assert read_binding(tmp_path) == [("0", 1)]
    with sqlite3.connect(tmp_path / "gateway.db") as conn:
        conn.execute("UPDATE cluster_identity SET revision = 4")
    bind_lite.bind(tmp_path)
    assert read_binding(tmp_path) == [("0", 4)]


def test_different_gateway_binding_is_never_overwritten(tmp_path):
    initialize(tmp_path, [LOCAL], binding="other")
    with pytest.raises(ValueError, match="current Gateway binding"):
        bind_lite.bind(tmp_path)
    assert read_binding(tmp_path) == [("other", 7)]
