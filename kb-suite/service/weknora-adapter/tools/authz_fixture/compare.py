import re
from collections import Counter, defaultdict

import yaml

from collect import DENIED, DETAIL, HYBRID, SCOPED_HYBRID, SCOPED_LIST, SEARCH, UNKNOWN, VISIBLE
from common import KEYS, LIBRARIES, MODEL_TESTS, OBSERVED, PHASES, USERS, FixtureError, emit, private_read


LEVELS = {"无": 0, "查看": 1, "读": 2}
MAPPED = {**LEVELS, "编辑": 2, "所有者": 2, "全部库权限": 2}
LABELS = {value: key for key, value in LEVELS.items()} | {None: "未验证"}
USER_PREFIX = "user:ext%3Awk/"
AGENT_PREFIX = "agent:ext%3Awk/t3/"
KEY_PREFIX = "agent:ext%3Awk/key-demo-"
LIBRARY_PREFIX = "kb:wk_"


def user_expectations():
    path = MODEL_TESTS / "cases.md"
    matrix = {}
    books = []
    for line in path.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells[0] == "用户":
            books = [cell.strip("`") for cell in cells[1:-1]]
        match = re.match(r"`(u_[a-z]+)`", cells[0])
        if match:
            matrix[match[1]] = {book: MAPPED[value] for book, value in zip(books, cells[1:-1], strict=True)}
    if set(matrix) != set(USERS) or set(books) != set(LIBRARIES):
        raise FixtureError("cases.md 的用户或库与建数场景不符")
    return matrix


def yaml_cases():
    path = MODEL_TESTS / "weknora-mapping.fga.yaml"
    cases = yaml.safe_load(path.read_text(encoding="utf-8"))["tests"]

    def find(subject_prefix, kind, *, name_suffix=""):
        matches = []
        for case in cases:
            if not case["name"].endswith(name_suffix):
                continue
            if any(item["user"].startswith(subject_prefix) for item in case.get(kind, [])):
                matches.append(case)
        if not matches:
            return {}
        if len(matches) != 1:
            raise FixtureError("无法唯一识别 OpenFGA 测试组")
        return matches[0]

    return (
        find(AGENT_PREFIX + "aselected", "check", name_suffix="selected 智能体"),
        find(USER_PREFIX, "list_objects", name_suffix="权限标签不扩大用户权限"),
        find(KEY_PREFIX, "list_objects", name_suffix="库范围、共享等级和时钟判定"),
    )


def list_expectations(case, prefix, *, context=None):
    expected = {}
    for item in case.get("list_objects", []):
        if item["user"].startswith(prefix) and item["type"] == "kb" and "retrieve" in item["assertions"]:
            subject = item["user"].removeprefix(prefix)
            if context is not None and item.get("context") not in (None, context):
                continue
            expected[subject] = {value.removeprefix(LIBRARY_PREFIX) for value in item["assertions"]["retrieve"]}
    return expected


def key_matrix(*cases):
    selected = {}
    for case in cases:
        entries = [
            item for item in case.get("list_objects", [])
            if item["user"].startswith(KEY_PREFIX) and item["type"] == "kb" and "retrieve" in item["assertions"]
        ]
        if not entries:
            continue
        active = next(item.get("context") for item in entries if item["user"] == KEY_PREFIX + "full")
        selected.update(list_expectations(case, KEY_PREFIX, context=active))
    if not selected:
        return {}
    if set(selected) != set(KEYS):
        raise FixtureError("OpenFGA 密钥断言与建数场景不符")
    return {
        f"key-demo-{key}": {book: 2 if book in books else 0 for book in LIBRARIES} for key, books in selected.items()
    }


def read_signals(entries):
    if not entries:
        return None
    if any(row["decision"] == SEARCH for row in entries):
        return 2
    if any(row["decision"] == VISIBLE for row in entries):
        return 1
    if any(row["decision"] == UNKNOWN for row in entries):
        return None
    return 0


def evidence(entries):
    return (
        "，".join(sorted({f"{row['workspace']}/{row['endpoint'].split()[0]} {row['status']}" for row in entries}))
        or "无可用响应"
    )


class Comparison:
    def __init__(self, phases):
        self.phases = phases
        self.totals = defaultdict(Counter)
        self.differences = []

    def record(self, phase, category, subject, item, expected, actual, entries, *, labels=LABELS):
        self.totals[category]["expected"] += 1
        if actual is not None:
            self.totals[category]["observed"] += 1
            if expected == actual:
                self.totals[category]["match"] += 1
                return
        self.differences.append((phase, category, subject, item, labels[expected], labels[actual], evidence(entries)))

    def grades(self, phase, category, matrix):
        self.totals.setdefault(category, Counter())
        captured = self.phases[phase]
        for subject, books in matrix.items():
            for book, expected in books.items():
                entries = [
                    row
                    for row in captured["records"]
                    if row["subject"] == subject and row["library"] == book and row["endpoint"] in (DETAIL, HYBRID)
                ]
                contexts = captured["contexts"].get(subject, [])
                expected_probes = {(context, endpoint) for context in contexts for endpoint in (DETAIL, HYBRID)}
                if not expected_probes or {(row["workspace"], row["endpoint"]) for row in entries} != expected_probes:
                    actual = None
                    entries = [
                        row for row in captured["records"] if row["subject"] == subject and row["library"] == book
                    ]
                else:
                    actual = read_signals(entries)
                self.record(phase, category, subject, book, expected, actual, entries)

    def agents(self, phase, case, agent):
        for category in ("智能体入口", "智能体库范围"):
            self.totals.setdefault(category, Counter())
        records = self.phases[phase]["records"]
        agent_id = AGENT_PREFIX + agent
        receivers = {"L", "S"}
        for item in case.get("check", []):
            subject = item["user"].removeprefix(USER_PREFIX)
            if item["object"] != agent_id or "invoke" not in item["assertions"] or subject not in USERS:
                continue
            entries = []
            for row in records:
                same_target = row["subject"] == subject and row["agent"] == agent
                if same_target and row["endpoint"] == SCOPED_LIST and row["workspace"] in receivers:
                    entries.append(row)
            actual = (
                True
                if any(row["status"] == 200 for row in entries)
                else (False if entries and all(row["decision"] == DENIED for row in entries) else None)
            )
            self.record(
                phase,
                "智能体入口",
                subject,
                agent,
                item["assertions"]["invoke"],
                actual,
                entries,
                labels={True: "可访问", False: "拒绝", None: "未验证"},
            )
        expected = {}
        for item in case.get("check", []):
            if item["user"] != agent_id or not item["object"].startswith(LIBRARY_PREFIX):
                continue
            rules = item["assertions"]
            expected[item["object"].removeprefix(LIBRARY_PREFIX)] = (
                2 if rules.get("retrieve") else 1 if rules.get("view") else 0
            )
        if agent in list_expectations(case, AGENT_PREFIX):
            selected = list_expectations(case, AGENT_PREFIX)[agent]
            expected.update({book: 2 if book in selected else expected.get(book, 0) for book in LIBRARIES})
        receiver = "u_chen"
        selection = [
            row for row in records if row["agent"] == agent and row["subject"] == receiver and row["workspace"] == "L"
        ]
        for book, level in expected.items():
            listed = [row for row in selection if row["library"] == book and row["endpoint"] == SCOPED_LIST]
            search = [row for row in selection if row["library"] == book and row["endpoint"] == SCOPED_HYBRID]
            if not listed or any(row["status"] != 200 for row in listed):
                actual = None
            elif all(row["decision"] != VISIBLE for row in listed):
                actual = 0
            else:
                actual = 2 if read_signals(search) == 2 else 1 if search else None
            self.record(phase, "智能体库范围", agent, book, level, actual, listed + search)

    def print(self):
        emit("| 比对类别 | 一致 | 有实测 | 共期待 | 一致率（实测） |")
        emit("|---|---:|---:|---:|---:|")
        for category, counts in self.totals.items():
            if not counts["expected"]:
                emit(f"| {category} | — | — | 0 | 未比对（无对应断言） |")
                continue
            observed = counts["observed"]
            fraction = f"{counts['match'] / observed:.1%}" if observed else "—"
            emit(f"| {category} | {counts['match']} | {observed} | {counts['expected']} | {fraction} |")
        emit("\n| 阶段 | 类别 | 主体 | 对象 | 期望 | 实测 | 观测依据 |")
        emit("|---|---|---|---|---|---|---|")
        if not self.differences:
            emit("| — | — | — | — | — | — | 无差异 |")
        for row in self.differences:
            emit("| " + " | ".join(row) + " |")


def main():
    try:
        phases = private_read(OBSERVED)["phases"]
        if set(phases) != set(PHASES):
            raise FixtureError("需要同时采集 baseline 和 all 阶段")
        baseline, all_case, keys = yaml_cases()
        comparison = Comparison(phases)
        comparison.grades("baseline", "用户基线", user_expectations())
        comparison.grades("baseline", "API 密钥基线", key_matrix(keys))
        comparison.grades("all", "API 密钥 all 场景", key_matrix(keys, all_case))
        all_matrix = {
            user: {book: 2 if book in selected else 0 for book in LIBRARIES}
            for user, selected in list_expectations(all_case, USER_PREFIX).items()
        }
        for item in all_case.get("check", []):
            if item["user"].startswith(USER_PREFIX) and item["object"].startswith(LIBRARY_PREFIX):
                user = item["user"].removeprefix(USER_PREFIX)
                book = item["object"].removeprefix(LIBRARY_PREFIX)
                rules = item["assertions"]
                all_matrix.setdefault(user, {})[book] = 2 if rules.get("retrieve") else 1 if rules.get("view") else 0
        comparison.grades("all", "用户 all 场景", all_matrix)
        comparison.agents("baseline", baseline, "aselected")
        comparison.agents("all", all_case, "aall")
        comparison.print()
    except FixtureError as error:
        raise SystemExit(str(error)) from None
    except (OSError, KeyError, StopIteration, TypeError, ValueError, yaml.YAMLError):
        raise SystemExit("比对失败：输入文件缺失或格式错误") from None


if __name__ == "__main__":
    main()
