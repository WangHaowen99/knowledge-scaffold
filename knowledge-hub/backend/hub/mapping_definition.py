"""Physical-source independent definition-v2 canonical input."""
import json
import re
from pathlib import PurePosixPath

import yaml


def parse_document(raw, legacy=None):
    text = raw.decode('utf-8-sig').replace('\r\n', '\n')
    header = {}
    if text.startswith('---\n'):
        metadata, separator, text = text[4:].partition('\n---\n')
        try:
            header = yaml.safe_load(metadata)
        except yaml.YAMLError as exc:
            raise ValueError('invalid_metadata') from exc
        if not separator or not isinstance(header, dict):
            raise ValueError('invalid_metadata')
    parts = re.split(r'(?m)^#\s+([^\n]+)\n', text)
    sections = dict(zip(parts[1::2], parts[2::2]))
    source = re.sub(r'\{[^{}]*\}', '', sections.get('数据来源', ''))
    line = next((line.strip().lstrip('-*').strip() for line in source.splitlines()
                 if line.strip() and not line.strip().startswith(('|', '>'))), '')
    none = line.lower() in ('无', '-', '—', '–', 'n/a') or re.match(r'^无\s*[（(，,。：:；;]', line)
    intent = header.get('source_intent', 'none' if none else 'unspecified')
    body = sections.get('字段') or sections.get('对象属性清单', '')
    rows = [[cell.strip() for cell in line.strip().strip('|').split('|')]
            for line in body.splitlines() if line.strip().startswith('|')]
    fields, explicit = {}, []
    stored = header.get('stored', {})
    if not isinstance(stored, dict) or intent not in ('none', 'unspecified'):
        raise ValueError('invalid_metadata')
    for row in rows[2:]:
        values = dict(zip((name.replace(' ', '').lower() for name in rows[0]), row))
        key = next((values[name] for name in ('英文名称', '字段key', 'fieldkey', 'key') if name in values), '')
        if key.lower() in ('', '无', '-', '—', '–', 'n/a') or key.startswith('{'):
            continue
        if key in fields or not isinstance(stored.get(key, True), bool):
            raise ValueError('invalid_field')
        rule = values.get('属性规则', '')
        persisted = stored.get(key, True) and not any(marker in rule for marker in ('派生：', '派生:', '非库字段'))
        fields[key] = dict(type=values.get('类型') or '字符串', stored=persisted)
        if values.get('主键') in ('是', 'true', 'yes', 'Y'):
            explicit.append(key)
    primary = header.get('primary_key', explicit)
    if not isinstance(primary, list):
        raise ValueError('invalid_key')
    if primary and legacy and legacy != primary:
        raise ValueError('invalid_key')
    if explicit and explicit != primary:
        raise ValueError('invalid_key')
    if any(not isinstance(key, str) or not fields.get(key, {}).get('stored') for key in primary):
        raise ValueError('invalid_key')
    if len(primary) != len(set(primary)):
        raise ValueError('invalid_key')
    definition = dict(fields=fields, source_intent=intent, primary_key=primary)
    relations = relation_dependencies(text)
    if relations:
        definition['relations'] = relations
    return definition


def definition_parts(objects):
    business = {name: {key: value for key, value in obj.items() if key != 'relations'}
                for name, obj in objects.items()}
    relations = {name: obj['relations'] for name, obj in objects.items() if obj.get('relations')}
    return {'objects': business}, relations


def relation_dependencies(text):
    dependencies = []
    for section in re.finditer(r'(?ms)^#\s+(关系|关联对象)[ \t]*\n(.*?)(?=^#\s+|\Z)', text):
        headers = None
        for line in section.group(2).splitlines():
            line = line.strip()
            if not line:
                continue
            if not line.startswith('|'):
                dependencies.append([line])
                continue
            cells = [cell.strip() for cell in re.split(r'(?<!\\)\|', line.strip('|'))]
            if headers is None:
                headers = cells
                continue
            if all(re.fullmatch(r':?-+:?', cell) for cell in cells):
                continue
            row = dict(zip(headers, cells))
            relation = row.get('关系') or row.get('关系名')
            target = row.get('目标') or row.get('目标对象')
            dependencies.append([relation, target, row.get('源关联字段', ''), row.get('目标关联字段', '')]
                                if relation and target else [line])
    return sorted(dependencies)


def legacy_keys(files):
    payload = json.loads(files.get('mappings/object-data-mappings.json', b'{}'))
    if not isinstance(payload, dict):
        raise ValueError('invalid_legacy_mapping')
    entries = payload.get('objects', [payload] if 'object_key' in payload else {})
    if isinstance(entries, dict):
        pairs = entries.items()
    elif isinstance(entries, list) and all(isinstance(item, dict) for item in entries):
        pairs = ((item.get('object_key') or item.get('key'), item) for item in entries)
    else:
        raise ValueError('invalid_legacy_mapping')
    result = {}
    for name, item in pairs:
        invalid_name = not isinstance(name, str) or not name.strip()
        if invalid_name or not isinstance(item, dict) or name.strip() in result:
            raise ValueError('invalid_legacy_mapping')
        primary = item.get('primary_key')
        result[name.strip()] = [primary] if isinstance(primary, str) else primary
    return result


def definitions(files):
    legacy = legacy_keys(files)
    objects = {}
    for name, raw in files.items():
        path = PurePosixPath(name)
        if path.parent == PurePosixPath('objects') and path.suffix == '.md' and path.stem != 'index':
            objects[path.stem] = parse_document(raw, legacy.get(path.stem))
    if not 1 <= len(objects) <= 2000:
        raise ValueError('invalid_object_count')
    return {'objects': objects}
