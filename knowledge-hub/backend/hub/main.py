"""Knowledge package Hub HTTP API."""
from pathlib import Path
from contextlib import asynccontextmanager
import os

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse, JSONResponse

from .storage import HubError, Store
from .limits import UploadLimit
from .maintenance import Maintenance, QueryMaintenance
from .package_contract import PackageError
from .query_credentials import QueryCredentials

DATA_DIR = Path(os.environ.get('HUB_DATA_DIR', '/data/knowledge-hub'))
store = Store(DATA_DIR,
             pending_ttl=int(os.environ.get('HUB_PENDING_TTL_SECONDS', 7 * 86400)),
             max_members=int(os.environ.get('HUB_MAX_MEMBERS', 10000)),
             max_file=int(os.environ.get('HUB_MAX_FILE_BYTES', 256 * 1024**2)),
             max_bytes=int(os.environ.get('HUB_MAX_UPLOAD_BYTES', 256 * 1024**2)),
             max_expanded=int(os.environ.get('HUB_MAX_EXPANDED_BYTES', 1024 * 1024**2)))


@asynccontextmanager
async def lifespan(app):
    with store.lock():
        store.recover_all()
        QueryCredentials(store).prune()
    worker = Maintenance(store, float(os.environ.get('HUB_MAINTENANCE_INTERVAL_SECONDS', '60')))
    app.state.hub_maintenance = worker
    worker.start()
    try:
        yield
    finally:
        import asyncio
        await asyncio.to_thread(worker.close)
        app.state.hub_maintenance = None


app = FastAPI(title='Knowledge Package Hub', version='0.1.0', lifespan=lifespan)
app.add_middleware(UploadLimit, max_bytes=store.max_bytes + 1024**2)
app.add_middleware(QueryMaintenance)


def error_response(exc):
    if isinstance(exc, PackageError):
        return JSONResponse(status_code=exc.status, content=exc.payload())
    return JSONResponse(status_code=exc.status, content={'error': str(exc)})


@app.exception_handler(HubError)
async def hub_error_handler(request: Request, exc: HubError):
    return error_response(exc)


@app.get('/api/health')
def health():
    import shutil
    free = shutil.disk_usage(DATA_DIR).free
    return {'ok': True, 'service': 'knowledge-hub', 'free_bytes': free}


class FileStreamResponse(StreamingResponse):
    def __init__(self, handle, *args, **kwargs):
        self.handle = handle
        super().__init__(*args, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.handle.close()


def stream_file(source, filename, digest, media_type='application/octet-stream'):
    from urllib.parse import quote
    handle = source.open('rb') if isinstance(source, Path) else source
    try:
        chunks = iter(lambda: handle.read(1024 * 1024), b'')
        return FileStreamResponse(handle, chunks, media_type=media_type,
                                  headers={'X-Package-Digest': digest,
                                           'Content-Disposition': "attachment; filename*=UTF-8''" + quote(filename)})
    except BaseException:
        handle.close()
        raise


from .package_routes import create_router
from fastapi.exceptions import RequestValidationError

app.include_router(create_router(lambda: store, stream_file))


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    if request.url.path.startswith(('/api/packages', '/api/package-metadata',
                                    '/api/package-publish-requests', '/api/package-delegations',
                                    '/api/package-query-credentials')):
        return JSONResponse(status_code=422, content=PackageError(
            'invalid_request', 'Invalid package request', 422).payload())
    from fastapi.exception_handlers import request_validation_exception_handler
    return await request_validation_exception_handler(request, exc)
