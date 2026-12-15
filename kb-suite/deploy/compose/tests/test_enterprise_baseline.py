"""Release input checks using synthetic archives and manifests."""
import importlib.util
from io import BytesIO
from pathlib import Path
import tarfile

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "swarm/enterprise/pinned_sources.py"
spec = importlib.util.spec_from_file_location("enterprise_sources", SCRIPT)
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)


def write_archive(root, *names, revision=None, entry_type=tarfile.REGTYPE):
    headers = {"comment": revision or sources.baseline("agent-memory")}
    with tarfile.TarFile(root / "agent-memory.tar", mode="w", pax_headers=headers) as archive:
        for name in names:
            item = tarfile.TarInfo(name)
            item.type = entry_type
            item.size = 3 if item.isfile() else 0
            archive.addfile(item, BytesIO(b"abc"))


def test_wrong_archive_fails_before_writing_files(tmp_path):
    write_archive(tmp_path, "unexpected.py", revision="0" * 40)
    output = tmp_path / "sources"
    with pytest.raises(ValueError, match="agent-memory baseline mismatch"):
        sources.extract_source(tmp_path, "agent-memory", output)
    assert not output.exists()


def test_pinned_git_archive_extracts_nested_source(tmp_path):
    write_archive(tmp_path, "src/module.py")
    sources.extract_source(tmp_path, "agent-memory", tmp_path / "sources")
    assert (tmp_path / "sources/src/module.py").read_bytes() == b"abc"


@pytest.mark.parametrize("limit", ["MAX_ARCHIVE_BYTES", "MAX_FILE_BYTES", "MAX_ENTRIES"])
def test_archive_limits_checked_before_writing(tmp_path, monkeypatch, limit):
    write_archive(tmp_path, "first.py", "second.py")
    monkeypatch.setattr(sources, limit, 1)
    with pytest.raises(ValueError, match="archive"):
        sources.extract_source(tmp_path, "agent-memory", tmp_path / "sources")
    assert not (tmp_path / "sources").exists()


@pytest.mark.parametrize("name, kind", [
    ("../outside", tarfile.REGTYPE), ("/absolute", tarfile.REGTYPE),
    (r"folder\file", tarfile.REGTYPE), ("link", tarfile.SYMTYPE),
])
def test_only_ordinary_source_entries_allowed(tmp_path, name, kind):
    write_archive(tmp_path, name, entry_type=kind)
    with pytest.raises(ValueError, match="archive"):
        sources.extract_source(tmp_path, "agent-memory", tmp_path / "sources")
    assert not (tmp_path / "sources").exists()


def test_mixed_dependency_version_is_rejected(tmp_path):
    manifest = tmp_path / "pyproject.toml"
    names = ("agent-core", "agent-gateway", *sources.DEPENDENCIES)
    dependencies = [f'"{name} @ git+https://example.org/{name}.git@{sources.swarm_revision(name)}"' for name in names]
    content = "[project]\ndependencies = [" + ",".join(dependencies) + "]\n"
    manifest.write_text(content, encoding="utf-8")
    sources.validate_dependencies(tmp_path)
    changed = content.replace(sources.baseline("agent-core"), "f" * 40)
    manifest.write_text(changed, encoding="utf-8")
    with pytest.raises(ValueError, match="agent-core baseline"):
        sources.validate_dependencies(tmp_path)
    manifest.write_text(content.replace(sources.swarm_revision("agent-gateway"), "f" * 40), encoding="utf-8")
    with pytest.raises(ValueError, match="agent-gateway baseline"):
        sources.validate_dependencies(tmp_path)


@pytest.mark.parametrize("name", ["agent-protocol", "agent-runtime"])
def test_gateway_must_share_runtime_and_protocol(tmp_path, name):
    manifest = tmp_path / "pyproject.toml"
    content = "\n".join(f"/{repo}.git@{sources.baseline(repo)}" for repo in ("agent-protocol", "agent-runtime"))
    manifest.write_text(content, encoding="utf-8")
    sources.validate_gateway(tmp_path)
    manifest.write_text(content.replace(sources.baseline(name), "f" * 40), encoding="utf-8")
    with pytest.raises(ValueError, match=name):
        sources.validate_gateway(tmp_path)


def test_invalid_baseline_cannot_select_a_branch(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "PATCHES", tmp_path)
    (tmp_path / "swarm").mkdir()
    (tmp_path / "swarm/BASE").write_text("develop\n", encoding="ascii")
    with pytest.raises(ValueError, match="full commit SHA"):
        sources.baseline("jiuwenswarm")
