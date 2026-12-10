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
    outside = [rel for _status, rel in worktree.diff(root, main, tree)
               if rel.startswith(("ontology/", "ext/")) and not any(
                   fnmatch.fnmatchcase(rel, pattern) for pattern in allowed)]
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
    return {"errors": 0, "warnings": 0, "findings": []}
