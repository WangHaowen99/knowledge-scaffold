# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Failure pattern discovery and pack caching for the modeling flywheel (M-09 / Appendix A.6).

Pattern packs are stored in `.ontology-state/eval-service/patterns/<pattern_id>.json` (gitignored,
never committed into version history so training cases never pollute the ontology repository) and
cached independently by `pack_revision` (separate from `imports.json`).
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .. import eval_client, knowledge_hub
from ..workspace import WorkspaceError

PATTERN_STATE_DIR = ('.ontology-state', 'eval-service', 'patterns')
_SAFE_PATTERN_ID = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$')


def _safe_id(pattern_id: str) -> str:
    value = str(pattern_id or '').strip()
    if not _SAFE_PATTERN_ID.fullmatch(value):
        raise WorkspaceError('失败模式标识无效', 400, 'invalid_pattern_id')
    return value


def pack_path(root: Path | str, pattern_id: str) -> Path:
    return Path(root).joinpath(*PATTERN_STATE_DIR, f'{_safe_id(pattern_id)}.json')


def pack_rel_path(pattern_id: str) -> str:
    return '/'.join((*PATTERN_STATE_DIR, f'{_safe_id(pattern_id)}.json'))


def load_cached_pack(root: Path | str, pattern_id: str) -> dict | None:
    path = pack_path(root, pattern_id)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def save_pack(root: Path | str, pattern_id: str, pack: dict) -> Path:
    path = pack_path(root, pattern_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {**pack, '_cached_at': time.time()}
    knowledge_hub.save(path, record)
    return path


def normalize_pack(raw: dict) -> dict:
    """Normalize Appendix A.6 pattern pack (with defensive compatibility for flat shapes)."""
    if not isinstance(raw, dict):
        raise WorkspaceError('失败模式材料包格式无效', 502, 'eval_invalid_response')
    pattern_obj = raw.get('pattern') if isinstance(raw.get('pattern'), dict) else {}
    sealed = raw.get('sealed_counts') if isinstance(raw.get('sealed_counts'), dict) else {}
    flat_counts = raw.get('counts') if isinstance(raw.get('counts'), dict) else {}
    return {
        'pack_revision': raw.get('pack_revision') if raw.get('pack_revision') is not None else raw.get('revision', 1),
        'pattern': {
            'pattern_id': pattern_obj.get('pattern_id') or raw.get('pattern_id') or raw.get('id') or '',
            'name': pattern_obj.get('name') or raw.get('name') or '',
            'scope': pattern_obj.get('scope') or raw.get('scope') or '',
            'category': pattern_obj.get('category') or raw.get('category') or '',
            'version': pattern_obj.get('version') or raw.get('version') or 1,
            'symptoms': pattern_obj.get('symptoms') or (raw.get('content') or {}).get('symptom', ''),
            'suspected_cause': pattern_obj.get('suspected_cause') or (raw.get('content') or {}).get('root_cause', ''),
            'guideline': pattern_obj.get('guideline') or (raw.get('content') or {}).get('guideline', ''),
        },
        'training_cases': list(raw.get('training_cases') or []),
        'sealed_counts': {
            'gate': int(sealed.get('gate', flat_counts.get('gate', 0)) or 0),
            'test': int(sealed.get('test', flat_counts.get('test', 0)) or 0),
            'holdout': int(sealed.get('holdout', flat_counts.get('holdout', 0)) or 0),
        },
        'lessons': list(raw.get('lessons') or []),
        'blocked': list(raw.get('blocked') or []),
        'items': list(raw.get('items') or []),
    }


def fetch_pack(root: Path | str, credential, pattern_id: str, *, expected_revision=None) -> tuple[str, dict]:
    """Fetch pattern pack and cache it by `pack_revision` in `.ontology-state/eval-service/patterns/`."""
    cached = load_cached_pack(root, pattern_id)
    if (
        cached is not None
        and expected_revision is not None
        and cached.get('pack_revision') == expected_revision
    ):
        return pack_rel_path(pattern_id), cached
    remote = normalize_pack(eval_client.pattern_pack(credential, pattern_id))
    if cached is not None and cached.get('pack_revision') == remote.get('pack_revision'):
        return pack_rel_path(pattern_id), cached
    save_pack(root, pattern_id, remote)
    return pack_rel_path(pattern_id), remote


def list_active(credential, ontology_id: str) -> tuple[bool, list[dict]]:
    """Query active patterns for ``ontology_id``.

    Returns `(supported, items)`. When the evaluation service returns 404 (`eval_not_found`),
    `supported` is False so the flywheel falls back to M-05 comparison mode.
    """
    if not credential or not ontology_id:
        return False, []
    try:
        resp = eval_client.patterns(credential, ontology_id, status='active')
    except WorkspaceError as exc:
        if exc.code == 'eval_not_found':
            return False, []
        raise
    if not isinstance(resp, dict):
        return False, []
    items = [item for item in (resp.get('items') or []) if isinstance(item, dict)]
    # Ignore F-category consumer-side patterns defensively
    items = [item for item in items if str(item.get('category') or '').upper() != 'F' and not item.get('for_consumer')]
    return True, items


def has_gate_set(credential, ontology_id: str) -> bool:
    """Whether ``ontology_id`` has a configured package gate set on the evaluation service (M-07)."""
    if not credential or not ontology_id:
        return False
    try:
        resp = eval_client.gate_set(credential, ontology_id)
    except WorkspaceError as exc:
        if exc.code == 'eval_not_found':
            return False
        raise
    if not isinstance(resp, dict):
        return False
    if resp.get('exists') is True:
        return True
    counts = resp.get('counts')
    if isinstance(counts, dict) and sum(int(v or 0) for v in counts.values()) > 0:
        return True
    return bool(resp.get('cases'))


def pattern_mode_available(credential, ontology_id: str) -> tuple[bool, list[dict]]:
    """M-07 path switch: pattern-candidate flow is active iff GET /patterns returns 200 AND package has a gate set."""
    supported, items = list_active(credential, ontology_id)
    if not supported:
        return False, []
    if not has_gate_set(credential, ontology_id):
        return False, []
    return True, items


def card_view(pattern: dict, pack: dict | None = None) -> dict:
    """Build pattern card summary for the flywheel UI (M-09 item 4)."""
    p_info = (pack or {}).get('pattern') or {}
    counts = pattern.get('counts') or {}
    sealed = (pack or {}).get('sealed_counts') or {}
    lessons = (pack or {}).get('lessons') or pattern.get('lessons') or []
    return {
        'pattern_id': pattern.get('pattern_id') or p_info.get('pattern_id') or '',
        'name': pattern.get('name') or p_info.get('name') or '',
        'scope': pattern.get('scope') or p_info.get('scope') or '',
        'category': pattern.get('category') or p_info.get('category') or '',
        'status': pattern.get('status') or 'active',
        'guideline': p_info.get('guideline') or pattern.get('guideline') or (pattern.get('content') or {}).get('guideline') or '',
        'counts': {
            'training': int(counts.get('training', len((pack or {}).get('training_cases') or [])) or 0),
            'gate': int(counts.get('gate', sealed.get('gate', 0)) or 0),
            'test': int(counts.get('test', sealed.get('test', 0)) or 0),
        },
        'lessons': [
            {
                'lesson_id': item.get('lesson_id') or '',
                'outcome': item.get('outcome') or '',
                'summary': item.get('summary') or '',
                'rule_lesson': item.get('rule_lesson') or '',
            }
            for item in lessons[:5]
            if isinstance(item, dict)
        ],
        'rejected_streak': int(pattern.get('rejected_streak') or 0),
        'open_candidate_id': pattern.get('open_candidate_id') or None,
    }
