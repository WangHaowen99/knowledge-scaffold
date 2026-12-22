"""Real Hub2 storage and diff validation, with synthetic identity/network adapters."""
import io
from pathlib import Path
import sys
import zipfile

import pytest
from cryptography.fernet import Fernet

from evaluation.core import Config, digest
from evaluation.packages import Packages, unpack
from evaluation.store import Store as EvaluationStore
from test_evaluation import synthetic_package

# Test-only import of the public Hub implementation, never a runtime dependency.
HUB_BACKEND=Path(__file__).resolve().parents[2]/'knowledge-hub/backend'
sys.path.append(str(HUB_BACKEND))
from hub.storage import Store
from hub.package_store import PackageStore
from hub.user_auth import Identity
from hub.package_contract import PublishBody


def with_sql_resource(raw, content):
    """Add one synthetic SQL auxiliary resource without changing other package bytes."""
    source = io.BytesIO(raw)
    output = io.BytesIO()
    with zipfile.ZipFile(source) as archive, zipfile.ZipFile(output, 'w') as rewritten:
        for info in archive.infolist():
            rewritten.writestr(info, archive.read(info.filename))
        rewritten.writestr('knowledge_package_demo/scripts/nested/query.SQL', content)
    return output.getvalue()


def test_real_hub_refuses_new_snapshots_and_mapping_updates(tmp_path, monkeypatch):
    hub=PackageStore(Store(tmp_path/'hub'))
    owner='synthetic-owner'
    actor=Identity(owner,'consumer')
    sql=b'\xef\xbb\xbf-- synthetic evaluation resource\r\nSELECT 1;\r\n'
    raw=with_sql_resource(synthetic_package(),sql)
    payload=dict(request_id='base_demo',ontology_id='knowledge_package_demo',change_type='external_import',input_digest=digest(raw),version='0.1.1',kind='release')
    reserved,_=hub.reserve(PublishBody(**payload).model_dump(),actor)
    hub.upload('base_demo',actor,io.BytesIO(raw),digest(raw))
    base=hub.commit('base_demo',actor)
    evaluation=Identity(owner,'evaluation')

    class HubHTTP:
        def request(self,method,url,path,**kwargs):
            pid,rid=path.split('/')[3],path.split('/')[5]
            return hub.release(pid,rid,owner)[1].read_bytes()
        def json(self,method,url,path,**kwargs):
            if path.startswith('/api/packages/'):
                parts=path.split('/')
                return hub.release(parts[3],parts[5],owner)[0]
            if path=='/api/package-publish-requests':
                return hub.reserve(PublishBody(**kwargs['json']).model_dump(),evaluation)[0]
            key=path.split('/')[3]
            if path.endswith('/content'):
                return hub.upload(key,evaluation,io.BytesIO(kwargs['files']['file'][1]),kwargs['headers']['X-Package-Digest'])
            if path.endswith('/commit'): return hub.commit(key,evaluation)
            raise AssertionError(path)

    config=Config(tmp_path/'evaluation',hub_url='https://hub.example.com',hub_token='synthetic-service',encryption_key=Fernet.generate_key().decode())
    store=EvaluationStore(config.data_dir,config.encryption_key)
    client=Packages(config,HubHTTP(),store)
    from hub.package_contract import PackageError
    from evaluation.core import Failure
    with pytest.raises(Failure) as rejected:
        client.replay_publication(owner, 'missing', 'synthetic-user', 'retired_demo')
    assert rejected.value.code == 'publication_retired'
    for kind in ('evaluation_snapshot', 'release'):
        with pytest.raises(PackageError) as rejected:
            client.call('POST', '/api/package-publish-requests', 'synthetic-user', json=dict(
                request_id='retired_' + kind, ontology_id=base['ontology_id'], change_type='mapping_update',
                kind=kind, base_release_id=base['release_id'], base_digest=base['package_digest'], input_digest=digest(raw)))
        assert rejected.value.code == 'publication_retired'
    assert hub.listing(base['ontology_id'], owner)['total'] == 1
    assert hub.listing(base['ontology_id'], owner, 'evaluation_snapshot')['total'] == 0
    assert hub.release(base['ontology_id'],base['release_id'],owner)[1].read_bytes() == raw
    store.db.close()
