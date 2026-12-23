import hashlib
import hmac
import json
import os
import secrets
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from main import app as marketplace
from preset_catalog import install_routes, presets
from plugins_market.core.config import settings
from plugins_market.core.errors import PublishError
from plugins_market.imports.publish_wrap import PublishMetadataOverrides, prepare_publish_zip_content
from enterprise_policy import validate_runtime_bundle
from plugins_market.validation.constants import MAX_JSON_BYTES, NAME_PATTERN
from plugins_market.validation.zip_utils import DecompressCounter, open_zip_bytes, safe_read_zip_member, validate_zip_safety

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=marketplace.router.lifespan_context)
manager_origin = os.environ['ENTERPRISE_MANAGER_ORIGIN'].rstrip('/')
manager_url = os.environ['ENTERPRISE_MANAGER_URL'].rstrip('/')
service_key = os.environ.get('SYSTEM_ADMIN_TOKEN') or secrets.token_urlsafe(48)
os.environ['SYSTEM_ADMIN_TOKEN'] = service_key
preview_key = secrets.token_bytes(32)
system_user = os.environ.get('SYSTEM_ADMIN_USER', 'system_admin')
# Browser address of the Hub site, shown in Manager as the place to review and manage submissions.
hub_origin = os.environ.get('ENTERPRISE_HUB_ORIGIN', '').rstrip('/')
base = '/api/v1/enterprise-market'
limit = 32 * 1024 * 1024
# System plugins stay out: they extend the shared AgentServer process itself.
asset_types = ('skill', 'agent-plugin', 'agent-mcp', 'agent-template', 'agent-group', 'app')


async def manager_identity(authorization):
    """Ask Manager who holds this WorkSwarm token; Manager and User Web tokens are both accepted."""
    if not authorization.startswith('Bearer '):
        raise HTTPException(401, '请登录管理台')
    try:
        async with httpx.AsyncClient(base_url=manager_url, timeout=8, trust_env=False) as client:
            response = await client.get('api/v1/authz/me', headers={'Authorization': authorization})
        if response.status_code in {401, 403}:
            raise HTTPException(response.status_code, '请重新登录管理台或检查权限')
        response.raise_for_status()
        result = response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, '管理台授权服务暂不可用')
    user = result.get('data') if isinstance(result, dict) else None
    if not isinstance(user, dict):
        raise HTTPException(503, '管理台授权响应异常')
    if result.get('code') != 200 or not user.get('user_id'):
        raise HTTPException(403, '请重新登录管理台或检查权限')
    return user


async def administrator(request: Request):
    if request.method != 'GET' and request.headers.get('origin') != manager_origin:
        raise HTTPException(403, '请从管理台提交')
    user = await manager_identity(request.headers.get('authorization', ''))
    if user.get('manager_access') is not True or user.get('is_platform_admin') is not True:
        raise HTTPException(403, '仅平台管理员可以管理企业广场')
    return user['user_id']


install_routes(app, base, administrator)


async def hub_request(method, path, **kwargs):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=marketplace), base_url='http://localhost') as client:
        response = await client.request(method, path, **kwargs)
    try:
        result = response.json()
    except ValueError:
        raise HTTPException(502, '企业广场返回异常')
    if not response.is_success or result.get('code') != 200:
        detail = result.get('detail') or result
        reason = detail.get('message') if isinstance(detail, dict) else None
        raise HTTPException(response.status_code if response.status_code >= 400 else 400, reason or '请检查资源名称和版本')
    return result['data']


def self_review_blocked(actor, publisher):
    return not settings.allow_self_moderation and actor.strip() == (publisher or '').strip()


def filter_presets(items, name, version, publisher, moderation, status, action):
    if (publisher and not official_match(publisher)) or moderation not in {'', 'APPROVED'}:
        return []
    matches = []
    for row in items:
        if name.casefold() not in row['display_name'].casefold() or version.casefold() not in row['version'].casefold():
            continue
        current_status = 'offline' if row['hidden'] else row['publish_result']
        current_action = 'restore' if row['hidden'] else 'offline'
        if status and status != current_status:
            continue
        if not action or action == current_action:
            matches.append(row)
    return matches


def filter_packages(query, asset, release, linked, name, version, publisher, moderation, status, action):
    from sqlalchemy import func, or_, false

    if name:
        matches = [key for key, title in linked.items() if name.casefold() in title.casefold()]
        query = query.filter(or_(asset.name.icontains(name, autoescape=True), asset.asset_id.in_(matches),
                                 asset.display_name.icontains(name, autoescape=True)))
    if version:
        query = query.filter(release.version.icontains(version, autoescape=True))
    if publisher:
        value = asset.publisher_name.icontains(publisher, autoescape=True) & (asset.publisher_id != system_user)
        if official_match(publisher):
            value = or_(value, asset.publisher_id == system_user)
        query = query.filter(value)
    if moderation:
        query = query.filter(func.upper(func.coalesce(release.moderation_status, 'APPROVED')) == moderation)
    if action == 'restore' or status == 'offline':
        return query.filter(false())
    if status:
        query = query.filter(release.publish_result == status)
    return query


def official_match(value):
    return value.casefold() in 'official' or value in '官方'


@app.get(f'{base}/catalog')
async def catalog(kind: str = '', review: str = '', page: int = 1, page_size: int = 200, actor=Depends(administrator),
                  name: str = '', version: str = '', publisher: str = '', moderation: str = '', status: str = '',
                  action: str = ''):
    """Overview for Manager: recent versions, moderation state and per-type counts. Hub stays the source of truth.

    ``kind`` narrows the version list to one asset type and ``review=pending`` to versions awaiting review;
    counts always cover the whole catalog so the overview cards stay stable while filtering.
    """
    if kind and kind not in asset_types:
        raise HTTPException(400, '不支持的资源类型')
    if review not in {'', 'pending'}:
        raise HTTPException(400, '不支持的审核状态筛选')
    if not 1 <= page_size <= 200 or not 1 <= page <= 2147483647:
        raise HTTPException(400, '分页参数无效')
    if action not in {'', 'offline', 'restore'} or moderation not in {'', 'PENDING', 'APPROVED', 'REJECTED'}:
        raise HTTPException(400, '不支持的筛选条件')
    if status == 'listed':
        status = 'publish_success'
    fields = (name.strip(), version.strip(), publisher.strip(), moderation, status, action)
    from sqlalchemy import func
    from plugins_market.core.publish_result import PUBLISH_RESULT_PENDING_MODERATION
    from plugins_market.core.database import SessionLocal
    from plugins_market.models.market_assets import MarketAssetDB, MarketAssetVersionDB

    def overview():
        with SessionLocal() as session:
            assets = session.query(MarketAssetDB, MarketAssetVersionDB).join(
                MarketAssetVersionDB, MarketAssetDB.asset_id == MarketAssetVersionDB.asset_id
            ).filter(MarketAssetDB.plugin_type.in_(asset_types), MarketAssetDB.visibility.in_(('public', 'private')))
            awaiting = (MarketAssetVersionDB.moderation_status == 'PENDING',
                        func.coalesce(MarketAssetVersionDB.publish_result, '').in_(['', PUBLISH_RESULT_PENDING_MODERATION]))
            public = assets.filter(MarketAssetDB.visibility == 'public')
            listed = assets if review else public
            if kind:
                listed = listed.filter(MarketAssetDB.plugin_type == kind)
            if review:
                listed = listed.filter(*awaiting)
            entries, linked, delayed = presets.entries(session) if not review else ([], {}, False)
            listed = filter_packages(listed, MarketAssetDB, MarketAssetVersionDB, linked, *fields)
            versions = listed.order_by(MarketAssetVersionDB.create_time.desc(), MarketAssetVersionDB.version_id.desc())
            selected = [item for item in entries if not kind or item['plugin_type'] == kind]
            selected = filter_presets(selected, *fields)
            offset = (page - 1) * page_size
            page_entries = selected[offset:offset + page_size]
            items = [dict(asset_id=asset.asset_id, name=asset.name,
                          display_name=linked.get(asset.asset_id, asset.display_name), preset=asset.asset_id in linked,
                          plugin_type=asset.plugin_type, version=version.version, version_id=version.version_id,
                          submitted_at_ms=version.create_time, visibility=asset.visibility,
                          publish_result=version.publish_result,
                          moderation_status=(version.moderation_status or 'APPROVED').upper(),
                          publisher=asset.publisher_name, official=asset.publisher_id == system_user,
                          self_review_blocked=self_review_blocked(actor, asset.publisher_id))
                     for asset, version in versions.offset(max(0, offset - len(selected))).limit(page_size - len(page_entries))]
            version_counts = dict.fromkeys(asset_types, 0)
            version_counts.update(public.with_entities(MarketAssetDB.plugin_type, func.count()).group_by(
                MarketAssetDB.plugin_type).all())
            counts = dict.fromkeys(asset_types, 0)
            counts.update(session.query(MarketAssetDB.plugin_type, func.count()).filter(
                MarketAssetDB.plugin_type.in_(asset_types), MarketAssetDB.visibility == 'public',
                MarketAssetDB.public_latest_version != '').group_by(MarketAssetDB.plugin_type).all())
            pending = assets.filter(*awaiting).count()
            total = listed.count() if any(fields) or review or kind else sum(version_counts.values())
            for entry in entries:
                version_counts[entry['plugin_type']] += 1
                if not entry['hidden']:
                    counts[entry['plugin_type']] += 1
        return dict(hub_url=hub_origin, counts=counts, version_counts=version_counts, pending=pending,
                    total=total + len(selected), page=page, page_size=page_size, items=page_entries + items,
                    preset_sync_delayed=delayed)
    return await run_in_threadpool(overview)


@app.post(f'{base}/assets/{{asset_id}}/moderation')
def moderate(asset_id: str, actor=Depends(administrator), version: str = Form(...),
             version_id: str = Form(...), action: str = Form(...), reason: str = Form('', max_length=1024)):
    from plugins_market.core.auth import AuthContext
    from plugins_market.core.database import SessionLocal
    from plugins_market.core.publish_result import is_skill_in_manual_moderation_stage
    from plugins_market.core.s3_storage_client import get_storage_client
    from plugins_market.models.market_assets import MarketAssetDB, MarketAssetVersionDB
    from plugins_market.services.plugin import moderate_skill_asset_service

    if action not in {'approve', 'reject'} or not version.strip() or version != version.strip():
        raise HTTPException(400, '审核操作或版本无效')
    if action == 'reject' and not reason.strip():
        raise HTTPException(422, '请填写驳回原因')
    with SessionLocal() as session:
        record = session.query(MarketAssetVersionDB, MarketAssetDB.publisher_id).join(
            MarketAssetDB, MarketAssetDB.asset_id == MarketAssetVersionDB.asset_id
        ).filter(MarketAssetDB.asset_id == asset_id, MarketAssetDB.visibility.in_(('public', 'private')),
                 MarketAssetDB.plugin_type.in_(asset_types), MarketAssetVersionDB.version == version,
                 MarketAssetVersionDB.version_id == version_id).with_for_update().first()
        row = record[0] if record else None
        if not row or row.moderation_status != 'PENDING' or not is_skill_in_manual_moderation_stage(
                row.publish_result, row.moderation_status):
            raise HTTPException(409, '该版本已变更或不再待审核，请刷新列表')
        if self_review_blocked(actor, record[1]):
            raise HTTPException(403, '本人投稿需由其他管理员审核')
        auth = AuthContext(is_admin=False, acting_user_id=actor, acting_user_name=actor,
                           is_market_moderation_admin=True)
        try:
            return moderate_skill_asset_service(asset_id=asset_id, version=row.version, action=action,
                                                reason=reason.strip() if action == 'reject' else None,
                                                auth=auth, db=session, storage=get_storage_client())
        except PublishError as error:
            raise HTTPException(error.status_code, error.message) from error


def listed_version(asset_id, version):
    """Only versions shown in the catalog can be taken offline from Manager."""
    from plugins_market.core.database import SessionLocal
    from plugins_market.models.market_assets import MarketAssetDB, MarketAssetVersionDB

    with SessionLocal() as session:
        row = session.query(MarketAssetDB.name).join(
            MarketAssetVersionDB, MarketAssetDB.asset_id == MarketAssetVersionDB.asset_id
        ).filter(MarketAssetDB.asset_id == asset_id, MarketAssetVersionDB.version == version,
                 MarketAssetDB.plugin_type.in_(asset_types),
                 MarketAssetDB.visibility == 'public').first()
        return row.name if row else None


@app.delete(f'{base}/assets/{{asset_id}}/versions/{{version}}')
async def offline(asset_id: str, version: str, actor=Depends(administrator)):
    # Upstream has no reversible unpublish. Deleting the version removes it from search, install and storage.
    name = await run_in_threadpool(listed_version, asset_id, version)
    if not name:
        raise HTTPException(404, '资源不存在或已下线')
    await hub_request('DELETE', f"/api/v1/plugins/{quote(asset_id, safe='')}/versions/{quote(version, safe='')}",
                      headers={'X-System-Token': service_key})
    return {'asset_id': asset_id, 'name': name, 'version': version}


def native_overrides(content):
    with open_zip_bytes(content) as archive:
        validate_zip_safety(archive)
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        if any(name.count('/') == 1 and name.endswith('/plugin.yaml') for name in names):
            return PublishMetadataOverrides()
        candidates = []
        for name in names:
            if name == 'manifest.json' or (name.count('/') == 1 and name.endswith('/manifest.json')):
                candidates.append(name)
        if len(candidates) != 1:
            return PublishMetadataOverrides()
        raw = safe_read_zip_member(archive, candidates[0], DecompressCounter(MAX_JSON_BYTES))
    manifest = json.loads(raw)
    if isinstance(manifest, dict) and manifest.get('package_type') in ('agent_template', 'agent_group'):
        return PublishMetadataOverrides(version=None if manifest.get('version') else '1.0.0')
    if not isinstance(manifest, dict) or manifest.get('package_type') != 'mcp':
        return PublishMetadataOverrides()
    identity = manifest.get('id')
    if not isinstance(identity, str) or not NAME_PATTERN.fullmatch(identity):
        raise HTTPException(400, '连接器 manifest.json 的 id 须以小写字母开头，仅可包含小写字母、数字和短横线')
    return PublishMetadataOverrides(asset_name=identity)


def inspect_bundle(content, filename):
    try:
        wrapped = prepare_publish_zip_content(
            content, filename=filename, overrides=native_overrides(content), default_author='enterprise',
        )
        metadata = validate_runtime_bundle(wrapped)
    except (PublishError, ValueError) as error:
        raise HTTPException(400, getattr(error, 'message', '') or '无法识别资源包，请检查 ZIP 结构和版本')
    if metadata.get('plugin_type') not in asset_types:
        raise HTTPException(400, '请选择技能、插件、连接器、专家、专家团或应用包')
    return wrapped, dict(
        name=metadata['name'], display_name=metadata.get('display_name') or metadata['name'],
        version=metadata['version'], plugin_type=metadata['plugin_type'], description=metadata.get('short_desc'),
    )


@app.post(f'{base}/{{action}}')
async def upload(action: str, actor=Depends(administrator), file: UploadFile = File(...), digest: str = Form('')):
    if action not in {'preview', 'publish'}:
        raise HTTPException(404)
    filename = (file.filename or '').replace('\\', '/').split('/')[-1]
    if not filename.lower().endswith('.zip'):
        raise HTTPException(400, '请选择 ZIP 压缩包')
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(413, '资源包超过 32 MB')
    if not content.startswith(b'PK'):
        raise HTTPException(400, 'ZIP 文件格式不正确')
    identity = b'\0'.join((str(actor).encode(), filename.encode(), hashlib.sha256(content).digest()))
    proof = hmac.new(preview_key, identity, 'sha256').hexdigest()
    if action == 'publish' and not hmac.compare_digest(proof.encode(), digest.encode()):
        raise HTTPException(409, '文件或会话已改变，请重新预检')
    wrapped, item = await run_in_threadpool(inspect_bundle, content, filename)
    if action == 'preview':
        return {**item, 'digest': proof}
    # The system channel publishes as the Hub system user; keep the Manager operator in the version notes.
    data = await hub_request(
        'POST', '/api/v1/plugins', files={'file': (filename, wrapped, 'application/zip')},
        data={'version_desc': f'管理台官方发布，操作人：{actor}'},
        headers={'X-System-Token': service_key, 'X-Checksum-SHA256': hashlib.sha256(wrapped).hexdigest()},
    )
    return {**item, 'plugin_id': data['plugin_id'], 'publish_result': data.get('publish_result')}
