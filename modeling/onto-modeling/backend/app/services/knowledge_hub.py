# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""知识包 Hub 客户端（ADR-0098）：服务身份 + 用户令牌调用 Hub，流式上传下载；不落盘用户凭据。"""
from contextlib import contextmanager
from pathlib import Path
import fcntl
import hashlib
import hmac
import http.client
import json
import logging
import os
import socket
import shutil
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile

from .. import config
from . import package_mapping
from .workspace import WorkspaceError, WorkspaceManager, META_FILE

_log = logging.getLogger(__name__)


def configured():
    return bool(os.environ.get('ONTO_HUB_URL', '').strip())


def state_dir():
    path = Path(config.DATA_DIR) / 'hub-tasks'
    path.mkdir(parents=True, exist_ok=True)
    return path


def identifier(value):
    import re
    if not re.fullmatch(r'[\w][\w-]{0,127}', value):
        raise WorkspaceError('Hub 标识无效')
    return value


@contextmanager
def lock(key):
    with (state_dir() / f'{identifier(key)}.lock').open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, value):
    WorkspaceManager._atomic_write(Path(path), json.dumps(value, ensure_ascii=False, sort_keys=True).encode())


def file_digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def token_of(request):
    header = request.headers.get('authorization', '')
    return header[7:] if header.lower().startswith('bearer ') else request.query_params.get('token', '')


def hub_error_fields(data):
    """Keep only Hub's machine-readable error fields; the message stays local."""
    try:
        value = json.loads(data)
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    fields = {k: value[k] for k in ('code', 'phase') if isinstance(value.get(k), str) and len(value[k]) <= 64}
    if isinstance(value.get('retryable'), bool):
        fields['retryable'] = value['retryable']
    return fields


def call(method, path, token='', body=None, upload=None, headers=None, download=None,
         upload_name=None, checkpoint=None, timeout=None, response_limit=2 * 1024**2):
    """Bounded JSON responses; stream ZIP transfers without encoding them as JSON."""
    url = urllib.parse.urlsplit(os.environ.get('ONTO_HUB_URL', '').rstrip('/'))
    if url.scheme not in ('http', 'https') or not url.hostname or any((url.username, url.password)):
        raise WorkspaceError('知识包 Hub 未配置', 503, 'hub_unavailable')
    secret = os.environ.get('ONTO_HUB_SERVICE_TOKEN', '')
    if not secret:
        raise WorkspaceError('知识包 Hub 服务身份未配置', 503, 'hub_unavailable')
    conn_type = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
    request_timeout = float(timeout) if timeout is not None else 120.0
    if request_timeout <= 0:
        raise WorkspaceError('知识包比较处理超时，请缩小知识包后重试', 408, 'compare_timeout')
    deadline = time.monotonic() + request_timeout if timeout is not None else None
    conn = conn_type(url.hostname, url.port, timeout=request_timeout)
    deadline_timer = None
    transport_socket = None
    request_headers = {'X-Hub-Service-Token': secret, **(headers or {})}
    if token:
        request_headers['Authorization'] = f'Bearer {token}'
    payload = json.dumps(body).encode() if body is not None else b''
    prefix = suffix = b''
    if upload:
        boundary = uuid.uuid4().hex
        filename = (upload_name or Path(upload).name).replace('"', '_').replace("\r", "_").replace("\n", "_")
        prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                  'Content-Type: application/zip\r\n\r\n').encode()
        suffix = f'\r\n--{boundary}--\r\n'.encode()
        request_headers['Content-Type'] = f'multipart/form-data; boundary={boundary}'
        length = len(prefix) + Path(upload).stat().st_size + len(suffix)
    else:
        request_headers['Content-Type'] = 'application/json'
        length = len(payload)
    request_headers['Content-Length'] = str(length)

    def check_deadline():
        if checkpoint:
            checkpoint()
        if deadline is None:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise WorkspaceError(
                '知识包比较处理超时，请缩小知识包后重试',
                408,
                'compare_timeout',
            )
        active_socket = transport_socket or conn.sock
        if active_socket is not None:
            try:
                active_socket.settimeout(remaining)
            except OSError:
                # Connection: close responses may close the retained socket as
                # soon as the final body byte is consumed. That is a normal EOF
                # while the deadline is still valid; a timer-triggered close is
                # classified as timeout by the next deadline check.
                if time.monotonic() >= deadline:
                    raise WorkspaceError(
                        '知识包比较处理超时，请缩小知识包后重试',
                        408,
                        'compare_timeout',
                    )

    def read_bounded(response, limit):
        chunks = []
        total = 0
        reader = getattr(response, 'read1', response.read)
        while True:
            check_deadline()
            chunk = reader(min(64 * 1024, limit + 1 - total))
            check_deadline()
            if not chunk:
                return b''.join(chunks)
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                return b''.join(chunks)

    try:
        if deadline is not None:
            def abort_at_deadline():
                current_socket = transport_socket or conn.sock
                if current_socket is not None:
                    try:
                        current_socket.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

            deadline_timer = threading.Timer(request_timeout, abort_at_deadline)
            deadline_timer.daemon = True
            deadline_timer.start()
        check_deadline()
        # Fixed metadata routes already encode query values; preserving '%' avoids encoding file paths twice.
        conn.putrequest(method, urllib.parse.quote(url.path.rstrip('/') + path, safe='/?=&%'))
        for key, value in request_headers.items():
            conn.putheader(key, value)
        conn.endheaders()
        # HTTPConnection clears conn.sock after getresponse() for HTTP/1.0 and
        # Connection: close responses, while HTTPResponse keeps reading from a
        # file object backed by the same socket. Retain the socket explicitly so
        # the absolute deadline can still update and interrupt those reads.
        transport_socket = conn.sock
        if upload:
            conn.send(prefix)
            with Path(upload).open('rb') as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    check_deadline()
                    conn.send(chunk)
                    check_deadline()
            conn.send(suffix)
        elif payload:
            conn.send(payload)
        response = conn.getresponse()
        check_deadline()
        if response.status >= 300:
            raw_error = read_bounded(response, 65536)
            try:
                code = json.loads(raw_error).get('code', 'hub_error')
            except (ValueError, AttributeError):
                code = 'hub_error'
            messages = {'version_conflict': '包版本冲突：相同版本对应不同内容',
                        'package_deleted': 'Hub 知识包已删除',
                        'not_found': 'Hub 包不存在或当前用户无权访问',
                        'last_authorized_user': '不能撤销最后一名授权用户',
                        'delegation_revoked': '知识包发布授权已失效',
                        'delegation_target_mismatch': '知识包发布授权与目标不匹配',
                        'invalid_delegation': '知识包发布授权签名无效或已过期',
                        'delegation_replayed': '知识包发布授权请求已被使用',
                        'invalid_query_credential': '查询凭证无效、已过期或已销毁',
                        'query_credential_exists': '当前账号有效查询凭证已达上限（最多 3 个），到期或销毁后可重新生成',
                        'query_credential_forbidden': '查询凭证只能用于知识包的三类查询'}
            error = WorkspaceError(messages.get(code, f'知识包 Hub 请求失败（{response.status}）'),
                                   response.status, code if code in messages else 'hub_error')
            error.hub_error = hub_error_fields(raw_error)
            raise error
        if download is not None:
            target = Path(download)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('wb') as f:
                total = 0
                oversized = False
                reader = getattr(response, 'read1', response.read)
                while True:
                    check_deadline()
                    chunk = reader(64 * 1024)
                    check_deadline()
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > int(os.environ.get('ONTO_HUB_MAX_DOWNLOAD_BYTES', 256 * 1024**2)):
                        oversized = True
                        break
                    f.write(chunk)
            if oversized:
                # Close the file before unlinking so the same 413 path works on Windows.
                target.unlink(missing_ok=True)
                raise WorkspaceError('Hub 下载超过限制', 413)
            expected = (response.getheader('X-Package-Digest') or response.getheader('X-Resource-Digest')
                        or response.getheader('X-File-Digest'))
            if not expected:
                target.unlink(missing_ok=True)
                raise WorkspaceError('Hub 下载缺少完整性摘要', 502)
            if expected and file_digest(target) != expected:
                target.unlink(missing_ok=True)
                raise WorkspaceError('Hub 下载完整性校验失败', 502)
            return target
        data = read_bounded(response, response_limit)
        if len(data) > response_limit:
            raise WorkspaceError('Hub 响应超过限制', 502)
        return json.loads(data)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        check_deadline()
        raise WorkspaceError('知识包 Hub 不可用，请稍后重试', 503, 'hub_unavailable') from exc
    finally:
        if deadline_timer is not None:
            deadline_timer.cancel()
        conn.close()


def delegation_header(method, path, delegation_id, ontology_id, issuer, sub):
    """Five-minute, request-bound user delegation; generated anew for every Hub request."""
    import base64
    import secrets
    import time
    secret = os.environ.get('ONTO_HUB_SERVICE_TOKEN', '')
    if not secret:
        raise WorkspaceError('知识包 Hub 服务身份未配置', 503, 'hub_unavailable')
    issued = time.time()
    base_path = urllib.parse.urlsplit(os.environ.get('ONTO_HUB_URL', '')).path.rstrip('/')
    payload = dict(v=1, method=method, path=base_path + path, delegation_id=identifier(delegation_id),
                   ontology_id=identifier(ontology_id), issuer=issuer, sub=sub,
                   nonce=secrets.token_urlsafe(24), iat=issued, exp=issued + 300)
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode()
    ).decode().rstrip('=')
    signature = hmac.new(secret.encode(), b'hub-delegation-v1.' + encoded.encode(), hashlib.sha256).hexdigest()
    return encoded + '.' + signature


def package_inputs(tree):
    """发布读取的源文件：提交导出的只读树（publish.tree.release_tree）里的全部文件。"""
    paths = []
    for p in sorted(Path(tree).rglob('*')):
        if p.is_symlink():
            raise WorkspaceError('发布输入不允许符号链接', 400)
        if p.is_file():
            paths.append(p)
    return paths


def tree_state(manager, pid, tree, allow_unbound, binding=None, graph=False):
    """一棵只读树的发布输入摘要：文件摘要、数据绑定、包名与发布选项；数据绑定有问题且不降级时拒绝。"""
    tree = Path(tree)
    resolved = binding if binding is not None else package_mapping.resolve_object_tables(
        tree, tables=package_mapping.read_source_tables(tree), strict_declared=not allow_unbound)
    if resolved.get('problems'):
        raise WorkspaceError('数据绑定无法发布：' + '；'.join(resolved['problems']), code='binding_problems')
    files = {p.relative_to(tree).as_posix(): file_digest(p) for p in package_inputs(tree)}
    meta = manager.get_project(pid)
    value = {'files': files, 'binding': resolved, 'name': meta['name'],
             'allow_unbound': allow_unbound, 'graph': graph}
    digest = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return value, digest


def source_state(manager, pid, allow_unbound, binding=None, graph=False, commit=None):
    """发布输入摘要，按提交（缺省主线最新）导出的只读树算：工作区没提交的改动不进包，也不改变摘要。"""
    from .publish.service import resolve_commit
    from .publish.tree import release_tree

    root = manager.project_root(pid)
    with release_tree(root, resolve_commit(root, commit)) as tree:
        return tree_state(manager, pid, tree, allow_unbound, binding, graph)


def resources_archive(manager, pid, dest, selected):
    root = manager.project_root(pid)
    if (root / 'resource').is_symlink() or (root / 'resource/materials.json').is_symlink():
        raise WorkspaceError('资料目录和元数据不允许符号链接')
    directives = manager.resource_directives(pid)
    files = []
    for sub in ('diagrams', 'excel', 'others'):
        folder = root / 'resource' / sub
        if folder.is_symlink():
            raise WorkspaceError('资料目录不允许符号链接')
        for p in sorted(folder.rglob('*')):
            if p.is_symlink():
                raise WorkspaceError('资料不允许符号链接')
            if p.is_file():
                files.append(p)
    available = {p.relative_to(root).as_posix(): p for p in files}
    if not isinstance(selected, list) or any(not isinstance(rel, str) or rel not in available for rel in selected):
        raise WorkspaceError('请选择存在的共享资料')
    files = [available[rel] for rel in sorted(set(selected))]
    directives = {rel: value for rel, value in directives.items() if rel in selected}
    with zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as z:
        for path in files:
            info = zipfile.ZipInfo(path.relative_to(root).as_posix())
            info.compress_type = zipfile.ZIP_DEFLATED
            with path.open('rb') as src, z.open(info, 'w') as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
        z.writestr(zipfile.ZipInfo('resource/materials.json'), json.dumps(directives, sort_keys=True).encode())
    return file_digest(dest)


def sync_resources(manager, pid, token, selected):
    from .hub_packages import association
    if not token:
        raise WorkspaceError('共享资料需要登录身份', 401)
    with lock(pid):
        linked = association(pid)
        if not linked:
            raise WorkspaceError('请先发布知识包', 409)
        path = f"/api/packages/{linked['ontology_id']}/resources/current"
        current = call('GET', path, token)
        directory = state_dir() / pid
        directory.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='onto-resources-') as temp:
            archive = Path(temp) / 'resources.zip'
            digest = resources_archive(manager, pid, archive, selected)
            receipt = call('PUT', path, token, upload=archive,
                           headers={'X-Resource-Generation': str(current['generation'] + 1),
                                    'X-Resource-Digest': digest})
        save(directory / 'resources.json', dict(receipt, selected=selected, pending=False))
        return receipt


def resource_status(pid, manager=None):
    return load(state_dir() / identifier(pid) / 'resources.json',
                {'pending': False, 'generation': 0, 'selected': [], 'shared': False})


def retry_tasks(manager):
    from ..kernel.writepath.tx import recover_index_finalizations
    from . import hub_packages, hub_summary
    from .onto_mcp import change_jobs, package_publish
    recover_index_finalizations(manager)
    hub_packages.maintain(manager)
    package_publish.maintain(manager)
    change_jobs.maintain(manager)
    hub_summary.notify()


async def scheduler_loop(manager):
    import asyncio
    while True:
        try:
            await asyncio.to_thread(retry_tasks, manager)
        except Exception:
            # The next round retries; one failed round must not stop the scheduler.
            _log.warning('knowledge hub maintenance round failed', exc_info=True)
        await asyncio.sleep(30)


def stage_delete(manager, pid):
    with lock(pid):
        return manager.stage_delete(pid)


def package_filename(ontology_id, name, version):
    import re
    safe = re.sub(r'[^\w. -]', '_', name).strip(' .')[:80].strip(' .') or 'knowledge_package'
    while len(safe.encode('utf-8')) > 120:
        safe = safe[:-1]
    return f'{ontology_id.replace("-", "")[:12]}-{safe}-{version}.zip'
