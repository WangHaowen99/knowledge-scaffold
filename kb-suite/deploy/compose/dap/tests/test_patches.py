"""Synthetic source trees verify patch order and refusal of incompatible sources."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

MODULE = Path(__file__).parents[1] / "apply_patches.py"
spec = importlib.util.spec_from_file_location("dap_patches", MODULE)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def patch(old: str, new: str) -> str:
    return (
        "diff --git a/synthetic.txt b/synthetic.txt\n"
        "--- a/synthetic.txt\n+++ b/synthetic.txt\n@@ -1 +1 @@\n"
        f"-{old}\n+{new}\n"
    )


def fixture(tmp_path):
    source, patches = tmp_path / "source", tmp_path / "patches"
    source.mkdir()
    patches.mkdir()
    (patches / "BASE").write_text("synthetic-baseline\n")
    (source / "synthetic.txt").write_text("first\n")
    return source, patches


def test_patches_apply_in_order(tmp_path):
    source, patches = fixture(tmp_path)
    (patches / "0002-next.patch").write_text(patch("second", "third"))
    (patches / "0001-first.patch").write_text(patch("first", "second"))
    module.apply_patches(source, patches)
    assert (source / "synthetic.txt").read_text() == "third\n"


def test_incompatible_source_is_refused_with_baseline(tmp_path):
    source, patches = fixture(tmp_path)
    (patches / "0001-first.patch").write_text(patch("missing", "changed"))
    with pytest.raises(RuntimeError, match="synthetic-baseline"):
        module.apply_patches(source, patches)
    assert (source / "synthetic.txt").read_text() == "first\n"


def test_patch_paths_with_spaces_and_shell_characters_remain_literal(tmp_path):
    directory = tmp_path / "synthetic & literal"
    directory.mkdir()
    source, patches = fixture(directory)
    (patches / "--index.patch").write_text(patch("first", "second"))
    module.apply_patches(source, patches)
    assert (source / "synthetic.txt").read_text() == "second\n"


def test_missing_git_is_reported_before_applying_patches(tmp_path, monkeypatch):
    source, patches = fixture(tmp_path)

    def missing_git(_command):
        return None

    monkeypatch.setattr(module.shutil, "which", missing_git)
    with pytest.raises(RuntimeError, match="Git executable not found"):
        module.apply_patches(source, patches)
    assert (source / "synthetic.txt").read_text() == "first\n"


def test_build_applies_patches_before_building_platform():
    script = (Path(__file__).parents[2] / "kbsuite.sh").read_text(encoding="utf-8")
    build = script.split("build_dap() {", 1)[1].split("\nup_dap()", 1)[0]
    assert build.index("dap/apply_patches.py") < build.index("docker build")
