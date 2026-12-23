#!/usr/bin/env python3
"""评测演进的泛化性校验：检测知识文档里的"应试"痕迹。

评测演进容易走偏成"把标准答案抄进知识库"——分数看着涨，知识却没有普适价值，
换一批用例立刻失效。本脚本在修订落盘后机械核对：

1. **原文雷同**：知识文档与评测用例的问题/标准答案存在 >= N 个连续字符完全相同；
2. **应试措辞**：知识文档里出现"标准答案""评测用例""判分"等面向考核的表述；
   "得分""评分标准"这类在业务里也正当的词，只有与考核语境同行时才判定。

用法（工作区根目录执行）：

    python3 .claude/scripts/check_eval_generalization.py                 # 校验 git 未提交的本体改动
    python3 .claude/scripts/check_eval_generalization.py --files a.md b.md
    python3 .claude/scripts/check_eval_generalization.py --base HEAD~1   # 指定比对基线
    python3 .claude/scripts/check_eval_generalization.py --json

发现问题时 exit 1。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_THRESHOLD = 30

# 只可能出现在考核语境的表述——出现即为应试痕迹。
EXAM_MARKERS = ('标准答案', '评测用例', '评测问题', '判分', '用例编号')

# 业务域里也可能是正当术语（评分类对象、问卷类场景）——只有与考核语境同行时才算应试。
CONTEXTUAL_EXAM_MARKERS = ('得分', '考点', '评分标准')
EXAM_CONTEXT_WORDS = ('评测', '用例', '判分', '标准答案', '考核', '本题', '该题', '这道题')

CASE_FIELD_PATTERN = re.compile(r'^\s*-\s*\*\*(问题|标准答案)\*\*[：:]\s*(.*)$')
NUMBER_TOKEN_PATTERN = re.compile(r'(?<!\d)\d{4,}(?!\d)')

# 知识包打包范围（与 ontology_checker.PACKAGED_SUBDIRS 一致）。
PACKAGED_SUBDIRS = ('object', 'operation', 'logic', 'rule', 'metric')


def normalize(text: str) -> str:
    """去掉空白与 markdown 装饰，只留可比对的实义字符。"""
    text = re.sub(r'```.*?```', '', text, flags=re.S)       # 代码块不参与比对
    text = re.sub(r'^---\n.*?\n---\n', '', text, flags=re.S)  # frontmatter
    text = re.sub(r'[\s*#`>|\[\]()_~]+', '', text)
    return text


def read_case_entries(workspace: Path, report: Path | None) -> tuple[list[str], list[str]]:
    """收集评测用例语料：(全部问题与标准答案, 仅标准答案)。支持同行及后续引用块（>）写法（M-03）。"""
    all_texts: list[str] = []
    answer_texts: list[str] = []

    report_path = report
    if report_path is None:
        candidates = sorted(
            (workspace / 'reports').glob('eval-*.md'),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        report_path = candidates[0] if candidates else None

    if not report_path or not report_path.is_file():
        return all_texts, answer_texts

    lines = report_path.read_text(encoding='utf-8').splitlines()
    idx = 0
    while idx < len(lines):
        m = CASE_FIELD_PATTERN.match(lines[idx])
        if not m:
            idx += 1
            continue
        field_name = m.group(1)
        parts: list[str] = []
        inline = m.group(2).strip()
        if inline:
            parts.append(inline)
        idx += 1
        while idx < len(lines):
            nxt = lines[idx]
            stripped = nxt.strip()
            if stripped.startswith('>'):
                parts.append(stripped.lstrip('>').strip())
                idx += 1
                continue
            if not stripped and parts:
                # 引用块间空行：若下一行仍是引用块则继续合并
                if idx + 1 < len(lines) and lines[idx + 1].strip().startswith('>'):
                    idx += 1
                    continue
                break
            if not stripped and not parts:
                idx += 1
                continue
            break
        value = '\n'.join(p for p in parts if p).strip()
        if value:
            all_texts.append(value)
            if field_name == '标准答案':
                answer_texts.append(value)

    return all_texts, answer_texts


def read_cases(workspace: Path, report: Path | None) -> list[str]:
    """收集评测用例语料：优先指定报告，否则取最新 eval 报告。"""
    all_texts, _ = read_case_entries(workspace, report)
    return all_texts


def added_text(workspace: Path, doc: Path, base: str | None) -> str:
    """文档本次新增的行文本；无 git 差异时退回全文。"""
    rel = str(doc.relative_to(workspace))
    cmd = ['git', '-c', 'core.quotepath=false', 'diff', '--no-ext-diff', '--unified=0']
    if base:
        cmd.append(base)
    cmd += ['--', rel]
    try:
        out = subprocess.run(  # NOSONAR(S4721) 固定的 git 参数列表，不经 shell
            cmd, cwd=workspace, text=True, capture_output=True, check=True,
        ).stdout
    except Exception:
        return doc.read_text(encoding='utf-8')
    added_lines = [
        line[1:] for line in out.splitlines()
        if line.startswith('+') and not line.startswith('+++')
    ]
    if added_lines:
        return '\n'.join(added_lines)
    return doc.read_text(encoding='utf-8')


def changed_docs(workspace: Path, base: str | None) -> list[Path]:
    """git 视角的本体文档改动；base 为 None 时取工作区全部未入库改动。"""
    def git(*args: str) -> list[str]:
        try:
            out = subprocess.run(  # NOSONAR(S4721) 固定的 git 参数列表，不经 shell
                # quotepath=false：中文路径不被转义成 "\345\272\224..." 形式
                ['git', '-c', 'core.quotepath=false', *args],
                cwd=workspace, text=True, capture_output=True, check=True,
            ).stdout
        except Exception:
            return []
        return [n.strip() for n in out.splitlines() if n.strip()]

    if base:
        names = git('diff', '--name-only', base)
    else:
        names = (
            git('diff', '--name-only')
            + git('diff', '--name-only', '--cached')
            + git('ls-files', '--others', '--exclude-standard')
        )

    docs = []
    for name in dict.fromkeys(names):
        if not name.endswith('.md'):
            continue
        parts = Path(name).parts
        if len(parts) >= 3 and parts[0] == 'ontology' and parts[1] in PACKAGED_SUBDIRS:
            path = workspace / name
            if path.is_file():
                docs.append(path)
    return docs


def longest_shared_run(doc_text: str, case_text: str, threshold: int) -> str | None:
    """返回文档与用例共有的最长连续片段（>= threshold 才算）。"""
    if len(doc_text) < threshold or len(case_text) < threshold:
        return None
    grams = {case_text[i:i + threshold] for i in range(len(case_text) - threshold + 1)}
    best = ''
    i = 0
    while i <= len(doc_text) - threshold:
        if doc_text[i:i + threshold] in grams:
            end = i + threshold
            while end < len(doc_text) and doc_text[end - threshold + 1:end + 1] in grams:
                end += 1
            run = doc_text[i:end]
            if len(run) > len(best):
                best = run
            i = end - threshold + 1
        else:
            i += 1
    return best or None


def exam_wording_hits(raw: str) -> list[str]:
    """命中的应试措辞。上下文型标记只在与考核语境同行时才算，避免误伤业务术语。"""
    hits = [m for m in EXAM_MARKERS if m in raw]
    for line in raw.splitlines():
        context = next((w for w in EXAM_CONTEXT_WORDS if w in line), None)
        if not context:
            continue
        for marker in CONTEXTUAL_EXAM_MARKERS:
            hit = f'{marker}（与「{context}」同行）'
            if marker in line and hit not in hits:
                hits.append(hit)
    return hits


def check(
    workspace: Path,
    docs: list[Path],
    cases: list[str],
    threshold: int,
    answer_cases: list[str] | None = None,
    base: str | None = None,
) -> list[dict]:
    findings: list[dict] = []
    norm_cases = [(c, normalize(c)) for c in cases]
    answer_numbers: set[str] = set()
    for ans in (answer_cases or ()):
        answer_numbers.update(NUMBER_TOKEN_PATTERN.findall(ans))

    for doc in docs:
        rel = str(doc.relative_to(workspace))
        raw = doc.read_text(encoding='utf-8')
        norm_doc = normalize(raw)

        for original, norm_case in norm_cases:
            run = longest_shared_run(norm_doc, norm_case, threshold)
            if run:
                findings.append({
                    'severity': '错误',
                    'file': rel,
                    'category': '应试痕迹',
                    'message': (
                        f'与评测用例存在 {len(run)} 字连续雷同："{run[:60]}"…… '
                        f'（用例片段："{original[:40]}"……）——请改写为普适业务知识表达，'
                        f'不要照抄用例问题或标准答案。'
                    ),
                })
                break  # 同一文档只报最先命中的用例，避免噪声

        hits = exam_wording_hits(raw)
        if hits:
            findings.append({
                'severity': '错误',
                'file': rel,
                'category': '应试措辞',
                'message': (
                    f'知识文档中出现面向考核的表述：{"、".join(hits)}——'
                    f'知识文档只描述业务本身，不引用评测语境。'
                ),
            })

        if answer_numbers:
            added = added_text(workspace, doc, base)
            matched = sorted(set(NUMBER_TOKEN_PATTERN.findall(added)) & answer_numbers)
            if matched:
                findings.append({
                    'severity': '警告',
                    'file': rel,
                    'category': '数值雷同',
                    'message': (
                        f'新增内容中出现与失分题标准答案相同的 4 位以上数字（{"、".join(matched[:5])}）——'
                        f'请确认是否为普适业务常量，切勿把用例答案数字写入知识文档。'
                    ),
                })
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(
        description='检查评测演进的知识修订是否泛化（无应试痕迹）。')
    parser.add_argument('--workspace', default='.', help='工作区根目录（默认当前目录）')
    parser.add_argument('--files', nargs='*', help='只检查这些文档（默认取 git 改动）')
    parser.add_argument('--base', help='git 比对基线（默认工作区未提交改动）')
    parser.add_argument('--report', help='评测报告路径（默认取最新 reports/eval-*.md）')
    parser.add_argument('--threshold', type=int, default=DEFAULT_THRESHOLD,
                        help=f'判定雷同的连续字符数（默认 {DEFAULT_THRESHOLD}）')
    parser.add_argument('--json', action='store_true', help='以 JSON 输出')
    args = parser.parse_args()

    workspace = Path(args.workspace).resolve()

    if args.files:
        docs = [(workspace / f).resolve() for f in args.files]
        docs = [d for d in docs if d.is_file()]
    else:
        docs = changed_docs(workspace, args.base)

    report = Path(args.report).resolve() if args.report else None
    cases, answer_cases = read_case_entries(workspace, report)

    if not cases:
        msg = '未找到评测用例语料（无 reports/eval-*.md），跳过校验。'
        print(json.dumps({'skipped': msg}, ensure_ascii=False) if args.json else f'⚠️  {msg}')
        return 0
    if not docs:
        msg = '本次没有打包范围内的本体文档改动，无需校验。'
        print(json.dumps({'skipped': msg}, ensure_ascii=False) if args.json else f'✅ {msg}')
        return 0

    findings = check(workspace, docs, cases, args.threshold, answer_cases=answer_cases, base=args.base)
    hard_errors = [item for item in findings if item.get('severity', '错误') == '错误']

    if args.json:
        print(json.dumps(findings, ensure_ascii=False))
    else:
        scope = f'{len(docs)} 个文档 / {len(cases)} 条用例语料'
        if not findings:
            print(f'✅ 泛化性校验通过（{scope}，无原文雷同与应试措辞）')
        else:
            prefix = '❌' if hard_errors else '⚠️ '
            print(f'{prefix} 泛化性校验发现 {len(findings)} 个问题（{scope}）：')
            for f in findings:
                print(f'  - [{f["category"]}] {f["file"]}：{f["message"]}')
    return 1 if hard_errors else 0


if __name__ == '__main__':
    sys.exit(main())
