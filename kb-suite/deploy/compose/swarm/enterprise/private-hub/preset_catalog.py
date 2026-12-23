import hashlib
import io
import json
import re
import ssl
import zipfile
from urllib.parse import quote, urlsplit

import httpx
from fastapi.responses import Response
from plugins_market.validation.zip_utils import DecompressCounter, safe_read_zip_member
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from plugins_market.core.auth import require_auth
from plugins_market.models.market_assets import MarketAssetDB
from sqlalchemy import func


class PresetCatalog:
    def __init__(self, source, store):
        self.source = source
        self.store = store

    def _sync(self, connection):
        try:
            with self.source.open(encoding='utf-8') as stream:
                timestamp = os.fstat(stream.fileno()).st_mtime_ns
                marker = connection.execute('SELECT stamp FROM snapshot').fetchone()
                if not marker or marker[0] < timestamp:
                    items = json.load(stream)
                    connection.execute('UPDATE presets SET active=0')
                    connection.executemany('''
                        INSERT INTO presets (key, kind, title, description, revision, updated, asset_id, active)
                        VALUES (:key, :kind, :title, :description, :revision, :updated, :asset_id, 1)
                        ON CONFLICT(key) DO UPDATE SET title=excluded.title, description=excluded.description,
                            revision=excluded.revision, updated=excluded.updated, active=1,
                            asset_id=excluded.asset_id,
                            sequence=sequence + (title<>excluded.title OR description<>excluded.description
                                                  OR revision<>excluded.revision)
                    ''', (dict(item, asset_id=item.get('asset_id')) for item in items if item.get('enabled', True)))
                    connection.execute('DELETE FROM snapshot')
                    connection.execute('INSERT INTO snapshot VALUES (?)', (timestamp,))
                return time.time_ns() - timestamp > 180_000_000_000
        except (OSError, ValueError):
            return True

    def entries(self, session):
        if not self.source:
            return [], {}, False
        with closing(sqlite3.connect(self.store)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute('CREATE TABLE IF NOT EXISTS snapshot (stamp INTEGER NOT NULL)')
            connection.execute('''CREATE TABLE IF NOT EXISTS presets (
                key TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL,
                revision TEXT, updated TEXT, asset_id TEXT, sequence INTEGER DEFAULT 1,
                active INTEGER DEFAULT 1, linked INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0)''')
            connection.execute('BEGIN IMMEDIATE')
            delayed = self._sync(connection)
            candidates = connection.execute('SELECT key,asset_id FROM presets WHERE linked=0 AND asset_id IS NOT NULL')
            identifiers = {row['asset_id'] for row in candidates}
            if identifiers:
                matches = session.query(MarketAssetDB.asset_id).filter(
                    MarketAssetDB.asset_id.in_(identifiers), MarketAssetDB.plugin_type.in_(['skill', 'swarmskill']))
                connection.executemany('UPDATE presets SET linked=1 WHERE asset_id=?',
                                       ((asset_id,) for asset_id, in matches))
            rows = connection.execute('SELECT * FROM presets ORDER BY updated DESC, key').fetchall()
        linked = {row['asset_id']: row['title'] for row in rows if row['linked'] and row['active']}
        return [self._entry(row) for row in rows if row['active'] and not row['linked']], linked, delayed

    @staticmethod
    def _entry(row):
        return dict(asset_id=row['key'], version_id=row['key'], name=row['title'], display_name=row['title'],
                    version=row['revision'] or str(row['sequence']), description=row['description'],
                    plugin_type=row['kind'], official=True, preset=bool(row['active']), configuration=True,
                    asset_type=row['kind'], short_desc=row['description'], publisher_id='', publisher_name='',
                    publisher_official=True, latest_version=row['revision'] or str(row['sequence']),
                    all_versions=[row['revision'] or str(row['sequence'])], view_count=0, install_count=0,
                    review_count=0, like_count=0, average_rating=0,
                    hidden=bool(row['hidden']), moderation_status='APPROVED', publish_result='publish_success')

    def set_visibility(self, key, visible):
        from plugins_market.core.database import SessionLocal

        with SessionLocal() as session:
            rows, _, _ = self.entries(session)
        if not any(row['asset_id'] == key for row in rows):
            raise HTTPException(404, '预置条目不存在')
        with closing(sqlite3.connect(self.store)) as connection, connection:
            connection.execute('UPDATE presets SET hidden=? WHERE key=? AND linked=0', (not visible, key))
        return {'asset_id': key, 'visible': visible}


source_dir = os.getenv('ENTERPRISE_PRESET_DIR')
presets = PresetCatalog(Path(source_dir) / 'catalog.json' if source_dir else None, '/app/data/presets.sqlite')


def connector_archive(row, spec):
    name = spec.get('service') or row['asset_id']
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,62}', name):
        name = row['asset_id']
    transport = spec.get('transport', 'streamable-http').replace('_', '-')
    fields = []

    def parameter(key, label):
        fields.append(dict(key=key, label=label, type='password', required=True, secret=True))
        return '$' + '{' + key + '}'

    if transport == 'stdio':
        server = dict(command=parameter('MCP_COMMAND', '本地命令'), args=[])
        integration = 'stdio-mcp'
    else:
        server = dict(type=transport, url='https://' + parameter('MCP_ENDPOINT', 'HTTPS 地址（不含 https://）'))
        headers = spec.get('fields') or []
        if headers:
            server['headers'] = {key: parameter(f'HEADER_{index}', key) for index, key in enumerate(headers, 1)}
        integration = 'remote-mcp'
    version = row['version']
    if version.isdecimal():
        version = f'{version}.0.0'
    manifest = dict(package_type='mcp', id=name, name=name, version=version,
                    display_name={'zh': row['display_name'], 'en': row['display_name']},
                    description=row['description'] or row['display_name'], skills=[],
                    integration={'type': integration, 'file': 'mcp.json'},
                    credentials={'type': 'token', 'file': 'token-schema.json'})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for filename, value in [('manifest.json', manifest), ('mcp.json', {'mcpServers': {name: server}}),
                                ('token-schema.json', {'fields': fields})]:
            archive.writestr(f'{name}/{filename}', json.dumps(value, ensure_ascii=False, indent=2))
        archive.writestr(f'{name}/README.md', '# ' + row['display_name'] + '\n\n' + row['description'] +
                         '\n\n连接时请填写自己的服务地址和授权信息。\n')
    return buffer.getvalue()


def skill_download_context(parsed):
    host = parsed.hostname or ''
    allowed = os.getenv('ENTERPRISE_SKILL_DOWNLOAD_HOSTS', 'skills.example.org').split(',')
    trusted_host = host in allowed or re.fullmatch(r'[a-z0-9-]+[.]obs[.][a-z0-9-]+[.]myhuaweicloud[.]com', host)
    if parsed.scheme != 'https' or parsed.port not in (443, None) or not trusted_host:
        raise HTTPException(409, '当前技能源没有可下载的归档，请联系管理员检查来源')
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(409, '技能包地址不能包含登录信息')
    if host != 'skills.example.org':
        return True
    if not parsed.path.startswith('/enterprise-skills/') or '..' in parsed.path:
        raise HTTPException(409, '请选择有效的企业技能包')
    return ssl.create_default_context(cafile='/etc/skillhub/roots.pem')


def skill_archive(spec):
    url = spec.get('source_url') or ''
    try:
        verify = skill_download_context(urlsplit(url))
    except ValueError:
        raise HTTPException(409, '技能包地址无效') from None
    except OSError:
        raise HTTPException(502, '企业技能下载证书不可用') from None
    try:
        with httpx.stream('GET', url, verify=verify, timeout=25, trust_env=False, follow_redirects=False) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(65536):
                data.extend(chunk)
                if len(data) > 32 * 1024 * 1024:
                    raise HTTPException(413, '技能包超过 32 MB')
    except httpx.HTTPError:
        raise HTTPException(502, '技能包下载失败，请检查来源') from None
    checksum = spec.get('sha256')
    if checksum and hashlib.sha256(data).hexdigest() != checksum.lower():
        raise HTTPException(409, '技能包校验失败')
    return bytes(data)


def selected(key, version=''):
    from plugins_market.core.database import SessionLocal

    with SessionLocal() as session:
        rows, _, delayed = presets.entries(session)
    if delayed or not presets.source:
        raise HTTPException(503, '资源目录正在同步')
    row = next((r for r in rows if r['asset_id'] == key and not r['hidden']), None)
    if not row or version and version != row['version']:
        raise HTTPException(404, '资源版本已变更或下架')
    return row


def package(row):
    from enterprise_market import inspect_bundle

    entries = json.loads(presets.source.read_bytes())
    spec = next((item for item in entries if item['key'] == row['asset_id'] and item.get('enabled', True)), None)
    if not spec or spec['kind'] != row['plugin_type']:
        raise HTTPException(404, '资源已下架')
    raw = connector_archive(row, spec) if spec['kind'] == 'agent-mcp' else skill_archive(spec)
    content, meta = inspect_bundle(raw, row['asset_id'] + '.zip')
    if meta['plugin_type'] != spec['kind']:
        raise HTTPException(409, '实际包类型与资源类型不符')
    return content


def interactions(keys, actor, action=None):
    with closing(sqlite3.connect(presets.store)) as connection, connection:
        connection.execute('CREATE TABLE IF NOT EXISTS reactions (key TEXT, actor TEXT, action TEXT, '
                           'PRIMARY KEY(key,actor,action))')
        if action:
            args = keys[0], actor, action
            if not connection.execute('DELETE FROM reactions WHERE key=? AND actor=? AND action=?', args).rowcount:
                connection.execute('INSERT INTO reactions VALUES (?,?,?)', args)
        result = []
        for key in keys:
            totals = connection.execute('SELECT action, count(*), max(actor=?) FROM reactions WHERE key=? '
                                        'GROUP BY action', (actor, key))
            counts = {name: (count, bool(own)) for name, count, own in totals}
            likes, liked = counts.get('like', (0, False))
            stars, starred = counts.get('star', (0, False))
            result.append(dict(asset_id=key, liked=liked, starred=starred, like_count=likes, star_count=stars))
        return result


def published_links(session, linked):
    if not linked:
        return {}
    published = session.query(MarketAssetDB.asset_id).filter(
        MarketAssetDB.asset_id.in_(linked), MarketAssetDB.visibility == 'public',
        func.coalesce(MarketAssetDB.public_latest_version, '') != '')
    return {asset_id: linked[asset_id] for asset_id, in published}


def runtime_items(entries, visible):
    items = []
    for item in entries:
        if not item.get('enabled') or not item.get('template_id'):
            continue
        if item['key'] not in visible and item.get('asset_id') not in visible:
            continue
        items.append(dict(key=item['key'], kind=item['kind'], template_id=item['template_id'],
                          title=item['title'], revision=item.get('revision') or '1',
                          description=item['description'], asset_id=item.get('asset_id', '')))
    return items


def install_routes(app, base, administrator):
    @app.get('/api/v1/runtime-presets')
    def runtime_presets(request: Request):
        from plugins_market.core.database import SessionLocal

        if request.headers.get('x-enterprise-catalog') != 'runtime':
            raise HTTPException(404)
        if not presets.source:
            return {'items': []}
        with SessionLocal() as session:
            cards, linked, delayed = presets.entries(session)
            if delayed:
                raise HTTPException(503, '预置目录同步中')
            visible = {row['asset_id'] for row in cards if row['preset'] and not row['hidden']}
            visible.update(published_links(session, linked))
        entries = json.loads(presets.source.read_bytes())
        return {'items': runtime_items(entries, visible)}

    @app.get('/api/v1/enterprise-presets')
    def gallery_presets(viewer=Depends(require_auth)):
        from plugins_market.core.database import SessionLocal

        with SessionLocal() as session:
            rows, linked, _ = presets.entries(session)
            linked = published_links(session, linked)
        return {'items': [row for row in rows if not row['hidden']], 'linked': sorted(linked), 'titles': linked}

    base_url = '/api/v1/enterprise-presets'

    @app.get(f'{base_url}/interactions')
    def reactions(ids: str, viewer=Depends(require_auth)):
        allowed = {item['asset_id'] for item in gallery_presets(viewer)['items']}
        return interactions([key for key in ids.split(',')[:100] if key in allowed], viewer.acting_user_id)

    @app.get(f'{base_url}/{{key}}/interactions')
    def reaction(key: str, viewer=Depends(require_auth)):
        selected(key)
        return {'code': 200, 'data': interactions([key], viewer.acting_user_id)[0]}

    @app.post(f'{base_url}/{{key}}/interact')
    def toggle(key: str, body: dict, viewer=Depends(require_auth)):
        selected(key)
        action = body.get('action_type')
        if action not in ('like', 'star'):
            raise HTTPException(400, '操作类型不正确')
        result, = interactions([key], viewer.acting_user_id, action)
        return {'code': 200, 'data': dict(result, action_type=action,
                                          active=result['liked' if action == 'like' else 'starred'])}

    @app.get(f'{base_url}/{{key}}/versions/{{version}}')
    def detail(key: str, version: str, viewer=Depends(require_auth)):
        return {'code': 200, 'data': selected(key, version)}

    @app.get(f'{base_url}/{{key}}/versions/{{version}}/files')
    def files(key: str, version: str, with_content: str = '', viewer=Depends(require_auth)):
        data = package(selected(key, version))
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            listing = [dict(path=item.filename, size=item.file_size) for item in archive.infolist() if not item.is_dir()]
            content = None
            if with_content and any(item['path'] == with_content and item['size'] <= 512000 for item in listing):
                raw = safe_read_zip_member(archive, with_content, DecompressCounter(512000))
                content = raw.decode('utf8', errors='replace')
        return {'code': 200, 'data': dict(files=listing, content=content, content_path=with_content or None)}

    @app.get(f'{base_url}/{{key}}/artifact')
    def artifact(key: str, version: str = '', viewer=Depends(require_auth)):
        row = selected(key, version)
        url = f"{base_url}/{key}/download?version={quote(row['version'], safe='')}"
        return {'code': 200, 'data': dict(download_url=url, asset_id=key, name=row['name'], version=row['version'])}

    @app.get(f'{base_url}/{{key}}/download')
    def download(key: str, version: str, viewer=Depends(require_auth)):
        row = selected(key, version)
        content = package(row)
        filename = quote(row['display_name'] + '_' + version + '.zip', safe='')
        return Response(content, media_type='application/zip', headers={
            'Content-Disposition': "attachment; filename*=UTF-8''" + filename, 'Cache-Control': 'private, no-store'})

    @app.post(f'{base}/presets/{{key}}/restore')
    def restore(key: str, actor=Depends(administrator)):
        return presets.set_visibility(key, True)

    @app.delete(f'{base}/presets/{{key}}')
    def offline(key: str, actor=Depends(administrator)):
        return presets.set_visibility(key, False)
