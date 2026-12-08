"""Authorization-aware release selection. User credentials are never persisted."""

from __future__ import annotations

from ..workspace.errors import WorkspaceError
from . import DependencyCatalog, UpdateStore
from .references import validate_reference


def source(manager, project_id: str, actor: str) -> dict:
    from .. import hub_packages

    meta = manager.get_project(project_id)
    if meta.get("owner") != actor:
        raise WorkspaceError("公共来源不可访问", 404, "not_found")
    linked = hub_packages.association(project_id)
    if not linked:
        raise WorkspaceError("来源项目尚未发布知识包", 409, "source_unavailable")
    return linked


def reference(manager, source_id: str, release_id: str, *, actor: str, token: str, pack: str | None = None) -> dict:
    from .. import hub_packages

    linked = source(manager, source_id, actor)
    row = hub_packages.call("GET", hub_packages.reference_path(linked["ontology_id"], release_id), token)
    value = {"ontology_id": linked["ontology_id"], "release_id": release_id, "version": row["version"],
             "digest": row["package_digest"], "source_project_id": source_id}
    if pack:
        value["pack"] = pack
    return validate_reference(value)


def versions(manager, source_id: str, *, actor: str, token: str, offset=0, limit=100) -> dict:
    from .. import hub_packages

    invalid_offset = type(offset) is not int or offset < 0
    if invalid_offset or type(limit) is not int or not 1 <= limit <= 100:
        raise WorkspaceError("版本分页参数无效", 400, "invalid_argument")
    linked = source(manager, source_id, actor)
    response = hub_packages.call("GET", hub_packages.reference_path(linked["ontology_id"])
                                + f"?offset={offset}&limit={limit}", token)
    catalog = DependencyCatalog(manager)
    rows = response.get("items", [])
    states = (catalog.release_states(linked["ontology_id"], [row["release_id"] for row in rows])
              if rows else {})
    items = []
    for row in rows:
        state = states[row["release_id"]]
        items.append({**row, "recommendation": state["status"], "reason": state.get("reason", ""),
                      "selectable": state["status"] == "notified"})
    return {**response, "items": items}


def transition(manager, source_id: str, release_id: str, *, actor: str, token: str,
               action: str, request_id: str, reason="") -> dict:
    ref = reference(manager, source_id, release_id, actor=actor, token=token)
    catalog = DependencyCatalog(manager)
    # Rebuild visible owned-project edges from committed locks before delivery.
    from ...kernel.changesets.worktree import read_blob
    from ..workspace.gitops import _git
    import json

    targets = []
    for meta in manager._project_metas():
        if meta.get("owner") != actor:
            continue
        pid, root = meta["id"], manager.project_root(meta["id"])
        payload = read_blob(root, "HEAD", ".onto/deps.lock")
        if payload:
            catalog.sync_project(pid, json.loads(payload), _git(root, "rev-parse", "HEAD").strip())
        lock = json.loads(payload)["deps"] if payload else {}
        for dependency in lock.values():
            if dependency["ontology_id"] != ref["ontology_id"]:
                continue
            if action == "notify" or dependency["release_id"] == release_id:
                targets.append(pid)
            elif action == "stop":
                batch = UpdateStore(manager).current(pid)
                if batch and batch["target"]["release_id"] == release_id:
                    targets.append(pid)
    return catalog.transition(source_id, ref, action=action, request_id=request_id,
                              actor=actor, reason=reason, targets=targets)
