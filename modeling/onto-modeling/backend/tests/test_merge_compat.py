"""Synthetic Git merge regressions, including the Git 2.34 compatibility path."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.kernel.changesets import merge_compat, service
from app.services.workspace import WorkspaceError
from tests.proc import git


@pytest.fixture()
def branches(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "operator_a")
    git(tmp_path, "config", "user.email", "user@example.com")
    (tmp_path / "sample.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    git(tmp_path, "add", "sample.txt")
    git(tmp_path, "commit", "-qm", "test: synthetic base")
    base = git(tmp_path, "rev-parse", "HEAD").strip()

    def commit(filename, content):
        path = tmp_path / filename
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        git(tmp_path, "add", "-A")
        git(tmp_path, "commit", "-qm", "test: synthetic branch")
        return git(tmp_path, "rev-parse", "HEAD").strip()

    return tmp_path, base, commit


def test_legacy_merge_combines_changes_and_preserves_checkout_index_and_refs(branches):
    root, base, commit = branches
    main = commit("main.txt", "synthetic main\n")
    git(root, "checkout", "-q", "--detach", base)
    head = commit("branch.txt", "synthetic branch\n")
    git(root, "checkout", "-q", "--detach", main)
    (root / "sample.txt").write_text("staged synthetic edit\n", encoding="utf-8")
    git(root, "add", "sample.txt")
    index = (root / ".git/index").read_bytes()
    status = git(root, "status", "--porcelain")
    refs = git(root, "show-ref")

    tree, conflicts = merge_compat.merge_tree(root, main, head)

    assert conflicts == []
    assert git(root, "show", f"{tree}:main.txt") == "synthetic main\n"
    assert git(root, "show", f"{tree}:branch.txt") == "synthetic branch\n"
    assert (root / ".git/index").read_bytes() == index
    assert git(root, "status", "--porcelain") == status
    assert git(root, "show-ref") == refs
    assert git(root, "rev-parse", "HEAD").strip() == main
    assert not (root / "branch.txt").exists()


@pytest.mark.parametrize("main_content,head_content", [
    ("main\n", "branch\n"), (None, "branch\n"), ("main\n", None),
])
def test_legacy_merge_reports_content_and_modify_delete_conflicts(branches, main_content, head_content):
    root, base, commit = branches
    main = commit("sample.txt", main_content)
    git(root, "checkout", "-q", "--detach", base)
    head = commit("sample.txt", head_content)

    tree, conflicts = merge_compat.merge_tree(root, main, head)

    assert conflicts == ["sample.txt"]
    assert git(root, "cat-file", "-t", tree).strip() == "tree"
    assert git(root, "ls-files", "--unmerged") == ""


def test_legacy_merge_does_not_report_nonoverlapping_edits_as_conflicts(branches):
    root, base, commit = branches
    main = commit("sample.txt", "main\ntwo\nthree\n")
    git(root, "checkout", "-q", "--detach", base)
    head = commit("sample.txt", "one\ntwo\nbranch\n")

    tree, conflicts = merge_compat.merge_tree(root, main, head)

    assert not conflicts
    assert git(root, "show", f"{tree}:sample.txt") == "main\ntwo\nbranch\n"


def test_legacy_merge_applies_edit_to_renamed_file(branches):
    root, base, commit = branches
    git(root, "mv", "sample.txt", "renamed.txt")
    git(root, "commit", "-qm", "test: synthetic rename")
    main = git(root, "rev-parse", "HEAD").strip()
    git(root, "checkout", "-q", "--detach", base)
    head = commit("sample.txt", "one\ntwo\nbranch\n")

    tree, conflicts = merge_compat.merge_tree(root, main, head)

    assert not conflicts
    assert git(root, "show", f"{tree}:renamed.txt") == "one\ntwo\nbranch\n"
    assert git(root, "ls-tree", "--name-only", tree).strip() == "renamed.txt"


def test_legacy_merge_reports_binary_conflicts(branches):
    root, base, _commit = branches
    revisions = []
    for content in (b"\0synthetic main", b"\0synthetic branch"):
        git(root, "checkout", "-q", "--detach", base)
        (root / "sample.txt").write_bytes(content)
        git(root, "add", "sample.txt")
        git(root, "commit", "-qm", "test: synthetic binary")
        revisions.append(git(root, "rev-parse", "HEAD").strip())

    tree, conflicts = merge_compat.merge_tree(root, *revisions)

    assert conflicts == ["sample.txt"]
    assert git(root, "cat-file", "-t", tree).strip() == "tree"
    assert git(root, "ls-files", "--unmerged") == ""


def test_legacy_merge_preserves_linked_sparse_worktree(branches, tmp_path):
    root, base, commit = branches
    main = commit("main.txt", "synthetic main\n")
    git(root, "checkout", "-q", "--detach", base)
    head = commit("branch.txt", "synthetic branch\n")
    copy = tmp_path / "linked"
    git(root, "worktree", "add", "-q", "--detach", str(copy), head)
    git(copy, "sparse-checkout", "set", "--no-cone", "/sample.txt")
    index = git(copy, "rev-parse", "--git-path", "index").strip()
    index_before = Path(index).read_bytes()
    status_before = git(copy, "status", "--porcelain")
    sparse_before = git(copy, "sparse-checkout", "list")
    refs_before = git(root, "show-ref")

    tree, conflicts = merge_compat.merge_tree(copy, main, head)

    assert not conflicts
    assert git(copy, "show", f"{tree}:main.txt") == "synthetic main\n"
    assert git(copy, "show", f"{tree}:branch.txt") == "synthetic branch\n"
    assert Path(index).read_bytes() == index_before
    assert git(copy, "status", "--porcelain") == status_before
    assert git(copy, "sparse-checkout", "list") == sparse_before
    assert git(root, "show-ref") == refs_before
    assert git(copy, "rev-parse", "HEAD").strip() == head
    assert not (copy / "main.txt").exists()
    assert not (copy / "branch.txt").exists()


def test_merge_tree_uses_legacy_path_only_when_option_is_unsupported(branches, monkeypatch):
    root, base, commit = branches
    head = commit("branch.txt", "synthetic branch\n")
    real_run = service._run_git

    def old_git(cwd, args, *extra, **kwargs):
        if "merge-tree" in args:
            return SimpleNamespace(returncode=129, stdout="", stderr="synthetic unsupported option")
        return real_run(cwd, args, *extra, **kwargs)

    monkeypatch.setattr(service, "_run_git", old_git)
    tree, conflicts = service._merge_tree(root, base, head)
    assert not conflicts
    assert git(root, "show", f"{tree}:branch.txt") == "synthetic branch\n"


def test_merge_tree_does_not_mask_other_git_failures(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "_run_git", lambda *_: SimpleNamespace(
        returncode=128, stdout="", stderr="synthetic invalid revision"))
    monkeypatch.setattr(merge_compat, "merge_tree", lambda *_: pytest.fail("must not retry invalid revisions"))
    with pytest.raises(WorkspaceError, match="synthetic invalid revision"):
        service._merge_tree(tmp_path, "invalid", "invalid")
