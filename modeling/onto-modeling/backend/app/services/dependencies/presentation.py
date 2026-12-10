"""Bounded read models for the reuse pages; content stays in Studio and resources."""

from pathlib import Path

from .. import mainline
from ..workspace.errors import WorkspaceError
from . import load_lock
from .lifecycle import dependency_status


def summary(manager, pid):
    root = manager.project_root(pid)
    meta = manager.get_project(pid)
    status = dependency_status(manager, pid)
    counts = {kind: 0 for kind in ("object", "operation", "rule", "metric", "scripts")}
    for kind in counts:
        counts[kind] = sum(1 for path in (root / "ontology" / kind).rglob("*")
                           if path.is_file() and not path.is_symlink() and path.name != "index.md")
    from ..research_view import material_paths

    materials = material_paths(root)
    sources = {}
    for name, reference in load_lock(root)["deps"].items():
        try:
            source_id = reference.get("source_project_id")
            if not source_id:
                raise WorkspaceError("公共来源不可用", 404, "not_found")
            source = manager.get_project(source_id)
            if source.get("owner") != meta.get("owner"):
                raise WorkspaceError("来源不可访问", 404, "not_found")
            sources[name] = {"id": source["id"], "name": source["name"]}
        except WorkspaceError:
            sources[name] = {"id": reference.get("source_project_id"), "name": "公共来源不可用"}
    versions = manager.versions(pid, limit=5)
    return {**status, "project": {"id": pid, "name": meta["name"], "goal": meta.get("goal", ""),
                **mainline.state(root), "published_version": (meta.get("last_package_publish") or {}).get("version")},
            "sources": sources, "counts": counts, "materials": [Path(path).name for path in materials[:5]],
            "material_count": len(materials),
            "activity": [{"message": row.get("message", ""), "at": row.get("time", row.get("at")),
                          "version": mainline.label(row["n"])} for row in versions]}
