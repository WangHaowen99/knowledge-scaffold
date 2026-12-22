"""文件与检索（API 契约 3.5）：F-01～F-08；报告（RP-01～RP-06，见 services/reports.py）。"""

from __future__ import annotations

import asyncio
import csv
import json
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Body, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from ..api import deps
from ..api.errors import ApiError
from ..kernel.metamodel import mm
from ..services import mainline, workspace_labels
from ..services.workspace.versions import version_source

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["files"])

TEXT_PREVIEW_BYTES = 512 * 1024
FILE_WRITE_BYTES = 4 * 1024 * 1024
SUMMARY_MAX = 80
# 受保护目录：不能经通用文件接口读写（契约 2.3 path_forbidden）
PROTECTED_TOP = {".git", ".claude", ".onto", ".ontology-state", ".onto-web.json", ".imported-package"}
SEARCH_SUFFIXES = (".md", ".txt", ".py", ".sql", ".mmd", ".yaml", ".yml", ".csv")
SEARCH_GROUPS = ("entries", "materials", "reports", "knowledge", "artifacts")
ENTRY_DIRS = tuple(directory for _kind, directory, _glob in mm.kind_dirs())
HTML_HEADERS = {
    "Content-Security-Policy": "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'",
    "X-Content-Type-Options": "nosniff",
}
QUERY_KIND_ARGS = {
    "used_by": lambda term: [["--used-by", term]],
    "orphans": lambda term: [["--orphans"]],
    "search": lambda term: [["--search", term]],
    "unused": lambda term: [["--unused-objects"], ["--unused-actions"]],
    "dangling": lambda term: [["--dangling"]],
    "knowledge": lambda term: [["--knowledge", term]],
}


def _guard_path(path: str) -> str:
    rel = (path or "").strip().lstrip("/")
    if not rel:
        raise ApiError("invalid_argument", "要指定 path", 400, {"fields": {"path": "required"}})
    if "\x00" in rel:
        raise ApiError("invalid_argument", "path 不合法", 400, {"fields": {"path": "pattern"}})
    # 先规范化再判：`ontology/../.git/config`、`./.git/config` 这类写法不能绕过受保护目录
    parts = [part for part in rel.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts or ".." in parts or parts[0] in PROTECTED_TOP:
        raise ApiError("path_forbidden", "该路径不允许访问", 403, {"path": rel})
    return "/".join(parts)


def worktree_file(root: Path, rel: str) -> Path:
    """工作区里的一个文件（已过 _guard_path）：解析后不能出工作区（_resolve_inside），也不能落进受保护目录
    （根内的符号链接指到 .git、.onto 等）。"""
    target = deps.workspaces._resolve_inside(root, rel)
    resolved = target.relative_to(root.resolve()).parts
    if resolved and resolved[0] in PROTECTED_TOP:
        raise ApiError("path_forbidden", "该路径不允许访问", 403, {"path": rel})
    return target


def _target(project_id: str, request: Request, path: str) -> tuple[Path, Path, str]:
    root = deps.require_owner(project_id, request)
    rel = _guard_path(path)
    target = worktree_file(root, rel)
    if not target.is_file():
        raise ApiError("file_not_found", "文件不存在", 404, {"path": rel})
    return root, target, rel


def last_change(root: Path, rel: str) -> dict | None:
    """文件最近一次提交：版本号、来源与时间（契约 F-02 last_change）。"""
    out = mainline._git(root, "log", "-1", "--format=%H%x1f%ct%x1f%s", "--", rel)
    parts = out.split("\x1f")
    if len(parts) != 3:
        return None
    commit, ts, subject = parts
    return {
        "commit": commit,
        "version_label": mainline.label(mainline.count(root, commit)),
        "source": version_source(subject),
        "at": deps.iso(int(ts)) if ts.isdigit() else None,
    }


# ---- F-01 文件树 ----


def _subtree(nodes: list[dict], root: str) -> list[dict]:
    parts = [part for part in root.strip("/").split("/") if part]
    for part in parts:
        node = next((item for item in nodes if item["type"] == "dir" and item["name"] == part), None)
        if node is None:
            return []
        nodes = node.get("children") or []
    return nodes


@router.get("/files/tree")
def file_tree(project_id: str, request: Request, root: str = ""):
    """只读：跳过 .git、工具状态、运行期文件、以 . 开头的条目和符号链接，不再刷新索引或提交。"""
    deps.require_owner(project_id, request)
    tree = deps.workspaces.file_tree(project_id)
    return {"tree": _subtree(tree, root) if root else tree}


# ---- F-02 读、F-03 写 ----


@router.get("/files/content")
def read_file(project_id: str, request: Request, path: str = ""):
    root = deps.require_owner(project_id, request)
    rel = _guard_path(path)
    worktree_file(root, rel)  # 根内的符号链接指到受保护目录（.git 等）也不读
    data = deps.workspaces.read_file(project_id, rel, TEXT_PREVIEW_BYTES)
    from ..api.compat import entry_id_for_path
    from ..kernel.changesets import service as changesets

    scope = changesets.scope_lock(deps.workspaces, project_id)
    entry = entry_id_for_path(rel, project_id)
    locked = changesets.locked(scope, entry=entry if ":" in entry else None, path=rel)
    return {**data, "last_change": last_change(root, rel), "lock": scope if locked else None}


@router.get("/files/segment")
def read_file_segment(
    project_id: str, request: Request, path: str = "", offset: int = 0,
    start_line: int = 0, expected_revision: str = "",
):
    root = deps.require_owner(project_id, request)
    rel = _guard_path(path)
    worktree_file(root, rel)
    return deps.workspaces.read_sql_segment(
        project_id, rel, offset=offset, start_line=start_line, expected_revision=expected_revision,
    )


@router.delete("/files/content")
def delete_file(project_id: str, request: Request, path: str = "", expected_revision: str = ""):
    root = deps.require_writable(project_id, request)
    rel = _guard_path(path)
    worktree_file(root, rel)
    return deps.workspaces.delete_file(
        project_id, rel, author=deps.username(request), expected_revision=expected_revision,
    )


@router.put("/files/content")
def write_file(project_id: str, request: Request, body: dict = Body(...)):
    """经写入路径保存为一个版本；写 .py 脚本时先只编译检查契约（硬伤回 check_rejected），再同步脚本描述符。"""
    root = deps.require_writable(project_id, request)
    rel = _guard_path(str(body.get("path") or ""))
    content = body.get("content")
    if not isinstance(content, str):
        raise ApiError("invalid_argument", "content 必须是字符串", 400, {"fields": {"content": "string"}})
    if len(content.encode("utf-8")) > FILE_WRITE_BYTES:
        raise ApiError("payload_too_large", "文件内容超过 4 MiB", 413, {"limit_bytes": FILE_WRITE_BYTES})
    # 原文编辑器仍走文件保存接口；已有草稿时旧客户端也不能跳过草稿保护。
    from ..services import studio as studio_service
    from .studio import require_draft_tag

    with deps.workspaces._project_lock(project_id):
        if studio_service.get_draft(project_id, rel) or "expected_draft_update_tag" in body:
            require_draft_tag(project_id, rel, body)
        saved = deps.workspaces.write_file(
            project_id, rel, content, base_revision=str(body.get("base_revision") or ""),
            author=deps.username(request), summary=str(body.get("summary") or "")[:SUMMARY_MAX],
        )
        if "expected_draft_update_tag" in body:
            studio_service.discard_draft(project_id, rel, deps.actor(request))
    return {
        "path": rel,
        "size": saved["size"],
        "revision": saved["revision"],
        "commit": saved["commit"] or mainline.state(root)["head"],
        "version_label": mainline.state(root)["version_label"],
        # 脚本保存的提示（注释里的 TODO/FIXME、输出未验证等），带文件与行列；其他文件为空
        "warnings": saved.get("warnings", []),
    }


# ---- F-04 原文件、F-05 表格预览、F-06 历史版本 ----


@router.get("/files/raw")
def raw_file(project_id: str, request: Request, path: str = "", download: bool = False):
    _root, target, rel = _target(project_id, request, path)
    headers = dict(HTML_HEADERS) if target.suffix.lower() in (".html", ".htm") else {}
    if download:
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(target.name)}"
    return FileResponse(target, headers=headers)


# ---- 多文件打包下载 ----

_ZIP_SEGMENT_MAX = 100
_ZIP_BAD_CHARS = set('\\:*?"<>|')


def _zip_segment_ok(segment: str) -> bool:
    return (0 < len(segment) <= _ZIP_SEGMENT_MAX and segment not in (".", "..") and not segment.endswith((".", " "))
            and not any(ch in _ZIP_BAD_CHARS or ord(ch) < 32 for ch in segment))


def _zip_path(value, field: str) -> str:
    """zip 里的相对路径，每段合法，不限制目录层数。"""
    parts = value.split("/") if isinstance(value, str) else []
    if not parts or not all(_zip_segment_ok(part) for part in parts):
        raise ApiError("invalid_argument", f"{field} 不是合法的 zip 内路径", 400, {"fields": {field: "pattern"}})
    return "/".join(parts)


@router.post("/files/download")
async def download_files(project_id: str, request: Request):
    """多文件打包下载：把指定的几份 ontology/ 下的文件打成一个 zip（读当前项目工作区）。全有或全无：缺文件时回 404 并列出缺的路径。"""
    root = deps.require_owner(project_id, request)
    body = await deps.json_body(request, limit=None)
    body["name"] = body.get("name") or f"{deps.workspaces._read_meta(root).get('name') or project_id}-文档"
    return await download_bundle(root, body)


async def download_bundle(root: Path, body: dict):
    """宿主与文件接口共用的完整 ZIP 下载；目录安全校验与业务数量无关。"""
    from ..kernel.artifacts.index import inside_no_links
    from ..services.version_views import ZIP_SPOOL_BYTES

    items = body.get("items")
    if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
        raise ApiError("invalid_argument", "要给 items", 400, {"fields": {"items": "required"}})
    name = body.get("name") or "文档"
    name = _zip_path(str(name), "name")
    if "/" in name:
        raise ApiError("invalid_argument", "name 不是合法的文件名", 400, {"fields": {"name": "pattern"}})
    name = name if name.lower().endswith(".zip") else f"{name}.zip"
    entries, missing, seen = [], [], set()
    for item in items:
        rel = _guard_path(str(item.get("path") or ""))
        if not rel.startswith("ontology/"):
            raise ApiError("invalid_argument", "只能下载 ontology/ 下的文件", 400, {"fields": {"items": "scope"}})
        arcname = _zip_path(item.get("as") or Path(rel).name, "as")
        if arcname in seen:
            raise ApiError("invalid_argument", f"zip 里的路径重复：{arcname}", 400, {"fields": {"as": "duplicate"}})
        seen.add(arcname)
        target = inside_no_links(root, rel)
        if target is None or not target.is_file():
            missing.append(rel)
            continue
        entries.append((target, arcname))
    if missing:
        raise ApiError("file_not_found", "有文件不存在", 404, {"paths": missing[:50], "total": len(missing)})

    def build():
        out = tempfile.SpooledTemporaryFile(max_size=ZIP_SPOOL_BYTES)
        try:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
                for target, arcname in entries:
                    archive.write(target, arcname)
        except BaseException:
            out.close()
            raise
        out.seek(0)
        return out

    archive = await asyncio.to_thread(build)

    def chunks():
        with archive:
            for chunk in iter(lambda: archive.read(1024 * 1024), b""):
                yield chunk

    return StreamingResponse(chunks(), media_type="application/zip",
                             headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


def _csv_preview(target: Path) -> dict:
    from ..services import excel_preview

    rows, truncated, total = [], False, 0
    with open(target, encoding="utf-8-sig", errors="replace", newline="") as stream:
        for row in csv.reader(stream):
            total += 1
            if len(rows) >= excel_preview.MAX_ROWS:
                truncated = True
                continue
            rows.append([cell for cell in row[: excel_preview.MAX_COLS]])
            truncated = truncated or len(row) > excel_preview.MAX_COLS
    sheet = {"name": target.stem, "rows": rows, "merges": [], "total_rows": total, "truncated": truncated}
    return {"format": "csv", "sheets": [sheet], "sheet_truncated": False}


@router.get("/files/table-preview")
def table_preview(project_id: str, request: Request, path: str = "", sheet: str = ""):
    from ..services import excel_preview

    _root, target, _rel = _target(project_id, request, path)
    suffix = target.suffix.lower()
    if suffix == ".csv":
        return _csv_preview(target)
    if suffix not in (".xlsx", ".xlsm"):
        raise ApiError("unsupported_media_type", "只支持 xlsx、xlsm、csv 预览；xls 请转存后上传", 415,
                       {"allowed": [".xlsx", ".xlsm", ".csv"]})
    try:
        data = excel_preview.preview(target)
    except excel_preview.ExcelPreviewError as exc:
        code = "preview_unavailable" if exc.status == 501 else "unsupported_media_type"
        raise ApiError(code, str(exc), exc.status, {"reason": str(exc)} if exc.status == 501 else None) from exc
    sheets = data["sheets"]
    if sheet:
        sheets = [item for item in sheets if item["name"] == sheet]
    return {"format": "xlsx", "sheets": sheets, "sheet_truncated": data["sheet_truncated"]}


@router.get("/files/at")
def file_at(project_id: str, request: Request, commit: str = "", path: str = ""):
    root = deps.require_owner(project_id, request)
    rel = _guard_path(path)
    data = deps.workspaces.file_at_revision(project_id, commit, rel, TEXT_PREVIEW_BYTES)
    return {
        "path": data["path"],
        "commit": data["commit"],
        "version_label": mainline.label(mainline.count(root, data["commit"])),
        "content": data["content"],
        "truncated": data["truncated"],
    }


# ---- F-07 全局搜索 ----


def _group_of(rel: str) -> str | None:
    if rel.startswith("ontology/scripts/") and rel.lower().endswith(".sql"):
        return "artifacts"
    if any(rel.startswith(f"{directory}/") for directory in ENTRY_DIRS):
        return "entries"
    if rel.startswith("resource/"):
        return "materials"
    if rel.startswith(("reports/", "research/")):
        return "reports"
    if rel.startswith("knowledge/"):
        return "knowledge"
    if rel.startswith("ext/"):
        return "artifacts"
    return None


def _hit_target(group: str, rel: str, project_id: str | None = None) -> tuple[dict, str, str]:
    from ..api.compat import entry_id_for_path

    stem = Path(rel).stem
    if group == "entries":
        entry = entry_id_for_path(rel, project_id)
        kind = entry.split(":", 1)[0]
        return {"kind": kind, "id": entry, "key": stem, "name": stem}, "studio-table", stem
    if group == "materials":
        return {"kind": "material", "path": rel}, "resources", Path(rel).name
    if group == "reports":
        from ..services import reports

        return {"kind": "report", "report_id": reports.id_of(rel)}, "reports", stem
    if group == "knowledge":
        return {"kind": "knowledge", "id": stem}, "knowledge", stem
    return {"type": "unknown", "key": stem, "title": stem}, "artifacts", stem


@router.get("/search")
def search(project_id: str, request: Request, q: str = "", groups: str = "", limit: int = 10):
    """条目、资料（文本类）、报告、知识条目的全文检索，不区分大小写；每组最多 limit 条。

    资料只搜文本类文件，docx、pdf 等要经文件提供方抽取（方案 E14，P3）后才进搜索。
    """
    root = deps.require_owner(project_id, request)
    query = (q or "").strip()
    if not 1 <= len(query) <= 200:
        raise ApiError("invalid_argument", "q 须为 1–200 个字符", 400, {"fields": {"q": "length"}})
    wanted = [group for group in (groups.split(",") if groups else SEARCH_GROUPS) if group in SEARCH_GROUPS]
    limit = max(1, min(int(limit or 10), 50))
    needle = query.lower()
    found: dict[str, list[dict]] = {group: [] for group in wanted}
    totals = {group: 0 for group in wanted}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.suffix.lower() not in SEARCH_SUFFIXES:
            continue
        rel = path.relative_to(root).as_posix()
        group = _group_of(rel)
        if group not in found or rel.endswith("/index.md"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lines = [(number, line) for number, line in enumerate(text.splitlines(), 1) if needle in line.lower()]
        if not lines and needle not in path.stem.lower():
            continue
        totals[group] += 1
        if len(found[group]) < limit:
            target, page, title = _hit_target(group, rel, project_id)
            snippet = (lines[0][1].strip() if lines else title)[:160]
            params = {}
            if group == "materials":
                params = {"path": rel}
                if lines:
                    anchor = f"file:{quote(rel, safe='/')}#L{lines[0][0]}"
                    target = {**target, "anchor": anchor, "line": lines[0][0]}
                    params = {"anchor": anchor}
            elif group == "entries":
                params = {"entry": target.get("id")}
            elif group == "artifacts" and rel.lower().endswith(".sql"):
                page = "scripts"
                params = {"tab": "sql", "path": rel}
                target = {"kind": "file", "path": rel}
            elif group == "reports":
                params = {"report": target.get("report_id")}
            found.setdefault(group, []).append({"group": group, "title": title, "snippet": snippet, "target": target,
                                 "page": page, "params": params})
    result_groups = [{"group": group, "total": totals[group], "items": found[group]} for group in wanted]
    referenced = sum(1 for hit in found.get("entries", []) if hit["title"].lower() != needle)
    return {
        "q": query,
        "groups": result_groups,
        "term_summary": [{
            "term": query,
            "by_group": {group: totals.get(group, 0) for group in SEARCH_GROUPS},
            "referenced_by": referenced,
        }],
    }


# ---- F-08 引用查询 ----


@router.get("/query")
def reverse_query(project_id: str, request: Request, kind: str = "", term: str = ""):
    """六种反查：跑内核资产里的确定性脚本（不跑工作区里可被改写的副本，方案 D19），返回 markdown。"""
    from ..services.script_env import minimal_env

    root = deps.require_owner(project_id, request)
    if kind not in QUERY_KIND_ARGS:
        raise ApiError("invalid_argument", f"kind 必须是 {sorted(QUERY_KIND_ARGS)} 之一", 400, {"fields": {"kind": "enum"}})
    if kind in ("used_by", "search", "knowledge") and not term.strip():
        raise ApiError("invalid_argument", "该反查类型需要提供 term 参数", 400, {"fields": {"term": "required"}})
    from ..services.packs.assembler import trusted_script

    script = trusted_script(root, "query.py", deps.workspaces.assets_dir)
    if not script.is_file():
        raise ApiError("service_unavailable", "查询脚本不存在（资产未挂载）", 503, {"dependency": "assets"})
    outputs = []
    for args in QUERY_KIND_ARGS[kind](term.strip()):
        result = subprocess.run(  # NOSONAR(S4721) 固定参数列表跑受信的查询脚本，不经 shell
            ["python3", str(script), *args], cwd=root, capture_output=True, text=True, timeout=30, env=minimal_env(),
        )
        outputs.append(result.stdout if result.returncode == 0 else f"查询失败：{result.stderr[:200]}")
    return {"markdown": "\n\n".join(outputs)}


# ---- 报告（RP-01～RP-06）：reports/ 下的检查报告、research/ 下的资料分析报告、内核算的链接检查 ----

ITEM_STATUSES = ("expert", "fixing", "pending", "fixed", "skipped")


def _report_call(func, *args, **kwargs):
    from ..services import reports

    try:
        return func(*args, **kwargs)
    except reports.ReportError as exc:
        raise ApiError(exc.code, str(exc), exc.status, exc.details) from exc


@router.get("/reports")
def report_list(project_id: str, request: Request, type: str = "", cursor: str = "", limit: int = 0):
    """RP-01：新的在前；type 可多值（逗号分隔）。"""
    from ..services import reports

    deps.require_owner(project_id, request)
    types = [item for item in type.split(",") if item]
    rows = reports.listing(deps.workspaces, project_id, types)
    page = deps.page(rows, cursor, limit, {"type": sorted(types)}, default=50)
    return {"items": page["items"], "next_cursor": page["next_cursor"]}


@router.post("/reports/recheck")
async def report_recheck(project_id: str, request: Request):
    """RP-06：链接检查同步算（200 {report}），其余发校验命令（202 {command_task}）。"""
    from ..services import reports
    from . import sessions as session_routes

    root = deps.require_writable(project_id, request)
    body = await deps.json_body(request)
    kind = str(body.get("kind") or "")
    mode = str(body.get("mode") or "regression")
    if kind not in (*reports.RECHECK_COMMANDS, "link"):
        raise ApiError("invalid_argument", "kind 只能是 rule、semantic、link、coverage、diagram", 400,
                       {"fields": {"kind": "enum"}})
    if mode not in ("regression", "full"):
        raise ApiError("invalid_argument", "mode 只能是 regression 或 full", 400, {"fields": {"mode": "enum"}})
    if kind == "link":
        return {"report": _report_call(reports.link_check, deps.workspaces, project_id)}
    payload = {"command": reports.RECHECK_COMMANDS[kind], "origin": {"page": "reports", "label": "重新校验"},
               "text": "只查改动" if mode == "regression" else "", "conversation_id": "-"}
    response = await session_routes.dispatch_command(project_id, root, request, payload)
    return JSONResponse(status_code=202, content={"command_task": json.loads(response.body)["task"]})


@router.get("/reports/{report_id:path}/items")
def report_items(project_id: str, report_id: str, request: Request, status: str = "", level: str = "",
                 cursor: str = "", limit: int = 0):
    """RP-03：counts 按全部条目算，不受筛选影响。"""
    from ..services import reports

    deps.require_owner(project_id, request)
    if status and status not in ITEM_STATUSES:
        raise ApiError("invalid_argument", "status 取值不对", 400, {"fields": {"status": "enum"}})
    if level and level not in ("error", "warning"):
        raise ApiError("invalid_argument", "level 只能是 error 或 warning", 400, {"fields": {"level": "enum"}})
    items = _report_call(reports.all_items, deps.workspaces, project_id, report_id)
    counts = {
        "error": sum(1 for item in items if item["level"] == "error"),
        "warning": sum(1 for item in items if item["level"] == "warning"),
        "fixed": sum(1 for item in items if item["status"] == "fixed"),
        "skipped": sum(1 for item in items if item["status"] == "skipped"),
    }
    picked = [item for item in items if (not status or item["status"] == status) and (not level or item["level"] == level)]
    page = deps.page(picked, cursor, limit, {"report": report_id, "status": status, "level": level}, default=100)
    return {"items": page["items"], "next_cursor": page["next_cursor"], "counts": counts}


@router.get("/reports/{report_id:path}/raw")
def report_raw(project_id: str, report_id: str, request: Request):
    """RP-04：报告原文。"""
    from ..services import reports

    deps.require_owner(project_id, request)
    return _report_call(reports.raw, deps.workspaces, project_id, report_id)


@router.post("/reports/{report_id:path}/fix")
async def report_fix(project_id: str, report_id: str, request: Request):
    """RP-05：把还没修复的条目发给助手（同 S-20，发校验命令并带上条目）；不传 item_ids 是全部未修复的。"""
    root = deps.require_writable(project_id, request)
    body = await deps.json_body(request)
    return await dispatch_report_fix(project_id, report_id, request, body, root)


async def dispatch_report_fix(project_id: str, report_id: str, request: Request, body: dict, root: Path,
                              *, origin_page: str = "reports"):
    from ..services import reports
    from . import sessions as session_routes

    wanted = body.get("item_ids")
    if wanted is not None and (not isinstance(wanted, list) or not all(isinstance(item, str) for item in wanted)):
        raise ApiError("invalid_argument", "item_ids 要是文字列表", 400, {"fields": {"item_ids": "list"}})
    items = _report_call(reports.all_items, deps.workspaces, project_id, report_id)
    targets = []
    for item in items:
        if item["status"] == "fixed":
            continue
        if wanted is None:
            if item["status"] == "skipped":
                continue
        elif item["id"] not in wanted:
            continue
        targets.append(item)
    if not targets:
        raise ApiError("invalid_argument", "没有要修复的条目", 400, {"fields": {"item_ids": "fixed"}})
    rel = reports.rel_of(report_id) if report_id != reports.LINK_ID else "链接检查报告"
    lines = "\n".join(f"{n}. {item['code'] + ' ' if item['code'] else ''}{item['text']}" for n, item in enumerate(targets, 1))
    shown = rel if report_id == reports.LINK_ID else workspace_labels.path_label(rel) or "检查报告"
    from ..kernel.artifacts import index as artifact_index
    from ..kernel.artifacts import registry as artifact_registry
    from ..services import project_events

    locations = [item.get("location") or {} for item in targets]
    if report_id != reports.LINK_ID and any(not (location.get("targets") or location.get("target"))
                                            for location in locations):
        # Never guess replacements or repair just the located subset of an old report.
        scope = {"base": mainline.state(root)["head"], "paths": [], "report": rel,
                 "item_ids": [item["id"] for item in targets], "mode": "report_review"}
        payload = {"command": "/ontology-validate", "origin": {"page": origin_page, "label": "复核历史报告"},
                   "text": f"复核历史报告 {rel} 的这些问题：\n{lines}\n"
                           "部分引用已无法定位到当前条目。只读核对原始引用和当前文件；不恢复已删除条目，不猜测替代目标。"
                           "必须更新原报告的已选问题，保留小节标题与原问题正文：已失效的把 [ ] 改成 ⏭️，"
                           "追加（复核：已失效；原因：具体依据）；仍无法判断的保留 [ ]，追加（复核：仍待处理；原因：缺少的依据）。"
                           "不能只新增复核报告就声称完成；有效问题可另写复核报告。"
                           "不修改本体、蓝图或其他项目文件，不进入全量校验与自动修复。",
                   "display_text": f"复核{shown}中的历史问题；部分引用已变化，本轮只更新报告，等待查看并应用。",
                   "conversation_id": "-", "_repair_scope": scope}
        return await session_routes.dispatch_command(project_id, root, request, payload)

    paths = []
    for item in targets:
        location = item.get("location") or {}
        entries = location.get("targets", [location["target"]] if location.get("target") else [])
        if not entries:
            raise ApiError("repair_target_missing", "部分问题没有可核对的目标条目，请先定位并选择具体条目", 409)
        for target in entries:
            path = artifact_index.entity_path(root, target.get("kind", ""), target.get("key", ""))
            if path is None or artifact_index.inside_no_links(root, path.relative_to(root).as_posix()) is None:
                raise ApiError("repair_target_missing", "部分问题没有可核对的目标条目，请先定位并选择具体条目", 409)
            paths.append(path.relative_to(root).as_posix())
            if target.get("kind") == "operation" and target.get("key") in reports.scenario_names(item["text"]):
                scenario = artifact_registry.get_type(deps.workspaces, root, "trace.scenario")
                if scenario is not None:
                    scenario_path = artifact_index.inside_no_links(root, scenario.path_for(target["key"]))
                    if scenario_path is not None and scenario_path.is_file():
                        paths.append(scenario_path.relative_to(root).as_posix())
    scope = {"base": mainline.state(root)["head"], "paths": sorted(set(paths)),
             "report": rel, "item_ids": [item["id"] for item in targets]}
    payload = {"command": "/ontology-validate", "origin": {"page": origin_page, "label": "发给助手"},
               "text": f"修复报告 {rel} 里的这些条目，改完重新检查：\n{lines}", "conversation_id": "-",
               "display_text": f"修复{shown}里的这些条目，改完重新检查：\n{lines}"}
    # Scope is resolved from server-side report items, never accepted from the request body.
    payload["_repair_scope"] = scope
    payload["text"] += "\n仅修改以下选定条目，其他条目保持原样；如需联动请停止并说明：\n" + "\n".join(
        ref["name"] for ref in project_events.entry_refs(root, scope["paths"]))
    return await session_routes.dispatch_command(project_id, root, request, payload)


@router.get("/reports/{report_id:path}")
def report_detail(project_id: str, report_id: str, request: Request):
    """RP-02：契约 7.10 Report；资料分析报告的 extras 是资料读取结果（MaterialMap 的摘要）。"""
    from ..services import reports

    deps.require_owner(project_id, request)
    return _report_call(reports.detail, deps.workspaces, project_id, report_id)
