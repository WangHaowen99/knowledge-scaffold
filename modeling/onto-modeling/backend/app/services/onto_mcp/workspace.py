"""Local MCP tool execution with content revisions and isolated file commits."""
import asyncio
import base64
import copy
import hashlib
import json
import re
from pathlib import Path

from .. import studio
from . import documents as doc
from .definitions import TOOLS, OPERATION, RULE, validate_input
from .errors import McpError
from .mutations import patch_object, patch_resource


def revision(root):
    return doc.revision(doc.snapshot(root))


def summary(record, records):
    value = doc.public(record, records)
    fields = ("key", "title", "description", "source_path", "relation_count")
    return {f"{record['kind']}_id": f"{record['kind']}:{record['key']}",
            **{key: value[key] for key in fields if key in value}}


def command(name, args):
    if name == "validate_ontology_operation_rule_change":
        return args["resource_type"], args["action"], doc.key(args["resource_id"], args["resource_type"]), args.get("payload", {})
    kind = "object" if "object" in name else "operation" if "operation" in name else "rule"
    action = "update" if name.startswith("validate_") else name.split("_", 1)[0]
    key = doc.key(args["key"]) if action == "create" else doc.key(args[kind + "_id"], kind)
    payload = ({k: v for k, v in args.items() if k not in ("key", "expected_revision")} if action == "create"
               else args if kind == "object" else args.get("changes", {}))
    return kind, action, key, payload


def issue(code, message, target="", **extra):
    return {"code": code, "message": message, "level": "blocking", "target": target, **extra}


def warning(code, message, target="", **extra):
    """链接、引用这类质量问题：只提示，不挡写入（F3：建模过程中检查只提示，发布时才拦）。"""
    return {"code": code, "message": message, "level": "warning", "target": target, **extra}


def integrity(records):
    """Compare before/after reference problems (warnings only); existing unrelated incomplete modeling is ignored."""
    issues = {}
    by_key = {r["key"]: r for r in records.values()}
    for identity, record in records.items():
        for target in doc.links(record["text"], by_key):
            if target not in by_key:
                key = (identity, "REFERENCE_NOT_FOUND", target)
                issues[key] = warning("REFERENCE_NOT_FOUND", "引用的本体元素不存在", record["path"], resource_id=target)
        kind = record["kind"]
        if kind not in ("object", "operation", "rule"):
            continue
        value = doc.public(record, records)
        relationships = {"related_objects": "object", "uses_rules": "rule", "uses_metrics": "metric",
                         "applies_to_objects": "object", "applies_to_operations": "operation"}
        for field, target_kind in relationships.items():
            for target in value.get(field, []):
                if f"{target_kind}:{target}" not in records:
                    issues[(identity, field, target)] = warning("REFERENCE_TYPE_INVALID", f"{field} 的引用类型不匹配", record["path"])
        if kind == "object":
            for relation in value["relations"]:
                if not relation["target_exists"]:
                    issues[(identity, "relation", relation["target_key"])] = warning("RELATION_TARGET_INVALID", "关系目标对象不存在", record["path"])
    return issues


def editing_issue(project_id, path):
    """写入范围锁（方案 C10）：条目在助手的写入范围里就忙，附上范围里的实体；整项目忙与 Studio 租约已取消。"""
    from ...api import deps
    from ...kernel.changesets import service as changesets

    lock, hits = changesets.paths_in_scope(deps.workspaces, project_id, [path])
    if hits:
        return issue("PROJECT_EDITING_BUSY", "助手正在改这部分内容，这一轮结束后才能编辑", path,
                     entities=list(lock.get("entries") or []) + list(lock.get("artifacts") or []),
                     scope_state=lock.get("state"), changeset_id=lock.get("changeset_id"))
    if studio.get_active_draft(project_id, path):
        return issue("PROJECT_EDITING_BUSY", "条目有未提交的 Studio 草稿，请先提交或放弃", path)
    return None


def analyze(project_id, records, current, name, args):
    kind, action, key, payload = command(name, args)
    identity = f"{kind}:{key}"
    old = records.get(identity)
    if action != "create" and old is None:
        raise McpError("RESOURCE_NOT_FOUND", "本体资源不存在", 404, resource_id=identity)
    path = old["path"] if old else f"ontology/{kind}/{key}.md"
    resource = {"id": identity, "kind": kind, "key": key, "path": path}
    result = {"ok": False, "revision": current, "resource": resource, "changed_paths": [],
              "affected_resources": [resource], "historical_problem_count": 0, "field_errors": {}, "issues": [],
              "warnings": [], "display": {"text": "修改存在阻塞项，请修正后重试"}}
    next_records = copy.deepcopy(records)
    problem = editing_issue(project_id, path)
    if problem:
        result["issues"].append(problem)
    try:
        if action == "create":
            if any(r["key"].casefold() == key.casefold() for r in records.values()) or key.casefold() == "index":
                raise McpError("RESOURCE_ALREADY_EXISTS", "本体文件标识已存在", 409)
            create_schema = TOOLS[f"create_ontology_{kind}"]["inputSchema"]
            validate_input({"expected_revision": current, "key": key, **payload}, create_schema)
            seed = {"kind": kind, "key": key, "path": path, "text": ""}
            text = patch_resource(seed, payload)
            next_records[identity] = {**seed, "text": text}
        elif action == "delete":
            references = [r for rid, r in records.items() if rid != identity and key in doc.links(r["text"], {key})]
            if references:
                raise McpError("RESOURCE_REFERENCED", "资源仍被其他文档引用", 422,
                               references=[r["path"] for r in references])
            del next_records[identity]
        else:
            text = patch_object(old, payload, records) if kind == "object" else patch_resource(old, payload)
            if text == old["text"]:
                raise McpError("NO_CHANGES", "没有产生有效修改", 422)
            next_records[identity]["text"] = text
        baseline = integrity(records)
        after = integrity(next_records)
        result["historical_problem_count"] = len(baseline)
        result["warnings"].extend(value for key, value in after.items() if key not in baseline)
        # Field removal/rename cannot invalidate explicit field references in other documents.
        if kind == "object" and action == "update" and "field_ops" in payload:
            before = {f["key"] for f in doc.public(old, records)["fields"]}
            after_fields = {f["key"] for f in doc.public(next_records[identity], next_records)["fields"]}
            for removed in before - after_fields:
                pattern = re.compile(r"(?<![\w])" + re.escape(key + "." + removed) + r"(?![\w])")
                if any(pattern.search(r["text"]) for rid, r in records.items() if rid != identity):
                    result["warnings"].append(warning("FIELD_REFERENCED", "字段仍被其他文档引用，引用会失效", removed))
        result["changed_paths"] = [path]
        if action != "delete":
            result["next_" + kind] = doc.public(next_records[identity], next_records)
    except McpError as exc:
        result["issues"].append(issue(exc.code, str(exc), identity, **exc.details))
    result["ok"] = not result["issues"]
    result["field_errors"] = {item["target"]: item["message"] for item in result["issues"]}
    if result["ok"]:
        result["display"] = {"text": "修改通过确定性检查，可以提交"}
    return result, next_records, identity


def validate_rule_recovery(manager, project_id, tool, args, intent):
    """Recheck current guards using the interrupted operation's pre-write view, without rewriting files."""
    import base64

    root = manager.project_root(project_id)
    kind, _action, key, _payload = command(tool, args)
    identity = f"{kind}:{key}"
    path = f"ontology/{kind}/{key}.md"
    before = intent.get("before", {}).get(path)
    if not before:
        raise McpError("RECOVERY_CONFLICT", "缺少恢复校验所需的前镜像", 409)
    records = doc.snapshot(root)
    if before["kind"] == "absent":
        records.pop(identity, None)
    else:
        content = base64.b64decode(before["content"], validate=True)
        if hashlib.sha256(content).hexdigest() != before.get("sha256"):
            raise McpError("RECOVERY_CONFLICT", "恢复前镜像摘要不匹配", 409)
        records[identity] = {"kind": kind, "key": key, "path": path, "text": content.decode("utf-8")}
    analysis, _proposed, _identity = analyze(project_id, records, doc.revision(records), tool, args)
    if not analysis["ok"]:
        problem = analysis["issues"][0]
        raise McpError(problem["code"], problem["message"], 409)


def persist(manager, project_id, root, before, after, identity, expected, username, *, stage=None, job_id=""):
    record = after.get(identity) or before[identity]
    path = manager._resolve_inside(root, record["path"])
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != root.parent):
        raise McpError("UNSAFE_PATH", "本体路径不能为符号链接", 409)
    if revision(root) != expected:
        raise McpError("REVISION_CONFLICT", "工作区内容已更新", 409)
    busy = editing_issue(project_id, record["path"])
    if busy:
        raise McpError("PROJECT_EDITING_BUSY", busy["message"], 409,
                       **{key: busy[key] for key in ("entities", "scope_state", "changeset_id") if key in busy})
    # 经写入事务：原子写入、只提交这一个文件并带来源 trailer，失败时恢复写入前的内容（方案 C1）。
    # agent 已暂存的其他改动不会被带进这次提交（临时索引），所以不再因为有暂存改动就回「项目忙」（方案 C10）
    from ...kernel.writepath import ChangeTx, Origin

    with ChangeTx(
        manager, project_id, Origin("mcp", username, rule_change_job=job_id or None), summary=f"更新 {identity}",
    ) as tx:
        if stage:
            expected_target = (
                {"kind": "file", "sha256": hashlib.sha256(after[identity]["text"].encode()).hexdigest()}
                if identity in after else {"kind": "absent"}
            )
            stage("persisting", pending_revision=doc.revision(after), expected_target=expected_target)
        if identity in after:
            tx.write(record["path"], after[identity]["text"])
        else:
            tx.remove(record["path"])
        if stage:
            stage("committing")
        result = tx.commit(f"mcp: 更新 {identity}")
    from .. import audit
    audit.log(username, "MCP", f"/projects/{project_id}/ontology/{identity}")
    return result


def list_resources(records, kind, args, current):
    query = args.get("query", "").strip().casefold()
    sort, order = args.get("sort", "key"), args.get("order", "asc")
    if sort not in ("key", "title", "description", "relation_count"):
        raise McpError("INVALID_INPUT", "不支持的排序字段")
    values = [summary(r, records) for r in records.values() if r["kind"] == kind]
    values = [v for v in values if query in "\n".join(str(v.get(k, "")) for k in ("key", "title", "description")).casefold()]
    values.sort(key=lambda v: (v.get(sort, 0 if sort == "relation_count" else ""), v["key"]), reverse=order == "desc")
    context = {"kind": kind, "query": query, "sort": sort, "order": order}
    offset = 0
    if args.get("cursor"):
        try:
            raw = args["cursor"]
            cursor = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            if cursor["revision"] != current:
                raise McpError("CURSOR_REVISION_MISMATCH", "游标对应的版本已变化，请重新读取第一页", 409)
            if cursor["context"] != context:
                raise McpError("CURSOR_CONTEXT_MISMATCH", "游标与查询条件不匹配")
            offset = cursor["offset"]
            if type(offset) is not int or offset < 0:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise McpError("INVALID_CURSOR", "游标格式无效") from None
    limit = args.get("limit", 50)
    page = values[offset:offset + limit]
    cursor = None
    if offset + len(page) < len(values):
        cursor = base64.urlsafe_b64encode(json.dumps({"revision": current, "context": context,
                                                   "offset": offset + len(page)}).encode()).decode().rstrip("=")
    return {"revision": current, "items": page, "total": len(values), "next_cursor": cursor,
            "display": {"text": f"已返回 {len(page)}/{len(values)} 个本体元素"}}


def _artifact_tool(manager, project_id, name, args):
    """插件产物只读工具：不碰本体 revision，按产物索引读（结果上限见 kernel.artifacts.service）。"""
    from ...api import deps
    from ...kernel.artifacts import service as artifacts

    try:
        if name == "artifact_list":
            return artifacts.mcp_list(manager, project_id, args, page=deps.page, iso=deps.iso)
        return artifacts.mcp_get(manager, project_id, args, iso=deps.iso)
    except artifacts.ArtifactError as exc:
        code = {"artifact_type_unknown": "ARTIFACT_TYPE_UNKNOWN", "artifact_not_found": "RESOURCE_NOT_FOUND"}.get(
            exc.code, "INVALID_INPUT")
        raise McpError(code, str(exc), exc.status) from exc


def execute_pack_tool(manager, project_id, tool, args):
    """包声明的只读工具：固定在本包的一种产物类型上，list 列表、get 取一项（同 artifact_list / artifact_get 的上限）。"""
    validate_input(args, tool["inputSchema"])
    name = "artifact_list" if tool["mode"] == "list" else "artifact_get"
    return _artifact_tool(manager, project_id, name, {**args, "type": tool["artifact"]})


def execute(manager, project_id, name, args, username, token_id=""):
    if name not in TOOLS:
        raise McpError("MCP_TOOL_NOT_FOUND", "未知工具", 404)
    validate_input(args, TOOLS[name]["inputSchema"])
    if name == "list_project_versions":
        from .. import version_revert
        return version_revert.list_versions(manager, project_id, args.get("limit", 50), args.get("cursor", ""))
    if name == "preview_project_version_revert":
        from .. import version_revert
        return version_revert.preview_by_version(manager, project_id, args["target_version"], token_id, username)
    if name == "revert_project_version":
        raise McpError("ASYNC_TOOL_REQUIRED", "版本回退必须通过异步 MCP 调用")
    if name in ("artifact_list", "artifact_get"):
        return _artifact_tool(manager, project_id, name, args)
    from ...kernel import metamodel

    # 文档模型按本项目锁定版本的元模型解析（B3 合并遗留：原来一律用镜像版本）
    with metamodel.using(manager.project_root(project_id)):
        return _execute(manager, project_id, name, args, username)


def _execute(manager, project_id, name, args, username):
    # Shared with web writes, protects the revision check and persistence as one operation.
    with manager._project_lock(project_id):
        root = manager.project_root(project_id)
        records = doc.snapshot(root)
        current = doc.revision(records)
        requested = args.get("expected_revision") if TOOLS[name]["toolset"] == "change" else args.get("revision")
        if requested is not None and requested != current:
            raise McpError("REVISION_CONFLICT", "工作区内容已变化，请重新读取当前 revision", 409,
                           expected_revision=requested, actual_revision=current)
        if name.startswith("list_"):
            kind = "object" if name.endswith("objects") else "operation" if name.endswith("operations") else "rule"
            return list_resources(records, kind, args, current)
        if name.startswith("get_"):
            kind = name.split("_")[-1]
            key = doc.key(args[kind + "_id"], kind)
            record = records.get(kind + ":" + key)
            if record is None:
                raise McpError("RESOURCE_NOT_FOUND", "本体资源不存在", 404)
            return {"revision": current, kind + "_id": kind + ":" + key, kind: doc.public(record, records),
                    "display": {"text": "已读取 Onto 当前本体资源"}}
        analysis, proposed, identity = analyze(project_id, records, current, name, args)
        if name.startswith("validate_"):
            return analysis
        if not analysis["ok"]:
            raise McpError("SUBMISSION_BLOCKED", "修改未通过确定性检查", 422, **analysis)
        persist(manager, project_id, root, records, proposed, identity, current, username)
        kind = identity.split(":", 1)[0]
        return {"resource": analysis["resource"], kind: analysis.get("next_" + kind),
                "previous_revision": current, "revision": revision(root),
                "changed_paths": analysis["changed_paths"], "affected_resources": analysis["affected_resources"],
                "warnings": [], "historical_problem_count": analysis["historical_problem_count"],
                "display": {"text": "修改已保存到 Onto 工作区"}}


def execute_rule_change(manager, project_id, name, args, username, job_id, stage, lock_timeout, authorize=None):
    """Execute one asynchronous Rule mutation through the same validation and ChangeTx path as synchronous MCP."""
    if name not in ("create_ontology_rule", "update_ontology_rule", "delete_ontology_rule"):
        raise McpError("RULE_CHANGE_TOOL_NOT_ALLOWED", "异步规则修改不支持该工具")
    validate_input(args, TOOLS[name]["inputSchema"])
    from ...kernel import metamodel

    stage("waiting_project_lock")
    with manager._project_lock(project_id, timeout=lock_timeout):
        root = manager.project_root(project_id)
        with metamodel.using(root):
            stage("loading_snapshot")
            records = doc.snapshot(root)
            current = doc.revision(records)
            stage("validating", previous_revision=current)
            if authorize:
                authorize()
            requested = args.get("expected_revision")
            if requested is not None and requested != current:
                raise McpError(
                    "REVISION_CONFLICT", "工作区内容已变化，请重新读取当前 revision", 409,
                    expected_revision=requested, actual_revision=current,
                )
            analysis, proposed, identity = analyze(project_id, records, current, name, args)
            if not analysis["ok"]:
                raise McpError("SUBMISSION_BLOCKED", "修改未通过确定性检查", 422, **analysis)
            stage("validating", previous_revision=current, resource=analysis["resource"])
            result = persist(
                manager, project_id, root, records, proposed, identity, current, username,
                stage=stage, job_id=job_id,
            )
            kind = identity.split(":", 1)[0]
            return {
                "resource": analysis["resource"], kind: analysis.get("next_" + kind),
                "previous_revision": current, "revision": revision(root),
                "changed_paths": result.paths, "commit": result.commit,
                "affected_resources": analysis["affected_resources"], "warnings": [],
                "historical_problem_count": analysis["historical_problem_count"],
                "display": {"text": "规则修改已保存到 Onto 工作区"},
            }


async def execute_async(manager, project_id, name, args, username, token_id=""):
    """传输层的入口：确认版本回退要在事件循环里拿会话锁，其余工具放到线程里跑。"""
    if name != "revert_project_version":
        return await asyncio.to_thread(execute, manager, project_id, name, args, username, token_id)
    validate_input(args, TOOLS[name]["inputSchema"])
    if not args.get("confirm"):
        raise McpError("CONFIRMATION_REQUIRED", "必须明确确认执行版本回退")
    from .. import version_revert
    return await version_revert.apply_preview(manager, project_id, args["preview_id"], token_id, username)
