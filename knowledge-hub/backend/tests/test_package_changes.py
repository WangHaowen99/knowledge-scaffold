"""Package change contracts using only synthetic packages and temporary storage."""
import hashlib
import io
import json
import secrets
import urllib.error
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from itertools import count
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

import hub.package_changes as package_changes_module
import hub.package_store as package_store_module
import hub.query_credentials as query_credentials_module
import hub.storage as storage_module
from hub.package_changes import read_change
from hub.package_contract import PackageError
from hub.package_queries import PackageQueries
from hub.package_store import PackageStore
from hub.storage import HubError, read_json, write_json
from hub.user_auth import Identity, subject_id
from test_packages import api, archive, derived, mapping, publish, sha, store, userinfo


ONTOLOGY_ID = 'ontology_demo'
SUBJECT = 'synthetic-owner'
ISSUER = 'https://service.example.net'


def package_archive(version, files):
    """Build a synthetic archive from exact member contents, including binary values."""
    manifest = dict(
        kind='ontology-package', schema_version='0.1', id=ONTOLOGY_ID,
        version=version, name='knowledge_package_demo', description='Synthetic package')
    members = {'manifest.yaml': yaml.safe_dump(manifest, sort_keys=False), **files}
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive_file:
        for name, value in members.items():
            archive_file.writestr(f'{ONTOLOGY_ID}/{name}', value)
    return output.getvalue()


def first_version_files():
    return {
        'objects/index.md': '# Synthetic objects\n',
        'operations/index.md': '# Synthetic operations\n',
        'objects/object_demo.md': '# Synthetic object v1\n',
        'objects/obsolete.md': '# Synthetic obsolete object\n',
        'scripts/demo.py': 'print("synthetic v1")\n',
        'scripts/unchanged.py': 'print("synthetic stable")\n',
    }


def second_version_files():
    files = first_version_files()
    files['objects/object_demo.md'] = '# Synthetic object v2\n'
    files['scripts/demo.py'] = 'print("synthetic v2")\n'
    del files['objects/obsolete.md']
    files['objects/added.md'] = '# Synthetic added object\n'
    return files


def publish_data(package_store, data, version, request_id, identity=None, **extra):
    actor = identity or Identity(SUBJECT, 'consumer')
    payload = dict(
        request_id=request_id, ontology_id=ONTOLOGY_ID, change_type='external_import',
        input_digest=sha(data), version=version, **extra)
    package_store.reserve(payload, actor)
    package_store.upload(request_id, actor, io.BytesIO(data), sha(data))
    return package_store.commit(request_id, actor)


def publish_version(package_store, version, files, request_id, **extra):
    data = package_archive(version, files)
    receipt = publish_data(package_store, data, version, request_id, **extra)
    return receipt, data


def sidecars(package_store, receipt):
    target = package_store.archived(receipt)
    return target, read_json(target / 'change.json'), read_json(target / 'files.json')


@pytest.fixture
def stable_clock(monkeypatch):
    ticks = count()
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(
        package_store_module, 'now',
        lambda: start + timedelta(microseconds=next(ticks)))


@pytest.fixture
def metadata_api(api, monkeypatch):
    client, service_headers = api
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv('HUB_METADATA_QUERY_SERVICE_TOKEN', token)
    monkeypatch.setenv('HUB_AUTH_ISSUER', ISSUER)
    headers = {
        'Authorization': service_headers['consumer']['Authorization'],
        'X-Hub-Service-Token': token,
    }
    with patch('hub.user_auth.urllib.request.OpenerDirector.open',
               side_effect=lambda *args, **kwargs: userinfo()):
        yield client, service_headers, headers


def api_publish(data, request_id, version, **extra):
    from hub import main
    actor = Identity(subject_id(ISSUER, 'operator_a'), 'consumer', ISSUER, 'operator_a')
    return publish_data(
        PackageStore(main.store), data, version, request_id, identity=actor, **extra)


def get_ok(client, path, headers, **kwargs):
    response = client.get(path, headers=headers, **kwargs)
    assert response.status_code == 200, response.text
    return response


def test_release_sidecars_and_summary_for_first_and_second_versions(store):
    first_files = first_version_files()
    first, _ = publish_version(store, '0.1.1', first_files, 'changes_v1')
    first_target, first_change, first_index = sidecars(store, first)

    assert (first_target / 'change.json').is_file()
    assert (first_target / 'files.json').is_file()
    assert first_change['previous_release_id'] is None
    assert first_change['previous_version'] is None
    assert first_change['previous_package_digest'] is None
    assert first_index['previous_release_id'] is None
    assert len(first_index['items']) == 7
    assert [item['path'] for item in first_index['items']] == sorted(set(first_files) | {'manifest.yaml'})
    assert all(item['status'] == 'added' and item['before'] is None
               for item in first_index['items'])
    assert first_change['summary']['files'] == {
        'added': 7, 'deleted': 0, 'modified': 0, 'unchanged': 0}
    assert first_change['summary_text'] == (
        '首次发布知识包：新增对象 index；新增对象 object_demo；新增对象 obsolete；新增操作 index；'
        '更多变化见文件变化列表；共包含 7 个文件。')
    object_item = next(item for item in first_index['items']
                       if item['path'] == 'objects/object_demo.md')
    raw_object = first_files['objects/object_demo.md'].encode()
    assert object_item['after'] == {'size': len(raw_object), 'digest': sha(raw_object)}

    second_files = second_version_files()
    second, _ = publish_version(store, '0.1.2', second_files, 'changes_v2')
    _, second_change, second_index = sidecars(store, second)

    assert second_change['previous_release_id'] == first['release_id']
    assert second_change['previous_version'] == first['version']
    assert second_change['previous_package_digest'] == first['package_digest']
    assert second_index['previous_release_id'] == first['release_id']
    assert {item['path']: item['status'] for item in second_index['items']} == {
        'manifest.yaml': 'modified',
        'objects/added.md': 'added',
        'objects/index.md': 'unchanged',
        'objects/object_demo.md': 'modified',
        'objects/obsolete.md': 'deleted',
        'operations/index.md': 'unchanged',
        'scripts/demo.py': 'modified',
        'scripts/unchanged.py': 'unchanged',
    }
    assert second_change['summary']['files'] == {
        'added': 1, 'deleted': 1, 'modified': 3, 'unchanged': 3}
    assert second_change['summary']['categories']['objects'] == {
        'added': 1, 'deleted': 1, 'modified': 1, 'unchanged': 1}
    assert second_change['summary_text'] == (
        '新增对象 added；调整对象 object_demo的文档标题；移除对象 obsolete；调整脚本 demo；更多变化见文件变化列表；'
        '共新增 1 个文件、修改 3 个文件、删除 1 个文件。')
    assert [point['text'] for point in second_change['summary_points']] == [
        '新增对象 added', '调整对象 object_demo的文档标题', '移除对象 obsolete',
        '调整脚本 demo', '更新包清单的版本信息']
    by_path = {item['path']: item for item in second_index['items']}
    assert by_path['objects/added.md']['before'] is None
    assert by_path['objects/added.md']['after'] is not None
    assert by_path['objects/obsolete.md']['before'] is not None
    assert by_path['objects/obsolete.md']['after'] is None


def test_previous_is_formal_timeline_not_base_and_duplicates_are_ignored(store, stable_clock):
    first = publish(store, request_id='timeline_v1')
    second_data = archive('0.1.2', changes={'scripts/demo.py': '# Synthetic timeline v2\n'})
    second = publish_data(store, second_data, '0.1.2', 'timeline_v2')

    actor, reservation, _ = derived(store, second, 'timeline_snapshot', 'evaluation_snapshot')
    snapshot_data = archive(
        reservation['version'], mapping(),
        changes={'scripts/demo.py': '# Synthetic timeline v2\n'})
    store.upload(reservation['request_id'], actor, io.BytesIO(snapshot_data), sha(snapshot_data))
    snapshot = store.commit(reservation['request_id'], actor)

    third_data = archive('0.1.3', changes={'objects/added.md': '# Synthetic added object\n'})
    third = publish_data(
        store, third_data, '0.1.3', 'timeline_v3',
        base_release_id=first['release_id'], base_digest=first['package_digest'])
    listing = PackageQueries(store.io).change_listing(ONTOLOGY_ID, SUBJECT)
    assert [item['version'] for item in listing['items']] == ['0.1.3', '0.1.2', '0.1.1']
    assert listing['total'] == 3
    third_item = listing['items'][0]
    assert third_item['base_release_id'] == first['release_id']
    assert third_item['base_digest'] == first['package_digest']
    assert third_item['previous_release_id'] == second['release_id']
    assert third_item['previous_version'] == second['version']
    assert third_item['previous'] == {
        'version': second['version'], 'release_id': second['release_id'],
        'package_digest': second['package_digest'], 'published_at': second['committed_at'],
        'publisher': second.get('creator')}
    assert third_item['base']['release_id'] == first['release_id']
    assert third_item['base']['version'] == first['version']
    assert third_item['base']['package_digest'] == first['package_digest']
    assert third_item['base']['published_at'] == first['committed_at']
    assert third_item['base']['publisher'] == first.get('creator')
    assert snapshot['release_id'] not in {item['release_id'] for item in listing['items']}
    assert not (store.archived(snapshot) / 'change.json').exists()
    assert not (store.archived(snapshot) / 'files.json').exists()

    third_target, _, _ = sidecars(store, third)
    before = {name: (third_target / name).read_bytes() for name in ('change.json', 'files.json')}
    duplicate = publish_data(
        store, third_data, '0.1.3', 'timeline_v3_duplicate',
        base_release_id=first['release_id'], base_digest=first['package_digest'])
    assert duplicate['existing'] is True
    assert duplicate['release_id'] == third['release_id']
    assert PackageQueries(store.io).change_listing(ONTOLOGY_ID, SUBJECT)['total'] == 3
    assert {name: (third_target / name).read_bytes() for name in before} == before


def test_legacy_changes_are_query_only_then_backfilled_idempotently(store, stable_clock, monkeypatch):
    first, _ = publish_version(store, '0.1.1', first_version_files(), 'legacy_v1')
    changed = first_version_files()
    changed['objects/object_demo.md'] = '# Synthetic legacy v2\n'
    second, _ = publish_version(store, '0.1.2', changed, 'legacy_v2')
    for row in store.requests():
        row.pop('previous_release_id', None)
        if row['release_id'] == first['release_id']:
            row.pop('creator', None)
        store.save(row)
    for receipt in (first, second):
        target = store.archived(receipt)
        (target / 'change.json').unlink()
        (target / 'files.json').unlink()

    queries = PackageQueries(store.io)
    with monkeypatch.context() as context:
        def query_must_not_write(*args, **kwargs):
            raise AssertionError('A lock-free change query attempted to write a sidecar')
        context.setattr(package_changes_module, 'write_json', query_must_not_write)
        context.setattr(package_store_module, 'write_json', query_must_not_write)
        context.setattr(storage_module, 'write_json', query_must_not_write)
        result = queries.change_listing(ONTOLOGY_ID, SUBJECT)
        assert result['total'] == 2
        by_id = {item['release_id']: item for item in result['items']}
        assert by_id[first['release_id']]['previous_release_id'] is None
        assert by_id[first['release_id']]['publisher'] is None
        assert by_id[second['release_id']]['previous_release_id'] == first['release_id']
        for receipt in (first, second):
            assert not (store.archived(receipt) / 'change.json').exists()
            assert not (store.archived(receipt) / 'files.json').exists()

    first_target = store.archived(first)
    second_target = store.archived(second)
    assert store.backfill_changes(batch=1) == 1
    assert (first_target / 'change.json').is_file()
    assert not (second_target / 'change.json').exists()
    assert store.backfill_changes(batch=1) == 1
    assert (second_target / 'change.json').is_file()
    _, first_change, _ = sidecars(store, first)
    _, second_change, _ = sidecars(store, second)
    assert first_change['previous_release_id'] is None
    assert second_change['previous_release_id'] == first['release_id']
    persisted = queries.change_listing(ONTOLOGY_ID, SUBJECT)
    assert next(item for item in persisted['items']
                if item['release_id'] == first['release_id'])['publisher'] is None

    before = {
        target / name: (target / name).read_bytes()
        for target in (first_target, second_target) for name in ('change.json', 'files.json')}
    assert store.backfill_changes(batch=5) == 0
    assert {path: path.read_bytes() for path in before} == before


def test_backfill_retries_git_archiving_after_a_commit_failure(store, monkeypatch):
    with monkeypatch.context() as context:
        context.setattr(package_changes_module, 'ensure_change', lambda *args: False)
        publish(store, request_id='legacy_git_v1')
    actual_git = store.io.git
    should_fail = True

    def fail_first_commit(root, *args):
        nonlocal should_fail
        if should_fail and args and args[0] == 'commit':
            should_fail = False
            raise HubError('Synthetic change Git interruption', 503)
        return actual_git(root, *args)

    with monkeypatch.context() as context:
        context.setattr(store.io, 'git', fail_first_commit)
        with pytest.raises(HubError, match='Synthetic change Git interruption'):
            store.backfill_changes()
    assert store.backfill_changes() == 1
    assert store.backfill_changes() == 0
    tracked = store.io.git(store.root_of(ONTOLOGY_ID), 'ls-files').decode()
    assert 'change.json' in tracked and 'files.json' in tracked


def test_commit_recovery_rebuilds_incomplete_sidecars(store, monkeypatch):
    data = package_archive('0.1.1', first_version_files())
    actor = Identity(SUBJECT, 'consumer')
    payload = dict(
        request_id='crash_sidecar', ontology_id=ONTOLOGY_ID,
        change_type='external_import', input_digest=sha(data), version='0.1.1')
    store.reserve(payload, actor)
    uploaded = store.upload(payload['request_id'], actor, io.BytesIO(data), sha(data))
    target = store.archived(uploaded)
    original_write = package_changes_module.write_json

    def interrupt_change_write(path, value):
        if path.name == 'change.json':
            raise HubError('Synthetic sidecar interruption', 503)
        return original_write(path, value)

    with monkeypatch.context() as context:
        context.setattr(package_changes_module, 'write_json', interrupt_change_write)
        with pytest.raises(HubError, match='Synthetic sidecar interruption'):
            store.commit(payload['request_id'], actor)
    assert (target / 'files.json').is_file()
    assert not (target / 'change.json').exists()
    assert store.requests()[0]['status'] == 'committing'
    assert list(store.committed(ONTOLOGY_ID)) == []

    store.recover_all()
    committed = list(store.committed(ONTOLOGY_ID))
    assert len(committed) == 1
    change, files = read_change(store.io, committed[0])
    assert change['release_id'] == uploaded['release_id']
    assert change['previous_release_id'] is None
    assert all(item['status'] == 'added' for item in files['items'])
    persisted = {name: (target / name).read_bytes() for name in ('change.json', 'files.json')}
    store.recover_all()
    assert {name: (target / name).read_bytes() for name in persisted} == persisted
    assert len(list(store.committed(ONTOLOGY_ID))) == 1


def test_manifest_version_only_change_has_specific_summary(store):
    files = first_version_files()
    publish_version(store, '0.1.1', files, 'manifest_only_v1')
    second, _ = publish_version(store, '0.1.2', files, 'manifest_only_v2')
    _, change, index = sidecars(store, second)

    assert change['summary_text'] == '仅更新知识包版本及清单信息，知识内容文件无变化。'
    assert change['summary']['files'] == {
        'added': 0, 'deleted': 0, 'modified': 1, 'unchanged': 6}
    assert {item['path'] for item in index['items'] if item['status'] == 'modified'} == {
        'manifest.yaml'}


def test_summary_points_identify_only_the_changed_markdown_section(store):
    before = first_version_files()
    before['objects/object_demo.md'] = (
        '# 对象描述\n\n原始说明\n\n# 字段\n\n| 名称 |\n| --- |\n| 原字段 |\n\n'
        '# 数据来源\n\n无\n')
    after = dict(before)
    after['objects/object_demo.md'] = before['objects/object_demo.md'].replace('原始说明', '调整后的说明')
    publish_version(store, '0.1.1', before, 'section_v1')
    second, _ = publish_version(store, '0.1.2', after, 'section_v2')
    _, change, _ = sidecars(store, second)

    object_point = next(point for point in change['summary_points']
                        if point['path'] == 'objects/object_demo.md')
    assert object_point['aspects'] == ['「对象描述」章节']
    assert object_point['text'] == '调整对象 object_demo的「对象描述」章节'
    assert '对象描述' in change['summary_text']
    assert '字段' not in object_point['text']
    assert '等 1 项' not in change['summary_text']


def test_summary_points_identify_the_changed_mapping_field_path(store):
    before = first_version_files()
    before['mappings/object-data-mappings.json'] = json.dumps(mapping())
    changed_mapping = mapping()
    changed_mapping['objects']['object_demo']['fields']['field_demo']['source'] = 'field_other'
    after = dict(before)
    after['mappings/object-data-mappings.json'] = json.dumps(changed_mapping)
    publish_version(store, '0.1.1', before, 'mapping_v1')
    second, _ = publish_version(store, '0.1.2', after, 'mapping_v2')
    _, change, _ = sidecars(store, second)

    mapping_point = next(point for point in change['summary_points']
                         if point['path'] == 'mappings/object-data-mappings.json')
    assert mapping_point['aspects'] == ['objects.object_demo.fields.field_demo.source']
    assert mapping_point['text'] == (
        '更新对象数据映射的objects.object_demo.fields.field_demo.source')
    assert 'field_demo.source' in change['summary_text']


def test_old_summary_algorithm_is_rebuilt_with_summary_points(store):
    from hub.package_changes import DIFF_ALGORITHM_VERSION
    receipt, _ = publish_version(store, '0.1.1', first_version_files(), 'algorithm_v1')
    target = store.archived(receipt)
    change_path = target / 'change.json'
    old = read_json(change_path)
    old['diff_algorithm_version'] = 'file-summary-v1'
    old.pop('summary_points')
    from hub.storage import write_json
    write_json(change_path, old)

    assert store.backfill_changes() == 1
    _, rebuilt, _ = sidecars(store, receipt)
    assert rebuilt['diff_algorithm_version'] == DIFF_ALGORITHM_VERSION
    assert rebuilt['summary_points']
    assert store.backfill_changes() == 0


def test_file_search_is_case_insensitive_trimmed_and_paginated(store):
    files = first_version_files()
    files['objects/Needle.md'] = '# Synthetic searchable object\n'
    files['scripts/needle.py'] = '# Synthetic searchable script\n'
    receipt, _ = publish_version(store, '0.1.1', files, 'search_v1')
    queries = PackageQueries(store.io)

    first = queries.change_files(ONTOLOGY_ID, receipt['release_id'], SUBJECT,
                                 query='  NEEDLE  ', limit=1)
    assert first['total'] == 2 and first['next_offset'] == 1
    assert [item['path'] for item in first['items']] == ['objects/Needle.md']
    second = queries.change_files(ONTOLOGY_ID, receipt['release_id'], SUBJECT,
                                  query='needle', offset=first['next_offset'], limit=1)
    assert [item['path'] for item in second['items']] == ['scripts/needle.py']
    assert second['next_offset'] is None
    tree = queries.release_files(ONTOLOGY_ID, receipt['release_id'], SUBJECT, query='needle')
    assert tree['total'] == 2
    assert {item['path'] for item in tree['items']} == {'objects/Needle.md', 'scripts/needle.py'}
    empty = queries.release_files(ONTOLOGY_ID, receipt['release_id'], SUBJECT, query='not-present')
    assert empty['items'] == [] and empty['total'] == 0 and empty['next_offset'] is None


def test_binary_and_invalid_utf8_diffs_report_unavailability(store):
    first_files = first_version_files()
    first_files.update({
        'assets/demo.bin': b'\x00\x01',
        'objects/invalid.md': '# Valid before\n',
    })
    publish_version(store, '0.1.1', first_files, 'encoding_v1')
    second_files = dict(first_files)
    second_files['assets/demo.bin'] = b'\x00\x02'
    second_files['objects/invalid.md'] = b'\xff\xfe\xfd'
    second, _ = publish_version(store, '0.1.2', second_files, 'encoding_v2')
    queries = PackageQueries(store.io)

    binary = queries.change_file(ONTOLOGY_ID, second['release_id'], SUBJECT, 'assets/demo.bin')
    assert binary['status'] == 'modified'
    for side in (binary['before'], binary['after']):
        assert side['available'] is False
        assert side['reason'] == 'binary_file'
        assert side['content'] is None
    assert binary['diff'] == {'content': None, 'truncated': False}

    invalid = queries.change_file(ONTOLOGY_ID, second['release_id'], SUBJECT, 'objects/invalid.md')
    assert invalid['before']['available'] is True
    assert invalid['before']['content'] == '# Valid before\n'
    assert invalid['after']['available'] is False
    assert invalid['after']['reason'] == 'invalid_utf8'
    assert invalid['after']['content'] is None
    assert invalid['after']['digest'] == hashlib.sha256(b'\xff\xfe\xfd').hexdigest()
    assert invalid['diff'] == {'content': None, 'truncated': False}


def test_diff_reading_zip_failure_is_archive_integrity_and_closes_handles(monkeypatch):
    class BrokenStream:
        closed = False
        def read(self, _size):
            raise zipfile.BadZipFile('Synthetic member CRC failure')
        def close(self):
            self.closed = True

    class Archive:
        closed = False
        def close(self):
            self.closed = True

    stream = BrokenStream()
    archive = Archive()
    monkeypatch.setattr(package_changes_module, 'open_member',
                        lambda *args: (archive, stream, SimpleNamespace(file_size=4)))
    with pytest.raises(PackageError) as caught:
        package_changes_module.read_text_member('unused.zip', ONTOLOGY_ID, 'objects/demo.md')
    assert caught.value.status == 503 and caught.value.code == 'archive_integrity'
    assert stream.closed and archive.closed


def test_metadata_api_serves_all_change_and_download_views(metadata_api, stable_clock):
    client, _, headers = metadata_api
    first_data = package_archive('0.1.1', first_version_files())
    first = api_publish(first_data, 'api_views_v1', '0.1.1')
    second_files = second_version_files()
    second_data = package_archive('0.1.2', second_files)
    second = api_publish(second_data, 'api_views_v2', '0.1.2')
    root = f'/api/package-metadata/{ONTOLOGY_ID}'

    changes = get_ok(client, f'{root}/changes', headers).json()
    assert changes['total'] == 2
    current = next(item for item in changes['items'] if item['release_id'] == second['release_id'])
    assert current['previous_release_id'] == first['release_id']
    assert current['published_at'] == current['committed_at'] == second['committed_at']
    assert current['publisher'] == {'issuer': ISSUER, 'sub': 'operator_a'}
    assert current['summary_text'] == (
        '新增对象 added；调整对象 object_demo的文档标题；移除对象 obsolete；调整脚本 demo；更多变化见文件变化列表；'
        '共新增 1 个文件、修改 3 个文件、删除 1 个文件。')
    assert current['summary']['files'] == {
        'added': 1, 'deleted': 1, 'modified': 3, 'unchanged': 3}
    assert current['previous']['release_id'] == first['release_id']
    assert current['previous']['package_digest'] == first['package_digest']
    assert current['previous']['published_at'] == first['committed_at']
    assert current['previous']['publisher'] == first['creator']
    single = get_ok(client, f'{root}/changes/{second["release_id"]}', headers).json()
    assert single['release_id'] == second['release_id']
    assert single['previous']['release_id'] == first['release_id']
    assert single['previous']['version'] == first['version']
    assert single['base'] is None

    changed = get_ok(client, f'{root}/changes/{second["release_id"]}/files', headers).json()
    assert changed['total'] == 5
    assert {item['path']: item['status'] for item in changed['items']} == {
        'manifest.yaml': 'modified',
        'objects/added.md': 'added',
        'objects/object_demo.md': 'modified',
        'objects/obsolete.md': 'deleted',
        'scripts/demo.py': 'modified',
    }
    assert 'scripts/unchanged.py' not in {item['path'] for item in changed['items']}

    diff = get_ok(
        client, f'{root}/changes/{second["release_id"]}/file', headers,
        params={'path': 'objects/object_demo.md'}).json()
    assert diff['before']['content'] == first_version_files()['objects/object_demo.md']
    assert diff['after']['content'] == second_files['objects/object_demo.md']
    assert diff['before']['digest'] == sha(first_version_files()['objects/object_demo.md'].encode())
    assert diff['after']['digest'] == sha(second_files['objects/object_demo.md'].encode())
    assert diff['diff']['truncated'] is False
    assert '--- previous/objects/object_demo.md' in diff['diff']['content']
    assert '+++ current/objects/object_demo.md' in diff['diff']['content']
    assert '-# Synthetic object v1' in diff['diff']['content']
    assert '+# Synthetic object v2' in diff['diff']['content']

    tree = get_ok(client, f'{root}/releases/{second["release_id"]}/files', headers).json()
    assert tree['total'] == 7
    assert {item['path'] for item in tree['items']} == set(second_files) | {'manifest.yaml'}
    unchanged = next(item for item in tree['items'] if item['path'] == 'scripts/unchanged.py')
    assert unchanged['status'] == 'unchanged'
    assert unchanged['after']['digest'] == sha(second_files['scripts/unchanged.py'].encode())

    raw = get_ok(
        client, f'{root}/releases/{second["release_id"]}/file', headers,
        params={'path': 'objects/object_demo.md'})
    expected_raw = second_files['objects/object_demo.md'].encode()
    assert raw.content == expected_raw
    assert raw.headers['content-length'] == str(len(expected_raw))
    assert raw.headers['x-file-digest'] == sha(expected_raw)

    package = get_ok(client, f'{root}/releases/{second["release_id"]}/package', headers)
    assert package.content == second_data
    assert package.headers['x-package-digest'] == sha(second_data)
    assert package.headers['content-length'] == str(len(second_data))


def test_metadata_api_pagination_and_invalid_requests(metadata_api, stable_clock):
    client, _, headers = metadata_api
    first = api_publish(package_archive('0.1.1', first_version_files()), 'api_pages_v1', '0.1.1')
    second = api_publish(package_archive('0.1.2', second_version_files()), 'api_pages_v2', '0.1.2')
    root = f'/api/package-metadata/{ONTOLOGY_ID}'
    changes_url = f'{root}/changes'
    changes_files_url = f'{root}/changes/{second["release_id"]}/files'
    tree_url = f'{root}/releases/{second["release_id"]}/files'

    page = get_ok(client, changes_url, headers, params={'offset': 0, 'limit': 1}).json()
    assert page['offset'] == 0 and page['limit'] == 1
    assert page['total'] == 2 and page['next_offset'] == 1
    assert [item['release_id'] for item in page['items']] == [second['release_id']]
    page = get_ok(client, changes_url, headers, params={'offset': 1, 'limit': 1}).json()
    assert page['next_offset'] is None
    assert [item['release_id'] for item in page['items']] == [first['release_id']]
    end = get_ok(client, changes_url, headers, params={'offset': 2, 'limit': 1}).json()
    assert end['items'] == [] and end['total'] == 2 and end['next_offset'] is None

    changed_paths = []
    offset = 0
    while offset is not None:
        page = get_ok(
            client, changes_files_url, headers, params={'offset': offset, 'limit': 2}).json()
        assert page['offset'] == offset and page['limit'] == 2 and page['total'] == 5
        changed_paths.extend(item['path'] for item in page['items'])
        offset = page['next_offset']
    assert len(changed_paths) == len(set(changed_paths)) == 5

    tree_paths = []
    offset = 0
    while offset is not None:
        page = get_ok(client, tree_url, headers, params={'offset': offset, 'limit': 3}).json()
        assert page['offset'] == offset and page['limit'] == 3 and page['total'] == 7
        tree_paths.extend(item['path'] for item in page['items'])
        offset = page['next_offset']
    assert len(tree_paths) == len(set(tree_paths)) == 7
    assert 'scripts/unchanged.py' in tree_paths

    for url in (changes_url, changes_files_url, tree_url):
        for params in ({'offset': -1}, {'limit': 0}, {'limit': 101}):
            response = client.get(url, headers=headers, params=params)
            assert response.status_code == 422, response.text
            assert response.json()['code'] == 'invalid_request'

    file_urls = (
        f'{root}/changes/{second["release_id"]}/file',
        f'{root}/releases/{second["release_id"]}/file',
    )
    for url in file_urls:
        for invalid_path in ('../manifest.yaml', '/manifest.yaml', 'objects\\demo.py', 'C:/manifest.yaml',
                             'objects//demo.py', 'objects/./demo.py'):
            response = client.get(url, headers=headers, params={'path': invalid_path})
            assert response.status_code == 422, response.text
            assert response.json()['code'] == 'invalid_request'
        response = client.get(url, headers=headers, params={'path': 'objects/missing.md'})
        assert response.status_code == 404, response.text
        assert response.json()['code'] == 'not_found'


def test_metadata_query_service_requires_user_and_is_scope_limited(metadata_api):
    client, _, headers = metadata_api
    data = package_archive('0.1.1', first_version_files())
    api_publish(data, 'api_security_v1', '0.1.1')
    changes_url = f'/api/package-metadata/{ONTOLOGY_ID}/changes'

    assert get_ok(client, changes_url, headers).json()['total'] == 1
    service_only = {'X-Hub-Service-Token': headers['X-Hub-Service-Token']}
    response = client.get(changes_url, headers=service_only)
    assert response.status_code == 401 and response.json()['code'] == 'unauthenticated'
    response = client.get(changes_url, headers={'Authorization': headers['Authorization']})
    assert response.status_code == 401 and response.json()['code'] == 'unauthenticated'

    response = client.get('/api/packages', headers=headers)
    assert response.status_code == 403 and response.json()['code'] == 'service_forbidden'
    response = client.delete(f'/api/packages/{ONTOLOGY_ID}', headers=headers)
    assert response.status_code == 403 and response.json()['code'] == 'service_forbidden'
    payload = dict(
        request_id='forbidden_metadata_write', ontology_id=ONTOLOGY_ID,
        change_type='external_import', input_digest=sha(data), version='0.1.9')
    response = client.post('/api/package-publish-requests', headers=headers, json=payload)
    assert response.status_code == 403 and response.json()['code'] == 'service_forbidden'
    assert get_ok(client, changes_url, headers).json()['total'] == 1


@pytest.fixture
def query_credential_api(api, monkeypatch):
    from hub import main

    client, services = api
    monkeypatch.setenv('HUB_AUTH_ISSUER', ISSUER)
    logins = {'Bearer synthetic-access': 'operator_a', 'Bearer synthetic-other-access': 'operator_b'}

    def account_request(_, request, timeout):
        if request.get_method() != 'GET' or not request.full_url.endswith('/userinfo'):
            raise urllib.error.HTTPError(request.full_url, 404, 'Synthetic route not found', {}, None)
        sub = logins.get(request.get_header('Authorization'))
        if sub:
            return userinfo(sub)
        raise urllib.error.HTTPError(request.full_url, 401, 'Synthetic identity rejected', {}, None)

    monkeypatch.setattr('hub.user_auth.urllib.request.OpenerDirector.open', account_request)
    direct = services['modeling']
    other = {**direct, 'Authorization': 'Bearer synthetic-other-access'}
    yield client, direct, other, services['consumer'], logins, main.store


def test_query_credential_permissions_and_owner_revocation(query_credential_api):
    client, direct, other, consumer, _, store = query_credential_api
    credential_path = '/api/package-query-credentials'
    data = package_archive('0.1.1', first_version_files())
    receipt = api_publish(data, 'query_access_v1', '0.1.1')
    release_id = receipt['release_id']
    package = f'/api/packages/{ONTOLOGY_ID}'
    detail = f'/api/package-metadata/{ONTOLOGY_ID}/changes/{release_id}'
    assert client.post(credential_path, headers=consumer, json={}).status_code == 403
    assert client.post(credential_path, headers=direct, json={'ttl_days': 365}).status_code == 422
    assert client.post(credential_path, headers=direct, json={'sub': 'operator_b'}).status_code == 422

    response = client.post(credential_path, headers=direct, json={'ttl_days': 30})
    assert response.status_code == 201 and response.headers['Cache-Control'] == 'no-store'
    summary = response.json()
    token = summary.pop('token')
    assert summary['expires_at'] - summary['created_at'] == 30 * 24 * 60 * 60
    row = read_json(store.root / query_credentials_module.QUERY_CREDENTIALS_DIR / f"{summary['id']}.json")
    assert 'token' not in row and 'account_state' not in row
    assert row['digest'] == hashlib.sha256(token.encode()).hexdigest()
    assert client.get(credential_path, headers=direct).json() == {'items': [summary]}
    assert client.get(credential_path, headers=other).json() == {'items': []}

    headers = {**direct, 'Authorization': 'Bearer ' + token}
    assert client.get('/api/packages?offset=1&limit=1', headers=headers).json()['items'] == []
    listing = client.get('/api/packages', headers=headers)
    assert listing.headers['Cache-Control'] == 'no-store'
    assert [item['ontology_id'] for item in listing.json()['items']] == [ONTOLOGY_ID]
    assert client.get(f'{package}/releases', headers=headers).json()['items'][0]['release_id'] == release_id
    assert client.get(detail, headers=headers).json()['release_id'] == release_id
    assert client.get('/api/packages', headers={'Authorization': headers['Authorization']}).status_code == 401
    for path in (credential_path, f'{detail}/files', f'{package}/releases/{release_id}/package',
                 f'{package}/releases?kind=evaluation_snapshot'):
        assert client.get(path, headers=headers).status_code == 403
    assert client.delete(package, headers=headers).status_code == 403
    assert client.post(credential_path, headers=headers, json={}).status_code == 403

    revoke_path = f"{credential_path}/{summary['id']}"
    assert client.delete(revoke_path, headers=other).status_code == 404
    assert client.delete(revoke_path, headers=headers).status_code == 403
    assert client.delete(revoke_path, headers=direct).json()['revoked'] is True
    assert client.delete(revoke_path, headers=direct).json()['revoked'] is True
    assert client.get('/api/packages', headers=headers).status_code == 401
    assert client.get(credential_path, headers=direct).json() == {'items': []}
    replacement = client.post(credential_path, headers=direct, json={})
    assert replacement.status_code == 201 and replacement.json()['id'] != summary['id']


def test_query_credential_issuance_allows_up_to_three_active_per_account(query_credential_api):
    client, direct, other, _, logins, _ = query_credential_api
    path = '/api/package-query-credentials'
    second_login = {**direct, 'Authorization': 'Bearer synthetic-second-access'}
    logins[second_login['Authorization']] = 'operator_a'

    # 前 2 次正常签发，随后并发再发 2 次：最多共保留 3 个有效凭证，第 4 个返回 409
    first = client.post(path, headers=direct, json={})
    second = client.post(path, headers=direct, json={})
    assert first.status_code == 201 and second.status_code == 201
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda headers: client.post(path, headers=headers, json={}),
                                      (direct, second_login)))
    created, conflict = sorted(responses, key=lambda response: response.status_code)
    assert created.status_code == 201
    assert conflict.status_code == 409 and conflict.json()['code'] == 'query_credential_exists'
    assert 'token' not in conflict.json()
    active = client.get(path, headers=second_login).json()['items']
    assert {item['id'] for item in active} == {first.json()['id'], second.json()['id'], created.json()['id']}
    assert client.post(path, headers=other, json={}).status_code == 201


def test_query_credential_checks_current_package_acl_and_expiry(query_credential_api, monkeypatch):
    client, direct, other, _, logins, store = query_credential_api
    credential_path = '/api/package-query-credentials'
    receipt = api_publish(package_archive('0.1.1', first_version_files()), 'query_acl_v1', '0.1.1')
    response = client.post(credential_path, headers=other, json={})
    assert response.status_code == 201
    issued = response.json()
    assert issued['expires_at'] - issued['created_at'] == 24 * 60 * 60
    headers = {**other, 'Authorization': 'Bearer ' + issued['token']}
    detail = f"/api/package-metadata/{ONTOLOGY_ID}/changes/{receipt['release_id']}"
    assert client.get('/api/packages', headers=headers).json()['items'] == []
    assert client.get(detail, headers=headers).status_code == 404
    package = f'/api/packages/{ONTOLOGY_ID}/authorized-users'
    assert client.put(package, headers=direct, json={'users': [{'issuer': ISSUER, 'sub': 'operator_b'}]}).status_code == 200
    assert client.get(detail, headers=headers).status_code == 200

    del logins[other['Authorization']]
    assert client.get(credential_path, headers=other).status_code == 401
    assert client.post(credential_path, headers=other, json={}).status_code == 401
    assert client.get(detail, headers=headers).status_code == 200

    assert client.delete(f'{package}/{subject_id(ISSUER, "operator_b")}', headers=direct).status_code == 200
    assert client.get(detail, headers=headers).status_code == 404

    monkeypatch.setattr(query_credentials_module, 'time', SimpleNamespace(time=lambda: issued['expires_at']))
    assert client.get('/api/packages', headers=headers).status_code == 401
    logins[other['Authorization']] = 'operator_b'
    assert client.post(credential_path, headers=other, json={}).status_code == 201
    with store.lock():
        query_credentials_module.QueryCredentials(store).prune()
    assert not (store.root / query_credentials_module.QUERY_CREDENTIALS_DIR / f"{issued['id']}.json").exists()


def test_query_credential_from_previous_account_state_scheme_requires_reissue(query_credential_api):
    client, direct, _, _, _, store = query_credential_api
    path = '/api/package-query-credentials'
    issued = client.post(path, headers=direct, json={'ttl_days': None}).json()
    record_path = store.root / query_credentials_module.QUERY_CREDENTIALS_DIR / f"{issued['id']}.json"
    record = read_json(record_path)
    record.pop('version')
    write_json(record_path, {**record, 'account_state': 'a' * 64})

    assert client.get(path, headers=direct).json() == {'items': []}
    headers = {**direct, 'Authorization': 'Bearer ' + issued['token']}
    assert client.get('/api/packages', headers=headers).status_code == 401


def test_unlimited_query_credential_survives_expiry_cleanup_until_revoked(query_credential_api, monkeypatch):
    client, direct, other, _, _, store = query_credential_api
    path = '/api/package-query-credentials'
    unlimited = client.post(path, headers=direct, json={'ttl_days': None}).json()
    finite = client.post(path, headers=other, json={'ttl_days': 7}).json()
    assert finite['expires_at'] - finite['created_at'] == 7 * 24 * 60 * 60
    headers = {**direct, 'Authorization': 'Bearer ' + unlimited.pop('token')}

    monkeypatch.setattr(query_credentials_module, 'time',
                        SimpleNamespace(time=lambda: finite['expires_at'] + 365 * 24 * 60 * 60))
    with store.lock():
        query_credentials_module.QueryCredentials(store).prune()

    assert unlimited['expires_at'] is None
    assert client.get(path, headers=direct).json() == {'items': [unlimited]}
    assert not (store.root / query_credentials_module.QUERY_CREDENTIALS_DIR / f"{finite['id']}.json").exists()
    assert client.get('/api/packages', headers=headers).status_code == 200
    assert client.post(path, headers=direct, json={}).status_code == 201
    assert client.post(path, headers=direct, json={}).status_code == 201
    assert client.post(path, headers=direct, json={}).status_code == 409
    assert client.delete(f"{path}/{unlimited['id']}", headers=direct).status_code == 200
    assert client.get('/api/packages', headers=headers).status_code == 401


def test_query_credential_cleanup_keeps_newest_active_credentials_per_account(query_credential_api):
    client, direct, other, _, _, store = query_credential_api
    path = '/api/package-query-credentials'
    created = [client.post(path, headers=direct, json={}).json() for _ in range(3)]
    another_account = client.post(path, headers=other, json={}).json()
    credentials = store.root / query_credentials_module.QUERY_CREDENTIALS_DIR
    record = read_json(credentials / f"{created[0]['id']}.json")
    oldest_id = 'b' * 32
    oldest_token = f"hubq_{oldest_id}." + 'c' * 43
    with store.lock():
        write_json(credentials / f'{oldest_id}.json',
                   {**record, 'id': oldest_id, 'created_at': record['created_at'] - 10,
                    'digest': hashlib.sha256(oldest_token.encode()).hexdigest()})
        query_credentials_module.QueryCredentials(store).prune()

    assert {item['id'] for item in client.get(path, headers=direct).json()['items']} == {c['id'] for c in created}
    assert [item['id'] for item in client.get(path, headers=other).json()['items']] == [another_account['id']]
    for token, status in ((created[-1]['token'], 200), (oldest_token, 401)):
        assert client.get('/api/packages', headers={**direct, 'Authorization': 'Bearer ' + token}).status_code == status


def test_query_credential_is_excluded_from_backup_and_restore(query_credential_api, tmp_path_factory):
    from shutil import copytree

    from hub.backup import backup, restore

    client, direct, _, _, _, store = query_credential_api
    assert client.post('/api/package-query-credentials', headers=direct, json={}).status_code == 201
    credentials = query_credentials_module.QUERY_CREDENTIALS_DIR
    tmp_path = tmp_path_factory.mktemp('query-credential-backup')
    snapshot = backup(store.root, tmp_path / 'snapshot')
    assert not (snapshot / credentials).exists()

    # Simulate an older snapshot that included this directory.
    copytree(store.root / credentials, snapshot / credentials)
    metadata = tmp_path / 'current-metadata'
    metadata.mkdir()
    restored = restore(snapshot, tmp_path / 'restored', metadata)
    assert not (restored / credentials).exists()


def test_manual_and_ai_summary_lifecycle_and_writeback_preserves_manual(store, stable_clock):
    packages = store
    queries = PackageQueries(store.io)

    # 1. 手填摘要随正式版本立即保存
    v1_receipt, _ = publish_version(
        packages, '0.1.1', first_version_files(), 'summary_manual_v1',
        summary_mode='manual', summary_text='人工填写：初始化核心业务对象与脚本。')
    v1_detail = queries.change_release(ONTOLOGY_ID, v1_receipt['release_id'], SUBJECT)
    assert v1_detail['summary_source'] == 'manual'
    assert v1_detail['summary_status'] == 'ready'
    assert v1_detail['summary_text'] == '人工填写：初始化核心业务对象与脚本。'

    # 2. 选择 AI 生成：提交时先置为 pending，随后后台回填 AI 摘要
    v2_receipt, _ = publish_version(
        packages, '0.1.2', second_version_files(), 'summary_ai_v2',
        summary_mode='ai')
    assert v2_receipt['previous_release_id'] == v1_receipt['release_id']
    v2_pending = queries.change_release(ONTOLOGY_ID, v2_receipt['release_id'], SUBJECT)
    assert v2_pending['summary_source'] == 'ai'
    assert v2_pending['summary_status'] == 'pending'
    assert v2_pending['summary_text'] == ''

    modeling_service = Identity('', 'modeling')
    updated = packages.update_change_summary(
        ONTOLOGY_ID, v2_receipt['release_id'], modeling_service,
        {'summary_status': 'ready', 'summary_source': 'ai', 'summary_text': 'AI 摘要：新增对象并更新脚本。', 'only_if_pending': True})
    assert updated['updated'] is True
    v2_ready = queries.change_release(ONTOLOGY_ID, v2_receipt['release_id'], SUBJECT)
    assert v2_ready['summary_status'] == 'ready'
    assert v2_ready['summary_source'] == 'ai'
    assert v2_ready['summary_text'] == 'AI 摘要：新增对象并更新脚本。'

    # 3. 重复回填（only_if_pending=True）不会覆盖已完成或人工摘要
    dup = packages.update_change_summary(
        ONTOLOGY_ID, v1_receipt['release_id'], modeling_service,
        {'summary_status': 'ready', 'summary_source': 'ai', 'summary_text': '试图覆盖人工', 'only_if_pending': True})
    assert dup['updated'] is False
    assert queries.change_release(ONTOLOGY_ID, v1_receipt['release_id'], SUBJECT)['summary_text'] == '人工填写：初始化核心业务对象与脚本。'


def test_service_package_and_summary_update_enforce_service_and_pending_scope(metadata_api):
    client, service_headers, _ = metadata_api
    v1 = api_publish(package_archive('0.1.1', first_version_files()), 'scope_v1', '0.1.1')
    v2 = api_publish(package_archive('0.1.2', second_version_files()), 'scope_v2', '0.1.2', summary_mode='ai')

    modeling_only = {'X-Hub-Service-Token': service_headers['modeling']['X-Hub-Service-Token']}
    consumer_headers = service_headers['consumer']

    # 非 modeling 服务不能调 service-package 或更新摘要
    for method, url, kwargs in (
        ('get', f"/api/package-metadata/{ONTOLOGY_ID}/releases/{v2['release_id']}/service-package", {}),
        ('put', f"/api/package-metadata/{ONTOLOGY_ID}/changes/{v2['release_id']}/summary",
         {'json': {'summary_status': 'ready', 'summary_source': 'ai', 'summary_text': 'x'}}),
    ):
        resp = getattr(client, method)(url, headers=consumer_headers, **kwargs)
        assert resp.status_code == 403 and resp.json()['code'] == 'service_forbidden'

    # v2 为 pending 时，modeling 服务身份可下载 v2 及其上一正式版 v1
    assert client.get(
        f"/api/package-metadata/{ONTOLOGY_ID}/releases/{v2['release_id']}/service-package",
        headers=modeling_only,
    ).status_code == 200
    assert client.get(
        f"/api/package-metadata/{ONTOLOGY_ID}/releases/{v1['release_id']}/service-package",
        headers=modeling_only,
    ).status_code == 200

    # 回填完成后不再处于 pending，service-only 下载被拒绝（403）
    assert client.put(
        f"/api/package-metadata/{ONTOLOGY_ID}/changes/{v2['release_id']}/summary",
        headers=modeling_only,
        json={'summary_status': 'ready', 'summary_source': 'ai', 'summary_text': 'AI 摘要完成', 'only_if_pending': True},
    ).status_code == 200
    blocked = client.get(
        f"/api/package-metadata/{ONTOLOGY_ID}/releases/{v2['release_id']}/service-package",
        headers=modeling_only,
    )
    assert blocked.status_code == 403 and blocked.json()['code'] == 'summary_task_forbidden'


def test_iteration_commits_persisted_and_returned_in_release_detail(store, stable_clock):
    packages = store
    queries = PackageQueries(store.io)
    commits = [
        {
            'commit': 'a' * 40,
            'version_label': 'v0.3',
            'message': 'assistant: 补充规则检查',
            'author': 'operator_a',
            'source': 'assistant',
            'committed_at': '2026-12-08T10:00:00+00:00',
        },
        {
            'commit': 'b' * 40,
            'version_label': 'v0.2',
            'message': 'web: 保存 ontology/object/order.md',
            'author': 'operator_a',
            'source': 'web',
            'committed_at': '2026-12-08T09:00:00+00:00',
        },
    ]
    v1_receipt, _ = publish_version(
        packages, '0.1.1', first_version_files(), 'iter_commits_v1', iteration_commits=commits)
    detail = queries.change_release(ONTOLOGY_ID, v1_receipt['release_id'], SUBJECT)
    assert detail['iteration_commits'] == commits

    # 未传 iteration_commits 时默认空列表
    v2_receipt, _ = publish_version(packages, '0.1.2', second_version_files(), 'iter_commits_v2')
    detail_v2 = queries.change_release(ONTOLOGY_ID, v2_receipt['release_id'], SUBJECT)
    assert detail_v2['iteration_commits'] == []


def test_solver_directory_classified_under_solver_category():
    assert package_changes_module.CATEGORY_LABELS.get('solver') == '求解器'
    assert package_changes_module.category_of('solver/index.md') == 'solver'
    assert package_changes_module.category_of('solver/plan_demo/02-params/params.yaml') == 'solver'
    assert package_changes_module.category_of('solver/plan_demo/03-contracts-and-templates/decision.yaml') == 'solver'
    point = package_changes_module._point_text(
        {'path': 'solver/plan_demo/02-params/params.yaml', 'category': 'solver', 'status': 'modified'},
        ['params.g001_blend_max_tph'],
    )
    assert point == '调整求解器 params的params.g001_blend_max_tph'
