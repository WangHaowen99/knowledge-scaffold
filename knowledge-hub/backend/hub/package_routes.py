"""Hub routes; authentication is independent of project/workspace services."""
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict

from .package_changes import open_member
from .package_contract import ChangeSummaryUpdateBody, DelegationBody, GrantBody, Kind, PackageError, PublishBody, QualityEvidenceBody
from .package_store import PackageStore, public, request_public
from .package_queries import PackageQueries
from .mappings import register_routes, runtime_status
from .query_credentials import QueryCredentials
from .storage import ArchiveValidationError, HubError, read_json, digest
from .user_auth import authenticate, require_direct, validate_targets


class QueryCredentialBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ttl_days: Literal[1, 7, 30] | None = 1


def stream_archive_member(package_path, ontology_id, path):
    digest_archive, digest_stream, _ = open_member(package_path, ontology_id, path)
    try:
        import hashlib
        file_digest = hashlib.file_digest(digest_stream, 'sha256').hexdigest()
    finally:
        digest_stream.close()
        digest_archive.close()
    archive, stream, info = open_member(package_path, ontology_id, path)

    def chunks():
        try:
            yield from iter(lambda: stream.read(1024 * 1024), b'')
        finally:
            stream.close()
            archive.close()

    filename = Path(path).name
    return StreamingResponse(chunks(), media_type='application/octet-stream', headers={
        'Content-Length': str(info.file_size),
        'X-File-Digest': file_digest,
        'X-Content-Type-Options': 'nosniff',
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(filename),
    })


def create_router(get_store, stream_file):
    router = APIRouter(tags=['packages'])

    @contextmanager
    def operation(request, *, allow_service_only=False):
        # Online user validation may involve the account service; keep that network wait
        # outside the Hub's storage lock. Delegation nonce consumption remains serialized.
        identity = authenticate(request, allow_service_only=allow_service_only)
        store = get_store()
        try:
            with store.lock():
                PackageStore(store).authorize_delegation(identity)
                store.recover_pending()
                yield PackageStore(store), identity
        except PackageError:
            raise
        except ArchiveValidationError as exc:
            raise PackageError('invalid_package', str(exc), exc.status) from exc
        except HubError as exc:
            raise PackageError('package_error', 'Package operation failed', exc.status) from exc
        except (OSError, ValueError, KeyError) as exc:
            raise PackageError('storage_unavailable', 'Package storage unavailable', 503, 'storage') from exc

    @contextmanager
    def query(request, response=None, *, allow_query_credential=False):
        try:
            store = get_store()
            credentials = QueryCredentials(store) if allow_query_credential else None
            actor = authenticate(request, query_credentials=credentials)
            if actor.query_credential:
                response.headers['Cache-Control'] = 'no-store'
            else:
                require_direct(actor)
            request.scope['hub_query_complete'] = True
            yield PackageQueries(store), actor
        except PackageError:
            raise
        except HubError as exc:
            raise PackageError('package_error', 'Package operation failed', exc.status) from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PackageError('storage_unavailable', 'Package storage unavailable', 503, 'storage') from exc

    register_routes(router, operation)

    @router.get('/api/packages/{ontology_id}/mappings/{mapping_id}/availability')
    def availability(ontology_id: str, mapping_id: str, content_digest: str, request: Request):
        return runtime_status(get_store(), request, ontology_id, mapping_id, content_digest)

    @contextmanager
    def manage_credentials(request, response):
        actor = authenticate(request, manage_query_credentials=True)
        response.headers['Cache-Control'] = 'no-store'
        try:
            yield QueryCredentials(get_store()), actor
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PackageError('storage_unavailable', 'Query credential storage unavailable', 503, 'storage') from exc

    @router.post('/api/package-query-credentials', status_code=201)
    def issue_query_credential(body: QueryCredentialBody, request: Request, response: Response):
        with manage_credentials(request, response) as (credentials, actor):
            return credentials.issue(actor, body.ttl_days)

    @router.get('/api/package-query-credentials')
    def list_query_credentials(request: Request, response: Response):
        with manage_credentials(request, response) as (credentials, actor):
            return {'items': credentials.active(actor.subject)}

    @router.delete('/api/package-query-credentials/{credential_id}')
    def revoke_query_credential(credential_id: str, request: Request, response: Response):
        with manage_credentials(request, response) as (credentials, actor):
            return credentials.revoke(credential_id, actor)

    @router.post('/api/package-publish-requests')
    def reserve(body: PublishBody, request: Request):
        with operation(request) as (store, actor):
            result, created = store.reserve(body.model_dump(), actor)
            return JSONResponse(result, status_code=201 if created else 200)

    @router.post('/api/package-delegations')
    def create_delegation(body: DelegationBody, request: Request):
        with operation(request) as (store, actor):
            return store.register_delegation(body.model_dump(), actor)

    @router.get('/api/package-delegations/{delegation_id}')
    def get_delegation(delegation_id: str, request: Request):
        with operation(request) as (store, actor):
            return store.delegation(delegation_id, actor)

    @router.delete('/api/package-delegations/{delegation_id}')
    def delete_delegation(delegation_id: str, request: Request):
        with operation(request) as (store, actor):
            return store.revoke_delegation(delegation_id, actor)

    @router.put('/api/package-publish-requests/{request_id}/content')
    def upload(request_id: str, request: Request, file: UploadFile = File(...),
               package_digest: str = Header(..., alias='X-Package-Digest')):
        with operation(request) as (store, actor):
            return store.upload(request_id, actor, file.file, package_digest)

    @router.post('/api/package-publish-requests/{request_id}/commit')
    def commit(request_id: str, request: Request):
        with operation(request) as (store, actor):
            return store.commit(request_id, actor)

    @router.get('/api/package-publish-requests/{request_id}')
    def status(request_id: str, request: Request):
        with operation(request) as (store, actor):
            return request_public(store.get_request(request_id, actor))

    @router.get('/api/package-metadata/{ontology_id}/changes')
    def package_changes(ontology_id: str, request: Request,
                        offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with query(request) as (store, actor):
            return store.change_listing(ontology_id, actor.subject, offset, limit)

    @router.get('/api/package-metadata/{ontology_id}/changes/{release_id}')
    def package_change(ontology_id: str, release_id: str, request: Request, response: Response):
        with query(request, response, allow_query_credential=True) as (store, actor):
            return store.change_release(ontology_id, release_id, actor.subject)

    @router.put('/api/package-metadata/{ontology_id}/changes/{release_id}/summary')
    def update_package_change_summary(ontology_id: str, release_id: str, body: ChangeSummaryUpdateBody,
                                      request: Request):
        with operation(request, allow_service_only=True) as (store, actor):
            return store.update_change_summary(ontology_id, release_id, actor, body.model_dump())

    @router.get('/api/package-metadata/{ontology_id}/releases/{release_id}/service-package')
    def service_package_content(ontology_id: str, release_id: str, request: Request):
        with operation(request, allow_service_only=True) as (store, actor):
            if actor.service != 'modeling':
                raise PackageError('service_forbidden', 'Only modeling can download release archives for summary tasks',
                                   403, 'authorization')
            if actor.subject:
                receipt, path = store.release(ontology_id, release_id, actor.subject)
            else:
                receipt, path = store.release_for_summary_task(ontology_id, release_id)
            response = stream_file(path, receipt['filename'], receipt['package_digest'], 'application/zip')
            response.headers['Content-Length'] = str(receipt['size'])
            return response

    category_pattern = r'^(objects|operations|solver|rules|metrics|scripts|mappings|manifest|index|other)$'

    def _change_files_filters(
        status: str | None = Query(None, pattern=r'^(added|deleted|modified)$'),
        category: str | None = Query(None, pattern=category_pattern),
        search: str = Query('', alias='query', max_length=128),
        offset: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=100),
    ):
        return {'status': status, 'category': category, 'query': search, 'offset': offset, 'limit': limit}

    def _release_files_filters(
        category: str | None = Query(None, pattern=category_pattern),
        search: str = Query('', alias='query', max_length=128),
        offset: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=100),
    ):
        return {'category': category, 'query': search, 'offset': offset, 'limit': limit}

    @router.get('/api/package-metadata/{ontology_id}/changes/{release_id}/files')
    def package_change_files(ontology_id: str, release_id: str, request: Request,
                             filters: dict = Depends(_change_files_filters)):
        with query(request) as (store, actor):
            return store.change_files(ontology_id, release_id, actor.subject, **filters)

    @router.get('/api/package-metadata/{ontology_id}/changes/{release_id}/file')
    def package_change_file(ontology_id: str, release_id: str, request: Request,
                            path: str = Query(..., min_length=1, max_length=1024)):
        with query(request) as (store, actor):
            return store.change_file(ontology_id, release_id, actor.subject, path)

    @router.get('/api/package-metadata/{ontology_id}/releases/{release_id}/files')
    def package_release_files(ontology_id: str, release_id: str, request: Request,
                              filters: dict = Depends(_release_files_filters)):
        with query(request) as (store, actor):
            return store.release_files(ontology_id, release_id, actor.subject, **filters)

    @router.get('/api/package-metadata/{ontology_id}/releases/{release_id}/file')
    def package_release_file(ontology_id: str, release_id: str, request: Request,
                             path: str = Query(..., min_length=1, max_length=1024)):
        with operation(request) as (store, actor):
            require_direct(actor)
            _, package_path = store.release(ontology_id, release_id, actor.subject)
            return stream_archive_member(package_path, ontology_id, path)

    @router.get('/api/package-metadata/{ontology_id}/releases/{release_id}/package')
    def package_release_content(ontology_id: str, release_id: str, request: Request):
        with operation(request) as (store, actor):
            require_direct(actor)
            receipt, path = store.release(ontology_id, release_id, actor.subject)
            response = stream_file(path, receipt['filename'], receipt['package_digest'], 'application/zip')
            response.headers['Content-Length'] = str(receipt['size'])
            return response

    @router.get('/api/packages')
    def packages(request: Request, response: Response,
                 offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with query(request, response, allow_query_credential=True) as (store, actor):
            return store.packages(actor.subject, offset, limit)

    @router.get('/api/packages/{ontology_id}/releases')
    def releases(ontology_id: str, request: Request, response: Response, kind: Kind = 'release',
                 offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with query(request, response, allow_query_credential=True) as (store, actor):
            if actor.query_credential and kind != 'release':
                raise PackageError('query_credential_forbidden', 'Query credential permits formal releases only',
                                   403, 'authorization')
            return store.listing(ontology_id, actor.subject, kind, offset, limit)

    @router.get('/api/packages/{ontology_id}/releases/{release_id}')
    def release(ontology_id: str, release_id: str, request: Request):
        with query(request) as (store, actor):
            return store.release(ontology_id, release_id, actor.subject)

    @router.get('/api/packages/{ontology_id}/releases/{release_id}/package')
    def download(ontology_id: str, release_id: str, request: Request):
        with query(request) as (store, actor):
            receipt, handle = store.download(ontology_id, release_id, actor.subject)
            try:
                response = stream_file(handle, receipt['filename'], receipt['package_digest'], 'application/zip')
                response.headers['Content-Length'] = str(receipt['size'])
                return response
            except BaseException:
                handle.close()
                raise

    @router.post('/api/packages/{ontology_id}/releases/{release_id}/quality-evidence')
    def write_quality_evidence(ontology_id: str, release_id: str, body: QualityEvidenceBody, request: Request):
        with operation(request) as (store, actor):
            require_direct(actor)
            if actor.service != 'evaluation':
                raise PackageError('service_forbidden', 'Service capability denied', 403, 'authorization')
            result = store.write_quality_evidence(
                ontology_id, release_id, actor.subject, body.model_dump(by_alias=True))
            return JSONResponse(result, status_code=201)

    @router.get('/api/packages/{ontology_id}/releases/{release_id}/quality-evidence')
    def read_quality_evidence(ontology_id: str, release_id: str, request: Request,
                              revision: int | None = Query(None, ge=1)):
        with operation(request) as (store, actor):
            if actor.delegation_id and actor.delegation_ontology_id != ontology_id:
                raise PackageError('delegation_target_mismatch', 'Delegation does not allow this package', 403, 'authorization')
            return store.read_quality_evidence(ontology_id, release_id, actor.subject, revision)

    @router.get('/api/packages/{ontology_id}')
    def summary(ontology_id: str, request: Request):
        with query(request) as (store, actor):
            result = store.summary(ontology_id, actor.subject)
            rec_id, rec_override = store.recommended_release(ontology_id)
            return {**result, 'recommended_release_id': rec_id, 'recommended_override': rec_override}

    @router.delete('/api/packages/{ontology_id}')
    def delete(ontology_id: str, request: Request):
        with operation(request) as (store, actor):
            require_direct(actor)
            return store.delete(ontology_id, actor.subject)

    @router.get('/api/packages/{ontology_id}/authorized-users')
    def users(ontology_id: str, request: Request,
              offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with operation(request) as (store, actor):
            require_direct(actor)
            return store.authorized_users(ontology_id, actor.subject, offset, limit)

    @router.put('/api/packages/{ontology_id}/authorized-users')
    def grant(ontology_id: str, body: GrantBody, request: Request):
        with operation(request) as (store, actor):
            require_direct(actor)
            store.owned(ontology_id, actor.subject)
            targets = validate_targets([user.model_dump() for user in body.users])
            return store.grant(ontology_id, actor.subject, targets)

    @router.delete('/api/packages/{ontology_id}/authorized-users/{subject_id}')
    def revoke(ontology_id: str, subject_id: str, request: Request):
        with operation(request) as (store, actor):
            return store.revoke(ontology_id, actor.subject, subject_id)

    def resource_access(store, actor, ontology_id, write=False):
        store.owned(ontology_id, actor.subject)
        if write and actor.service != 'modeling':
            raise PackageError('service_forbidden', 'Service capability denied', 403, 'authorization')
        root = store.root_of(ontology_id)
        store.io.recover(root)
        return root / 'resources-current'

    @router.put('/api/packages/{ontology_id}/resources/current')
    def resources(ontology_id: str, request: Request, file: UploadFile = File(...),
                  generation: int = Header(..., alias='X-Resource-Generation', ge=1),
                  resource_digest: str = Header(..., alias='X-Resource-Digest', pattern=r'^[a-f0-9]{64}$')):
        with operation(request) as (store, actor):
            resource_access(store, actor, ontology_id, write=True)
            return store.io.resources(ontology_id, generation, file.file, resource_digest)

    @router.delete('/api/packages/{ontology_id}/resources/current')
    def clear_resources(ontology_id: str, request: Request,
                        generation: int = Header(..., alias='X-Resource-Generation', ge=1)):
        with operation(request) as (store, actor):
            resource_access(store, actor, ontology_id, write=True)
            return store.io.clear_resources(ontology_id, generation)

    @router.get('/api/packages/{ontology_id}/resources/current')
    def current_resources(ontology_id: str, request: Request,
                          offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with operation(request) as (store, actor):
            root = resource_access(store, actor, ontology_id)
            value = read_json(root / 'receipt.json', dict(generation=0, digest=None, files=[]))
            page = store.page(value['files'], offset, limit)
            return {**value, 'ontology_id': ontology_id, 'files': page.pop('items'), **page}

    @router.get('/api/packages/{ontology_id}/resources/current/{file_id}')
    def resource_download(ontology_id: str, file_id: str, request: Request):
        with operation(request) as (store, actor):
            root = resource_access(store, actor, ontology_id)
            value = read_json(root / 'receipt.json', {'files': []})
            row = next((row for row in value['files'] if row['id'] == file_id), None)
            if not row:
                raise PackageError('not_found', 'Resource not found', 404)
            path = root / row['path']
            if not path.is_file() or digest(path) != row['digest']:
                raise PackageError('archive_integrity', 'Resource integrity failure', 503)
            return stream_file(path, Path(row['path']).name, row['digest'])

    return router
