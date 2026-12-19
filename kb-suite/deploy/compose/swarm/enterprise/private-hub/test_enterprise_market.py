import io
import json
import secrets
import unittest
import zipfile
from unittest.mock import AsyncMock, patch

import httpx

import enterprise_market as market


def bundle(plugin=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        if plugin:
            archive.writestr('manifest.json', json.dumps({
                'package_type': 'plugin', 'id': 'example-kit', 'name': 'Example kit',
                'display_name': 'Example kit', 'description': 'Example plugin',
                'version': '1.0.0', 'skills': [{'dir': 'skills/example-task'}],
            }))
        path = 'skills/example-task/SKILL.md' if plugin else 'SKILL.md'
        archive.writestr(path, '---\nname: example-task\ndescription: Example task\nversion: "1.0.0"\n'
                               'metadata:\n  version: "1.0.0"\n---\n\n# Example task\n\nList the requested tasks.\n')
    return data.getvalue()


class MarketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=market.app),
                                        base_url='https://manager.example.org/api/v1/enterprise-market/')
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {'Origin': market.manager_origin, 'Authorization': 'Bearer ' + secrets.token_urlsafe()}
        self.user = {'user_id': 'example', 'manager_access': True, 'is_platform_admin': True}
        self.file = {'file': ('task.zip', bundle())}
        self.identity_code = 200

    async def identity(self, request):
        self.identity_url = str(request.url)
        return httpx.Response(200, json={'code': self.identity_code, 'data': self.user})

    async def submit(self, action='preview', digest=''):
        with patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', self.identity):
            return await self.client.post(action, files=self.file, headers=self.headers, data={'digest': digest})

    async def test_role_and_origin(self):
        self.assertEqual((await self.client.get('catalog')).status_code, 401)
        self.user['is_platform_admin'] = False
        self.assertEqual((await self.submit()).status_code, 403)
        self.user['is_platform_admin'] = True
        self.headers['Origin'] = 'https://other.example.org'
        self.assertEqual((await self.submit()).status_code, 403)

    async def test_manager_url_preserves_deployment_prefix(self):
        with patch.object(market, 'manager_url', 'https://manager.example.org/control'):
            self.assertEqual((await self.submit()).status_code, 200)
        self.assertEqual(self.identity_url, 'https://manager.example.org/control/api/v1/authz/me')

    async def test_incomplete_identity_or_permissions_cannot_publish(self):
        for field, value in [('user_id', ''), ('manager_access', False), ('is_platform_admin', 1)]:
            with self.subTest(field=field), patch.dict(self.user, {field: value}):
                self.assertEqual((await self.submit('publish')).status_code, 403)
        self.identity_code = 403
        self.assertEqual((await self.submit('publish')).status_code, 403)

    async def test_skill_preview_and_publish(self):
        response = await self.submit()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['plugin_type'], 'skill')
        published = {'plugin_id': 'example-task', 'version': '1.0.0', 'publish_result': 'publish_success'}
        with patch.object(market, 'hub_request', AsyncMock(return_value=published)) as submit:
            result = await self.submit('publish', response.json()['digest'])
            self.assertEqual(result.json()['publish_result'], 'publish_success')
            submit.assert_awaited_once()
            self.assertEqual(submit.await_args.args, ('POST', '/api/v1/plugins'))

    async def test_plugin_preview(self):
        self.file = {'file': ('kit.zip', bundle(plugin=True))}
        result = await self.submit()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['plugin_type'], 'agent-plugin')

    async def test_changed_file_or_actor_needs_preview(self):
        digest = (await self.submit()).json()['digest']
        self.user['user_id'] = 'another-example'
        self.assertEqual((await self.submit('publish', digest)).status_code, 409)
        self.user['user_id'] = 'example'
        self.file = {'file': ('task.zip', bundle(plugin=True))}
        self.assertEqual((await self.submit('publish', digest)).status_code, 409)

    async def offline(self, asset='example-asset', version='1.0.0'):
        with patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', self.identity):
            return await self.client.delete(f'assets/{asset}/versions/{version}', headers=self.headers)

    async def test_offline_deletes_only_a_listed_version(self):
        with patch.object(market, 'listed_version', return_value='example-task') as listed, \
                patch.object(market, 'hub_request', AsyncMock(return_value={})) as remove:
            response = await self.offline()
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {'asset_id': 'example-asset', 'name': 'example-task', 'version': '1.0.0'})
            listed.assert_called_once_with('example-asset', '1.0.0')
            self.assertEqual(remove.await_args.args, ('DELETE', '/api/v1/plugins/example-asset/versions/1.0.0'))
            self.assertEqual(remove.await_args.kwargs['headers'], {'X-System-Token': market.service_key})
            listed.return_value = None
            remove.reset_mock()
            self.assertEqual((await self.offline('private-asset')).status_code, 404)
            remove.assert_not_awaited()

    async def test_offline_requires_manager_origin_and_platform_admin(self):
        with patch.object(market, 'listed_version', return_value='example-task'), \
                patch.object(market, 'hub_request', AsyncMock(return_value={})) as remove:
            self.headers['Origin'] = 'https://other.example.org'
            self.assertEqual((await self.offline()).status_code, 403)
            self.headers['Origin'] = market.manager_origin
            self.user['is_platform_admin'] = False
            self.assertEqual((await self.offline()).status_code, 403)
            remove.assert_not_awaited()

    async def test_invalid_and_oversize_packages(self):
        self.file = {'file': ('task.zip', b'invalid')}
        self.assertEqual((await self.submit()).status_code, 400)
        with patch.object(market, 'limit', 3):
            self.assertEqual((await self.submit()).status_code, 413)
