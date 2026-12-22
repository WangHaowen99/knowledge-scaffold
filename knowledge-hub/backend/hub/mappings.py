"""Immutable mappings stored alongside, not inside, package archives."""
from datetime import datetime, timezone
import hashlib
import hmac
import os
import json
import time
import zipfile
from typing import Annotated, Literal

from fastapi import Request, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .package_contract import Identifier, PackageError
from .package_store import request_key
from .package_validation import validate_mapping
from .mapping_definition import definitions, definition_parts
from .mapping_extension import effective_digest
from .storage import identifier, read_json, write_json
from .user_auth import require_direct


class Evidence(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    state: str = Field(pattern='^passed$')
    check_id: Identifier
    checked_at: float
    content_digest: str
    effective_digest: str
    object_digest: str
    revision: StrictInt = Field(ge=1)
    data_source_id: Identifier
    source_revision: StrictInt = Field(ge=1)
    objects: StrictInt = Field(ge=1)
    passed: StrictInt = Field(ge=1)
    target_ref: Identifier | None = None
    purpose: Literal['business', 'search'] = 'business'
    adapter_revision: Identifier | None = None


class Verification(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: Identifier
    snapshot_id: Identifier
    receipt_ref: Identifier
    release_id: Identifier
    content_digest: str
    effective_digest: str
    object_digest: str
    purpose: Literal['business', 'search']
    execution_kind: Literal['qa', 'mcp']
    target_ref: Identifier
    source_revision: StrictInt = Field(ge=1)
    adapter_revision: Identifier
    mapping_used: Literal[True]
    covered_objects: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(min_length=1, max_length=2000)


class StatusEvent(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['withdrawn', 'verified']
    evidence: Verification | None = None
    note: str = Field(default='', max_length=500)
    request_id: Identifier | None = None
    expected_revision: StrictInt | None = Field(default=None, ge=1)


class Edit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    op: str = Field(pattern='^(set_column|set_resource|exclude_object|exclude_field)$')
    object: str = Field(min_length=1, max_length=128)
    field: str = Field(max_length=128)
    table: str = Field(default='', max_length=128)
    column: str = Field(default='', max_length=128)
    reason: str = Field(default='', max_length=300)


class EditChange(Edit):
    op: Literal['set_column', 'set_resource', 'exclude_object', 'exclude_field', 'reset_field']


class Publication(BaseModel):
    model_config = ConfigDict(extra='forbid')
    family_id: Identifier | None = None
    family_name: str = Field(default='', max_length=48)
    description: str = Field(default='', max_length=100)
    request_id: Identifier
    base_release_id: Identifier
    parent_mapping_id: Identifier | None = None
    base_digest: str
    mode: str = Field(pattern='^(sql|graph|api)$')
    object_digest: str = Field(pattern='^sha256:[0-9a-f]{64}$')
    relation_digest: str | None = Field(default=None, pattern='^sha256:[0-9a-f]{64}$')
    mapping: dict
    binding_extension: dict | None = None
    evidence: Evidence
    edits: list[EditChange] = Field(default_factory=list, max_length=10000)
    effective_edits: list[Edit] | None = Field(default=None, max_length=10000)
    note: str = Field(default='',max_length=500)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def checksum(value):
    return 'sha256:' + hashlib.sha256(canonical(value)).hexdigest()


def summary(row):
    keys = ('mapping_id', 'seq', 'parent_mapping_id', 'ontology_id', 'base_release_id', 'base_digest',
            'mode', 'object_digest', 'content_digest', 'status', 'created_at', 'note')
    result = {key: row[key] for key in keys}
    result['revision'] = row.get('revision', 1)
    if row.get('family_id'):
        result.update(family_id=row['family_id'], family_name=row['family_name'], description=row['description'],
                      version_seq=row['version_seq'], version_label=row['version_label'])
    if row.get('relation_digest'):
        result['relation_digest'] = row['relation_digest']
    result['effective_digest'] = row.get('effective_digest', row['content_digest'])
    if row.get('latest_verification'):
        result['latest_verification'] = row['latest_verification']
    return result


def archive_record(store, ontology_id, path):
    root = store.root_of(ontology_id)
    relative = path.relative_to(root).as_posix()
    store.io.git(root, 'add', '--', relative)
    if store.io.git(root, 'diff', '--cached', '--name-only', '--', relative):
        store.io.git(root, 'commit', '-q', '-m', 'Archive mapping record', '--', relative)


def input_bindings(mode, objects):
    projected = any('source_column' in field for obj in objects.values() for field in obj['fields'].values())
    if projected and mode != 'graph':
        raise ValueError()
    result = {}
    for name, obj in objects.items():
        sources = obj.get('sources', [])
        fields = obj['fields']
        if projected:
            if obj['resource'] != name or not sources or any(field['source'] != key for key, field in fields.items()):
                raise ValueError()
        resource = sources[0]['resource'] if projected else obj['resource']
        columns = {key: field['source_column' if projected else 'source'] for key, field in fields.items()}
        if (not resource.strip() or not all(column.strip() for column in columns.values())
                or len(set(columns.values())) != len(columns)):
            raise ValueError()
        if sources:
            if len(sources) != 1 or sources[0].get('role') != 'primary' or sources[0]['resource'] != resource:
                raise ValueError()
            if sources[0]['fields'] != {key: dict(source_column=value) for key, value in columns.items()}:
                raise ValueError()
        result[name] = resource, columns
    return result


class FamilyDetails(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=48)
    description: str = Field(max_length=100)
    previous_name: str = Field(min_length=1, max_length=48)
    previous_description: str = Field(max_length=100)


class FamilyRemoval(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mapping_ids: list[Identifier] = Field(min_length=1)
    confirm: bool = False


def removal_path(directory, family_id):
    return directory / 'removed' / (identifier(family_id) + '.json')


def remove_family(store, actor, ontology_id, family_id, body):
    require_direct(actor)
    if actor.service != 'consumer':
        raise PackageError('service_forbidden', 'Consumer binding check required', 403)
    store.owned(ontology_id, actor.subject)
    directory = store.root_of(ontology_id) / 'mappings'
    path = removal_path(directory, family_id)
    ids = sorted(body.mapping_ids)
    rows = [read_record(store, ontology_id, item.stem) for item in directory.glob('map_*.json')
            if read_json(item).get('family_id') == family_id]
    if sorted(row['mapping_id'] for row in rows) != ids:
        raise PackageError('revision_conflict', 'Mapping versions changed', 409)
    if any('map_' + request_key(actor.subject, 'evaluation', row['request_id']) != row['mapping_id'] for row in rows):
        raise PackageError('service_forbidden', 'Only the publisher may delete a mapping', 403)
    removed = path.exists()
    active = sum(row['status'] != 'withdrawn' for row in rows)
    if body.confirm:
        if not removed:
            write_json(path, dict(family_id=family_id, mapping_ids=ids, status='withdrawn',
                                  created_at=datetime.now(timezone.utc).isoformat(), note='删除 Mapping'))
        archive_record(store, ontology_id, path)
        removed = True
    return dict(removed=removed, active=active, mapping_ids=ids)


def family_details(directory, row):
    if not row.get('family_id'):
        return row
    details = read_json(directory / 'families' / (identifier(row['family_id']) + '.json'))
    if details:
        row = dict(row, family_name=details['name'], description=details['description'])
    if removal_path(directory, row['family_id']).exists():
        row = dict(row, removed=True, status='withdrawn')
    return row


def rename_family(store, actor, ontology_id, family_id, body):
    require_direct(actor)
    if actor.service != 'evaluation':
        raise PackageError('service_forbidden', 'Evaluation service required', 403)
    store.owned(ontology_id, actor.subject)
    directory = store.root_of(ontology_id) / 'mappings'
    path = directory / 'families' / (identifier(family_id) + '.json')
    details = dict(name=body.name.strip(), description=body.description.strip())
    if not details['name']:
        raise PackageError('name_required', '请填写 Mapping 名称', 422)
    found = False
    for item in directory.glob('map_*.json'):
        row = family_details(directory, read_json(item))
        if row.get('removed'):
            continue
        if row.get('family_id') == family_id:
            found = True
            if (row['family_name'], row['description']) not in (
                    (body.previous_name, body.previous_description), (details['name'], details['description'])):
                raise PackageError('revision_conflict', '名称或描述已更新，请刷新', 409)
        elif row.get('family_name', '').casefold() == details['name'].casefold():
            raise PackageError('name_conflict', 'Mapping 名称已存在', 409)
    if found:
        write_json(path, details)
        archive_record(store, ontology_id, path)
    return details


def edit_matches(edit, resource, columns):
    if edit.op == 'exclude_object':
        return not any((edit.table, edit.column, edit.field)) and bool(edit.reason.strip())
    if edit.op == 'set_resource':
        return edit.table == resource and not edit.field and not edit.column
    if edit.op == 'set_column':
        return edit.table == resource and columns.get(edit.field) == edit.column
    if edit.op == 'exclude_field':
        return bool(edit.reason.strip()) and edit.field not in columns and not any((edit.table, edit.column))
    return True


def register_mapping(store, actor, ontology_id, body):
    require_direct(actor)
    if actor.service != 'evaluation':
        raise PackageError('service_forbidden', 'Evaluation service required', 403)
    base, archive = store.release(ontology_id, body.base_release_id, actor.subject)
    if base['kind'] != 'release' or body.base_digest.removeprefix('sha256:') != base['package_digest']:
        raise PackageError('base_mismatch', 'Expected a matching release', 409)
    key = request_key(actor.subject, actor.service, body.request_id)
    mapping_id = 'map_' + key
    path = store.root_of(ontology_id) / 'mappings' / (mapping_id + '.json')
    payload = body.model_dump()
    if body.family_id:
        if removal_path(path.parent, body.family_id).exists():
            raise PackageError('family_removed', 'Mapping has been removed', 409)
        payload['family_name'] = body.family_name.strip()
        if not payload['family_name']:
            raise PackageError('name_required', '请填写 Mapping 名称', 422)
    else:
        for field in ('family_id', 'family_name', 'description'):
            payload.pop(field)
    if body.effective_edits is None:
        payload.pop('effective_edits')
        if any(edit.op == 'reset_field' for edit in body.edits):
            raise PackageError('invalid_edits', 'Reset requires effective edits', 422)
    effective_edits = body.edits if body.effective_edits is None else body.effective_edits
    if body.relation_digest is None:
        payload.pop('relation_digest')
    if body.binding_extension is None:
        payload.pop('binding_extension')
    previous = read_json(path)
    if previous:
        if previous['intent_digest'] != checksum(payload):
            raise PackageError('request_conflict', 'Request already used with different content', 409)
        archive_record(store, ontology_id, path)
        return summary(mapping_record(store, actor, ontology_id, mapping_id))
    inherited = []
    if body.parent_mapping_id:
        parent = mapping_record(store, actor, ontology_id, body.parent_mapping_id)
        if (parent.get('family_id') != body.family_id or parent['mode'] != body.mode
                or parent['status'] not in ('tested', 'verified')):
            raise PackageError('incompatible_parent', 'Incompatible parent mapping', 409)
        inherited = parent.get('effective_edits', parent['edits'])
    if body.effective_edits is not None:
        replayed = {(item['object'], item['field']): item for item in inherited}
        for edit in body.edits:
            key = edit.object, edit.field
            if edit.op == 'reset_field':
                replayed.pop(key, None)
            else:
                replayed[key] = edit.model_dump()
        if replayed != {(edit.object, edit.field): edit.model_dump() for edit in effective_edits}:
            raise PackageError('invalid_edits', 'Edit history does not match effective edits', 422)
    content_digest = checksum(body.mapping)
    try:
        with zipfile.ZipFile(archive) as package:
            names = {name.removeprefix(ontology_id + '/'): name for name in package.namelist()}
            files = set(names)
            documents = {}
            for name, full in names.items():
                is_object = name.startswith('objects/') and name.endswith('.md')
                if is_object or name == 'mappings/object-data-mappings.json':
                    documents[name] = package.read(full)
            definition = definitions(documents)
        business, relations = definition_parts(definition['objects'])
        if checksum(business) != body.object_digest or (checksum(relations) if relations else None) != body.relation_digest:
            raise PackageError('definition_mismatch', 'Object definition does not match release', 422)
        validate_mapping(canonical(body.mapping), files)
        effective = effective_digest(body.mode, content_digest, body.binding_extension, body.mapping)
        objects = body.mapping['objects']
        bindings = input_bindings(body.mode, objects)
        eligible = set()
        for name, obj in definition['objects'].items():
            if obj['source_intent'] != 'none' and any(field['stored'] for field in obj['fields'].values()):
                eligible.add(name)
        omitted = {edit.object for edit in effective_edits if edit.op == 'exclude_object'}
        if not omitted <= eligible or set(objects) != eligible - omitted:
            raise ValueError()
        excluded = {(edit.object, edit.field) for edit in effective_edits if edit.op == 'exclude_field'}
        for source, dependencies in relations.items():
            for dependency in dependencies:
                if len(dependency) != 4:
                    continue
                _, target, source_field, target_field = dependency
                if {source, target} & omitted or {(source, source_field), (target, target_field)} & excluded:
                    raise ValueError()
        for name, obj in objects.items():
            expected = definition['objects'][name]
            required = {key for key, field in expected['fields'].items() if field['stored'] and (name, key) not in excluded}
            if expected['source_intent'] == 'none' or expected['primary_key'] != obj.get('primary_key'):
                raise ValueError()
            if required != set(obj['fields']) or not set(expected['primary_key']) <= required:
                raise ValueError()
        if any(not definition['objects'][name]['fields'][field]['stored'] for name, field in excluded):
            raise ValueError()
        if not objects or any(not obj.get('primary_key') or obj.get('policy', {}).get('read_only') is not True
                              for obj in objects.values()):
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PackageError('invalid_mapping', 'Invalid read-only mapping', 422) from exc
    evidence = payload['evidence']
    expected = dict(content_digest=content_digest, effective_digest=effective, object_digest=body.object_digest,
                    passed=len(objects), objects=len(objects))
    mismatch = any(evidence.get(key) != value for key, value in expected.items())
    if mismatch or not evidence.get('check_id') or not -10 <= time.time() - evidence.get('checked_at', 0) <= 600:
        raise PackageError('evidence_mismatch', 'Trial does not match mapping', 422)
    seen = set()
    for edit in effective_edits:
        obj = objects.get(edit.object, {})
        resource, columns = bindings.get(edit.object, (None, {}))
        key = edit.object, edit.field
        missing_object = not obj and edit.op != 'exclude_object'
        if key in seen or missing_object or not edit_matches(edit, resource, columns):
            raise PackageError('invalid_edits', 'Edits do not match effective mapping', 422)
        seen.add(key)
    rows = [family_details(path.parent, read_json(item)) for item in path.parent.glob('map_*.json')]
    seq = 1 + max((row['seq'] for row in rows), default=0)
    record = dict(payload, ontology_id=ontology_id, mapping_id=mapping_id, status='tested', seq=seq,
                  content_digest=content_digest, effective_digest=effective, intent_digest=checksum(payload),
                  created_at=datetime.now(timezone.utc).isoformat())
    if body.family_id:
        siblings = [row for row in rows if row.get('family_id') == body.family_id]
        if any(not row.get('removed') and row.get('family_id') != body.family_id and row.get('family_name', '').casefold() ==
               payload['family_name'].casefold() for row in rows):
            raise PackageError('name_conflict', 'Mapping 名称已存在', 409)
        if any(row['mode'] != body.mode or row['family_name'] != payload['family_name'] for row in siblings):
            raise PackageError('family_conflict', 'Mapping 名称或查询协议不一致', 409)
        number = 1 + max((row['version_seq'] for row in siblings), default=0)
        record.update(version_seq=number, version_label=f'V1.{number - 1}')
    write_json(path, record)
    archive_record(store, ontology_id, path)
    return summary(record)


def mapping_record(store, actor, ontology_id, mapping_id):
    require_direct(actor)
    store.owned(ontology_id, actor.subject)
    return read_record(store, ontology_id, mapping_id)


def read_record(store, ontology_id, mapping_id):
    path = store.root_of(ontology_id) / 'mappings' / (identifier(mapping_id) + '.json')
    row = read_json(path)
    if not row:
        raise PackageError('not_found', 'Mapping not found', 404)
    try:
        expected = effective_digest(row['mode'], row['content_digest'], row.get('binding_extension'), row['mapping'])
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise PackageError('archive_integrity', 'Mapping integrity failure', 503) from exc
    if row['ontology_id'] != ontology_id or row['mapping_id'] != mapping_id:
        raise PackageError('archive_integrity', 'Mapping integrity failure', 503)
    if (checksum(row['mapping']) != row['content_digest']
                or expected != row.get('effective_digest', row['content_digest'])):
        raise PackageError('archive_integrity', 'Mapping integrity failure', 503)
    if checksum({key: row[key] for key in Publication.model_fields if key in row}) != row['intent_digest']:
        raise PackageError('archive_integrity', 'Mapping integrity failure', 503)
    row['effective_digest'] = expected
    row.update(status='tested', revision=1, events=[])
    for item in sorted(path.with_suffix('').glob('event_*.json')):
        event = read_json(item)
        if not event or event.get('mapping_id') != mapping_id or event.get('revision') != row['revision'] + 1:
            raise PackageError('archive_integrity', 'Mapping event integrity failure', 503)
        if row['status'] == 'withdrawn' or event.get('status') not in ('verified', 'withdrawn'):
            raise PackageError('archive_integrity', 'Mapping event integrity failure', 503)
        if checksum({key: value for key, value in event.items() if key != 'digest'}) != event.get('digest'):
            raise PackageError('archive_integrity', 'Mapping event integrity failure', 503)
        row['events'].append(event)
        row.update(status=event['status'], revision=event['revision'])
        if event['status'] == 'verified':
            keys = ('purpose', 'source_revision', 'target_ref', 'adapter_revision', 'execution_kind', 'run_id')
            row['latest_verification'] = {key: event['evidence'][key] for key in keys}
    return family_details(path.parent, row)


def change_status(store, actor, ontology_id, mapping_id, body):
    row = mapping_record(store, actor, ontology_id, mapping_id)
    if body.status == 'withdrawn' and actor.service != 'evaluation':
        raise PackageError('service_forbidden', 'Evaluation service required', 403)
    evidence = body.evidence
    if body.status == 'verified':
        if actor.service != 'evaluation':
            raise PackageError('service_forbidden', 'Evaluation service required', 403)
        if row['status'] == 'withdrawn':
            raise PackageError('withdrawn', 'Mapping withdrawn', 409)
        trial = row['evidence']
        if (not evidence or evidence.content_digest != row['content_digest']
                        or evidence.effective_digest != row['effective_digest']):
            raise PackageError('evidence_mismatch', 'Incomplete or inconsistent evidence', 422)
        if (evidence.object_digest != row['object_digest'] or evidence.release_id != row['base_release_id']
                        or (evidence.purpose == 'search') != (evidence.execution_kind == 'mcp')):
            raise PackageError('evidence_mismatch', 'Incomplete or inconsistent evidence', 422)
        trial_keys = ('target_ref', 'adapter_revision', 'purpose', 'source_revision')
        if not row.get('family_id') and any(getattr(evidence, key) != trial.get(key) for key in trial_keys):
            raise PackageError('evidence_mismatch', 'Incomplete or inconsistent evidence', 422)
        if sorted(evidence.covered_objects) != sorted(row['mapping']['objects']):
            raise PackageError('evidence_mismatch', 'Incomplete or inconsistent evidence', 422)
    elif evidence or not body.note.strip():
        raise PackageError('reason_required', 'Withdrawal requires a reason and no evidence', 422)
    event_key = request_key(actor.subject, actor.service, body.request_id or (evidence.run_id if evidence else 'withdraw'))
    intent = checksum(body.model_dump())
    directory = store.root_of(ontology_id) / 'mappings' / mapping_id
    for event in row['events']:
        if event['key'] == event_key:
            if event['intent'] != intent:
                raise PackageError('request_conflict', 'Conflicting status event', 409)
            archive_record(store, ontology_id, directory / f"event_{event['revision']:010}.json")
            return summary(row)
    if row['status'] == 'withdrawn' or body.expected_revision not in (None, row['revision']):
        raise PackageError('revision_conflict', 'Mapping status has changed', 409)
    revision = row['revision'] + 1
    event = dict(mapping_id=mapping_id, key=event_key, intent=intent, revision=revision,
                 created_at=datetime.now(timezone.utc).isoformat(), status=body.status, note=body.note,
                 evidence=evidence.model_dump() if evidence else None)
    path = directory / f'event_{revision:010}.json'
    write_json(path, dict(event, digest=checksum(event)))
    archive_record(store, ontology_id, path)
    return summary(mapping_record(store, actor, ontology_id, mapping_id))


def differences(left, right):
    if left.get('family_id') != right.get('family_id'):
        raise PackageError('family_mismatch', '只能对比同一份 Mapping 的版本', 409)
    before, after = left['mapping']['objects'], right['mapping']['objects']
    changes = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key, {}), after.get(key, {})
        rules = [(side.get('binding_extension') or {}).get('objects', {}).get(key) for side in (left, right)]
        if rules[0] != rules[1]:
            changes.append(dict(object=key, kind='operation', before=rules[0], after=rules[1]))
        if not old or not new:
            changes.append(dict(object=key, kind='added' if new else 'removed'))
            continue
        if old.get('sources') and new.get('sources'):
            previous, current = old['sources'][0]['resource'], new['sources'][0]['resource']
            if previous != current and old['resource'] == new['resource']:
                changes.append(dict(object=key, kind='input_resource', before=previous, after=current))
        for attr in ('resource', 'primary_key', 'policy', 'provider_alias'):
            if old.get(attr) != new.get(attr):
                changes.append(dict(object=key, kind=attr, before=old.get(attr), after=new.get(attr)))
        for field in sorted(old['fields'].keys() | new['fields'].keys()):
            previous, current = old['fields'].get(field), new['fields'].get(field)
            if previous != current:
                changes.append(dict(object=key, field=field, kind='field', before=previous, after=current))
    return dict(left=summary(left), right=summary(right), changes=changes[:500], total=len(changes), truncated=len(changes)>500,
                edits_changed=left.get('effective_edits', left['edits']) != right.get('effective_edits', right['edits']),
                definition_changed=left['object_digest'] != right['object_digest'])


def runtime_status(storage, request, ontology_id, mapping_id, content_digest):
    from .package_store import PackageStore
    secret = os.environ.get('HUB_CONSUMER_SERVICE_TOKEN', '')
    supplied = request.headers.get('x-hub-service-token', '')
    if (not secret or secret in (os.environ.get('HUB_SERVICE_TOKEN'), os.environ.get('HUB_EVALUATION_SERVICE_TOKEN'))
            or not hmac.compare_digest(secret.encode(), supplied.encode())):
        raise PackageError('service_forbidden', 'Consumer service required', 403)
    with storage.lock():
        store = PackageStore(storage)
        root = store.root_of(identifier(ontology_id))
        meta = read_json(root / 'metadata.json') or {}
        try:
            record = read_record(store, ontology_id, mapping_id)
        except (PackageError, KeyError, TypeError, ValueError):
            return {'available': False}
        return {'available': meta.get('state') == 'active' and record['effective_digest'] == content_digest
                and record['status'] in ('verified', 'tested')}


def register_routes(router, operation):
    path = '/api/packages/{ontology_id}/mappings'

    @router.post(path, status_code=201)
    def publish(ontology_id: str, request: Request, body: Publication):
        with operation(request) as (store, actor):
            return register_mapping(store, actor, ontology_id, body)

    @router.post(f"{path}/families/{{family_id}}/details")
    def update_details(ontology_id: str, family_id: str, request: Request, body: FamilyDetails):
        with operation(request) as (store, actor):
            return rename_family(store, actor, ontology_id, family_id, body)

    @router.post(f"{path}/families/{{family_id}}/removal")
    def removal(ontology_id: str, family_id: str, request: Request, body: FamilyRemoval):
        with operation(request) as (store, actor):
            return remove_family(store, actor, ontology_id, family_id, body)

    @router.get(f"{path}/publications/{{request_id}}")
    def publication(ontology_id: str, request_id: str, request: Request):
        with operation(request) as (store, actor):
            require_direct(actor)
            store.owned(ontology_id, actor.subject)
            if actor.service != 'evaluation':
                raise PackageError('service_forbidden', 'Evaluation service required', 403)
            key = 'map_' + request_key(actor.subject, actor.service, request_id)
            record = store.root_of(ontology_id) / 'mappings' / (key + '.json')
            if not record.exists():
                return {'receipt': None}
            row = mapping_record(store, actor, ontology_id, key)
            archive_record(store, ontology_id, record)
            return {'receipt': summary(row)}

    @router.get(path)
    def listing(ontology_id: str, request: Request, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                mode: str = '', object_digest: str = ''):
        with operation(request) as (store, actor):
            require_direct(actor)
            store.owned(ontology_id, actor.subject)
            directory = store.root_of(ontology_id) / 'mappings'
            rows = []
            for item in directory.glob('map_*.json'):
                record = mapping_record(store, actor, ontology_id, item.stem)
                if record.get('removed'):
                    continue
                row = summary(record)
                if mode and row['mode'] != mode:
                    continue
                if object_digest and row['object_digest'] != object_digest:
                    continue
                rows.append(row)
            return store.page(sorted(rows, key=lambda row: row['created_at'], reverse=True), offset, limit)

    @router.get(f"{path}/diff")
    def diff(ontology_id: str, request: Request, left: str, right: str):
        with operation(request) as (store, actor):
            return differences(mapping_record(store, actor, ontology_id, left),
                               mapping_record(store, actor, ontology_id, right))

    @router.get(path + '/{mapping_id}')
    def detail(ontology_id: str, mapping_id: str, request: Request):
        with operation(request) as (store, actor):
            row = mapping_record(store, actor, ontology_id, mapping_id)
            keys = ('status', 'created_at', 'note', 'revision')
            events = [{key: event[key] for key in keys} for event in row['events']]
            return dict(summary(row), edits=row['edits'], effective_edits=row.get('effective_edits', row['edits']),
                        binding_extension=row.get('binding_extension'), events=events)

    @router.post(path + '/{mapping_id}/status')
    def status(ontology_id: str, mapping_id: str, request: Request, body: StatusEvent):
        with operation(request) as (store, actor):
            return change_status(store, actor, ontology_id, mapping_id, body)

    @router.get(path + '/{mapping_id}/content')
    def content(ontology_id: str, mapping_id: str, request: Request):
        with operation(request) as (store, actor):
            row = mapping_record(store, actor, ontology_id, mapping_id)
            return Response(canonical(row['mapping']), media_type='application/json',
                            headers={'X-Package-Digest': row['content_digest']})
