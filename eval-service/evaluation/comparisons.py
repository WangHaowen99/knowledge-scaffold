"""Comparison evaluations: P0' two-stage reask and Stage 1 interleaved statistical gating (E-06/E-13/E-14/E-17).

A comparison runs baseline and candidate releases on the same cases under the same configuration.
Explore comparisons run sequentially with two-stage reasks on disagreements (stage='p0').
Gate and A/A comparisons run K=3 trials per case interleaved (when data source permits) and produce
paired bootstrap 95% CIs, ordered verdicts, F1-F5 flags and L0 critical checks (stage='p1').
"""
import logging
import math
import threading
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import artifacts, calibration, gate_sets, scoring
from .core import Failure, digest
from .execution import Credential, same_model_profile

logger = logging.getLogger(__name__)

ARMS = ('baseline', 'candidate', 'candidate_reask', 'baseline_reask')
HELPERS = ('baseline', 'candidate_reask', 'baseline_reask')
REASKS = 2
MAX_ERROR_GAP = 0.02
GATE_TIMEOUT_SECONDS = 24 * 3600
MIN_CI_CASES = 30
MIN_HOLDOUT_CI_CASES = 60
DEFAULT_DELTA = 0.05
GUARDRAIL_RATE_JUMP = 0.03
GUARDRAIL_COST_JUMP = 0.30
VALID = ('pass', 'partial', 'fail')
TERMINAL = ('ready', 'failed', 'cancelled')
STOPPED_RUN = ('failed', 'cancelled')
WAITING_RUN = ('waiting_auth', 'interrupted')
DETAIL_CASES = 500
DETAIL_QUESTION = 256
P0_NOTE = '单次运行，噪声未标定，仅供参考'
CASE_KEEP_KEYS = (
    'id', 'case_id', 'case_rev', 'content_digest', 'question', 'reference', 'execution_mode',
    'tags', 'expect', 'critical', 'allow_clarification', 'data_revision', 'source', 'parent_case_id', 'assertions',
)


def _p_two_sided(fixed, regressed):
    """Exact two-sided sign test of fixed against regressed cases."""
    n = fixed + regressed
    if not n:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(fixed, regressed) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def _p_one_sided(fixed, regressed):
    """Exact one-sided sign test that more cases were fixed than regressed."""
    n = fixed + regressed
    if not n:
        return 1.0
    return sum(math.comb(n, k) for k in range(fixed, n + 1)) / 2 ** n


def _verdict(case):
    return artifacts.outcome(case)[0]


def _question_key(case):
    return ' '.join(str(case.get('question') or '').split())


def _definition(case, index=None):
    """A case as a new run receives it: what it asks, never what an earlier run answered."""
    value = {key: case[key] for key in CASE_KEEP_KEYS if key in case}
    if index is not None:
        value['source_index'] = index
    return value


def _tally(answers):
    valid = [verdict for verdict in answers if verdict in VALID]
    return {'pass': sum(verdict == 'pass' for verdict in valid), 'valid': len(valid)}


def _classify(base, cand):
    """The case's class from both sides' tallies, as in the plan: strong changes are three answers against none."""
    if base['valid'] == 1 and cand['valid'] == 1 and base['pass'] == cand['pass']:
        return 'stable_pass' if base['pass'] else 'still_failing'
    if base['valid'] == 3 and cand['valid'] == 3:
        if base['pass'] == 0 and cand['pass'] == 3:
            return 'fixed'
        if base['pass'] == 3 and cand['pass'] == 0:
            return 'regressed'
        if base['pass'] == cand['pass'] in (0, 3):
            return 'stable_pass' if base['pass'] else 'still_failing'
    return 'unstable'


def _case_tool_calls(case):
    """Read tool call count from case['tool_calls'], case['trace']['tool_calls'], or len(case['tool_names'])."""
    if isinstance(case.get('tool_calls'), (int, float)):
        return float(case['tool_calls'])
    trace_calls = (case.get('trace') or {}).get('tool_calls')
    if isinstance(trace_calls, (int, float)):
        return float(trace_calls)
    names = case.get('tool_names')
    if isinstance(names, list) and names:
        return float(len(names))
    return None


def _case_tags(case):
    raw = case.get('tags')
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    if isinstance(raw, dict):
        out = []
        for k, v in raw.items():
            if isinstance(v, list):
                out.extend(f'{k}:{x}' for x in v if str(x).strip())
            elif v not in (None, ''):
                out.append(f'{k}:{v}')
        return out
    return []


def comparable(base, cand, *, anchor_drifted=False, interleaved=True, error_gap=None):
    """Comparability check across two runs (E-13 & E-18). Returns {ok, reasons, f3_reasons}."""
    reasons = []
    f3_reasons = []
    if error_gap is not None and error_gap > MAX_ERROR_GAP:
        reasons.append('error_gap')
    if base.get('model') and cand.get('model'):
        if not same_model_profile(base.get('model'), cand.get('model')):
            reasons.append('model_profile')
    elif base.get('model_profile_id') != cand.get('model_profile_id'):
        reasons.append('model_profile')
    if base.get('case_revision') != cand.get('case_revision'):
        # S0-14: when revisions differ, allow comparison if >= 80% of case_ids overlap (flagged F3).
        b_ids = {c.get('case_id') for c in (base.get('cases') or []) if c.get('case_id')}
        c_ids = {c.get('case_id') for c in (cand.get('cases') or []) if c.get('case_id')}
        union = b_ids | c_ids
        if b_ids and c_ids and (len(b_ids & c_ids) / len(union)) >= 0.8:
            f3_reasons.append('eval_set_partial_overlap')
        else:
            reasons.append('case_revision')
    if (base.get('judge') or {}).get('revision') != (cand.get('judge') or {}).get('revision'):
        reasons.append('judge')
    b_rubric = (base.get('judge_meta') or {}).get('rubric_digest')
    c_rubric = (cand.get('judge_meta') or {}).get('rubric_digest')
    if b_rubric and c_rubric and b_rubric != c_rubric:
        reasons.append('judge_rubric')
    b_src, c_src = base.get('source') or {}, cand.get('source') or {}
    if b_src.get('id') != c_src.get('id'):
        reasons.append('data_source')
    elif b_src.get('revision') and c_src.get('revision') and b_src.get('revision') != c_src.get('revision'):
        reasons.append('data_source_revision')
    b_fp, c_fp = base.get('fingerprint') or {}, cand.get('fingerprint') or {}
    if b_fp.get('nl2sql') and c_fp.get('nl2sql') and b_fp.get('nl2sql') != c_fp.get('nl2sql'):
        reasons.append('nl2sql')
    if b_fp.get('repeat_count') and c_fp.get('repeat_count') and b_fp.get('repeat_count') != c_fp.get('repeat_count'):
        reasons.append('repeat_count')
    b_rt = b_fp.get('consumer_runtime')
    c_rt = c_fp.get('consumer_runtime')
    b_rev = b_rt.get('build_revision') if isinstance(b_rt, dict) else None
    c_rev = c_rt.get('build_revision') if isinstance(c_rt, dict) else None
    if b_rev and c_rev and b_rev != c_rev:
        reasons.append('consumer_version')
    if anchor_drifted:
        reasons.append('judge_anchor_drifted')

    # F3 comparability degradations (non-blocking for incomparable, flagged for review)
    if not interleaved:
        f3_reasons.append('sequential_execution')
    if b_src.get('mode') == 'connection' or c_src.get('mode') == 'connection':
        f3_reasons.append('connection_source')
    if b_fp or c_fp:
        if not b_rev or not c_rev:
            f3_reasons.append('consumer_version_unknown')
        for rt in (b_rt, c_rt):
            if not isinstance(rt, dict) or not rt.get('evaluation_isolation'):
                if 'evaluation_isolation_unconfirmed' not in f3_reasons:
                    f3_reasons.append('evaluation_isolation_unconfirmed')

    return {'ok': not reasons, 'reasons': reasons, 'f3_reasons': f3_reasons}


def _align_cases(base_cases, cand_cases):
    """Align baseline & candidate cases by stable case_id when present (E-08), falling back to index."""
    has_ids = bool(base_cases and cand_cases and all(c.get('case_id') for c in base_cases) and all(c.get('case_id') for c in cand_cases))
    if not has_ids:
        return [(idx, b, c) for idx, (b, c) in enumerate(zip(base_cases, cand_cases))]
    cand_by_id = {c['case_id']: (idx, c) for idx, c in enumerate(cand_cases)}
    aligned = []
    for idx, b in enumerate(base_cases):
        match = cand_by_id.get(b['case_id'])
        if match is not None:
            aligned.append((idx, b, match[1]))
    return aligned


def compute(runs, source=None):
    """P0' comparison result from finished runs: per-case classes, counts and sign test (stage='p0')."""
    base, cand = runs['baseline'], runs['candidate']
    reasked = {'baseline': {}, 'candidate': {}}
    for side in ('baseline', 'candidate'):
        side_reasked = reasked.get(side)
        if side_reasked is None:
            continue
        for case in (runs.get(f'{side}_reask') or {}).get('cases') or []:
            side_reasked.setdefault(case.get('source_index'), []).append(_verdict(case))
    errors = {side: sum(_verdict(c) not in VALID for c in runs[side]['cases']) / max(len(runs[side]['cases']), 1)
              for side in ('baseline', 'candidate')}
    cmp_check = comparable(base, cand, error_gap=abs(errors['baseline'] - errors['candidate']))
    failed_before = None
    if source is not None:
        failed_before = {_question_key(c) for c in source.get('cases') or [] if _verdict(c) in ('partial', 'fail')}
    counts = dict.fromkeys(('stable_pass', 'fixed', 'regressed', 'still_failing', 'unstable', 'excluded'), 0)
    target = {'fixed': 0, 'regressed': 0, 'total': 0}
    cases = []
    for index, b, c in _align_cases(base['cases'], cand['cases']):
        if b.get('parent_case_id'):
            continue
        first = (_verdict(b), _verdict(c))
        row = {'index': index, 'question': str(b.get('question') or '')[:DETAIL_QUESTION],
               'baseline': first[0], 'candidate': first[1]}
        if b.get('case_id'):
            row['case_id'] = b['case_id']
        if first[0] not in VALID or first[1] not in VALID:
            row['class'] = 'excluded'
        else:
            tallies = {side: _tally([verdict, *reasked[side].get(index, [])])
                       for side, verdict in zip(('baseline', 'candidate'), first)}
            row.update(baseline_tally=tallies['baseline'], candidate_tally=tallies['candidate'],
                       **{'class': _classify(tallies['baseline'], tallies['candidate'])})
            if failed_before is not None and _question_key(b) in failed_before:
                target['total'] += 1
                if row['class'] in ('fixed', 'regressed'):
                    target[row['class']] += 1
        counts[row['class']] += 1
        cases.append(row)
    target['p'] = _p_one_sided(target['fixed'], target['regressed']) if target['total'] else None
    return {'stage': 'p0', 'counts': counts, 'fixed_strong': counts['fixed'], 'regressed_strong': counts['regressed'],
            'sign_test_p': _p_two_sided(counts['fixed'], counts['regressed']), 'target': target,
            'error_rates': {side: round(rate, 4) for side, rate in errors.items()},
            'comparable': {'ok': cmp_check['ok'], 'reasons': cmp_check['reasons']},
            'verdict': None, 'flags': ['F3'], 'note': P0_NOTE,
            'cases': cases[:DETAIL_CASES], 'cases_truncated': len(cases) > DETAIL_CASES}


def _side_case_tally(store, run, index, case):
    """Get (passes, valid_trials, fails, categories) for one case from trials table or case summary."""
    trials = store.case_trials(run['id'], index) if (store and run.get('id')) else []
    if trials:
        passes = valid = fails = 0
        cats = []
        for t in trials:
            cat = t.get('category') or ''
            if not cat:
                v = t.get('verdict')
                cat = v if v in VALID else 'manual'
            cats.append(cat)
            if cat in scoring.EXCLUDED_FROM_STRICT:
                continue
            valid += 1
            if cat in ('pass', 'refusal_ok'):
                passes += 1
            else:
                fails += 1
        return passes, valid, fails, cats
    if case.get('valid_trials') is not None:
        v = int(case['valid_trials'])
        p = int(case.get('pass_count') or 0)
        cat = case.get('category') or ('pass' if p == v and v > 0 else 'fail')
        return p, v, max(0, v - p), [cat] * max(1, v)
    cat, _ = scoring.failure_class(case)
    if cat in scoring.EXCLUDED_FROM_STRICT:
        return 0, 0, 0, [cat]
    is_pass = cat in ('pass', 'refusal_ok')
    return (1 if is_pass else 0), 1, (0 if is_pass else 1), [cat]


def compute_p1(runs, *, store=None, comparison_id='cmp', delta=DEFAULT_DELTA, interleaved=True,
               anchor_health=None, holdout_case_ids=None, f4_reasons=None, timed_out=False):
    """Stage 1 statistical comparison verdict (E-17): paired bootstrap 95% CI, F1-F5 flags & critical checks."""
    base, cand = runs['baseline'], runs['candidate']
    base_sum = scoring.summarize(base)
    cand_sum = scoring.summarize(cand)
    errors = {
        'baseline': round(base_sum['env_failure_rate'], 4),
        'candidate': round(cand_sum['env_failure_rate'], 4),
    }
    anchor_drifted = bool((anchor_health or {}).get('anchor_drifted'))
    cmp_check = comparable(base, cand, anchor_drifted=anchor_drifted, interleaved=interleaved,
                           error_gap=abs(errors['baseline'] - errors['candidate']))

    ontology_id = (base.get('package_ref') or {}).get('ontology_id') or ''
    eval_set_id = base.get('eval_set_id') or (base.get('gate_set') or {}).get('ontology_id') or 'default'
    ekey = calibration.env_key_of(base)
    stats_map = {}
    if store and ontology_id:
        for row in store.list_case_stats(ontology_id, eval_set_id, ekey):
            stats_map[row['case_id']] = row

    counts = dict.fromkeys(('stable_pass', 'fixed', 'regressed', 'still_failing', 'unstable', 'excluded'), 0)
    diffs = []
    holdout_diffs = []
    holdout_ids = set(holdout_case_ids or ())
    cases_detail = []
    f1_cases = []
    regressed_by_tag = {}
    non_critical_stable_regressions = 0
    critical_regressions = []
    critical_need_confirm = []
    new_fabricated = 0
    base_tools, cand_tools = [], []
    base_durs, cand_durs = [], []

    cand_by_id = {c.get('case_id'): idx for idx, c in enumerate(cand['cases']) if c.get('case_id')}

    for b_idx, b, c in _align_cases(base['cases'], cand['cases']):
        if b.get('parent_case_id'):
            continue
        cid = b.get('case_id') or str(b_idx)
        c_idx = cand_by_id.get(b.get('case_id'), b_idx)
        bp, bv, bf, bcats = _side_case_tally(store, base, b_idx, b)
        cp, cv, cf, ccats = _side_case_tally(store, cand, c_idx, c)

        bt_val = _case_tool_calls(b)
        ct_val = _case_tool_calls(c)
        if bt_val is not None:
            base_tools.append(bt_val)
        if ct_val is not None:
            cand_tools.append(ct_val)
        if isinstance(b.get('duration_ms'), (int, float)):
            base_durs.append(b['duration_ms'])
        if isinstance(c.get('duration_ms'), (int, float)):
            cand_durs.append(c['duration_ms'])

        if 'fabricated' in ccats and 'fabricated' not in bcats and cf >= max(1, cv):
            new_fabricated += 1

        is_holdout = cid in holdout_ids
        row = {
            'index': b_idx,
            'case_id': cid,
            'question': '留出题' if is_holdout else str(b.get('question') or '')[:DETAIL_QUESTION],
            'holdout': is_holdout,
            'baseline_tally': {'pass': bp, 'valid': bv},
            'candidate_tally': {'pass': cp, 'valid': cv},
        }
        if bv <= 0 or cv <= 0:
            row['class'] = 'excluded'
        else:
            sb, sc = bp / bv, cp / cv
            d = round(sc - sb, 4)
            row['delta'] = d
            diffs.append(d)
            if is_holdout:
                holdout_diffs.append(d)
            if sb == 1.0 and sc == 1.0:
                row['class'] = 'stable_pass'
            elif sb == 0.0 and sc == 1.0:
                row['class'] = 'fixed'
            elif sb == 1.0 and sc == 0.0:
                row['class'] = 'regressed'
                if not b.get('critical'):
                    non_critical_stable_regressions += 1
                for tag in _case_tags(b):
                    regressed_by_tag.setdefault(tag, []).append(cid)
            elif sb == 0.0 and sc == 0.0:
                row['class'] = 'still_failing'
            else:
                row['class'] = 'unstable'

            hist = stats_map.get(cid)
            hist_stable = bool(hist and hist['trials'] >= 3 and hist['passes'] == hist['trials'])
            if hist_stable and cf > 0:
                confirmed = (cv >= 8 and cf >= 3) or (cv == cf and cv >= 3)
                if b.get('critical'):
                    if confirmed:
                        if hist['trials'] >= 30:
                            critical_regressions.append(cid)
                        else:
                            critical_need_confirm.append(cid)
                elif confirmed:
                    f1_cases.append(cid)
                    if row['class'] != 'regressed':
                        non_critical_stable_regressions += 1
                        for tag in _case_tags(b):
                            regressed_by_tag.setdefault(tag, []).append(cid)
            elif b.get('critical') and ((cv >= 8 and cf >= 3) or (sb == 1.0 and sc == 0.0 and cv >= 3)):
                total_hist = (hist['trials'] if hist else 0) + bv + cv
                if total_hist >= 30:
                    critical_regressions.append(cid)
                else:
                    critical_need_confirm.append(cid)

        counts[row['class']] += 1
        cases_detail.append(row)

    valid_n = len(diffs)
    mean_delta = round(sum(diffs) / valid_n, 4) if valid_n else None
    ci_low, ci_high = calibration.bootstrap_ci(diffs, comparison_id) if valid_n >= MIN_CI_CASES else (None, None)
    holdout_ci = calibration.bootstrap_ci(holdout_diffs, comparison_id + ':holdout') if len(holdout_diffs) >= MIN_HOLDOUT_CI_CASES else (None, None)

    # Flags F1-F5
    flags = []
    flag_details = {}
    aa_info = calibration.latest_aa(store, ontology_id) if (store and ontology_id) else {}
    noise_allowance = ((aa_info.get('latest') or {}).get('noise_allowance'))
    noise_exceeded = bool(noise_allowance is not None and non_critical_stable_regressions > int(noise_allowance))
    clustered_tags = {tag: cids for tag, cids in regressed_by_tag.items() if len(cids) >= 2}
    if f1_cases or critical_need_confirm or noise_exceeded or clustered_tags:
        flags.append('F1')
        flag_details['F1'] = {
            'regressed_stable_cases': f1_cases,
            'critical_need_confirm': critical_need_confirm,
            'noise_allowance': noise_allowance,
            'noise_allowance_exceeded': noise_exceeded,
            'clustered_tags': clustered_tags,
        }

    f2_reasons = []
    b_pkg_rate = base_sum['categories'].get('exec_pkg', 0) / max(1, base_sum['valid'])
    c_pkg_rate = cand_sum['categories'].get('exec_pkg', 0) / max(1, cand_sum['valid'])
    if c_pkg_rate - b_pkg_rate > GUARDRAIL_RATE_JUMP:
        f2_reasons.append('exec_pkg_rate_jump')
    if new_fabricated > 0:
        f2_reasons.append('new_fabricated')
    b_ref_bad = base_sum['categories'].get('refusal_bad', 0) / max(1, base_sum['valid'])
    c_ref_bad = cand_sum['categories'].get('refusal_bad', 0) / max(1, cand_sum['valid'])
    if c_ref_bad - b_ref_bad > GUARDRAIL_RATE_JUMP:
        f2_reasons.append('refusal_bad_jump')
    if base_tools and cand_tools:
        bt, ct = sum(base_tools) / len(base_tools), sum(cand_tools) / len(cand_tools)
        if bt > 0 and (ct - bt) / bt > GUARDRAIL_COST_JUMP:
            f2_reasons.append('tool_calls_jump')
    if base_durs and cand_durs:
        bd, cd = sum(base_durs) / len(base_durs), sum(cand_durs) / len(cand_durs)
        if bd > 0 and (cd - bd) / bd > GUARDRAIL_COST_JUMP:
            f2_reasons.append('duration_jump')
    if f2_reasons:
        flags.append('F2')
        flag_details['F2'] = f2_reasons

    if cmp_check['f3_reasons']:
        flags.append('F3')
        flag_details['F3'] = cmp_check['f3_reasons']

    if f4_reasons:
        flags.append('F4')
        flag_details['F4'] = list(f4_reasons)

    if anchor_health is not None and anchor_health.get('f5_flag'):
        flags.append('F5')
        flag_details['F5'] = anchor_health.get('notes') or ['判分未校准']

    # Ordered decision tree (E-17)
    invalid_reasons = []
    if timed_out:
        invalid_reasons.append('gate_interrupted_timeout')
    if base_sum.get('env_invalid') or cand_sum.get('env_invalid'):
        invalid_reasons.append('env_failure_over_5pct')

    note = ''
    if not cmp_check['ok'] or invalid_reasons:
        verdict = 'incomparable' if not cmp_check['ok'] else 'invalid'
        note = '不可比或环境异常导致本轮门禁无效'
    elif critical_regressions or (ci_high is not None and ci_high < 0) or (holdout_ci[1] is not None and holdout_ci[1] < 0):
        verdict = 'regressed'
        note = '检测到统计显著退化或关键用例退化'
    elif valid_n < MIN_CI_CASES:
        verdict = 'inconclusive'
        note = f'有效用例不足 {MIN_CI_CASES} 道（当前 {valid_n} 道），不出置信区间结论'
    elif ci_low is not None and ci_low >= -delta:
        verdict = 'non_inferior'
        half_w = round((ci_high - ci_low) * 50, 2) if (ci_low is not None and ci_high is not None) else 0.0
        note = f'在本评测集上，变差不超过 {round(delta * 100)} 个百分点的置信度为 95%（置信区间半宽 ±{half_w} 个百分点）'
    else:
        verdict = 'inconclusive'
        note = '置信区间跨过容忍边界，结论不确定'

    visible_cases = [c for c in cases_detail if not c.get('holdout')]
    ci95 = [ci_low, ci_high] if (ci_low is not None and ci_high is not None) else None
    ci_halfwidth = round((ci_high - ci_low) / 2, 4) if ci95 is not None else None
    target_total = counts['fixed'] + counts['still_failing']
    target_info = {
        'fixed': counts['fixed'],
        'regressed': counts['regressed'],
        'total': target_total,
        'p': _p_one_sided(counts['fixed'], counts['regressed']) if (counts['fixed'] + counts['regressed']) else None,
    }
    return {
        'stage': 'p1',
        'counts': counts,
        'valid_cases': valid_n,
        'fixed_strong': counts['fixed'],
        'regressed_strong': counts['regressed'],
        'sign_test_p': _p_two_sided(counts['fixed'], counts['regressed']),
        'target': target_info,
        'delta': mean_delta,
        'delta_tolerance': delta,
        'ci_low': ci_low,
        'ci_high': ci_high,
        'ci95': ci95,
        'ci_halfwidth': ci_halfwidth,
        'holdout_count': len(holdout_diffs),
        'holdout_ci': {'low': holdout_ci[0], 'high': holdout_ci[1]} if holdout_ci[0] is not None else None,
        'error_rates': errors,
        'comparable': {'ok': cmp_check['ok'], 'reasons': cmp_check['reasons']},
        'invalid_reasons': invalid_reasons,
        'verdict': verdict,
        'flags': flags,
        'flag_details': flag_details,
        'critical_regressions': critical_regressions,
        'critical_need_confirm': critical_need_confirm,
        'interleaved': interleaved,
        'note': note,
        'cases': visible_cases[:DETAIL_CASES],
        'cases_truncated': len(visible_cases) > DETAIL_CASES,
    }


class Comparisons:
    def __init__(self, store, engine, jobs, delegations, launch, *, launch_config=None,
                 judge_settings=None, judge=None, consumer=None):
        self.store, self.engine, self.jobs, self.delegations, self.launch = store, engine, jobs, delegations, launch
        self.launch_config = launch_config
        self.judge_settings = judge_settings
        self.judge = judge
        self.consumer = consumer
        self.credentials = {}
        self.lock = threading.RLock()
        self.on_finish = None  # Optional callback(owner, record) called when a comparison reaches terminal state.

    # ----- login -----

    def _login(self, owner, record):
        if record.get('delegation'):
            grant = self.store.delegation(record['delegation'])
            if not grant or grant['expires'] <= time.time() or grant['owner'] != owner:
                raise Failure('login_expired', '后台评测授权已失效，请在数据飞轮中重新打开开关', 401, 'authorization')
            return self.delegations.login(grant)
        credential = self.credentials.get(record['id'])
        if credential is None:
            raise Failure('login_expired', '登录凭证已过期，请重新登录后继续对比评测', 401, 'authorization')
        with credential.lock:
            if credential.due(time.time()):
                self.engine.renew(credential)
            return credential.access, credential.refresh

    # ----- state -----

    def _save(self, owner, record, **fields):
        record = dict(record, **fields, updated_at=time.time())
        if fields.get('status') in TERMINAL:
            record['finished_at'] = time.time()
        return self.store.save(owner, record['id'], record)

    def get(self, owner, cid):
        return self.store.get(owner, cid, 'comparisons')

    def of_run(self, owner, run):
        link = run.get('comparison') or {}
        if not link.get('id'):
            return None
        try:
            return self.get(owner, link['id'])
        except Failure:
            return None

    def create(self, owner, body, token, refresh, grant=None, *, meta=None, custom_cases=None, repeat_count=None):
        """A new comparison (from source_run_id or explicit config), or the idempotent replay."""
        if body.baseline.ontology_id != body.candidate.ontology_id:
            raise Failure('comparison_package_mismatch', '基线与候选必须属于同一个知识包', 422)
        if body.purpose == 'aa':
            if body.baseline.release_id != body.candidate.release_id:
                raise Failure('aa_same_release_required', 'A/A 标定要求基线与候选为同一个版本', 422)
        elif body.baseline.release_id == body.candidate.release_id:
            raise Failure('comparison_same_release', '基线与候选不能是同一个版本', 422)
        if not body.source_run_id and not body.config:
            raise Failure('config_required', '请指定参照轮次（source_run_id）或评测配置（config）', 422)

        source = None
        if body.source_run_id:
            source = self.store.get(owner, body.source_run_id, 'runs')
            if source.get('run_type', 'data') != 'data' or source.get('origin') == 'consumer_feedback':
                raise Failure('not_applicable', '只能基于数据评测配置发起对比评测', 409)
            if (source.get('base_ref') or source.get('package_ref') or {}).get('ontology_id') != body.baseline.ontology_id:
                raise Failure('comparison_package_mismatch', '参照轮次不属于该知识包', 422)
            if body.purpose in ('gate', 'aa', 'pattern') and (source.get('judge_meta') or {}).get('source') == 'personal':
                raise Failure('personal_judge_forbidden', '个人判分配置的轮次不能用于门禁对比', 409, 'judging')

        if body.purpose == 'gate':
            aa_state = calibration.latest_aa(self.store, body.baseline.ontology_id)
            if aa_state.get('gate_paused'):
                raise Failure('aa_gate_paused', 'A/A 标定连续两次未覆盖 0，发布门禁已暂停，请先排查环境后重跑 A/A', 409, 'calibration')

        if body.purpose in ('gate', 'aa', 'pattern') and self.judge_settings:
            if not self.judge_settings.default_enabled():
                raise Failure('judge_default_disabled', '门禁对比需要启用管理员默认判分模型', 409, 'judging')
            # Trigger stale anchor check asynchronously so POST /comparisons is never blocked by 40 LLM calls (E-16).
            health = calibration.judge_health(self.store, self.judge_settings)
            if health.get('anchor_stale') and self.judge:
                def _bg_anchor():
                    try:
                        calibration.run_anchor_check(self.store, self.judge, self.judge_settings, reason='pre_gate_stale')
                    except Exception:
                        logger.warning('Pre-gate anchor check failed', exc_info=True)
                threading.Thread(target=_bg_anchor, daemon=True, name='anchor-check').start()

        intent = body.model_dump(exclude={'graph_confirmation_code', 'replace_existing_graph'})
        existing = self.store.lookup_request(owner, 'comparisons', body.request_id, intent)
        if existing:
            return existing

        # Determine if interleaved execution applies (E-14)
        src_mode = ((source or {}).get('source') or {}).get('mode')
        if not src_mode and body.config:
            if body.config.data_source_id:
                ds = self.store.get(owner, body.config.data_source_id, 'data-sources')
                src_mode = ds.get('mode', 'none')
            else:
                src_mode = 'none'
        if body.purpose in ('gate', 'pattern') and src_mode not in ('dataset', 'none'):
            raise Failure('gate_data_source_unsupported', '候选验证与发布门禁仅支持临时库（dataset）或无数据源（none）模式', 422, 'data_import')
        interleaved = body.purpose in ('gate', 'aa', 'pattern') and src_mode in ('dataset', 'none')

        record = self.store.create(owner, 'comparisons', {
            'status': 'queued', 'ontology_id': body.baseline.ontology_id,
            'source_run_id': body.source_run_id or '',
            'config': body.config.model_dump() if body.config else None,
            'purpose': body.purpose,
            'delta': body.delta,
            'interleaved': interleaved,
            'source_mode': src_mode or 'none',
            'baseline': body.baseline.model_dump(), 'candidate': body.candidate.model_dump(),
            'delegation': grant['key'] if grant else '',
            'meta': dict(meta) if meta else {},
            'custom_cases': list(custom_cases) if custom_cases else None,
            'repeat_count': repeat_count,
            'runs': {}, 'result': None, 'error': None, 'created_at': time.time(),
        }, body.request_id, identity=intent)
        if not grant:
            self.credentials[record['id']] = Credential(token, refresh)
        return self.advance(owner, record['id'])

    def resume(self, owner, cid, token, refresh):
        record = self.get(owner, cid)
        if record['status'] in TERMINAL:
            raise Failure('comparison_state', '此对比评测当前无需恢复', 409)
        if record.get('purpose') in ('gate', 'aa') and record.get('interrupted_at'):
            if time.time() - float(record['interrupted_at']) > GATE_TIMEOUT_SECONDS:
                return self._fail(owner, record, {'code': 'gate_interrupted_timeout', 'message': '门禁对比中断超过 24 小时已作废，请重新发起'})
        self.credentials[cid] = Credential(token, refresh)
        resumed_any = False
        for arm in ARMS:
            rid = record['runs'].get(arm)
            if not rid:
                continue
            try:
                r = self.store.get(owner, rid, 'runs')
            except Failure:
                continue
            if r['status'] in WAITING_RUN:
                self.engine.start(owner, r['id'], token, refresh)
                resumed_any = True
        if resumed_any:
            return self._save(owner, record, status='running', error=None, interrupted_at=None)
        return self.advance(owner, cid)

    def cancel(self, owner, cid, token, refresh):
        record = self.get(owner, cid)
        if record['status'] in TERMINAL:
            return record
        for arm in ARMS:
            rid = record['runs'].get(arm)
            if not rid:
                continue
            try:
                r = self.store.get(owner, rid, 'runs')
            except Failure:
                continue
            if r['status'] not in ('completed', *STOPPED_RUN):
                self.engine.start(owner, r['id'], token, refresh, cancel=True)
        record = self._save(owner, record, status='cancelled')
        self._cleanup_cmp_workspace(owner, record)
        self.credentials.pop(cid, None)
        self._announce(owner, record)
        self._notify_finish(owner, record)
        return record

    def _cleanup_cmp_workspace(self, owner, record):
        ws = record.get('temp_candidate_workspace')
        if not ws or not self.consumer:
            return
        try:
            token, _ = self._login(owner, record)
            self.consumer.call('DELETE', f'/workspaces/{ws}', token)
        except Exception:
            logger.debug('Failed to delete temporary comparison workspace %s', ws, exc_info=True)

    def _current_run(self, owner, record):
        for arm in reversed(ARMS):
            rid = record['runs'].get(arm)
            if rid:
                try:
                    return self.store.get(owner, rid, 'runs')
                except Failure:
                    return None
        return None

    # ----- progress -----

    def run_stopped(self, owner, run_id):
        try:
            run = self.store.get(owner, run_id, 'runs')
            link = run.get('comparison') or {}
            if link.get('id'):
                self.advance(owner, link['id'])
        except Failure:
            pass

    def sweep(self):
        with self.store.lock:
            rows = self.store.db.execute(
                "SELECT owner, id FROM records WHERE kind='comparisons' "
                "AND json_extract(body,'$.status') NOT IN ('ready','failed','cancelled')").fetchall()
        for row in rows:
            try:
                rec = self.get(row['owner'], row['id'])
                # E-27: auto-recover waiting_auth comparisons when a valid package delegation exists.
                if rec.get('status') == 'waiting_auth' and self.delegations and rec.get('ontology_id'):
                    grant = self.delegations.for_package(row['owner'], rec['ontology_id'])
                    if grant:
                        try:
                            token, refresh = self.delegations.login(grant)
                            rec = self._save(row['owner'], rec, delegation=grant['key'])
                            self.resume(row['owner'], row['id'], token, refresh)
                            continue
                        except Failure:
                            pass
                self.advance(row['owner'], row['id'])
            except Failure:
                pass

    def _launch_arm(self, owner, record, arm, ref, *, cases=None, case_revision=None, workspace_override=''):
        token, refresh = self._login(owner, record)
        purpose = record.get('purpose') or 'explore'
        req_id = f"{record['id']}-{arm}"
        cmp_link = {'id': record['id'], 'arm': arm}
        eff_cases = cases if cases is not None else record.get('custom_cases')
        repeat_count = record.get('repeat_count')
        if record.get('source_run_id'):
            source = self.store.get(owner, record['source_run_id'], 'runs')
            return self.launch(owner, token, refresh, source, ref, req_id, cases=eff_cases,
                               case_revision=case_revision, comparison=cmp_link,
                               purpose=purpose, workspace_override=workspace_override,
                               repeat_count=repeat_count)
        return self.launch_config(owner, token, refresh, record['config'], ref, req_id, cases=eff_cases,
                                  case_revision=case_revision, comparison=cmp_link,
                                  purpose=purpose, workspace_override=workspace_override,
                                  repeat_count=repeat_count)

    def advance(self, owner, cid):
        with self.lock:
            record = self.get(owner, cid)
            if record['status'] in TERMINAL:
                return record
            runs = {arm: self.store.get(owner, rid, 'runs') for arm, rid in record['runs'].items()}
            for arm, run in runs.items():
                if run['status'] in STOPPED_RUN:
                    return self._fail(owner, record, run.get('error') or {'code': f'{arm}_{run["status"]}', 'message': '对比评测的子任务已停止'})
                if run['status'] in WAITING_RUN:
                    interrupted_at = record.get('interrupted_at') or time.time()
                    if record.get('purpose') in ('gate', 'aa') and time.time() - interrupted_at > GATE_TIMEOUT_SECONDS:
                        return self._fail(owner, record, {'code': 'gate_interrupted_timeout', 'message': '门禁对比中断超过 24 小时已作废'})
                    status = 'waiting_auth' if run['status'] == 'waiting_auth' else 'interrupted'
                    return self._save(owner, record, status=status, error=run.get('error'), interrupted_at=interrupted_at)

            # Interleaved Stage 1 path (E-14): start both baseline and candidate together!
            if record.get('interleaved'):
                if not runs.get('baseline') and not runs.get('candidate'):
                    b_run = None
                    try:
                        b_run = self._launch_arm(owner, record, 'baseline', record['baseline'])
                        cand_ws = ''
                        if record.get('source_mode') == 'none' and self.consumer and b_run.get('workspace'):
                            # Allocate isolated candidate workspace <orig>-cmp-<short_id> via create_user_workspace (E-14).
                            cand_ws = f"{b_run['workspace'][:40]}-cmp-{record['id'][:8]}"
                            try:
                                token, _ = self._login(owner, record)
                                created = self.consumer.create_user_workspace(
                                    token, {'id': cand_ws, 'name': cand_ws, 'request_id': f"cmp-{record['id']}"}
                                )
                                cand_ws = (created or {}).get('id') or cand_ws
                            except Failure:
                                # Never run both arms concurrently in the same workspace: fall back cleanly to sequential (F3).
                                return self._save(owner, record, interleaved=False,
                                                  runs={'baseline': b_run['id']},
                                                  status='baseline_running', error=None)
                        b_stored = self.store.get(owner, b_run['id'], 'runs')
                        cases_snap = [_definition(c) for c in (b_stored.get('cases') or [])]
                        c_run = self._launch_arm(owner, record, 'candidate', record['candidate'],
                                                 cases=cases_snap, case_revision=b_stored.get('case_revision'),
                                                 workspace_override=cand_ws)
                        return self._save(owner, record,
                                          runs={'baseline': b_run['id'], 'candidate': c_run['id']},
                                          temp_candidate_workspace=cand_ws, status='running', error=None)
                    except Failure as exc:
                        if b_run is not None:
                            # Persist baseline run id and cancel it on terminal failure so no orphan run leaks.
                            record = self._save(owner, record, runs={'baseline': b_run['id']},
                                                temp_candidate_workspace=locals().get('cand_ws', ''))
                            if exc.status not in (401, 403) and exc.code not in ('login_expired', 'package_run_active', 'evaluation_queue_full'):
                                try:
                                    tok, ref_tok = self._login(owner, record)
                                    self.engine.start(owner, b_run['id'], tok, ref_tok, cancel=True)
                                except Exception:
                                    logger.warning('Failed to cancel baseline run %s after candidate launch failure',
                                                   b_run.get('id'), exc_info=True)
                        return self._handle_start_failure(owner, record, exc)
                if runs.get('baseline', {}).get('status') == 'completed' and runs.get('candidate', {}).get('status') == 'completed':
                    return self._finish(owner, record, runs)
                return record

            # Sequential path (P0' explore OR connection/graph fallback for gate)
            for arm, run in runs.items():
                if run['status'] != 'completed' or (owner, run['id']) in self.engine.unsettled:
                    return record

            if record.get('purpose') in ('gate', 'aa', 'pattern'):
                next_arm = next((arm for arm in ('baseline', 'candidate') if arm not in runs), None)
            else:
                next_arm = next((arm for arm in ARMS if arm not in runs), None)
            if not next_arm:
                return self._finish(owner, record, runs)
            try:
                return self._start(owner, record, runs, next_arm)
            except Failure as exc:
                return self._handle_start_failure(owner, record, exc)

    def _handle_start_failure(self, owner, record, exc):
        if exc.status in (401, 403) or exc.code == 'login_expired':
            return self._save(owner, record, status='waiting_auth', error=exc.payload(), interrupted_at=record.get('interrupted_at') or time.time())
        if exc.code in ('package_run_active', 'evaluation_queue_full'):
            return record
        return self._fail(owner, record, exc.payload())

    def _disagreements(self, runs):
        base, cand = runs['baseline']['cases'], runs['candidate']['cases']
        found = []
        for index, b, c in _align_cases(base, cand):
            first = (_verdict(b), _verdict(c))
            if first[0] in VALID and first[1] in VALID and (first[0] == 'pass') != (first[1] == 'pass'):
                found.append(index)
        return found

    def _start(self, owner, record, runs, arm):
        if arm == 'baseline':
            cases, ref = None, record['baseline']
        elif arm == 'candidate':
            cases, ref = [_definition(case) for case in runs['baseline']['cases']], record['candidate']
        else:
            disagreeing = self._disagreements(runs)
            if not disagreeing:
                return self._finish(owner, record, runs)
            side = 'candidate' if arm == 'candidate_reask' else 'baseline'
            base_cases = runs['baseline']['cases']
            cases = [_definition(base_cases[index], index) for index in disagreeing for _ in range(REASKS)]
            ref = record[side]
        run = self._launch_arm(owner, record, arm, ref, cases=cases,
                               case_revision=runs['baseline'].get('case_revision') if cases is not None else None)
        status = 'reasking' if arm.endswith('reask') else f'{arm}_running'
        return self._save(owner, record, runs=dict(record['runs'], **{arm: run['id']}), status=status, error=None)

    def _finish(self, owner, record, runs):
        source = None
        if record.get('source_run_id'):
            try:
                source = self.store.get(owner, record['source_run_id'], 'runs')
            except Failure:
                source = None
        purpose = record.get('purpose') or 'explore'
        if purpose in ('gate', 'aa', 'pattern'):
            health = calibration.judge_health(self.store, self.judge_settings) if self.judge_settings else None
            ontology_id = record.get('ontology_id') or (runs['baseline'].get('package_ref') or {}).get('ontology_id') or ''
            h_ids = gate_sets.holdout_case_ids(self.store, ontology_id) if ontology_id else set()
            gs = gate_sets.get_gate_set(self.store, ontology_id) if ontology_id else None
            f4 = ['unconfirmed_gate_set_delete'] if (gs and gs.get('f4_unconfirmed_delete')) else []
            result = compute_p1(runs, store=self.store, comparison_id=record['id'],
                                delta=float(record.get('delta') or DEFAULT_DELTA),
                                interleaved=bool(record.get('interleaved')),
                                anchor_health=health,
                                holdout_case_ids=h_ids,
                                f4_reasons=f4)
            if h_ids and result.get('holdout_count', 0) > 0:
                gate_sets.record_holdout_use(self.store, ontology_id)
            calibration.record_baseline_stats(self.store, runs['baseline'])
            if purpose == 'aa':
                aa_res = calibration.compute_aa(self.store, record, runs['baseline'], runs['candidate'])
                result['aa_result_id'] = aa_res['id']
                result['noise_allowance'] = aa_res['noise_allowance']
                result['aa_gate_paused'] = aa_res['gate_paused']
                if result.get('ci_low') is None and aa_res.get('ci_low') is not None and aa_res.get('ci_high') is not None:
                    result['ci_low'] = aa_res['ci_low']
                    result['ci_high'] = aa_res['ci_high']
                    result['ci95'] = [aa_res['ci_low'], aa_res['ci_high']]
                    result['ci_halfwidth'] = round((aa_res['ci_high'] - aa_res['ci_low']) / 2.0, 4)
        else:
            result = compute(runs, source)
        record = self._save(owner, record, status='ready', result=result, error=None)
        self._cleanup_cmp_workspace(owner, record)
        self.credentials.pop(record['id'], None)
        self._announce(owner, record)
        self._notify_finish(owner, record)
        return record

    def _fail(self, owner, record, error):
        record = self._save(owner, record, status='failed', error=error)
        self._cleanup_cmp_workspace(owner, record)
        self.credentials.pop(record['id'], None)
        self._announce(owner, record)
        self._notify_finish(owner, record)
        return record

    def _notify_finish(self, owner, record):
        if self.on_finish:
            try:
                self.on_finish(owner, record)
            except Exception:
                logger.warning('Comparison finish callback failed for %s', record.get('id'), exc_info=True)

    def notification(self, owner, run):
        record = self.of_run(owner, run)
        if not record or record['status'] not in TERMINAL:
            return None
        res = record.get('result') or {}
        verdict = res.get('verdict')
        if verdict is None and record['status'] in ('failed', 'cancelled'):
            verdict = 'invalid'
        return {
            'comparison_id': record['id'],
            'baseline': {'release_id': record['baseline']['release_id'], 'run_id': record['runs'].get('baseline')},
            'id': record['id'],
            'sign_test_p': res.get('sign_test_p'),
            'status': record['status'],
            'stage': res.get('stage') or ('p1' if record.get('purpose') in ('gate', 'aa') else 'p0'),
            'verdict': verdict,
            'flags': res.get('flags') or [],
            'fixed_strong': res.get('fixed_strong'),
            'regressed_strong': res.get('regressed_strong'),
            'counts': res.get('counts'),
            'delta': res.get('delta'),
            'ci_low': res.get('ci_low'),
            'ci_high': res.get('ci_high'),
            'ci95': res.get('ci95'),
            'ci_halfwidth': res.get('ci_halfwidth'),
            'comparable': res.get('comparable'),
            'note': res.get('note'),
        }

    def _announce(self, owner, record):
        cid = record['runs'].get('candidate')
        if not cid:
            return
        try:
            run = self.store.get(owner, cid, 'runs')
        except Failure:
            return
        meta = self.jobs.meta(owner, cid)
        if meta is not None:
            self.jobs.announce(owner, run, meta)


def _public_cmp(record, store=None, owner=None):
    out = {k: v for k, v in record.items() if k not in ('delegation', 'temp_candidate_workspace')}
    out['delegated'] = bool(record.get('delegation'))
    if store is not None and owner is not None:
        runs_map = record.get('runs') or {}
        base = dict(out.get('baseline') or {})
        cand = dict(out.get('candidate') or {})
        pkg_name = str(out.get('package_name') or '')
        for arm, target in (('baseline', base), ('candidate', cand)):
            rid = runs_map.get(arm)
            if not rid:
                continue
            try:
                run = store.get(owner, rid, 'runs')
            except Failure:
                continue
            ref = run.get('package_ref') or run.get('base_ref') or {}
            if not target.get('version') and ref.get('version'):
                target['version'] = ref['version']
            if not target.get('kind') and ref.get('kind'):
                target['kind'] = ref['kind']
            if not pkg_name and ref.get('name'):
                pkg_name = ref['name']
        if base:
            out['baseline'] = base
        if cand:
            out['candidate'] = cand
        if pkg_name:
            out['package_name'] = pkg_name
    return out


def register(app, prefix, comparisons, actor, refresh_of, delegations, body_model):
    """Comparison routes: user-initiated and delegated from onto-modeling."""
    from fastapi import Query, Request
    store = comparisons.store

    @app.post(f'{prefix}/comparisons', status_code=202)
    def create(body: body_model, request: Request):
        grant = delegations.verify(request)
        if grant:
            owner = grant['owner']
            if body.baseline.ontology_id != grant['ontology_id']:
                raise Failure('not_found', '对比评测不存在', 404)
            token, refresh = delegations.login(grant)
        else:
            owner, token = actor(request)
            refresh = refresh_of(request)
        return _public_cmp(comparisons.create(owner, body, token, refresh, grant), store, owner)

    @app.get(f'{prefix}/comparisons')
    def listing(request: Request, ontology_id: str = Query(default='', max_length=128, pattern=r'^(|[A-Za-z0-9_-]+)$'),
                offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        grant = delegations.verify(request)
        if grant:
            owner = grant['owner']
            if ontology_id and ontology_id != grant['ontology_id']:
                raise Failure('not_found', '对比评测不存在', 404)
            ontology_id = grant['ontology_id']
        else:
            owner, _ = actor(request)
        items = [_public_cmp(row, store, owner) for row in store.list(owner, 'comparisons', 0, 500)['items']
                 if not ontology_id or row.get('ontology_id') == ontology_id]
        return {'items': items[offset:offset + limit], 'total': len(items),
                'next_offset': offset + limit if offset + limit < len(items) else None}

    @app.get(f'{prefix}/comparisons/{{cid}}')
    def get(cid: str, request: Request):
        grant = delegations.verify(request)
        owner = grant['owner'] if grant else actor(request)[0]
        record = comparisons.get(owner, cid)
        if grant and record.get('ontology_id') != grant['ontology_id']:
            raise Failure('not_found', '对比评测不存在', 404)
        return _public_cmp(record, store, owner)

    @app.post(f'{prefix}/comparisons/{{cid}}/resume')
    def resume(cid: str, request: Request):
        owner, token = actor(request)
        return _public_cmp(comparisons.resume(owner, cid, token, refresh_of(request)), store, owner)

    @app.post(f'{prefix}/comparisons/{{cid}}/cancel')
    def cancel(cid: str, request: Request):
        owner, token = actor(request)
        return _public_cmp(comparisons.cancel(owner, cid, token, refresh_of(request)), store, owner)


def body_model(base, ref):
    class ComparisonConfig(BaseModel):
        model_config = ConfigDict(extra='forbid')
        eval_set_id: str = Field(min_length=1, max_length=128)
        eval_set_revision: int | None = Field(default=None, ge=1)
        data_source_id: str = Field(default='', max_length=128)
        workspace_id: str = Field(default='', pattern=r'^(?:[a-z][a-z0-9_-]{0,63})?$')
        model_profile_id: str = Field(default='', max_length=200)
        concurrency: int = Field(default=4, ge=1, le=16)

    class Comparison(base):
        request_id: str = Field(min_length=1, max_length=96, pattern=r'^[a-zA-Z0-9_-]+$')
        baseline: ref
        candidate: ref
        source_run_id: str = Field(default='', max_length=128)
        config: ComparisonConfig | None = None
        purpose: Literal['explore', 'gate', 'aa', 'pattern'] = 'explore'
        delta: float = Field(default=DEFAULT_DELTA, gt=0.0, le=0.5)
        replace_existing_graph: StrictBool = False
        graph_confirmation_code: str = Field(default='', max_length=64, pattern=r'^[0-9a-f]*$')

    return Comparison
