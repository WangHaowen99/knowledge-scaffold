"""Platform-owned dependency operations using the existing workspace transaction."""

from __future__ import annotations

import json
from pathlib import Path

from ..packs import contracts, project_settings
from ..workspace.errors import WorkspaceError
from . import load_lock
from .integration import require_unpaused
from .protection import OVERRIDES_REL, contexts, read_overrides


def restore_member(manager, project_id: str, dependency: str, path: str, member: str, *,
                   actor: str, expected_head: str) -> dict:
    """Restore a whole entry, object body or explicit attribute/relation identity."""
    from ...kernel.writepath import ChangeTx, Origin

    root = manager.project_root(project_id)
    if not isinstance(expected_head, str) or not expected_head:
        raise WorkspaceError("恢复成员需要预期主线提交", 400, "invalid_argument")
    if not all(isinstance(value, str) and value for value in (dependency, path, member)):
        raise WorkspaceError("继承成员定位无效", 400, "invalid_argument")
    with manager._project_lock(project_id):
        require_unpaused(manager, project_id)
        base = next((item for item in contexts(manager, project_id, root) if item.name == dependency), None)
        if base is None or path not in base.files:
            raise WorkspaceError("继承成员不存在", 404, "not_found")
        original = base.files[path]
        current = (root / path).read_bytes()
        if member == "file":
            if path.startswith("ontology/object/"):
                raise WorkspaceError("对象请按属性、关系或正文恢复", 400, "invalid_argument")
            restored = original
        else:
            model = contracts.module_for(root, "onto_metamodel")
            key = model.decode_filename(Path(path).stem)
            before = model.parse_member_view(original.decode("utf-8"), object_key=key)
            after = model.parse_member_view(current.decode("utf-8"), object_key=key)
            if not before["valid"] or not after["valid"]:
                raise WorkspaceError("无法解析对象成员", 409, "base_protected")
            if member == "body":
                from .merge import replace_members

                restored = replace_members(original, after["members"], model, key)
            else:
                try:
                    kind, identity = json.loads(member)
                    identity = ("attribute", identity) if kind == "attributes" else ("relation", *identity)
                    source = before["members"][identity]
                except (ValueError, TypeError, KeyError) as exc:
                    raise WorkspaceError("成员定位无效", 400, "invalid_argument") from exc
                from .merge import replace_members

                members = {**after["members"], identity: source}
                restored = replace_members(current, members, model, key)
        with ChangeTx(manager, project_id, Origin("web", actor), expected_head=expected_head) as tx:
            tx.write(path, restored)
            state = read_overrides(root)
            record_key = json.dumps([dependency, path, member], ensure_ascii=False)
            state["overrides"].pop(record_key, None)
            tx.write(OVERRIDES_REL, json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
            # Explicit restore clears the record after the normal content guard.
            tx.restoring_dependency_member = True
            result = tx.commit("ontology: restore inherited member")
        return {"commit": result.commit, "path": path, "member": member}


def dependency_status(manager, project_id: str) -> dict:
    from . import UpdateStore

    root = manager.project_root(project_id)
    result = {**load_lock(root), "update": UpdateStore(manager).current(project_id)}
    try:
        bases = contexts(manager, project_id, root)
        result["protection"] = {item.name: item.level for item in bases}
    except WorkspaceError as exc:
        # The owner must still be able to reach platform cancellation when the
        # plugin declaration is unavailable. Writes continue to fail closed.
        result.update(protection={}, protection_error={"code": exc.code, "message": str(exc)})
    return result


def source_unavailable(manager, project_id, reference, token):
    from .. import hub_packages

    source = reference.get("source_project_id")
    try:
        source_meta = manager.get_project(source) if source else None
    except WorkspaceError as exc:
        if exc.status == 404:
            return "source_project_deleted"
        raise
    if source_meta is None:
        return "source_project_deleted"
    if source_meta.get("owner") != manager.get_project(project_id).get("owner"):
        return "source_access_unavailable"
    try:
        hub_packages.call("GET", hub_packages.reference_path(reference["ontology_id"], reference["release_id"]), token)
    except WorkspaceError as exc:
        if exc.status in (403, 404, 410):
            return "source_package_unavailable"
        raise
    return None


def detach(manager, project_id, dependency, *, token, actor, request_id):
    from ...kernel.writepath import ChangeTx, Origin
    from . import DependencyCatalog
    from .references import identifier
    from .storage import read_state, state_path, write_state
    from ..workspace.gitops import _git

    identifier(request_id, "request_id")
    boundary_path = state_path(manager, f"detached/{project_id}.json")
    with manager._project_lock(project_id):
        saved = read_state(boundary_path, {"format": 1})
        if saved.get("request_id") == request_id:
            return saved
        require_unpaused(manager, project_id)
        root = manager.project_root(project_id)
        lock = load_lock(root)
        reference = lock["deps"].get(dependency)
        if not reference:
            marker = root / f".onto/detached/{dependency}.json"
            if marker.is_file():
                audit = json.loads(marker.read_text(encoding="utf-8"))
                if audit.get("request_id") == request_id:
                    saved = {"format": 1, **audit,
                             "commit": _git(root, "log", "-1", "--format=%H", "--", marker.relative_to(root).as_posix()).strip()}
                    write_state(boundary_path, saved)
                    DependencyCatalog(manager).sync_project(project_id, lock, saved["commit"])
                    return saved
            raise WorkspaceError("依赖不存在", 404, "not_found")
        reason = source_unavailable(manager, project_id, reference, token)
        if reason is None:
            raise WorkspaceError("来源仍可用，不能转为独立项目", 409, "source_available")
        import time

        audit = {"request_id": request_id, "source": reference, "reason": reason, "actor": actor, "at": time.time()}
        with ChangeTx(manager, project_id, Origin("plugin", actor), rollback_on_crash=True) as tx:
            for path in (root / ".onto/base" / dependency).rglob("*"):
                if path.is_file():
                    tx.remove(path.relative_to(root).as_posix())
            lock["deps"].pop(dependency)
            from . import dump_lock

            tx.write(".onto/deps.lock", dump_lock(lock["deps"]))
            records = root / OVERRIDES_REL
            if records.exists():
                tx.write(f".onto/detached/{dependency}-members.json", records.read_bytes())
                tx.remove(OVERRIDES_REL)
            tx.write(f".onto/detached/{dependency}.json", json.dumps(audit, ensure_ascii=False) + "\n")
            result = tx.commit("ontology: detach unavailable source")
        saved = {"format": 1, **audit, "commit": result.commit}
        write_state(boundary_path, saved)
        DependencyCatalog(manager).sync_project(project_id, lock, result.commit)
        return saved


def check_rollback_boundary(manager, project_id, target):
    from .storage import read_state, state_path
    from ..workspace.gitops import _run_git

    path = state_path(manager, f"detached/{project_id}.json")
    root = manager.project_root(project_id)
    boundary = read_state(path, {"format": 1}).get("commit") if path.exists() else None
    if boundary is None and (root / ".onto/detached").is_dir():
        for marker in (root / ".onto/detached").glob("*.json"):
            if marker.name.endswith("-members.json"):
                continue
            candidate = _run_git(root, ("log", "-1", "--format=%H", "--", marker.relative_to(root).as_posix())).stdout.strip()
            if candidate:
                boundary = candidate
                break
    if boundary and _run_git(root, ("merge-base", "--is-ancestor", boundary, target)).returncode != 0:
        raise WorkspaceError("项目已转为独立项目，不能回退到转换之前", 409, "rollback_before_detach")


def clone_settings(manager, source, target):
    from ..packs import lockfile
    from . import DependencyCatalog
    from ..workspace.gitops import _git

    source_root, target_root = manager.project_root(source), manager.project_root(target)
    deps = load_lock(source_root)["deps"]
    if not deps:
        return
    lock = lockfile.read(source_root)
    for pack in {reference["pack"] for reference in deps.values()}:
        entry = lock.get(pack)
        manifest = manager.packs.repository.manifest(pack, entry.version)
        values = project_settings.get(manager, source, manifest)["values"]
        project_settings.update(manager, target, manifest, values, actor="system",
                                request_id="clone-settings", initializing=True)
    DependencyCatalog(manager).sync_project(target, load_lock(target_root), _git(target_root, "rev-parse", "HEAD").strip())
