"""Synthetic multi-package regression for both inheritance modes."""

import hashlib
import json
import shutil
from typing import NamedTuple

import pytest

from app import config
from app.kernel.writepath import ChangeTx, Origin
from app.services import hub_packages, release_store
from app.services.dependencies import DependencyCatalog, UpdateStore, base_files, load_lock
from app.services.dependencies import operations
from app.services.dependencies.creation import create
from app.services.dependencies.lifecycle import restore_member
from app.services.dependencies.protection import OVERRIDES_REL
from app.services.packs import project_settings
from app.services.publish.ontology_package import ADAPTER
from app.services.publish.spi import ReleaseSource
from app.services.workspace import WorkspaceError, WorkspaceManager, _git
from tests.pack_helpers import make_assets, make_pack
from tests.reuse_corpus import corpus, extended

PACK = 'synthetic-builder'
ACTOR = 'operator_a'


class DependencyMatrix(NamedTuple):
    manager: WorkspaceManager
    source: str
    first: dict
    write: object
    publish: object
    inherit: object


@pytest.fixture
def matrix(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'DATA_DIR', tmp_path / 'data')
    manager = WorkspaceManager(tmp_path / 'data', make_assets(tmp_path, version='0.6.3'))
    pack = make_pack(tmp_path / 'packs', PACK, '1.0.0', files={'commands/synthetic-init.md':'人工合成初始化\n'},
        contributes={'settings':[{'key':'mode','type':'enum','choices':['extend','custom'],'default':'extend','one_way':True}],
        'protect':{'dependency':'public','level_from':'mode','levels':{'extend':'readonly','custom':'retain'},'state_format':1},
        'create_options':[{'id':'inherit','title':'继承公共本体','dependency':'public','init':'/synthetic-init'}]})
    manager.packs.repository.install(pack, origin='upload', by=ACTOR)
    manager.packs.repository.set_channel(PACK,'stable','1.0.0')
    source = manager.create_project('project_public',owner=ACTOR)['id']
    refs, associations = {}, {}

    def write(pid, files):
        with ChangeTx(manager,pid,Origin('studio',ACTOR)) as tx:
            for rel,text in files.items():
                tx.write('ontology/' + rel,text)
            tx.commit('test: synthetic ontology corpus')

    def publish(pid, version, release, *, legacy_replay=False):
        root=manager.project_root(pid)
        commit=_git(root,'rev-parse','HEAD').strip()
        ontology='package_' + pid
        archive=tmp_path / (release + '.zip')
        ADAPTER.render(ReleaseSource(project_id=pid,commit=commit,tree=root,state_root=root,
            meta={'id':ontology,'name':'workspace_demo'},version=version,legacy_replay=legacy_replay),archive)
        digest=hashlib.sha256(archive.read_bytes()).hexdigest()
        ref={'ontology_id':ontology,'release_id':release,'version':version,'digest':'sha256:' + digest,'source_project_id':pid,'pack':PACK}
        release_store.save(manager.data_dir,pid,version,archive,{'commit':commit,'ontology_id':ontology,'release_id':release,'package_digest':digest})
        refs[(ontology,release)]=(ref,archive)
        associations[pid]={'ontology_id':ontology}
        DependencyCatalog(manager).transition(pid,ref,action='notify',request_id='notify_' + release)
        return ref

    def call(_method,path,*_args,**_kwargs):
        parts=path.split('/')
        ref=refs[(parts[3],parts[5])][0]
        return {**ref,'package_digest':ref['digest'].removeprefix('sha256:')}

    def download(ontology,release,_token,dest):
        shutil.copyfile(refs[(ontology,release)][1],dest)

    monkeypatch.setattr(hub_packages,'association',lambda pid,*_:associations.get(pid))
    monkeypatch.setattr(hub_packages,'call',call)
    monkeypatch.setattr(hub_packages,'download',download)
    write(source,corpus())
    first=publish(source,'0.1.1','release_first')

    def inherit(ref,mode,name):
        return create(manager,{'request_id':'create_' + name,'name':name,'source':ref,'option':'inherit',
            'settings':{'mode':mode}},token='synthetic-token',subject='synthetic-subject',actor=ACTOR)['id']

    return DependencyMatrix(manager,source,first,write,publish,inherit)


def update(manager,pid,release,request):
    return operations.begin(manager,pid,'public',release_id=release,token='synthetic-token',actor=ACTOR,request_id=request)['update']


@pytest.mark.parametrize('mode',['extend','custom'])
def test_large_package_all_entry_types_and_member_edit_boundaries(matrix,mode):
    manager,_,first,write,_,inherit=matrix
    pid=inherit(first,mode,'project_' + mode)
    root=manager.project_root(pid)
    assert len(base_files(root,'public')) == 48
    before=base_files(root,'public')
    local=extended(corpus())
    write(pid,local)
    assert base_files(root,'public') == before
    assert len(list((root/'ontology/object').glob('*.md'))) >= 13
    for n in range(1,13):
        rel=f'object/object_{n:02}.md'
        changed=(root/'ontology'/rel).read_text(encoding='utf-8').replace('合成名称','本地合成名称')
        if mode == 'extend':
            head=_git(root,'rev-parse','HEAD').strip()
            with pytest.raises(WorkspaceError,match='底座保护'):
                write(pid,{rel:changed})
            assert _git(root,'rev-parse','HEAD').strip() == head
        else:
            write(pid,{rel:changed})
    if mode == 'custom':
        records=json.loads((root/OVERRIDES_REL).read_text())['overrides']
        assert len(records) == 12
        restore_member(manager,pid,'public','ontology/object/object_01.md',json.dumps(['attributes','label']),
            actor=ACTOR,expected_head=_git(root,'rev-parse','HEAD').strip())
        assert 'scene_note' in (root/'ontology/object/object_01.md').read_text()
        assert len(json.loads((root/OVERRIDES_REL).read_text())['overrides']) == 11


@pytest.mark.parametrize('mode',['extend','custom'])
@pytest.mark.parametrize('kind',['object','operation','rule','metric','attribute','relation','rename'])
def test_large_package_rejects_inherited_deletions_atomically(matrix,mode,kind):
    manager,_,first,_,_,inherit=matrix
    pid=inherit(first,mode,'project_' + mode)
    root=manager.project_root(pid)
    path={'object':'object/object_01.md','operation':'operation/read_object_01.md',
          'rule':'rule/quantity_rule_01.md','metric':'metric/quantity_total_01.md'}.get(kind,'object/object_01.md')
    original=(root/'ontology'/path).read_text(encoding='utf-8')
    head=_git(root,'rev-parse','HEAD').strip()
    with pytest.raises(WorkspaceError,match='底座保护'):
        with ChangeTx(manager,pid,Origin('studio',ACTOR)) as tx:
            tx.write('ontology/rule/local_probe.md',corpus()['rule/quantity_rule_01.md'])
            if kind in ('object','operation','rule','metric','rename'):
                tx.remove('ontology/' + path)
                if kind == 'rename':tx.write('ontology/object/renamed_object.md',original)
            else:
                lines = []
                for line in original.splitlines():
                    removed_attribute = kind == 'attribute' and '| label |' in line
                    removed_relation = kind == 'relation' and '→ links_to' in line
                    if not (removed_attribute or removed_relation):
                        lines.append(line)
                tx.write('ontology/' + path,'\n'.join(lines) + '\n')
            tx.commit('test: rejected synthetic deletion')
    assert _git(root,'rev-parse','HEAD').strip() == head
    assert (root/'ontology'/path).read_text(encoding='utf-8') == original
    assert not (root/'ontology/rule/local_probe.md').exists()


@pytest.mark.parametrize('mode',['extend','custom'])
def test_large_update_cancel_retry_and_resolve_conflicts(matrix,mode):
    manager,source,first,write,publish,inherit=matrix
    pid=inherit(first,mode,'project_' + mode)
    root=manager.project_root(pid)
    local=extended(corpus())
    if mode == 'custom':
        for n in (1,2):
            rel=f'object/object_{n:02}.md'
            local[rel]=local[rel].replace('合成状态 |','本地合成状态 |')
        local['rule/quantity_rule_01.md']=local['rule/quantity_rule_01.md'].replace('quantity >= 0','quantity >= 1')
    write(pid,local)
    write(source,corpus(2))
    second=publish(source,'0.1.2','release_second')
    old_head=_git(root,'rev-parse','HEAD').strip()
    batch=update(manager,pid,second['release_id'],'begin_cancel')
    candidate=operations.preview(manager,pid,batch['update_id'],token='synthetic-token',actor=ACTOR)
    assert len(candidate['conflicts']) == (2 if mode == 'custom' else 0)
    UpdateStore(manager).cancel(pid,batch['update_id'],request_id='cancel_demo',actor=ACTOR)
    assert _git(root,'rev-parse','HEAD').strip() == old_head
    with pytest.raises(WorkspaceError):operations.preview(manager,pid,batch['update_id'],token='synthetic-token',actor=ACTOR)
    batch=update(manager,pid,second['release_id'],'begin_finish')
    candidate=operations.preview(manager,pid,batch['update_id'],token='synthetic-token',actor=ACTOR)
    if mode == 'custom':
        with pytest.raises(WorkspaceError,match='冲突'):
            operations.finish(manager,pid,batch['update_id'],token='synthetic-token',actor=ACTOR,request_id='reject_conflicts')
        choices={c['id']:('local' if 'object_01' in c['path'] else 'upstream') for c in candidate['conflicts']}
        candidate=operations.preview(manager,pid,batch['update_id'],token='synthetic-token',actor=ACTOR,choices=choices)
    assert not candidate['conflicts'] and not candidate['problems']
    done=operations.finish(manager,pid,batch['update_id'],token='synthetic-token',actor=ACTOR,request_id='finish_demo')
    assert done['status'] == 'completed'
    assert load_lock(root)['deps']['public']['version'] == '0.1.2'
    assert len(base_files(root,'public')) == 48
    for n in range(1,13):
        text=(root/f'ontology/object/object_{n:02}.md').read_text(encoding='utf-8')
        assert 'scene_note' in text and 'public_tag' in text
        assert ('本地合成状态' in text) == (mode == 'custom' and n == 1)
    assert (root/'ontology/object/local_object.md').is_file()
    if mode == 'custom':
        assert 'quantity >= 1' in (root/'ontology/rule/quantity_rule_01.md').read_text()


@pytest.mark.parametrize('mode',['extend','custom'])
def test_multilevel_inheritance_does_not_auto_update_descendants(matrix,mode):
    manager,source,first,write,publish,inherit=matrix
    child=inherit(first,mode,'project_child')
    write(child,extended(corpus()))
    child_ref=publish(child,'0.1.1','release_child')
    grandchild=inherit(child_ref,'extend','project_grandchild')
    grandroot=manager.project_root(grandchild)
    assert len(base_files(grandroot,'public')) == 49
    assert 'scene_note' in (grandroot/'ontology/object/object_01.md').read_text()
    before=_git(grandroot,'rev-parse','HEAD').strip()
    write(source,corpus(2))
    second=publish(source,'0.1.2','release_second')
    batch=update(manager,child,second['release_id'],'begin_child')
    operations.finish(manager,child,batch['update_id'],token='synthetic-token',actor=ACTOR,request_id='finish_child')
    assert _git(grandroot,'rev-parse','HEAD').strip() == before
    assert 'public_tag' not in (grandroot/'ontology/object/object_01.md').read_text()
    next_child=publish(child,'0.1.2','release_child_second')
    batch=update(manager,grandchild,next_child['release_id'],'begin_grandchild')
    operations.finish(manager,grandchild,batch['update_id'],token='synthetic-token',actor=ACTOR,request_id='finish_grandchild')
    assert 'public_tag' in (grandroot/'ontology/object/object_01.md').read_text()
    assert 'scene_note' in (grandroot/'ontology/object/object_01.md').read_text()


def test_ordinary_project_keeps_original_write_behavior(matrix):
    manager,source,_,write,_,_=matrix
    root=manager.project_root(source)
    write(source,{'object/object_01.md':corpus()['object/object_01.md'].replace('合成名称','普通项目合成名称')})
    with ChangeTx(manager,source,Origin('studio',ACTOR)) as tx:
        tx.remove('ontology/metric/quantity_total_06.md')
        tx.commit('test: ordinary project deletion')
    assert not load_lock(root)['deps']
    assert not (root/'.onto/base').exists()


@pytest.mark.parametrize('mode',['extend','custom'])
@pytest.mark.parametrize('kind',['operation','rule','metric','body','relation_note'])
def test_large_package_modification_rules_cover_all_document_types(matrix,mode,kind):
    manager,_,first,write,_,inherit=matrix
    pid=inherit(first,mode,'project_' + mode)
    root=manager.project_root(pid)
    rel={'operation':'operation/read_object_01.md','rule':'rule/quantity_rule_01.md',
         'metric':'metric/quantity_total_01.md'}.get(kind,'object/object_01.md')
    original=(root/'ontology'/rel).read_text(encoding='utf-8')
    if kind == 'relation_note':
        text=original.replace('links_to（parent_id → item_id）','links_to（parent_id → item_id；合成说明）')
    else:
        text=original.replace('人工合成','本地人工合成',1)
        if text == original:text=original.replace('读取 [[','本地读取 [[',1)
    if mode == 'extend':
        with pytest.raises(WorkspaceError,match='底座保护'):write(pid,{rel:text})
        assert (root/'ontology'/rel).read_text(encoding='utf-8') == original
    else:
        write(pid,{rel:text})
        assert (root/'ontology'/rel).read_text(encoding='utf-8') == text


@pytest.mark.parametrize('mode',['extend','custom'])
def test_large_package_allows_new_local_relation_without_changing_base(matrix,mode):
    manager,_,first,write,_,inherit=matrix
    pid=inherit(first,mode,'project_' + mode)
    root=manager.project_root(pid)
    old=base_files(root,'public')
    rel='object/object_01.md'
    text=(root/'ontology'/rel).read_text(encoding='utf-8')
    text+='- 当前对象 → local_link（parent_id → item_id）→ [[object_12]]\n'
    write(pid,{rel:text})
    assert base_files(root,'public') == old
    assert 'local_link' in (root/'ontology'/rel).read_text(encoding='utf-8')
