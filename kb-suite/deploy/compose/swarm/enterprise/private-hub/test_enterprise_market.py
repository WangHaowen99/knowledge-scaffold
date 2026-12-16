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
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=market.app), base_url='https://manager.example.org')
        self.addAsyncCleanup(self.client.aclose)
        self.headers = {'Origin': market.manager_origin, 'Authorization': 'Bearer ' + secrets.token_urlsafe()}
        self.user = {'user_id': 'example', 'manager_access': True, 'is_platform_admin': True}
        self.file = {'file': ('task.zip', bundle())}

    async def identity(self, *args, **kwargs):
        return httpx.Response(200, json={'code': 200, 'data': self.user}, request=httpx.Request('GET', market.manager_url))

    async def submit(self, action='preview', digest=''):
        with patch.object(httpx.AsyncClient, 'get', self.identity):
            return await self.client.post(market.base + '/' + action, files=self.file,
                                          headers=self.headers, data={'digest': digest})

    async def test_role_and_origin(self):
        self.assertEqual((await self.client.get(market.base + '/catalog')).status_code, 401)
        self.user['is_platform_admin'] = False
        self.assertEqual((await self.submit()).status_code, 403)
        self.user['is_platform_admin'] = True
        self.headers['Origin'] = 'https://other.example.org'
        self.assertEqual((await self.submit()).status_code, 403)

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

    async def test_invalid_and_oversize_packages(self):
        self.file = {'file': ('task.zip', b'invalid')}
        self.assertEqual((await self.submit()).status_code, 400)
        with patch.object(market, 'limit', 3):
            self.assertEqual((await self.submit()).status_code, 413)
