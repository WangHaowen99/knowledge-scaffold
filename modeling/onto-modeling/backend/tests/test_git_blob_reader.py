"""Synthetic Git fixtures for version and artifact batch reads."""

import pytest

from app.kernel.artifacts.service import _cat_files
from tests import proc


@pytest.mark.parametrize("name", ["alpha beta.txt", "alpha beta gamma.txt", "合成 文件.txt"])
def test_missing_spaced_path_does_not_break_following_blob(tmp_path, name):
    proc.git(tmp_path, "init", "-q")
    proc.git(tmp_path, "config", "user.name", "operator_a")
    proc.git(tmp_path, "config", "user.email", "user@example.com")
    content = b"synthetic blob\x00\nwith a second line\n"
    (tmp_path / "stable.txt").write_bytes(content)
    proc.git(tmp_path, "add", "--", "stable.txt")
    proc.git(tmp_path, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "synthetic fixture")

    assert _cat_files(tmp_path, "HEAD", [name, "stable.txt"]) == {"stable.txt": content}
    assert _cat_files(tmp_path, "HEAD", ["stable.txt", name]) == {"stable.txt": content}

    spaced_content = "synthetic content\n合成内容\n".encode("utf-8")
    (tmp_path / name).write_bytes(spaced_content)
    proc.git(tmp_path, "add", "--", name)
    proc.git(tmp_path, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "synthetic add")
    assert _cat_files(tmp_path, "HEAD", [name, "stable.txt"]) == {
        name: spaced_content, "stable.txt": content}
    assert _cat_files(tmp_path, "HEAD~1", [name, "stable.txt"]) == {"stable.txt": content}
