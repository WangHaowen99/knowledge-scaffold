import json
import os
import stat
from collections import defaultdict
from itertools import islice

from .identifiers import library_id
from .reference import Grade, Reference

DETAIL = "GET /knowledge-bases/:id"
SEARCH = "POST /knowledge-bases/:id/hybrid-search"
LABELS = {Grade.NONE: "无", Grade.VIEW: "查看", Grade.READ: "读", None: "未验证"}
AUTHZ_SIDE = "参考实现 vs 权限服务"


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        stream = os.fdopen(fd)
    except OSError:
        os.close(fd)
        raise
    with stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.getuid():
            raise ValueError("fixture and observation files must be private regular files")
        return json.load(stream)


class Comparison:
    def __init__(self, *, redact_identifiers=False):
        self.totals = defaultdict(int)
        self.mismatches = defaultdict(int)
        self.examples = []
        self.redact_identifiers = redact_identifiers

    def record(self, side, subject, library, expected, actual):
        self.totals[side] += 1
        if expected != actual:
            self.mismatches[side] += 1
            if self.redact_identifiers:
                if len(self.examples) < 20:
                    self.examples.append(
                        {
                            "pair": self.totals[side],
                            "subject_type": subject.partition(":")[0],
                            "expected": LABELS[expected],
                            "actual": LABELS[actual],
                        }
                    )
            elif len(self.examples) < 100:
                self.examples.append((side, subject, library, LABELS[expected], LABELS[actual]))

    def authz_summary(self):
        total, differences = self.totals[AUTHZ_SIDE], self.mismatches[AUTHZ_SIDE]
        return {"total": total, "matched": total - differences, "differences": differences, "examples": self.examples}

    def markdown(self):
        def row(values):
            return "| " + " | ".join(str(value).replace("|", "\\|").replace("\n", " ") for value in values) + " |"

        lines = ["| 比对 | 总数 | 一致 | 差异 |", "|---|---:|---:|---:|"]
        for side, count in self.totals.items():
            differences = self.mismatches[side]
            lines.append(row((side, count, count - differences, differences)))
        if self.examples:
            lines += ["", "| 比对 | 主体 | 库 | 参考 | 实际 |", "|---|---|---|---|---|"]
            lines.extend(map(row, self.examples))
            remaining = sum(self.mismatches.values()) - len(self.examples)
            if remaining:
                lines += ["", f"另有 {remaining} 条差异未显示。"]
        return "\n".join(lines)


async def compare_authz(reference, client, comparison, *, context=None):
    side = AUTHZ_SIDE
    comparison.totals[side] = 0
    pairs = iter(reference.pairs())
    while True:
        batch = list(islice(pairs, 100))
        if not batch:
            break
        requests = [
            {
                "subject": {"type": kind, "id": identifier},
                "resource": {"type": "kb", "id": library_id(library)},
                "action": {"name": action},
            }
            for kind, identifier, library, _ in batch
            for action in ("kb.view", "kb.retrieve")
        ]
        result = await client.evaluate(requests, context=context) if context else await client.evaluate(requests)
        for (kind, identifier, library, expected), (view, retrieve) in zip(
            batch,
            zip(result[::2], result[1::2], strict=True),
            strict=True,
        ):
            comparison.record(
                side,
                f"{kind}:{identifier}",
                library,
                expected,
                Grade.READ if retrieve else Grade.VIEW if view else Grade.NONE,
            )


def read_grade(records):
    decisions = {row["decision"] for row in records}
    if "检索" in decisions:
        return Grade.READ
    if not decisions or not decisions <= {"查看", "拒绝"}:
        return None
    return Grade.VIEW if "查看" in decisions else Grade.NONE


def compare_observed(reference: Reference, fixture, observations, comparison):
    side = "参考实现 vs WeKnora 实测"
    comparison.totals[side] = 0
    phase = fixture["phase"]
    captured = observations["phases"][phase]
    contexts = captured["contexts"]
    records = defaultdict(list)
    for row in captured["records"]:
        records[row["subject"], row["library"], row["agent"]].append(row)
    users = {logical: user for logical, user in fixture["users"].items() if logical in contexts}
    if not users or not fixture["libraries"]:
        raise ValueError("fixture subjects or libraries do not match observations")
    for logical, user in users.items():
        identifier = user["id"]
        for library, actual_id in fixture["libraries"].items():
            entries = [row for row in records[logical, library, None] if row["endpoint"] in {DETAIL, SEARCH}]
            expected_probes = {
                (workspace, endpoint) for workspace in contexts[logical] for endpoint in (DETAIL, SEARCH)
            }
            actual = (
                read_grade(entries)
                if expected_probes and {(row["workspace"], row["endpoint"]) for row in entries} == expected_probes
                else None
            )
            comparison.record(side, logical, library, reference.user(identifier, actual_id), actual)
