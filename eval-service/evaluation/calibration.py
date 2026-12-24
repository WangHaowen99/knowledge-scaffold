"""A/A calibration, rolling case stability stats (E-15), Judge calibration and 40-case anchor set (E-16)."""
import math
import random
import time

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .core import Failure, digest
from .store import gate_owner

ANCHOR_MAX_AGE_SECONDS = 7 * 86400
CALIBRATION_TARGET = 0.95
ANCHOR_MAX_FLIPS = 1  # >= 2 flips against previous anchor run triggers drift
BOOTSTRAP_RESAMPLES = 2000


def wilson_lower(k, n, z=1.959963984540054):
    """Exact Wilson 95% lower bound for binomial proportion k/n."""
    if n <= 0:
        return 0.0
    p = k / n
    denom = 1.0 + (z * z) / n
    center = p + (z * z) / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)
    return round(max(0.0, (center - margin) / denom), 4)


def bootstrap_ci(diffs, seed_key, resamples=BOOTSTRAP_RESAMPLES):
    """Deterministic paired bootstrap percentile 95% confidence interval."""
    n = len(diffs)
    if n == 0:
        return None, None
    rng = random.Random(int(digest(seed_key)[:16], 16))
    means = []
    for _ in range(resamples):
        total = 0.0
        for _ in range(n):
            total += diffs[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    lo_idx = max(0, int(0.025 * resamples))
    hi_idx = min(resamples - 1, int(0.975 * resamples) - 1)
    return round(means[lo_idx], 4), round(means[hi_idx], 4)


def env_key_of(run):
    """Four-part environment fingerprint key for case_stats (E-15)."""
    fp = run.get('fingerprint') or {}
    c_rt = fp.get('consumer_runtime') if isinstance(fp.get('consumer_runtime'), dict) else {}
    return digest([
        fp.get('model_profile_digest') or (run.get('model') or {}).get('profile_digest') or (run.get('model') or {}).get('id') or '',
        fp.get('rubric_digest') or (run.get('judge_meta') or {}).get('rubric_digest') or '',
        fp.get('judge_model') or (run.get('judge') or {}).get('model') or '',
        c_rt.get('build_revision') or '',
    ])[:16]


def _case_trial_tallies(store, run):
    """Map case_id -> (passes, valid_trials) from trials table or case summaries."""
    trials = store.run_trials(run['id']) if store else []
    by_idx = {}
    for t in trials:
        by_idx.setdefault(t['case_index'], []).append(t)
    out = {}
    for idx, case in enumerate(run.get('cases') or []):
        cid = case.get('case_id') or str(idx)
        rows = by_idx.get(idx)
        if rows:
            passes, valid = 0, 0
            for t in rows:
                cat = t.get('category') or ''
                if cat in ('exec_env', 'judge_error', 'manual', 'pending', 'executing', 'unknown', 'cancelled'):
                    continue
                valid += 1
                if cat in ('pass', 'refusal_ok') or (not cat and t.get('verdict') == 'pass'):
                    passes += 1
            out[cid] = (passes, valid)
        else:
            valid = int(case.get('valid_trials') or 0)
            passes = int(case.get('pass_count') or 0)
            if not valid:
                j = case.get('override') or case.get('judgement') or {}
                v = j.get('verdict')
                if v in ('pass', 'partial', 'fail'):
                    valid = 1
                    passes = 1 if v == 'pass' else 0
            out[cid] = (passes, valid)
    return out


def record_baseline_stats(store, run):
    """Roll baseline case trials into case_stats (E-15)."""
    ontology_id = (run.get('package_ref') or {}).get('ontology_id') or ''
    eval_set_id = run.get('eval_set_id') or (run.get('gate_set') or {}).get('ontology_id') or 'default'
    if not ontology_id:
        return 0
    ekey = env_key_of(run)
    tallies = _case_trial_tallies(store, run)
    updated = 0
    for cid, (passes, valid) in tallies.items():
        if valid > 0:
            store.bump_case_stat(ontology_id, eval_set_id, cid, ekey, passes, valid)
            updated += 1
    return updated


def compute_aa(store, comparison, base_run, cand_run):
    """Compute A/A calibration metrics, store in aa-results, and detect 2 consecutive non-zero CIs (E-15)."""
    ontology_id = comparison.get('ontology_id') or (base_run.get('package_ref') or {}).get('ontology_id') or ''
    ekey = env_key_of(base_run)
    base_t = _case_trial_tallies(store, base_run)
    cand_t = _case_trial_tallies(store, cand_run)
    shared = sorted(set(base_t) & set(cand_t))

    diffs = []
    q_hat = {}
    flips = 0
    unstable = 0
    for cid in shared:
        bp, bv = base_t[cid]
        cp, cv = cand_t[cid]
        if bv <= 0 or cv <= 0:
            continue
        sb, sc = bp / bv, cp / cv
        diffs.append(sc - sb)
        q = (bp + cp) / (bv + cv)
        q_hat[cid] = round(q, 4)
        if abs(sc - sb) == 1.0:
            flips += 1
        if 0.0 < q < 1.0:
            unstable += 1

    valid_n = len(diffs)
    mean_delta = round(sum(diffs) / valid_n, 4) if valid_n else 0.0
    var = round(sum((d - mean_delta) ** 2 for d in diffs) / max(1, valid_n - 1), 6) if valid_n > 1 else 0.0
    ci_low, ci_high = bootstrap_ci(diffs, comparison['id']) if valid_n >= 2 else (None, None)
    ci_excludes_zero = bool(ci_low is not None and ci_high is not None and (ci_low > 0 or ci_high < 0))
    noise_allowance = flips + 1

    g_owner = gate_owner(ontology_id)
    prev_page = store.list(g_owner, 'aa-results', 0, 20)['items']
    existing = next((item for item in prev_page if item.get('comparison_id') == comparison['id']), None)
    if existing is not None:
        if not existing.get('ci_excludes_zero'):
            store.delete_setting(f'aa-gate-paused:{ontology_id}')
        return existing
    prev_nonzero = bool(prev_page and prev_page[0].get('ci_excludes_zero'))
    gate_paused = ci_excludes_zero and prev_nonzero

    result = {
        'ontology_id': ontology_id,
        'comparison_id': comparison['id'],
        'env_key': ekey,
        'valid_cases': valid_n,
        'stable_flips': flips,
        'noise_allowance': noise_allowance,
        'unstable_cases': unstable,
        'unstable_rate': round(unstable / valid_n, 4) if valid_n else 0.0,
        'delta': mean_delta,
        'ci_low': ci_low,
        'ci_high': ci_high,
        'paired_variance': var,
        'ci_excludes_zero': ci_excludes_zero,
        'gate_paused': gate_paused,
        'q_hat': q_hat,
        'created_at': time.time(),
    }
    saved = store.create(g_owner, 'aa-results', result)
    if gate_paused:
        store.put_setting(f'aa-gate-paused:{ontology_id}', {'paused': True, 'aa_id': saved['id'], 'at': time.time()})
    elif not ci_excludes_zero:
        store.delete_setting(f'aa-gate-paused:{ontology_id}')
    return saved


def latest_aa(store, ontology_id):
    items = store.list(gate_owner(ontology_id), 'aa-results', 0, 1)['items']
    paused = store.setting(f'aa-gate-paused:{ontology_id}')
    return {
        'latest': items[0] if items else None,
        'gate_paused': bool(paused and paused.get('paused')),
    }


# ----- E-16 Judge calibration & frozen 40-case anchor set -----

class CalibrationItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    case_id: str = Field(default='', max_length=64)
    question: str = Field(min_length=1, max_length=10000)
    reference: str = Field(min_length=1, max_length=20000)
    answer: str = Field(min_length=1, max_length=20000)
    human_verdict: str = Field(pattern=r'^(pass|partial|fail)$')
    split: str = Field(default='test', pattern=r'^(dev|test)$')


class CalibrationSetBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(default='Judge calibration set', min_length=1, max_length=120)
    items: list[CalibrationItem] = Field(min_length=1, max_length=500)


class AnchorSetBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(default='Judge anchor set', min_length=1, max_length=120)
    items: list[CalibrationItem] = Field(min_length=1, max_length=100)


def _binary_pass(verdict):
    return verdict == 'pass'


def run_calibration(store, judge, judge_settings, *, split='test'):
    """Evaluate admin judge calibration items using the shared default judge (E-16)."""
    if not judge_settings.default_enabled():
        raise Failure('judge_default_disabled', '管理员默认判分模型已停用', 409, 'judging')
    records = store.list('admin', 'judge-calibration', 0, 1)['items']
    if not records:
        raise Failure('calibration_missing', '尚未配置判分校准集', 404, 'judging')
    cal_set = records[0]
    items = [item for item in cal_set.get('items', []) if item.get('split', 'test') == split]
    if not items:
        raise Failure('calibration_empty', f'校准集缺少 {split} 切分的样本', 422, 'judging')
    current = judge_settings.effective(None)
    profile = judge.profile(current=current)

    tp = fn = tn = fp = 0
    details = []
    for idx, item in enumerate(items):
        res = judge.score(item['question'], item['reference'], item['answer'], current=current, use_v2=True)
        j_pass = _binary_pass(res.get('verdict'))
        h_pass = _binary_pass(item['human_verdict'])
        if not h_pass:
            if not j_pass:
                tp += 1
            else:
                fn += 1
        else:
            if j_pass:
                tn += 1
            else:
                fp += 1
        details.append({
            'index': idx, 'case_id': item.get('case_id', ''),
            'human': item['human_verdict'], 'judge': res.get('verdict'),
            'agree': j_pass == h_pass, 'reported_model': res.get('reported_model'),
        })

    n = len(items)
    agree = tp + tn
    agreement = round(agree / n, 4) if n else 0.0
    w_low = wilson_lower(agree, n)
    tpr = round(tp / (tp + fn), 4) if (tp + fn) else None
    tnr = round(tn / (tn + fp), 4) if (tn + fp) else None
    summary = {
        'calibration_set_id': cal_set['id'],
        'split': split,
        'judge_model': profile['model'],
        'judge_revision': profile['revision'],
        'total': n,
        'agree': agree,
        'agreement': agreement,
        'wilson_lower': w_low,
        'tpr': tpr,
        'tnr': tnr,
        'target': CALIBRATION_TARGET,
        'target_met': w_low >= CALIBRATION_TARGET,
        'checked_at': time.time(),
        'details': details,
    }
    store.put_setting('judge-calibration-latest', summary)
    return summary


def run_anchor_check(store, judge, judge_settings, *, reason='manual'):
    """Run frozen anchor set against default judge and detect drift (E-16)."""
    if not judge_settings.default_enabled():
        raise Failure('judge_default_disabled', '管理员默认判分模型已停用', 409, 'judging')
    records = store.list('admin', 'judge-anchor', 0, 1)['items']
    if not records:
        return None
    anchor_set = records[0]
    items = anchor_set.get('items') or []
    if not items:
        return None
    current = judge_settings.effective(None)
    profile = judge.profile(current=current)
    prev = store.setting('judge-anchor-latest') or {}
    prev_verdicts = prev.get('verdicts') or {}

    agree = 0
    flips = 0
    verdicts = {}
    reported_models = set()
    for idx, item in enumerate(items):
        key = item.get('case_id') or str(idx)
        res = judge.score(item['question'], item['reference'], item['answer'], current=current, use_v2=True)
        v = res.get('verdict')
        verdicts[key] = v
        if res.get('reported_model'):
            reported_models.add(res['reported_model'])
        if _binary_pass(v) == _binary_pass(item['human_verdict']):
            agree += 1
        if key in prev_verdicts and _binary_pass(prev_verdicts[key]) != _binary_pass(v):
            flips += 1

    n = len(items)
    agreement = round(agree / n, 4) if n else 0.0
    drifted = (agreement < CALIBRATION_TARGET) or (bool(prev_verdicts) and flips > ANCHOR_MAX_FLIPS)
    result = {
        'anchor_set_id': anchor_set['id'],
        'reason': reason,
        'judge_model': profile['model'],
        'judge_revision': profile['revision'],
        'reported_models': sorted(reported_models),
        'total': n,
        'agree': agree,
        'agreement': agreement,
        'flips': flips,
        'drifted': drifted,
        'verdicts': verdicts,
        'checked_at': time.time(),
    }
    store.put_setting('judge-anchor-latest', result)
    return result


def judge_health(store, judge_settings):
    """Combined calibration & anchor status used by gate comparisons (E-16)."""
    cal = store.setting('judge-calibration-latest')
    anchor = store.setting('judge-anchor-latest')
    current = judge_settings.effective(None) if judge_settings.default_enabled() else {}
    cur_rev = current.get('revision') or ''
    cal_matches = bool(cal and cal.get('judge_revision') == cur_rev)
    cal_met = bool(cal_matches and cal.get('target_met'))
    anchor_matches = bool(anchor and anchor.get('judge_revision') == cur_rev)
    now = time.time()
    anchor_stale = bool(anchor and (now - float(anchor.get('checked_at') or 0)) > ANCHOR_MAX_AGE_SECONDS)
    anchor_drifted = bool(anchor_matches and anchor.get('drifted'))
    notes = []
    if not cal_matches:
        notes.append('判分未校准')
    elif not cal_met:
        notes.append(f"判分校准 Wilson 下界 {cal['wilson_lower']:.2%} 低于 95%")
    if not anchor_matches:
        notes.append('漂移未监测')
    elif anchor_drifted:
        notes.append('锚定集检测到判分漂移')
    elif anchor_stale:
        notes.append('锚定集检查已超过 7 天')
    return {
        'calibrated': cal_matches,
        'calibration_target_met': cal_met,
        'wilson_lower': cal.get('wilson_lower') if cal_matches else None,
        'f5_flag': not cal_met,
        'anchor_checked': anchor_matches,
        'anchor_checked_at': anchor.get('checked_at') if anchor_matches else None,
        'anchor_stale': anchor_stale,
        'anchor_drifted': anchor_drifted,
        'notes': notes,
        'calibration': cal,
        'anchor': anchor,
    }


def register(app, prefix, store, judge, judge_settings, actor, require_admin, package_access):
    """Register E-15 (A/A & case_stats) and E-16 (judge calibration & anchor) routes."""

    @app.get(f'{prefix}/packages/{{ontology_id}}/aa-results')
    def get_aa_results(ontology_id: str, request: Request):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        return latest_aa(store, ontology_id)

    @app.get(f'{prefix}/packages/{{ontology_id}}/case-stats')
    def get_case_stats(ontology_id: str, request: Request, eval_set_id: str = '', env_key: str = ''):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        items = store.list_case_stats(ontology_id, eval_set_id or None, env_key or None)
        return {'ontology_id': ontology_id, 'items': items}

    @app.get(f'{prefix}/judge-calibration')
    def get_calibration_status(request: Request):
        actor(request)
        return judge_health(store, judge_settings)

    @app.put(f'{prefix}/judge-calibration/set')
    def save_calibration_set(body: CalibrationSetBody, request: Request):
        require_admin(request)
        existing = store.list('admin', 'judge-calibration', 0, 1)['items']
        payload = {'name': body.name, 'items': [item.model_dump() for item in body.items]}
        if existing:
            return store.save('admin', existing[0]['id'], payload)
        return store.create('admin', 'judge-calibration', payload)

    @app.post(f'{prefix}/judge-calibration/run')
    def execute_calibration(request: Request, split: str = 'test'):
        require_admin(request)
        return run_calibration(store, judge, judge_settings, split=split)

    @app.put(f'{prefix}/judge-anchor/set')
    def save_anchor_set(body: AnchorSetBody, request: Request):
        require_admin(request)
        existing = store.list('admin', 'judge-anchor', 0, 1)['items']
        payload = {'name': body.name, 'items': [item.model_dump() for item in body.items]}
        if existing:
            return store.save('admin', existing[0]['id'], payload)
        return store.create('admin', 'judge-anchor', payload)

    @app.post(f'{prefix}/judge-anchor/check')
    def execute_anchor_check(request: Request):
        require_admin(request)
        res = run_anchor_check(store, judge, judge_settings, reason='manual')
        if res is None:
            raise Failure('anchor_missing', '尚未配置 40 题锚定集', 404, 'judging')
        return res
