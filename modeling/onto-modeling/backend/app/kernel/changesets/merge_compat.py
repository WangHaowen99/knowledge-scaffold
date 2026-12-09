"""Git 2.34 three-way merge using a disposable index and checkout."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile

from ...services.workspace.errors import WorkspaceError
from ...services.workspace.gitops import _git, _run_git


def merge_tree(root: Path, main: str, head: str) -> tuple[str, list[str]]:
    """Build a merge tree without changing either branch, checkout or index."""
    git_dir = _git(root, "rev-parse", "--absolute-git-dir").strip()
    bases = _git(root, "merge-base", "--all", main, head).splitlines()
    with tempfile.TemporaryDirectory(prefix="onto-merge-compat-") as scratch:
        checkout = Path(scratch) / "checkout"
        checkout.mkdir()
        env = {**os.environ, "GIT_DIR": git_dir, "GIT_WORK_TREE": str(checkout),
               "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        _git(checkout, "-c", "core.sparseCheckout=false", "read-tree", "--reset", "-u", main, env=env)
        result = _run_git(checkout, ("-c", "core.sparseCheckout=false", "merge-recursive", *bases,
                                     "--", main, head), env=env)
        if result.returncode not in (0, 1):
            raise WorkspaceError(f"合成变更集失败：{result.stderr.strip()}", 500)
        unmerged = _git(checkout, "ls-files", "--unmerged", "-z", env=env)
        conflicts: dict[str, dict[int, tuple[str, str]]] = {}
        for record in unmerged.split("\0"):
            if record:
                metadata, path = record.split("\t", 1)
                mode, blob, stage = metadata.split()
                conflicts.setdefault(path, {})[int(stage)] = (mode, blob)
        if result.returncode and not conflicts:
            raise WorkspaceError("合成变更集失败，未取得冲突路径", 500)
        # Conflicted paths must be explicitly resolved by the caller. Use an existing
        # stage only to produce the intermediate tree needed by that conflict check.
        for path, stages in conflicts.items():
            mode, blob = next(stages[stage] for stage in (2, 3, 1) if stage in stages)
            _git(checkout, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}", env=env)
        tree = _git(checkout, "write-tree", env=env).strip()
    return tree, sorted(conflicts)
