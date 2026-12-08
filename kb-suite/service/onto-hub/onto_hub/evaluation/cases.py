"""Question sets in the evaluation service's format, imported in a package's settings.

The format is a JSON array of cases, or an object with a ``cases`` array (and an optional ``name``). A case is
``{question, reference?, execution_mode?}``; ``groundTruth`` is accepted for ``reference`` as the evaluation
service accepts it. An optional ``case_id`` (or ``id``) names a case in failures and in the RSI question set;
without one the case is ``q<n>`` by position. The limits are the evaluation service's own, checked here so a
bad file is refused when it is imported rather than when an evaluation starts.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from onto_kit.errors import ApiError

MAX_CASES = 500
MAX_QUESTION = 10000
MAX_REFERENCE = 20000
MAX_NAME = 128
EXECUTION_MODES = ("auto", "business_query", "reasoning_only")
CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
DEFAULT_NAME = "评测题集"


def _bad(message: str) -> ApiError:
    return ApiError("bad_request", message)


def _reference(raw: dict[str, Any], number: int) -> str:
    value = raw.get("reference")
    if value is None:
        value = raw.get("groundTruth", "")
    if not isinstance(value, str) or len(value) > MAX_REFERENCE:
        raise _bad(f"第 {number} 题的参考答案要是不超过 {MAX_REFERENCE} 字的文本")
    return value


def _case(raw: Any, number: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise _bad(f"第 {number} 题不是对象")
    question = raw.get("question")
    if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION:
        raise _bad(f"第 {number} 题的问题要是 1 到 {MAX_QUESTION} 字的文本")
    case_id = raw.get("case_id", raw.get("id"))
    case_id = f"q{number}" if case_id in (None, "") else str(case_id)
    if not CASE_ID.fullmatch(case_id):
        raise _bad(f"第 {number} 题的 case_id 不合规（字母或数字开头，最多 64 个字母、数字或 _ . : -）")
    mode = raw.get("execution_mode", "auto")
    if mode not in EXECUTION_MODES:
        raise _bad(f"第 {number} 题的 execution_mode 只能是 {'、'.join(EXECUTION_MODES)}")
    case = {"case_id": case_id, "question": question, "reference": _reference(raw, number)}
    if mode != "auto":
        case["execution_mode"] = mode
    return case


def parse_import(raw: Any) -> tuple[str, list[dict[str, Any]]]:
    """``(name, cases)`` of an imported set; raises ``bad_request`` with the first problem found."""
    name = DEFAULT_NAME
    if isinstance(raw, dict):
        name = raw.get("name") or DEFAULT_NAME
        raw = raw.get("cases")
    if not isinstance(name, str) or len(name) > MAX_NAME:
        raise _bad(f"题集名称要是不超过 {MAX_NAME} 字的文本")
    if not isinstance(raw, list) or not raw:
        raise _bad("题集要是 JSON 数组，或带 cases 数组的对象")
    if len(raw) > MAX_CASES:
        raise _bad(f"一个题集最多 {MAX_CASES} 题")
    cases, seen = [], set()
    for number, item in enumerate(raw, 1):
        case = _case(item, number)
        if case["case_id"] in seen:
            raise _bad(f"case_id {case['case_id']} 重复")
        seen.add(case["case_id"])
        cases.append(case)
    return name.strip() or DEFAULT_NAME, cases


def digest(cases: list[dict[str, Any]]) -> str:
    """Changes whenever a question, a reference, a mode or the order changes."""
    canonical = json.dumps(cases, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def remote_case(case: dict[str, Any]) -> dict[str, Any]:
    value = {"question": case["question"], "reference": case.get("reference", "")}
    if case.get("execution_mode"):
        value["execution_mode"] = case["execution_mode"]
    return value


def remote_cases(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The cases as the evaluation service stores them (it numbers them by position)."""
    return [remote_case(case) for case in cases]
