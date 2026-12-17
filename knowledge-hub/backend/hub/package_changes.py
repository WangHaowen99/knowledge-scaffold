"""Durable, deterministic change metadata for immutable package releases."""
import difflib
import hashlib
import json
import posixpath
from pathlib import PurePosixPath
import re
import zipfile
import zlib

import yaml

from .package_contract import PackageError
from .package_validation import parse_yaml
from .storage import HubError, read_json, write_json

CHANGE_SCHEMA_VERSION = 1
DIFF_ALGORITHM_VERSION = 'file-summary-v2'
MAX_TEXT_BYTES = 1024**2
MAX_TEXT_LINES = 20_000
MAX_LINE_CHARS = 20_000
MAX_DIFF_BYTES = 1024**2
SUMMARY_TEXT_CHARS = 1000
MAX_SUMMARY_POINTS = 5
MAX_ASPECTS_PER_POINT = 3
TEXT_SUFFIXES = {'.md', '.json', '.yaml', '.yml', '.py', '.txt', '.csv'}
CATEGORY_ORDER = ('objects', 'operations', 'solver', 'rules', 'metrics', 'scripts', 'mappings',
                  'manifest', 'index', 'other')
CATEGORY_LABELS = {
    'objects': '对象', 'operations': '操作', 'solver': '求解器', 'rules': '规则', 'metrics': '指标',
    'scripts': '脚本', 'mappings': '对象数据映射', 'manifest': '包清单',
    'index': '包索引', 'other': '其他文件',
}
ACTION_LABELS = {'added': '新增', 'modified': '调整', 'deleted': '移除'}
MANIFEST_LABELS = {'version': '版本信息', 'description': '包描述', 'name': '包名称',
                   'language': '语言', 'status': '状态', 'scope': '适用范围'}
HEADING = re.compile(r'^(#{1,6})[ \t]+([^\r\n]+?)\s*$', re.M)


def release_dir(store, row):
    folder = 'releases' if row['kind'] == 'release' else 'snapshots'
    return store.root / 'packages' / row['ontology_id'] / folder / row['release_id']


def category_of(path):
    if path == 'manifest.yaml':
        return 'manifest'
    if path == 'index.md':
        return 'index'
    category = path.split('/', 1)[0]
    return category if category in CATEGORY_ORDER else 'other'


def display_name(path):
    if path == 'manifest.yaml':
        return '包清单'
    if path == 'mappings/object-data-mappings.json':
        return '对象数据映射'
    name = PurePosixPath(path).name
    stem = PurePosixPath(name).stem
    value = stem or name
    return value if len(value) <= 48 else value[:47] + '…'


def is_text_path(path):
    return PurePosixPath(path).suffix.lower() in TEXT_SUFFIXES


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode()


def _items_digest(items):
    return hashlib.sha256(_canonical(items)).hexdigest()


def _files(store, path, ontology_id):
    try:
        infos = store.inspect_zip(path)
    except HubError as exc:
        raise PackageError('archive_integrity', 'Archive content unavailable', 503, 'storage') from exc
    prefix = f'{ontology_id}/'
    result = {}
    try:
        with zipfile.ZipFile(path) as archive:
            for info in infos:
                if info.is_dir():
                    continue
                if not info.filename.startswith(prefix):
                    raise PackageError('archive_integrity', 'Archive root mismatch', 503, 'storage')
                relative = info.filename[len(prefix):]
                with archive.open(info) as stream:
                    value = hashlib.file_digest(stream, 'sha256').hexdigest()
                result[relative] = {
                    'size': info.file_size,
                    'digest': value,
                    'is_text': is_text_path(relative),
                }
    except (zipfile.BadZipFile, KeyError, OSError, RuntimeError) as exc:
        raise PackageError('archive_integrity', 'Archive content unavailable', 503, 'storage') from exc
    return result


def _manifest(path, ontology_id):
    try:
        with zipfile.ZipFile(path) as archive:
            value = parse_yaml(archive.read(posixpath.join(ontology_id, 'manifest.yaml')))
        if not isinstance(value, dict):
            raise ValueError('Invalid manifest')
        return value
    except (zipfile.BadZipFile, KeyError, OSError, ValueError, TypeError,
            yaml.YAMLError, RecursionError) as exc:
        raise PackageError('archive_integrity', 'Archive manifest unavailable', 503, 'storage') from exc


def _version_only_manifest(current_path, previous_path, ontology_id, changed_paths):
    if changed_paths != {'manifest.yaml'}:
        return False
    current = _manifest(current_path, ontology_id)
    previous = _manifest(previous_path, ontology_id)
    current_version = current.pop('version', None)
    previous_version = previous.pop('version', None)
    return current_version != previous_version and current == previous


def _summary(items):
    counts = {key: 0 for key in ('added', 'deleted', 'modified', 'unchanged')}
    categories = {}
    for item in items:
        status = item['status']
        counts[status] += 1
        bucket = categories.setdefault(item['category'],
                                       {key: 0 for key in ('added', 'deleted', 'modified', 'unchanged')})
        bucket[status] += 1
    affected = [category for category in CATEGORY_ORDER
                if any(row['category'] == category and row['status'] != 'unchanged' for row in items)]
    return {'files': counts, 'categories': categories, 'affected_categories': affected}


def _frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return {}, text
    for index in range(1, len(lines)):
        if lines[index].strip() != '---':
            continue
        try:
            value = parse_yaml('\n'.join(lines[1:index])) or {}
        except (ValueError, TypeError, yaml.YAMLError, RecursionError):
            value = {}
        return (value if isinstance(value, dict) else {}), '\n'.join(lines[index + 1:])
    return {}, text


def _sections(text):
    matches = list(HEADING.finditer(text))
    result = {}
    for index, match in enumerate(matches):
        title = match.group(2).strip()
        if title in result:
            # Duplicate section titles are ambiguous; do not claim a specific section changed.
            return {}
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        result[title] = text[match.end():end].strip()
    return result


def _structured_paths(before, after, path='', depth=0):
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict) and depth < 6:
        changes = []
        for key in sorted(set(before) | set(after), key=str):
            child = f'{path}.{key}' if path else str(key)
            if key not in before or key not in after:
                changes.append(child)
            else:
                changes.extend(_structured_paths(before[key], after[key], child, depth + 1))
        return changes
    return [path or '根节点']


def _structured_aspects(before, after, suffix):
    try:
        left = json.loads(before) if suffix == '.json' else parse_yaml(before)
        right = json.loads(after) if suffix == '.json' else parse_yaml(after)
    except (ValueError, TypeError, yaml.YAMLError, RecursionError):
        return []
    return _structured_paths(left, right)


def _markdown_aspects(before, after):
    before_meta, before_body = _frontmatter(before)
    after_meta, after_body = _frontmatter(after)
    aspects = []
    metadata_paths = _structured_paths(before_meta, after_meta)
    if metadata_paths:
        aspects.append('文档元数据（' + '、'.join(metadata_paths[:2]) + '）')
    before_sections = _sections(before_body)
    after_sections = _sections(after_body)
    before_titles = list(before_sections)
    after_titles = list(after_sections)
    if before_titles and after_titles and before_titles[0] != after_titles[0]:
        aspects.append('文档标题')
    for title in sorted(set(before_sections) | set(after_sections)):
        if before_sections.get(title) == after_sections.get(title):
            continue
        is_before_first = bool(before_titles and title == before_titles[0])
        is_after_first = bool(after_titles and title == after_titles[0])
        if (is_before_first or is_after_first) and '文档标题' in aspects:
            continue
        aspects.append(f'「{title}」章节')
    if not aspects and before_body != after_body:
        aspects.append('正文或文件格式')
    return aspects


def _content_aspects(item, current_path, previous_path, ontology_id):
    if item['status'] != 'modified':
        return []
    before = read_text_member(previous_path, ontology_id, item['path'])
    after = read_text_member(current_path, ontology_id, item['path'])
    if not before['available'] or not after['available']:
        return []
    suffix = PurePosixPath(item['path']).suffix.lower()
    if suffix == '.md':
        aspects = _markdown_aspects(before['content'], after['content'])
    elif suffix in ('.json', '.yaml', '.yml'):
        aspects = _structured_aspects(before['content'], after['content'], suffix)
    else:
        aspects = []
    if item['category'] == 'manifest':
        aspects = [MANIFEST_LABELS.get(path, path) for path in aspects]
    return list(dict.fromkeys(aspects))[:MAX_ASPECTS_PER_POINT]


def _point_text(item, aspects):
    category = item['category']
    label = CATEGORY_LABELS[category]
    name = display_name(item['path'])
    action = ACTION_LABELS[item['status']]
    if item['status'] in ('added', 'deleted'):
        return f'{action}{label} {name}'
    if category == 'manifest':
        base = '更新包清单'
    elif category == 'mappings':
        base = '更新对象数据映射'
    elif PurePosixPath(item['path']).name == 'index.md':
        base = '更新包索引' if category == 'index' else f'更新{label}索引'
    else:
        base = f'调整{label} {name}'
    if aspects:
        return base + '的' + '、'.join(aspects)
    return base


def _summary_points(items, current_path, previous_path, ontology_id):
    category_rank = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    status_rank = {'added': 0, 'modified': 1, 'deleted': 2, 'unchanged': 3}
    changed = [item for item in items if item['status'] != 'unchanged']
    changed.sort(key=lambda item: (category_rank.get(item['category'], len(CATEGORY_ORDER)),
                                   status_rank.get(item['status'], 99), item['path']))
    points = []
    for item in changed[:MAX_SUMMARY_POINTS]:
        aspects = _content_aspects(item, current_path, previous_path, ontology_id)
        points.append({'path': item['path'], 'category': item['category'], 'status': item['status'],
                       'aspects': aspects, 'text': _point_text(item, aspects)})
    return points


def _summary_text(items, first_release, version_only_manifest, points):
    summary = _summary(items)
    counts = summary['files']
    statistics = (f"共新增 {counts['added']} 个文件、修改 {counts['modified']} 个文件、"
                  f"删除 {counts['deleted']} 个文件")
    if version_only_manifest:
        return '仅更新知识包版本及清单信息，知识内容文件无变化。'
    changed = [row for row in items if row['status'] != 'unchanged']
    if not changed:
        return '与上一正式版本的知识包内容一致，无文件变化。'
    selected = points[:4]
    description = '；'.join(point['text'] for point in selected) or '文件内容发生变化'
    if len(selected) < len(points) or len(points) < len(changed):
        description += '；更多变化见文件变化列表'
    if first_release:
        text = f"首次发布知识包：{description}；共包含 {counts['added']} 个文件。"
    else:
        text = f"{description}；{statistics}。"
    if len(text) <= SUMMARY_TEXT_CHARS:
        return text
    brief = points[0]['text'] if points else '文件内容发生变化'
    return f"{brief}；其余修改点见文件变化列表；{statistics}。"


SUMMARY_SOURCES = ('rule', 'manual', 'ai')
SUMMARY_STATUSES = ('ready', 'pending', 'failed')
DEFAULT_SUMMARY_SOURCE = 'rule'
DEFAULT_SUMMARY_STATUS = 'ready'


def _initial_summary_state(row, rule_summary_text):
    mode = row.get('summary_mode')
    manual_text = (row.get('summary_text') or '').strip() if isinstance(row.get('summary_text'), str) else ''
    if mode == 'manual' and manual_text:
        return manual_text[:SUMMARY_TEXT_CHARS], 'manual', 'ready'
    if mode == 'ai':
        return '', 'ai', 'pending'
    return rule_summary_text, 'rule', 'ready'


def build_change(store, row, previous_row=None):
    """Build a logical record without writing it, also used during lock-free backfill reads."""
    current_path = release_dir(store, row) / 'package.zip'
    current = _files(store, current_path, row['ontology_id'])
    previous = {}
    previous_path = None
    if previous_row is not None:
        previous_path = release_dir(store, previous_row) / 'package.zip'
        previous = _files(store, previous_path, previous_row['ontology_id'])
    items = []
    for path in sorted(set(current) | set(previous)):
        before = previous.get(path)
        after = current.get(path)
        if before is None:
            status = 'added'
        elif after is None:
            status = 'deleted'
        elif before['digest'] != after['digest']:
            status = 'modified'
        else:
            status = 'unchanged'
        sample = after or before
        items.append({
            'path': path,
            'category': category_of(path),
            'status': status,
            'before': ({'size': before['size'], 'digest': before['digest']} if before else None),
            'after': ({'size': after['size'], 'digest': after['digest']} if after else None),
            'is_text': sample['is_text'],
        })
    version_only = bool(previous_row and _version_only_manifest(
        current_path, previous_path, row['ontology_id'],
        {row['path'] for row in items if row['status'] != 'unchanged'}))
    summary = _summary(items)
    points = _summary_points(items, current_path, previous_path, row['ontology_id'])
    rule_summary_text = _summary_text(items, previous_row is None, version_only, points)
    summary_text, summary_source, summary_status = _initial_summary_state(row, rule_summary_text)
    iteration_commits = row.get('iteration_commits') if isinstance(row.get('iteration_commits'), list) else []
    files = {
        'schema_version': CHANGE_SCHEMA_VERSION,
        'release_id': row['release_id'],
        'previous_release_id': previous_row['release_id'] if previous_row else None,
        'items': items,
    }
    change = {
        'schema_version': CHANGE_SCHEMA_VERSION,
        'diff_algorithm_version': DIFF_ALGORITHM_VERSION,
        'ontology_id': row['ontology_id'],
        'release_id': row['release_id'],
        'version': row['version'],
        'previous_release_id': previous_row['release_id'] if previous_row else None,
        'previous_version': previous_row['version'] if previous_row else None,
        'package_digest': row['package_digest'],
        'previous_package_digest': previous_row['package_digest'] if previous_row else None,
        'summary_text': summary_text,
        'summary_source': summary_source,
        'summary_status': summary_status,
        'summary': summary,
        'summary_points': points,
        'iteration_commits': iteration_commits,
        'files_digest': _items_digest(items),
    }
    return change, files


def _validate_change_file_side(side):
    if side is None:
        return
    if not isinstance(side, dict):
        raise ValueError('Invalid change file version')
    size = side.get('size')
    file_digest = side.get('digest')
    if not isinstance(size, int) or size < 0:
        raise ValueError('Invalid change file version')
    if not isinstance(file_digest, str) or len(file_digest) != 64:
        raise ValueError('Invalid change file version')


def _validate_change_file_item(item):
    if not isinstance(item, dict) or not isinstance(item.get('path'), str):
        raise ValueError('Invalid change file entry')
    status = item.get('status')
    if status not in ('added', 'deleted', 'modified', 'unchanged'):
        raise ValueError('Invalid change file entry')
    if item.get('category') not in CATEGORY_ORDER or not isinstance(item.get('is_text'), bool):
        raise ValueError('Invalid change file entry')
    for side_name in ('before', 'after'):
        _validate_change_file_side(item.get(side_name))
    has_before = item.get('before') is not None
    has_after = item.get('after') is not None
    expected_sides = {
        'added': (False, True),
        'deleted': (True, False),
        'modified': (True, True),
        'unchanged': (True, True),
    }
    if (has_before, has_after) != expected_sides.get(status):
        raise ValueError('Change file status mismatch')


def _validate_summary_point(point):
    if not isinstance(point, dict) or not isinstance(point.get('path'), str):
        raise ValueError('Invalid summary point')
    if point.get('status') not in ACTION_LABELS or point.get('category') not in CATEGORY_ORDER:
        raise ValueError('Invalid summary point')
    if not isinstance(point.get('text'), str) or not isinstance(point.get('aspects'), list):
        raise ValueError('Invalid summary point')
    if any(not isinstance(aspect, str) for aspect in point['aspects']):
        raise ValueError('Invalid summary point')


def read_change(store, row):
    """Return validated sidecars, or None when an old/migrated release needs backfill."""
    target = release_dir(store, row)
    change = read_json(target / 'change.json')
    files = read_json(target / 'files.json')
    if change is None or files is None:
        return None
    if not isinstance(change, dict) or not isinstance(files, dict):
        raise ValueError('Invalid change record')
    if change.get('schema_version') != CHANGE_SCHEMA_VERSION:
        return None
    if change.get('diff_algorithm_version') != DIFF_ALGORITHM_VERSION:
        return None
    if files.get('schema_version') != CHANGE_SCHEMA_VERSION:
        return None
    expected = {
        'ontology_id': row['ontology_id'], 'release_id': row['release_id'],
        'version': row['version'], 'package_digest': row['package_digest'],
    }
    if any(change.get(key) != value for key, value in expected.items()):
        raise ValueError('Change record identity mismatch')
    if 'previous_release_id' in row and change.get('previous_release_id') != row['previous_release_id']:
        raise ValueError('Change predecessor mismatch')
    if files.get('release_id') != row['release_id']:
        raise ValueError('Change file index mismatch')
    if files.get('previous_release_id') != change.get('previous_release_id'):
        raise ValueError('Change file predecessor mismatch')
    items = files.get('items')
    if not isinstance(items, list) or len(items) > 10000:
        raise ValueError('Invalid change file index')
    for item in items:
        _validate_change_file_item(item)
    if change.get('files_digest') != _items_digest(items):
        raise ValueError('Change file digest mismatch')
    if not isinstance(change.get('summary'), dict) or not isinstance(change.get('summary_text'), str):
        raise ValueError('Invalid change summary')
    summary_source = change.get('summary_source', DEFAULT_SUMMARY_SOURCE)
    summary_status = change.get('summary_status', DEFAULT_SUMMARY_STATUS)
    if summary_source not in SUMMARY_SOURCES or summary_status not in SUMMARY_STATUSES:
        raise ValueError('Invalid change summary state')
    iteration_commits = change.get('iteration_commits', [])
    if not isinstance(iteration_commits, list) or len(iteration_commits) > 200:
        raise ValueError('Invalid iteration commits')
    for entry in iteration_commits:
        if (not isinstance(entry, dict) or not isinstance(entry.get('commit'), str)
                or not isinstance(entry.get('message'), str)):
            raise ValueError('Invalid iteration commit entry')
    change = {**change, 'summary_source': summary_source, 'summary_status': summary_status,
              'iteration_commits': iteration_commits}
    points = change.get('summary_points')
    if not isinstance(points, list) or len(points) > MAX_SUMMARY_POINTS:
        raise ValueError('Invalid summary points')
    for point in points:
        _validate_summary_point(point)
    return change, files


def ensure_change(store, row, previous_row=None):
    """Idempotently persist sidecars. The caller holds the store write lock."""
    try:
        existing = read_change(store, row)
    except (ValueError, TypeError, KeyError):
        existing = None
    if existing is not None:
        previous_id = previous_row['release_id'] if previous_row else None
        previous_digest = previous_row['package_digest'] if previous_row else None
        change, _ = existing
        if (change.get('previous_release_id') != previous_id
                or change.get('previous_package_digest') != previous_digest):
            existing = None
    if existing is not None:
        return False
    change, files = build_change(store, row, previous_row)
    target = release_dir(store, row)
    # The small summary is the readiness marker and references the exact file index.
    write_json(target / 'files.json', files)
    write_json(target / 'change.json', change)
    return True


def update_change_summary(store, row, previous_row, *, summary_status, summary_source=None,
                          summary_text=None, only_if_pending=True):
    """Update persisted summary fields under the store write lock.

    When ``only_if_pending`` is true, manual edits or already-completed summaries are preserved.
    """
    ensure_change(store, row, previous_row)
    existing = read_change(store, row)
    if existing is None:
        raise PackageError('archive_integrity', 'Change metadata unavailable', 503, 'storage')
    change, _ = existing
    current_status = change.get('summary_status', DEFAULT_SUMMARY_STATUS)
    current_source = change.get('summary_source', DEFAULT_SUMMARY_SOURCE)
    if only_if_pending and current_status != 'pending':
        return change, False
    if only_if_pending and current_source == 'manual':
        return change, False
    updated = dict(change, summary_status=summary_status)
    if summary_source is not None:
        updated['summary_source'] = summary_source
    if summary_status == 'ready':
        updated['summary_text'] = (summary_text or '').strip()[:SUMMARY_TEXT_CHARS]
    elif summary_status == 'pending':
        updated['summary_text'] = ''
    elif summary_text is not None:
        updated['summary_text'] = summary_text.strip()[:SUMMARY_TEXT_CHARS]
    if updated == change:
        return change, False
    target = release_dir(store, row)
    write_json(target / 'change.json', updated)
    return updated, True


def previous_release(row, committed_rows):
    """Resolve the fixed predecessor for new rows or derive it for legacy rows."""
    if row['kind'] != 'release':
        return None
    rows = [candidate for candidate in committed_rows
            if candidate.get('kind') == 'release' and not candidate.get('existing')]
    by_id = {candidate['release_id']: candidate for candidate in rows}
    if 'previous_release_id' in row:
        previous_id = row['previous_release_id']
        if previous_id is None:
            return None
        if previous_id not in by_id:
            raise ValueError('Change predecessor is unavailable')
        return by_id[previous_id]
    rank = (row['committed_at'], row['release_id'])
    earlier = []
    for candidate in rows:
        if candidate['release_id'] == row['release_id']:
            continue
        if (candidate['committed_at'], candidate['release_id']) < rank:
            earlier.append(candidate)
    if not earlier:
        return None
    return max(earlier, key=lambda candidate: (candidate['committed_at'], candidate['release_id']))


def validate_member_path(path):
    if not path or len(path.encode()) > 1024 or path.startswith('/'):
        raise PackageError('invalid_request', 'Invalid package file path', 422)
    if '\\' in path or ':' in path or '\0' in path:
        raise PackageError('invalid_request', 'Invalid package file path', 422)
    if any(part in ('', '.', '..') for part in path.split('/')):
        raise PackageError('invalid_request', 'Invalid package file path', 422)
    return path


def open_member(package_path, ontology_id, path):
    validate_member_path(path)
    try:
        archive = zipfile.ZipFile(package_path)
        try:
            info = archive.getinfo(posixpath.join(ontology_id, path))
            if info.is_dir():
                raise KeyError(path)
            return archive, archive.open(info), info
        except Exception:
            archive.close()
            raise
    except KeyError as exc:
        raise PackageError('not_found', 'Package file not found', 404) from exc
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        raise PackageError('archive_integrity', 'Archive content unavailable', 503, 'storage') from exc


def read_text_member(package_path, ontology_id, path):
    """Return bounded text for diff only; raw full-content reads use open_member."""
    archive, stream, info = open_member(package_path, ontology_id, path)
    try:
        if not is_text_path(path):
            return {'available': False, 'reason': 'binary_file', 'content': None}
        if info.file_size > MAX_TEXT_BYTES:
            return {'available': False, 'reason': 'text_too_large', 'content': None}
        raw = stream.read(MAX_TEXT_BYTES + 1)
        if len(raw) > MAX_TEXT_BYTES:
            return {'available': False, 'reason': 'text_too_large', 'content': None}
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            return {'available': False, 'reason': 'invalid_utf8', 'content': None}
        lines = text.splitlines()
        if len(lines) > MAX_TEXT_LINES or any(len(line) > MAX_LINE_CHARS for line in lines):
            return {'available': False, 'reason': 'text_too_complex', 'content': None}
        return {'available': True, 'reason': None, 'content': text}
    except (zipfile.BadZipFile, RuntimeError, OSError, zlib.error) as exc:
        raise PackageError('archive_integrity', 'Archive content unavailable', 503, 'storage') from exc
    finally:
        stream.close()
        archive.close()


def text_diff(before, after, from_name, to_name):
    if not before['available'] or not after['available']:
        return {'content': None, 'truncated': False}
    value = ''.join(difflib.unified_diff(
        before['content'].splitlines(keepends=True), after['content'].splitlines(keepends=True),
        fromfile=from_name, tofile=to_name))
    raw = value.encode()
    if len(raw) <= MAX_DIFF_BYTES:
        return {'content': value, 'truncated': False}
    shortened = raw[:MAX_DIFF_BYTES].decode('utf-8', errors='ignore')
    return {'content': shortened, 'truncated': True}
