"""Promote confirmed consumer feedback into encrypted gate candidate cases before 90-day signal purge (E-28).

Candidate content is COPIED (never referenced by signal_id) and encrypted via ``store.encrypt``, stored under
``gate_owner(ontology_id)``, deduplicated across package versions by ``pipeline.fingerprint``, and approved
into the gate set's ``capability`` split (NEVER ``holdout``).
"""
import time
from typing import Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from .. import gate_sets
from ..core import Failure
from ..store import gate_owner
from .pipeline import fingerprint


def promote_from_feedback_run(store, ontology_id, run, *, creator=''):
    """Copy & encrypt question/answer/reference from a feedback run into gate-candidates, deduped by fingerprint."""
    g_owner = gate_owner(ontology_id)
    existing = store.list(g_owner, 'gate-candidates', 0, 500)['items']
    seen_fps = {item.get('fingerprint') for item in existing if item.get('fingerprint')}
    created = []
    skipped = 0
    for idx, case in enumerate(run.get('cases') or []):
        q = str(case.get('question') or '').strip()
        if not q:
            continue
        fp = fingerprint(q)
        if fp in seen_fps:
            skipped += 1
            continue
        seen_fps.add(fp)
        payload = {
            'question': q,
            'reference': str(case.get('reference') or '').strip(),
            'answer': str(case.get('answer') or '').strip(),
            'correction': str(case.get('correction') or '').strip(),
        }
        rec = store.create(g_owner, 'gate-candidates', {
            'ontology_id': ontology_id,
            'fingerprint': fp,
            'source_run_id': run.get('id', ''),
            'source_version': (run.get('base_ref') or run.get('package_ref') or {}).get('version', ''),
            'status': 'pending',
            'encrypted_content': store.encrypt(payload),
            'created_by': creator,
            'created_at': time.time(),
        })
        created.append({'id': rec['id'], 'fingerprint': fp, 'status': 'pending'})
    return {'created': created, 'skipped_duplicates': skipped}


def list_candidates(store, ontology_id, status=''):
    rows = store.list(gate_owner(ontology_id), 'gate-candidates', 0, 500)['items']
    items = []
    for r in rows:
        if status and r.get('status') != status:
            continue
        content = store.decrypt(r['encrypted_content']) if r.get('encrypted_content') else {}
        items.append({
            'id': r['id'],
            'ontology_id': r['ontology_id'],
            'fingerprint': r.get('fingerprint'),
            'source_run_id': r.get('source_run_id'),
            'source_version': r.get('source_version'),
            'status': r.get('status'),
            'question': content.get('question', ''),
            'reference': content.get('reference', ''),
            'answer': content.get('answer', ''),
            'self_reviewed': bool(r.get('self_reviewed')),
            'reviewed_by': r.get('reviewed_by'),
            'created_at': r.get('created_at'),
        })
    return items


def review_candidate(store, ontology_id, cid, reviewer, action, *, reference=None, expect=None):
    """Approve a feedback candidate into capability split (NEVER holdout) or reject it."""
    g_owner = gate_owner(ontology_id)
    rec = store.get(g_owner, cid, 'gate-candidates')
    if rec.get('status') != 'pending':
        raise Failure('candidate_reviewed', '该候选题已审核过', 409)
    content = store.decrypt(rec['encrypted_content']) if rec.get('encrypted_content') else {}
    gs = gate_sets.get_gate_set(store, ontology_id)
    stewards = (gs or {}).get('stewards') or []
    self_reviewed = len(stewards) <= 1 or reviewer == rec.get('created_by')

    if action == 'approve':
        final_ref = reference if reference is not None else content.get('reference', '')
        case = {
            'question': content.get('question', ''),
            'reference': final_ref,
            'source': {
                'type': 'feedback',
                'gate_candidate_id': cid,
                'source_version': rec.get('source_version', ''),
                'self_reviewed': self_reviewed,
            },
        }
        if expect:
            case['expect'] = expect
        gate_sets.add_case_to_split(store, ontology_id, reviewer, case, split='capability')
        new_status = 'approved'
    else:
        new_status = 'rejected'

    saved = store.save(g_owner, cid, dict(rec, status=new_status, reviewed_by=reviewer,
                                          self_reviewed=self_reviewed, reviewed_at=time.time()))
    return {'id': saved['id'], 'status': saved['status'], 'self_reviewed': self_reviewed, 'split': 'capability' if action == 'approve' else None}


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['approve', 'reject']
    reference: str | None = Field(default=None, max_length=20000)
    expect: dict | None = None


def register(app, prefix, store, actor, package_access):
    from .store import run_owner

    @app.post(f'{prefix}/feedback/runs/{{rid}}/promote-candidates', status_code=201)
    def promote(rid: str, request: Request, ontology_id: str):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        run = store.get(run_owner(ontology_id), rid, 'runs')
        return promote_from_feedback_run(store, ontology_id, run, creator=owner)

    @app.get(f'{prefix}/packages/{{ontology_id}}/gate-candidates')
    def listing(ontology_id: str, request: Request, status: str = ''):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        return {'ontology_id': ontology_id, 'items': list_candidates(store, ontology_id, status)}

    @app.post(f'{prefix}/packages/{{ontology_id}}/gate-candidates/{{cid}}/review')
    def review(ontology_id: str, cid: str, body: ReviewBody, request: Request):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        return review_candidate(store, ontology_id, cid, owner, body.action, reference=body.reference, expect=body.expect)
