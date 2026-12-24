"""Read-path regressions with synthetic packages and identities only."""
import asyncio
import io
import posixpath
from unittest.mock import patch

import pytest

from hub.package_contract import PackageError
from hub.package_queries import PackageQueries
from hub.package_store import PackageStore
from hub.user_auth import Identity, subject_id
from test_packages import api, archive, publish, store, userinfo


def test_detail_and_summary_do_not_open_archive(store):
    receipt = publish(store)
    (store.archived(receipt) / 'package.zip').unlink()
    query = PackageQueries(store.io)
    assert query.summary('ontology_demo', 'synthetic-owner') == receipt
    assert query.release('ontology_demo', receipt['release_id'], 'synthetic-owner') == receipt
    with pytest.raises(PackageError) as error:
        query.download('ontology_demo', receipt['release_id'], 'synthetic-owner')
    assert error.value.code == 'archive_integrity'


def test_three_reads_return_under_global_lock(api):
    from hub import main
    client, headers = api
    owner = subject_id('https://service.example.net', 'operator_a')
    packages = PackageStore(main.store)
    raw = archive()
    receipt = publish(packages, raw, identity=Identity(owner, 'consumer'))
    base = '/api/packages/ontology_demo'
    version = posixpath.join(base, 'releases', receipt['release_id'])
    download = posixpath.join(version, 'package')
    with main.store.lock(), patch.object(main.store, 'recover_all', side_effect=AssertionError('Unexpected recovery')):
        with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo()):
            assert client.get(base, headers=headers['consumer']).json() == {
                **receipt, 'recommended_release_id': None, 'recommended_override': False,
            }
            assert client.get(version, headers=headers['consumer']).json() == receipt
            response = client.get(download, headers=headers['consumer'])
            assert response.status_code == 200 and response.content == raw
            assert response.headers['content-length'] == str(len(raw))
            assert response.headers['x-package-digest'] == receipt['package_digest']
        with patch('hub.user_auth.urllib.request.OpenerDirector.open', side_effect=lambda *a, **k: userinfo('operator_b')):
            for path in (base, version, download):
                assert client.get(path, headers=headers['consumer']).status_code == 404


def test_download_keeps_verified_handle_after_path_replacement(store):
    raw = archive()
    receipt = publish(store, raw)
    query = PackageQueries(store.io)
    _, handle = query.download('ontology_demo', receipt['release_id'], 'synthetic-owner')
    path = store.archived(receipt) / 'package.zip'
    path.unlink()
    path.write_bytes(b'Synthetic replacement')
    try:
        assert handle.read() == raw
    finally:
        handle.close()


def test_corrupt_download_closes_handle(store):
    receipt = publish(store)
    path = store.archived(receipt) / 'package.zip'
    path.write_bytes(b'Synthetic corruption')
    handle = path.open('rb')
    with patch('pathlib.Path.open', return_value=handle):
        with pytest.raises(PackageError) as error:
            # Isolate target open without interfering with JSON reads.
            query = PackageQueries(store.io)
            with patch.object(query, 'release', return_value=receipt):
                query.download('ontology_demo', receipt['release_id'], 'synthetic-owner')
    assert error.value.code == 'archive_integrity' and handle.closed


def test_deletion_between_receipt_and_open_returns_deleted(store):
    receipt = publish(store)
    query = PackageQueries(store.io)
    def deleted(*args):
        store.delete('ontology_demo', 'synthetic-owner')
        return receipt
    with patch.object(query, 'release', side_effect=deleted):
        with pytest.raises(PackageError) as error:
            query.download('ontology_demo', receipt['release_id'], 'synthetic-owner')
    assert error.value.status == 410


@pytest.mark.parametrize('fail', [False, True])
def test_stream_closes_handle_on_success_or_send_failure(api, fail):
    from hub.main import stream_file
    handle = io.BytesIO(b'Synthetic bytes')
    response = stream_file(handle, 'knowledge_package_demo.zip', 'a' * 64)
    async def send(message):
        if fail:
            raise RuntimeError('Synthetic send failure')
    async def receive():
        return {'type': 'http.disconnect'}
    async def run():
        await response({'type': 'http', 'asgi': {'spec_version': '2.4'}}, receive, send)
    if fail:
        with pytest.raises(RuntimeError):
            asyncio.run(run())
    else:
        asyncio.run(run())
    assert handle.closed


def test_stream_closes_on_cancellation_before_first_chunk(api):
    from hub.main import stream_file
    handle = io.BytesIO(b'Synthetic bytes')
    response = stream_file(handle, 'knowledge_package_demo.zip', 'a' * 64)
    async def send(message):
        raise asyncio.CancelledError
    async def receive():
        return {'type': 'http.disconnect'}
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(response({'type': 'http', 'asgi': {'spec_version': '2.4'}}, receive, send))
    assert handle.closed
