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
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.datastructures import MutableHeaders
from starlette.responses import Response

from enterprise_market import manager_identity

CODE_TTL = 60
RESUME_INTERVAL = 3
# Stay within the Hub's 10-minute sign-in state lifetime.
RESUME_LIMIT = 180
TOKEN_TTL = 9 * 3600  # Outlives the Hub's absolute session lifetime (8 hours by default).
router = APIRouter()
_lock = threading.Lock()
_codes: dict[str, dict] = {}
_headers = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}


class AccountChoice:
    cookie = 'hub_choose_workswarm_account'
    start = '/api/v1/auth/oauth/workswarm/start'
    events = {('POST', '/api/v1/auth/logout'), ('GET', start), ('POST', '/api/v1/auth/oauth/workswarm/session')}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or (scope['method'], scope['path']) not in self.events:
            return await self.app(scope, receive, send)
        request = Request(scope)

        async def update(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                if scope['path'] == self.start:
                    if message['status'] == 302 and request.cookies.get(self.cookie) == '1' and 'location' in headers:
                        headers['location'] += '&prompt=select_account'
                elif 200 <= message['status'] < 300:
                    logout = scope['path'] == '/api/v1/auth/logout'
                    marker = Response()
                    marker.set_cookie(self.cookie, '1' if logout else '', path='/api/v1/auth', httponly=True,
                                      secure=callback_uri().startswith('https://'), samesite='lax',
                                      max_age=86400 if logout else 0)
                    headers.append('set-cookie', marker.headers['set-cookie'])
            await send(message)

        await self.app(scope, receive, update)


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
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(key)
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
    challenge = _b64(hashlib.sha256(verifier.encode('ascii', 'ignore')).digest())
    if (not grant or grant['expires'] < time.monotonic() or grant['redirect_uri'] != redirect_uri
            or not hmac.compare_digest(grant['challenge'], challenge)):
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


def _resume_url(request: Request, attempt: int, **options: str) -> str:
    """Same page, relative to the User Web path that proxies it, with the next attempt number."""
    query = [(key, value) for key, value in request.query_params.multi_items() if key != 'resume' and key not in options]
    return '?' + urlencode(query + [('resume', str(attempt)), *options.items()])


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
                 login, _resume_url(request, attempt + 1, prompt='', selected=''), RESUME_INTERVAL)


def _choose_account(request: Request, login: str, selection: str) -> HTMLResponse:
    confirm = html.escape(_resume_url(request, 0, prompt='continue', selected=selection))
    waiting = html.escape(_resume_url(request, 1, prompt='switch', selected=selection))
    switch = (f'<a id="switch" href="/auth/federation/logout" target="_blank" rel="noopener" '
              f'data-wait="{waiting}">切换账号</a>')
    actions = (f'<p><a href="{confirm}">继续使用当前账号</a>　{switch}</p>'
               '<p>切换账号会在新窗口退出 WorkSwarm 用户端。请登录其他账号，然后返回本页。</p>'
               '<script>const link = document.getElementById("switch");'
               'link.addEventListener("click", () => setTimeout(() => location.replace(link.dataset.wait), 0));</script>')
    response = _page(200, '选择登录企业广场的账号', f'当前 WorkSwarm 账号：{login}', actions)
    response.headers['X-Frame-Options'] = 'DENY'
    return response


@router.get('/api/v1/enterprise-sso/authorize')
async def authorize(request: Request, state: str = '', redirect_uri: str = '',
                    code_challenge: str = '', code_challenge_method: str = ''):
    target = callback_uri()
    if (not target or redirect_uri != target or not 8 <= len(state) <= 256
            or code_challenge_method != 'S256' or not 43 <= len(code_challenge) <= 128):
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
    prompt = request.query_params.get('prompt')
    if prompt in {'select_account', 'continue', 'switch'}:
        selection = _b64(hmac.digest(_key, json.dumps([state, login]).encode(), 'sha256'))
        same = request.query_params.get('selected') == selection
        if prompt == 'switch' and same:
            if attempt >= RESUME_LIMIT:
                return _page(401, '登录等待已超时', '请回到企业广场重新登录。')
            return _page(200, '正在切换 WorkSwarm 账号', '请在新窗口登录其他账号，本页会自动继续。',
                         '<p><a href="/auth/federation/logout" target="_blank" rel="noopener">重新打开登录窗口</a></p>',
                         _resume_url(request, attempt + 1), RESUME_INTERVAL)
        if prompt == 'select_account' or (prompt == 'continue' and not same):
            return _choose_account(request, login, selection)
    sync_reviewer(login, user.get('manager_access') is True and user.get('is_platform_admin') is True)
    code = secrets.token_urlsafe(32)
    profile = {'id': login, 'login': login, 'name': login, 'avatar_url': None}
    with _lock:
        now = time.monotonic()
        for stale in [key for key, grant in _codes.items() if grant['expires'] < now]:
            del _codes[stale]
        _codes[code] = dict(challenge=code_challenge, redirect_uri=target, profile=profile, expires=now + CODE_TTL)
    return RedirectResponse(target + '?' + urlencode({'code': code, 'state': state}), status_code=302, headers=_headers)
