"""Evaluation and optimisation (contract ontology-package/v1 §9).

The registry stores the records; starting an evaluation and the RSI optimisation are left to an
``EvaluationPort`` (the evaluation design is not settled yet). Without a port, starting either answers
503 ``unavailable``.

An implementation reports progress back through ``Registry.update_evaluation``; that stores the score and
the failed cases and emits ``evaluation.updated``.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

EVAL_STATES = ("queued", "running", "completed", "failed", "cancelled")
FAILURE_CATEGORIES = ("knowledge", "usage", "data")
MAX_FAILURES = 500


@runtime_checkable
class EvaluationPort(Protocol):
    async def start(self, *, evaluation_id: str, package_id: str, version: str, zip_path: str,
                    set_id: str | None) -> None:
        """Queue an evaluation of the package file at ``zip_path``.

        Progress is reported through ``Registry.update_evaluation(evaluation_id, ...)``.
        """

    async def optimize(self, *, package_id: str, version: str, evaluation_id: str,
                       failures: list[dict[str, Any]]) -> dict[str, Any]:
        """Start an RSI optimisation from the failed cases.

        Returns ``{id, target: {agent, package, cases}, links}``.
        """


def clean_failure(raw: dict[str, Any]) -> dict[str, Any]:
    category = raw.get("category")
    return {"case_id": str(raw.get("case_id") or ""), "question": str(raw.get("question") or ""),
            "expected": str(raw.get("expected") or ""), "actual": str(raw.get("actual") or ""),
            "verdict": str(raw.get("verdict") or ""), "reason": str(raw.get("reason") or ""),
            "category": category if category in FAILURE_CATEGORIES else "knowledge"}
