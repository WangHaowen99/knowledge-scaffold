"""Independent mapping drafts; never mutate an installed package."""
from pathlib import PurePosixPath
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Lock
import json
import re
import time
import uuid

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt
import yaml

from . import mapping_rules, workspace_sources
from .core import Failure, digest
from .data_sources import IDENTIFIER, identifier
from .dataset_settings import dataset
from .mapping_extension import effective_digest
from .mapping_types import incompatible
from .packages import unpack
from .source_config import check_graph_access, graph_read_filter


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    op: str = Field(pattern='^(set_column|set_resource|exclude_object|exclude_field|reset_field)$')
    object: str
    field: str
    table: str = ''
    column: str = ''
    reason: str = Field(default='', max_length=300)


class Patch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: StrictInt
    edits: list[Edit] = Field(default_factory=list, max_length=1000)
    binding_extension: dict | None = None


class FamilyPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=48)
    description: str = Field(max_length=100)
    revision: StrictInt


class Publish(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: StrictInt
    request_id: str = Field(pattern='^[A-Za-z0-9_-]{1,100}$')
    note: str = Field(default='', max_length=500)
    check_id: str
    effective_digest: str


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

def valid_primary(primary, fields, explicit, legacy):
    if not isinstance(primary, list) or (explicit and explicit != primary):
        return False
    if primary and legacy and legacy != primary:
        return False
    if any(not isinstance(key, str) or not fields.get(key, {}).get('stored') for key in primary):
        return False
    return len(set(primary)) == len(primary)


def definitions(raw, display=None):
    files, _ = unpack(raw)
    try:
        legacy = legacy_keys(files)
    except ValueError as exc:
        raise Failure('definition_invalid', '旧映射格式无效，请补发带显式主键的定义包', 422) from exc
    objects = {}
    for name, content in files.items():
        path = PurePosixPath(name)
        if path.parent != PurePosixPath('objects') or path.suffix != '.md' or path.stem == 'index':
            continue
        text = content.decode('utf-8-sig').replace('\r\n', '\n')
        header = {}
        if text.startswith('---\n'):
            metadata, separator, text = text[4:].partition('\n---\n')
            try:
                header = yaml.safe_load(metadata)
            except yaml.YAMLError as exc:
                raise Failure('definition_invalid', '对象声明格式无效', 422) from exc
            if not separator or not isinstance(header, dict):
                raise Failure('definition_invalid', '对象声明格式无效', 422)
        parsed = mapping_rules.parse_object_doc(text)
        if display is not None:
            display[path.stem] = {field['key']: field['cn'] for field in parsed['fields'] if field.get('cn')}
        fields = {}
        stored = header.get('stored', {})
        if not isinstance(stored, dict):
            raise Failure('definition_invalid', '存储字段标记格式无效', 422)
        for field in parsed['fields']:
            key = field['key']
            if key in fields or not isinstance(stored.get(key, True), bool):
                raise Failure('definition_invalid', '字段重复或标记无效', 422)
            fields[key] = dict(type=field['type'], stored=stored.get(key, True) and not mapping_rules._is_non_stored(field))
        explicit = [field['key'] for field in parsed['fields'] if field['primary']]
        primary = header.get('primary_key', explicit)
        intent = header.get('source_intent', 'none' if parsed['declared_none'] else 'unspecified')
        if intent not in ('none', 'unspecified') or not valid_primary(primary, fields, explicit, legacy.get(path.stem)):
            raise Failure('key_conflict', f'{path.stem} 的主键或来源声明不一致', 422)
        objects[path.stem] = dict(fields=fields, primary_key=primary, source_intent=intent)
        relations = relation_dependencies(text)
        if relations:
            objects[path.stem]['relations'] = relations
    if not 1 <= len(objects) <= 2000:
        raise Failure('definition_limit', '对象数量必须在 1–2,000 之间', 422)
    return objects


def definition_hashes(objects):
    business, relations = definition_parts(objects)
    return dict(object_digest='sha256:' + digest(business),
                relation_digest='sha256:' + digest(relations) if relations else None)


def protected_fields(raw):
    files, _ = unpack(raw)
    docs = {PurePosixPath(path).stem: content.decode('utf-8-sig') for path, content in files.items()
            if PurePosixPath(path).parent == PurePosixPath('objects') and path.endswith('.md') and path != 'objects/index.md'}
    relations, problems = mapping_rules.package_relations(docs, strict_fields=True)
    if problems:
        raise Failure('definition_invalid', '知识包关系无效，请修复后重新发布', 422)
    protected = {}
    for name, edges in relations.items():
        for edge in edges:
            for endpoint, prop in ((name, 'sourceJoinProperty'), (edge['target'], 'targetJoinProperty')):
                fields = protected.setdefault(endpoint, set())
                if edge.get(prop):
                    fields.add(edge[prop])
    return {name: sorted(fields) for name, fields in protected.items()}


def unresolved_edit(edit, obj, tables, protected):
    if not obj or obj['source_intent'] == 'none':
        return True
    operation = edit['op']
    if operation == 'exclude_object':
        return edit['object'] in protected
    if operation == 'set_resource':
        return edit['table'] not in tables
    if operation not in ('set_column', 'exclude_field'):
        return False
    field = edit['field']
    if not obj['fields'].get(field, {}).get('stored'):
        return True
    if operation == 'exclude_field':
        return field in obj['primary_key'] or field in protected.get(edit['object'], [])
    return edit.get('table') not in tables or not IDENTIFIER.fullmatch(edit.get('column', ''))


def generate(objects, tables, edits, protected=None, previous=None):
    protected = protected or {}
    if len(objects) > 2000 or len(tables) > 500 or any(len(columns) > 256 for columns in tables.values()):
        raise Failure('schema_limit', '超过 2,000 个对象、500 个资源或每个资源 256 个字段的限制', 413)
    mapped, issues = {}, []
    for edit in edits:
        obj = objects.get(edit['object'])
        if unresolved_edit(edit, obj, tables, protected):
            issues.append(dict(object=edit['object'], fields=[edit['field']], code='unresolved_edit'))
    for name, obj in objects.items():
        if obj['source_intent'] == 'none':
            continue
        overrides = {edit['field']: edit for edit in edits if edit['object'] == name}
        if overrides.get('', {}).get('op') == 'exclude_object':
            continue
        keys = obj['primary_key']
        fields = {key: value for key, value in obj['fields'].items() if value['stored']}
        if not fields:
            continue
        if not keys:
            issues.append(dict(object=name, code='primary_key_required'))
            continue
        fixed = {item['table'] for item in overrides.values() if item['op'] in ('set_column', 'set_resource')}
        if not fixed and any(item['op'] == 'exclude_field' for item in overrides.values()):
            prior = (previous or {}).get(name, {}).get('resource')
            if prior in tables:
                fixed = {prior}
        if len(fixed) > 1:
            issues.append(dict(object=name, code='resource_conflict'))
            continue
        candidates = []
        for table, columns in tables.items():
            if fixed and fixed != {table}:
                continue
            matches = {}
            for key in fields:
                edit = overrides.get(key)
                if edit:
                    if edit['op'] == 'set_column' and IDENTIFIER.fullmatch(edit.get('column', '')):
                        matches[key] = edit['column']
                    continue
                possible = [column for column in columns if column.casefold() == key.casefold()]
                if len(possible) == 1:
                    matches[key] = possible[0]
            if set(keys) <= matches.keys() and (fixed or len(matches) >= 2):
                candidates.append((len(matches), table, matches))
        candidates.sort(key=lambda item: item[0], reverse=True)
        if not candidates or (len(candidates) > 1 and candidates[0][0] == candidates[1][0]):
            issues.append(dict(object=name, code='ambiguous_resource' if candidates else 'unmatched_resource'))
            continue
        _, table, matches = candidates[0]
        if not fixed and sum(candidate.casefold() == table.casefold() for candidate in tables) > 1:
            issues.append(dict(object=name, code='ambiguous_resource'))
            continue
        if len(set(matches.values())) != len(matches):
            issues.append(dict(object=name, code='duplicate_column'))
            continue
        missing = [key for key in fields if key not in matches and overrides.get(key, {}).get('op') != 'exclude_field']
        if missing:
            issues.append(dict(object=name, code='unmatched_fields', fields=missing))
        mapped[name] = dict(provider_alias='data', resource=table, primary_key=keys,
            fields={key: dict(source=column, type=fields[key]['type'], required=key in keys, readable=True)
                    for key, column in matches.items()},
            sources=[dict(role='primary', resource=table, fields={key: dict(source_column=column)
                                                               for key, column in matches.items()})],
            policy=dict(read_only=True, max_rows=1000, require_user_filter=[]))
    return dict(schema_version='0.1', default_provider_alias='data', objects=mapped), issues


def prepare_input(raw, tables, graph):
    mapping, issues = generate(definitions(raw), tables, [])
    if issues or not mapping['objects']:
        raise Failure('mapping_required', '请先确认主键、资源及未匹配字段，再选择已试查的独立映射', 422,
                      'mapping', details={'issues': issues[:100]})
    return input_projection(raw, mapping, graph)


def input_projection(raw, mapping, graph):
    objects = {}
    for name, obj in mapping['objects'].items():
        objects[name] = dict(table=obj['resource'], matched_columns=[field['source'] for field in obj['fields'].values()],
                             missing_columns=[])
    if graph:
        graph_projection(mapping)
    relations, skipped = {}, []
    if graph:
        files, _ = unpack(raw)
        docs = {PurePosixPath(path).stem: content.decode('utf-8-sig') for path, content in files.items()
                if PurePosixPath(path).parent == PurePosixPath('objects') and path.endswith('.md') and path != 'objects/index.md'}
        relations, skipped = mapping_rules.graph_relations(docs, set(objects))
    return mapping, dict(objects=objects, warnings=[], relations=relations, skipped=skipped)


def graph_projection(mapping):
    for name, obj in mapping['objects'].items():
        obj['resource'] = name
        for key, field in obj['fields'].items():
            field.update(source_column=field['source'], source=key)


def valid_import_binding(name, obj, sources, tables):
    if obj['resource'] != name or len(sources) != 1 or sources[0].get('role') != 'primary':
        return False
    source = sources[0]
    if source['resource'] not in tables or set(source['fields']) != set(obj['fields']):
        return False
    for key, field in obj['fields'].items():
        column = field.get('source_column')
        if field['source'] != key or column != source['fields'][key]['source_column']:
            return False
        if column not in tables[source['resource']]['columns']:
            return False
    return True


def import_relations(raw, mapping, tables):
    files, _ = unpack(raw)
    docs = {PurePosixPath(path).stem: content.decode('utf-8-sig') for path, content in files.items()
            if PurePosixPath(path).parent == PurePosixPath('objects') and path.endswith('.md') and path != 'objects/index.md'}
    objects = mapping['objects']
    for name, obj in objects.items():
        sources = obj.get('sources', [])
        if not valid_import_binding(name, obj, sources, tables):
            raise Failure('graph_mapping_invalid', '图导入需要单一输入表、完整字段绑定及业务对象标签', 422)
    relations, skipped = mapping_rules.graph_relations(docs, set(objects))
    for name, edges in relations.items():
        for edge in edges:
            for endpoint, prop in ((name, 'sourceJoinProperty'), (edge['target'], 'targetJoinProperty')):
                obj = objects[endpoint]
                join = edge.get(prop)
                invalid = join not in obj['fields'] if join else len(obj['primary_key']) != 1
                if invalid:
                    raise Failure('graph_join_required', '请明确关系两端的关联字段，不能推断复合主键', 422)
    return dict(relations=relations, skipped=skipped)


def graph_import_trial(connection, tables, mapping, relations):
    from neo4j import GraphDatabase, READ_ACCESS
    from neo4j.exceptions import DriverError, Neo4jError
    from .graph_import import GraphImports, graph_scope
    objects = GraphImports.converted_rows(tables, mapping, relations, graph_scope(connection))
    for label, rows in objects.items():
        if not rows:
            raise Failure('empty_data', f'对象「{label}」没有可导入的数据，请检查上传文件', 422)
    try:
        with GraphDatabase.driver(connection['uri'], auth=(connection.get('username', ''), connection.get('password', '')),
                                  connection_timeout=10, connection_acquisition_timeout=15) as driver:
            with driver.session(database=connection.get('database', 'neo4j'), default_access_mode=READ_ACCESS) as session:
                with session.begin_transaction(timeout=10) as transaction:
                    result = transaction.run('RETURN 1 AS ok').single()
                    if not result or result.get('ok') != 1:
                        raise Failure('graph_check_unavailable', '目标图库未返回有效的连接检查结果', 422)
    except (DriverError, Neo4jError, OSError, ValueError) as exc:
        raise Failure('graph_check_unavailable', '无法连接目标图库，请检查连接配置和访问权限', 422) from exc


def apply_edits(draft, changes):
    edits = {(item['object'], item['field']): item for item in draft['effective_edits']}
    protected = draft.get('protected_fields', {})
    for change in changes:
        key = change.object, change.field
        obj = draft['definitions'].get(change.object)
        if change.op == 'reset_field' and key in edits:
            edits.pop(key)
            continue
        if change.op in ('set_resource', 'exclude_object'):
            unavailable = not obj or obj['source_intent'] == 'none'
            if unavailable or change.field or change.column:
                raise Failure('invalid_object', '请选择可映射对象', 422)
            if change.op == 'set_resource' and change.table not in draft['tables']:
                raise Failure('table_missing', '目标资源不存在', 422)
            if change.op == 'exclude_object':
                if change.table or not change.reason.strip() or change.object in protected:
                    raise Failure('invalid_exclusion', '排除必须说明原因，且不能移除关系端点', 422)
                if any(name == change.object and field for name, field in edits):
                    raise Failure('edit_conflict', '请先还原该对象的字段编辑', 422)
            edits[key] = change.model_dump(exclude_defaults=True)
            continue
        if edits.get((change.object, ''), {}).get('op') == 'exclude_object':
            raise Failure('edit_conflict', '请先还原已排除对象', 422)
        if not obj or obj['source_intent'] == 'none' or not obj['fields'].get(change.field, {}).get('stored'):
            raise Failure('invalid_field', '业务字段不存在或不参与存储', 422)
        if change.op == 'reset_field':
            edits.pop(key, None)
            continue
        if change.op == 'exclude_field' and change.field in obj['primary_key']:
            raise Failure('primary_key_required', '主键字段不能排除', 422)
        if change.op == 'exclude_field' and change.field in protected.get(change.object, []):
            raise Failure('relation_required', '关系使用的字段不能排除', 422)
        if change.op == 'exclude_field' and not change.reason.strip():
            raise Failure('reason_required', '请填写排除理由', 422)
        if change.op != 'set_column' and (change.table or change.column):
            raise Failure('invalid_field', '只有列映射可以指定目标表列', 422)
        if change.op == 'set_column':
            if change.table not in draft['tables']:
                raise Failure('table_missing', '目标资源不存在', 422)
            identifier(change.column)
        edits[key] = change.model_dump(exclude_defaults=True)
    draft['effective_edits'] = [edits[key] for key in sorted(edits)]
    previous = draft.get('mapping', draft.get('generated', {})).get('objects', {})
    draft['mapping'], draft['issues'] = generate(draft['definitions'], draft['tables'], draft['effective_edits'], protected, previous)
    for name, obj in draft['mapping']['objects'].items():
        types = draft.get('column_types', {}).get(obj['resource'], {})
        conflicts = [key for key, field in obj['fields'].items() if incompatible(field['type'], types.get(field['source']))]
        if conflicts:
            draft['issues'].append(dict(object=name, fields=conflicts, code='type_mismatch'))
    if draft.get('graph_import'):
        graph_projection(draft['mapping'])
    draft['content_digest'] = 'sha256:' + digest(draft['mapping'])
    try:
        draft['effective_digest'] = effective_digest(draft.get('mode'), draft['content_digest'],
            draft.get('binding_extension'), draft['mapping'])
    except (TypeError, ValueError) as exc:
        raise Failure('invalid_operation', '请检查 API 操作、参数对应的业务字段和结果路径', 422) from exc
    previous_trial = draft.get('checks', {}).get('trial', {})
    untested = previous_trial.get('state', 'pending') == 'pending' and not previous_trial.get('check_id')
    draft['checks'] = {'trial': {'state': 'pending' if untested else 'stale'}}
    return draft


def check_source_fields(draft):
    problems = []
    for name, obj in draft['mapping']['objects'].items():
        table = obj['sources'][0]['resource'] if draft.get('graph_import') else obj['resource']
        columns = draft['tables'].get(table)
        types = draft.get('column_types', {}).get(table, {})
        for key, field in obj['fields'].items():
            column = field.get('source_column', field['source'])
            if columns is None:
                kind = 'table_missing'
            elif column not in columns:
                kind = 'column_missing'
            elif incompatible(field['type'], types.get(column)):
                kind = 'type_mismatch'
            else:
                continue
            problems.append(dict(object=name, field=key, table=table, column=column, kind=kind))
            if len(problems) == 20:
                break
        if len(problems) == 20:
            break
    if problems:
        raise Failure('schema_mismatch', '请核对数据源字段', 422, details=problems)


def recover_trials(store, sources, startup=False):
    with store.lock:
        keys = [row['key'] for row in store.db.execute("SELECT key FROM settings WHERE key LIKE 'mapping-trial:%'")]
        if startup:
            for row in store.db.execute("SELECT id,owner FROM records WHERE kind='mapping-drafts'").fetchall():
                draft = store.get(row['owner'], row['id'])
                trial = draft['checks']['trial']
                if trial.get('check_id') and trial['state'] in ('pending', 'checking'):
                    trial.update(state='failed', code='interrupted')
                    store.save(row['owner'], row['id'], draft, draft['revision'])
    for key in keys:
        pending = store.setting(key)
        if not pending or (not startup and pending['state'] != 'cleanup_pending'):
            continue
        check_id = key.split(':', 1)[1]
        try:
            sources.cleanup(check_id, {'mode':'dataset', 'dataset_storage':True})
        except Exception:
            store.put_setting(key, dict(pending, state='cleanup_pending'))
            continue
        store.put_setting('dataset-run:' + check_id, None)
        store.put_setting(key, None)


def direct_graph(connection, ontology_id, mapping=None, *, catalog=None):
    from neo4j import GraphDatabase, READ_ACCESS
    predicate, params = graph_read_filter(connection, ontology_id)
    hidden = {connection.get('workspace_property'), connection.get('ontology_property'),
              '_d2o_record_key', 'd2o_workspace_id', 'd2o_ontology_id', 'logic_blocks'}
    try:
        with GraphDatabase.driver(connection['uri'], auth=(connection['username'], connection['password']),
                                  connection_timeout=10) as driver:
            with driver.session(database=connection['database'], default_access_mode=READ_ACCESS) as session:
                with session.begin_transaction(timeout=30) as tx:
                    if mapping is None:
                        query = ('MATCH (node) WHERE ' + predicate + ' UNWIND labels(node) AS label '
                                 'UNWIND keys(node) AS property RETURN label, collect(DISTINCT property) AS fields LIMIT 501')
                        tables = {}
                        for row in tx.run(query, **params):
                            label = row['label']
                            if catalog is not None and label != 'D2O_NODE':
                                unsupported = ([label] if not IDENTIFIER.fullmatch(label) else
                                               [f'{label}.{field}' for field in row['fields'] if not IDENTIFIER.fullmatch(field)])
                                if unsupported:
                                    catalog['skipped_names'] = (catalog.get('skipped_names', []) + [name[:100] for name in unsupported])[:10]
                            if label == 'D2O_NODE' or not IDENTIFIER.fullmatch(label):
                                continue
                            columns = sorted(field for field in row['fields'] if field not in hidden and IDENTIFIER.fullmatch(field))
                            if columns:
                                tables[label] = columns
                        if not tables:
                            raise Failure('schema_required', '当前范围未找到可用图结构，请核对 Workspace 和 Ontology 条件。图中没有 Ontology 属性时，请清空该隔离字段。', 422)
                        return tables
                    matched = False
                    for obj in mapping['objects'].values():
                        label = identifier(obj['resource'])
                        keys = [identifier(obj['fields'][key]['source']) for key in obj['primary_key']]
                        quality = (f'MATCH (node:`{label}`) WHERE {predicate} WITH [key IN $keys | node[key]] AS values, count(*) AS copies '
                                   'WHERE copies > 1 OR any(value IN values WHERE value IS NULL OR value = "") RETURN 1 AS problem LIMIT 1')
                        if tx.run(quality, keys=keys, **params).single():
                            raise Failure('invalid_primary_key', '图中存在空主键或重复的复合主键', 422)
                        projection = ', '.join(f"node.`{identifier(rule['source'])}`" for rule in obj['fields'].values())
                        row = tx.run(f'MATCH (node:`{label}`) WHERE {predicate} RETURN {projection} LIMIT 1', **params).single()
                        matched = matched or row is not None
                    if not matched:
                        raise Failure('graph_empty', '当前隔离范围未匹配图数据，请核对隔离字段和值', 422)
        return None
    except Failure:
        raise
    except Exception as exc:
        raise Failure('graph_check_unavailable', '无法读取目标图结构或属性，请检查权限及隔离范围', 422) from exc


def trial_matches(result, expected, objects):
    if result.get('ok') is not True or result.get('schema_match') is not True:
        return False
    if any(result.get(key) != value for key, value in expected.items()):
        return False
    checks = result.get('checks', [])
    if len(checks) != len(objects):
        return False
    return {item.get('object') for item in checks if item.get('ok') is True} == set(objects)


def register(app, prefix, actor, store, packages, sources, consumer, http, ref_type):
    path = f"{prefix}/mapping-drafts"
    workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix='mapping-check')
    capacity = BoundedSemaphore(16)
    app.state.mapping_workers = workers
    publication_locks = [Lock() for _ in range(64)]

    def reconcile(owner, token, family_id):
        if not family_id:
            return
        with store.lock:
            pending = store.db.execute("SELECT id FROM records WHERE owner=? AND kind='mapping-publications' "
                                       "AND json_extract(body,'$.payload.family_id')=?", (owner, family_id)).fetchall()
        for row in pending:
            task = store.get(owner, row['id'], 'mapping-publications')
            payload = task['payload']
            endpoint = f"/api/packages/{task['package_ref']['ontology_id']}/mappings/publications/{payload['request_id']}"
            result = packages.call('GET', endpoint, token)
            if 'receipt' not in result:
                raise Failure('publication_pending', '无法核实上次发布结果，请稍后重试。', 409)
            if result['receipt'] is None:
                store.reject_publication(owner, task)
            else:
                store.finish_publication(owner, task, result['receipt'])

    def schema(owner, source, token, ontology_id, catalog=None):
        if source['mode'] == 'connection' and source.get('provider') in ('neo4j', 'hugegraph'):
            check_graph_access(consumer, token, store.decrypt(source['connection']), source.get('import_data'))
        if source.get('provider') == 'neo4j' and source.get('import_data'):
            _, tables = sources.freeze(owner, source)
            if catalog is not None:
                catalog['graph_import'] = True
            return {name: sorted(table['columns']) for name, table in tables.items()}
        graph_connection = source.get('provider') == 'neo4j' and source['mode'] == 'connection'
        if graph_connection and not source.get('import_data') and not source.get('direct_runtime'):
            return direct_graph(store.decrypt(source['connection']), ontology_id, catalog=catalog)
        if source['mode'] == 'dataset':
            if not dataset(source):
                raise Failure('capability_missing', '图导入需要隔离实例，不能使用 SQL 试查', 422)
            _, tables = sources.freeze(owner, source)
            return {name: sorted(table['columns']) for name, table in tables.items()}
        if source['mode'] == 'workspace':
            ref = source['workspace_ref']
            target = workspace_sources.resolve(consumer, token, ref)
            if target['mapping_modes'] not in (['sql'], ['graph'], ['api']) or target.get('discovery') == 'unavailable':
                raise Failure('capability_missing', '此来源不支持自动发现', 422)
            response = consumer.call('GET', f"/ontologies/{ref['ontology_id']}/data-source/schema", token,
                                     ref['workspace_id'], params={key: ref[key] for key in ('purpose','source_revision','target_ref')})
        elif source.get('direct_runtime'):
            if not source['target']['mapping_modes']:
                raise Failure('capability_missing', '原生问答无需 Mapping', 422)
            response = workspace_sources.direct_request(consumer, token, source['provider'], source['purpose'],
                store.decrypt(source['connection']), 'schema', ontology_id=ontology_id)
        elif source['mode'] == 'connection' and source['provider'] in ('nl2sql_http', 'nl2sql_template'):
            connection = store.decrypt(source['connection'])
            if not connection.get('url') or not connection.get('scene'):
                raise Failure('capability_missing', '此模板实例未配置结构端点和场景', 422)
            response = http.json('POST', connection['url'], '/api/v1/schema', token=connection.get('token', ''),
                                 json={'scene': connection['scene']})
        else:
            raise Failure('capability_missing', '当前来源尚无结构发现适配器', 422)
        if response.get('truncated') or response.get('completeness', 'complete') != 'complete':
            raise Failure('partial_schema', '目标结构不完整', 422)
        if source['mode'] == 'workspace' and any(response.get(key) != ref[key]
                for key in ('purpose', 'source_revision', 'target_ref')):
            raise Failure('target_changed', '结构响应与来源不一致', 409)
        tables = {}
        for table in response.get('tables', []):
            name = identifier(table['name'])
            columns = [identifier(column if isinstance(column, str) else column['name']) for column in table['columns']]
            if name in tables or len(columns) != len(set(columns)):
                raise Failure('schema_invalid', '目标结构有重复表或列', 422)
            tables[name] = sorted(columns)
        if not tables:
            raise Failure('schema_required', '未读取到表结构', 422)
        if catalog is not None:
            types, comments = {}, {}
            for table in response['tables']:
                name = table['name']
                declared = response.get('column_types', {}).get(name, {})
                for item in table['columns']:
                    key = item if isinstance(item, str) else item['name']
                    value = declared.get(key) if isinstance(item, str) else item.get('type')
                    if isinstance(value, str) and len(value) <= 128:
                        types.setdefault(name, {})[key] = value
                    comment = response.get('column_comments', {}).get(name, {}).get(key)
                    if isinstance(item, dict):
                        comment = item.get('comment') or comment
                    if isinstance(comment, str) and comment.strip():
                        comments.setdefault(name, {})[key] = comment.strip()[:500]
            catalog['column_types'] = types
            catalog['column_comments'] = comments
        if catalog is not None and source.get('target', {}).get('mapping_modes') == ['api']:
            catalog.update(operations=response.get('operations', {}), catalog_digest=response['fingerprint'])
        return tables

    def recheck(owner, source, token, draft, *, refresh=False):
        if source['revision'] != draft['data_source_revision']:
            return False
        if draft.get('manual_schema'):
            if source['mode'] == 'workspace':
                workspace_sources.resolve(consumer, token, source['workspace_ref'])
            return True
        catalog = {}
        tables = schema(owner, source, token, draft['package_ref']['ontology_id'], catalog)
        if refresh:
            if len(tables) > 500 or any(len(columns) > 256 for columns in tables.values()):
                raise Failure('schema_limit', '超过 500 个资源或每个资源 256 个字段的限制', 413)
            draft.update(tables=tables, **catalog)
            draft['fingerprint'] = 'sha256:' + digest({'tables': {name: {'columns': columns} for name, columns in tables.items()}})
            check_source_fields(draft)
            return True
        return (tables == draft['tables']
                and catalog.get('column_types', {}) == draft.get('column_types', {})
                and catalog.get('catalog_digest') == draft.get('catalog_digest'))

    @contextmanager
    def trial_connection(owner, source, draft, check_id):
        if not dataset(source):
            yield store.decrypt(source['connection'])
            return
        frozen, tables = sources.freeze(owner, source)
        if {name: sorted(table['columns']) for name, table in tables.items()} != draft['tables']:
            raise Failure('target_changed', '上传结构已变更', 409)
        frozen['dataset_storage'] = store.encrypt(sources.settings.ready(sources.settings.effective()))
        store.put_setting('mapping-trial:' + check_id, dict(created_at=time.time(), state='preparing'))
        try:
            yield sources.prepare(check_id, frozen, draft['mapping'])['config']
        finally:
            try:
                sources.cleanup(check_id, frozen)
            except Exception as exc:
                store.put_setting('mapping-trial:' + check_id, dict(created_at=time.time(), state='cleanup_pending'))
                raise Failure('cleanup_pending', '隔离库清理失败，已登记待回收资源', 503) from exc
            store.put_setting('dataset-run:' + check_id, None)
            store.put_setting('mapping-trial:' + check_id, None)

    @app.get(f"{prefix}/mapping-families")
    def families(request: Request, offset: int = 0):
        owner, _ = actor(request)
        return store.list(owner, 'mapping-families', max(0, offset))

    @app.patch(f"{prefix}/mapping-families/{{family_id}}")
    def edit_family(family_id: str, body: FamilyPatch, request: Request):
        owner, token = actor(request)
        with publication_locks[hash(owner) % len(publication_locks)]:
            reconcile(owner, token, family_id)
        name, description = body.name.strip(), body.description.strip()
        if not name:
            raise Failure('name_required', '请填写 Mapping 名称', 422)
        with store.lock:
            family = store.get(owner, family_id, 'mapping-families')
            if family['revision'] != body.revision:
                raise Failure('revision_conflict', '名称或描述已更新，请刷新', 409)
            if store.db.execute("SELECT 1 FROM records WHERE owner=? AND kind='mapping-families' AND id<>? "
                                "AND json_extract(body,'$.normalized_name')=?", (owner, family_id, name.casefold())).fetchone():
                raise Failure('name_conflict', 'Mapping 名称已存在，请更换名称', 409)
            if store.db.execute("SELECT 1 FROM records WHERE owner=? AND kind='mapping-publications' AND "
                                "json_extract(body,'$.payload.family_id')=?", (owner, family_id)).fetchone():
                raise Failure('family_in_use', '请等发布完成后再修改名称', 409)
            if store.db.execute("SELECT 1 FROM records WHERE owner=? AND kind='mapping-publications' AND "
                                "json_extract(body,'$.receipt.family_id')=?", (owner, family_id)).fetchone():
                packages.call('POST', f"/api/packages/{family['ontology_id']}/mappings/families/{family_id}/details", token,
                              json=dict(name=name, description=description, previous_name=family['name'],
                                        previous_description=family['description']))
            return store.save(owner, family_id, dict(family, name=name, normalized_name=name.casefold(),
                                                     description=description), body.revision)

    def removal_state(owner, family_id):
        family = store.get(owner, family_id, 'mapping-families')
        rows = store.db.execute("SELECT id,kind FROM records WHERE owner=? AND ((kind='mapping-drafts' AND "
                                "json_extract(body,'$.family_id')=?) OR (kind='mapping-publications' AND "
                                "(json_extract(body,'$.receipt.family_id')=? OR json_extract(body,'$.payload.family_id')=?))) "
                                "ORDER BY id", (owner, family_id, family_id, family_id)).fetchall()
        drafts, versions = {}, {}
        for row in rows:
            record = store.get(owner, row['id'], row['kind'])
            if row['kind'] == 'mapping-drafts':
                trial = record['checks']['trial']
                if trial.get('check_id') and trial['state'] == 'pending':
                    raise Failure('check_running', '试查进行中，请等待结束或取消试查后再删除。', 409)
                drafts[record['id']] = record['revision']
            elif 'receipt' in record:
                receipt = record['receipt']
                versions[receipt['mapping_id']] = receipt.get('version_label', '')
            else:
                raise Failure('publication_pending', '正在确认发布结果，请稍后再删除。', 409)
        return family, drafts, versions

    def removal_impact(token, family, drafts, versions, confirm=False):
        result = dict(name=family['name'], drafts=len(drafts), versions=len(versions), active=0,
                      workspaces=[], fingerprint=digest([family, drafts, versions]))
        if not versions:
            return result
        endpoint = f"/evaluation-mappings/{family['ontology_id']}/{family['id']}/removal"
        try:
            reply = consumer.call('POST', endpoint, token, headers=consumer.traffic(),
                                  json=dict(mapping_ids=sorted(versions), confirm=confirm))
        except Failure as exc:
            raise Failure('removal_unavailable', '无法核实版本和工作空间选用情况，请刷新后重试。',
                          exc.status, 'dependency') from exc
        if not isinstance(reply, dict) or reply.get('mapping_ids') != sorted(versions):
            raise Failure('removal_unavailable', '无法确认删除结果，请刷新后重试。', 502)
        if type(reply.get('active')) is not int or not isinstance(reply.get('workspaces'), list):
            raise Failure('removal_unavailable', '无法确认删除结果，请刷新后重试。', 502)
        if confirm and not reply['workspaces'] and reply.get('removed') is not True:
            raise Failure('removal_unavailable', '无法确认删除结果，请刷新后重试。', 502)
        result['active'] = reply['active']
        result['workspaces'] = [dict(name=item['name'], version=versions[item['mapping_id']])
                                for item in reply['workspaces']]
        return result

    @app.get(f"{prefix}/mapping-families/{{family_id}}/removal")
    def preview_removal(family_id: str, request: Request):
        owner, token = actor(request)
        with publication_locks[hash(owner) % len(publication_locks)]:
            reconcile(owner, token, family_id)
            with store.lock:
                state = removal_state(owner, family_id)
        return removal_impact(token, *state)

    @app.delete(f"{prefix}/mapping-families/{{family_id}}")
    def remove_family(family_id: str, request: Request, fingerprint: str = ''):
        owner, token = actor(request)
        with publication_locks[hash(owner) % len(publication_locks)]:
            reconcile(owner, token, family_id)
            with store.transaction():
                family, drafts, versions = removal_state(owner, family_id)
                has_state = fingerprint or drafts or versions
                if has_state and fingerprint != digest([family, drafts, versions]):
                    raise Failure('revision_conflict', 'Mapping 已变更，请重新确认删除范围。', 409)
                impact = removal_impact(token, family, drafts, versions, confirm=True)
                if impact['workspaces']:
                    raise Failure('family_in_use', '仍有工作空间选用此 Mapping，不能删除。', 409, details=impact)
                for rid in [*drafts, family_id]:
                    store.db.execute('INSERT OR IGNORE INTO tombstones VALUES(?,?)', (rid, time.time()))
                    store.db.execute('DELETE FROM records WHERE owner=? AND id=?', (owner, rid))
        return {'deleted': True}

    @app.post(path, status_code=201)
    def create(request: Request, body: dict):
        owner, token = actor(request)
        try:
            ref = ref_type.model_validate(body.get('package_ref')).model_dump()
        except ValueError as exc:
            raise Failure('base_mismatch', '请选择正式包版本', 422) from exc
        if set(body) - {'package_ref', 'schema_source', 'parent_mapping_id', 'family_id', 'family_name', 'description', 'request_id'}:
            raise Failure('unsupported_input', '当前仅支持从已有数据源生成草稿', 422)
        family_id = body.get('family_id')
        family_name, description = body.get('family_name', ''), body.get('description', '')
        if family_id is not None:
            family = store.get(owner, workspace_sources.identifier(family_id), 'mapping-families')
            family_name, description = family['name'], family['description']
        if not isinstance(family_name, str) or not isinstance(description, str) or len(description) > 100:
            raise Failure('invalid_name', 'Mapping 名称应为 1～48 个字符，描述最多 100 个字符', 422)
        if ('family_name' in body or family_id) and not 1 <= len(family_name.strip()) <= 48:
            raise Failure('invalid_name', 'Mapping 名称应为 1～48 个字符，描述最多 100 个字符', 422)
        origin = body.get('schema_source')
        if (not isinstance(origin, dict) or not isinstance(origin.get('data_source_id'), str)
                or set(origin) - {'kind', 'data_source_id', 'workspace_ref', 'tables'}):
            raise Failure('source_required', '请选择数据源', 422)
        source = store.get(owner, origin['data_source_id'], 'data-sources')
        kind = 'upload' if source['mode'] == 'dataset' else source['mode']
        if kind != origin.get('kind'):
            raise Failure('target_changed', '结构来源与数据源不一致', 409)
        if kind == 'workspace' and (source['workspace_ref'] != origin.get('workspace_ref')
                                    or source['workspace_ref']['ontology_id'] != ref['ontology_id']):
            raise Failure('target_changed', '结构来源与数据源不一致', 409)
        raw, base = packages.fetch(ref, token)
        if base['kind'] != 'release':
            raise Failure('base_mismatch', '必须使用正式发布版本', 422)
        display = {}
        objects = definitions(raw, display)
        catalog = {'field_names': display}
        if 'tables' in origin:
            supplied = origin['tables']
            if (
                source.get('provider') != 'nl2sql_template'
                or not isinstance(supplied, dict)
                or not 1 <= len(supplied) <= 500
            ):
                raise Failure('schema_invalid', '仅模板来源可手工提供表名和列名列表', 422)
            if any(not isinstance(columns, list) or not 1 <= len(columns) <= 256 for columns in supplied.values()):
                raise Failure('schema_invalid', '仅模板来源可手工提供表名和列名列表', 422)
            if kind == 'workspace':
                workspace_sources.resolve(consumer, token, source['workspace_ref'])
            tables = {identifier(name): sorted(identifier(column) for column in columns) for name, columns in supplied.items()}
            if any(len(set(columns)) != len(columns) for columns in tables.values()):
                raise Failure('schema_invalid', '目标结构有重复列', 422)
            catalog['manual_schema'] = True
        else:
            tables = schema(owner, source, token, ref['ontology_id'], catalog)
        mode = source['target']['mapping_modes'][0] if source.get('target') else ('graph' if source.get('provider') == 'neo4j' else 'sql')
        inherited = []
        parent_id = body.get('parent_mapping_id')
        if parent_id is not None:
            parent_id = workspace_sources.identifier(parent_id)
            parent = packages.call('GET', f"/api/packages/{ref['ontology_id']}/mappings/{parent_id}", token)
            expected_parent = dict(family_id=family_id, mapping_id=parent_id, ontology_id=ref['ontology_id'], mode=mode)
            mismatch = any(parent.get(key) != value for key, value in expected_parent.items())
            if (
                mismatch
                or parent.get('status') not in ('tested', 'verified')
                or not isinstance(parent.get('edits'), list)
            ):
                raise Failure('incompatible_parent', '父版本不兼容或没有可重放的编辑记录', 409)
            inherited = [Edit.model_validate(item).model_dump(exclude_defaults=True)
                         for item in parent.get('effective_edits', parent['edits'])]
        draft = dict(mode=mode, package_ref={key: base[key] for key in ref}, definitions=objects,
                     fingerprint='sha256:' + digest({'tables': {name: {'columns': columns} for name, columns in tables.items()}}),
                     **definition_hashes(objects), tables=tables,
                     data_source_id=source['id'], data_source_revision=source['revision'],
                     generated=generate(objects, tables, [])[0], effective_edits=inherited, parent_mapping_id=parent_id,
                     edit_history=[], schema_source=kind, protected_fields=protected_fields(raw), **catalog)
        if parent_id and parent.get('binding_extension'):
            draft['binding_extension'] = parent['binding_extension']
        target = source.get('workspace_ref', {}).get('target_ref', source['id'])
        if family_name:
            draft.update(family_id=family_id, family_name=family_name.strip(), description=description.strip(), saved_at=time.time())
            request_id = workspace_sources.identifier(body['request_id']) if 'request_id' in body else None
            return store.create(owner, 'mapping-drafts', apply_edits(draft, []), request_id, identity=body)
        draft['draft_key'] = digest([ref['ontology_id'], ref['release_id'], target, source['revision']])
        draft['creation_digest'] = digest([source['id'], parent_id, tables, catalog])
        return store.create(owner, 'mapping-drafts', apply_edits(draft, []))

    @app.get(path)
    def list_drafts(request: Request, offset: int = 0):
        owner, _ = actor(request)
        page = store.list(owner, 'mapping-drafts', max(0, offset))
        for row in page['items']:
            if row.get('family_id'):
                family = store.get(owner, row['family_id'], 'mapping-families')
                row.update(family_name=family['name'], description=family['description'])
        page['items'] = [{key: row[key] for key in ('id', 'revision', 'data_source_id', 'data_source_revision', 'package_ref', 'checks', 'mode', 'content_digest', 'effective_digest', 'parent_mapping_id', 'family_id', 'family_name', 'description') if key in row}
                         for row in page['items']]
        return page

    @app.get(path + '/{rid}')
    def read(rid: str, request: Request):
        owner, token = actor(request)
        draft = store.get(owner, rid, 'mapping-drafts')
        if draft.get('family_id'):
            family = store.get(owner, draft['family_id'], 'mapping-families')
            draft.update(family_name=family['name'], description=family['description'])
        packages.fetch(draft['package_ref'], token)
        source = store.get(owner, draft['data_source_id'], 'data-sources')
        if source['revision'] != draft['data_source_revision']:
            raise Failure('target_changed', '数据源引用已改变，请重新生成', 409)
        if source['mode'] == 'workspace':
            workspace_sources.resolve(consumer, token, source['workspace_ref'])
        if any(issue['code'] == 'unresolved_edit' for issue in draft['issues']):
            apply_edits(draft, [])
        return draft

    @app.patch(path + '/{rid}')
    def update(rid: str, request: Request, body: Patch):
        owner, _ = actor(request)
        draft = read(rid, request)
        if 'binding_extension' in body.model_fields_set and draft['mode'] == 'api':
            draft['binding_extension'] = body.binding_extension
        elif not body.edits or 'binding_extension' in body.model_fields_set:
            raise Failure('invalid_operation', '请选择字段或 API 操作', 422)
        draft = apply_edits(draft, body.edits)
        draft['saved_at'] = time.time()
        draft['edit_history'].append(dict(revision=body.revision + 1, actor=owner, at=time.time(),
                                          **({'binding_extension': body.binding_extension} if 'binding_extension' in body.model_fields_set else {}),
                                          edits=[edit.model_dump(exclude_defaults=True) for edit in body.edits]))
        return store.save(owner, rid, draft, body.revision)

    @app.delete(path + '/{rid}')
    def discard(rid: str, request: Request, revision: int | None = None):
        owner, token = actor(request)
        with publication_locks[hash(owner) % len(publication_locks)]:
            reconcile(owner, token, store.get(owner, rid, 'mapping-drafts').get('family_id'))
            return discard_checked(owner, rid, revision)

    def discard_checked(owner, rid, revision):
        draft = store.get(owner, rid, 'mapping-drafts')
        trial = draft['checks']['trial']
        if trial.get('check_id') and trial['state'] == 'pending':
            raise Failure('check_running', '请先取消正在进行的试查', 409)
        store.delete(owner, rid, expected=draft['revision'] if revision is None else revision)
        return {'deleted': True}

    @app.post(path + '/{rid}/checks', status_code=202)
    def check(rid: str, request: Request, body: dict):
        owner, token = actor(request)
        draft = read(rid, request)
        if type(body.get('revision')) is not int or body['revision'] != draft['revision']:
            raise Failure('revision_conflict', '请刷新草稿', 409)
        if draft['issues'] or not draft['mapping']['objects']:
            raise Failure('invalid_mapping', '请先处理未匹配字段或主键', 422, details={'issues': draft['issues']})
        source = store.get(owner, draft['data_source_id'], 'data-sources')
        check_id = uuid.uuid4().hex
        managed = dataset(source) or source['mode'] == 'workspace' or source.get('direct_runtime')
        if not managed and (source['mode'] != 'connection' or source['provider'] not in (
                'nl2sql_http', 'nl2sql_template', 'neo4j')):
            raise Failure('capability_missing', '当前来源尚不支持独立只读试查', 422)
        if not capacity.acquire(blocking=False):
            raise Failure('trial_busy', '试查队列已满，请稍后重试', 429)
        try:
            draft['checks'] = dict(static=dict(ok=True, issues=[]), trial=dict(state='pending', check_id=check_id,
                                   requested_revision=draft['revision'], started_at=time.time()))
            pending = store.save(owner, rid, draft, draft['revision'])
            accepted = dict(static=pending['checks']['static'], trial=dict(pending['checks']['trial']), revision=pending['revision'])
            future = workers.submit(perform, owner, token, pending, source, body, check_id)
            future.add_done_callback(lambda _: capacity.release())
        except Exception:
            capacity.release()
            raise
        return accepted

    @app.post(path + '/{rid}/checks/{check_id}/cancel')
    def cancel(rid: str, check_id: str, request: Request, body: dict):
        owner, _ = actor(request)
        with store.lock:
            draft = store.get(owner, rid, 'mapping-drafts')
            trial = draft['checks']['trial']
            if trial.get('check_id') != check_id or type(body.get('revision')) is not int or body['revision'] not in (
                    draft['revision'], trial.get('requested_revision'), trial.get('requested_revision', -2) + 1):
                raise Failure('revision_conflict', '试查已变更，请刷新草稿', 409)
            if trial['state'] in ('pending', 'checking'):
                trial.update(state='cancelled', cleanup='scheduled')
                store.save(owner, rid, draft, draft['revision'])
            return trial

    def perform(owner, token, draft, source, body, check_id):
        rid = draft['id']
        try:
            if store.get(owner, rid)['revision'] != draft['revision']:
                return
            if not recheck(owner, source, token, draft, refresh=True):
                raise Failure('target_changed', '数据源连接已变化', 409)
            if store.get(owner, rid)['revision'] != draft['revision']:
                return
            execute_trial(owner, token, draft, source, body, check_id)
        except Exception as exc:
            draft['checks']['trial'].update(state='failed', code=exc.code if isinstance(exc, Failure) else 'trial_failed')
            if isinstance(exc, Failure) and exc.code in {
                    'trial_failed', 'invalid_primary_key', 'incomplete_primary_key', 'scope_required', 'scope_mismatch',
                    'dependency_timeout', 'schema_unavailable', 'dependency_rejected', 'invalid_import_field',
                    'import_receipt_mismatch', 'connection_unavailable', 'schema_limit', 'schema_required'}:
                draft['checks']['trial']['message'] = exc.message
            if isinstance(exc, Failure) and exc.code == 'schema_mismatch' and exc.details:
                draft['checks']['trial']['problems'] = exc.details
            if draft.get('graph_import') and isinstance(exc, Failure) and exc.code in {
                    'graph_field_value_invalid', 'graph_field_type_unsupported', 'graph_key_missing', 'graph_key_collision',
                    'graph_scope_conflict', 'graph_join_type_conflict', 'graph_join_required', 'graph_mapping_invalid',
                    'empty_data', 'invalid_graph_name', 'invalid_relation_type', 'mapping_table_missing'}:
                draft['checks']['trial']['message'] = exc.message
        else:
            draft['checks']['trial'] = dict(state='passed', check_id=check_id, checked_at=time.time(),
                                            content_digest=draft['content_digest'], effective_digest=draft['effective_digest'])
        try:
            store.save(owner, rid, draft, draft['revision'])
        except Failure as exc:
            if exc.code not in ('not_found', 'revision_conflict'):
                raise

    def execute_trial(owner, token, draft, source, body, check_id):
        if source['mode'] == 'workspace':
            ref = source['workspace_ref']
            expected = {key: ref[key] for key in ('purpose', 'source_revision', 'target_ref')}
            expected['effective_digest'] = draft['effective_digest']
            result = consumer.call('POST', f"/ontologies/{ref['ontology_id']}/data-mapping/test", token,
                                   ref['workspace_id'], json=dict(expected, mode=draft['mode'], revision=draft['revision'],
                                                                  binding_extension=draft.get('binding_extension'), mapping=draft['mapping']))
            if not trial_matches(result, expected, draft['mapping']['objects']):
                raise Failure('trial_failed', '工作空间试查回执与草稿不一致', 422)
        elif source.get('direct_runtime'):
            result = workspace_sources.direct_request(consumer, token, source['provider'], source['purpose'],
                store.decrypt(source['connection']), 'trial', ontology_id=draft['package_ref']['ontology_id'],
                mapping=draft['mapping'], binding_extension=draft.get('binding_extension'))
            expected = {'effective_digest': draft['effective_digest']}
            if not trial_matches(result, expected, draft['mapping']['objects']):
                raise Failure('trial_failed', '连接试查回执与草稿不一致', 422)
        elif draft.get('graph_import'):
            from .graph_import import GraphImports
            raw, _ = packages.fetch(draft['package_ref'], token)
            _, tables = sources.freeze(owner, source)
            preview = import_relations(raw, draft['mapping'], tables)
            connection = GraphImports.connection(store, source, draft['package_ref']['ontology_id'])
            graph_import_trial(connection, tables, draft['mapping'], preview['relations'])
        elif draft['mode'] == 'graph':
            direct_graph(store.decrypt(source['connection']), draft['package_ref']['ontology_id'], draft['mapping'])
        else:
            with trial_connection(owner, source, draft, check_id) as connection:
                for obj in draft['mapping']['objects'].values():
                    if store.get(owner, draft['id'])['revision'] != draft['revision']:
                        raise Failure('trial_cancelled', '试查已取消或草稿已更新', 409)
                    columns = ', '.join(f"`{identifier(field['source'])}`" for field in obj['fields'].values())
                    sql = f"SELECT {columns} FROM `{identifier(obj['resource'])}` LIMIT 1"
                    result = http.json('POST', connection['url'], '/api/v1/sql', token=connection.get('token', ''),
                                       json={'scene': connection['scene'], 'sql': sql})
                    if result.get('success') is not True or not isinstance(result.get('data'), list):
                        raise Failure('trial_failed', '目标列试查失败', 422)
        if store.get(owner, source['id'], 'data-sources')['revision'] != source['revision']:
            raise Failure('target_changed', '试查期间数据源已修改', 409)

    @app.post(path + '/{rid}/publications', status_code=201)
    def publish(rid: str, request: Request, body: Publish):
        owner, token = actor(request)
        with publication_locks[hash(owner) % len(publication_locks)]:
            return publish_checked(owner, token, rid, request, body)

    def publish_checked(owner, token, rid, request, body):
        intent = dict(draft_id=rid, **body.model_dump())
        task = store.lookup_request(owner, 'mapping-publications', body.request_id, intent)
        if task:
            if 'receipt' in task or not task.get('draft_id'):
                return submit_publication(owner, token, task)
            reconcile(owner, token, task['payload']['family_id'])
            task = store.lookup_request(owner, 'mapping-publications', body.request_id, intent)
            if task:
                return task['receipt']
        draft = read(rid, request)
        reconcile(owner, token, draft.get('family_id'))
        trial = draft['checks']['trial']
        if trial['state'] != 'passed' or trial.get('check_id') != body.check_id or body.revision != draft['revision']:
            raise Failure('check_expired', '试查记录与草稿不一致或已过期', 409)
        if (
            body.effective_digest != draft.get('effective_digest')
            or trial.get('effective_digest') != body.effective_digest
            or time.time() - trial['checked_at'] > 600
        ):
            raise Failure('check_expired', '试查记录与草稿不一致或已过期', 409)
        source = store.get(owner, draft['data_source_id'], 'data-sources')
        if not recheck(owner, source, token, draft):
            raise Failure('target_changed', '来源已经变化，请重新检查', 409)
        package = draft['package_ref']
        count = len(draft['mapping']['objects'])
        evidence = dict(trial, revision=body.revision, effective_digest=body.effective_digest,
                        purpose=source.get('workspace_ref', {}).get('purpose', source.get('purpose', 'business')),
                        target_ref=source.get('workspace_ref', {}).get('target_ref', source['id']),
                        adapter_revision=workspace_sources.adapter_revision(source),
                        object_digest=draft['object_digest'], data_source_id=source['id'],
                        source_revision=source.get('workspace_ref', {}).get('source_revision', source['revision']),
                        objects=count, passed=count)
        payload = dict(request_id=body.request_id, base_release_id=package['release_id'],
                       base_digest=package['package_digest'], mode=draft['mode'], mapping=draft['mapping'],
                       object_digest=draft['object_digest'], effective_edits=draft['effective_edits'], note=body.note,
                       edits=[edit for event in draft['edit_history'] for edit in event['edits']],
                       evidence=evidence, parent_mapping_id=draft.get('parent_mapping_id'))
        if draft.get('family_id'):
            payload.update({key: draft[key] for key in ('family_id', 'family_name', 'description')})
        if draft.get('relation_digest'):
            payload['relation_digest'] = draft['relation_digest']
        if draft.get('binding_extension'):
            payload['binding_extension'] = draft['binding_extension']
        with store.lock:
            if store.get(owner, rid, 'mapping-drafts')['revision'] != body.revision:
                raise Failure('revision_conflict', '草稿已变更，请重新试查', 409)
            if draft.get('family_id'):
                family = store.get(owner, draft['family_id'], 'mapping-families')
                payload.update(family_name=family['name'], description=family['description'])
            publication = dict(package_ref=package, payload=payload)
            if draft.get('family_id'):
                publication.update(draft_id=rid, draft_revision=body.revision)
                payload['request_id'] = digest([rid, body.revision])
            task = store.create(owner, 'mapping-publications', publication,
                                body.request_id, identity=intent)
        return submit_publication(owner, token, task)

    def submit_publication(owner, token, task):
        package = task['package_ref']
        if 'receipt' in task:
            packages.fetch(package, token)
            return task['receipt']
        try:
            receipt = packages.call('POST', f"/api/packages/{package['ontology_id']}/mappings", token, json=task['payload'])
        except Failure as exc:
            if exc.upstream_status in (400, 401, 403, 404, 409, 410, 413, 422, 429):
                store.reject_publication(owner, task)
            raise
        return store.finish_publication(owner, task, receipt)

    @app.get(f"{prefix}/mappings")
    def versions(request: Request, ontology_id: str, offset: int = 0):
        _, token = actor(request)
        package = workspace_sources.identifier(ontology_id)
        return packages.call('GET', f'/api/packages/{package}/mappings', token, params={'offset': offset})

    @app.post(f"{prefix}/mappings/{{mapping_id}}/verify")
    def verify(mapping_id: str, request: Request, body: dict):
        from .mcp_cases import verification
        owner, token = actor(request)
        if set(body) != {'run_id'}:
            raise Failure('evidence_mismatch', '只接受运行标识', 422)
        run = store.get(owner, workspace_sources.identifier(body['run_id']), 'runs')
        package = run['package_ref']['ontology_id']
        endpoint = f'/api/packages/{package}/mappings/{workspace_sources.identifier(mapping_id)}'
        version = packages.call('GET', endpoint, token)
        evidence = verification(run, version)
        result = packages.call('POST', f"{endpoint}/status", token, json=dict(status='verified', evidence=evidence))
        return dict(result, run_id=run['id'])

    @app.post(f"{prefix}/mappings/{{mapping_id}}/withdraw")
    def withdraw(mapping_id: str, request: Request, body: dict):
        _, token = actor(request)
        package = workspace_sources.identifier(body.get('ontology_id'))
        endpoint = f'/api/packages/{package}/mappings/{workspace_sources.identifier(mapping_id)}/status'
        return packages.call('POST', endpoint, token, json=dict(status='withdrawn', note=body.get('note'),
                                                               expected_revision=body.get('revision')))

    @app.get(f"{prefix}/mappings/diff")
    def compare(request: Request, left: str, right: str, ontology_id: str = ''):
        _, token = actor(request)
        if left.startswith('draft:') or right.startswith('draft:'):
            sides = {}
            for key in (left, right):
                if not key.startswith('draft:'):
                    continue
                parts = key.split(':')
                if len(parts) != 3 or not parts[2].isdigit() or len(parts[2]) > 12:
                    raise Failure('invalid_reference', '草稿标识或修订号无效', 422)
                draft = read(workspace_sources.identifier(parts[1]), request)
                ontology_id = ontology_id or draft['package_ref']['ontology_id']
                if draft['package_ref']['ontology_id'] != ontology_id or draft['revision'] != int(parts[2]):
                    raise Failure('revision_conflict', '草稿不属于此包或修订已变化', 409)
                sides[key] = (dict(draft_id=draft['id'], revision=draft['revision'], family_id=draft.get('family_id')), draft['mapping']['objects'],
                              draft['effective_edits'], draft['package_ref']['release_id'], draft.get('binding_extension'))
            for key in (left, right):
                if key in sides:
                    continue
                endpoint = f'/api/packages/{workspace_sources.identifier(ontology_id)}/mappings/{workspace_sources.identifier(key)}'
                record = packages.call('GET', endpoint, token)
                content = packages.call('GET', f"{endpoint}/content", token)
                if record['content_digest'] != 'sha256:' + digest(content):
                    raise Failure('content_corrupt', '映射校验失败', 409)
                sides[key] = (dict(mapping_id=key, seq=record['seq'], family_id=record.get('family_id'), version_label=record.get('version_label')), content['objects'], record.get('effective_edits', record['edits']), record['base_release_id'],
                              record.get('binding_extension'))
            left_side, right_side = sides.get(left), sides.get(right)
            if left_side is None or right_side is None:
                raise Failure('invalid_reference', '映射版本不存在', 422)
            if left_side[0]['family_id'] != right_side[0]['family_id']:
                raise Failure('family_mismatch', '只能对比同一份 Mapping 的版本', 409)
            before, after = left_side[1], right_side[1]
            changes, reasons = [], []
            manual = {(edit['object'], edit['field']) for edit in right_side[2] if edit not in left_side[2]}
            for name in sorted(before.keys() | after.keys()):
                old, new = before.get(name, {}), after.get(name, {})
                rules = [(side[4] or {}).get('objects', {}).get(name) for side in (left_side, right_side)]
                if rules[0] != rules[1]:
                    changes.append(dict(object=name, kind='operation', before=rules[0], after=rules[1]))
                if not old or not new:
                    changes.append(dict(object=name, kind='added' if new else 'removed'))
                    continue
                if old.get('sources') and new.get('sources'):
                    previous, current = old['sources'][0]['resource'], new['sources'][0]['resource']
                    if previous != current and old['resource'] == new['resource']:
                        changes.append(dict(object=name, kind='input_resource', before=previous, after=current))
                for attr in ('resource', 'primary_key', 'policy', 'provider_alias'):
                    if old.get(attr) != new.get(attr):
                        changes.append(dict(object=name, kind=attr, before=old.get(attr), after=new.get(attr)))
                for field in sorted(old['fields'].keys() | new['fields'].keys()):
                    previous, current = old['fields'].get(field), new['fields'].get(field)
                    if previous != current:
                        changes.append(dict(object=name, field=field, kind='field', before=previous, after=current))
                        if len(changes) <= 500 and (name, field) in manual:
                            reasons.append(dict(object=name, field=field, reason='manual_edit'))
            return dict(left=left_side[0], right=right_side[0], changes=changes[:500], total=len(changes),
                        reasons=reasons, base_changed=left_side[3] != right_side[3], truncated=len(changes)>500)
        package = workspace_sources.identifier(ontology_id)
        return packages.call('GET', f'/api/packages/{package}/mappings/diff', token,
                             params={'left': workspace_sources.identifier(left), 'right': workspace_sources.identifier(right)})
