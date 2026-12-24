"""Host-owned project save receipts, shared by conversations and report views."""

from pathlib import Path

from ...services import mainline
from ...services.workspace.errors import WorkspaceError
from ...services.workspace.gitops import _git
from . import store


def of_record(record: dict) -> dict:
    merged = record.get("merged") or {}
    state = record.get("state")
    if record.get("reverted"):
        state = "reverted"
    elif state == "merged" and not merged.get("commit"):
        state = "unknown"
    version = merged.get("version_label") or ""
    messages = {
        "merged": f"已保存到项目版本 {version}".rstrip(),
        "conflict": "合入冲突，修改尚未保存到项目主线",
        "discarded": "本轮修改已放弃",
        "reverted": "本轮修改已撤回",
        "pending_confirm": "候选修改待应用，尚未保存到项目主线",
        "open": "修改尚未保存到项目主线",
        "unknown": "项目保存结果尚未确认",
    }
    return {"state": state, "changeset_id": record.get("id"), "commit": merged.get("commit"),
            "version_label": version or None, "text": messages.get(state, messages["unknown"])}


def for_file(root: Path, where: Path, rel: str) -> dict:
    """Identify the exact report revision; never borrow an unrelated latest save."""
    unknown = {"state": "unknown", "text": "当前报告的项目保存结果尚未确认"}
    records = store.all_records(root)
    if where != root:
        pending = next((r for r in records if r.get("state") in store.OPEN_STATES and rel in r.get("paths", [])), None)
        return of_record(pending) if pending else unknown
    try:
        blob = _git(root, "hash-object", "--", rel).strip()
        saved = _git(root, "rev-parse", "--verify", f"HEAD:{rel}").strip()
        if not blob or blob != saved:
            return {"state": "pending", "text": "当前报告有尚未保存到项目版本的修改"}
        commit = _git(root, "log", "--first-parent", "-1", "--format=%H", "--", rel).strip()
        if not commit:
            return unknown
        record = next((r for r in records if (r.get("merged") or {}).get("commit") == commit), None)
        if record:
            return of_record(record)
        version = mainline.label(mainline.count(root, commit))
        return {"state": "merged", "changeset_id": None, "commit": commit,
                "version_label": version, "text": f"已保存到项目版本 {version}"}
    except (OSError, WorkspaceError):
        return unknown
