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
from fastapi import FastAPI  # noqa: E402
from identity_extensions.workswarm import create_adapter  # noqa: E402
from plugins_market.core.errors import PublishError  # noqa: E402
from plugins_market.core.oauth_session_store import _MemoryOAuthStore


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


class SigningKeyTests(unittest.TestCase):
    def test_descriptor_is_closed_when_stream_creation_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sso.key'
            with patch.dict(os.environ, {'ENTERPRISE_SSO_KEY_FILE': str(path)}), \
                    patch.object(os, 'fdopen', side_effect=OSError('stream unavailable')) as stream:
                with self.assertRaisesRegex(OSError, 'stream unavailable'):
                    sso._signing_key()
                with self.assertRaises(OSError):
                    os.fstat(stream.call_args.args[0])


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

    async def begin(self, token='Bearer ' + 'x' * 32, resume=None):
        start = await self.adapter.start_authorization(state=secrets.token_urlsafe(16))
        params = httpx.URL(start.url).params
        if resume is not None:
            params = params.set('resume', str(resume))
        identity = AsyncMock(return_value=self.user)
        with patch.object(sso, 'manager_identity', identity), \
                patch.dict(os.environ, {'MARKET_REVIEW_ADMIN_USERNAMES_FILE': str(self.reviewers)}):
            response = await self.client.get('/api/v1/enterprise-sso/authorize', params=params,
                                              headers={'Authorization': token} if token else {})
        return start, response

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
            response = await self.client.get('/api/v1/enterprise-sso/authorize', params=httpx.URL(start.url).params,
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

    async def test_incomplete_authorization_request_is_refused(self):
        start = await self.adapter.start_authorization(state=secrets.token_urlsafe(16))
        params = httpx.URL(start.url).params
        for field in ('state', 'code_challenge', 'code_challenge_method', 'redirect_uri'):
            with self.subTest(field=field):
                result = await self.client.get('/api/v1/enterprise-sso/authorize', params=params.remove(field))
                self.assertEqual(result.status_code, 400)

    async def test_expired_or_tampered_tokens_are_rejected(self):
        profile = {'id': 'example-user', 'login': 'example-user', 'name': 'example-user', 'avatar_url': None}
        token = sso.issue_token(profile)
        self.assertEqual(sso.verify_token(token), profile)
        self.assertIsNone(sso.verify_token(token[:-2] + ('AA' if not token.endswith('AA') else 'BB')))
        with patch.object(time, 'time', return_value=time.time() + sso.TOKEN_TTL + 1):
            self.assertIsNone(sso.verify_token(token))


class EntryTests(unittest.IsolatedAsyncioTestCase):
    manager = '/api/v1/enterprise-market/sso/start'
    publish = '/api/v1/enterprise-sso/publish'
    desktop_ticket = '/api/v1/enterprise-sso/desktop-publish-ticket'
    desktop_enter = '/api/v1/auth/workswarm/desktop-enter'
    enter = '/api/v1/auth/workswarm/enter'
    member_origin = 'https://user.example.org'
    hub_site = 'https://hub.example.org'

    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(sso.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=self.hub_site)
        self.addAsyncCleanup(self.client.aclose)
        self.admin = {'user_id': 'example-admin', 'manager_access': True, 'is_platform_admin': True}
        self.member = {'user_id': 'example-member', 'manager_access': False, 'is_platform_admin': False}
        self.enterContext(patch.object(sso, 'user_origin', self.member_origin))
        self.enterContext(patch.object(sso, 'hub_origin', self.hub_site))
        self.enterContext(patch.object(sso, 'get_oauth_str_store', return_value=_MemoryOAuthStore()))
        self.source = self.enterContext(patch.object(market, 'manager_identity', AsyncMock(return_value=self.admin)))
        self.user = self.enterContext(patch.object(sso, 'manager_identity', AsyncMock(return_value=self.member)))
        self.reviewer = self.enterContext(patch.object(sso, 'sync_reviewer'))
        self.session = self.enterContext(patch.object(sso, 'create_session', return_value=('example-session', 'example-csrf')))
        self.deleted = self.enterContext(patch.object(sso, 'delete_session'))

    async def submit(self, path, origin, **data):
        return await self.client.post(path, headers={'Origin': origin}, data=data)

    async def test_each_entry_replaces_the_hub_identity_and_opens_its_own_target(self):
        manager = await self.submit(self.manager, market.manager_origin)
        user = await self.submit(self.publish, self.member_origin)
        self.assertNotIn('example-member', user.text)
        self.assertEqual(user.headers['cache-control'], 'no-store')
        member_ticket = re.search(r'name="ticket" value="([^"]+)"', user.text)[1]
        for origin, ticket, target, login, admin in (
                (market.manager_origin, manager.json()['ticket'], '/', 'example-admin', True),
                (self.member_origin, member_ticket, '/profile/publish', 'example-member', False)):
            result = await self.submit(self.enter, origin, ticket=ticket)
            self.assertEqual(result.status_code, 303)
            self.assertEqual(result.headers['location'], target)
            self.assertEqual(self.session.call_args.kwargs['user_id'], login)
            self.reviewer.assert_called_with(login, admin)
            self.assertEqual((await self.submit(self.enter, origin, ticket=ticket)).status_code, 401)
        self.deleted.assert_called_once_with('example-session')
        self.assertEqual(self.session.call_count, 2)

    async def test_card_opens_author_detail_with_member_identity(self):
        page = await self.submit(self.publish, self.member_origin, asset_id='example-asset')
        ticket = re.search(r'name="ticket" value="([^"]+)"', page.text)[1]
        result = await self.submit(self.enter, self.member_origin, ticket=ticket)
        self.assertEqual(result.headers['location'], '/profile/plugins/example-asset')
        self.assertEqual(self.session.call_args.kwargs['user_id'], 'example-member')
        self.assertEqual((await self.submit(self.publish, self.member_origin, asset_id='../other')).status_code, 400)

    async def test_admin_using_user_web_keeps_their_role_and_opens_publish(self):
        self.user.return_value = self.admin
        page = await self.submit(self.publish, self.member_origin)
        ticket = re.search(r'name="ticket" value="([^"]+)"', page.text)[1]
        result = await self.submit(self.enter, self.member_origin, ticket=ticket)
        self.assertEqual(result.headers['location'], '/profile/publish')
        self.reviewer.assert_called_once_with('example-admin', True)
        self.source.assert_not_called()

    async def test_entry_is_bound_to_origin_and_expires(self):
        ticket = (await self.submit(self.manager, market.manager_origin)).json()['ticket']
        self.assertEqual((await self.submit(self.enter, self.member_origin, ticket=ticket)).status_code, 401)
        self.assertEqual((await self.submit(self.enter, 'https://other.example.org', ticket=ticket)).status_code, 403)
        with patch.object(time, 'monotonic', return_value=time.monotonic() + sso.CODE_TTL + 1):
            self.assertEqual((await self.submit(self.enter, market.manager_origin, ticket=ticket)).status_code, 401)
        self.session.assert_not_called()

    async def test_invalid_source_sessions_do_not_fall_back_to_another_identity(self):
        self.source.return_value = self.member
        self.assertEqual((await self.submit(self.manager, market.manager_origin)).status_code, 403)
        self.assertEqual((await self.submit(self.manager, self.member_origin)).status_code, 403)
        self.assertEqual((await self.submit(self.publish, market.manager_origin)).status_code, 403)
        self.user.side_effect = sso.HTTPException(401, 'expired')
        response = await self.submit(self.publish, self.member_origin)
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('ticket', response.text)
        self.session.assert_not_called()

    async def test_desktop_ticket_exchanges_bearer_token_and_enters_publish_via_post_form(self):
        issued = await self.client.post(self.desktop_ticket, headers={'Authorization': 'Bearer synthetic-token'})
        self.assertEqual(issued.status_code, 200)
        self.assertEqual(issued.headers['cache-control'], 'no-store')
        ticket = issued.json()['ticket']
        self.assertEqual(len(ticket), 43)
        # GET renders the auto-submit form without consuming the one-time ticket.
        landing = await self.client.get(self.desktop_enter, params={'ticket': ticket})
        self.assertEqual(landing.status_code, 200)
        self.assertEqual(landing.headers['cache-control'], 'no-store')
        self.assertIn('action="/api/v1/auth/workswarm/enter"', landing.text)
        self.assertIn(f'value="{ticket}"', landing.text)
        self.session.assert_not_called()
        # Same-origin POST consumes the ticket once and signs in to /profile/publish.
        entered = await self.submit(self.enter, self.hub_site, ticket=ticket)
        self.assertEqual(entered.status_code, 303)
        self.assertEqual(entered.headers['location'], '/profile/publish')
        self.assertEqual(self.session.call_args.kwargs['user_id'], 'example-member')
        self.reviewer.assert_called_with('example-member', False)
        self.assertEqual((await self.submit(self.enter, self.hub_site, ticket=ticket)).status_code, 401)

    async def test_desktop_ticket_validates_asset_id_auth_and_ticket_format(self):
        bad_asset = await self.client.post(self.desktop_ticket,
                                           headers={'Authorization': 'Bearer synthetic-token'},
                                           data={'asset_id': '../bad'})
        self.assertEqual(bad_asset.status_code, 400)
        self.user.side_effect = sso.HTTPException(401, 'expired')
        unauthorized = await self.client.post(self.desktop_ticket,
                                              headers={'Authorization': 'Bearer expired-token'})
        self.assertEqual(unauthorized.status_code, 401)
        self.assertEqual((await self.client.get(self.desktop_enter, params={'ticket': 'short'})).status_code, 400)
        self.assertEqual((await self.client.get(self.desktop_enter)).status_code, 400)
        self.session.assert_not_called()

    async def test_desktop_ticket_cannot_be_redeemed_with_user_or_manager_origin(self):
        ticket = (await self.client.post(self.desktop_ticket,
                                         headers={'Authorization': 'Bearer synthetic-token'})).json()['ticket']
        for wrong_origin in (self.member_origin, market.manager_origin):
            self.assertEqual((await self.submit(self.enter, wrong_origin, ticket=ticket)).status_code, 401)
        self.session.assert_not_called()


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
