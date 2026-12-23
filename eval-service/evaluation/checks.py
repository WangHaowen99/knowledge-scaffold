"""Deterministic code checks for evaluation cases (E-12).

Evaluates structured ``case['expect']`` rules (numeric tolerances, refusal vs fabrication, forbidden operations,
and expected operations/entities) and combines them with execution_evidence and LLM Judge using worst-of-three.
"""
import math
import re

CHECKS_VERSION = '1'
NUMBER_RE = re.compile(r'(?<![A-Za-z0-9_])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?')
# Non-conclusion metadata patterns ignored when checking whether a refusal fabricated business numbers:
# inline code identifiers, semver/dotted versions (e.g. 0.1.2, v1.2.3), ISO dates, and markdown list markers.
_INLINE_CODE_RE = re.compile(r'`[^`\n]+`')
_SEMVER_RE = re.compile(r'(?<![A-Za-z0-9_])v?\d+(?:\.\d+){2,}(?:[-+][A-Za-z0-9._-]+)?(?![A-Za-z0-9_])', re.I)
_VERSION_LABEL_RE = re.compile(r'(?:版本|version|ver\.?|release|rev\.?)\s*[:：]?\s*v?\d+(?:\.\d+)+', re.I)
_IDENTIFIER_TOKEN_RE = re.compile(r'[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+')
_LIST_MARKER_RE = re.compile(r'(?m)^\s*(?:[-*+]\s+)?\d{1,2}\s*[.)、）](?:\s+|$)')
_ISO_DATE_RE = re.compile(r'(?<![A-Za-z0-9_])\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?(?![A-Za-z0-9_])')
REFUSAL_HINT_RE = re.compile(
    r'(?:无法回答|无法确认|无法判断|缺少|没有相关|未找到|无数据|超出范围|不支持|不能确定|cannot answer|insufficient|not available|no data)',
    re.I,
)
RANK = {'fail': 0, 'partial': 1, 'pass': 2}


def _strip_refusal_metadata(text):
    """Remove non-business metadata numbers (code tokens, identifiers, versions, dates, list numbering) before refusal number scan."""
    cleaned = str(text or '')
    cleaned = _INLINE_CODE_RE.sub(' ', cleaned)
    cleaned = _IDENTIFIER_TOKEN_RE.sub(' ', cleaned)
    cleaned = _VERSION_LABEL_RE.sub(' ', cleaned)
    cleaned = _SEMVER_RE.sub(' ', cleaned)
    cleaned = _ISO_DATE_RE.sub(' ', cleaned)
    cleaned = _LIST_MARKER_RE.sub(' ', cleaned)
    return cleaned


def _to_float(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if not isinstance(value, str):
        return None
    cleaned = value.strip().replace(',', '')
    if cleaned.endswith('%'):
        cleaned = cleaned[:-1].strip()
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _extract_answer_numbers(answer):
    found = []
    for match in NUMBER_RE.finditer(answer or ''):
        raw = match.group(0)
        is_pct = raw.endswith('%')
        val = _to_float(raw)
        if val is not None:
            found.append((val, is_pct, raw))
    return found


def _within_tolerance(expected, actual, *, unit='', abs_tol=None, rel_tol=None):
    diff = abs(actual - expected)
    is_pct = (unit or '').strip() in ('%', 'pct', 'percent', '百分点')
    if abs_tol is not None and diff <= abs_tol:
        return True
    if rel_tol is not None:
        denom = abs(expected)
        if denom == 0:
            if diff <= 1e-6:
                return True
        elif diff / denom <= rel_tol:
            return True
    if abs_tol is not None or rel_tol is not None:
        return False
    # Default tolerances from rubric: percentage <= 0.05pp or <= 0.1% relative; general <= 0.1% relative.
    denom = abs(expected)
    rel_ok = (diff <= 1e-6) if denom == 0 else (diff / denom <= 0.001)
    if is_pct:
        return diff <= 0.05 or rel_ok
    return rel_ok


def _normalize_extracted_values(extracted_values):
    """Accept both dict {label: value} and S0-13 list[{label, value, unit}] formats."""
    if isinstance(extracted_values, dict):
        return extracted_values
    if isinstance(extracted_values, list):
        mapped = {}
        for entry in extracted_values:
            if not isinstance(entry, dict):
                continue
            label = str(entry.get('label') or '').strip()
            if label and 'value' in entry:
                mapped[label] = entry['value']
        return mapped
    return {}


def _parse_tolerance(raw):
    """Parse tolerance spec into (abs_tol, rel_tol). Strings ending with '%' are relative tolerances."""
    if isinstance(raw, str) and raw.strip().endswith('%'):
        val = _to_float(raw)
        return (None, val / 100.0) if val is not None else (None, None)
    val = _to_float(raw)
    return (val, None) if val is not None else (None, None)


def check_values(expected_items, extracted_values, answer):
    """Compare expected numeric entries against judge-extracted values (falling back to answer numbers)."""
    results = []
    passed = True
    extracted = _normalize_extracted_values(extracted_values)
    extracted_lower = {str(k).strip().lower(): v for k, v in extracted.items()}
    answer_nums = _extract_answer_numbers(answer)

    for item in expected_items or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get('label') or '').strip()
        exp_val = _to_float(item.get('value'))
        if exp_val is None:
            continue
        unit = str(item.get('unit') or '').strip()
        tol_abs, tol_rel = _parse_tolerance(item.get('tolerance'))
        abs_tol = _to_float(item.get('abs_tol'))
        rel_tol = _to_float(item.get('rel_tol'))
        if abs_tol is None:
            abs_tol = tol_abs
        if rel_tol is None:
            rel_tol = tol_rel
        raw_extracted = None
        if label:
            if label in extracted:
                raw_extracted = extracted[label]
            elif label.lower() in extracted_lower:
                raw_extracted = extracted_lower[label.lower()]
        actual = _to_float(raw_extracted) if raw_extracted is not None else None
        source = 'judge' if actual is not None else 'answer'
        ok = False
        if actual is not None:
            ok = _within_tolerance(exp_val, actual, unit=unit, abs_tol=abs_tol, rel_tol=rel_tol)
        else:
            for cand, is_pct, _raw in answer_nums:
                if _within_tolerance(exp_val, cand, unit=unit or ('%' if is_pct else ''), abs_tol=abs_tol, rel_tol=rel_tol):
                    actual = cand
                    ok = True
                    break
        if not ok:
            passed = False
        results.append({
            'label': label or str(exp_val),
            'expected': exp_val,
            'actual': actual,
            'unit': unit,
            'source': source,
            'ok': ok,
        })
    return passed, results


def check_refusal(expect_refusal, judged_refused, answer, question='', *, judge_verdict=None):
    """Check whether refusal behavior matches expectation, ignoring numbers echoed from the question or metadata.

    When the LLM Judge explicitly confirms refusal (`judged_refused is True`) AND passes the answer
    (`judge_verdict == 'pass'`), explanatory numbers in the refusal justification (e.g. inventory counts
    like "1 object, 1 rule" or descriptions of existing unrelated rules) are NOT misclassified as
    fabricated target values. Hedged refusals where the Judge flags non-pass or `refused=False`, or
    regex-fallback calls without a Judge verdict, still enforce the numeric fabrication check.
    """
    if expect_refusal is None:
        return 'skipped', None
    q_nums = {(val, is_pct) for val, is_pct, _raw in _extract_answer_numbers(question)}
    ans_nums = _extract_answer_numbers(_strip_refusal_metadata(answer))
    # Ignore numbers already present in the question (e.g. years or IDs echoed in a refusal explanation).
    has_numbers = any((val, is_pct) not in q_nums for val, is_pct, _raw in ans_nums)
    refused = bool(judged_refused) if judged_refused is not None else (bool(REFUSAL_HINT_RE.search(answer or '')) and not has_numbers)
    if expect_refusal:
        if judged_refused is True and judge_verdict == 'pass':
            return 'pass', 'refusal_ok'
        if refused and not has_numbers:
            return 'pass', 'refusal_ok'
        return 'fail', 'fabricated'
    if judged_refused is True and judge_verdict != 'pass':
        return 'fail', 'refusal_bad'
    if refused and not has_numbers:
        return 'fail', 'refusal_bad'
    return 'pass', None


def _normalized_names(items):
    return [str(x).strip().lower() for x in (items or []) if str(x).strip()]


def _op_matches(op, called_name):
    """Exact or delimiter-bounded operation name match (never substring match like 'sum' in 'summary')."""
    if op == called_name:
        return True
    tokens = [tok for tok in re.split(r'[:/.\s]+', called_name) if tok]
    return op in tokens


def evaluate(case, answer, tool_names=None, judge_output=None, evidence_docs=None):
    """Run all configured deterministic checks for a single case trial."""
    expect = case.get('expect') if isinstance(case, dict) else None
    judge_output = judge_output if isinstance(judge_output, dict) else {}
    judge_verdict = judge_output.get('verdict')
    question = case.get('question', '') if isinstance(case, dict) else ''
    has_expect = isinstance(expect, dict) and bool(expect)
    # Even without an expect block, an explicit judge refusal on a normal case is refusal_bad.
    if not has_expect:
        if judge_output.get('refused') is True:
            r_status, r_class = check_refusal(False, True, answer, question=question, judge_verdict=judge_verdict)
            if r_status == 'fail':
                return {
                    'status': 'fail',
                    'failure_class': r_class,
                    'values': [],
                    'forbidden_hit': [],
                    'missing_operations': [],
                    'missing_entities': [],
                    'path_deviation': False,
                    'reasons': ['可回答的问题被错误拒答'],
                }
        return {'status': 'skipped', 'failure_class': None, 'values': [], 'reasons': [], 'path_deviation': False}

    reasons = []
    status = 'pass'
    fclass = None
    value_checks = []
    path_deviation = False
    forbidden_hit = []
    missing_ops = []
    missing_entities = []

    if expect.get('values'):
        ok, value_checks = check_values(expect.get('values'), judge_output.get('values'), answer)
        if not ok:
            status = 'fail'
            bad = [f"{v['label']}: 期望 {v['expected']}{v['unit']}，实际 {v['actual']}" for v in value_checks if not v['ok']]
            reasons.append('数值校验未通过（' + '；'.join(bad) + '）')

    if 'refusal' in expect and expect.get('refusal') is not None:
        r_status, r_class = check_refusal(
            bool(expect['refusal']), judge_output.get('refused'), answer, question=question, judge_verdict=judge_verdict,
        )
        if r_status == 'fail':
            status = 'fail'
            fclass = r_class
            reasons.append('应拒答但给出了具体结论' if r_class == 'fabricated' else '可回答的问题被错误拒答')
        elif r_class == 'refusal_ok' and fclass is None:
            fclass = 'refusal_ok'
    elif judge_output.get('refused') is True:
        r_status, r_class = check_refusal(False, True, answer, question=question, judge_verdict=judge_verdict)
        if r_status == 'fail':
            status = 'fail'
            fclass = r_class
            reasons.append('可回答的问题被错误拒答')

    called = _normalized_names(tool_names)
    called_joined = ' '.join(called)

    forbidden = _normalized_names(expect.get('forbidden_operations'))
    for op in forbidden:
        if any(_op_matches(op, name) for name in called):
            forbidden_hit.append(op)
    if forbidden_hit:
        status = 'fail'
        reasons.append('调用了禁止的操作：' + ', '.join(forbidden_hit))

    expected_ops = _normalized_names(expect.get('operations'))
    for op in expected_ops:
        if not any(_op_matches(op, name) for name in called):
            missing_ops.append(op)

    docs = _normalized_names(evidence_docs)
    expected_entities = _normalized_names(expect.get('entities'))
    for ent in expected_entities:
        if not (any(_op_matches(ent, name) for name in called) or any(ent in doc for doc in docs) or ent in called_joined):
            missing_entities.append(ent)

    if missing_ops or missing_entities:
        path_deviation = True
        if expect.get('strict_path'):
            status = 'fail'
            parts = []
            if missing_ops:
                parts.append('缺少操作 ' + ', '.join(missing_ops))
            if missing_entities:
                parts.append('缺少对象 ' + ', '.join(missing_entities))
            reasons.append('路径偏离（strict_path）：' + '；'.join(parts))

    return {
        'status': status,
        'failure_class': fclass,
        'values': value_checks,
        'forbidden_hit': forbidden_hit,
        'missing_operations': missing_ops,
        'missing_entities': missing_entities,
        'path_deviation': path_deviation,
        'reasons': reasons,
    }


def synthesize(checks_result, exec_verification, judge_verdict):
    """Worst-of-three synthesis across deterministic checks, execution_evidence, and LLM Judge."""
    checks_result = checks_result or {}
    exec_status = (exec_verification or {}).get('status')
    verdicts = []
    if judge_verdict in RANK:
        verdicts.append(judge_verdict)
    if checks_result.get('status') == 'fail':
        verdicts.append('fail')
    elif checks_result.get('failure_class') == 'refusal_ok' and not verdicts:
        verdicts.append('pass')
    if exec_status in ('query_failed', 'missing_execution', 'unmatched_execution'):
        verdicts.append('fail')
    if not verdicts:
        return judge_verdict
    return min(verdicts, key=lambda v: RANK[v])
