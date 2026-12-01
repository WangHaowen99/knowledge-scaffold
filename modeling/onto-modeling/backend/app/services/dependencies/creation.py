"""Stage inherited project creation before exposing any project directory."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from ..packs import lockfile, project_settings
from ..packs.assembler import AssemblyError
from ..publish.ontology_package import ADAPTER
from ..workspace.errors import WorkspaceError
from ..workspace.gitops import _git
from . import DependencyCatalog, base_writes, dump_lock, load_lock, verify_package_digest
from .references import identifier, validate_reference
from .storage import read_state, state_path, write_state


def create_options(manager, actor: str) -> list[dict]:
    manager.packs.core_version()
    result = []
    repository = manager.packs.repository
    for name in repository.names():
        if repository.owner(name) or not repository.visible(name, actor):
            continue
        version = repository.latest(name, "stable")
        if not version:
            continue
        manifest = repository.manifest(name, version)
        for option in manifest.create_options():
            result.append({"pack": name, "version": version, **option, "settings": manifest.settings()})
    return result


def _queue_imported(task, task_path):
    """A staging write can be consumed before the live workspace exists."""
    from ..material_conversion.service import enqueue

    if "conversion_paths" in task:
        for path in task["conversion_paths"]:
            enqueue(task["project_id"], path)
        write_state(task_path, {k: v for k, v in task.items() if k != "conversion_paths"})


def _resume(manager, task, folder, identity, actor):
    if task.get("identity") not in (None, identity):
        raise WorkspaceError("请求标识已用于其他参数", 409, "request_conflict")
    if not task.get("project_id"):
        return None
    pid = task["project_id"]
    target = manager.workspaces_dir / pid
    staged = folder / "stage/workspaces" / pid
    if not target.exists() and staged.exists():
        _move_staged(manager, staged, target)
    meta = manager.get_project(pid)
    if meta.get("owner") != actor:
        raise WorkspaceError("已创建项目不属于当前账号", 403, "forbidden")
    if manager.packs.assembler.active(target) is None:
        manager.packs.reconcile(target)
    DependencyCatalog(manager).sync_project(pid, load_lock(target), _git(target, "rev-parse", "HEAD").strip())
    _queue_imported(task, folder / "task.json")
    return {**meta, "inheritance_init": task["initialization"]}


def _move_staged(manager, staged, target):
    """Keep the assembly valid across the atomic directory move and a crash."""
    from ...governance import agent_identity

    active = manager.packs.assembler.active(staged)
    if active is None:
        raise WorkspaceError("暂存项目的插件装配不可读取", 409, "assembly_failed")
    # Staging lives outside workspaces/, so it does not inherit the agent group.
    agent_identity.share_writable(staged)
    # A relative link calculated inside the deeper staging directory would point
    # elsewhere after moving. Use an absolute link for the move, then normalize.
    temporary = staged / ".claude-moving"
    temporary.unlink(missing_ok=True)
    os.symlink(active["dir"], temporary)
    os.replace(temporary, staged / ".claude")
    os.replace(staged, target)
    manager.packs.assembler.switch(target, active["dir"])


def create(manager, body: dict, *, token: str, subject: str, actor: str, selected_packs=None) -> dict:
    from .. import hub_packages
    from ..name_conflict import MAX_DISPLAY_NAME_LENGTH

    request_id = identifier(body.get("request_id"), "request_id")
    key = hashlib.sha256(json.dumps([subject, request_id]).encode()).hexdigest()
    folder = state_path(manager, f"creates/{key}")
    task_path = folder / "task.json"
    identity = {"body": body, "actor": actor}
    with manager._project_lock("dependency-create-" + key):
        existing = _resume(manager, read_state(task_path, {"format": 1}), folder, identity, actor)
        if existing:
            return existing
    name = body.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_DISPLAY_NAME_LENGTH:
        raise WorkspaceError("项目名称无效", 400, "invalid_argument")
    reference = validate_reference(body.get("source"), require_pack=True)
    source_project = reference.get("source_project_id")
    if not source_project or manager.get_project(source_project).get("owner") != actor:
        raise WorkspaceError("首期只能继承当前账号自己的项目", 403, "forbidden")
    linked = hub_packages.association(source_project)
    if not linked or linked.get("ontology_id") != reference["ontology_id"]:
        raise WorkspaceError("来源不是建模项目发布的知识包", 409, "source_unavailable")
    selected = next((option for option in create_options(manager, actor)
                     if option["pack"] == reference["pack"] and option["id"] == body.get("option")), None)
    if selected is None:
        raise WorkspaceError("没有可用的继承新建选项", 409, "pack_unavailable")
    manifest = manager.packs.repository.manifest(selected["pack"], selected["version"])
    values = body.get("settings", {})
    if not isinstance(values, dict):
        raise WorkspaceError("项目设置无效", 400, "invalid_argument")
    from .. import uploads

    material_inputs = body.get("materials") or []
    if not isinstance(material_inputs, list):
        raise WorkspaceError("资料清单无效", 400, "invalid_argument")
    materials = []
    engine = body.get("engine")
    if engine:
        from ..engines import ENGINE_NAMES, get_engine_class

        if engine not in ENGINE_NAMES or not get_engine_class(engine).available():
            raise WorkspaceError("所选引擎在当前部署不可用", 409, "engine_unavailable")
    build_mode = body.get("build_mode", "L2")
    if build_mode not in ("L2", "L4"):
        raise WorkspaceError("构建方式无效", 400, "invalid_argument")
    with manager._project_lock("dependency-create-" + key):
        task = read_state(task_path, {"format": 1})
        existing = _resume(manager, task, folder, identity, actor)
        if existing:
            return existing
        receipt = hub_packages.call("GET", hub_packages.reference_path(reference["ontology_id"], reference["release_id"]), token)
        if (receipt.get("package_digest") != reference["digest"].removeprefix("sha256:")
                or receipt.get("version") != reference["version"]):
            raise WorkspaceError("公共版本内容摘要发生变化", 409, "dependency_digest_mismatch")
        for item in material_inputs:
            if not isinstance(item, dict):
                raise WorkspaceError("资料条目无效", 400, "invalid_argument")
            uploaded = uploads.get(item.get("upload_id"), actor, "material")
            purpose = item.get("purpose") or "auto"
            if purpose not in ("auto", "goal", "schema", "term", "evidence"):
                raise WorkspaceError("资料用途无效", 400, "invalid_argument")
            materials.append({"upload_id": uploaded["upload_id"], "subdir": uploads.resource_subdir(uploaded["filename"]),
                "filename": uploaded["filename"], "data": uploads.read(uploaded["upload_id"]), "purpose": purpose})
        if not DependencyCatalog(manager).is_selectable(reference):
            raise WorkspaceError("来源版本未通知或已停止推荐", 409, "version_not_selectable")
        folder.mkdir(parents=True, exist_ok=True)
        write_state(task_path, {"format": 1, "identity": identity})
        archive = folder / "package.zip"
        try:
            hub_packages.download(reference["ontology_id"], reference["release_id"], token, archive)
            verify_package_digest(archive, reference)
            stage = type(manager)(folder / "stage", manager.assets_dir)
            # Both the staging project and final project use the reviewed immutable
            # package repository and assembly; no reference points into staging.
            stage.packs = manager.packs
            def initialize(root):
                ADAPTER.materialize(archive, root)
                from .materialize import restore_materialized

                restore_materialized(manager, reference, root, actor=actor)
                from . import bindings

                stage._atomic_write_text(root / bindings.relative_path(selected["dependency"]),
                                         bindings.capture(root, reference))
                lock = lockfile.read(root)
                if lock is None:
                    raise WorkspaceError("缺少基础建模插件", 409, "pack_unavailable")
                lock.upsert(manager.packs.entry_for(selected["pack"], selected["version"], follow=False))
                lockfile.write(root, lock)
                manager.packs.mount(root, [selected["pack"]])
                files = {path.relative_to(root / "ontology").as_posix(): path.read_bytes()
                         for path in (root / "ontology").rglob("*")
                         if path.is_file() and not path.is_symlink() and path.name != "index.md"}
                for rel, payload in base_writes(selected["dependency"], files).items():
                    stage._atomic_write(root / rel, payload)
                stage._atomic_write_text(root / ".onto/deps.lock", dump_lock({selected["dependency"]: reference}))
                stage._refresh_indexes(root)
            with manager.name_claim(name, (actor, False), importing=True):
                meta = stage.create_project(name, owner=actor, background=str(body.get("goal") or ""),
                    packs=list(dict.fromkeys([*(selected_packs if selected_packs is not None else manager.packs.default_capabilities()), selected["pack"]])),
                    initialize=initialize, created_from="inherit",
                    goal=str(body.get("goal") or ""), build_mode=build_mode, **({"engine": engine} if engine else {}))
                pid, root = meta["id"], stage.project_root(meta["id"])
                imported = stage.import_resources(pid, materials, "import: inherited project materials", actor) if materials else {}
                project_settings.update(stage, pid, manifest, values, actor=actor,
                                        request_id=request_id, initializing=True)
                from .protection import enforce

                enforce(stage, pid, root)
                # Move non-versioned configuration before the atomic project move.
                settings_key = hashlib.sha256(pid.encode()).hexdigest() + ".json"
                settings_source = stage.data_dir / "pack-project-settings" / settings_key
                settings_target = Path(manager.data_dir) / "pack-project-settings" / settings_key
                settings_target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(settings_source, settings_target)
                commit = _git(root, "rev-parse", "HEAD").strip()
                task = {"format": 1, "identity": identity, "project_id": pid,
                        "initialization": {"pack": selected["pack"], "command": selected["init"]}}
                if imported:
                    task["conversion_paths"] = [item["path"] for item in imported["saved"]]
                write_state(task_path, task)
                _move_staged(manager, root, manager.workspaces_dir / pid)
                DependencyCatalog(manager).sync_project(pid, {"format": 1, "deps": {selected["dependency"]: reference}}, commit)
                _queue_imported(task, task_path)
                if materials:
                    for item in materials:
                        uploads.consume(item["upload_id"])
                return {**manager.get_project(pid), "inheritance_init": {"pack": selected["pack"], "command": selected["init"]}}
        except AssemblyError as exc:
            raise WorkspaceError("所选插件不能一起装配，请调整插件选择后重试", 409, "assembly_failed",
                                 {"problems": exc.problems}) from exc
        finally:
            archive.unlink(missing_ok=True)
