# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""M-03 tests for check_eval_generalization.py: multiline blockquote report parsing & 4+ digit numeric warning."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / 'assets'
    / 'workspace-toolkit'
    / 'scripts'
    / 'check_eval_generalization.py'
)


def _load_module():
    spec = importlib.util.spec_from_file_location('check_eval_generalization', SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _init_repo(tmp_path: Path) -> Path:
    root = tmp_path / 'project_demo'
    (root / 'ontology' / 'object').mkdir(parents=True)
    (root / 'ontology' / 'metric').mkdir(parents=True)
    (root / '.ontology-state' / 'eval-service').mkdir(parents=True)
    (root / 'ontology' / 'object' / 'order_demo.md').write_text(
        '# 对象描述\n订单主表定义。\n', encoding='utf-8'
    )
    subprocess.run(['git', 'init'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'config', 'user.name', 'operator_a'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'add', '.'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'commit', '-m', 'init'], cwd=root, check=True, capture_output=True)
    return root


def _head(root: Path) -> str:
    return subprocess.run(
        ['git', 'rev-parse', 'HEAD'], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


SYNTHETIC_REPORT = """# 评测报告（合成数据）

### 用例 1（未通过）

- **问题**：
  > 请统计华东演示区域 2026 年第一季度的合成指标均值，并解释剔除异常单据后的最终口径。
- **标准答案**：
  > 华东演示区域第一季度合成指标剔除异常单据后的最终汇总值为 48291.50，同比增幅达到 18.75%，
  > 统计范围仅包含已完成结算且状态为正常归档的合成业务单据。
"""


def test_read_case_entries_parses_multiline_blockquotes(tmp_path):
    mod = _load_module()
    report = tmp_path / 'report.modeling.md'
    report.write_text(SYNTHETIC_REPORT, encoding='utf-8')
    all_texts, answer_texts = mod.read_case_entries(tmp_path, report)
    assert any('华东演示区域 2026 年第一季度' in text for text in all_texts)
    assert any('48291.50' in text and '正常归档的合成业务单据' in text for text in answer_texts)


def test_copied_multiline_standard_answer_blocks_with_error(tmp_path):
    root = _init_repo(tmp_path)
    base = _head(root)
    report = root / '.ontology-state' / 'eval-service' / 'report.modeling.md'
    report.write_text(SYNTHETIC_REPORT, encoding='utf-8')

    # Copy a long sentence straight from the multiline standard answer
    (root / 'ontology' / 'metric' / 'metric_demo.md').write_text(
        '# 口径说明\n'
        '华东演示区域第一季度合成指标剔除异常单据后的最终汇总值为 48291.50，同比增幅达到 18.75%，'
        '统计范围仅包含已完成结算且状态为正常归档的合成业务单据。\n',
        encoding='utf-8',
    )
    subprocess.run(['git', 'add', '.'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'commit', '-m', 'add copied answer'], cwd=root, check=True, capture_output=True)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), '--workspace', str(root), '--base', base, '--report', str(report)],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    assert proc.returncode == 1
    assert '应试痕迹' in proc.stdout

    proc_json = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), '--workspace', str(root), '--base', base, '--report', str(report), '--json'],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    assert proc_json.returncode == 1
    assert '"severity": "错误"' in proc_json.stdout


def test_four_digit_number_copied_from_answer_warns_without_blocking(tmp_path):
    root = _init_repo(tmp_path)
    base = _head(root)
    report = root / '.ontology-state' / 'eval-service' / 'report.modeling.md'
    report.write_text(SYNTHETIC_REPORT, encoding='utf-8')

    # Do not copy a long verbatim sentence, only hardcode the 4+ digit numeric answer 48291.50
    (root / 'ontology' / 'metric' / 'metric_demo.md').write_text(
        '# 口径说明\n'
        '示例基线参考值：48291.50。\n',
        encoding='utf-8',
    )
    subprocess.run(['git', 'add', '.'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'commit', '-m', 'add number'], cwd=root, check=True, capture_output=True)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), '--workspace', str(root), '--base', base, '--report', str(report)],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    # Warning only: exit code 0, but reports 数值雷同
    assert proc.returncode == 0
    assert '数值雷同' in proc.stdout
    assert '48291' in proc.stdout

    proc_json = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), '--workspace', str(root), '--base', base, '--report', str(report), '--json'],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    assert proc_json.returncode == 0
    assert '"severity": "警告"' in proc_json.stdout


def test_generic_rule_addition_passes_cleanly(tmp_path):
    root = _init_repo(tmp_path)
    base = _head(root)
    report = root / '.ontology-state' / 'eval-service' / 'report.modeling.md'
    report.write_text(SYNTHETIC_REPORT, encoding='utf-8')

    (root / 'ontology' / 'metric' / 'metric_demo.md').write_text(
        '# 口径说明\n'
        '计算区域汇总指标时，应先过滤作废状态记录，再按结算时间维度分组求和。\n',
        encoding='utf-8',
    )
    subprocess.run(['git', 'add', '.'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'commit', '-m', 'add generic rule'], cwd=root, check=True, capture_output=True)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), '--workspace', str(root), '--base', base, '--report', str(report)],
        capture_output=True,
        text=True,
        encoding='utf-8',
    )
    assert proc.returncode == 0
    assert '错误' not in proc.stdout
    assert '数值雷同' not in proc.stdout
