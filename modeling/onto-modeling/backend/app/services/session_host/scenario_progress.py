"""Keep scenario preflight progress separate from an applied ontology update."""

import logging
from pathlib import Path


_log = logging.getLogger(__name__)


COMMAND = "scenario-builder-build"
PREFLIGHT = "场景构建预检"
NOT_UPDATED = "尚未执行增量更新"


def applies(record: dict | None) -> bool:
    return bool(record and record.get("command_name") == COMMAND)


def progress(record: dict, root: Path) -> tuple[str, str]:
    from . import exec_records

    phase = exec_records.lock_phase(root, COMMAND)
    phases = set(record.get("phases_seen") or []) | {phase}
    if phases & {"apply", "validate"}:
        return "增量更新", "是否生效以保存结果为准"
    if phases & {"analyze", "confirm"}:
        return "增量更新准备", NOT_UPDATED
    return PREFLIGHT, NOT_UPDATED


def prerequisite(root: Path) -> str:
    """Read the existing acceptance receipt; never run a checker to create one."""
    from ...kernel.changesets import worktree
    from ..material_conversion import service
    from ..packs import contracts

    library = contracts.for_project(root)
    if library.load("blueprint").goal_pending(root):
        return "仍有目标与资料问题待回答"
    review = library.load("research_review")
    if not review.material_paths(root):
        return ""
    main = Path(worktree.main_root(root) or root)
    if service.unready(main.name, main):
        return "资料尚未完成文本转换，请在资料页查看原因"
    status = review.review_status(root)
    if status.get("status") == "passed":
        return ""
    if status.get("reason") == "no_report":
        return "缺少资料分析报告"
    return review.hint(status) or "本轮资料分析尚未通过验收"


def finish(record: dict, root: Path, *, waiting_user: bool = False, succeeded: bool = True) -> None:
    from ...kernel.changesets import worktree
    from . import exec_records

    if not applies(record):
        return
    title, _ = progress(record, root)
    phases = set(record.get("phases_seen") or [])
    empty_done = succeeded and record.get("state") == "done" and record.get("outcome") == "no_changes"
    if empty_done and not prerequisite(root):
        record.update(outcome_reason="已完成影响分析，本次无需改动", command_label="增量更新分析")
        record["phase"] = {**record.get("phase", {}), "label": record["outcome_reason"]}
        return
    if phases & {"apply", "validate"}:
        main = Path(worktree.main_root(root) or root)
        base = record.get("base_commit") or ""
        changed = base and exec_records._git(root, "diff", "--name-only", f"{base}..HEAD", "--", "ontology")
        tree = exec_records._git(root, "rev-parse", "HEAD:ontology").strip()
        applied = tree and tree == exec_records._git(main, "rev-parse", "HEAD:ontology").strip()
        completed = succeeded and record.get("state") == "done"
        if completed and changed and applied:
            record.update(outcome="applied", outcome_reason="本体改动已应用")
            record["command_label"] = "增量更新"
            return
        reason = "本轮尚无已应用的本体改动，请核对更新候选及检查结果"
    else:
        try:
            reason = prerequisite(root)
        except Exception:  # noqa: BLE001 - progress must fail closed without breaking session cleanup
            _log.warning("场景构建资料验收状态无法读取", exc_info=True)
            reason = "资料验收状态无法读取，请重新核验"
        waiting = waiting_user or exec_records.lock_phase(root, COMMAND) in {"confirm", "awaiting_user"}
        reason = reason or ("等待用户回答或确认" if waiting else "本轮仅完成预检或影响分析")
    record.update(outcome="not_updated", outcome_reason=f"{NOT_UPDATED}：{reason}", command_label=title)
    record["phase"] = {**record.get("phase", {}), "label": record["outcome_reason"]}
    if record.get("state") == "done":
        record["state"] = "blocked"
