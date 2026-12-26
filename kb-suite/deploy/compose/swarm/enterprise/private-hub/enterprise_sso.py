"""WorkSwarm account sign-in for the private Hub.

The User Web proxies the browser's authorization request here with the signed-in user's
token. The bridge checks it with Manager, issues a one-time PKCE-bound code and redirects
to the Hub callback. The ``workswarm`` identity adapter redeems the code in this process.
Platform administrators are kept in the Hub reviewer list on each sign-in.

The User Web session cookie is SameSite=Strict, so it is missing when the request arrives
through a redirect started on another site. The page then re-requests itself from the User
Web origin, which is a same-site navigation. If the user is really signed out, the page waits
and resumes once they sign in in another window.
"""

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from plugins_market.core.auth import session_cookie_token
from plugins_market.core.config import settings
from plugins_market.core.oauth_session_store import get_oauth_str_store
from plugins_market.core.session_store import create_session, delete_session
from plugins_market.identity_extensions.contracts import IdentityError, validate_profile
from plugins_market.routers.oauth_provider import _set_session_cookies

from enterprise_market import administrator, hub_origin, manager_identity, manager_origin

CODE_TTL = 60
RESUME_INTERVAL = 3
# Stay within the Hub's 10-minute sign-in state lifetime.
RESUME_LIMIT = 180
TOKEN_TTL = 9 * 3600  # Outlives the Hub's absolute session lifetime (8 hours by default).
router = APIRouter()
_lock = threading.Lock()
_codes: dict[str, dict] = {}
_headers = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
_ticket_pattern = re.compile(r'^[A-Za-z0-9_-]{43}$')
user_origin = os.environ.get('ENTERPRISE_USER_ORIGIN', '').rstrip('/')


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _signing_key() -> bytes:
    """Persist the key beside the reviewer list so Hub sessions survive a backend restart."""
    path = Path(os.environ.get('ENTERPRISE_SSO_KEY_FILE', '/app/data/sso.key'))
    try:
        return path.read_bytes()
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return path.read_bytes()
        except OSError:
            return key  # No writable state volume: sessions end with the process.
        try:
            with os.fdopen(descriptor, 'wb', closefd=False) as stream:
                stream.write(key)
        finally:
            os.close(descriptor)
        return key


_key = _signing_key()


def callback_uri() -> str:
    return os.environ.get('ENTERPRISE_SSO_CALLBACK', '').strip()


def issue_token(profile: dict) -> str:
    payload = _b64(json.dumps({**profile, 'exp': int(time.time()) + TOKEN_TTL}, separators=(',', ':')).encode())
    return 'wsso.' + payload + '.' + _b64(hmac.new(_key, payload.encode(), 'sha256').digest())


def verify_token(token: str) -> dict | None:
    prefix, _, rest = (token or '').partition('.')
    payload, _, signature = rest.partition('.')
    if prefix != 'wsso' or not payload or not signature:
        return None
    expected = _b64(hmac.new(_key, payload.encode(), 'sha256').digest())
    if not hmac.compare_digest(expected, signature):
        return None
    try:
        claims = json.loads(_unb64(payload))
    except ValueError:
        return None
    if not isinstance(claims, dict) or claims.get('exp', 0) < time.time():
        return None
    return {key: claims.get(key) for key in ('id', 'login', 'name', 'avatar_url')}


def redeem(code: str, verifier: str, redirect_uri: str) -> dict:
    """Return the profile bound to a one-time code; raises ValueError for any mismatch."""
    with _lock:
        grant = _codes.pop(code, None)
    if not grant or grant['expires'] < time.monotonic():
        raise ValueError('invalid authorization code')
    challenge = _b64(hashlib.sha256(verifier.encode('ascii', 'ignore')).digest())
    if grant['redirect_uri'] != redirect_uri or not hmac.compare_digest(grant['challenge'], challenge):
        raise ValueError('invalid authorization code')
    return grant['profile']


def sync_reviewer(login: str, reviewer: bool) -> None:
    """Keep platform administrators, and only them, in the Hub's reloadable reviewer file."""
    path = Path(os.environ.get('MARKET_REVIEW_ADMIN_USERNAMES_FILE', ''))
    if not path.name:
        return
    with _lock:
        try:
            names = [line.strip() for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
        except FileNotFoundError:
            names = []
        if (login in names) == reviewer:
            return
        names = [name for name in names if name != login] + ([login] if reviewer else [])
        scratch = path.with_name(path.name + '.tmp')
        scratch.write_text(''.join(name + '\n' for name in names), encoding='utf-8')
        os.replace(scratch, path)


def _page(status: int, title: str, text: str, action: str = '', refresh: str = '', delay: int = 0) -> HTMLResponse:
    meta = f'<meta http-equiv="refresh" content="{delay};url={html.escape(refresh)}">' if refresh else ''
    body = (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8">{meta}<title>{html.escape(title)}</title>'
            f'<body style="font-family:sans-serif;max-width:36rem;margin:4rem auto;line-height:1.6">'
            f'<h2>{html.escape(title)}</h2><p>{html.escape(text)}</p>{action}</body></html>')
    return HTMLResponse(body, status_code=status, headers=_headers)


def _profile(login: str) -> dict:
    return validate_profile({'id': login, 'login': login, 'name': login, 'avatar_url': None},
                            system_user=settings.system_admin_user)


def _ticket(origin: str, login: str, reviewer: bool, target: str) -> str:
    ticket = secrets.token_urlsafe(32)
    grant = json.dumps({'profile': _profile(login), 'reviewer': reviewer, 'target': target})
    get_oauth_str_store().set_ex(f'workswarm:entry:{origin}:{ticket}', grant, CODE_TTL)
    return ticket


@router.post('/api/v1/enterprise-market/sso/start')
def manager_entry(actor=Depends(administrator)):
    try:
        ticket = _ticket(manager_origin, actor, True, '/')
    except IdentityError:
        raise HTTPException(403, '当前账号不能用于企业广场。') from None
    return JSONResponse({'ticket': ticket}, headers=_headers)


def _target_for(asset_id: str) -> str | None:
    if not asset_id:
        return '/profile/publish'
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', asset_id):
        return None
    return f'/profile/plugins/{asset_id}'


def _enter_form(ticket: str, action: str) -> HTMLResponse:
    form = (f'<form method="post" action="{html.escape(action)}">'
            f'<input type="hidden" name="ticket" value="{html.escape(ticket)}"><button>继续投稿</button></form>'
            '<script>document.forms[0].submit()</script>')
    return _page(200, '正在打开企业广场', '如果页面没有自动继续，请点击下方按钮。', form)


@router.post('/api/v1/enterprise-sso/publish')
async def publish_entry(request: Request, asset_id: str = Form('')):
    if not user_origin or request.headers.get('origin') != user_origin:
        return _page(403, '无法打开投稿页面', '请从 WorkSwarm 用户端发起投稿。')
    target = _target_for(asset_id)
    if not target:
        return _page(400, '无法打开资源', '无效的资源标识。')
    try:
        user = await manager_identity(request.headers.get('authorization', ''))
        reviewer = user.get('manager_access') is True and user.get('is_platform_admin') is True
        ticket = _ticket(user_origin, user['user_id'], reviewer, target)
    except IdentityError:
        return _page(403, '无法登录企业广场', '当前账号不能用于企业广场。')
    except HTTPException as error:
        if error.status_code in {401, 403}:
            return _page(401, '用户端登录已失效', '请重新登录 WorkSwarm 用户端后再发起投稿。')
        return _page(503, '暂时无法登录', '身份服务暂不可用，请稍后重试。')
    response = _enter_form(ticket, f'{hub_origin}/api/v1/auth/workswarm/enter')
    response.headers['Referrer-Policy'] = 'origin'
    return response


@router.post('/api/v1/enterprise-sso/desktop-publish-ticket')
async def desktop_publish_ticket(request: Request, asset_id: str = Form('')):
    if not hub_origin:
        raise HTTPException(503, '企业广场地址未配置。')
    target = _target_for(asset_id)
    if not target:
        raise HTTPException(400, '无效的资源标识。')
    try:
        user = await manager_identity(request.headers.get('authorization', ''))
        reviewer = user.get('manager_access') is True and user.get('is_platform_admin') is True
        ticket = _ticket(hub_origin, user['user_id'], reviewer, target)
    except IdentityError:
        raise HTTPException(403, '当前账号不能用于企业广场。') from None
    except HTTPException as error:
        if error.status_code in {401, 403}:
            raise HTTPException(401, '用户端登录已失效，请重新登录。') from None
        raise HTTPException(503, '身份服务暂不可用，请稍后重试。') from None
    return JSONResponse({'ticket': ticket}, headers=_headers)


@router.get('/api/v1/auth/workswarm/desktop-enter')
def desktop_enter(ticket: str = ''):
    if not hub_origin or not _ticket_pattern.fullmatch(ticket):
        return _page(400, '登录请求无效', '请回到桌面端重新发起投稿。')
    # Only render an auto-submit form on GET so browser prefetching cannot burn the one-time ticket.
    response = _enter_form(ticket, '/api/v1/auth/workswarm/enter')
    response.headers['Referrer-Policy'] = 'origin'
    return response


@router.post('/api/v1/auth/workswarm/enter')
def enter(request: Request, ticket: str = Form(..., min_length=43, max_length=43)):
    origin = request.headers.get('origin')
    allowed = tuple(value for value in (manager_origin, user_origin, hub_origin) if value)
    if not origin or origin not in allowed:
        return _page(403, '登录来源无效', '请从管理台或用户端重新打开企业广场。')
    raw = get_oauth_str_store().get_del(f'workswarm:entry:{origin}:{ticket}')
    if not raw:
        return _page(401, '登录请求已失效', '请从管理台或用户端重新打开企业广场。')
    grant = json.loads(raw)
    profile = grant['profile']
    login = profile['login']
    sync_reviewer(login, grant['reviewer'])
    token, csrf = create_session(user_id=login, login=login, name=profile['name'], provider='workswarm',
                                 provider_token=issue_token(profile))
    response = RedirectResponse(grant['target'], status_code=303, headers=_headers)
    _set_session_cookies(response, request, token, csrf)
    previous = session_cookie_token(request)
    if previous:
        delete_session(previous)
    return response


def _resume_url(request: Request, attempt: int) -> str:
    """Same page, relative to the User Web path that proxies it, with the next attempt number."""
    query = [(key, value) for key, value in request.query_params.multi_items() if key != 'resume']
    return '?' + urlencode(query + [('resume', str(attempt))])


def _signed_out(request: Request, attempt: int) -> HTMLResponse:
    if attempt == 0:
        # Re-request from the User Web page itself so the browser sends its SameSite=Strict cookie.
        target = _resume_url(request, 1)
        return _page(200, '正在使用 WorkSwarm 账号登录企业广场', '如果页面没有自动继续，请点击下方按钮。',
                     f'<p><a href="{html.escape(target)}">继续登录</a></p>', target)
    if attempt >= RESUME_LIMIT:
        return _page(401, '登录等待已超时', '请回到企业广场重新点击“WorkSwarm 账号”登录。')
    login = '<p><a href="/" target="_blank" rel="noopener">在新窗口登录 WorkSwarm 用户端</a></p>'
    return _page(200, '请先登录 WorkSwarm', '在新窗口登录 WorkSwarm 用户端后，本页会自动继续登录企业广场。',
                 login, _resume_url(request, attempt + 1), RESUME_INTERVAL)


@router.get('/api/v1/enterprise-sso/authorize')
async def authorize(request: Request, state: str = '', redirect_uri: str = '',
                    code_challenge: str = '', code_challenge_method: str = ''):
    target = callback_uri()
    valid_request = bool(target) and redirect_uri == target and 8 <= len(state) <= 256
    valid_challenge = code_challenge_method == 'S256' and 43 <= len(code_challenge) <= 128
    if not valid_request or not valid_challenge:
        return _page(400, '登录请求无效', '请回到企业广场重新点击登录。')
    resume = request.query_params.get('resume', '0')
    attempt = int(resume) if resume.isdigit() and len(resume) <= 4 else RESUME_LIMIT
    authorization = request.headers.get('authorization', '')
    if len(authorization) <= len('Bearer ') + 8:
        return _signed_out(request, attempt)
    try:
        user = await manager_identity(authorization)
    except HTTPException as error:
        if error.status_code in {401, 403}:
            return _signed_out(request, max(attempt, 1))
        return _page(503, '暂时无法登录', '身份服务暂不可用，请稍后重试。')
    login = str(user.get('user_id') or '').strip()
    if not login or len(login) > 64:
        return _page(403, '无法登录企业广场', '当前账号不能用于企业广场。')
    sync_reviewer(login, user.get('manager_access') is True and user.get('is_platform_admin') is True)
    code = secrets.token_urlsafe(32)
    profile = {'id': login, 'login': login, 'name': login, 'avatar_url': None}
    with _lock:
        now = time.monotonic()
        for stale in [key for key, grant in _codes.items() if grant['expires'] < now]:
            del _codes[stale]
        _codes[code] = dict(challenge=code_challenge, redirect_uri=target, profile=profile, expires=now + CODE_TTL)
    return RedirectResponse(target + '?' + urlencode({'code': code, 'state': state}), status_code=302, headers=_headers)
