"""Current scenario outcomes use the same index and stale checks as the scenario page."""

from pathlib import Path

from ...kernel.artifacts import index
from ...kernel.artifacts.registry import get_type


def rows(manager, root: Path) -> list[dict]:
    if not hasattr(manager, "packs"):
        return []
    atype = get_type(manager, root, "trace.scenario")
    return index.refresh(atype, root) if atype is not None else []


def summary(rows_: list[dict]) -> dict:
    result = {"total": len(rows_), "passed": 0, "failed": 0, "stale": 0, "not_run": 0}
    for row in rows_:
        status = "stale" if row.get("stale") else (row.get("fields") or {}).get("result")
        result[{"pass": "passed", "fail": "failed", "stale": "stale"}.get(status, "not_run")] += 1
    return result


def failed(rows_: list[dict]) -> list[dict]:
    return [row for row in rows_ if not row.get("stale") and (row.get("fields") or {}).get("result") == "fail"]
