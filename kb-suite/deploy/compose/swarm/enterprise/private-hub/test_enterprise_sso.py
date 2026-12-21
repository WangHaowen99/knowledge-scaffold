import html
import io
import json
import os
import re
import secrets
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

STATE = tempfile.mkdtemp()
os.environ.setdefault('ENTERPRISE_SSO_KEY_FILE', str(Path(STATE) / 'sso.key'))
os.environ.setdefault('ENTERPRISE_SSO_CALLBACK', 'http://127.0.0.1:9002/api/v1/auth/oauth/workswarm/callback')

import enterprise_market as market  # noqa: E402 -- reads the environment above
import enterprise_policy  # noqa: E402
import enterprise_sso as sso  # noqa: E402
from fastapi import FastAPI, Response  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402
from identity_extensions.workswarm import create_adapter  # noqa: E402
from plugins_market.core.errors import PublishError  # noqa: E402


def package(manifest):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('manifest.json', json.dumps(manifest))
    return data.getvalue()


SYSTEM_PLUGIN = {'package_type': 'extension', 'schemaVersion': 1,
                 'package': {'id': 'example-extension', 'version': '1.0.0', 'domain': 'agentserver'},
                 'display': {'name': {'en': 'Example'}, 'description': {'en': 'Example'}}, 'extensions': []}
EXPERT = {'package_type': 'agent_template', 'name': 'example-expert', 'version': '1.0.0',
          'description': 'Example asset', 'persona': {'dir': 'persona'}}


class SignInTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(sso.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1:5173')
        self.addAsyncCleanup(self.client.aclose)
        self.adapter = create_adapter(provider_id='workswarm', settings={
            'authorize_url': 'http://127.0.0.1:5173/hub-sso/authorize', 'redirect_uri': sso.callback_uri()})
        self.reviewers = Path(tempfile.mkdtemp()) / 'review-admins'
        self.user = {'user_id': 'example-user', 'manager_access': False, 'is_platform_admin': False}

    async def begin(self, token='Bearer ' + 'x' * 32, resume=None, choose=False):
        start = await self.adapter.start_authorization(state=secrets.token_urlsafe(16))
        query = urlsplit(start.url).query + ('' if resume is None else f'&resume={resume}')
        if choose:
            query += '&prompt=select_account'
        identity = AsyncMock(return_value=self.user)
        with patch.object(sso, 'manager_identity', identity), \
                patch.dict(os.environ, {'MARKET_REVIEW_ADMIN_USERNAMES_FILE': str(self.reviewers)}):
            response = await self.client.get('/api/v1/enterprise-sso/authorize?' + query,
                                              headers={'Authorization': token} if token else {})
        return start, response

    async def test_logout_prompts_only_after_success_and_clears_after_login(self):
        app = FastAPI()
        app.add_middleware(sso.AccountChoice)

        @app.post('/api/v1/auth/logout')
        async def logout(status: int):
            return Response(status_code=status)

        @app.get('/api/v1/auth/oauth/workswarm/start')
        async def start():
            return RedirectResponse('/hub-sso/authorize?state=example', status_code=302)

        @app.post('/api/v1/auth/oauth/workswarm/session')
        async def exchange(status: int):
            return Response(status_code=status)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://hub.example.org') as browser:
            for event, expected in (('logout?status=403', False), ('logout?status=200', True),
                                    ('oauth/workswarm/session?status=401', True), ('oauth/workswarm/session?status=200', False)):
                await browser.post('/api/v1/auth/' + event)
                response = await browser.get('/api/v1/auth/oauth/workswarm/start')
                query = parse_qs(urlsplit(response.headers['location']).query)
                self.assertEqual(query.get('prompt'), ['select_account'] if expected else None)
                self.assertEqual(query['state'], ['example'])

    async def test_account_choice_checks_the_current_user_again(self):
        _, response = await self.begin(choose=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn('切换账号', response.text)
        self.assertNotIn('http-equiv="refresh"', response.text)
        confirm = html.unescape(re.search(r'href="([^"]+)"', response.text)[1])
        self.assertNotIn(self.user['user_id'], confirm)
        path = '/api/v1/enterprise-sso/authorize' + confirm
        switching = '/api/v1/enterprise-sso/authorize' + html.unescape(re.search(r'data-wait="([^"]+)"', response.text)[1])
        self.client.headers['Authorization'] = 'Bearer ' + secrets.token_urlsafe()
        with patch.object(sso, 'manager_identity', AsyncMock(return_value=self.user)), \
                patch.dict(os.environ, {'MARKET_REVIEW_ADMIN_USERNAMES_FILE': str(self.reviewers)}):
            waiting = await self.client.get(switching)
            self.assertEqual(self.refresh(waiting)['query']['prompt'], ['switch'])
            self.assertNotIn('location', waiting.headers)
            self.assertEqual((await self.client.get(path)).status_code, 302)
            self.user.update(user_id='example-admin', manager_access=True, is_platform_admin=True)
            changed = await self.client.get(path)
            self.assertIn('当前 WorkSwarm 账号：example-admin', changed.text)
            self.assertFalse(self.reviewers.exists())
            self.assertEqual((await self.client.get(switching)).status_code, 302)
            current = html.unescape(re.search(r'href="([^"]+)"', changed.text)[1])
            self.assertEqual((await self.client.get('/api/v1/enterprise-sso/authorize' + current)).status_code, 302)
            self.assertEqual(self.reviewers.read_text(encoding='utf-8').split(), ['example-admin'])

    async def test_account_choice_survives_same_site_retry(self):
        _, response = await self.begin(token='', choose=True)
        self.assertEqual(self.refresh(response)['query']['prompt'], ['select_account'])
        _, waiting = await self.begin(token='', resume=1, choose=True)
        self.assertNotIn('prompt', self.refresh(waiting)['query'])

    async def test_member_signs_in_with_one_time_code(self):
        start, response = await self.begin()
        self.assertEqual(response.status_code, 302, response.text)
        location = urlsplit(response.headers['location'])
        self.assertEqual(location._replace(query='').geturl(), sso.callback_uri())
        params = {key: value[0] for key, value in parse_qs(location.query).items()}
        self.assertEqual(params['state'], parse_qs(urlsplit(start.url).query)['state'][0])
        result = await self.adapter.complete_authorization(callback_params=params, transaction=start.transaction)
        self.assertEqual(result.user['login'], 'example-user')
        self.assertEqual(await self.adapter.fetch_profile(result.access_token), result.user)
        with self.assertRaises(Exception):
            await self.adapter.complete_authorization(callback_params=params, transaction=start.transaction)
        self.assertFalse(self.reviewers.exists())

    async def test_code_requires_matching_verifier(self):
        start, response = await self.begin()
        params = {key: value[0] for key, value in parse_qs(urlsplit(response.headers['location']).query).items()}
        with self.assertRaises(Exception):
            await self.adapter.complete_authorization(callback_params=params,
                                                      transaction={'code_verifier': secrets.token_urlsafe(48)})

    async def test_platform_admin_becomes_reviewer_and_loses_it_when_demoted(self):
        self.user.update(manager_access=True, is_platform_admin=True)
        await self.begin()
        self.assertEqual(self.reviewers.read_text(encoding='utf-8').split(), ['example-user'])
        self.user['is_platform_admin'] = False
        await self.begin()
        self.assertEqual(self.reviewers.read_text(encoding='utf-8').split(), [])

    async def test_missing_session_resumes_from_the_user_web_page(self):
        start, response = await self.begin(token='Bearer ')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('location', response.headers)
        refresh = self.refresh(response)
        self.assertEqual(refresh['delay'], '0')
        self.assertEqual(refresh['query']['resume'], ['1'])
        self.assertEqual(refresh['query']['state'], parse_qs(urlsplit(start.url).query)['state'])
        self.assertNotIn('code', refresh['query'])

    async def test_signed_out_user_waits_and_resumes_after_signing_in(self):
        _, response = await self.begin(token='Bearer ', resume=1)
        self.assertIn('target="_blank"', response.text)
        refresh = self.refresh(response)
        self.assertEqual((refresh['delay'], refresh['query']['resume']), (str(sso.RESUME_INTERVAL), ['2']))
        _, response = await self.begin(resume=2)
        self.assertEqual(response.status_code, 302)
        self.assertIn('code=', response.headers['location'])

    async def test_waiting_stops_before_the_hub_sign_in_state_expires(self):
        for resume in (sso.RESUME_LIMIT, 'x'):
            _, response = await self.begin(token='Bearer ', resume=resume)
            self.assertEqual(response.status_code, 401)
            self.assertNotIn('http-equiv="refresh"', response.text)

    async def test_expired_user_web_session_waits_for_a_new_sign_in(self):
        start = await self.adapter.start_authorization(state=secrets.token_urlsafe(16))
        refused = AsyncMock(side_effect=sso.HTTPException(401, 'expired'))
        with patch.object(sso, 'manager_identity', refused):
            response = await self.client.get('/api/v1/enterprise-sso/authorize?' + urlsplit(start.url).query,
                                              headers={'Authorization': 'Bearer ' + 'x' * 32})
        self.assertEqual(self.refresh(response)['query']['resume'], ['2'])

    @staticmethod
    def refresh(response):
        match = re.search(r'http-equiv="refresh" content="(\d+);url=([^"]+)"', response.text)
        delay, target = match.group(1), html.unescape(match.group(2))
        return {'delay': delay, 'query': parse_qs(urlsplit(target).query), 'target': target}

    async def test_foreign_callback_is_refused(self):
        with patch.object(self.adapter, 'redirect_uri', 'http://127.0.0.1:8099/callback'):
            _, response = await self.begin()
        self.assertEqual(response.status_code, 400)

    async def test_expired_or_tampered_tokens_are_rejected(self):
        profile = {'id': 'example-user', 'login': 'example-user', 'name': 'example-user', 'avatar_url': None}
        token = sso.issue_token(profile)
        self.assertEqual(sso.verify_token(token), profile)
        self.assertIsNone(sso.verify_token(token[:-2] + ('AA' if not token.endswith('AA') else 'BB')))
        with patch.object(time, 'time', return_value=time.time() + sso.TOKEN_TTL + 1):
            self.assertIsNone(sso.verify_token(token))


class PolicyTests(unittest.TestCase):
    def test_only_system_channel_publishes_system_plugins(self):
        publish = enterprise_policy.guard(lambda **kwargs: 'published')
        with self.assertRaises(PublishError):
            publish(content=package(SYSTEM_PLUGIN), filename='extension.zip', is_system_token=False)
        self.assertEqual(publish(content=package(SYSTEM_PLUGIN), filename='extension.zip', is_system_token=True),
                         'published')
        self.assertEqual(publish(content=package(EXPERT), filename='expert.zip', is_system_token=False), 'published')
        self.assertEqual(publish(content=b'invalid', filename='broken.zip', is_system_token=False), 'published')

    def test_policy_rebinds_imported_references(self):
        import plugins_market.services.plugin as service
        import routers_probe  # noqa: F401 -- see setUpModule

        self.assertTrue(getattr(service.publish, 'enterprise_guarded', False))
        self.assertIs(routers_probe.publish, service.publish)


def setUpModule():
    import sys
    import types

    import plugins_market.services.plugin as service

    probe = types.ModuleType('plugins_market.routers_probe')
    probe.publish = service.publish
    sys.modules['plugins_market.routers_probe'] = probe
    sys.modules['routers_probe'] = probe
    enterprise_policy.apply()


if __name__ == '__main__':
    unittest.main()
