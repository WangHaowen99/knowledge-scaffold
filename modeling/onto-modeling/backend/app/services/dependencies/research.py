"""Recognize published upstream analysis when a scene has no local materials."""

import subprocess
from pathlib import PurePosixPath

from ..workspace.errors import WorkspaceError
from ..workspace.layout import RESOURCE_DIRECTIVES
from .materials import MAX_ENTRY_BYTES, _blob, _git
from .materialize import verified_source
from .references import load_lock


def inherited_analysis(manager, project_id, root):
    if not (root / ".onto/deps.lock").exists():
        return False
    # New or changed local inputs still need their own analysis. Public originals
    # remain in the source project and are never copied into the scene.
    resources = root / "resource"
    if resources.is_symlink() or any(
        path.is_symlink() or path.is_file() and path.relative_to(root).as_posix() != RESOURCE_DIRECTIVES
        for path in resources.rglob("*")
    ):
        return False
    try:
        refs = load_lock(root)["deps"].values()
        owner = manager.get_project(project_id).get("owner")
        for reference in refs:
            source, commit = verified_source(manager, reference, actor=owner)
            paths = _git(source, "ls-tree", "-r", "--name-only", "-z", commit, "--", "research")
            for raw in paths.split(b"\0"):
                if not raw:
                    continue
                path = raw.decode("utf-8")
                rel = PurePosixPath(path)
                if (rel.suffix == ".md" and rel.name.lower() != "index.md"
                        and not any(part.startswith(".") for part in rel.parts)
                        and _blob(source, commit, path, limit=MAX_ENTRY_BYTES, content=False)):
                    return True
    except (WorkspaceError, OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        return False
    return False
