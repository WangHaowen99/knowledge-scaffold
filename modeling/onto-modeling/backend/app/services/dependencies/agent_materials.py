"""Prepare bounded, per-turn upstream source snapshots outside versioned content."""

import hashlib
import json
import shutil
from pathlib import Path

from ...governance import agent_identity
from ..workspace.errors import WorkspaceError
from . import materials
from .references import base_files, load_lock, protected_path

CACHE = ".onto/run/upstream-materials"
MAX_TOTAL_BYTES = 128 * 1024 * 1024


def prepare(manager, project_id, cwd):
    root = manager.project_root(project_id)
    cache = protected_path(Path(cwd), CACHE)
    # protected_path rejects links and resolves every ancestor before removal.
    if cache.exists():
        shutil.rmtree(cache)
    cache.mkdir(parents=True)
    actor = manager.get_project(project_id).get("owner")
    rows, used, seen, snapshots = [], 0, set(), {}
    truncated = False
    for dependency in load_lock(root)["deps"]:
        for rel in base_files(root, dependency):
            if len(rows) >= materials.MAX_ITEMS:
                truncated = True
                break
            if not rel.endswith(".md"):
                continue
            entry = "ontology/" + rel
            try:
                candidates = materials.list_materials(manager, project_id, entry, actor=actor)["items"]
            except (WorkspaceError, OSError, ValueError):
                continue
            for item in candidates:
                identity = (entry, item["dependency"], item["path"])
                if identity in seen:
                    continue
                seen.add(identity)
                if len(rows) >= materials.MAX_ITEMS:
                    break
                row = {**item, "entry": entry}
                key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
                row["id"] = key
                if item["available"]:
                    try:
                        # Authorization remains per entry. Only bytes from the same
                        # verified source commit/path share a snapshot in this turn.
                        source_key = json.dumps([item["source"], item["path"]], sort_keys=True)
                        if source_key in snapshots:
                            row["snapshot"] = snapshots[source_key]
                            rows.append(row)
                            continue
                        with materials.material_snapshot(manager, project_id, entry, item["path"],
                                dependency=item["dependency"], actor=actor) as snapshot:
                            files = list(snapshot["root"].rglob("*"))
                            size = sum(file.stat().st_size for file in files if file.is_file())
                            if used + size > MAX_TOTAL_BYTES:
                                raise WorkspaceError("本轮上游资料总量超过 128 MiB，请在页面按需查看", 409)
                            snapshot_key = hashlib.sha256(source_key.encode()).hexdigest()
                            destination = cache / snapshot_key
                            shutil.copytree(snapshot["root"], destination)
                            agent_identity.share_read_only(destination)
                            used += size
                            row["snapshot"] = snapshot_key
                            snapshots[source_key] = snapshot_key
                    except (WorkspaceError, OSError, ValueError) as exc:
                        row.update(available=False, reason=str(exc))
                rows.append(row)
    (cache / "index.json").write_text(json.dumps({"format": 1, "items": rows, "truncated": truncated}, ensure_ascii=False), encoding="utf-8")
