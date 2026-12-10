"""Release recommendations, project notices and derived dependency edges.

The caller verifies ownership and Hub authorization. No credentials, package bytes or
authorization decisions are retained here. Edges are rebuilt from committed locks.
"""

from __future__ import annotations

import copy
import time
import uuid

from ..workspace.errors import WorkspaceError
from ..packs.manifest import is_version, version_key
from .references import identifier, validate_lock, validate_reference
from .storage import read_state, state_path, write_state

_CATALOG_LOCK = "dependency-catalog"


def _newer_reference(candidate, adopted):
    if candidate["release_id"] == adopted["release_id"]:
        return False
    if is_version(candidate["version"]) and is_version(adopted["version"]):
        return version_key(candidate["version"]) > version_key(adopted["version"])
    return True


class DependencyCatalog:
    def __init__(self, manager):
        self.manager = manager

    def _path(self):
        return state_path(self.manager, "catalog.json")

    def _read(self):
        state = read_state(self._path(), {"format": 1, "releases": {}, "edges": {}, "notices": {}, "requests": {}})
        if any(not isinstance(state.get(key), dict) for key in ("releases", "edges", "notices", "requests")):
            raise WorkspaceError("依赖登记记录不完整", 503, "dependency_state_invalid")
        return state

    @staticmethod
    def _key(reference):
        return reference["ontology_id"] + "/" + reference["release_id"]

    def release_state(self, ontology_id, release_id):
        key = identifier(ontology_id) + "/" + identifier(release_id)
        with self.manager._project_lock(_CATALOG_LOCK):
            return copy.deepcopy(self._read()["releases"].get(key, {"status": "unnotified"}))

    def release_states(self, ontology_id, release_ids):
        """Read multiple release states from one catalog snapshot."""
        ontology_id = identifier(ontology_id)
        release_ids = [identifier(release_id) for release_id in release_ids]
        with self.manager._project_lock(_CATALOG_LOCK):
            releases = self._read()["releases"]
            return {
                release_id: copy.deepcopy(releases.get(f"{ontology_id}/{release_id}", {"status": "unnotified"}))
                for release_id in release_ids
            }

    def is_selectable(self, reference):
        reference = validate_reference(reference)
        current = self.release_state(reference["ontology_id"], reference["release_id"])
        return current.get("status") == "notified" and current.get("reference", {}).get("digest") == reference["digest"]

    def transition(self, source_project_id, reference, *, action, request_id, actor="", reason="", targets=()):
        """Persist status and eligible direct-project notices in one atomic file.

        targets are project IDs already filtered by caller access checks. For stop,
        include projects currently updating to this release as well as current users.
        Empty targets still changes version state (allowing a first downstream project).
        """
        source_project_id = identifier(source_project_id, "source_project_id")
        reference = validate_reference(reference)
        request_id = identifier(request_id, "request_id")
        if action not in ("notify", "stop"):
            raise WorkspaceError("版本状态操作无效", 422, "invalid_dependency")
        invalid_reason = not isinstance(reason, str) or len(reason) > 2000
        if invalid_reason or (action == 'stop' and not reason.strip()):
            raise WorkspaceError("停止推荐需要填写原因（不超过 2000 字符）", 422, "invalid_dependency")
        targets = sorted(set(identifier(target, "project_id") for target in targets))
        request_key = source_project_id + "/" + request_id
        identity = {"source_project_id": source_project_id, "reference": reference, "action": action, "reason": reason}
        key = self._key(reference)
        with self.manager._project_lock(_CATALOG_LOCK):
            state = self._read()
            previous = state["requests"].get(request_key)
            if previous:
                if previous["identity"] != identity:
                    raise WorkspaceError("同一请求标识不能用于不同操作", 409, "request_conflict")
                return copy.deepcopy(previous["result"])
            release = state["releases"].get(key)
            if release and (release["reference"] != reference or release["source_project_id"] != source_project_id):
                raise WorkspaceError("固定发布版本的来源或内容已变化", 409, "dependency_digest_mismatch")
            if action == "stop" and (not release or release["status"] != "notified"):
                raise WorkspaceError("只能停止推荐已通知的版本", 409, "version_not_selectable")
            now = time.time()
            event = {"action": action, "at": now, "actor": str(actor)[:256], "reason": reason, "request_id": request_id}
            release = release or {"reference": reference, "source_project_id": source_project_id, "events": []}
            release.update(status="notified" if action == "notify" else "stopped", reason=reason, updated_at=now)
            release["events"].append(event)
            state["releases"][key] = release
            kind = "available" if action == "notify" else "stopped"
            for target in targets:
                notice_key = f"{target}/{key}/{kind}"
                if notice_key not in state["notices"]:
                    state["notices"][notice_key] = {
                        "id": uuid.uuid4().hex, "project_id": target, "reference": reference,
                        "source_project_id": source_project_id, "kind": kind,
                        "reason": reason, "created_at": now, "read": False,
                    }
            result = {"reference": reference, "status": release["status"], "reason": reason, "updated_at": now}
            state["requests"][request_key] = {"identity": identity, "result": result}
            write_state(self._path(), state)
            return copy.deepcopy(result)

    def sync_project(self, project_id, committed_lock, commit):
        """Call with a lock read from the committed tree, never a draft workspace lock."""
        project_id = identifier(project_id, "project_id")
        lock = validate_lock(committed_lock)
        if not isinstance(commit, str) or not commit or len(commit) > 64:
            raise WorkspaceError("依赖登记需要对应主线提交", 422, "invalid_dependency")
        with self.manager._project_lock(_CATALOG_LOCK):
            state = self._read()
            previous = state["edges"].get(project_id)
            if previous and previous.get("commit") == commit and previous.get("deps") == lock["deps"]:
                return
            state["edges"][project_id] = {"commit": commit, "deps": lock["deps"], "updated_at": time.time()}
            write_state(self._path(), state)

    def notices(self, project_id, *, offset=0, limit=100):
        invalid_offset = not isinstance(offset, int) or offset < 0
        if invalid_offset or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise WorkspaceError("通知分页参数无效", 422, "invalid_dependency")
        project_id = identifier(project_id)
        with self.manager._project_lock(_CATALOG_LOCK):
            rows = [row for row in self._read()["notices"].values() if row["project_id"] == project_id]
            rows.sort(key=lambda row: (row["created_at"], row["id"]), reverse=True)
            return {"items": copy.deepcopy(rows[offset:offset + limit]), "total": len(rows),
                    "next_offset": offset + limit if offset + limit < len(rows) else None}

    def mark_read(self, project_id, notice_id):
        with self.manager._project_lock(_CATALOG_LOCK):
            state = self._read()
            for row in state["notices"].values():
                if row["project_id"] == project_id and row["id"] == notice_id:
                    row["read"] = True
                    write_state(self._path(), state)
                    return copy.deepcopy(row)
            raise WorkspaceError("通知不存在", 404, "not_found")

    def graph(self, visible_project_ids, *, offset=0, limit=100):
        """Return only edges with two authorized endpoints; never hidden counts."""
        invalid_offset = not isinstance(offset, int) or offset < 0
        if invalid_offset or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise WorkspaceError("关系图分页参数无效", 422, "invalid_dependency")
        visible = set(identifier(pid) for pid in visible_project_ids)
        with self.manager._project_lock(_CATALOG_LOCK):
            state = self._read()
            edges = []
            for target in sorted(visible):
                entry = state["edges"].get(target, {})
                for name, ref in sorted(entry.get("deps", {}).items()):
                    source = ref.get("source_project_id") or state["releases"].get(
                        self._key(ref), {}).get("source_project_id")
                    if source in visible:
                        recommendation = state["releases"].get(self._key(ref), {}).get("status", "unnotified")
                        available = []
                        for release in state['releases'].values():
                            if release.get('source_project_id') != source or release['status'] != 'notified':
                                continue
                            if _newer_reference(release['reference'], ref):
                                available.append(release['reference'])
                        edges.append({"source": source, "target": target, "dependency": name,
                                      "reference": ref, "commit": entry["commit"], "recommendation": recommendation,
                                      "notified_versions": available[-20:]})
            selected = edges[offset:offset + limit]
            return {"edges": copy.deepcopy(selected), "total": len(edges), "updated_at": time.time(),
                    "next_offset": offset + limit if offset + limit < len(edges) else None}
