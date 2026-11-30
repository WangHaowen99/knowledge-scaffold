"""Measured join keys.

Is the key unique on the side that must be unique, and how many keys of the other side find a partner?
Statements are built from quoted identifiers only and go through the read-only guard.

The inclusion probe samples distinct keys from the *many* side (``ORDER BY`` keeps the sample stable) and
looks each one up with ``EXISTS`` in the whole *one* side; the looked-up table is never limited, so a large
table does not make a real key look unmatched. No ``IN (subquery LIMIT …)`` (MySQL refuses it), no
aggregate over a subquery (SQL Server refuses it): the per-key flags come back as rows and are counted here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from . import rules


class Prober(Protocol):
    def duplicate_keys(self, table: str, columns: list[str]) -> int: ...

    def inclusion(self, many_table: str, many_columns: list[str], one_table: str,
                  one_columns: list[str]) -> float | None: ...


@dataclass(frozen=True)
class Measure:
    one_side_unique: bool | None
    inclusion: float | None

    @property
    def measured(self) -> bool:
        return self.one_side_unique is not None and self.inclusion is not None


class SqlProber:
    """Runs the probes on a ``SqlConnector``."""

    def __init__(self, connector, sample: int = rules.INCLUSION_SAMPLE) -> None:
        self.conn = connector
        self.sample = sample

    def _cols(self, columns: list[str]) -> list[str]:
        return [self.conn.quote(c) for c in columns]

    def duplicate_keys(self, table: str, columns: list[str]) -> int:
        cols = self._cols(columns)
        listed = ", ".join(cols)
        present = " AND ".join(f"{c} IS NOT NULL" for c in cols)
        sql = (f"SELECT COUNT(*) AS n FROM (SELECT {listed} FROM {self.conn.qualified(table)} WHERE {present} "
               f"GROUP BY {listed} HAVING COUNT(*) > 1) d")
        row = self.conn.scalar_row(sql)
        return int(row.get("n") or 0)

    def inclusion(self, many_table: str, many_columns: list[str], one_table: str,
                  one_columns: list[str]) -> float | None:
        many = self._cols(many_columns)
        one = self._cols(one_columns)
        keys = ", ".join(f"{c} AS k{i}" for i, c in enumerate(many))
        order = ", ".join(f"k{i}" for i in range(len(many)))
        present = " AND ".join(f"{c} IS NOT NULL" for c in many)
        source = self.conn.qualified(many_table)
        if self.conn.dialect == "tsql":
            sample = f"SELECT DISTINCT TOP {int(self.sample)} {keys} FROM {source} WHERE {present} ORDER BY {order}"
        else:
            sample = f"SELECT DISTINCT {keys} FROM {source} WHERE {present} ORDER BY {order} LIMIT {int(self.sample)}"
        match = " AND ".join(f"o.{c} = s.k{i}" for i, c in enumerate(one))
        sql = (f"SELECT CASE WHEN EXISTS (SELECT 1 FROM {self.conn.qualified(one_table)} o WHERE {match}) "
               f"THEN 1 ELSE 0 END AS hit FROM ({sample}) s")
        rows = self.conn.run(sql, limit=self.sample).rows
        if not rows:
            return None
        return sum(int(r.get("hit") or 0) for r in rows) / len(rows)


def measure(prober: Prober, *, one_table: str, one_columns: list[str], many_table: str,
            many_columns: list[str]) -> Measure:
    """``one`` is the side each row of ``many`` must find at most one partner on."""
    try:
        unique = prober.duplicate_keys(one_table, one_columns) == 0
    except Exception:  # noqa: BLE001 - a failed probe leaves the join unmeasured (pending), not the job failed
        unique = None
    try:
        inclusion = prober.inclusion(many_table, many_columns, one_table, one_columns)
    except Exception:  # noqa: BLE001 - same as above
        inclusion = None
    return Measure(one_side_unique=unique, inclusion=inclusion)
