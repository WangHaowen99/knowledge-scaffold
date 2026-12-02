"""Small, opt-in integration points for dependency protection."""

from __future__ import annotations

from pathlib import Path

from ..workspace.errors import WorkspaceError

LOCK_REL = ".onto/deps.lock"


def turn_needs_check(manager, project_id: str, cwd: Path) -> bool:
    """Keep ordinary assistant turns on their existing scheduling path."""
    return ((Path(cwd) / LOCK_REL).exists()
            or (Path(cwd) / ".onto/run/upstream-materials").exists()
            or (Path(manager.data_dir) / "dependencies/updates" / (project_id + ".json")).exists())


def prepare_agent_turn(manager, project_id: str, cwd: Path) -> None:
    from . import agent_materials, protection

    with manager._project_lock(project_id):
        require_unpaused(manager, project_id)
        root = manager.project_root(project_id)
        agent_materials.prepare(manager, project_id, cwd)
        if not (root / LOCK_REL).exists():
            return
        bases = protection.contexts(manager, project_id, root)
        protection.write_cache(manager, Path(cwd), bases)


def require_plugin_execution(manager, entry) -> None:
    from ...governance import ops_state

    if (entry.version in manager.packs.repository.disabled(entry.name)
            or ops_state.breaker_state(entry.name, entry.version) == "open"):
        manifest = manager.packs.repository.manifest(entry.name, entry.version)
        label = getattr(manifest, "label", "") or entry.name
        raise WorkspaceError(f"{label}当前不可用，底座保护仍由平台执行；可从项目设置取消本次更新", 409, "pack_unavailable")


def before_commit(tx, *, record=True) -> None:
    if not (tx.root / LOCK_REL).exists():
        return
    from . import protection

    if ".onto/packs.lock" in tx.paths:
        import json
        from ..packs.lockfile import PackLock, read

        existed, payload = tx._snapshots.get(".onto/packs.lock", (False, b""))
        if existed:
            check_pack_switch(tx.manager, tx.project_id, PackLock.from_dict(json.loads(payload)), read(tx.root))
    bases = protection.contexts(tx.manager, tx.project_id, tx.root)
    full = any(rel == LOCK_REL or rel.startswith(".onto/base/") for rel in tx.paths)
    relevant = full or any(rel == "ontology" or rel.startswith("ontology/") for rel in tx.paths)
    if not relevant:
        return
    problems = protection.findings(tx.manager, tx.project_id, tx.root,
                                   paths=None if full else tx.paths, bases=bases)
    if problems:
        raise WorkspaceError("修改违反底座保护", 409, "base_protected",
                             {"problems": problems[:50], "total": len(problems)})
    if record and not getattr(tx, "dependency_update", None) and not getattr(tx, "restoring_dependency_member", False):
        protection.record_overrides(tx, bases)


def require_unpaused(manager, project_id: str, *, completing: str | None = None) -> None:
    from .storage import state_path
    from .updates import UpdateStore

    if not state_path(manager, f"updates/{project_id}.json").exists():
        return
    batch = UpdateStore(manager).current(project_id)
    if batch:
        if completing == batch["update_id"] and batch["status"] == "committing":
            return
        raise WorkspaceError("当前项目正在更新公共版本，请先完成或取消本次更新", 423, "write_paused",
                             {"update_id": batch["update_id"]})


def protect_merge(manager, project_id: str, root: Path, treeish: str, paths: list[str]) -> list[dict]:
    if not (root / LOCK_REL).exists():
        return []
    from ...kernel.changesets.worktree import read_blob
    from . import protection

    return protection.findings(manager, project_id, root, paths=paths,
                               candidate=lambda rel: read_blob(root, treeish, rel))


def check_pack_switch(manager, project_id: str, before, after) -> None:
    root = manager.project_root(project_id)
    if not (root / LOCK_REL).exists():
        return
    from . import load_lock
    from ..packs.project_settings import protection_compatibility

    old_core, new_core = before.get("core"), after.get("core")
    if old_core and new_core and old_core.key() != new_core.key():
        require_unpaused(manager, project_id)
    for reference in load_lock(root)["deps"].values():
        name = reference["pack"]
        old = before.get(name)
        new = after.get(name)
        if old is None or new is None or not new.enabled:
            raise WorkspaceError("项目存在本体继承关系，不能停用或移除所用插件", 409, "dependency_pinned")
        if old.key() == new.key():
            continue
        require_unpaused(manager, project_id)
        previous = manager.packs.repository.manifest(name, old.version)
        following = manager.packs.repository.manifest(name, new.version)
        problems = protection_compatibility(previous, following)
        if problems:
            raise WorkspaceError("保护规则不兼容，保持当前插件版本", 409, "dependency_pinned",
                                 {"problems": problems})


def tree_findings(manager, project_id: str, root: Path, treeish: str) -> list[dict]:
    """Read dependency snapshots from the selected Git tree, never current files."""
    from ..workspace.gitops import _git, _run_git
    from ...kernel.changesets.worktree import read_blob

    exists = _run_git(root, ("cat-file", "-e", f"{treeish}:{LOCK_REL}"))
    if exists.returncode:
        return []
    import tempfile
    from . import protection

    # Protection declarations and current project settings are read from the
    # owning project; versioned dependency files come from the selected tree.
    with tempfile.TemporaryDirectory(prefix="onto-base-check-") as scratch:
        snapshot = Path(scratch)
        records = _git(root, "ls-tree", "-r", "-z", treeish, "--", ".onto").split("\0")
        for record in records:
            if not record:
                continue
            info, rel = record.split("\t", 1)
            if not (rel == LOCK_REL or rel.startswith(".onto/base/") or rel == ".onto/packs.lock"):
                continue
            if info.split()[0] not in ("100644", "100755"):
                raise WorkspaceError("底座快照不允许符号链接或特殊文件", 409, "base_protected")
            target = snapshot / rel
            if not target.resolve().is_relative_to(snapshot.resolve()):
                raise WorkspaceError("底座快照路径不安全", 409, "base_protected")
            blob = read_blob(root, treeish, rel)
            if blob is None:
                raise WorkspaceError("底座快照不可读取", 409, "base_protected")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
        bases = protection.contexts(manager, project_id, snapshot)
        def candidate(rel):
            entry = _git(root, "--literal-pathspecs", "ls-tree", treeish, "--", rel).strip()
            if entry and entry.split()[0] not in ("100644", "100755"):
                return None
            return read_blob(root, treeish, rel)
        return protection.findings(manager, project_id, root, candidate=candidate, bases=bases)


def publish_gate(manager, project_id: str, root: Path, treeish: str) -> dict | None:
    try:
        problems = tree_findings(manager, project_id, root, treeish)
    except WorkspaceError as exc:
        problems = [{"code": exc.code, "message": str(exc)}]
    if not problems:
        return None
    return {"id": "dependency_base", "title": "底座保护", "source": {"kind": "platform", "label": "平台"},
            "status": "fail", "summary": "继承内容未通过底座保护检查", "blocking": True, "degradable": False,
            "findings": [{"level": "error", **problem} for problem in problems[:50]], "action": None}
