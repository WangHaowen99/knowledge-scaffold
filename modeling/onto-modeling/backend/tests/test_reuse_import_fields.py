"""Dependency recovery uses synthetic releases and exact source commits."""
import hashlib

import pytest

from app import config
from app.services import package_mapping, release_store, studio, studio_form
from app.services.dependencies.materialize import restore_local_objects, restore_objects
from app.services.dependencies.merge import merge_files
from app.services.packs import contracts
from app.services.publish.ontology_package import ADAPTER
from app.services.publish.spi import ReleaseSource
from app.services.workspace import WorkspaceManager, WorkspaceError, _git
from tests.pack_helpers import make_assets

REL = 'object/item_a.md'
DOC = ('# 对象描述\n\n合成条目\n\n# 对象别名\n\n无\n\n# 英文名称\n\nitem_a\n\n# 数据来源\n\n无\n\n'
       '# 对象属性清单\n\n| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |\n'
       '| --- | --- | --- | --- | --- | --- | --- |\n'
       '| 编号 | item_id | 合成编号 | 是 | string | 无 | 无 |\n'
       '| 状态 | status | 合成状态 | 否 | string | 无 | 无 |\n\n# 关联对象\n\n无\n')


@pytest.fixture
def published(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path / 'data')
    manager = WorkspaceManager(tmp_path / 'data', make_assets(tmp_path))
    pid = manager.create_project('workspace_demo', owner='operator_a')['id']
    root = manager.project_root(pid)

    def publish(text=DOC, version='0.1.1', release='release_a', *, legacy_replay=False, **overrides):
        path = root / 'ontology' / REL
        path.write_text(text, encoding='utf-8')
        _git(root, 'add', 'ontology')
        _git(root, 'commit', '-qm', 'test: synthetic source', '--allow-empty')
        commit = _git(root, 'rev-parse', 'HEAD').strip()
        archive = tmp_path / (release + '.zip')
        ADAPTER.render(ReleaseSource(project_id=pid, commit=commit, tree=root, state_root=root,
            meta={'id':'package_demo', 'name':'workspace_demo'}, version=version, legacy_replay=legacy_replay), archive)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        ref = {'ontology_id':'package_demo', 'release_id':release, 'version':version,
               'digest':'sha256:' + digest, 'source_project_id':pid}
        release_store.save(manager.data_dir, pid, version, archive, {'commit':commit,
            'ontology_id':'package_demo', 'release_id':release, 'package_digest':digest, **overrides})
        target = tmp_path / release
        ADAPTER.materialize(archive, target)
        return ref, {REL:(target / 'ontology' / REL).read_bytes()}

    return manager, pid, root, publish


@pytest.mark.parametrize('legacy', [False, True])
def test_restores_original_primary_key_from_release_not_latest_source(published, legacy):
    manager, _, root, publish = published
    ref, files = publish(legacy_replay=legacy)
    before = files[REL]
    assert '# 字段' in before.decode() and ('| 主键 |' in before.decode()) != legacy
    (root / 'ontology' / REL).write_text(DOC.replace('合成编号', '尚未发布的合成修改'), encoding='utf-8')
    restored = restore_objects(manager, ref, files, actor='operator_a')
    assert restored[REL].decode() == DOC
    assert files[REL] == before
    assert '尚未发布' in (root / 'ontology' / REL).read_text(encoding='utf-8')


def test_composite_primary_key_is_preserved(published):
    manager, _, _, publish = published
    text = DOC.replace('合成状态 | 否', '合成状态 | 是')
    ref, files = publish(text)
    restored = restore_objects(manager, ref, files, actor='operator_a')
    fields = package_mapping.parse_object_doc(restored[REL].decode())['fields']
    assert [field['key'] for field in fields if field['primary']] == ['item_id', 'status']


def test_restored_object_uses_original_studio_and_checker(published, tmp_path):
    manager, _, _, publish = published
    ref, files = publish()
    restored = restore_objects(manager, ref, files, actor='operator_a')[REL].decode()
    root = tmp_path / 'restored'
    path = root / 'ontology' / REL
    path.parent.mkdir(parents=True)
    path.write_text(restored, encoding='utf-8')
    fields = studio._object_fields(restored.partition('# 对象属性清单')[2])
    assert [f['key'] for f in fields if f['primaryKey']] == ['item_id']
    result = studio.deterministic_check(root, 'ontology/' + REL, restored)
    assert not result['errors'] and not result['review']
    checker = contracts.default().ontology_checker
    assert not checker.check_object_primary_key(checker.load_doc(path, 'object'))


def test_missing_declared_primary_key_is_not_inferred(published):
    manager, _, _, publish = published
    ref, files = publish(DOC.replace('合成编号 | 是', '合成编号 | 否'))
    with pytest.raises(WorkspaceError, match='未明确声明主键') as caught:
        restore_objects(manager, ref, files, actor='operator_a')
    assert caught.value.code == 'dependency_metadata_unavailable'
    assert caught.value.details['path'] == REL


def test_missing_record_does_not_fall_back_to_head(published):
    manager, pid, _, publish = published
    ref, files = publish()
    (manager.data_dir / 'releases' / pid / '0.1.1.json').unlink()
    with pytest.raises(WorkspaceError, match='缺少对应的本地发布记录'):
        restore_objects(manager, ref, files, actor='operator_a')


@pytest.mark.parametrize('field,value', [('release_id','release_other'), ('package_digest','a' * 64)])
def test_mismatched_record_is_rejected(published, field, value):
    manager, _, _, publish = published
    ref, files = publish(**{field:value})
    with pytest.raises(WorkspaceError, match='发布记录与固定包摘要不一致'):
        restore_objects(manager, ref, files, actor='operator_a')


def test_different_published_body_is_rejected(published):
    manager, _, _, publish = published
    ref, files = publish()
    with pytest.raises(WorkspaceError, match='来源对象与该发布版本内容不一致'):
        restore_objects(manager, ref, {REL:files[REL].replace('合成编号'.encode(), b'changed')}, actor='operator_a')


def test_different_owner_cannot_read_source_commit(published):
    manager, _, _, publish = published
    ref, files = publish()
    with pytest.raises(WorkspaceError, match='来源项目不可访问'):
        restore_objects(manager, ref, files, actor='operator_b')


def test_unavailable_source_commit_is_reported(published, monkeypatch):
    from app.services.dependencies import materialize

    manager, _, _, publish = published
    ref, files = publish()
    from contextlib import contextmanager

    @contextmanager
    def unavailable(*_):
        yield from ()
        raise WorkspaceError('synthetic unavailable commit')

    monkeypatch.setattr(materialize, 'release_tree', unavailable)
    with pytest.raises(WorkspaceError, match='对应的来源提交不可读取'):
        restore_objects(manager, ref, files, actor='operator_a')


def test_legacy_candidate_keeps_local_fields_and_adopts_updated_source(published):
    manager, _, _, publish = published
    old_ref, old = publish(legacy_replay=True)
    new_ref, new = publish(DOC.replace('合成编号', '合成编号新版'), '0.1.2', 'release_b')
    # The published renderer omits the empty relation section, so the table is last.
    local = {REL:old[REL].rstrip() + '\n| local_note | 备注 | string | 否 | 合成备注 | | |\n'.encode()}
    model = contracts.default().onto_metamodel
    a = restore_objects(manager, old_ref, old, actor='operator_a')
    b = restore_objects(manager, new_ref, new, actor='operator_a')
    c = restore_local_objects(old, a, local, model)
    merged = merge_files(a, b, c, model)
    assert not merged['conflicts']
    result = merged['files'][REL].decode()
    assert '合成编号新版' in result and 'local_note' in result
    fields = package_mapping.parse_object_doc(result)['fields']
    assert [field['key'] for field in fields if field['primary']] == ['item_id']
    assert '合成编号新版'.encode() not in local[REL]


def test_legacy_customized_field_stays_explicit_conflict(published):
    manager, _, _, publish = published
    old_ref, old = publish()
    new_ref, new = publish(DOC.replace('合成编号', '上游合成说明'), '0.1.2', 'release_b')
    local = {REL:old[REL].replace('合成编号'.encode(), '本地合成说明'.encode())}
    model = contracts.default().onto_metamodel
    a = restore_objects(manager, old_ref, old, actor='operator_a')
    b = restore_objects(manager, new_ref, new, actor='operator_a')
    c = restore_local_objects(old, a, local, model)
    merged = merge_files(a, b, c, model, level='retain')
    assert [item['kind'] for item in merged['conflicts']] == ['modified_member']


def test_legacy_required_customization_is_not_silently_dropped(published):
    manager, _, _, publish = published
    ref, old = publish()
    restored = restore_objects(manager, ref, old, actor='operator_a')
    local = {REL:old[REL].replace('string | 是'.encode(), 'string | 否'.encode())}
    with pytest.raises(WorkspaceError, match='必填定义无法无损转换'):
        restore_local_objects(old, restored, local, contracts.default().onto_metamodel)


def test_original_field_layout_keeps_existing_behavior():
    original = '# 对象属性清单\n| 中文名称 | 英文名称 | 类型 | 主键 |\n| --- | --- | --- | --- |\n| 编号 | item_id | string | 是 |\n'
    assert studio._object_fields(original)[0]['primaryKey']
    assert studio_form._apply_fields(original, [{'name':'编号', 'column':'item_id', 'type':'string'}]) == original


def test_creation_and_update_use_restored_objects_with_full_check(published, tmp_path, monkeypatch):
    from app.services import hub_packages
    from app.services.dependencies import DependencyCatalog, load_lock
    from app.services.dependencies.creation import create
    from app.services.dependencies import operations
    from app.kernel.writepath import ChangeTx, Origin
    from tests.pack_helpers import make_pack

    manager, source_id, _, publish = published
    old_ref, _ = publish()
    new_ref, _ = publish(DOC.replace('合成编号', '合成编号新版'), '0.1.2', 'release_b')
    pack = make_pack(tmp_path / 'packs', 'synthetic-builder', '1.0.0',
        files={'commands/synthetic-builder-init.md':'合成初始化\n'}, contributes={
        'settings':[{'key':'mode', 'type':'enum', 'choices':['extend','custom'], 'default':'extend', 'one_way':True}],
        'protect':{'dependency':'public', 'level_from':'mode', 'levels':{'extend':'readonly','custom':'retain'}, 'state_format':1},
        'create_options':[{'id':'inherit', 'title':'继承公共本体', 'dependency':'public', 'init':'/synthetic-builder-init'}]})
    manager.packs.repository.install(pack, origin='upload', by='operator_a')
    manager.packs.repository.set_channel('synthetic-builder', 'stable', '1.0.0')
    refs = {'release_a':old_ref, 'release_b':new_ref}
    monkeypatch.setattr(hub_packages, 'association', lambda *_:{'ontology_id':'package_demo'})
    def release_info(_method, path, *_args, **_kwargs):
        reference = refs.get(path.rsplit('/', 1)[-1])
        assert reference is not None
        return {'package_digest': reference['digest'].removeprefix('sha256:'),
                'version': reference['version']}

    monkeypatch.setattr(hub_packages, 'call', release_info)

    def download(_package, release, _token, dest):
        import shutil

        reference = refs.get(release)
        assert reference is not None
        shutil.copyfile(release_store.get(manager.data_dir, source_id, reference['version'])[0], dest)

    monkeypatch.setattr(hub_packages, 'download', download)
    catalog = DependencyCatalog(manager)
    for release, ref in refs.items():
        catalog.transition(source_id, ref, action='notify', request_id='notify_' + release)
    meta = create(manager, {'request_id':'create_demo','name':'project_beta','option':'inherit',
        'source':{**old_ref,'pack':'synthetic-builder'},'settings':{'mode':'extend'}},
        token='synthetic-token',subject='synthetic-subject',actor='operator_a')
    pid, root = meta['id'],manager.project_root(meta['id'])
    assert (root / 'ontology' / REL).read_text(encoding='utf-8') == DOC
    assert (root / '.onto/base/public' / REL).read_text(encoding='utf-8') == DOC
    local = DOC.replace('\n\n# 关联对象', '\n| 备注 | local_note | 合成备注 | 否 | string | 无 | 无 |\n\n# 关联对象')
    with ChangeTx(manager,pid,Origin('studio','operator_a')) as tx:
        tx.write('ontology/' + REL,local)
        tx.commit('test: synthetic local attribute')
    batch = operations.begin(manager,pid,'public',release_id='release_b',token='synthetic-token',
                             actor='operator_a',request_id='begin_demo')['update']
    result = operations.finish(manager,pid,batch['update_id'],token='synthetic-token',actor='operator_a',request_id='finish_demo')
    assert result['status'] == 'completed'
    assert load_lock(root)['deps']['public']['release_id'] == 'release_b'
    text = (root / 'ontology' / REL).read_text(encoding='utf-8')
    assert 'local_note' in text and '合成编号新版' in text
    assert [f['key'] for f in package_mapping.parse_object_doc(text)['fields'] if f['primary']] == ['item_id']
