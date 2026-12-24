"""Evaluation report, answers and context artifacts of a stopped run, kept in the legacy report format.

onto-modeling copies these files into a project workspace for /ontology-evolution, which parses
``reports/eval-*.md`` (per-case details and tool-failure lines) and check_eval_generalization.py, which
reads the ``- **问题**：`` lines. The layout therefore mirrors the legacy modeling report.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from .core import canonical, digest

ACTIVE = ('queued', 'preparing', 'running', 'cancelling')
# Stems sort by time like the legacy eval-<YYYYMMDD-HHMMSS> names; the run prefix avoids same-second clashes.
STEM = re.compile(r'^eval-\d{8}-\d{6}-[a-f0-9]{6}$')
CHINA = timezone(timedelta(hours=8))
LIMITS = {'report.md': 8 * 1024 * 1024, 'answers.json': 8 * 1024 * 1024,
          'context.json': 2 * 1024 * 1024, 'suggestions.md': 256 * 1024,
          # Modeling's copies (modeling_export): never larger than the originals.
          'report.modeling.md': 8 * 1024 * 1024, 'answers.modeling.json': 8 * 1024 * 1024,
          'suggestions.modeling.md': 256 * 1024}
MARKS = {'pass': '✅', 'partial': '⚠️', 'fail': '❌', 'manual': '📝'}
QUESTION_CHARS, REFERENCE_CHARS, ANSWER_CHARS, REASON_CHARS = 1000, 1500, 600, 1000
FULL_ANSWER_CHARS = 8000
STATUS_REASONS = {
    'pending': '本用例未执行（轮次已结束）',
    'unknown': '本用例未取得可核验结果：远端提交尚未对账',
    'executing': '本用例未取得可核验结果：远端执行尚未结束',
    'cancelled': '本用例已随评测停止而取消',
    'answer_ready': '已获得回答但尚未判分',
}
STOP_REASONS = {'cancelled': '评测已停止', 'failed': '评测失败', 'interrupted': '评测已中断', 'waiting_auth': '评测等待重新授权'}

# 「工具失败」摘要与旧链路一致：逐用例限量，抽取错误码、问题码与字段路径，并脱敏。
TOOL_FAILURES_PER_CASE = 5
TOOL_FAILURE_DETAIL_CHARS = 240
TOOL_FAILURE_CASE_CHARS = 1500
_JSON_CODE_RE = re.compile(r'"(?:code|error_code)"\s*:\s*"([A-Z][A-Z0-9_]{2,79})"')
_ERROR_CODE_RE = re.compile(
    r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_(?:FAILED|ERROR|DENIED|TIMEOUT|STALLED|INVALID"
    r"|NOT_FOUND|UNAVAILABLE|EXCEEDED|REJECTED|MISSING)\b")
_ISSUE_RE = re.compile(r'"code"\s*:\s*"([a-z][a-z0-9_]*)"\s*,\s*"path"\s*:\s*"([^"]{1,240})"')
_JSON_MESSAGE_RE = re.compile(r'"message"\s*:\s*"([^"]{1,500})"')
_EXIT_CODE_RE = re.compile(r'exited with code (-?\d+)', re.IGNORECASE)
_SECRET_PATTERNS = (
    (re.compile(r'(?i)\bbearer\s+[\w.~+/=-]+'), 'Bearer ***'),
    (re.compile(r'\beyJ[\w-]+\.[\w-]+\.[\w-]+'), '***'),
    (re.compile(r'(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)'
                r'("?\s*[=:]\s*"?)[^\s"\',;}]+'), r'\1\2***'),
)


def redact(text):
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def clip(text, limit):
    text = str(text or '')
    return text if len(text) <= limit else text[:limit] + '…（已截断）'


def failed_first(calls, limit):
    """At most ``limit`` recorded tool calls in call order; when some must go, failed calls are kept first."""
    if len(calls) <= limit:
        return calls
    kept = sorted(range(len(calls)), key=lambda i: (calls[i].get('status') != 'failed', i))[:limit]
    return [calls[i] for i in sorted(kept)]


def tool_failure_line(failure):
    """One tool failure: tool · error code · issue codes and field paths · exit code · bounded detail."""
    tool = str(failure.get('tool_name') or '未知工具').replace('`', '').strip()[:64] or '未知工具'
    raw = str(failure.get('error') or '').strip()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    parsed = parsed if isinstance(parsed, dict) else {}
    error = parsed.get('error') if isinstance(parsed.get('error'), dict) else parsed
    code = str(error.get('code') or error.get('error_code') or '').strip()
    issues = [f"{issue.get('code')} {issue.get('path') or ''}".strip()
              for issue in error.get('issues') or [] if isinstance(issue, dict) and issue.get('code')] \
        if isinstance(error.get('issues'), list) else []
    if parsed:
        top = parsed.get('error')
        pieces = (error.get('message'), top if isinstance(top, str) else '', error.get('stderr') or parsed.get('stderr'))
        message = ' '.join(str(v) for v in pieces if v)
    else:
        match = _JSON_MESSAGE_RE.search(raw)
        message = match.group(1) if match else raw
    if not code:
        match = _JSON_CODE_RE.search(raw) or _ERROR_CODE_RE.search(raw)
        code = (match.group(1) if match and match.re is _JSON_CODE_RE else match.group(0)) if match else ''
    if not issues:
        issues = [f'{issue} {path}' for issue, path in _ISSUE_RE.findall(raw)]
    parts = [f'`{tool}`']
    if code:
        parts.append(f'`{code[:80]}`')
    if issues:
        parts.append('问题：' + '、'.join(f"`{redact(issue).replace('`', '')}`" for issue in list(dict.fromkeys(issues))[:6]))
    exit_code = _EXIT_CODE_RE.search(raw)
    if exit_code:
        parts.append(f'退出码 {exit_code.group(1)}')
    detail = ' '.join(redact(message).split())
    if detail:
        parts.append('详情：' + (detail[:TOOL_FAILURE_DETAIL_CHARS] + '…' if len(detail) > TOOL_FAILURE_DETAIL_CHARS else detail))
    return ' · '.join(parts)


def tool_failure_lines(trace):
    """Nested list lines of one case's 「工具失败」 section; empty when there is nothing to report."""
    if not isinstance(trace, dict):
        return []
    failures = [item for item in trace.get('tool_failures') or [] if isinstance(item, dict)]
    lines = []
    if failures:
        counted = {}
        for failure in failures:
            line = tool_failure_line(failure)
            counted[line] = counted.get(line, 0) + 1
        for line, times in list(counted.items())[:TOOL_FAILURES_PER_CASE]:
            lines.append(f'  - {line}' + (f'（×{times}）' if times > 1 else ''))
        if len(counted) > TOOL_FAILURES_PER_CASE:
            lines.append(f'  - …另有 {len(counted) - TOOL_FAILURES_PER_CASE} 类失败未列出')
        if trace.get('tool_calls'):
            lines.append(f"  - 本用例共调用工具 {trace['tool_calls']} 次，失败 {len(failures)} 次")
    if trace.get('status') == 'unavailable':
        reason = ' '.join(redact(str(trace.get('error') or '原因未知')).split())[:160]
        lines.append(f'  - 执行轨迹未取到（{reason}），工具失败情况未知')
    kept, used = [], 0
    for line in lines:
        if used + len(line) > TOOL_FAILURE_CASE_CHARS:
            kept.append('  - …（已截断）')
            break
        kept.append(line)
        used += len(line)
    return kept


def outcome(case):
    """Stable verdicts; manual includes missing references and unverifiable execution."""
    judgement = case.get('override') or case.get('judgement')
    if judgement and case.get('answer'):
        reason = judgement.get('reason') or ''
        return judgement['verdict'], reason + ('（人工改判）' if case.get('override') else '')
    if case.get('answer_admission'):
        return 'manual', case['answer_admission']['reason']
    if case.get('status') == 'manual' and case.get('answer'):
        verification = case.get('execution_verification') or {}
        return 'manual', verification.get('reason') or '无参考答案，待人工判定'
    if case.get('status') == 'settled':
        cat = case.get('category')
        if cat in ('pass', 'refusal_ok'):
            return 'pass', '多次作答聚合通过'
        if cat == 'partial':
            return 'partial', '多次作答聚合部分通过'
        if cat == 'clarify':
            if case.get('allow_clarification'):
                return 'pass', '允许追问情形下提出澄清，多次作答聚合通过'
            return 'fail', '智能体未给出题目要求的有效结论（以追问或缺少输入替代作答，多次作答聚合判为失败）'
        if cat in ('fail', 'fabricated', 'refusal_bad', 'exec_pkg'):
            return 'fail', f'多次作答聚合未通过（{cat}）'
        if cat == 'manual':
            return 'manual', '多次作答均为待人工判定，未形成有效自动判分'
        if cat == 'judge_error':
            return 'error', '判分失败：多次作答均未取得有效判分'
        if cat == 'exec_env':
            return 'error', '执行异常：多次作答均受环境异常影响'
        stability = case.get('stability')
        if stability == 'stable_pass':
            return 'pass', '多次作答稳定通过'
        if stability in ('stable_fail', 'unstable'):
            return 'fail', '多次作答聚合未通过'
    error = case.get('error') if isinstance(case.get('error'), dict) else {}
    message = str(error.get('message') or '').strip()
    if case.get('status') == 'judge_error':
        return 'error', '判分失败：' + (message or '判分模型未返回结果')
    return 'error', message or STATUS_REASONS.get(case.get('status'), '本用例未取得有效回答或判分')


def summarize(run):
    from .scoring import summarize as scored
    return scored(run)


def user_suggestions(run):
    """Suggestions consumer users made about the package, kept with a feedback run."""
    return list((run.get('feedback') or {}).get('suggestions') or [])


def has_results(run):
    if run.get('origin') == 'consumer_feedback':
        return run['status'] == 'completed' and bool(run['cases'] or user_suggestions(run))
    return any(case.get('answer') or case.get('answer_admission') or case.get('status') in ('execution_error', 'judge_error')
               for case in run['cases'])


def fingerprint(run):
    """Changes whenever the report would change: run status, answers, judgements and overrides."""
    return digest([run['status'], [[c.get('status'), c.get('category'), c.get('stability'), bool(c.get('answer')), c.get('judgement'), c.get('override'),
                                    (c.get('error') or {}).get('message') if isinstance(c.get('error'), dict) else None,
                                    c.get('execution_verification'), c.get('answer_judgement'), c.get('answer_admission')]
                                   for c in run['cases']]])


def new_stem(run_id, now):
    return 'eval-' + datetime.fromtimestamp(now, CHINA).strftime('%Y%m%d-%H%M%S') + '-' + run_id[:6]


def nested_quote(text):
    return '\n'.join(f'  > {line}' if line else '  >' for line in (str(text).splitlines() or ['（无）']))


def model_details(run):
    model = run.get('model') or {}
    if not model.get('id'):
        return []
    params = model.get('parameters')
    details = [f"> 问答模型：{model['id']} · 配置修订：{model.get('revision') or '未记录'}"]
    if not params:
        return details + ['> 推理参数：未记录']
    entries = [f"{key}={value if value is not None else 'N/A'}" for key, value in params.items()]
    return details + ['> 推理参数：' + ' · '.join(entries)]


def render_report(run, stem, now):
    summary = summarize(run)
    base = run.get('base_ref') or {}
    ran = run.get('package_ref') or {}
    version = base.get('version') or ran.get('version') or ''
    lines = [f"# 数据评测报告 — {datetime.fromtimestamp(now, CHINA).strftime('%Y-%m-%d %H:%M')}", '',
             '> 评测方式：独立评测服务从 Hub 固定版本取包，由智能体逐用例问答，LLM Judge 判分',
             f"> 轮次：{run['id']}（评测服务的评测轮次，可在评测页「评测任务」中追溯）"]
    if version:
        lines.append(f'> 知识包版本：{version}' + (f"；实际运行评测快照 {ran['version']}（mapping 由评测数据源生成）"
                                                if ran.get('version') and ran['version'] != version else ''))
    lines.extend(model_details(run))
    if run.get('data_source_name'):
        lines.append(f"> 数据源：{run['data_source_name']}")
    if run.get('eval_set_name'):
        lines.append(f"> 评测集：{run['eval_set_name']}")
    if run['status'] != 'completed':
        error = run.get('error') if isinstance(run.get('error'), dict) else {}
        reason = str(error.get('message') or run.get('message') or STOP_REASONS.get(run['status'], run['status']))
        executed = sum(1 for case in run['cases'] if case.get('answer'))
        lines.append(f"> ⚠️ 轮次异常终止：{' '.join(reason.split())[:300]}（已执行 {executed}/{summary['total']} 条，"
                     '未执行的用例计为异常）')
    score = summary['score']
    strict_score = summary.get('strict_score')
    categories = summary.get('categories') or {}
    technical = summary['result_status'] != 'complete'
    outcome_text = {'unavailable': '未形成有效评测', 'partial': '部分有效，存在技术异常', 'complete': '评测完成'}[summary['result_status']]
    counts = f"- 通过 {summary['pass']} / 部分 {summary['partial']} / 失败 {summary['fail']} / 异常 {summary['error']}"
    cat_parts = [f'{k}={v}' for k, v in categories.items() if v]
    holdout_count = sum(1 for c in run['cases'] if c.get('holdout'))
    lines += ['', '## 总览', '', f"- 用例：{summary['total']}",
              counts + (f" / 待人工判定 {summary['manual']}" if summary['manual'] else ''),
              f'- 结果状态：{outcome_text}',
              f"- 有效判分：{summary['valid']}/{summary['total']}；技术异常不计为业务答错，不进入得分分母。"
              + ('待人工判定含无参考答案或执行依据无法核实的用例，同样不计入；请同时查看有效判分覆盖率。' if summary['manual'] else ''),
              (f"- 主分（严格通过率）：**{strict_score}**（口径 {summary.get('strict_score_basis', 'v1')}）"
               if strict_score is not None else '- 主分（严格通过率）：未形成有效评测'),
              (f"- {'有效用例得分' if technical else '综合得分'}：**{score}**（仅 {summary['valid']} 条有效用例，pass=1、partial=0.5 加权）"
               if score is not None else '- 得分：未形成有效评测（不是 0 分）'),
              *([f"- 失败分类统计：{' · '.join(cat_parts)}"] if cat_parts else []),
              *([f"- 留出题：{holdout_count} 条（已封存，仅计入汇总不展示明细）"] if holdout_count else []),
              '', '## 逐用例明细', '']
    for index, case in enumerate(run['cases'], 1):
        if case.get('holdout'):
            continue
        verdict, reason = outcome(case)
        answer = str(case.get('answer') or '')
        display = answer[:ANSWER_CHARS]
        # Outside the answer quote: these describe the answer, they are not part of it.
        meta = ['', f"  - **原始回答长度**：{len(answer)} 字符；是否截断：{'是' if len(answer) > len(display) else '否'}"]
        if len(answer) > len(display):
            meta.append(f'  - **完整回答**：[按结果 ID 查看附件](reports/{stem}.answers.json#case-{index})')
        lines += [f"### {index}. {MARKS.get(verdict, '🛑')} {verdict}", '',
                  # One line: check_eval_generalization.py collects the corpus from these lines.
                  f"- **问题**：{clip(' '.join(str(case.get('question') or '').split()), QUESTION_CHARS)}", '',
                  '- **标准答案**：', '', nested_quote(clip(case.get('reference'), REFERENCE_CHARS) or '（无）'), '',
                  '- **智能体回答**：', '', nested_quote(display or '（无）'), '\n'.join(meta), '',
                  '- **判分理由**：', '', nested_quote(clip(reason, REASON_CHARS) or '（无）'), '']
        verification = case.get('execution_verification')
        if verification:
            requirement = case.get('execution_requirement') or {}
            lines += ['- **执行要求**：' + str(requirement.get('mode', 'auto')),
                      '- **执行依据核验**：' + verification['status'] + ' · ' + clip(verification.get('reason'), REASON_CHARS), '']
        if case.get('answer_judgement'):
            answer_judgement = case['answer_judgement']
            lines += ['- **答案内容原判**：' + answer_judgement['verdict'] + ' · ' + clip(answer_judgement.get('reason'), REASON_CHARS), '']
        if case.get('answer_admission'):
            admission = case['answer_admission']
            lines += ['- **回答状态**：' + admission['status'] + ' · ' + clip(admission['reason'], REASON_CHARS), '']
        failures = [] if verdict == 'pass' else tool_failure_lines(case.get('trace'))
        if failures:
            lines += ['- **工具失败**：', '', *failures, '']
    return '\n'.join(lines)


def render_answers(run):
    """Full answers by result ID; each answer and the whole file stay bounded."""
    answers, used = [], 0
    for index, case in enumerate(run['cases'], 1):
        if case.get('holdout'):
            continue
        verdict, reason = outcome(case)
        answer = str(case.get('answer') or '')
        kept = answer[:FULL_ANSWER_CHARS] if used < LIMITS['answers.json'] // 2 else answer[:ANSWER_CHARS]
        used += len(kept.encode()) + len(str(case.get('question') or '').encode())
        answers.append({'resultId': f'case-{index}', 'question': str(case.get('question') or ''), 'finalAnswer': kept,
                        'originalLength': len(answer), 'truncated': len(kept) < len(answer),
                        'sha256': hashlib.sha256(answer.encode('utf-8')).hexdigest(), 'verdict': verdict, 'reason': reason})
        for key in ('execution_requirement', 'execution_verification', 'answer_judgement', 'answer_admission', 'evidence'):
            if key in case:
                answers[-1][key] = case[key]
    return json.dumps({'roundId': run['id'], 'answers': answers}, ensure_ascii=False, indent=2)


def tables(store, run):
    """Data source table headers only, never row values; at most 100 tables of 256 columns."""
    snapshot = (run.get('source') or {}).get('tables_snapshot')
    if not snapshot:
        return {}
    value = store.decrypt(snapshot)
    return {name: list(table.get('columns') or [])[:256] for name, table in list(value.items())[:100] if isinstance(table, dict)}


def render_context(store, run, stem, revision, summary):
    base = run.get('base_ref') or {}
    ran = run.get('package_ref') or {}
    return canonical(dict(run_id=run['id'], revision=revision, stem=stem,
                          ontology_id=base.get('ontology_id') or ran.get('ontology_id'),
                          release_id=base.get('release_id') or ran.get('release_id'),
                          version=base.get('version') or ran.get('version'), package_version=ran.get('version'),
                          name=ran.get('name'), status=run['status'], finished_at=run.get('finished_at'),
                          summary=summary, tables=tables(store, run), origin=run.get('origin') or 'evaluation',
                          **({'feedback': {key: (run.get('feedback') or {}).get(key) for key in ('stats', 'window', 'excluded')}}
                             if run.get('origin') == 'consumer_feedback' else {})))


def fit(name, text):
    """Truncate an artifact at a line boundary so it never exceeds its documented size."""
    raw = text.encode('utf-8')
    if len(raw) <= LIMITS[name]:
        return text
    cut = raw[:LIMITS[name] - 64].decode('utf-8', 'ignore')
    return cut[:cut.rfind('\n')] + '\n\n> …（内容超过上限，已截断）\n'
