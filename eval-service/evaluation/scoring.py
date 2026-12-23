"""Counts, failure classification (E-10) and scores of a run.

``score`` keeps its meaning: pass 1, partial 0.5, over judged cases. ``strict_score`` is the main score
(basis ``v1``): passed cases over valid cases, partial counting 0, excluding ``exec_env``, ``judge_error``
and ``manual`` from the denominator while counting ``exec_pkg``, disallowed ``clarify``, ``fabricated`` and
``refusal_bad`` as failures.
"""
import re

from . import artifacts
from .core import transient

STRICT_BASIS = 'v1'
ENV_FAILURE_MAX_RATE = 0.05
UNCLASSIFIED_WARN_RATE = 0.05
DETAIL = ('pass', 'partial', 'fail', 'execution_error', 'judge_error', 'manual', 'cancelled', 'pending')
EXCLUDED_FROM_STRICT = frozenset(('exec_env', 'judge_error', 'manual', 'pending', 'executing', 'unknown', 'cancelled'))

ENV_ERROR_RE = re.compile(
    r'(?:timeout|timed out|超时|401|403|429|50[0234]|5\d{2}|connection|connect|refused|reset by peer|'
    r'unreachable|network|模型未配置|model_unconfigured|service_unavailable|rate.?limit|quota|auth|unauthorized|forbidden|'
    r'login_expired|service_restarted|consumer_unreachable|gateway)',
    re.I,
)
PKG_ERROR_RE = re.compile(
    r'(?:参数校验|argument|validation|invalid.?param|non-?zero exit|exit code|returncode|traceback|'
    r'no such table|no such column|table .* does not exist|column .* does not exist|unknown column|'
    r'syntax error|sql.?error|script.?failed|tool.?error|schema.?mismatch)',
    re.I,
)
ADMISSION_CLARIFY = frozenset(('missing_input', 'unnecessary_clarification'))
ADMISSION_MANUAL = frozenset(('unverifiable', 'incomplete'))


def percent(part, whole):
    return round(part * 100 / whole) if whole else None


def _error_text(item):
    parts = []
    err = item.get('error')
    if isinstance(err, dict):
        parts.extend(str(err.get(k) or '') for k in ('code', 'message', 'phase', 'detail'))
    elif isinstance(err, str):
        parts.append(err)
    for fail in item.get('tool_failures') or []:
        if isinstance(fail, dict):
            parts.extend(str(fail.get(k) or '') for k in ('code', 'message', 'detail', 'error', 'tool'))
        else:
            parts.append(str(fail))
    ev = item.get('execution_verification')
    if isinstance(ev, dict):
        parts.extend(str(ev.get(k) or '') for k in ('status', 'reason', 'detail'))
    return ' '.join(p for p in parts if p)


def _is_env_error(item):
    err = item.get('error')
    if isinstance(err, dict):
        status = err.get('upstream_status') or err.get('status')
        if isinstance(status, int) and (status in (401, 403, 408, 429) or status >= 500):
            return True
        if err.get('retryable') or err.get('phase') in ('authorization', 'transport', 'configuration'):
            return True
        code = str(err.get('code') or '')
        if code in ('timeout', 'consumer_timeout', 'upstream_unavailable', 'login_expired',
                    'model_unconfigured', 'rate_limited', 'service_restarted'):
            return True
    text = _error_text(item)
    return bool(text and ENV_ERROR_RE.search(text))


def _is_pkg_error(item):
    ev_status = (item.get('execution_verification') or {}).get('status')
    if ev_status == 'query_failed' and not _is_env_error(item):
        return True
    text = _error_text(item)
    return bool(text and PKG_ERROR_RE.search(text))


def failure_class(case_or_trial):
    """Classify one case or trial per E-10 rules. Returns (category, unclassified_bool)."""
    if not isinstance(case_or_trial, dict):
        return 'manual', False

    # Explicit stored failure_class from checks (fabricated / refusal_bad / refusal_ok) takes priority if present
    checks_fc = (case_or_trial.get('checks') or {}).get('failure_class')
    stored_fc = case_or_trial.get('failure_class')

    status = case_or_trial.get('status')
    if status in ('pending', 'executing', 'unknown', 'cancelled') and not case_or_trial.get('judgement') and not case_or_trial.get('override'):
        return status, False
    admission = case_or_trial.get('answer_admission')
    if isinstance(admission, dict):
        admission_state = admission.get('state') or admission.get('status')
    else:
        admission_state = admission

    judgement = case_or_trial.get('override') or case_or_trial.get('judgement')
    verdict = judgement.get('verdict') if isinstance(judgement, dict) else case_or_trial.get('verdict')

    # 1. Execution environment failure
    has_unjudged_error = bool(case_or_trial.get('error')) and status != 'judge_error' and verdict is None
    if status in ('execution_error', 'error', 'interrupted', 'waiting_auth') or has_unjudged_error:
        if _is_env_error(case_or_trial):
            return 'exec_env', False
        if _is_pkg_error(case_or_trial):
            return 'exec_pkg', False
        if status == 'judge_error':
            return 'judge_error', False
        return 'exec_pkg', True

    # 2. Judge protocol error
    if status == 'judge_error':
        return 'judge_error', False

    # 3. Knowledge-package execution failure flagged on evidence
    if _is_pkg_error(case_or_trial) and verdict in (None, 'fail'):
        return 'exec_pkg', False

    # 4. Clarification admission
    if admission_state in ADMISSION_CLARIFY:
        if case_or_trial.get('allow_clarification'):
            return 'pass', False
        return 'clarify', False

    # 5. Manual / unverifiable / judge unknown / missing reference
    if admission_state in ADMISSION_MANUAL or status == 'manual':
        return 'manual', False
    if isinstance(judgement, dict) and judgement.get('unknown'):
        return 'manual', False
    if verdict is None and not (case_or_trial.get('reference') or '').strip():
        return 'manual', False

    # 6. Refusal / fabrication from checks (E-12)
    fc = checks_fc or stored_fc
    if fc in ('fabricated', 'refusal_bad', 'refusal_ok'):
        return fc, False

    # 7. Judged verdict
    if verdict in ('pass', 'partial', 'fail'):
        return verdict, False

    # 8. Aggregated multi-trial settled category (e.g. K>1 case whose valid trials were clarify/exec_pkg
    # without an LLM judgement — top-level answer_admission was intentionally cleared during aggregation).
    agg_cat = case_or_trial.get('category')
    if (status == 'settled' or int(case_or_trial.get('trial_count') or 0) > 1) and agg_cat in (
        'pass', 'partial', 'fail', 'clarify', 'exec_pkg', 'exec_env', 'judge_error',
        'fabricated', 'refusal_bad', 'refusal_ok', 'manual',
    ):
        if agg_cat == 'clarify' and case_or_trial.get('allow_clarification'):
            return 'pass', False
        return agg_cat, False

    return 'manual', False


def _settled_detail_key(case):
    """Map an unjudged multi-trial settled case to its run-detail bucket instead of falling back to pending."""
    cat = case.get('category')
    if cat in ('pass', 'refusal_ok'):
        return 'pass'
    if cat == 'partial':
        return 'partial'
    if cat == 'clarify':
        return 'pass' if case.get('allow_clarification') else 'fail'
    if cat in ('fail', 'refusal_bad', 'fabricated', 'exec_pkg'):
        return 'fail'
    if cat == 'exec_env':
        return 'execution_error'
    if cat == 'judge_error':
        return 'judge_error'
    stability = case.get('stability')
    if stability == 'stable_pass':
        return 'pass'
    if stability in ('stable_fail', 'unstable'):
        return 'fail'
    return 'manual'


def detail_counts(run):
    """Cases by verdict or, unjudged, by status, as the run page lists them."""
    counts = {key: 0 for key in DETAIL}
    for case in run['cases']:
        judgement = case.get('override') or case.get('judgement')
        if judgement:
            v = judgement.get('verdict')
            if v in counts:
                counts[v] += 1
            else:
                counts['manual'] += 1
        elif case.get('status') == 'settled':
            counts[_settled_detail_key(case)] += 1
        else:
            counts[case['status'] if case['status'] in counts else 'pending'] += 1
    return counts


def _is_derived_case(case):
    return bool(case.get('parent_case_id'))


def summarize(run):
    """The report's summary: verdict counts, failure categories, score, main score (v1) and result status."""
    cases = [c for c in run['cases'] if not _is_derived_case(c)]
    verdicts = [artifacts.outcome(case)[0] for case in cases]
    counts = {key: verdicts.count(key) for key in ('pass', 'partial', 'fail', 'error', 'manual')}

    categories = {}
    unclassified = 0
    strict_pass = 0
    strict_valid = 0
    for case in cases:
        cat, is_unclassified = failure_class(case)
        categories[cat] = categories.get(cat, 0) + 1
        if is_unclassified:
            unclassified += 1
        if cat not in EXCLUDED_FROM_STRICT:
            strict_valid += 1
            if cat in ('pass', 'refusal_ok'):
                strict_pass += 1

    judged_valid = counts['pass'] + counts['partial'] + counts['fail']
    score = round((counts['pass'] + counts['partial'] * 0.5) * 100 / judged_valid) if judged_valid else None
    strict = percent(strict_pass, strict_valid)

    env_count = categories.get('exec_env', 0)
    env_denom = strict_valid + env_count
    env_failure_rate = round(env_count / env_denom, 4) if env_denom else 0.0
    env_invalid = env_denom > 0 and env_failure_rate > ENV_FAILURE_MAX_RATE

    unclassified_rate = round(unclassified / len(cases), 4) if cases else 0.0
    unclassified_warning = bool(cases and unclassified_rate > UNCLASSIFIED_WARN_RATE)

    unverified = any((c.get('execution_verification') or {}).get('status') == 'unverifiable' for c in cases)
    technical = any((run['status'] != 'completed', counts['error'], not verdicts, unverified))
    result_status = (
        'unavailable' if (not strict_valid or env_invalid)
        else 'partial' if technical
        else 'complete'
    )
    if run.get('origin') == 'consumer_feedback':
        score, strict, result_status = None, None, 'complete' if run['status'] == 'completed' else 'unavailable'
        env_invalid = False

    return dict(
        total=len(verdicts),
        **counts,
        valid=strict_valid,
        judged=judged_valid,
        score=score,
        strict_score=strict,
        strict_score_basis=STRICT_BASIS,
        result_status=result_status,
        categories=categories,
        env_failure_rate=env_failure_rate,
        env_invalid=env_invalid,
        unclassified_count=unclassified,
        unclassified_warning=unclassified_warning,
    )


def run_scores(run):
    """The scores of the run page: the report's summary and the rates over planned and judged cases."""
    counts = detail_counts(run)
    summary = summarize(run)
    planned = len([c for c in run['cases'] if not _is_derived_case(c)])
    judged = counts['pass'] + counts['partial'] + counts['fail']
    return dict(
        planned=planned,
        judged=judged,
        counts=counts,
        score=summary['score'],
        strict_score=summary['strict_score'],
        strict_score_basis=summary['strict_score_basis'],
        valid=summary['valid'],
        categories=summary['categories'],
        env_failure_rate=summary['env_failure_rate'],
        env_invalid=summary['env_invalid'],
        unclassified_warning=summary['unclassified_warning'],
        strict_pass_rate=counts['pass'] / planned if planned else None,
        judged_pass_rate=counts['pass'] / judged if judged else None,
    )
