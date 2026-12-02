"""The demo package's scripts as the consumer runs them.

``python <script> --flag value``, a JSON object on stdout, and on failure a non-zero exit with one
``ONTO_PUBLIC_ERROR:{code, message}`` line on stderr. The parameter table of each script's ``.md`` (the first
table of its body, which is all the consumer reads) matches the script's flags.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "demo" / "package"
VERSIONS = ("1.2.0", "1.3.0")
STDLIB = {"argparse", "json", "logging", "math", "sys", "typing"}
PUBLIC_ERROR = re.compile(r"^ONTO_PUBLIC_ERROR:(\{.*\})$", re.M)
CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

# script -> (good arguments, expected output subset, bad arguments, expected error code)
CASES = {
    "calc_loss_rate": ({"--makeup-total": "446.4", "--circulation-total": "31920"},
                       {"loss_rate": 1.4},
                       {"--makeup-total": "-1", "--circulation-total": "31920"}, "OUT_OF_RANGE"),
    "makeup_balance": ({"--makeup-total": "20", "--tank-volume": "40", "--level-start": "80", "--level-end": "30"},
                       {"makeup": 20.0, "tank_drop": 20.0, "balance_gap": 0.0, "balanced": True},
                       {"--makeup-total": "20", "--tank-volume": "40", "--level-start": "180", "--level-end": "30"},
                       "OUT_OF_RANGE"),
    "pressure_setpoint": ({"--current": "0.30", "--target": "0.35"},
                          {"setpoint": 0.32, "step": 0.02, "clipped": True},
                          {"--current": "abc", "--target": "0.35"}, "INVALID_ARGUMENT"),
    "pump_start_count": ({"--starts": "30", "--run-hours": "4"},
                         {"start_rate": 7.5, "switch": True},
                         {"--starts": "-3", "--run-hours": "4"}, "OUT_OF_RANGE"),
    "repair_dispatch": ({"--user": "U-0001", "--district": "东片区", "--team": "运行一班", "--issue": "室温偏低"},
                        {"ticket": {"user": "U-0001", "district": "东片区", "team": "运行一班", "issue": "室温偏低",
                                    "respond_within_hours": 2}},
                        {"--user": "U-0001", "--district": " ", "--team": "运行一班", "--issue": "室温偏低"},
                        "INVALID_ARGUMENT"),
    "softening_check": ({"--hardness": "0.05"},
                        {"hardness": 0.05, "hardness_ok": False, "regenerate": True},
                        {"--hardness": "-0.01"}, "OUT_OF_RANGE"),
    "supply_temp_check": ({"--outdoor": "0", "--current-supply": "47"},
                          {"supply_target": 48.0, "deviation": -1.0},
                          {"--outdoor": "0", "--current-supply": "nan"}, "INVALID_ARGUMENT"),
}
SCRIPTS = [(version, key) for version in VERSIONS for key in CASES]


def run(version: str, key: str, arguments: dict[str, str]) -> subprocess.CompletedProcess[str]:
    argv = [part for flag, value in arguments.items() for part in (flag, value)]
    command = [sys.executable, "-B", str(PACKAGE / version / "scripts" / f"{key}.py"), *argv]
    return subprocess.run(command,  # NOSONAR(S4721) fixed argv of this interpreter and the package's own script
                          capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)


def public_error(completed: subprocess.CompletedProcess[str]) -> dict:
    assert completed.returncode != 0
    assert completed.stdout == ""
    match = PUBLIC_ERROR.search(completed.stderr)
    assert match, completed.stderr
    payload = json.loads(match.group(1))
    assert CODE.fullmatch(payload["code"]) and payload["message"]
    return payload


def imported_roots(source: str) -> set[str]:
    roots = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def frontmatter_and_body(path: Path) -> tuple[str, str]:
    _, front, body = path.read_text(encoding="utf-8").split("---\n", 2)
    return front, body


def parameter_table(body: str) -> list[dict[str, str]]:
    """The consumer's reading: the first table's header names every later row of the right width."""
    headers: list[str] = []
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        if not headers:
            headers = cells
        elif len(cells) == len(headers):
            rows.append(dict(zip(headers, cells)))
    return rows


@pytest.mark.parametrize(("version", "key"), SCRIPTS)
def test_script_computes_from_flags_and_prints_json(version: str, key: str) -> None:
    good, expected, _, _ = CASES[key]
    completed = run(version, key, good)
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert {name: result[name] for name in expected} == expected


@pytest.mark.parametrize(("version", "key"), SCRIPTS)
def test_bad_or_missing_input_is_a_public_error(version: str, key: str) -> None:
    _, _, bad, code = CASES[key]
    assert public_error(run(version, key, bad))["code"] == code
    good = dict(CASES[key][0])
    missing = next(iter(good))
    del good[missing]
    assert public_error(run(version, key, good)) == {"code": "MISSING_ARGUMENT", "message": f"缺少参数 {missing}"}


@pytest.mark.parametrize(("version", "key"), SCRIPTS)
def test_descriptor_matches_script(version: str, key: str) -> None:
    front, body = frontmatter_and_body(PACKAGE / version / "scripts" / f"{key}.md")
    assert f"entrypoint: {key}.py" in front and "data_access: none" in front
    table = parameter_table(body)
    assert [row["CLI 参数"] for row in table] == list(CASES[key][0])
    assert all(row["参数 key"] == row["CLI 参数"].removeprefix("--").replace("-", "_") for row in table)
    source = (PACKAGE / version / "scripts" / f"{key}.py").read_text(encoding="utf-8")
    assert imported_roots(source) <= STDLIB


def test_the_loss_rate_script_leaves_the_lines_to_the_rules() -> None:
    # the report line differs between versions (rule 失水率超限上报); the script is the same in both
    good = CASES["calc_loss_rate"][0]
    assert {json.loads(run(version, "calc_loss_rate", good).stdout)["loss_rate"] for version in VERSIONS} == {1.4}
    assert len({(PACKAGE / v / "scripts" / "calc_loss_rate.py").read_bytes() for v in VERSIONS}) == 1
