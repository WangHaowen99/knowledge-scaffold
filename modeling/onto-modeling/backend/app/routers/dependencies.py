"""Owner-scoped dependency controls. No endpoint attaches an existing project."""

from fastapi import APIRouter, Body, Request

from ..api import deps
from ..services.dependencies import DependencyCatalog, UpdateStore
from ..services.dependencies.lifecycle import dependency_status, restore_member
from ..services.packs import lockfile, project_settings
from ..services.workspace.errors import WorkspaceError

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["dependencies"])
creation_router = APIRouter(prefix="/api/v1/dependency-projects", tags=["dependencies"])


@creation_router.get("/options")
def options(request: Request):
    from ..services.dependencies.creation import create_options

    return {"items": create_options(deps.workspaces, deps.actor(request))}


@creation_router.post("", status_code=201)
def create(request: Request, body: dict = Body(...)):
    from .hub_packages import identity
    from ..services.dependencies.creation import create as create_project

    token, subject, actor = identity(request)
    from .projects import _check_name, _selected_packs

    _check_name(body.get("name"))
    return create_project(deps.workspaces, body, token=token, subject=subject, actor=actor,
                          selected_packs=_selected_packs(body, actor))


@creation_router.get("/sources")
def sources(request: Request):
    from .hub_packages import identity
    from ..services import hub_packages

    _, _, actor = identity(request)
    rows = []
    for meta in deps.workspaces._project_metas():
        if meta.get("owner") != actor:
            continue
        linked = hub_packages.association(meta["id"])
        if linked:
            rows.append({"project_id": meta["id"], "name": meta["name"], "ontology_id": linked["ontology_id"]})
    return {"items": rows}


@creation_router.get("/sources/{source_id}/versions")
def source_versions(source_id: str, request: Request, offset: int = 0, limit: int = 100):
    from .hub_packages import identity
    from ..services.dependencies import hub

    token, _, actor = identity(request)
    return hub.versions(deps.workspaces, source_id, actor=actor, token=token, offset=offset, limit=limit)


@router.get("/deps")
def status(project_id: str, request: Request):
    deps.require_owner(project_id, request)
    return dependency_status(deps.workspaces, project_id)


@router.get("/deps/materials")
def upstream_materials(project_id: str, request: Request, entry: str = ""):
    from ..services.dependencies.materials import list_materials

    deps.require_owner(project_id, request)
    return list_materials(deps.workspaces, project_id, entry, actor=deps.actor(request))


@router.get("/deps/materials/read")
def upstream_material_read(project_id: str, request: Request, entry: str = "", path: str = "",
                           dependency: str = "public", anchor: str = "", offset: int = 0,
                           limit: int = 20, text_offset: int = 0):
    from ..services.dependencies.materials import read_material

    deps.require_owner(project_id, request)
    return read_material(deps.workspaces, project_id, entry, path, dependency=dependency,
                         actor=deps.actor(request), anchor=anchor, offset=offset, limit=limit,
                         text_offset=text_offset)


@router.get("/deps/materials/raw")
def upstream_material_raw(project_id: str, request: Request, entry: str = "", path: str = "",
                          dependency: str = "public"):
    from urllib.parse import quote
    from fastapi.responses import Response
    from ..services.dependencies.materials import raw_material

    deps.require_owner(project_id, request)
    result = raw_material(deps.workspaces, project_id, entry, path, dependency=dependency, actor=deps.actor(request))
    return Response(result["data"], media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(result["filename"], safe=""),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


@router.delete("/write-pause")
def cancel(project_id: str, request: Request, body: dict = Body(...)):
    deps.require_writable(project_id, request)
    return UpdateStore(deps.workspaces).cancel(project_id, body.get("update_id"),
        request_id=body.get("request_id"), actor=deps.actor(request))


@router.post("/deps/{name}/restore-member")
def restore(project_id: str, name: str, request: Request, body: dict = Body(...)):
    deps.require_writable(project_id, request)
    return restore_member(deps.workspaces, project_id, name, body.get("path"), body.get("member"),
                          actor=deps.actor(request), expected_head=body.get("expected_head"))


@router.get("/deps/{name}/availability")
def availability(project_id: str, name: str, request: Request):
    from .hub_packages import identity
    from ..services.dependencies import load_lock
    from ..services.dependencies.lifecycle import source_unavailable

    root = deps.require_owner(project_id, request)
    token, _, _ = identity(request)
    reference = load_lock(root)["deps"].get(name)
    if not reference:
        raise WorkspaceError("依赖不存在", 404, "not_found")
    reason = source_unavailable(deps.workspaces, project_id, reference, token)
    return {"available": reason is None, "reason": reason}


@router.post("/deps/{name}/detach")
def detach(project_id: str, name: str, request: Request, body: dict = Body(...)):
    from .hub_packages import identity
    from ..services.dependencies.lifecycle import detach as detach_source

    deps.require_writable(project_id, request)
    token, _, actor = identity(request)
    return detach_source(deps.workspaces, project_id, name, token=token, actor=actor,
                         request_id=body.get("request_id"))


def _manifest(project_id, name, request, *, write=False):
    root = (deps.require_writable if write else deps.require_owner)(project_id, request)
    lock = lockfile.read(root)
    entry = lock.get(name) if lock else None
    if entry is None or not entry.enabled:
        raise WorkspaceError("插件未启用", 404, "pack_not_found")
    return deps.workspaces.packs.repository.manifest(name, entry.version)


@router.get("/packs/{name}/settings")
def settings_get(project_id: str, name: str, request: Request):
    return project_settings.get(deps.workspaces, project_id, _manifest(project_id, name, request))


@router.put("/packs/{name}/settings")
def settings_set(project_id: str, name: str, request: Request, body: dict = Body(...)):
    from ..services.dependencies.integration import require_unpaused

    with deps.workspaces._project_lock(project_id):
        manifest = _manifest(project_id, name, request, write=True)
        require_unpaused(deps.workspaces, project_id)
        result = project_settings.update(deps.workspaces, project_id, manifest, body.get("values"),
                                         actor=deps.actor(request), request_id=body.get("request_id"))
        if manifest.protection():
            dependency_status(deps.workspaces, project_id)
        return result


@router.get("/notices")
def notices(project_id: str, request: Request, offset: int = 0, limit: int = 100):
    deps.require_owner(project_id, request)
    return DependencyCatalog(deps.workspaces).notices(project_id, offset=offset, limit=limit)


@router.post("/notices/{notice_id}/read")
def read_notice(project_id: str, notice_id: str, request: Request):
    deps.require_owner(project_id, request)
    return DependencyCatalog(deps.workspaces).mark_read(project_id, notice_id)


@router.post("/releases/{release_id}/notify")
def notify(project_id: str, release_id: str, request: Request, body: dict = Body(...)):
    from .hub_packages import identity
    from ..services.dependencies import hub

    deps.require_writable(project_id, request)
    token, _, actor = identity(request)
    return hub.transition(deps.workspaces, project_id, release_id, actor=actor, token=token,
                          action="notify", request_id=body.get("request_id"))


@router.post("/releases/{release_id}/stop-recommend")
def stop(project_id: str, release_id: str, request: Request, body: dict = Body(...)):
    from .hub_packages import identity
    from ..services.dependencies import hub

    deps.require_writable(project_id, request)
    token, _, actor = identity(request)
    return hub.transition(deps.workspaces, project_id, release_id, actor=actor, token=token,
                          action="stop", request_id=body.get("request_id"), reason=body.get("reason", ""))


@router.get("/deps/{name}/versions")
def versions(project_id: str, name: str, request: Request, offset: int = 0, limit: int = 100):
    from .hub_packages import identity
    from ..services.dependencies import hub, load_lock

    root = deps.require_owner(project_id, request)
    token, _, actor = identity(request)
    current = load_lock(root)["deps"].get(name)
    if not current:
        raise WorkspaceError("依赖不存在", 404, "not_found")
    return hub.versions(deps.workspaces, current["source_project_id"], actor=actor, token=token, offset=offset, limit=limit)


@router.post("/deps/{name}/updates")
def begin_update(project_id: str, name: str, request: Request, body: dict = Body(...)):
    from .hub_packages import identity
    from ..services.dependencies import operations

    deps.require_writable(project_id, request)
    token, _, actor = identity(request)
    return operations.begin(deps.workspaces, project_id, name, release_id=body.get("release_id"),
                            token=token, actor=actor, request_id=body.get("request_id"))


@router.post("/deps/updates/{update_id}/preview")
def preview_update(project_id: str, update_id: str, request: Request, body: dict = Body(...)):
    from .hub_packages import identity
    from ..services.dependencies import operations

    deps.require_writable(project_id, request)
    token, _, actor = identity(request)
    result = operations.preview(deps.workspaces, project_id, update_id, token=token, actor=actor,
                                choices=body.get("choices"), edits=body.get("edits"))
    unresolved = {item["id"] for item in result["conflicts"]}
    review = sorted(result["review"], key=lambda item: item["id"] not in unresolved)
    return {"update": result["batch"], "conflicts": result["conflicts"][:20], "review": review[:20],
            "selection": result["selection"],
            "conflict_count": len(result["conflicts"]), "problems": result["problems"][:100],
            "changed_files": len(result["files"])}


@router.post("/deps/updates/{update_id}/complete")
def complete_update(project_id: str, update_id: str, request: Request, body: dict = Body(...)):
    from .hub_packages import identity
    from ..services.dependencies import operations

    deps.require_writable(project_id, request)
    token, _, actor = identity(request)
    return operations.finish(deps.workspaces, project_id, update_id, token=token, actor=actor,
                             request_id=body.get("request_id"))


@router.get("/deps/graph")
def graph(project_id: str, request: Request, offset: int = 0, limit: int = 100, commit: str = ""):
    deps.require_owner(project_id, request)
    actor = deps.actor(request)
    metas = [meta for meta in deps.workspaces._project_metas() if meta.get("owner") == actor]
    visible = [meta["id"] for meta in metas]
    from ..kernel.changesets.worktree import read_blob
    from ..services.workspace.gitops import _git
    import json

    catalog = DependencyCatalog(deps.workspaces)
    if commit:
        import re
        from ..services.dependencies.references import validate_lock
        from ..services.workspace.gitops import _run_git

        root = deps.workspaces.project_root(project_id)
        if (not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{7,40}", commit)
                or _run_git(root, ("merge-base", "--is-ancestor", commit, "HEAD")).returncode):
            raise WorkspaceError("历史提交不存在或不属于项目", 400, "invalid_commit")
        payload = read_blob(root, commit, ".onto/deps.lock")
        references = validate_lock(json.loads(payload))["deps"] if payload else {}
        edges = [{"source": ref["source_project_id"], "target": project_id, "reference": ref,
                  "dependency": name, "commit": commit} for name, ref in references.items()
                 if ref.get("source_project_id") in visible]
        ids = {project_id, *(edge["source"] for edge in edges)}
        return {"edges": edges, "nodes": [{"id": meta["id"], "name": meta["name"]} for meta in metas if meta["id"] in ids],
                "total": len(edges), "next_offset": None, "historical_commit": commit}
    for pid in visible:
        root = deps.workspaces.project_root(pid)
        payload = read_blob(root, "HEAD", ".onto/deps.lock")
        catalog.sync_project(pid, json.loads(payload) if payload else {"format": 1, "deps": {}},
                             _git(root, "rev-parse", "HEAD").strip())
    result = catalog.graph(visible, offset=offset, limit=limit)
    from ..services.dependencies.lifecycle import dependency_status
    for edge in result["edges"]:
        status = dependency_status(deps.workspaces, edge["target"])
        edge.update(level=status["protection"].get(edge["dependency"]),
                    update=status["update"], protection_error=status.get("protection_error"))
    node_ids = {meta["id"] for meta in metas[offset:offset + limit]}
    node_ids.update(endpoint for edge in result["edges"] for endpoint in (edge["source"], edge["target"]))
    from ..services import hub_packages
    nodes = []
    for meta in metas:
        if meta["id"] not in node_ids:
            continue
        linked = hub_packages.association(meta["id"]) or {}
        nodes.append({"id": meta["id"], "name": meta["name"], "published_version": linked.get("version")})
    result.update(nodes=nodes, project_id=project_id, node_total=len(metas), next_node_offset=offset + limit if offset + limit < len(metas) else None,
                  history=[{"commit": row["commit"], "label": row.get("release") or f"迭代 {row['n']}"}
                           for row in deps.workspaces.versions(project_id, limit=100) if row.get("release")])
    return result


@router.post("/packs/{name}/dependency-call")
def plugin_call(project_id: str, name: str, request: Request, body: dict = Body(...)):
    manifest = _manifest(project_id, name, request)
    from ..services.dependencies.integration import require_plugin_execution

    entry = lockfile.read(deps.workspaces.project_root(project_id)).get(name)
    require_plugin_execution(deps.workspaces, entry)
    method = body.get("method")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise WorkspaceError("插件参数无效", 400, "invalid_argument")
    params = dict(params)
    if method == "graph.query":
        return graph(project_id, request, params.get("offset", 0), params.get("limit", 100), params.get("commit", ""))
    declaration = manifest.protection()
    if not declaration:
        raise WorkspaceError("插件未声明依赖保护能力", 403, "forbidden")
    dependency = declaration["dependency"]
    if params.get("name", dependency) != dependency:
        raise WorkspaceError("插件只能操作声明的依赖", 403, "forbidden")
    update_id = params.get("update_id")
    if update_id:
        batch = UpdateStore(deps.workspaces).get(project_id, update_id)
        if batch["plugin"] != name:
            raise WorkspaceError("更新批次不属于该插件", 403, "forbidden")
    if method == "deps.get":
        return status(project_id, request)
    if method == "deps.summary":
        from ..services.dependencies.presentation import summary

        return summary(deps.workspaces, project_id)
    if method == "deps.versions":
        return versions(project_id, dependency, request, params.get("offset", 0), params.get("limit", 100))
    if method in ("deps.begin", "write.pause"):
        return begin_update(project_id, dependency, request, params)
    if method == "deps.preview":
        return preview_update(project_id, update_id, request, params)
    if method == "deps.switch":
        return complete_update(project_id, update_id, request, params)
    if method == "write.resume":
        return cancel(project_id, request, params)
    if method == "settings.get":
        return settings_get(project_id, name, request)
    if method == "settings.set":
        return settings_set(project_id, name, request, params)
    if method == "notices.list":
        return notices(project_id, request, params.get("offset", 0), params.get("limit", 100))
    raise WorkspaceError("不支持的插件依赖操作", 400, "method_unknown")
