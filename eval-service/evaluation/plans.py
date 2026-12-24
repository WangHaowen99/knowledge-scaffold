"""Append-only verification plans pre-registered before candidate, release-gate or A/A runs (E-24).

There is intentionally NO update API: to change rules, create a new plan. Conclusions reference ``plan_digest``.
"""
import uuid

from fastapi import Request

from .core import Failure, digest


def create_plan(store, owner, kind, subject_id, *, rules, case_ids, seed, rubric_digest='', model_digest=''):
    """Persist an immutable verification plan and return {plan_id, digest, body, ...}."""
    body = {
        'kind': kind,
        'subject_id': subject_id,
        'rules': rules,
        'case_ids': list(case_ids),
        'seed': str(seed),
        'rubric_digest': rubric_digest or '',
        'model_digest': model_digest or '',
    }
    plan_id = 'vp_' + uuid.uuid4().hex[:16]
    plan_digest = digest(body)
    return store.put_plan(plan_id, owner, kind, subject_id, plan_digest, body)


def register(app, prefix, store, actor, delegations):
    @app.get(f'{prefix}/verification-plans/{{plan_id}}')
    def get_plan(plan_id: str, request: Request):
        grant = delegations.verify(request)
        if not grant:
            actor(request)
        plan = store.get_plan(plan_id)
        if not plan:
            raise Failure('plan_not_found', '验证计划不存在', 404)
        return plan
