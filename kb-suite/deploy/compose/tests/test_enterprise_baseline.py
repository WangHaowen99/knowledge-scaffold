"""Release input checks using synthetic archives and manifests."""
import importlib.util
from pathlib import Path
import tarfile

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "swarm/enterprise/pinned_sources.py"
spec = importlib.util.spec_from_file_location("enterprise_sources", SCRIPT)
sources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sources)


def test_wrong_archive_fails_before_writing_files(tmp_path):
    with tarfile.open(tmp_path / "agent-memory.tar", "w", pax_headers={"comment": "0" * 40}) as archive:
        archive.addfile(tarfile.TarInfo("unexpected.py"))
    output = tmp_path / "sources"
    with pytest.raises(ValueError, match="agent-memory baseline mismatch"):
        sources.extract_source(tmp_path, "agent-memory", output)
    assert not output.exists()


def test_mixed_dependency_version_is_rejected(tmp_path):
    manifest = tmp_path / "pyproject.toml"
    names = ("agent-core", "agent-gateway", *sources.DEPENDENCIES)
    dependencies = [f'"{name} @ git+https://example.org/{name}.git@{sources.baseline(name)}"' for name in names]
    content = "[project]\ndependencies = [" + ",".join(dependencies) + "]\n"
    manifest.write_text(content, encoding="utf-8")
    sources.validate_dependencies(tmp_path)
    changed = content.replace(sources.baseline("agent-core"), "f" * 40)
    manifest.write_text(changed, encoding="utf-8")
    with pytest.raises(ValueError, match="agent-core baseline"):
        sources.validate_dependencies(tmp_path)


def test_invalid_baseline_cannot_select_a_branch(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "PATCHES", tmp_path)
    (tmp_path / "swarm").mkdir()
    (tmp_path / "swarm/BASE").write_text("develop\n", encoding="ascii")
    with pytest.raises(ValueError, match="full commit SHA"):
        sources.baseline("jiuwenswarm")
