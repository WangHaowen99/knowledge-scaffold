"""Hub contracts exercised with synthetic users, packages and ephemeral credentials."""
import hashlib
import base64
import hmac
import io
import json
import secrets
import time
import zipfile
from datetime import timedelta
from unittest.mock import patch

import pytest
import yaml
from fastapi.testclient import TestClient

from hub.package_contract import PackageError
from hub.package_store import PackageStore, now, request_key, snapshot_version
from hub.package_contract import PublishBody
from hub.storage import HubError, Store, write_json
from hub.user_auth import Identity


def archive(version='0.1.1', mapping=None, changes=None, manifest_changes=None):
    """Entirely synthetic package, including its object/table/field identifiers."""
    manifest = dict(kind='ontology-package', schema_version='0.1', id='ontology_demo',
                    version=version, name='knowledge_package_demo', description='Synthetic package')
    manifest.update(manifest_changes or {})
    files = {'manifest.yaml': yaml.safe_dump(manifest), 'objects/index.md': '# Synthetic index',
             'operations/index.md': '# Synthetic index', 'objects/object_demo.md': '# Synthetic object',
             'scripts/demo.py': '# Synthetic script\n'}
    if mapping is not None:
        files['mappings/object-data-mappings.json'] = json.dumps(mapping)
    files.update(changes or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, value in files.items():
            # Fixed synthetic metadata keeps repeated archives byte-identical.
            info = zipfile.ZipInfo('ontology_demo/' + name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, value)
    return out.getvalue()


def mapping():
    return {'schema_version': '0.1', 'objects': {'object_demo': {
        'resource': 'table_demo', 'fields': {'field_demo': {'source': 'field_demo'}},
        'primary_key': ['field_demo']}}}


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def store(tmp_path):
    return PackageStore(Store(tmp_path / 'hub'))


def publish(store, data=None, request_id='request_demo', identity=None, **extra):
    identity = identity or Identity('synthetic-owner', 'consumer')
    data = archive() if data is None else data
    payload = dict(request_id=request_id, ontology_id='ontology_demo', change_type='external_import',
                   input_digest=sha(data), version='0.1.1', **extra)
    result, _ = store.reserve(payload, identity)
    store.upload(request_id, identity, io.BytesIO(data), sha(data))
    return store.commit(request_id, identity)


def derived(store, base, request_id='derived_demo', kind='release'):
    actor = Identity('synthetic-owner', 'evaluation')
    payload = dict(request_id=request_id, ontology_id='ontology_demo',
                   change_type='mapping_update', input_digest='a' * 64, kind=kind,
                   base_release_id=base['release_id'], base_digest=base['package_digest'])
    original = PublishBody.model_validate(payload).model_dump()
    occupied = {item['version'] for item in store.requests()}
    version = snapshot_version(base['version'], occupied) if kind == 'evaluation_snapshot' else next(
        f'0.1.{n}' for n in range(2, 100) if f'0.1.{n}' not in occupied)
    key = request_key(actor.subject, actor.service, request_id)
    store.save(dict(original, version=version, release_id=key[:32], input=original,
                    internal_request_id=key, owner_subject=actor.subject, source_service=actor.service,
                    creator_identity=dict(issuer=actor.issuer, sub=actor.sub), creator=dict(issuer=actor.issuer, sub=actor.sub),
                    status='pending', created_at=now().isoformat(), expires_at=(now()+timedelta(hours=1)).isoformat()))
    result, created = store.reserve(payload, actor)
    assert not created
    return actor, result, payload


def test_graph_import_edits_bind_input_columns_instead_of_graph_properties(store):
    from hub.mappings import Publication, checksum, register_mapping, differences, mapping_record
    from hub.mapping_definition import definitions
    doc = '# 字段\n| key | 主键 |\n| --- | --- |\n| field_demo | 是 |\n'
    base = publish(store, archive(changes={'objects/object_demo.md': doc}))
    definition = checksum(definitions({'objects/object_demo.md': doc.encode()}))
    actor = Identity('synthetic-owner', 'evaluation')

    def submit(table, column='input_key', mode='graph', parent=None, effective=None):
        value = mapping()
        obj = value['objects']['object_demo']
        obj.update(resource='object_demo', policy=dict(read_only=True), sources=[dict(role='primary', resource=table,
                   fields=dict(field_demo=dict(source_column=column)))])
        obj['fields']['field_demo'].update(source_column='input_key')
        trial = dict(check_id='demo', state='passed', checked_at=time.time(), revision=2, data_source_id='demo',
                     source_revision=1, content_digest=checksum(value), effective_digest=checksum(value),
                     object_digest=definition, objects=1, passed=1, target_ref='synthetic', adapter_revision='neo4j_1')
        body = Publication(request_id=table, base_release_id=base['release_id'], base_digest=base['package_digest'],
            mode=mode, object_digest=definition, mapping=value, evidence=trial, edits=[
                dict(op='set_resource', object='object_demo', field='', table=table),
                dict(op='set_column', object='object_demo', field='field_demo', table=table, column='input_key')])
        if parent:
            body = Publication(**{**body.model_dump(), 'request_id': 'reset', 'parent_mapping_id': parent['mapping_id'],
                'edits': [dict(op='reset_field', object='object_demo', field='field_demo')], 'effective_edits': effective})
        result = register_mapping(store, actor, 'ontology_demo', body)
        return mapping_record(store, actor, 'ontology_demo', result['mapping_id'])

    first = submit('first')
    assert differences(first, submit('second'))['changes'] == [
        dict(object='object_demo', kind='input_resource', before='first', after='second')]
    with pytest.raises(PackageError, match='Edit history'):
        submit('first', parent=first, effective=first['edits'])
    reset = submit('first', parent=first, effective=first['edits'][:1])
    assert reset['edits'][0]['op'] == 'reset_field'
    assert reset['effective_edits'] == first['edits'][:1]
    with pytest.raises(PackageError):
        submit('conflict', 'another_column')
    with pytest.raises(PackageError):
        submit('wrong_mode', mode='sql')


def test_mapping_definition_rejects_guessed_keys_and_tracks_relationships():
    from hub.mapping_definition import definitions
    doc = '# 字段\n| key | 必填 |\n|---|---|\n| name | 是 |\n| code | 是 |\n'
    relation = '# 关系\n| 关系 | 目标 | 说明 | 源关联字段 | 目标关联字段 |\n|---|---|---|---|---|\n| link | device | note | code | name |\n'
    def parse(text):
        return definitions({'objects/device.md': text.encode(), 'mappings/object-data-mappings.json':
                            b'{"objects":[{"object_key":"device","primary_key":["name"]}]}'})
    assert parse(doc)['objects']['device']['primary_key'] == []
    with pytest.raises(ValueError, match='invalid_key'):
        parse(doc.replace('必填', '主键'))
    assert parse(doc + relation) == parse(doc + relation.replace('note', 'updated'))
    assert parse(doc + relation) != parse(doc + relation.replace('code', 'name'))


def test_mapping_family_numbers_and_conflicts(store):
    from hub.mappings import Publication, checksum, register_mapping, differences
    from hub.mapping_definition import definitions
    doc = '# 字段\n| key | 主键 |\n| --- | --- |\n| field_demo | 是 |\n'
    base = publish(store, archive(changes={'objects/object_demo.md': doc}))
    definition = checksum(definitions({'objects/object_demo.md': doc.encode()}))
    actor = Identity('synthetic-owner', 'evaluation')
    value = mapping()
    value['objects']['object_demo']['policy'] = dict(read_only=True)
    evidence = dict(check_id='demo', state='passed', checked_at=time.time(), revision=1,
                    data_source_id='demo', source_revision=1, content_digest=checksum(value), effective_digest=checksum(value),
                    object_digest=definition, objects=1, passed=1, target_ref='synthetic', adapter_revision='demo_1')

    def submit(request_id, family_id, name):
        body = Publication(request_id=request_id, family_id=family_id, family_name=name,
                           base_release_id=base['release_id'], base_digest=base['package_digest'],
                           mode='sql', object_digest=definition, mapping=value, evidence=evidence)
        return register_mapping(store, actor, 'ontology_demo', body)

    first = submit('first', 'one', 'First')
    assert submit('first', 'one', 'First') == first
    second = submit('second', 'two', 'Second')
    assert first['version_label'] == second['version_label'] == 'V1.0'
    third = submit('third', 'one', 'First')
    assert third['version_label'] == 'V1.1'
    with pytest.raises(PackageError):
        submit('duplicate', 'three', ' first ')
    with pytest.raises(PackageError):
        differences(first, second)
    from hub.mappings import FamilyDetails, rename_family, mapping_record
    details = FamilyDetails(name='Renamed', description='Updated', previous_name='First', previous_description='')
    rename_family(store, actor, 'ontology_demo', 'one', details)
    rename_family(store, actor, 'ontology_demo', 'one', details)
    renamed = mapping_record(store, actor, 'ontology_demo', first['mapping_id'])
    assert renamed['family_name'] == 'Renamed' and renamed['content_digest'] == first['content_digest']
    assert submit('fourth', 'one', 'Renamed')['version_label'] == 'V1.2'
    with pytest.raises(PackageError):
        rename_family(store, actor, 'ontology_demo', 'one', details.model_copy(update={'name': 'Second'}))
    from hub.mappings import FamilyRemoval, remove_family
    consumer = Identity(actor.subject, 'consumer')
    versions = [first, third, submit('fourth', 'one', 'Renamed')]
    body = FamilyRemoval(mapping_ids=[version['mapping_id'] for version in versions])
    with pytest.raises(PackageError):
        remove_family(store, actor, 'ontology_demo', 'one', body)
    with pytest.raises(PackageError):
        remove_family(store, consumer, 'ontology_demo', 'one', FamilyRemoval(mapping_ids=[first['mapping_id']], confirm=True))
    assert remove_family(store, consumer, 'ontology_demo', 'one', body)['active'] == 3
    body.confirm = True
    assert remove_family(store, consumer, 'ontology_demo', 'one', body)['removed']
    assert remove_family(store, consumer, 'ontology_demo', 'one', body)['active'] == 0
    assert all(mapping_record(store, actor, 'ontology_demo', key)['status'] == 'withdrawn' for key in body.mapping_ids)
    assert mapping_record(store, actor, 'ontology_demo', second['mapping_id'])['status'] == 'tested'
    with pytest.raises(PackageError):
        submit('stale', 'one', 'Renamed')
    assert submit('recreated', 'new', 'Renamed')['version_label'] == 'V1.0'


def test_mapping_publication_keeps_original_release_and_requires_matching_evidence(store, monkeypatch):
    from hub.mappings import Publication, StatusEvent, change_status, checksum, mapping_record, register_mapping
    from hub.mapping_definition import definitions
    doc = '# 字段\n| key | 主键 |\n| --- | --- |\n| field_demo | 是 |\n'
    base = publish(store, archive(changes={'objects/object_demo.md': doc}))
    definition = checksum(definitions({'objects/object_demo.md': doc.encode()}))
    actor = Identity('synthetic-owner', 'evaluation')
    value = mapping()
    value['objects']['object_demo']['policy'] = dict(read_only=True)
    evidence = dict(check_id='demo', state='passed', checked_at=time.time(), revision=2,
                    data_source_id='demo', source_revision=1, content_digest=checksum(value), effective_digest=checksum(value),
                    object_digest=definition, objects=1, passed=1, target_ref='synthetic', adapter_revision='demo_1')
    body = Publication(request_id='first',base_release_id=base['release_id'],base_digest=base['package_digest'],
                       mode='sql',object_digest=definition,mapping=value,evidence=evidence)
    result = register_mapping(store, actor, 'ontology_demo', body)
    from types import SimpleNamespace
    from hub.mappings import runtime_status, differences
    from hub.mapping_extension import effective_digest
    service = secrets.token_hex(24)
    monkeypatch.setenv('HUB_CONSUMER_SERVICE_TOKEN', service)
    request = SimpleNamespace(headers={'x-hub-service-token': service})
    def available(row, identity):
        return runtime_status(store.io, request, 'ontology_demo', row['mapping_id'], identity)
    assert available(result, result['content_digest']) == {'available': True}
    rule = dict(operation_id='read_items', parameters=dict(item=dict(field='field_demo')), items_path='rows')
    extension = dict(version='api-v1', objects=dict(object_demo=rule))
    effective = effective_digest('api', checksum(value), extension, value)
    api_body = body.model_copy(update=dict(mode='api', request_id='api_demo', binding_extension=extension,
        evidence=body.evidence.model_copy(update=dict(effective_digest=effective))))
    api_result = register_mapping(store, actor, 'ontology_demo', api_body)
    assert available(api_result, checksum(value)) == {'available': False}
    assert available(api_result, effective) == {'available': True}
    assert differences(*[mapping_record(store, actor, 'ontology_demo', row['mapping_id']) for row in (result, api_result)])['changes'] == [
        dict(object='object_demo', kind='operation', before=None, after=rule)]
    with pytest.raises(PackageError):
        register_mapping(store, actor, 'ontology_demo', api_body.model_copy(update=dict(request_id='invalid_api',
            binding_extension=dict(extension, extra='invalid'))))
    assert result['status'] == 'tested'
    assert register_mapping(store, actor, 'ontology_demo', body) == result
    assert mapping_record(store, actor, 'ontology_demo', result['mapping_id'])['mapping'] == value
    assert len(list(store.committed('ontology_demo'))) == 1
    with pytest.raises(PackageError):
        register_mapping(store, actor, 'ontology_demo', body.model_copy(update={'note': 'changed'}))
    with pytest.raises(PackageError):
        expired = body.evidence.model_copy(update={'checked_at': time.time() - 700})
        register_mapping(store, actor, 'ontology_demo', body.model_copy(update={'request_id': 'second','evidence': expired}))
    with pytest.raises(ValueError):
        Publication.model_validate(dict(body.model_dump(), evidence=dict(evidence, connection={})))
    with pytest.raises(PackageError):
        mapping_record(store, Identity('other', 'consumer'), 'ontology_demo', result['mapping_id'])
    with pytest.raises(PackageError, match='definition'):
        register_mapping(store, actor, 'ontology_demo', body.model_copy(update={'request_id':'wrong', 'object_digest':checksum({})}))
    args = store, actor, 'ontology_demo', result['mapping_id']
    event = StatusEvent(status='verified', evidence=dict(run_id='run', snapshot_id='snap', receipt_ref='receipt',
        release_id=base['release_id'], content_digest=checksum(value), effective_digest=checksum(value),
        object_digest=definition, purpose='business', execution_kind='qa', target_ref='synthetic',
        source_revision=1, adapter_revision='demo_1', mapping_used=True, covered_objects=['object_demo']))
    assert change_status(*args, event)['status'] == 'verified'
    assert change_status(*args, event)['revision'] == 2
    with pytest.raises(PackageError, match='Evaluation service required'):
        change_status(store, Identity('synthetic-owner', 'consumer'), *args[2:], StatusEvent(status='withdrawn', note='test'))
    assert change_status(*args, StatusEvent(status='withdrawn', note='test'))['revision'] == 3
    assert available(result, result['content_digest']) == {'available': False}
    with pytest.raises(PackageError, match='withdrawn'):
        change_status(*args, event)
    assert mapping_record(*args)['mapping'] == value


def test_verified_uses_business_object_names_and_preserves_relation_endpoints(store):
    from hub.mappings import Publication, StatusEvent, change_status, checksum, register_mapping
    from hub.mapping_definition import definitions, definition_parts
    doc = ('# 字段\n| key | 主键 |\n| --- | --- |\n| field_demo | 是 |\n| parent | 否 |\n'
           '# 关系\n| 关系 | 目标 | 源关联字段 | 目标关联字段 |\n|---|---|---|---|\n| 属于 | 示例 | parent | field_demo |\n')
    docs = {'objects/示例.md': doc.encode()}
    base = publish(store, archive(changes=docs))
    business, relations = definition_parts(definitions({**docs, 'objects/object_demo.md': b'# Synthetic object'})['objects'])
    actor = Identity('synthetic-owner', 'evaluation')
    value = mapping()
    obj = value['objects']['示例'] = value['objects'].pop('object_demo')
    obj['policy'] = dict(read_only=True)

    def submit(edits):
        trial = dict(check_id='demo', state='passed', checked_at=time.time(), revision=2, data_source_id='demo',
                     source_revision=1, content_digest=checksum(value), effective_digest=checksum(value),
                     object_digest=checksum(business), objects=1, passed=1, target_ref='synthetic', adapter_revision='demo_1')
        body = Publication(request_id='first', base_release_id=base['release_id'], base_digest=base['package_digest'],
                           mode='sql', object_digest=checksum(business), relation_digest=checksum(relations),
                           mapping=value, evidence=trial, edits=edits)
        return register_mapping(store, actor, 'ontology_demo', body)

    with pytest.raises(PackageError, match='Invalid read-only mapping'):
        submit([dict(op='exclude_field', object='示例', field='parent', reason='synthetic')])
    obj['fields']['parent'] = dict(source='parent')
    result = submit([])
    event = StatusEvent(status='verified', evidence=dict(run_id='run', snapshot_id='snap', receipt_ref='receipt',
        release_id=base['release_id'], content_digest=checksum(value), effective_digest=checksum(value),
        object_digest=checksum(business), purpose='business', execution_kind='qa', target_ref='synthetic',
        source_revision=1, adapter_revision='demo_1', mapping_used=True, covered_objects=['示例']))
    assert change_status(store, actor, 'ontology_demo', result['mapping_id'], event)['status'] == 'verified'


def test_retirement_blocks_new_derived_writes_but_preserves_retries(store, monkeypatch):
    base = publish(store)
    actor, result, payload = derived(store, base)
    assert store.reserve(payload, actor) == (result, False)
    for kind in ('release', 'evaluation_snapshot'):
        with pytest.raises(PackageError) as exc:
            store.reserve(dict(payload, request_id='new_' + kind, kind=kind), actor)
        assert exc.value.code == 'publication_retired'


def test_external_without_project_and_cross_service_owner_access(store):
    original = archive()
    result = publish(store, original)
    assert store.release(result['ontology_id'], result['release_id'], 'synthetic-owner')[1].read_bytes() == original
    assert result['ontology_id'] == 'ontology_demo'
    assert store.packages('synthetic-owner')['items'][0]['ontology_id'] == 'ontology_demo'
    assert not (store.root / 'projects').exists()
    assert 'project_id' not in json.dumps(result) and 'owner_subject' not in result
    assert store.packages('synthetic-owner')['total'] == 1
    assert store.packages('synthetic-other')['total'] == 0
    with pytest.raises(PackageError, match='not found'):
        store.release(result['ontology_id'], result['release_id'], 'synthetic-other')


def test_mapping_updates_are_new_versions_and_snapshots_are_separate(store):
    base = publish(store)
    actor, result, _ = derived(store, base, kind='evaluation_snapshot')
    data = archive(result['version'], mapping())
    store.upload(result['request_id'], actor, io.BytesIO(data), sha(data))
    receipt = store.commit(result['request_id'], actor)
    assert receipt['version'] == '0.1.1-eval.1' and receipt['base_digest'] == base['package_digest']
    assert store.listing(base['ontology_id'], actor.subject)['total'] == 1
    assert store.listing(base['ontology_id'], actor.subject, 'evaluation_snapshot')['total'] == 1
    assert store.release(base['ontology_id'], base['release_id'], actor.subject)[0] == base


def test_snapshots_are_named_after_their_base_and_leave_formal_versions_alone(store):
    base = publish(store)
    assert derived(store, base, 'snapshot_two', 'evaluation_snapshot')[1]['version'] == '0.1.1-eval.1'
    assert derived(store, base, 'snapshot_three', 'evaluation_snapshot')[1]['version'] == '0.1.1-eval.2'
    # Snapshots no longer take numbers from the formal 0.1.N sequence.
    assert derived(store, base, 'formal_next')[1]['version'] == '0.1.2'


def test_snapshot_version_rules():
    from hub.package_store import snapshot_version
    assert snapshot_version('0.1.10', {'0.1.10', '0.1.11'}) == '0.1.10-eval.1'
    assert snapshot_version('0.1.10', {'0.1.10-eval.1', '0.1.10-eval.2', '0.1.7-eval.5'}) == '0.1.10-eval.3'
    assert snapshot_version('0.1.10-eval.2', {'0.1.10-eval.2'}) == '0.1.10-eval.3'
    assert snapshot_version('', set()) == '0.1.0-eval.1'


@pytest.mark.parametrize('changes,manifest_changes', [
    ({'scripts/demo.py': '# Changed content'}, None),
    ({'objects/object_demo.md': '# Changed object'}, None),
    ({'operations/new.md': '# Added operation'}, None),
    ({'objects/index.md': '# Changed unrelated index'}, None),
    (None, {'description': 'Changed metadata'}),
    (None, {'unknown': 'extra'}),
])
def test_mapping_cannot_modify_body_or_unrelated_metadata(store, changes, manifest_changes):
    base = publish(store)
    actor, result, _ = derived(store, base)
    data = archive(result['version'], mapping(), changes, manifest_changes)
    with pytest.raises(PackageError, match='knowledge content'):
        store.upload(result['request_id'], actor, io.BytesIO(data), sha(data))
    assert store.listing(base['ontology_id'], actor.subject)['total'] == 1


def test_duplicate_keys_unknown_objects_and_runtime_bindings_are_rejected(store):
    base = publish(store)
    actor, result, _ = derived(store, base)
    invalid = mapping()
    invalid['objects']['object_demo']['password'] = 'synthetic-invalid-password'
    for data in (archive(result['version'], invalid),
                 archive(result['version'], mapping(), {'manifest.yaml': 'id: a\nid: b\n'}),
                 archive(result['version'], {'schema_version': '0.1', 'objects': {'missing': {}}})):
        with pytest.raises(PackageError):
            store.upload(result['request_id'], actor, io.BytesIO(data), sha(data))


def test_idempotency_and_version_collision(store):
    first = publish(store)
    assert publish(store) == first
    with pytest.raises(PackageError, match='inputs changed'):
        publish(store, archive(changes={'objects/object_demo.md': 'Other synthetic input'}))
    duplicate = publish(store, request_id='different_request')
    assert duplicate['existing'] and duplicate['release_id'] == first['release_id']
    with pytest.raises(PackageError, match='version conflict'):
        publish(store, archive(changes={'scripts/demo.py': '# Changed synthetic script'}), request_id='conflict')
    assert store.packages('synthetic-owner')['total'] == 1


def test_durable_reservation_recovers_metadata_without_new_package(store, monkeypatch):
    actor = Identity('synthetic-owner', 'consumer')
    body = dict(request_id='request_demo', change_type='external_import', ontology_id='ontology_demo',
                version='0.1.8', input_digest='a' * 64)
    result, created = store.reserve(body, actor)
    assert created
    store.recover_all()
    repeated, created = store.reserve(body, actor)
    assert not created and repeated == result and len(store.requests()) == 1
    assert not (store.root_of(result['ontology_id']) / 'metadata.json').exists()
    assert store.packages(actor.subject)['total'] == 0


def test_git_failure_never_exposes_version_and_recovery_completes_only_commit(store, monkeypatch):
    actor = Identity('synthetic-owner', 'consumer')
    data = archive()
    body = dict(request_id='request_demo', change_type='external_import', ontology_id='ontology_demo',
                version='0.1.1', input_digest=sha(data))
    result, _ = store.reserve(body, actor)
    store.upload(body['request_id'], actor, io.BytesIO(data), sha(data))
    store.recover_all()
    assert store.packages(actor.subject)['total'] == 0
    actual_git = store.io.git
    def fail_commit(root, *args):
        if args[0] == 'commit':
            raise HubError('Synthetic Git failure', 503)
        return actual_git(root, *args)
    with monkeypatch.context() as m:
        m.setattr(store.io, 'git', fail_commit)
        with pytest.raises(HubError):
            store.commit(body['request_id'], actor)
        assert store.packages(actor.subject)['total'] == 0
    store.io.recover_all()
    assert store.commit(body['request_id'], actor)['status'] == 'committed'
    assert store.packages(actor.subject)['total'] == 1


def test_expired_upload_not_published_and_version_not_reused(store):
    base = publish(store)
    actor, reserved, _ = derived(store, base)
    data = archive(reserved['version'], mapping())
    store.upload(reserved['request_id'], actor, io.BytesIO(data), sha(data))
    row = store.get_request(reserved['request_id'], actor)
    row['expires_at'] = (now() - timedelta(seconds=1)).isoformat()
    store.save(row)
    store.recover_all()
    assert store.get_request(reserved['request_id'], actor)['status'] == 'expired'
    assert not (store.pending(row) / 'package.zip').exists()
    with pytest.raises(PackageError) as exc:
        store.commit(reserved['request_id'], actor)
    assert exc.value.status == 410
    assert derived(store, base, 'another_request')[1]['version'] == '0.1.3'


def test_backup_restore_and_project_deletion_do_not_erase_independent_package(store, tmp_path):
    from hub.backup import backup, restore
    result = publish(store)
    snapshot = backup(store.root, tmp_path / 'backup')
    deletion = tmp_path / 'deletions'
    deletion.mkdir()
    write_json(deletion / (result['ontology_id'] + '.json'), {'deleted': True})
    restored = restore(snapshot, tmp_path / 'restored', deletion)
    other = PackageStore(Store(restored))
    assert other.release(result['ontology_id'], result['release_id'], 'synthetic-owner')[0] == result


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv('HUB_DATA_DIR', str(tmp_path))
    from hub import main
    monkeypatch.setattr(main, 'store', Store(tmp_path))
    headers = {}
    for service in ('modeling', 'evaluation', 'consumer'):
        secret = secrets.token_urlsafe(32)
        variable = 'HUB_SERVICE_TOKEN' if service == 'modeling' else 'HUB_' + service.upper() + '_SERVICE_TOKEN'
        monkeypatch.setenv(variable, secret)
        headers[service] = {'Authorization': 'Bearer synthetic-access', 'X-Hub-Service-Token': secret}
    monkeypatch.setenv('HUB_AUTH_URL', 'https://service.example.net')
    with TestClient(main.app) as client:
        yield client, headers


def userinfo(subject='operator_a'):
    return io.BytesIO(json.dumps({'sub': subject}).encode())


@pytest.mark.parametrize('problem', ['numeric_schema', 'document_id', 'unknown_property', 'invalid_source', 'invalid_zip'])
def test_upload_validation_returns_safe_repair_guidance(api, problem):
    """Synthetic malformed packages must yield actionable, non-disclosing errors."""
    client, headers = api
    value = mapping()
    source = {'role': 'primary', 'resource': 'table_demo', 'fields': {}}
    value['objects']['object_demo']['sources'] = [source]
    manifest_changes = {}
    if problem == 'numeric_schema':
        manifest_changes['schema_version'] = 0.1
    elif problem == 'invalid_source':
        value['objects']['object_demo']['sources'] = ['synthetic-private-value']
    else:
        source['document_id' if problem == 'document_id' else 'synthetic-private-key'] = 'synthetic-private-value'
    data = archive(mapping=value, manifest_changes=manifest_changes)
    if problem == 'invalid_zip':
        data = b'synthetic invalid archive'
    payload = dict(request_id='request_demo', ontology_id='ontology_demo', change_type='external_import',
                   version='0.1.1', input_digest=sha(data))
    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo()):
        assert client.post('/api/package-publish-requests', headers=headers['consumer'], json=payload).status_code == 201
        response = client.put('/api/package-publish-requests/request_demo/content',
                              headers={**headers['consumer'], 'X-Package-Digest': sha(data)},
                              files={'file': ('demo.zip', data)})
    assert response.status_code == 400
    error = response.json()
    assert error['code'] == 'invalid_package'
    assert error['phase'] == 'validation' and error['retryable'] is False
    message = error['message']
    assert 'synthetic-private' not in message
    assert 'object_demo' not in message and 'table_demo' not in message
    if problem == 'invalid_zip':
        assert 'Invalid ZIP archive' in message and 're-export' in message
    elif problem == 'numeric_schema':
        assert 'manifest.yaml: schema_version' in message
        assert 'schema_version: "0.1"' in message and 'Quote' in message
    else:
        assert 'mappings/object-data-mappings.json: objects entry #1, sources[0]' in message
        assert 'role, resource and fields' in message
        if problem == 'document_id':
            assert 'Remove document_id' in message


def delegated(secret, method, path, delegation_id='mcp-synthetic', ontology_id='ontology_demo',
              subject='operator_a', nonce='synthetic-nonce'):
    import time
    now_value = time.time()
    value = dict(v=1, method=method, path=path, delegation_id=delegation_id,
                 ontology_id=ontology_id, issuer='https://service.example.net', sub=subject,
                 nonce=nonce, iat=now_value, exp=now_value + 300)
    encoded = base64.urlsafe_b64encode(json.dumps(value, separators=(',', ':')).encode()).decode().rstrip('=')
    signature = hmac.new(secret.encode(), b'hub-delegation-v1.' + encoded.encode(), hashlib.sha256).hexdigest()
    return encoded + '.' + signature


def test_modeling_publication_delegation_is_targeted_revocable_and_single_use(api):
    client, headers = api
    secret = headers['modeling']['X-Hub-Service-Token']
    direct = headers['modeling']
    body = {'delegation_id': 'mcp-synthetic', 'ontology_id': 'ontology_demo'}
    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo()):
        assert client.post('/api/package-delegations', headers=direct, json=body).status_code == 200
    path = '/api/package-publish-requests'
    payload = dict(request_id='delegated_demo', ontology_id='ontology_demo',
                   change_type='modeling_content', input_digest='a' * 64)
    value = delegated(secret, 'POST', path)
    delegated_headers = {'X-Hub-Service-Token': secret, 'X-Hub-Delegation': value}
    response = client.post(path, headers=delegated_headers, json=payload)
    assert response.status_code == 201, response.text
    assert client.post(path, headers=delegated_headers, json=payload).status_code == 409
    wrong = delegated(secret, 'POST', path, ontology_id='ontology_other', nonce='other-nonce')
    assert client.post(path, headers={'X-Hub-Service-Token': secret, 'X-Hub-Delegation': wrong},
                       json=payload).status_code == 401
    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo()):
        assert client.delete('/api/package-delegations/mcp-synthetic', headers=direct).status_code == 200
    after = delegated(secret, 'POST', path, nonce='after-revoke')
    assert client.post(path, headers={'X-Hub-Service-Token': secret, 'X-Hub-Delegation': after},
                       json=payload).status_code == 401


def test_service_identity_separation_with_shared_modeling_credential(api, monkeypatch):
    client, headers = api
    from hub import main
    for service in ('modeling', 'evaluation', 'consumer'):
        assert client.delete('/api/internal/projects/project_alpha/artifacts', headers=headers[service]).status_code == 404
    monkeypatch.setenv('HUB_EVALUATION_SERVICE_TOKEN', headers['modeling']['X-Hub-Service-Token'])
    assert client.get('/api/packages', headers=headers['modeling']).status_code == 503


def test_http_contract_with_real_authorization_boundary(api):
    client, headers = api
    data = archive()
    payload = dict(request_id='request_demo', ontology_id='ontology_demo', change_type='external_import',
                   version='0.1.1', input_digest=sha(data))
    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo()):
        result = client.post('/api/package-publish-requests', headers=headers['consumer'], json=payload)
        assert result.status_code == 201, result.text
        receipt = result.json()
        creator = dict(issuer='https://service.example.net', sub='operator_a')
        assert receipt['creator'] == creator
        assert client.post('/api/package-publish-requests', headers=headers['consumer'],
                           json={**payload, 'creator': creator}).status_code == 422
        assert client.post('/api/package-publish-requests', headers=headers['consumer'], json=payload).status_code == 200
        assert client.put('/api/package-publish-requests/request_demo/content', headers={
            **headers['consumer'], 'X-Package-Digest': sha(data)}, files={'file': ('demo.zip', data)}).status_code == 200
        assert client.post('/api/package-publish-requests/request_demo/commit', headers=headers['consumer']).status_code == 200
        url = f'/api/packages/{receipt["ontology_id"]}/releases/{receipt["release_id"]}/package'
        for service in headers:
            package_url = '/api/packages/ontology_demo'
            assert client.get('/api/packages', headers=headers[service]).json()['items'][0]['creator'] == creator
            assert client.get(package_url, headers=headers[service]).json()['creator'] == creator
            assert client.get(f'{package_url}/releases', headers=headers[service]).json()['items'][0]['creator'] == creator
            assert client.get(f"{package_url}/releases/{receipt['release_id']}",
                              headers=headers[service]).json()['creator'] == creator
            response = client.get(url, headers=headers[service])
            assert response.status_code == 200 and response.content == data
            assert response.headers['x-package-digest'] == sha(data)
            assert int(response.headers['content-length']) == len(data)
        assert client.get('/api/package-publish-requests/request_demo', headers=headers['modeling']).status_code == 404
        assert client.post('/api/package-publish-requests', headers=headers['evaluation'], json=payload).status_code == 403
        assert client.post('/api/package-publish-requests', headers=headers['consumer'], json={**payload, 'project_id': 'project_alpha'}).status_code == 422
    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo('operator_b')):
        assert client.get(url, headers=headers['consumer']).status_code == 404
    with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=TimeoutError):
        assert client.get('/api/packages', headers=headers['consumer']).status_code == 503
    assert client.get('/api/packages', headers={'X-Hub-Service-Token': headers['consumer']['X-Hub-Service-Token']}).status_code == 401


def test_revocation_and_redirects_fail_closed_without_project_callback(api, monkeypatch):
    import urllib.error
    client, headers = api
    monkeypatch.setenv('HUB_DEV_ALLOW_UNAUTH', '1')
    monkeypatch.setenv('ONTO_AUTHZ_URL', '')
    for upstream, expected in ((401, 401), (403, 401), (302, 503), (500, 503)):
        with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=urllib.error.HTTPError(
                'https://service.example.net/userinfo', upstream, 'synthetic failure', {}, None)):
            assert client.get('/api/packages', headers=headers['modeling']).status_code == expected
    with patch('hub.user_auth.urllib.request.OpenerDirector.open', return_value=io.BytesIO(
            json.dumps({'sub': 'operator_a', 'password_change_required': True}).encode())):
        assert client.get('/api/packages', headers=headers['modeling']).status_code == 403


def test_concurrent_reservations_have_distinct_versions(store):
    from concurrent.futures import ThreadPoolExecutor
    base = publish(store)
    def reserve(number):
        with store.io.lock():
            return store.reserve(dict(request_id=f'request_{number}', ontology_id=base['ontology_id'],
                change_type='modeling_content', input_digest='a' * 64, base_release_id=base['release_id'],
                base_digest=base['package_digest']), Identity('synthetic-owner', 'modeling'))[0]['version']
    with ThreadPoolExecutor(max_workers=4) as workers:
        versions = list(workers.map(reserve, range(8)))
    assert len(set(versions)) == 8
    assert set(versions) == {f'0.1.{n}' for n in range(2, 10)}


def test_wrong_base_and_overwrite_of_committed_zip_are_rejected(store):
    base = publish(store)
    actor = Identity('synthetic-owner', 'modeling')
    payload = dict(change_type='modeling_content', input_digest='a' * 64, ontology_id=base['ontology_id'],
                   base_release_id=base['release_id'], base_digest=base['package_digest'])
    with pytest.raises(PackageError, match='digest mismatch'):
        store.reserve({**payload, 'request_id': 'wrong_base', 'base_digest': '0' * 64}, actor)
    with pytest.raises(PackageError, match='not found'):
        store.reserve({**payload, 'request_id': 'cross_package', 'ontology_id': 'ontology_other'}, actor)
    changed = archive(changes={'scripts/demo.py': '# Altered synthetic script'})
    with pytest.raises(PackageError, match='content changed'):
        store.upload('request_demo', Identity('synthetic-owner', 'consumer'), io.BytesIO(changed), sha(changed))


def test_pending_archive_validation_rejects_duplicate_paths_and_mismatched_index(store):
    data = archive(changes={'objects/index.md': '[missing](missing.md)'})
    with pytest.raises(PackageError, match='Local Markdown link target is absent'):
        publish(store, data)
    with pytest.raises(PackageError, match='inputs changed'):
        publish(store, archive())
    assert store.packages('synthetic-owner')['total'] == 0


def test_solver_package_mapping_preserves_solver_files_and_manifest(store):
    manifest = {'schema_version': '0.2', 'solver_layout': 'operation-centric.v1',
                'capabilities': {'decision_models': []}}
    files = {'operations/solver_demo.model.yaml': 'id: solver_demo\n'}
    base = publish(store, archive(manifest_changes=manifest, changes=files))
    actor, reserved, _ = derived(store, base)
    data = archive(reserved['version'], mapping(), changes=files, manifest_changes=manifest)
    store.upload(reserved['request_id'], actor, io.BytesIO(data), sha(data))
    assert store.commit(reserved['request_id'], actor)['base_digest'] == base['package_digest']
    for number, changed in enumerate(({'operations/solver_demo.model.yaml': 'id: changed_demo\n'},
                                       {'operations/solver_demo.input.schema.json': '{}'})):
        actor, reserved, _ = derived(store, base, f'changed_solver_{number}')
        data = archive(reserved['version'], mapping(), changes={**files, **changed}, manifest_changes=manifest)
        with pytest.raises(PackageError, match='knowledge content'):
            store.upload(reserved['request_id'], actor, io.BytesIO(data), sha(data))
    actor, reserved, _ = derived(store, base, 'changed_capability')
    data = archive(reserved['version'], mapping(), changes=files,
                   manifest_changes={**manifest, 'capabilities': {'decision_models': [{'id': 'changed_demo'}]}})
    with pytest.raises(PackageError, match='knowledge content'):
        store.upload(reserved['request_id'], actor, io.BytesIO(data), sha(data))
