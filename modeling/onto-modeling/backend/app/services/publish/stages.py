"""发布前必须完成的建模阶段（与 develop 的 PUBLISH_REQUIRED_STAGES 同一规则，ADR-0098；M-01 升级质量检查）。

四个阶段：资料分析、对象提取、操作提取（新目录或旧的 logic 目录）、质量检查。
前三阶段在目录里有一个可见文件就算完成（index.md、隐藏文件和符号链接都不算；资料分析验收未通过且未提取对象时不算完成）。
质量检查（validate）要求最近一次规则检查（.ontology-state/publish-check.json）通过，且检查时的 content_revision 等于当前值。
网页发布、API 与 MCP 都不能绕过；前端按同一规则即时提示（publishCheckModel 的 stageNote）。
"""

from __future__ import annotations

import os
from pathlib import Path

from ..workspace.core import _research_review_for
from ..workspace.errors import WorkspaceError

PUBLISH_REQUIRED_STAGES = (
    ("research", "资料分析", ("research",)),
    ("object", "对象提取", ("ontology/object",)),
    ("operation", "操作提取", ("ontology/operation", "ontology/logic")),
    ("validate", "质量检查", ("reports",)),
)
CODE = "modeling_stages_incomplete"


def _dir_has_entries(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    return any(entry for entry in directory.iterdir() if not entry.name.startswith(".") and entry.name.lower() != "index.md")


def _stage_has_visible_file(root: Path, rel_paths: tuple[str, ...]) -> bool:
    """与前端文件树的阶段探针同口径：除目录索引外的可见文件，不跟符号链接。"""
    for rel_path in rel_paths:
        directory = root / rel_path
        if not directory.is_dir() or directory.is_symlink():
            continue
        for current, dirs, files in os.walk(directory, followlinks=False):
            current_path = Path(current)
            dirs[:] = [name for name in dirs if not name.startswith(".") and not (current_path / name).is_symlink()]
            for name in files:
                path = current_path / name
                if not name.startswith(".") and name.lower() != "index.md" and not path.is_symlink():
                    return True
    return False


def _research_blocking(root: Path) -> bool:
    from ..packs import contracts

    if contracts.default().load("blueprint").goal_pending(root):
        return True
    review_module = _research_review_for(root)
    review = review_module.review_status(root)
    return (
        review["status"] in (review_module.PENDING, review_module.FAILED, review_module.UNVERIFIABLE)
        and not _dir_has_entries(root / "ontology" / "object")
    )


def _pending_validation_reports(root: Path) -> dict | None:
    """与工作台 /flow（flow/inbox._reports）同口径：reports/ 下仍有未处理 `[ ]` 条目时质量检查不算完成。"""
    from ..flow.inbox import _reports
    from ..reports import id_of

    pending = _reports(root)
    issue_count = sum(item["_extra"]["pending"] for item in pending)
    if not issue_count:
        return None
    rel = pending[0]["_extra"]["path"]
    return {
        "report_count": len(pending),
        "issue_count": issue_count,
        "report_id": id_of(rel),
        "path": rel,
    }


def readiness(manager, project_id: str) -> dict:
    """四个必经阶段各自是否完成，与缺的阶段。"""
    root = manager.project_root(project_id)
    research_blocking = _research_blocking(root)
    inherited_research = False
    if not _stage_has_visible_file(root, ("research",)):
        from ..dependencies.research import inherited_analysis

        inherited_research = inherited_analysis(manager, project_id, root)
    pending_reports = _pending_validation_reports(root)
    stages = []
    from .. import publish_checks

    validate_state = publish_checks.validate_stage_state(root)
    for key, title, rel_paths in PUBLISH_REQUIRED_STAGES:
        if key == "validate":
            finished = validate_state["finished"] and pending_reports is None
            entry = {"key": key, "title": title, "finished": finished, "stale": validate_state["stale"]}
            if validate_state.get("record"):
                entry["static_checks"] = validate_state["record"].get("static_checks")
            stages.append(entry)
            continue
        finished = _stage_has_visible_file(root, rel_paths)
        if key == "research" and inherited_research:
            finished = True
        if key == "research" and research_blocking:
            finished = False
        stages.append({"key": key, "title": title, "finished": finished})
    missing = [{"key": item["key"], "title": item["title"]} for item in stages if not item["finished"]]
    result = {"ready": not missing, "stages": stages, "missing_stages": missing}
    if pending_reports is not None:
        result["pending_reports"] = pending_reports
    return result


def message(missing: list[dict], pending_reports: dict | None = None) -> str:
    if pending_reports and [item["key"] for item in missing] == ["validate"]:
        return (
            f"有 {pending_reports['report_count']} 份待处理报告"
            f"（共 {pending_reports['issue_count']} 条问题），质量检查尚未完成"
        )
    return "建模未完成，请先完成：" + "、".join(item["title"] for item in missing)


def ensure(manager, project_id: str) -> None:
    state = readiness(manager, project_id)
    if not state["ready"]:
        details = {"missing_stages": state["missing_stages"]}
        if state.get("pending_reports"):
            details["pending_reports"] = state["pending_reports"]
        raise WorkspaceError(message(state["missing_stages"], state.get("pending_reports")), 409, CODE, details)
