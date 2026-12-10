"""Update orchestration: fixed input, isolated candidates, atomic final switch."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import NamedTuple

from ...kernel.writepath import ChangeTx, Origin
from ..packs import contracts, lockfile, project_settings
from ..publish.ontology_package import ADAPTER
from ..workspace.errors import WorkspaceError
from ..workspace.gitops import _git
from . import DependencyCatalog, UpdateStore, base_files, base_writes, dump_lock, load_lock, verify_package_digest
from . import bindings, hub, protection
from .merge import merge_files
from .storage import read_state, state_path, write_state

MARKER_REL = ".onto/dependency-update.json"


def parser_version(model):
    return hashlib.sha256(Path(model.__file__).read_bytes()).hexdigest()


def _snapshot(root: Path) -> dict:
    result = {}
    for path in (root / "ontology").rglob("*"):
        if path.is_symlink():
            raise WorkspaceError("更新内容不允许符号链接", 409, "base_protected")
        if path.is_file() and path.name != "index.md":
            result[path.relative_to(root / "ontology").as_posix()] = path.read_bytes()
    return result


def _download(manager, reference, token, *, actor) -> tuple[dict, str]:
    from .. import hub_packages

    with tempfile.TemporaryDirectory(prefix="onto-dependency-") as scratch:
        folder = Path(scratch)
        archive = folder / "package.zip"
        hub_packages.download(reference["ontology_id"], reference["release_id"], token, archive)
        verify_package_digest(archive, reference)
        ADAPTER.materialize(archive, folder / "project")
        from .materialize import restore_objects

        return (restore_objects(manager, reference, _snapshot(folder / "project"), actor=actor),
                bindings.capture(folder / "project", reference))


class UpdateInputs(NamedTuple):
    root: Path
    current: dict
    entry: object
    mode: str
    level: str
    model: object


def _inputs(manager, pid, dependency) -> UpdateInputs:
    root = manager.project_root(pid)
    current = load_lock(root)["deps"].get(dependency)
    if not current:
        raise WorkspaceError("项目没有该依赖", 404, "not_found")
    lock = lockfile.read(root)
    entry = lock.get(current["pack"]) if lock else None
    if not entry or not entry.enabled:
        raise WorkspaceError("本体继承所用插件不可用，请恢复后继续更新", 409, "base_protection_unavailable")
    from .integration import require_plugin_execution

    require_plugin_execution(manager, entry)
    from ..packs.repository import RepositoryError

    try:
        manifest = manager.packs.repository.manifest(entry.name, entry.version)
        declaration = manifest.protection()
        if not declaration or declaration["dependency"] != dependency:
            raise ValueError("protection declaration unavailable")
        values = project_settings.get(manager, pid, manifest)["values"]
        mode = values[declaration["level_from"]]
        level = declaration["levels"][mode]
    except (RepositoryError, KeyError, ValueError, OSError) as exc:
        raise WorkspaceError("当前继承配置无法读取，请恢复后继续更新", 409, "base_protection_unavailable") from exc
    model = contracts.module_for(root, "onto_metamodel")
    return UpdateInputs(root, current, entry, mode, level, model)


def begin(manager, pid, dependency, *, release_id, token, actor, request_id):
    from ...kernel.changesets import service as changesets
    from ..workspace.versions import managed_dirty_paths
    from .. import hub_packages
    from .. import studio

    with manager._project_lock(pid):
        previous = UpdateStore(manager).for_request(pid, request_id)
        if previous:
            if previous["dependency"] != dependency or previous["target"]["release_id"] != release_id:
                raise WorkspaceError("请求标识已用于其他参数", 409, "request_conflict")
            return {"update": previous}
        root, current, entry, mode, level, model = _inputs(manager, pid, dependency)
        target = hub.reference(manager, current["source_project_id"], release_id,
                               actor=actor, token=token, pack=entry.name)
        head = _git(root, "rev-parse", "HEAD").strip()
        scope = changesets.scope_lock(manager, pid)
        frozen = hub_packages.transport.state_dir() / "packages" / pid
        pending = any(not (path.parent / "receipt.json").exists()
                      for path in frozen.glob("*/requests/*/task.json"))
        from ..agent_sessions import manager as sessions

        busy = (sessions.workspace_busy(pid) or scope.get("state") != "none"
                or bool(managed_dirty_paths(root)) or pending or bool(studio.draft_paths(pid)))
        store = UpdateStore(manager)
        batch = store.begin(pid, dependency=dependency, plugin=entry.name, source=current, target=target,
            expected_head=head, request_id=request_id, mode=mode, plugin_version=entry.version,
            parser_version=parser_version(model),
            selectable=DependencyCatalog(manager).is_selectable(target), busy=busy)
    return {"update": batch, "level": level}


def _valid_choices(choices) -> bool:
    if not isinstance(choices, dict) or len(choices) > 500:
        return False
    for key, value in choices.items():
        if not isinstance(key, str) or len(key) > 1000:
            return False
        if isinstance(value, str) and value in ("local", "upstream", "manual"):
            continue
        if not isinstance(value, dict) or set(value) != {"action", "key"}:
            return False
        if value["action"] != "rename":
            return False
    return True


def _valid_edits(edits) -> bool:
    if not isinstance(edits, dict) or len(edits) > 100:
        return False
    total = 0
    for value in edits.values():
        if not isinstance(value, str):
            return False
        size = len(value.encode())
        if size > 512 * 1024:
            return False
        total += size
    return total <= 2 * 1024 * 1024


def preview(manager, pid, update_id, *, token, actor, choices=None, edits=None):
    if choices is not None and not _valid_choices(choices):
        raise WorkspaceError("冲突选择无效", 400, "invalid_argument")
    if edits is not None:
        from .references import ontology_path

        if not _valid_edits(edits):
            raise WorkspaceError("人工候选过大或格式无效", 400, "invalid_argument")
        for path in edits:
            ontology_path(path)
    with manager._project_lock(pid):
        store = UpdateStore(manager)
        batch = store.assert_active(pid, update_id)
        folder = state_path(manager, f"candidates/{pid}/{update_id}")
        saved_selection = read_state(folder / "selection.json", {"format": 1, "choices": {}, "edits": {}})
        if choices is None:
            choices = saved_selection["choices"]
        if edits is None:
            edits = saved_selection.get("edits", {})
        root, current, entry, mode, level, model = _inputs(manager, pid, batch["dependency"])
        store.assert_active(pid, update_id, source=current, expected_head=_git(root, "rev-parse", "HEAD").strip(),
                            plugin_version=entry.version, mode=mode,
                            parser_version=parser_version(model))
        old_base, local_files = base_files(root, batch["dependency"]), _snapshot(root)
        records = protection.read_overrides(root)
    # Network and comparison never hold the project lock: the owner can cancel
    # while a download or analysis is delayed. Late results recheck the batch.
    reference = hub.reference(manager, current["source_project_id"], batch["target"]["release_id"],
                              actor=actor, token=token, pack=entry.name)
    if reference != batch["target"]:
        raise WorkspaceError("公共版本内容已变化", 409, "update_input_changed")
    from .materialize import restore_local_objects, restore_objects

    new_base, binding_snapshot = _download(manager, reference, token, actor=actor)
    normalized_base = restore_objects(manager, current, old_base, actor=actor)
    normalized_local = restore_local_objects(old_base, normalized_base, local_files, model)
    merged = merge_files(normalized_base, new_base, normalized_local, model,
                         choices=choices, level=level, overrides=records["overrides"], edits=edits)
    protection_base = protection.ProtectedBase(batch["dependency"], reference, level,
                                               {"ontology/" + p: data for p, data in new_base.items()})
    problems = protection.findings(manager, pid, root, bases=[protection_base],
                                  candidate=lambda rel: merged["files"].get(rel.removeprefix("ontology/")))
    with manager._project_lock(pid):
        store.assert_active(pid, update_id, expected_head=_git(root, "rev-parse", "HEAD").strip())
        latest_selection = read_state(folder / "selection.json", {"format": 1, "choices": {}, "edits": {}})
        if latest_selection != saved_selection:
            raise WorkspaceError("合并选择已被更新，请刷新候选后重试", 409, "update_input_changed")
        if local_files != _snapshot(root):
            raise WorkspaceError("更新期间本体内容发生变化，请先取消并处理修改", 409, "update_input_changed")
        folder = state_path(manager, f"candidates/{pid}/{update_id}")
        folder.mkdir(parents=True, exist_ok=True)
        # Persist choices only; candidates are always recomputed from fixed inputs.
        write_state(folder / "selection.json", {"format": 1, "choices": choices or {}, "edits": edits or {}})
        return {**merged, "problems": problems, "records": records, "base": new_base, "batch": batch,
                "local_files": local_files, "binding_snapshot": binding_snapshot,
                "selection": {"choices": choices, "edits": edits}}


def _candidate_tree(root, paths):
    import os

    with tempfile.TemporaryDirectory(prefix="onto-update-index-") as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        _git(root, "read-tree", "HEAD", env=env)
        _git(root, "--literal-pathspecs", "add", "-A", "--", *paths, env=env)
        return _git(root, "write-tree", env=env).strip()


def merged_records(root, dependency, reference, base, files, previous, resolutions):
    """Carry equal overrides; explicit upstream choices clear them."""
    import copy

    model = contracts.module_for(root, "onto_metamodel")
    records = copy.deepcopy(previous)
    for item in resolutions:
        if item["choice"] != "upstream":
            continue
        rel, _, member = item["id"].partition("#")
        records["overrides"] = {key: value for key, value in records["overrides"].items()
            if value["path"] != "ontology/" + rel or member and value["member"] != member}
    recorded_paths = {item.get("path") for item in records["overrides"].values()
                      if item.get("dependency") == dependency}
    selected_paths = {"ontology/" + item["id"].partition("#")[0] for item in resolutions}
    # Equal, uncustomized files need no member identities. Legacy definitions
    # may be retained byte for byte even when their members are ambiguous;
    # changed files and existing overrides still require strict parsing.
    inherited_members = {"ontology/" + path: protection.member_values(model, "ontology/" + path, data)
                         for path, data in base.items()
                         if files.get(path) != data or "ontology/" + path in recorded_paths | selected_paths}
    retained = {}
    for key, value in records['overrides'].items():
        other_dependency = value.get('dependency') != dependency
        if other_dependency or value.get('member') in inherited_members.get(value.get('path'), {}):
            retained[key] = value
    records['overrides'] = retained
    for path, original in base.items():
        if path not in files:
            continue
        if files[path] == original:
            continue
        rel = "ontology/" + path
        before = protection.member_values(model, rel, original)
        after = protection.member_values(model, rel, files[path])
        for member, value in before.items():
            if after.get(member) == value:
                continue
            key = json.dumps([dependency, rel, member], ensure_ascii=False)
            records["overrides"][key] = {"dependency": dependency, "path": rel, "member": member,
                "release_id": reference["release_id"], "source": "plugin"}
    for item in resolutions:
        if item["choice"] not in ("local", "manual"):
            continue
        path, _, member = item["id"].partition("#")
        rel = "ontology/" + path
        members = inherited_members.get(rel, {})
        for selected in ([member] if member else members):
            if selected in members:
                key = json.dumps([dependency, rel, selected], ensure_ascii=False)
                records["overrides"][key] = {"dependency": dependency, "path": rel, "member": selected,
                    "release_id": reference["release_id"], "source": "plugin"}
    return records


def local_conversions(batch, resolutions, previous):
    """Keep the source and explicit choice when deleted inherited items become local."""
    converted = []
    for item in resolutions:
        if item["choice"] != "local":
            continue
        path, _, member = item["id"].partition("#")
        if item.get("kind") not in ("deleted_member", "deleted_modified_or_referenced"):
            continue
        overrides = []
        for record in previous['overrides'].values():
            if record.get('dependency') != batch['dependency'] or record.get('path') != 'ontology/' + path:
                continue
            if not member or record.get('member') == member:
                overrides.append(record)
        converted.append({'path': 'ontology/' + path, 'member': member or 'file',
            'source': batch['source'], 'target': batch['target'], 'choice': 'retain_as_local',
            'overrides': overrides})
    return converted


def finish(manager, pid, update_id, *, token, actor, request_id):
    from ...kernel.changesets import gates

    with manager._project_lock(pid):
        store = UpdateStore(manager)
        batch = store.get(pid, update_id)
        if batch["status"] == "completed" and batch.get("finish_request_id") == request_id:
            return batch
    candidate = preview(manager, pid, update_id, token=token, actor=actor)
    with manager._project_lock(pid):
        store.assert_active(pid, update_id, expected_head=_git(manager.project_root(pid), "rev-parse", "HEAD").strip())
        latest = read_state(state_path(manager, f"candidates/{pid}/{update_id}/selection.json"), {"format": 1, "choices": {}, "edits": {}})
        if latest["choices"] != candidate["selection"]["choices"] or latest.get("edits", {}) != candidate["selection"]["edits"]:
            raise WorkspaceError("合并候选已变化，请重新检查后完成", 409, "update_input_changed")
        if candidate["conflicts"] or candidate["problems"]:
            raise WorkspaceError("请先处理本次更新冲突", 409, "merge_conflict",
                                 {"conflicts": candidate["conflicts"][:50], "problems": candidate["problems"][:50]})
        root = manager.project_root(pid)
        if _snapshot(root) != candidate["local_files"]:
            raise WorkspaceError("更新期间本体内容发生变化，请取消后重新处理", 409, "update_input_changed")
        batch = candidate["batch"]
        fingerprint = hashlib.sha256(b"".join(path.encode() + b"\0" + value + b"\0"
                                      for path, value in sorted(candidate["files"].items()))).hexdigest()
        store.prepare_commit(pid, update_id, request_id=request_id, candidate_digest=fingerprint)
        try:
            with ChangeTx(manager, pid, Origin("plugin", actor), expected_head=batch["expected_head"],
                          rollback_on_crash=True, dependency_update=update_id) as tx:
                previous = _snapshot(root)
                for path in sorted(set(previous) | set(candidate["files"])):
                    if path not in candidate["files"]:
                        tx.remove("ontology/" + path)
                    elif previous.get(path) != candidate["files"][path]:
                        tx.write("ontology/" + path, candidate["files"][path])
                old_base = base_writes(batch["dependency"], base_files(root, batch["dependency"]))
                new_base = base_writes(batch["dependency"], candidate["base"])
                for path in old_base.keys() - new_base.keys():
                    tx.remove(path)
                for path, data in new_base.items():
                    tx.write(path, data)
                deps = load_lock(root)["deps"]
                deps[batch["dependency"]] = {**deps[batch["dependency"]], **batch["target"]}
                tx.write(".onto/deps.lock", dump_lock(deps))
                tx.write(bindings.relative_path(batch["dependency"]), candidate["binding_snapshot"])
                records = merged_records(root, batch["dependency"], batch["target"], candidate["base"],
                                         candidate["files"], candidate["records"], candidate["resolutions"])
                tx.write(protection.OVERRIDES_REL, json.dumps(records, ensure_ascii=False, sort_keys=True) + "\n")
                tx.write(f".onto/dependency-history/{update_id}.json", json.dumps({"format": 1,
                    "update_id": update_id, "source": batch["source"], "target": batch["target"],
                    "resolutions": candidate["resolutions"],
                    "local_conversions": local_conversions(batch, candidate["resolutions"], candidate["records"])},
                    ensure_ascii=False, sort_keys=True) + "\n")
                tx.write(MARKER_REL, json.dumps({"update_id": update_id, "candidate_digest": fingerprint}) + "\n")
                tx._derive()
                tree = _candidate_tree(root, tx.paths)
                issues = gates.run(root, tree)
                errors = [gates.finding(issue) for issue in issues if issue.get("severity") == "错误"]
                if errors:
                    raise WorkspaceError("更新候选未通过本体检查", 409, "update_check_failed", {"findings": errors[:50]})
                result = tx.commit("ontology: adopt inherited release")
            store.record_commit(pid, update_id, request_id=request_id, commit=result.commit)
            DependencyCatalog(manager).sync_project(pid, load_lock(root), result.commit)
        except BaseException:
            # Never cancel a possibly committed operation; recovery inspects marker.
            marker = _git(root, "show", "HEAD:" + MARKER_REL) if result_exists(root) else ""
            if marker and json.loads(marker).get("update_id") == update_id:
                raise
            store.abort_commit(pid, update_id, request_id=request_id)
            raise
        return store.get(pid, update_id)


def result_exists(root):
    from ..workspace.gitops import _run_git

    return _run_git(root, ("cat-file", "-e", "HEAD:" + MARKER_REL)).returncode == 0


def recover(manager):
    """Resolve committing crash windows after the existing write-intent recovery."""
    store = UpdateStore(manager)
    recovered = []
    folder = Path(manager.data_dir) / "dependencies/updates"
    if not folder.exists():
        return recovered
    for path in folder.glob("*.json"):
        pid = path.stem
        try:
            root = manager.project_root(pid)
            _recover_project(manager, store, pid, root)
            recovered.append(pid)
        except (WorkspaceError, ValueError, OSError):
            import logging

            # Leave the record and pause untouched; one damaged dependency
            # project must not prevent ordinary projects from starting.
            logging.getLogger(__name__).error("依赖更新恢复未完成，保留该项目暂停")
    return recovered


def _recover_project(manager, store, pid, root):
    from ...kernel.changesets.worktree import read_blob

    with manager._project_lock(pid):
        batch = store.current(pid)
        if not batch or batch["status"] != "committing":
            return
        payload = read_blob(root, "HEAD", MARKER_REL)
        marker = json.loads(payload) if payload else {}
        if marker.get("update_id") == batch["update_id"] and marker.get("candidate_digest") == batch["candidate_digest"]:
            store.record_commit(pid, batch["update_id"], request_id=batch["finish_request_id"],
                                commit=_git(root, "rev-parse", "HEAD").strip())
            DependencyCatalog(manager).sync_project(pid, load_lock(root), _git(root, "rev-parse", "HEAD").strip())
        else:
            store.abort_commit(pid, batch["update_id"], request_id=batch["finish_request_id"])
