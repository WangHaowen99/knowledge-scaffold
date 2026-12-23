"""Lessons learned from candidate outcomes and rejected-approach blacklist (E-25).

Every candidate outcome drafts a lesson. Before publishing a lesson to modeling, it is checked against
gate, test and holdout questions via ``suggestions.common()`` to block wording leaks. Rejected/returned
candidates can register their ``diff_digest`` as ``blocked_digest`` to block identical retries.
"""
import time
import uuid
from typing import Literal

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from . import gate_sets, suggestions
from .core import Failure
from .store import gate_owner

LEAK_CHARS = 8


def _leak_matches(text, sealed_questions):
    from difflib import SequenceMatcher
    hits = []
    if not text:
        return hits
    for q in sealed_questions or ():
        if not q:
            continue
        match = SequenceMatcher(None, text, q, autojunk=False).find_longest_match(0, len(text), 0, len(q))
        if match.size >= LEAK_CHARS or suggestions.common(text, q) >= LEAK_CHARS:
            hits.append(q[:80])
    return hits


def draft_with_judge(judge, judge_settings, *, pattern, candidate, outcome, summary_hint=''):
    """Use the shared default judge model to draft generalized lesson fields without sealed wording (E-25)."""
    if not judge or not judge_settings or not judge_settings.default_enabled():
        return None
    current = judge_settings.effective(None)
    profile = judge.profile(current=current)
    prompt = {
        'pattern_name': (pattern or {}).get('name', ''),
        'pattern_scope': (pattern or {}).get('scope', ''),
        'pattern_category': (pattern or {}).get('category', ''),
        'outcome': outcome,
        'changed_files': candidate.get('changed_files') or [],
        'candidate_summary': candidate.get('summary') or summary_hint,
        'gate': candidate.get('gate'),
        'test': candidate.get('test'),
    }
    schema = {
        'type': 'object',
        'properties': {
            'summary': {'type': 'string'},
            'rule_lesson': {'type': 'string'},
            'boundary': {'type': 'string'},
        },
        'required': ['summary', 'rule_lesson', 'boundary'],
        'additionalProperties': False,
    }
    try:
        resp = judge.http.json(
            'POST', current['url'], '/chat/completions', token=current['key'], timeout=60,
            json={
                'model': profile['model'],
                'temperature': 0,
                'messages': [
                    {'role': 'system', 'content': '根据候选验证结果起草一条泛化的知识库经验（summary/rule_lesson/boundary），不要包含具体题面或个例数值。'},
                    {'role': 'user', 'content': __import__('json').dumps(prompt, ensure_ascii=False)},
                ],
                'tools': [{'type': 'function', 'function': {'name': 'submit_lesson', 'parameters': schema}}],
                'tool_choice': {'type': 'function', 'function': {'name': 'submit_lesson'}},
            },
        )
        call = resp['choices'][0]['message']['tool_calls'][0]['function']
        data = __import__('json').loads(call['arguments'])
        if isinstance(data, dict) and call.get('name') == 'submit_lesson':
            return {
                'summary': str(data.get('summary') or '')[:2000],
                'rule_lesson': str(data.get('rule_lesson') or '')[:2000],
                'boundary': str(data.get('boundary') or '')[:2000],
            }
    except Exception:
        return None
    return None


def draft_lesson(store, ontology_id, pattern_id, candidate_id, outcome, *,
                 summary='', rule_lesson='', boundary='', blocked_digest=None):
    """Automatically create a draft lesson for a candidate outcome (E-25)."""
    lesson_id = 'ls_' + uuid.uuid4().hex[:16]
    lesson = {
        'lesson_id': lesson_id,
        'owner': gate_owner(ontology_id),
        'ontology_id': ontology_id,
        'pattern_id': pattern_id,
        'candidate_id': candidate_id,
        'outcome': outcome,
        'summary': summary[:2000],
        'rule_lesson': rule_lesson[:2000],
        'boundary': boundary[:2000],
        'blocked_digest': blocked_digest if outcome in ('rejected', 'returned', 'rejected_scope') else None,
        'status': 'draft',
        'reviewed_by': None,
        'created': time.time(),
    }
    store.put_lesson(lesson)
    return store.get_lesson(lesson_id)


def _sealed_questions_for_pattern(store, ontology_id, pattern_id):
    questions = list(gate_sets.holdout_question_keys(store, ontology_id))
    gs = gate_sets.get_gate_set(store, ontology_id)
    by_id = {c['case_id']: c.get('question', '') for c in ((gs or {}).get('cases') or []) if c.get('case_id')}
    for pc in store.pattern_cases_of(pattern_id):
        if pc['split'] in ('gate', 'test') and pc['case_id'] in by_id:
            questions.append(by_id[pc['case_id']])
    return questions


def review_lesson(store, lesson_id, reviewer, *, action='review', summary=None, rule_lesson=None, boundary=None):
    lesson = store.get_lesson(lesson_id)
    if not lesson:
        raise Failure('lesson_not_found', '经验记录不存在', 404)
    new_summary = lesson['summary'] if summary is None else summary[:2000]
    new_rule = lesson['rule_lesson'] if rule_lesson is None else rule_lesson[:2000]
    new_boundary = lesson['boundary'] if boundary is None else boundary[:2000]

    if action in ('review', 'publish'):
        sealed = _sealed_questions_for_pattern(store, lesson['ontology_id'], lesson['pattern_id'])
        leaks = _leak_matches(' '.join((new_summary, new_rule, new_boundary)), sealed)
        if leaks:
            raise Failure('lesson_leak_detected', '经验正文与门禁/测试/留出题干存在连续重合，请改写后再发布', 422,
                          details={'leak_count': len(leaks)})
        status = 'reviewed'
    else:
        status = 'archived'

    updated = dict(lesson, summary=new_summary, rule_lesson=new_rule, boundary=new_boundary,
                   status=status, reviewed_by=reviewer)
    store.put_lesson(updated)
    return store.get_lesson(lesson_id)


class LessonReviewBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['review', 'publish', 'archive'] = 'review'
    summary: str | None = Field(default=None, max_length=2000)
    rule_lesson: str | None = Field(default=None, max_length=2000)
    boundary: str | None = Field(default=None, max_length=2000)


def register(app, prefix, store, actor, package_access, delegations):
    @app.get(f'{prefix}/patterns/{{pattern_id}}/lessons')
    def list_pattern_lessons(pattern_id: str, request: Request):
        grant = delegations.verify(request)
        pattern = store.get_pattern(pattern_id)
        if not pattern:
            raise Failure('pattern_not_found', '失败模式不存在', 404)
        if grant:
            if grant['ontology_id'] != pattern['ontology_id']:
                raise Failure('delegation_scope', '委托仅适用于登记的知识包', 403, 'authorization')
            items = [l for l in store.list_lessons(pattern_id=pattern_id) if l.get('status') in ('reviewed', 'published')]
        else:
            owner, token = actor(request)
            package_access.require(owner, token, pattern['ontology_id'])
            items = store.list_lessons(pattern_id=pattern_id)
        return {'pattern_id': pattern_id, 'items': items}

    @app.post(f'{prefix}/lessons/{{lesson_id}}/review')
    def review(lesson_id: str, body: LessonReviewBody, request: Request):
        owner, token = actor(request)
        lesson = store.get_lesson(lesson_id)
        if not lesson:
            raise Failure('lesson_not_found', '经验记录不存在', 404)
        package_access.require(owner, token, lesson['ontology_id'])
        return review_lesson(store, lesson_id, owner, action=body.action,
                             summary=body.summary, rule_lesson=body.rule_lesson, boundary=body.boundary)
