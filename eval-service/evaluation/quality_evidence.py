"""Quality evidence contract (ks.quality-evidence/v1, Appendix A.10), assembly, Hub delivery and retry outbox (E-26)."""
from datetime import datetime, timezone
import time
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from .core import Failure
from .store import gate_owner

SCHEMA_NAME = 'ks.quality-evidence/v1'
DECISIONS = ('pass', 'approved', 'rejected', 'override')
DIGEST_PATTERN = r'^(?:sha256:)?[a-f0-9]{64}$'


def _iso_now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _sha256_prefixed(value):
    s = str(value or '').strip().lower()
    if not s:
        return ''
    return s if s.startswith('sha256:') else f'sha256:{s}'


class EvidenceFingerprint(BaseModel):
    model_config = ConfigDict(extra='allow')
    eval_set_revision_digest: str = Field(default='', max_length=128)
    data_source: str = Field(default='none', max_length=128)
    answer_profile_digest: str = Field(default='', max_length=128)
    judge_rubric_digest: str = Field(default='', max_length=128)
    consumer_build: str = Field(default='', max_length=128)
    trials: int = Field(default=3, ge=1)


class EvidenceEvalSetDiff(BaseModel):
    model_config = ConfigDict(extra='allow')
    removed_regression: int = Field(default=0, ge=0)
    removed_critical: int = Field(default=0, ge=0)


class EvidenceL0(BaseModel):
    model_config = ConfigDict(extra='allow')
    critical: int = Field(default=0, ge=0)
    warning: int = Field(default=0, ge=0)


class EvidenceScore(BaseModel):
    model_config = ConfigDict(extra='allow')
    strict: float | None = None
    pass3: float | None = None
    valid: int = Field(default=0, ge=0)


class EvidenceComparison(BaseModel):
    model_config = ConfigDict(extra='allow')
    delta: float | None = None
    ci95: list[float] | None = None
    verdict: str = Field(default='', max_length=64)
    flags: list[str] = Field(default_factory=list)


class EvidenceCandidateItem(BaseModel):
    model_config = ConfigDict(extra='allow')
    candidate_id: str = Field(min_length=1, max_length=128)
    pattern_id: str = Field(default='', max_length=128)
    gate: str | None = Field(default=None, max_length=32)
    test: str | None = Field(default=None, max_length=32)
    p: float | None = None


class EvidenceGate(BaseModel):
    model_config = ConfigDict(extra='allow')
    decision: Literal['pass', 'approved', 'rejected', 'override']
    decided_by: Literal['rule', 'user'] = 'rule'
    approver: str | None = None
    reason: str | None = None


class QualityEvidenceV1(BaseModel):
    model_config = ConfigDict(extra='allow', populate_by_name=True)
    schema_: Literal['ks.quality-evidence/v1'] = Field(default=SCHEMA_NAME, alias='schema')
    release_id: str = Field(min_length=1, max_length=128)
    package_digest: str = Field(pattern=DIGEST_PATTERN)
    baseline_release_id: str = Field(default='', max_length=128)
    release_gate_id: str = Field(default='', max_length=128)
    verification_plan_digest: str = Field(default='', max_length=128)
    fingerprint: EvidenceFingerprint = Field(default_factory=EvidenceFingerprint)
    eval_set_diff: EvidenceEvalSetDiff = Field(default_factory=EvidenceEvalSetDiff)
    l0: EvidenceL0 = Field(default_factory=EvidenceL0)
    score: EvidenceScore = Field(default_factory=EvidenceScore)
    comparison: EvidenceComparison = Field(default_factory=EvidenceComparison)
    candidates: list[EvidenceCandidateItem] = Field(default_factory=list)
    visibility: Literal['holdout_sealed', 'eval_set_visible_to_modeling'] = 'eval_set_visible_to_modeling'
    gate: EvidenceGate
    created_at: str = Field(default_factory=_iso_now)


def json_schema():
    raw = QualityEvidenceV1.model_json_schema(by_alias=True)
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        '$id': 'https://example.com/contracts/flywheel/quality-evidence.v1.schema.json',
        '$comment': 'QualityEvidence v1 (ks.quality-evidence/v1, Appendix A.10) written by eval-service to Hub on release gate completion.',
        **raw,
    }


def assemble(*, formal_receipt, gate_record, comparison_result=None, calibration_health=None,
             holdout_summary=None, candidates=None, decision_override=None, approvals=None,
             consumer_runtime=None, visibility='eval_set_visible_to_modeling',
             decided_by='rule', approver=None, reason=None, fingerprint=None, score=None, eval_set_diff=None):
    """Build and validate a ks.quality-evidence/v1 dict ready for Hub per Appendix A.10."""
    comp = comparison_result or gate_record.get('comparison_result') or {}
    decision = decision_override or gate_record.get('final_decision') or gate_record.get('verdict') or 'approved'
    if decision == 'approve':
        decision = 'approved'
    elif decision == 'reject':
        decision = 'rejected'
    if decision not in DECISIONS:
        decision = 'approved' if gate_record.get('decision') else 'rejected'

    cand_list = []
    for c in candidates or ():
        g = c.get('gate') or {}
        t = c.get('test') or {}
        p_val = ((t.get('target') or {}).get('p') if isinstance(t, dict) else None)
        if p_val is None and isinstance(g, dict):
            p_val = (g.get('target') or {}).get('p')
        cand_list.append(EvidenceCandidateItem(
            candidate_id=c.get('candidate_id') or c.get('id') or '',
            pattern_id=c.get('pattern_id') or '',
            gate=g.get('verdict') if isinstance(g, dict) else None,
            test=t.get('verdict') if isinstance(t, dict) else None,
            p=p_val,
        ))

    static_checks = gate_record.get('static_checks') or {}
    ci95 = comp.get('ci95')
    if ci95 is None and comp.get('ci_low') is not None and comp.get('ci_high') is not None:
        ci95 = [comp['ci_low'], comp['ci_high']]

    counts = comp.get('counts') or {}
    valid_cases = int(comp.get('valid_cases') or 0)
    passed_cases = int(counts.get('stable_pass', 0)) + int(counts.get('fixed', 0))
    score_obj = score if isinstance(score, dict) else {
        'strict': round(passed_cases / valid_cases, 4) if valid_cases else None,
        'pass3': round(passed_cases / valid_cases, 4) if valid_cases else None,
        'valid': valid_cases,
    }
    fp_dict = dict(fingerprint or gate_record.get('fingerprint') or {})
    if consumer_runtime and isinstance(consumer_runtime, dict) and not fp_dict.get('consumer_build'):
        fp_dict['consumer_build'] = str(consumer_runtime.get('build_revision') or '')

    model = QualityEvidenceV1(
        schema=SCHEMA_NAME,
        release_id=formal_receipt['release_id'],
        package_digest=_sha256_prefixed(formal_receipt['package_digest']),
        baseline_release_id=gate_record.get('base_release_id', ''),
        release_gate_id=gate_record.get('release_gate_id') or gate_record.get('id', ''),
        verification_plan_digest=_sha256_prefixed(gate_record.get('plan_digest', '')),
        fingerprint=EvidenceFingerprint(**{k: v for k, v in fp_dict.items() if v is not None}),
        eval_set_diff=EvidenceEvalSetDiff(**(eval_set_diff or gate_record.get('eval_set_diff') or {})),
        l0=EvidenceL0(
            critical=int(static_checks.get('critical') or 0),
            warning=int(static_checks.get('warning') or 0),
        ),
        score=EvidenceScore(**score_obj),
        comparison=EvidenceComparison(
            delta=comp.get('delta'),
            ci95=ci95,
            verdict=str(comp.get('verdict') or ''),
            flags=list(comp.get('flags') or []),
        ),
        candidates=cand_list,
        visibility=visibility,
        gate=EvidenceGate(
            decision=decision,
            decided_by=decided_by if decided_by in ('rule', 'user') else 'rule',
            approver=approver,
            reason=reason,
        ),
        created_at=_iso_now(),
    )
    return model.model_dump(by_alias=True)


def deliver(store, http, config, owner, token, ontology_id, release_id, payload, *, queue_on_failure=True):
    """POST quality evidence to Hub; on transient failure queue into evidence-outbox for retry."""
    path = f"/api/packages/{quote(ontology_id, safe='')}/releases/{quote(release_id, safe='')}/quality-evidence"
    headers = {'X-Hub-Service-Token': config.hub_token} if config.hub_token else {}
    try:
        res = http.json('POST', config.hub_url, path, token=token, headers=headers, json=payload)
        return {'delivered': True, 'response': res}
    except Failure as exc:
        if not queue_on_failure:
            raise
        g_owner = gate_owner(ontology_id)
        item = store.create(g_owner, 'evidence-outbox', {
            'ontology_id': ontology_id,
            'release_id': release_id,
            'submitter': owner,
            'payload': payload,
            'status': 'pending',
            'attempts': 1,
            'last_error': exc.payload(),
            'created_at': time.time(),
            'updated_at': time.time(),
        })
        return {'delivered': False, 'outbox_id': item['id'], 'error': exc.payload()}


def retry_outbox(store, http, config, delegations):
    """Best-effort retry of pending quality-evidence deliveries using package delegations."""
    with store.lock:
        rows = store.db.execute(
            "SELECT owner, id FROM records WHERE kind='evidence-outbox' AND json_extract(body,'$.status')='pending'"
        ).fetchall()
    retried = 0
    for row in rows:
        item = store.get(row['owner'], row['id'], 'evidence-outbox')
        grant = delegations.for_package(item['submitter'], item['ontology_id'])
        if not grant:
            continue
        try:
            token, _ = delegations.login(grant)
            res = deliver(store, http, config, item['submitter'], token,
                          item['ontology_id'], item['release_id'], item['payload'], queue_on_failure=False)
            store.save(row['owner'], row['id'], dict(item, status='delivered', response=res['response'],
                                                     updated_at=time.time()))
            retried += 1
        except Failure as exc:
            store.save(row['owner'], row['id'], dict(item, attempts=int(item.get('attempts', 0)) + 1,
                                                     last_error=exc.payload(), updated_at=time.time()))
    return retried
