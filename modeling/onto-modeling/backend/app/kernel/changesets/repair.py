"""Report repairs remain candidates until reviewed; their resource scope is server-owned."""

from pathlib import Path
import fnmatch

from . import worktree
from ...services.workspace.errors import WorkspaceError


def check_scripts(root: Path, main: str, tree: str) -> None:
    """Reject the entire candidate before writing if a changed Python file cannot compile."""
    errors = []
    for status, rel in worktree.diff(root, main, tree):
        if status == "D" or not rel.startswith("ontology/") or not rel.endswith(".py"):
            continue
        data = worktree.read_blob(root, tree, rel)
        if data is None:
            continue
        try:
            compile(data, rel, "exec")
        except (SyntaxError, ValueError) as exc:
            errors.append({"code": "script_syntax", "level": "error", "path": rel,
                           "message": f"脚本语法错误（第 {getattr(exc, 'lineno', None) or 1} 行）"})
    if errors:
        raise WorkspaceError("候选包含语法错误的脚本，整批修改未应用", 422, "check_rejected", {"findings": errors})


def check_scope(root: Path, record: dict, main: str, tree: str) -> None:
    scope = record.get("repair_scope")
    if not scope:
        return
    if main != scope["base"]:
        raise WorkspaceError("修复依据的版本已变化，请放弃旧候选并重新诊断", 409, "head_moved")
    allowed = set(scope["paths"])
    indexes = {(Path(path).parent / "index.md").as_posix() for path in allowed}
    extra = []
    for status, rel in worktree.diff(root, main, tree):
        if scope.get("mode") == "report_review" and status == "D":
            extra.append(rel)
            continue
        permitted_entry = rel in allowed or rel in indexes
        if permitted_entry or rel == scope['report'] or rel == 'reports/index.md':
            continue
        if status == "A" and rel.startswith("reports/") and rel.endswith(".md"):
            continue
        extra.append(rel)
    if extra:
        raise WorkspaceError("修复超出了选定的资源范围，候选未应用", 422, "repair_scope_exceeded", {"paths": extra})


def check_command_scope(root: Path, record: dict, main: str, tree: str) -> None:
    """Enforce the host-captured node scope even if an agent bypasses its tool guard."""
    scopes = record.get("execution_scopes")
    if not isinstance(scopes, dict) or not scopes:
        return
    allowed = [str(p).replace("**", "*") for patterns in scopes.values() for p in patterns]
    outside = []
    for _status, rel in worktree.diff(root, main, tree):
        if not rel.startswith(("ontology/", "ext/")):
            continue
        if any(fnmatch.fnmatchcase(rel, pattern) for pattern in allowed):
            continue
        outside.append(rel)
    if outside:
        raise WorkspaceError("本轮修改超出了当前命令范围，未应用到主线", 422, "check_rejected",
                             {"findings": [{"code": "command_scope_exceeded", "level": "error", "path": p,
                                            "message": "请使用负责该内容的命令明确发起修复"}
                                           for p in outside[:100]]})


def full_checks(root: Path, tree: str) -> dict:
    """A repair must pass the whole candidate, including pre-existing errors."""
    from . import gates

    findings = [gates.finding(item) for item in gates.run(root, tree)]
    return {"errors": sum(x["level"] == "error" for x in findings),
            "warnings": sum(x["level"] == "warning" for x in findings), "findings": findings}


def candidate_checks(root: Path, record: dict, tree: str) -> dict:
    """Report-only review changes no ontology; check its scope instead of unrelated existing defects."""
    scope = record.get("repair_scope") or {}
    if scope.get("mode") != "report_review":
        return full_checks(root, tree)
    check_scope(root, record, worktree.rev(root), tree)
    if worktree.read_blob(root, tree, scope["report"]) is None:
        raise WorkspaceError("复核必须保留原报告，候选未应用", 422, "repair_scope_exceeded")
    _check_review_outcomes(root, scope, tree)
    return {"errors": 0, "warnings": 0, "findings": []}


def _check_review_outcomes(root: Path, scope: dict, tree: str) -> None:
    """A new review report cannot replace explicit outcomes on the selected source findings."""
    from ...services import report_items, reports

    before = worktree.read_blob(root, scope["base"], scope["report"]) or b""
    after = worktree.read_blob(root, tree, scope["report"]) or b""
    if max(len(before), len(after)) > reports.TEXT_BYTES:
        raise WorkspaceError("报告过长，无法完整核对复核范围，请拆分后重新复核", 422, "report_review_too_large")
    original = report_items.parse(before.decode("utf-8", errors="replace"), full_text=True)["items"]
    reviewed = report_items.parse(after.decode("utf-8", errors="replace"), full_text=True)["items"]
    selected = {str(value) for value in scope.get("item_ids") or []}
    missing = sorted(selected - {str(item["id"]) for item in original})
    changed = []
    remaining = list(reviewed)
    for item in original:
        if str(item["id"]) not in selected:
            unchanged = None
            for entry in remaining:
                if entry["group"] == item["group"] and entry["text"] == item["text"]:
                    unchanged = entry
                    break
            if unchanged is None:
                changed.append(str(item["id"]))
            else:
                remaining.remove(unchanged)
            continue
        _status, text = reports._status_of(item["text"])
        matched = False
        for outcome in remaining:
            status, content = reports._status_of(outcome["text"])
            if outcome["group"] != item["group"] or not content.startswith(text):
                continue
            note = content[len(text):]
            conclusion = note.split("复核：", 1)[1] if "复核：" in note else ""
            reason = conclusion.split("原因：", 1)[1].strip("（）() 。；;\t\r\n") if "原因：" in conclusion else ""
            consistent = ((status in reports.HANDLED and conclusion.startswith("已失效；"))
                          or (status == "pending" and conclusion.startswith("仍待处理；")))
            if reason and consistent:
                matched = True
                remaining.remove(outcome)
                break
        if not matched:
            missing.append(str(item["id"]))
    if changed or remaining:
        raise WorkspaceError("复核修改了未选中的原报告问题，候选未应用", 422,
                             "repair_scope_exceeded", {"item_ids": changed})
    if missing:
        raise WorkspaceError("原报告的已选问题尚未逐项写回复核状态；仅新增复核报告不能清除待处理，候选未应用",
                             422, "report_review_incomplete", {"item_ids": missing})
