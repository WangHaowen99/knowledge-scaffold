"""Per-case results and failure attribution, read from the evaluation service.

Verdicts follow the evaluation service's report (``evaluation/artifacts.py`` ``outcome``): a human override
wins over the judge; an answered case waiting for a person is ``manual``; anything without an answer and a
verdict is ``error``. The score itself is never recomputed here: it is the service's report score (partial
counts half, errors are left out of the denominator).

Attribution comes from the service's ``suggestions.md``: the judge model sorts failed cases into A knowledge
missing, B ambiguous meaning, C data mapping, D bad case, E runtime error, or unknown. The table has no
structured endpoint, so its rows are parsed from the section ``## 失分归因与修订建议``; rows the service carried
over from earlier runs live in another section and are not read.
"""

from __future__ import annotations

import re
from typing import Any

FAILING = ("fail", "partial", "error")
VERDICTS = ("pass", "partial", "fail", "error", "manual")
# characters kept per case in the snapshot
QUESTION_CHARS, REFERENCE_CHARS, ANSWER_CHARS, REASON_CHARS = 2000, 2000, 1000, 1000
STATUS_REASONS = {
    "pending": "本用例未执行（轮次已结束）",
    "unknown": "本用例未取得可核验结果：远端提交尚未对账",
    "executing": "本用例未取得可核验结果：远端执行尚未结束",
    "cancelled": "本用例已随评测停止而取消",
    "answer_ready": "已获得回答但尚未判分",
}
UNREAD = "这一题的结果没有读到"

SECTION = "## 失分归因与修订建议"
LABELS = {"A": "A 知识缺失", "B": "B 语义模糊", "C": "C 数据映射", "D": "D 用例问题", "E": "E 运行异常",
          "unknown": "证据不足"}
_CELL_SPLIT = re.compile(r"(?<!\\)\|")
_CODE = re.compile(r"^([A-E])\b")
_QUOTED = re.compile(r"`([^`]+)`")


def clip(text: Any, limit: int) -> str:
    value = str(text or "")
    return value if len(value) <= limit else value[:limit] + "…"


def verdict_of(case: dict[str, Any]) -> tuple[str, str]:
    """``(verdict, reason)`` of one case as the evaluation service's report shows it."""
    judgement = case.get("override") or case.get("judgement")
    answered = bool(case.get("answer"))
    status = case.get("status")
    if isinstance(judgement, dict) and answered:
        reason = str(judgement.get("reason") or "")
        return str(judgement.get("verdict") or "error"), reason + ("（人工改判）" if case.get("override") else "")
    if status == "manual" and answered:
        verification = case.get("execution_verification") or {}
        return "manual", str(verification.get("reason") or "无参考答案，待人工判定")
    error = case.get("error") if isinstance(case.get("error"), dict) else {}
    message = str(error.get("message") or "").strip()
    if status == "judge_error":
        return "error", "判分失败：" + (message or "判分模型未返回结果")
    return "error", message or STATUS_REASONS.get(str(status), "本用例未取得有效回答或判分")


def case_result(case_id: str, case: dict[str, Any] | None) -> dict[str, Any]:
    """One case in the snapshot; ``case`` is the service's full case, or None when it could not be read."""
    if case is None:
        return {"case_id": case_id, "question": "", "expected": "", "actual": "", "verdict": "error",
                "reason": UNREAD, "status": "unread", "verification": None}
    verdict, reason = verdict_of(case)
    verification = case.get("execution_verification") if isinstance(case.get("execution_verification"), dict) else {}
    return {"case_id": case_id, "question": clip(case.get("question"), QUESTION_CHARS),
            "expected": clip(case.get("reference"), REFERENCE_CHARS), "actual": clip(case.get("answer"), ANSWER_CHARS),
            "verdict": verdict if verdict in VERDICTS else "error", "reason": clip(reason, REASON_CHARS),
            "status": str(case.get("status") or ""), "verification": verification.get("status")}


def summary_of(score: Any, results: list[dict[str, Any]]) -> dict[str, Any]:
    counts = dict.fromkeys(VERDICTS, 0)
    for item in results:
        counts[item["verdict"]] += 1
    value = score if isinstance(score, (int, float)) and not isinstance(score, bool) else None
    return {"score": value, "total": len(results), "pass": counts["pass"], "partial": counts["partial"],
            "fail": counts["fail"], "error": counts["error"], "manual": counts["manual"]}


def has_failures(summary: dict[str, Any]) -> bool:
    return any(summary.get(key) for key in FAILING)


def _cells(line: str) -> list[str] | None:
    text = line.strip()
    if len(text) < 2 or not text.startswith("|") or not text.endswith("|"):
        return None
    return [cell.strip().replace("\\|", "|") for cell in _CELL_SPLIT.split(text[1:-1])]


def _numbers(cell: str) -> list[int]:
    found = []
    # entries are separated by 、; "建议 n" (a user suggestion of a feedback run) is not a case
    for token in re.split(r"[、,，]", cell):
        if token.strip().isdigit():
            found.append(int(token.strip()))
    return found


def _code(cell: str) -> str:
    match = _CODE.match(cell)
    return match.group(1) if match else "unknown"


def _targets(cell: str) -> list[str]:
    """Workspace paths of the 落点 cell: the quoted path of each entry, without the service's notes."""
    found = []
    for token in cell.split("、"):
        quoted = _QUOTED.search(token)
        path = quoted.group(1) if quoted else token.strip()
        if path and path != "—":
            found.append(path)
    return found


def _row(cells: list[str]) -> dict[str, Any] | None:
    if len(cells) != 6 or not cells[0].isdigit():
        return None
    code = _code(cells[2])
    return {"cases": _numbers(cells[1]), "code": code, "label": LABELS[code], "evidence": cells[3],
            "suggestion": cells[4], "targets": _targets(cells[5])}


def parse_suggestions(text: str) -> list[dict[str, Any]]:
    """Attribution rows of the run's own table.

    Each row is ``{cases: [1-based case numbers], code, label, evidence, suggestion, targets}``.
    """
    rows: list[dict[str, Any]] = []
    inside = False
    for line in (text or "").splitlines():
        if line.startswith("## "):
            inside = line.strip() == SECTION
            continue
        cells = _cells(line) if inside else None
        row = _row(cells) if cells else None
        if row is not None:
            rows.append(row)
    return rows


def attribution_by_case(rows: list[dict[str, Any]], case_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Rows naming each case, by case ID; numbers outside the run are ignored."""
    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        for number in row["cases"]:
            if 1 <= number <= len(case_ids):
                found.setdefault(case_ids[number - 1], []).append(row)
    return found


def category_of(rows: list[dict[str, Any]]) -> str:
    """knowledge when any row says A or B, else data when one says C, else usage (contract §9)."""
    codes = {row["code"] for row in rows}
    if codes & {"A", "B"}:
        return "knowledge"
    return "data" if "C" in codes else "usage"
