#!/usr/bin/env python3
"""Object candidate coverage: a versioned ledger, distinct from file validation.

The ledger travels with object edits in Git. Reads never change project files.
CLI summaries are paged (at most 50 candidates); full records stay in the ledger.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile

import blueprint
import onto_metamodel as mm
import research_review

LEDGER = '.onto/object-coverage.json'
FORMAT = 'onto-object-coverage/1'
EXCLUDE_OPTION = '不纳入本项目'
RECOVER_COMMAND = '/ontology-extract-object 恢复覆盖'


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _path(root: Path, rel: str) -> Path:
    parts = PurePosixPath(rel).parts
    invalid_prefix = not parts or '\\' in rel or ':' in rel
    if invalid_prefix or rel.startswith('/') or '..' in parts:
        raise ValueError('覆盖记录路径不合法')
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError('覆盖记录不读取符号链接')
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('覆盖记录路径越界')
    return path


def _read(root: Path) -> dict | None:
    path = _path(root, LEDGER)
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('format') != FORMAT:
        raise ValueError('对象覆盖记录格式不兼容')
    if not isinstance(data.get('source_revision'), str) or not isinstance(data.get('items'), dict):
        raise ValueError('对象覆盖记录格式不兼容')
    if any(not isinstance(key, str) or not isinstance(item, dict) or item.get('status') not in
           ('pending', 'resolved', 'excluded') for key, item in data['items'].items()):
        raise ValueError('对象覆盖条目格式不兼容')
    return data


def _candidates(root: Path) -> tuple[list[dict], str]:
    items = {}
    reports = research_review.report_paths(root)
    for rel in reports:
        raw = _path(root, rel).read_text(encoding='utf-8')
        sections = [body for title, body in mm.split_sections(raw) if title == '业务项清单']
        if len(sections) > 1:
            raise ValueError('业务项清单重复，需合并后核验')
        for row in _candidate_rows(sections[0] if sections else ''):
            if not {'业务项ID', '业务项名称', '分类'} <= row.keys():
                raise ValueError('业务项清单格式不兼容，需补齐稳定 ID、名称与分类后核验')
            if row.get('分类') not in ('对象', '操作', '规则', '指标'):
                raise ValueError('业务项清单分类不合法，不能当作没有对象候选')
            if row.get('分类') != '对象':
                continue
            item_id, name = row.get('业务项ID', '').strip(), row.get('业务项名称', '').strip()
            if not item_id or not name:
                raise ValueError('对象候选缺少稳定业务项 ID 或名称')
            item = items.setdefault(item_id, {'item_id': item_id, 'name': name, 'sources': []})
            if item['name'] != name:
                raise ValueError('同一业务项 ID 对应不同对象候选')
            item['sources'].append(rel)
    review = research_review.load_review(root) or {}
    revision = _digest({'reports': research_review.file_revisions(root, reports),
                        'inputs': review.get('inputs'), 'materials': review.get('materials'),
                        'goal': review.get('goal_revision')})
    return sorted(items.values(), key=lambda item: item['item_id']), revision


def _candidate_rows(body: str) -> list[dict]:
    if not body.strip():
        return []
    lines = [line.strip() for line in body.splitlines() if line.strip().startswith('|')]
    if len(lines) < 2:
        raise ValueError('业务项清单表格格式不兼容，不能当作没有对象候选')
    cells = [_table_cells(line) for line in lines]
    header, separator = cells[:2]
    if len(separator) != len(header) or any(re.fullmatch(r':?-+:?', cell) is None for cell in separator):
        raise ValueError('业务项清单表格分隔行不合法')
    if not {'业务项ID', '业务项名称', '分类'} <= set(header) or '' in header or len(set(header)) != len(header):
        raise ValueError('业务项清单格式不兼容，需补齐稳定 ID、名称与分类后核验')
    if any(len(row) != len(header) for row in cells[2:]):
        raise ValueError('业务项清单数据列数不匹配，不能忽略候选或多余字段')
    return [dict(zip(header, row)) for row in cells[2:]]


def _table_cells(line: str) -> list[str]:
    # Keep empty cells and escaped pipes; stripping every edge pipe would hide malformed columns.
    cells = re.split(r'(?<!\\)\|', line)[1:]
    if cells[-1] == '':
        cells.pop()
    return [cell.strip().replace('\\|', '|') for cell in cells]


def _objects(root: Path) -> dict[str, list[str]]:
    directory = _path(root, 'ontology/object')
    found = {}
    for path in sorted(directory.rglob('*.md')) if directory.is_dir() else []:
        rel = path.relative_to(root).as_posix()
        if path.name.lower() == 'index.md' or any(part.startswith('.') for part in path.relative_to(directory).parts):
            continue
        if _path(root, rel).is_file():
            found.setdefault(mm.decode_filename(path.stem), []).append(rel)
    return found


def _schema_mode(root: Path) -> bool:
    # Same two persisted sources as schema_reconcile.project_mode, without table parsing.
    if os.environ.get('ONTO_SCHEMA_MODE') in ('schema', 'free', 'legacy'):
        return os.environ['ONTO_SCHEMA_MODE'] == 'schema'
    for rel in ('.onto-web.json', '.onto/run/flow-state.json'):
        path = _path(root, rel)
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding='utf-8'))
        if rel == '.onto-web.json':
            return data.get('schema_mode') == 'schema'
        return (data.get('context', {}).get('schema_mode') or {}).get('mode') == 'schema'
    return False


def _exclusion(root: Path, candidate: dict, entry: dict) -> bool:
    questions = (blueprint.load(root) or {}).get('questions') or []
    question = next((q for q in questions if q.get('id') == entry.get('decision_id')), {})
    answer, target = question.get('answer') or {}, question.get('target') or {}
    option = next((o for o in question.get('options') or [] if o.get('id') == answer.get('option_id')), {})
    matches_scope = (question.get('category') == '范围' and target.get('kind') == 'item'
                     and target.get('name') == candidate['name'])
    user_excluded = (answer.get('by') == 'user' and not answer.get('custom_text')
                     and option.get('label') == EXCLUDE_OPTION)
    current_decision = entry.get('decision_revision') == _decision_revision(question) and entry.get('reason')
    return bool(matches_scope and user_excluded and current_decision)


def _decision_revision(question: dict) -> str:
    # Applying a decision is bookkeeping; changing the selected answer or its scope invalidates it.
    fields = ('id', 'title', 'background', 'target', 'category', 'options', 'answer')
    return _digest({key: question.get(key) for key in fields})


def _entry(root: Path, candidate: dict, stored: dict, objects: dict) -> dict:
    if 'previous_mapping' in stored:
        if not isinstance(stored['previous_mapping'], dict):
            raise ValueError('待确认的旧映射格式不兼容')
        # Only an explicit update may clear this marker; syncing must not manufacture identity evidence.
        return {**stored, 'status': 'pending'}
    identity = stored.get('candidate')
    if identity is not None and identity != _identity(candidate):
        return {'status': 'pending', 'reason': '候选身份已变化，需显式重新映射', 'previous_mapping': stored}
    state = stored.get('status')
    exclusion = stored if state == 'excluded' else stored.get('previous_exclusion')
    if exclusion is not None:
        if not isinstance(exclusion, dict):
            raise ValueError('待核对的范围决定格式不兼容')
        if _exclusion(root, candidate, exclusion):
            return exclusion
        return {'status': 'pending', 'reason': '范围决定失效或未由用户确认', 'previous_exclusion': exclusion}
    paths = stored.get('objects') if state == 'resolved' else objects.get(candidate['name'], [])
    if not isinstance(paths, list) or not paths or any(not isinstance(path, str) for path in paths):
        return {'status': 'pending', 'reason': '尚未映射到对象'}
    if state != 'resolved' and len(paths) != 1:
        return {'status': 'pending', 'reason': '同名对象不唯一，需显式映射'}
    for rel in paths:
        if not rel.startswith('ontology/object/') or not rel.endswith('.md') or Path(rel).name.lower() == 'index.md':
            raise ValueError('映射目标必须是对象文档')
        if not _path(root, rel).is_file():
            return {'status': 'pending', 'reason': '映射的对象已删除或改名'}
        text = _path(root, rel).read_text(encoding='utf-8')
        view = mm.parse_member_view(text, object_key=mm.decode_filename(Path(rel).stem))
        if not view['valid'] or not view['attributes']:
            return {'status': 'pending', 'reason': '映射对象缺少有效属性定义，需完成对象核验'}
    return {'status': 'resolved', 'objects': sorted(set(paths))}


def _identity(candidate: dict) -> dict:
    return {key: candidate[key] for key in ('item_id', 'name', 'sources')}


def _previous_entry(ledger: dict | None, candidate: dict, revision: str, objects: dict) -> dict:
    if not ledger:
        return {}
    previous = ledger['items'].get(candidate['item_id'], {})
    if previous.get('candidate') is not None or ledger['source_revision'] == revision:
        return previous
    if previous.get('status') not in ('resolved', 'excluded') and 'previous_exclusion' not in previous:
        return previous
    same_name = objects.get(candidate['name'], [])
    if previous.get('status') == 'resolved' and len(same_name) == 1 and previous.get('objects') == same_name:
        # This is a new unique-name match, independent of the unverifiable old binding.
        return {}
    return {'status': 'pending', 'reason': '旧映射缺少可核验的候选身份，需显式重新映射',
            'previous_mapping': previous, 'previous_source_revision': ledger['source_revision']}


def status(root: Path) -> dict:
    """Derive full coverage; missing/stale evidence never marks candidates complete."""
    root = Path(root)
    try:
        objects = _objects(root)
        if _schema_mode(root):
            return {'applicable': False, 'complete': bool(objects), 'reason': 'schema_mode', 'items': []}
        ledger = _read(root)
        candidates, revision = _candidates(root)
        if not candidates:
            return {'applicable': False, 'complete': bool(objects), 'reason': 'no_candidates', 'items': []}
        review = research_review.review_status(root)
        accepted = research_review.accepted(root)
        stale = ledger is not None and ledger['source_revision'] != revision
        items = []
        for candidate in candidates:
            stored = (ledger or {}).get('items', {}).get(candidate['item_id'], {})
            entry = _entry(root, candidate, stored, objects) if accepted and not stale else {
                'status': 'pending', 'reason': '来源已变化，需重新核验并同步覆盖记录'}
            items.append({**candidate, **entry})
        complete = accepted and not stale and all(item['status'] != 'pending' for item in items)
        reason = 'source_pending' if not accepted else 'source_changed' if stale else 'checked'
        action = 'none' if complete else 'extract_missing' if reason == 'checked' else 'recover'
        hint = research_review.hint(review)
        if reason == 'checked' and any('previous_mapping' in item for item in items):
            reason, action = 'mapping_pending', 'repair_coverage'
            hint = '旧映射的候选身份待确认；请核对旧账本与当时报告后显式 resolve/exclude，保留已有对象，不重新提取'
        return {'applicable': True, 'complete': complete, 'source_revision': revision,
                'reason': reason, 'items': items, 'next_action': action,
                'source_status': review['status'], 'source_reason': review['reason'],
                'source_hint': hint}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return {'applicable': True, 'complete': False, 'reason': 'invalid_coverage', 'items': [],
                'next_action': 'repair_coverage'}


def save(root: Path, updates: dict | None = None, *, expected_revision: str | None = None) -> dict:
    """Synchronize accepted candidates, applying only explicit mapping changes."""
    root = Path(root)
    ledger = _read(root)
    candidates, revision = _candidates(root)
    if expected_revision is not None and expected_revision != revision:
        raise ValueError('来源版本已变化，请刷新后重试')
    if not research_review.accepted(root):
        raise ValueError('资料分析尚未通过验收，不能更新覆盖记录')
    if _schema_mode(root):
        raise ValueError('按数据表建模不使用业务候选覆盖记录')
    if not candidates and ledger is None:
        # A report without object candidates must not create a vacuously complete ledger.
        return status(root)
    updates = updates or {}
    if set(updates) - {item['item_id'] for item in candidates}:
        raise ValueError('覆盖记录包含不在已验收资料里的业务项 ID')
    objects = _objects(root)
    decisions = blueprint.load(root)
    object_paths = []
    for paths in objects.values():
        object_paths.extend(paths)
    object_revisions = research_review.file_revisions(root, object_paths)
    items = {}
    for candidate in candidates:
        key = candidate['item_id']
        # A stable ID alone cannot prove which candidate an old mapping referred to.
        previous = _previous_entry(ledger, candidate, revision, objects)
        declared = updates.get(key, previous)
        if not isinstance(declared, dict):
            raise ValueError('覆盖记录条目必须是映射')
        normalized = _entry(root, candidate, declared, objects)
        if key in updates and declared.get('status') in ('resolved', 'excluded') and normalized['status'] == 'pending':
            raise ValueError(normalized['reason'])
        items[key] = {'candidate': _identity(candidate), **normalized}
    data = {'format': FORMAT, 'source_revision': revision, 'items': items}
    if ledger and ledger['source_revision'] != revision:
        data['revalidation'] = {'previous_source_revision': ledger['source_revision'],
                                'checker_version': research_review.CHECKER_VERSION}
    elif ledger and 'revalidation' in ledger:
        data['revalidation'] = ledger['revalidation']
    if _read(root) != ledger or _candidates(root)[1] != revision or not research_review.accepted(root):
        raise ValueError('资料或覆盖记录在核验期间变化，请重试')
    if _objects(root) != objects or research_review.file_revisions(root, object_paths) != object_revisions:
        raise ValueError('对象在核验期间变化，请重试')
    if blueprint.load(root) != decisions:
        raise ValueError('范围决定在核验期间变化，请重试')
    if data == ledger:
        return status(root)
    path = _path(root, LEDGER)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        json.dump(data, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write('\n')
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return status(root)


def recover(root: Path, *, expected_revision: str | None = None) -> dict:
    """Recheck current sources, then rebuild evidence without writing any object or Git history.

    Old mappings are business input, never acceptance receipts. Invalid ledgers are not overwritten.
    The caller uses its existing import/changeset write boundary and commits the ledger with that change.
    """
    root = Path(root)
    if _schema_mode(root):
        return status(root)
    _read(root)
    candidates, revision = _candidates(root)
    if expected_revision is not None and expected_revision != revision:
        raise ValueError('来源版本已变化，请刷新后重试')
    if not candidates:
        return status(root)
    for rel in (research_review.REVIEW_FILE, research_review.INVENTORY_FILE, research_review.BASELINE_FILE):
        _path(root, rel.as_posix())
    review = research_review.review_status(root)
    if not research_review.accepted(root):
        # Unchanged failed/manual receipts remain actionable; repeated recovery is read-only until inputs change.
        current_failure = review['status'] in ('failed', 'unverifiable') and review['reason'] == 'ok'
        if not current_failure and review['reason'] != 'manual_pending':
            if not Path(__file__).with_name('research_checker.py').is_file():
                raise ValueError('当前项目未装配资料检查器，请更新 core 后恢复覆盖；不能借用其他版本的验收')
            import research_checker

            inputs = _recovery_inputs(root)
            research_checker.run_check(root)
            if _recovery_inputs(root) != inputs:
                # A check over changing input must not leave a usable acceptance receipt.
                research_review.write_review(root, research_review.PENDING, inputs, [], [])
                raise ValueError('来源在恢复核验期间变化，请刷新后重试')
    if not research_review.accepted(root):
        return status(root)
    return save(root)


def _recovery_inputs(root: Path) -> dict:
    paths = research_review.report_paths(root) + research_review.material_paths(root)
    paths += [blueprint.BLUEPRINT_REL, 'resource/materials.json', research_review.INVENTORY_FILE.as_posix()]
    return {rel: research_review.file_revision(root / rel) for rel in sorted(set(paths))}


def needs_recovery(result: dict) -> bool:
    return result.get('next_action') in ('recover', 'repair_coverage')


def guidance(result: dict) -> str:
    """Bounded user-facing distinction between missing evidence and confirmed missing objects."""
    if result.get('reason') == 'invalid_coverage':
        return '候选或覆盖记录格式不兼容，需核对原报告与账本；保留已有对象，不要删账本或重新提取来绕过核验。'
    if result.get('reason') == 'mapping_pending':
        return '对象覆盖证据待确认，不代表已经确认缺少对象。' + str(result.get('source_hint') or '')[:500]
    if needs_recovery(result):
        hint = str(result.get('source_hint') or '来源已核验，覆盖关系仍需按当前版本重新核对')[:500]
        return ('对象覆盖证据待核验/恢复，不代表已经确认缺少对象。' + hint + '。'
                '运行 python3 .claude/scripts/object_coverage.py recover 核验已有报告并恢复有效覆盖关系；'
                '保留已有对象，失败时先修正来源、人工决定或显式映射，不重复生成对象。')
    return ''


def recovery_flow(flow: dict, required: bool, *, suggestions: bool = False) -> dict:
    """Offer recovery through the existing guarded object command, without loosening completion."""
    if not required:
        return flow
    nodes = []
    for node in flow.get('nodes') or []:
        if node.get('id') == 'core.object':
            node = {**node, 'actions': [{'label': '核验资料并恢复覆盖', 'command': RECOVER_COMMAND}]}
            if suggestions:
                node['title'] = '核验资料并恢复覆盖'
        nodes.append(node)
    return {**flow, 'nodes': nodes}


def exclusion_entry(root: Path, decision_id: str, reason: str) -> dict:
    question = next((q for q in (blueprint.load(root) or {}).get('questions') or [] if q.get('id') == decision_id), {})
    return {'status': 'excluded', 'decision_id': decision_id,
            'decision_revision': _decision_revision(question), 'reason': reason}


def summary(result: dict, offset: int = 0) -> dict:
    """At most 50 entries, each bounded to about 4 KB; full values remain in source files."""
    entries = result['items']
    page = []
    for item in entries[offset:offset + 50]:
        row = {key: str(item.get(key, ''))[:200] for key in ('item_id', 'name', 'status', 'reason')}
        for key in ('objects', 'sources'):
            values = item.get(key) or []
            row[key] = [str(value)[:200] for value in values[:8]]
            row[key + '_omitted'] = max(0, len(values) - 8)
        page.append(row)
    pending = sum(i['status'] == 'pending' for i in entries)
    unverified = pending if needs_recovery(result) else 0
    return {**result, 'total': len(entries), 'pending': pending, 'unverified': unverified,
            'missing': pending - unverified,
            'items': page, 'next_offset': offset + 50 if offset + 50 < len(entries) else None, 'ledger': LEDGER}


def install_flow_checks(namespace: dict) -> None:
    """A narrow platform completion overlay, also installed into pinned core flows."""
    if namespace.get('_object_coverage_installed') or not all(
            callable(namespace.get(name)) for name in ('node_hits', 'legacy_stage', 'evaluate')):
        return
    original_hits, original_stage = namespace['node_hits'], namespace['legacy_stage']
    original_evaluate = namespace['evaluate']
    original_suggest = namespace.get('suggest')

    def evaluate(flow, root):
        probes = original_evaluate(flow, root)
        coverage = status(Path(root))
        probes['object_coverage_recovery'] = needs_recovery(coverage)
        declared = [name for name, spec in (flow.get('probes') or {}).items()
                    if isinstance(spec, dict) and spec.get('object_coverage')]
        if declared:
            complete = coverage['complete']
            probes.update({name: complete for name in declared})
        return probes

    def node_hits(flow, root, probes=None):
        hits = original_hits(flow, root, probes)
        if 'core.object' in hits:
            coverage = status(Path(root))
            if coverage['applicable']:
                hits['core.object'] = coverage['complete']
        return hits

    def legacy_stage(flow, root, probes=None):
        probes = dict(namespace['evaluate'](flow, root) if probes is None else probes)
        coverage = status(Path(root))
        if coverage['applicable'] and not coverage['complete']:
            # Keep the existence probe for other consumers; only stage advancement uses completeness.
            probes['object'] = False
        return original_stage(flow, root, probes)

    def suggest(flow, states, context=None, check=None):
        required = bool(((context or {}).get('probes') or {}).get('object_coverage_recovery'))
        return original_suggest(recovery_flow(flow, required, suggestions=True), states, context, check)

    namespace.update(evaluate=evaluate, node_hits=node_hits, legacy_stage=legacy_stage,
                     _object_coverage_installed=True)
    if callable(original_suggest):
        namespace['suggest'] = suggest


def _output(payload: dict) -> None:
    """Emit one JSON record without inheriting application logging configuration."""
    output = logging.Logger(__name__ + '.cli', logging.INFO)
    output.propagate = False
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter('%(message)s'))
    output.addHandler(handler)
    try:
        output.info('%s', json.dumps(payload, ensure_ascii=False))
    finally:
        output.removeHandler(handler)
        handler.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('status', 'sync', 'resolve', 'exclude', 'recover'))
    parser.add_argument('--item')
    parser.add_argument('--objects', nargs='+')
    parser.add_argument('--decision')
    parser.add_argument('--reason', default='')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--expected-revision')
    args = parser.parse_args()
    root = Path.cwd()
    try:
        if args.action == 'status':
            result = status(root)
        elif args.action == 'recover':
            result = recover(root, expected_revision=args.expected_revision)
        else:
            updates = {}
            if args.action == 'resolve':
                if not args.item or not args.objects:
                    raise ValueError('resolve 需要 --item 和 --objects')
                updates[args.item] = {'status': 'resolved', 'objects': args.objects}
            elif args.action == 'exclude':
                if not args.item or not args.decision or not args.reason.strip():
                    raise ValueError('exclude 需要 --item、--decision 和 --reason')
                updates[args.item] = exclusion_entry(root, args.decision, args.reason.strip())
            result = save(root, updates, expected_revision=args.expected_revision)
        offset = max(0, args.offset)
        output = summary(result, offset)
        _output(output)
        return 0 if result['complete'] or not result['applicable'] else 1
    except (OSError, ValueError) as exc:
        _output({'complete': False, 'reason': str(exc)[:200]})
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
