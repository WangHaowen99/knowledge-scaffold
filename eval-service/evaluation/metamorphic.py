"""Metamorphic question expansion (alias, paraphrase, unit_window) and parent-grouped generalization (E-29).

Derived cases carry ``parent_case_id``, NEVER enter ``holdout`` and are excluded from the main ``strict_score``
denominator. In reporting they are grouped by ``parent_case_id`` (never treated as independent trials).
"""
import re
import secrets

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from . import mapping_rules, scoring
from .core import Failure, digest

UNIT_WINDOW_SWAPS = (
    ('近7天', '最近一周'),
    ('最近一周', '近7天'),
    ('近30天', '最近一个月'),
    ('最近一个月', '近30天'),
    ('今年', '本年度'),
    ('本年度', '今年'),
    ('本月', '当月'),
    ('当月', '本月'),
    ('万元', '元（请换算为万元）'),
    ('百分比', '占比（%）'),
)
PARAPHRASE_PREFIXES = ('请帮我核查一下：', '麻烦统计并说明：', '请问')


def generate_variants(case, *, aliases=None, kinds=('alias', 'paraphrase', 'unit_window')):
    """Generate deterministic metamorphic variants linked via ``parent_case_id``."""
    parent_id = case.get('case_id')
    if not parent_id:
        raise Failure('case_id_required', '蜕变扩题要求原用例已有稳定 case_id', 422)
    question = str(case.get('question') or '').strip()
    if not question:
        return []

    variants = []
    seen_q = {question}

    def _make(kind, new_q, detail):
        if new_q in seen_q:
            return
        seen_q.add(new_q)
        cid = 'c_' + digest([parent_id, kind, new_q])[:12]
        item = {
            'case_id': cid,
            'parent_case_id': parent_id,
            'question': new_q,
            'reference': case.get('reference', ''),
            'source': {'type': 'metamorphic', 'kind': kind, 'detail': detail},
        }
        if case.get('expect'):
            item['expect'] = case['expect']
        if case.get('tags'):
            item['tags'] = case['tags']
        variants.append(item)

    if 'alias' in kinds and aliases:
        for term, alts in aliases.items():
            if term and term in question and alts:
                _make('alias', question.replace(term, alts[0], 1), f'{term}->{alts[0]}')
                break

    if 'unit_window' in kinds:
        for src, dst in UNIT_WINDOW_SWAPS:
            if src in question:
                _make('unit_window', question.replace(src, dst, 1), f'{src}->{dst}')
                break

    if 'paraphrase' in kinds:
        stripped = re.sub(r'^(?:请问|请帮我|麻烦)\s*', '', question).rstrip('？?。.')
        prefix = PARAPHRASE_PREFIXES[int(digest(parent_id)[:4], 16) % len(PARAPHRASE_PREFIXES)]
        _make('paraphrase', f'{prefix}{stripped}？', 'paraphrase')

    return variants


def summarize_metamorphic(cases):
    """Group derived cases by parent_case_id and compute parent-level generalization consistency (E-29)."""
    parents = {c['case_id']: c for c in cases if c.get('case_id') and not c.get('parent_case_id')}
    groups = {}
    for c in cases:
        pid = c.get('parent_case_id')
        if not pid:
            continue
        groups.setdefault(pid, []).append(c)

    items = []
    consistent_parents = 0
    evaluated_parents = 0
    for pid, children in sorted(groups.items()):
        p_case = parents.get(pid)
        p_cat = scoring.failure_class(p_case)[0] if p_case else None
        p_pass = p_cat in ('pass', 'refusal_ok') if p_cat else None
        child_results = []
        valid_children = 0
        passed_children = 0
        for ch in children:
            cat = scoring.failure_class(ch)[0]
            if cat in scoring.EXCLUDED_FROM_STRICT:
                continue
            valid_children += 1
            ok = cat in ('pass', 'refusal_ok')
            if ok:
                passed_children += 1
            child_results.append({'case_id': ch.get('case_id'), 'kind': (ch.get('source') or {}).get('kind', ''), 'passed': ok, 'category': cat})
        consistent = None
        if valid_children > 0:
            evaluated_parents += 1
            all_pass = passed_children == valid_children
            consistent = (all_pass if p_pass is None else (p_pass and all_pass))
            if consistent:
                consistent_parents += 1
        items.append({
            'parent_case_id': pid,
            'parent_passed': p_pass,
            'variants_total': len(children),
            'variants_valid': valid_children,
            'variants_passed': passed_children,
            'consistent': consistent,
            'variants': child_results,
        })

    return {
        'parent_count': len(items),
        'evaluated_parents': evaluated_parents,
        'consistent_parents': consistent_parents,
        'generalization_rate': round(consistent_parents / evaluated_parents, 4) if evaluated_parents else None,
        'items': items,
    }


class MetamorphicGenerateBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    cases: list[dict] = Field(min_length=1, max_length=200)
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    kinds: list[str] = Field(default_factory=lambda: ['alias', 'paraphrase', 'unit_window'])


def register(app, prefix, store, actor, read_run, package_access):
    @app.post(f'{prefix}/packages/{{ontology_id}}/metamorphic/generate')
    def generate(ontology_id: str, body: MetamorphicGenerateBody, request: Request):
        owner, token = actor(request)
        package_access.require(owner, token, ontology_id)
        out = []
        for case in body.cases:
            out.extend(generate_variants(case, aliases=body.aliases, kinds=tuple(body.kinds)))
        return {'ontology_id': ontology_id, 'items': out}

    @app.get(f'{prefix}/runs/{{rid}}/metamorphic')
    def run_metamorphic(rid: str, request: Request):
        _owner, run = read_run(request, rid)
        return {'run_id': run['id'], **summarize_metamorphic(run.get('cases') or [])}
