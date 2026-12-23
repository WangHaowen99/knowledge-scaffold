# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Shared pre-publication rule checks (M-01): run workspace-toolkit ontology_checker.py
on a workspace or frozen snapshot, record `.ontology-state/publish-check.json`, and
produce `static_checks` summaries for Hub releases, candidates, and release gates.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path

from .. import config
from .workspace import WorkspaceError, WorkspaceManager

SCRIPT_TIMEOUT = 180
MAX_PROBLEM_DETAILS = 30
PUBLISH_CHECK_REL = ('.ontology-state', 'publish-check.json')
CODE_CHECK_FAILED = 'ontology_check_failed'
_FALLBACK_ASSETS = Path(__file__).resolve().parents[3] / 'assets'


def script_path(name: str) -> Path:
    configured = Path(config.ASSETS_DIR) / 'workspace-toolkit' / 'scripts' / name
    if configured.is_file():
        return configured
    fallback = _FALLBACK_ASSETS / 'workspace-toolkit' / 'scripts' / name
    if fallback.is_file():
        return fallback
    return configured


@lru_cache(maxsize=8)
def _file_version(path_str: str) -> str:
    path = Path(path_str)
    if not path.is_file():
        return 'unknown'
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    return f'sha256:{digest}'


def checker_version() -> str:
    return _file_version(str(script_path('ontology_checker.py')))


def run_script(root: Path | str, name: str, *args: str):
    """Run a workspace-toolkit checker script on ``root``; reads files/git only, no service credentials."""
    script = script_path(name)
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG') if key in os.environ}
    env['PYTHONIOENCODING'] = 'utf-8'
    from . import schema_mode

    env[schema_mode.CHECKER_ENV] = schema_mode.checker_env_value(Path(root))
    result = subprocess.run(  # NOSONAR(S4721): fixed toolkit script and arguments, no shell
        [sys.executable, '-E', '-s', str(script), *args],
        cwd=Path(root),
        env=env,
        shell=False,
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=SCRIPT_TIMEOUT,
    )
    return json.loads(result.stdout or 'null')


def _normalize_issue(item: dict) -> dict:
    return {
        'severity': str(item.get('severity') or ''),
        'category': str(item.get('category') or ''),
        'file': str(item.get('file') or ''),
        'path': _workspace_path(str(item.get('file') or '')),
        'message': str(item.get('message') or ''),
    }


def _workspace_path(file_ref: str) -> str:
    clean = file_ref.strip().lstrip('./')
    if not clean:
        return ''
    if clean.startswith('ontology/'):
        return clean
    return f'ontology/{clean}'


def _has_ontology_docs(root: Path) -> bool:
    ontology_dir = root / 'ontology'
    if not ontology_dir.is_dir():
        return False
    for path in ontology_dir.rglob('*.md'):
        if path.name.lower() != 'index.md' and not path.name.startswith('.'):
            return True
    return False


def check_rules(root: Path | str) -> dict:
    """Run `ontology_checker.py ontology --json --include-scripts` against ``root``."""
    target = Path(root)
    version = checker_version()
    if not (target / 'ontology').is_dir() or not _has_ontology_docs(target):
        return {
            'passed': True,
            'ok': True,
            'errors': [],
            'warnings': [],
            'infos': [],
            'issues': [],
            'static_checks': {'critical': 0, 'warning': 0, 'info': 0, 'checker_version': version},
        }
    try:
        raw = run_script(target, 'ontology_checker.py', 'ontology', '--json', '--include-scripts')
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        err = {'severity': '错误', 'category': '检查异常', 'file': '', 'path': '',
               'message': f'规则检查未能完成：{exc}'}
        return {
            'passed': False,
            'ok': False,
            'errors': [err],
            'warnings': [],
            'infos': [],
            'issues': [err],
            'static_checks': {'critical': 1, 'warning': 0, 'info': 0, 'checker_version': version},
        }
    if not isinstance(raw, list):
        err = {'severity': '错误', 'category': '检查异常', 'file': '', 'path': '',
               'message': '规则检查返回格式无效'}
        return {
            'passed': False,
            'ok': False,
            'errors': [err],
            'warnings': [],
            'infos': [],
            'issues': [err],
            'static_checks': {'critical': 1, 'warning': 0, 'info': 0, 'checker_version': version},
        }
    issues = [_normalize_issue(item) for item in raw if isinstance(item, dict)]
    # M-01：数据绑定（列名对账）由独立可降级的 data_binding 门禁负责，且冻结快照不含 resource/ 资料，
    # 不在规则检查中重复阻断发布，避免工作区与冻结快照口径不一致或阻断降级发布。
    issues = [item for item in issues if item.get('category') != '列名对账']
    errors = [item for item in issues if item['severity'] == '错误']
    warnings = [item for item in issues if item['severity'] == '警告']
    infos = [item for item in issues if item['severity'] not in ('错误', '警告')]
    return {
        'passed': not errors,
        'ok': True,
        'errors': errors,
        'warnings': warnings,
        'infos': infos,
        'issues': issues,
        'static_checks': {
            'critical': len(errors),
            'warning': len(warnings),
            'info': len(infos),
            'checker_version': version,
        },
    }


def ensure_frozen_rules(frozen_root: Path | str, *, override_reason: str = '') -> dict:
    """Enforce rule checks on a frozen publication snapshot (`folder / 'input'`).

    Raises 409 `ontology_check_failed` when critical ('错误') issues exist unless an
    admin override reason is explicitly provided. Returns `static_checks` summary.
    """
    result = check_rules(frozen_root)
    summary = dict(result['static_checks'])
    if result['errors']:
        if override_reason:
            summary['overridden'] = True
            summary['override_reason'] = override_reason[:300]
            return summary
        problems = result['errors'][:MAX_PROBLEM_DETAILS]
        first = problems[0]
        location = f"{first['file']}：" if first.get('file') else ''
        cat_hint = '脚本契约无效：' if first.get('category') == '脚本契约' else ''
        raise WorkspaceError(
            f"规则检查发现 {len(result['errors'])} 个错误，无法发布（{cat_hint}{location}{first['message']}）",
            409,
            CODE_CHECK_FAILED,
            {
                'problems': problems,
                'total': len(result['errors']),
                'warnings': result['warnings'][:MAX_PROBLEM_DETAILS],
                'static_checks': summary,
            },
        )
    return summary


def record_path(root: Path | str) -> Path:
    return Path(root).joinpath(*PUBLISH_CHECK_REL)


def load_record(root: Path | str) -> dict | None:
    path = record_path(root)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def save_record(root: Path | str, revision: str, result: dict) -> dict:
    path = record_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        'passed': bool(result.get('passed')),
        'content_revision': revision,
        'static_checks': dict(result.get('static_checks') or {}),
        'errors': list(result.get('errors') or [])[:MAX_PROBLEM_DETAILS],
        'warnings': list(result.get('warnings') or [])[:MAX_PROBLEM_DETAILS],
        'total_errors': len(result.get('errors') or []),
        'total_warnings': len(result.get('warnings') or []),
        'checked_at': time.time(),
    }
    WorkspaceManager._atomic_write(path, json.dumps(record, ensure_ascii=False, sort_keys=True).encode('utf-8'))
    return record


def current_content_revision(root: Path | str) -> str:
    from . import hub_packages, knowledge_hub as transport

    target = Path(root)
    try:
        return hub_packages.content_revision(target)
    except WorkspaceError:
        onto = target / 'ontology'
        if not onto.is_dir() or onto.is_symlink():
            return ''
        files = {}
        try:
            for path in sorted(onto.rglob('*')):
                if path.is_symlink() or not path.is_file():
                    continue
                rel = path.relative_to(target).as_posix()
                if any(part.startswith('.') for part in Path(rel).parts):
                    continue
                files[rel] = transport.file_digest(path)
        except OSError:
            return ''
        return 'sha256:' + hub_packages.inputs_digest(files) if files else ''


def head_content_revision(root: Path | str) -> str:
    """Content revision of committed HEAD tree (the exact tree published by default), if available."""
    from . import hub_packages
    from .publish.service import resolve_commit
    from .publish.tree import release_tree

    target = Path(root)
    if not (target / '.git').exists():
        return ''
    try:
        commit = resolve_commit(target, None)
        with release_tree(target, commit) as tree:
            return hub_packages.content_revision(tree)
    except WorkspaceError:
        return ''


def run_and_record(root: Path | str, revision: str | None = None) -> dict:
    target = Path(root)
    rev = revision if revision is not None else current_content_revision(target)
    result = check_rules(target)
    return save_record(target, rev, result)


def validate_stage_state(root: Path | str) -> dict:
    """Whether the `validate` publish stage is satisfied: latest rule check passed and matches current revision."""
    target = Path(root)
    current_rev = current_content_revision(target)
    head_rev = head_content_revision(target)
    record = load_record(target)
    valid_revs = {r for r in (current_rev, head_rev) if r}
    if not record or not valid_revs:
        return {'finished': False, 'stale': bool(record), 'record': record, 'current_revision': current_rev or head_rev}
    same_revision = record.get('content_revision') in valid_revs
    return {
        'finished': bool(same_revision and record.get('passed') is True),
        'stale': not same_revision,
        'record': record,
        'current_revision': current_rev or head_rev,
    }
