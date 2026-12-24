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


def archive(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as package:
        for name, content in files.items():
            package.writestr(name, content if isinstance(content, str) else json.dumps(content))
    return data.getvalue()


SUMMARY = {'version': '1.0.0', 'description': 'Example asset'}
APP_YAML = ('name: example-app\nversion: 1.0.0\ndisplay_name: Example App\ndescription: Example application\n'
            'runtime:\n  type: app\nmetadata:\n  author: example\n  app:\n    requires_project: false\n'
            '    permissions: []\n')
APP_PAGE = ('<!doctype html><html lang="en"><head><meta charset="utf-8" /><title>Example App</title>'
            '<meta name="application-version" content="1.0.0" /></head><body><main id="app"></main></body></html>\n')
# Bare manifests are wrapped by the Hub; apps use its market layout: <top>/plugin.yaml and <top>/<name>/.
ASSETS = {
    'agent-mcp': {'manifest.json': {**SUMMARY, 'package_type': 'mcp', 'id': 'example-connector',
                                    'name': 'example-connector',
                                    'integration': {'type': 'remote-mcp', 'file': 'mcp.json'}},
                  'mcp.json': {'mcpServers': {'example': {'url': 'https://example.com/mcp'}}}},
    'agent-template': {'manifest.json': {**SUMMARY, 'package_type': 'agent_template', 'name': 'example-expert',
                                         'persona': {'dir': 'persona'}},
                       'persona/persona.md': '# Persona\n\nAnswer with the requested facts.\n'},
    'agent-group': {'manifest.json': {**SUMMARY, 'package_type': 'agent_group', 'name': 'example-team',
                                      'instruction': 'The leader assigns each task to the analyst.',
                                      'agents': ['leader', 'analyst']},
                    **{f'agents/{role}/manifest.json': {**SUMMARY, 'package_type': 'agent_template',
                                                       'name': role, 'persona': {'dir': 'persona'}}
                       for role in ('leader', 'analyst')},
                    'agents/leader/AGENT.md': '# Coordinate',
                    'agents/leader/persona/role.md': '# Leader',
                    'agents/analyst/persona/role.md': '# Analyst'},
    'app': {'example-app/plugin.yaml': APP_YAML, 'example-app/example-app/index.html': APP_PAGE},
}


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

    async def test_catalog_rejects_unknown_filters(self):
        with patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', self.identity):
            for query in ({'kind': 'example-kind'}, {'review': 'approved'}, {'page': 0}, {'page_size': 201}):
                response = await self.client.get('catalog', params=query, headers=self.headers)
                self.assertEqual(response.status_code, 400, query)

    def catalog_database(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        from plugins_market.models.market_assets import MarketAssetDB, MarketAssetVersionDB

        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        for model in (MarketAssetDB, MarketAssetVersionDB):
            model.__table__.create(engine)
        local = sessionmaker(bind=engine)
        with local() as session:
            for index, (kind, status) in enumerate((('skill', 'APPROVED'), ('agent-plugin', 'PENDING'),
                                                    ('agent-plugin', 'APPROVED'))):
                asset = f'example-asset-{index}'
                session.add(MarketAssetDB(asset_id=asset, asset_type=kind, plugin_type=kind, name=asset,
                                          display_name=asset, publisher_id='example', publisher_name='example',
                                          visibility='public', public_latest_version='' if status == 'PENDING' else '1.0.0'))
                session.add(MarketAssetVersionDB(version_id=asset + '-v1', asset_id=asset, version='1.0.0',
                                                 moderation_status=status, create_time=1700000000000 + index))
            session.add(MarketAssetVersionDB(version_id='older', asset_id='example-asset-2', version='0.9.0',
                                             moderation_status='APPROVED'))
            session.commit()
        return local

    async def test_catalog_filters_versions_and_keeps_overview_counts(self):
        with patch('plugins_market.core.database.SessionLocal', self.catalog_database()), \
                patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', self.identity):
            for query, names in (({}, {0, 1, 2}), ({'kind': 'agent-plugin'}, {1, 2}), ({'review': 'pending'}, {1}),
                                 ({'kind': 'skill', 'review': 'pending'}, set())):
                response = await self.client.get('catalog', params=query, headers=self.headers)
                self.assertEqual(response.status_code, 200, query)
                data = response.json()['data'] if 'data' in response.json() else response.json()
                self.assertEqual({item['name'] for item in data['items']}, {f'example-asset-{i}' for i in names}, query)
                self.assertEqual((data['counts']['skill'], data['counts']['agent-plugin'], data['pending']), (1, 1, 1))
                self.assertEqual(data['version_counts']['agent-plugin'], 3)
                self.assertEqual(data['version_counts']['agent-group'], 0)
                self.assertEqual(data['total'], len(data['items']))
                if query == {'review': 'pending'}:
                    submission, = data['items']
                    self.assertEqual(submission['submitted_at_ms'], 1700000000001)
                    self.assertEqual(submission['version_id'], 'example-asset-1-v1')
            versions = set()
            for page in (1, 2):
                response = await self.client.get('catalog', headers=self.headers, params={
                    'kind': 'agent-plugin', 'page': page, 'page_size': 2})
                result = response.json()
                self.assertEqual(result['total'], 3)
                versions.update((row['asset_id'], row['version']) for row in result['items'])
            self.assertEqual(len(versions), 3)

    async def review(self, **changes):
        data = dict(version='1.0.0', version_id='example-asset-1-v1', action='approve')
        with patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', self.identity):
            return await self.client.post('assets/example-asset-1/moderation', headers=self.headers, data=data | changes)

    async def test_review_uses_current_operator_and_selected_version(self):
        self.user['user_id'] = 'example-reviewer'
        with patch('plugins_market.core.database.SessionLocal', self.catalog_database()), \
                patch('plugins_market.core.s3_storage_client.get_storage_client'), \
                patch('plugins_market.services.plugin.moderate_skill_asset_service', return_value={}) as decide:
            for action, reason in [('approve', None), ('reject', '请补充使用说明')]:
                result = await self.review(action=action, reason=f' {reason} ', actor='other-user')
                self.assertEqual(result.status_code, 200, result.text)
                params = decide.call_args.kwargs
                self.assertEqual((params['asset_id'], params['version']), ('example-asset-1', '1.0.0'))
                self.assertEqual((params['action'], params['reason']), (action, reason))
                self.assertEqual(params['auth'].acting_user_id, 'example-reviewer')
                self.assertFalse(params['auth'].is_admin)
                self.assertTrue(params['auth'].is_market_moderation_admin)
            decide.side_effect = market.PublishError(code=403, error='self_moderation_forbidden', message='不能审核自己的投稿')
            self.assertEqual((await self.review()).status_code, 403)

    async def test_review_eligibility_uses_actor_not_publisher_display_name(self):
        with patch('plugins_market.core.database.SessionLocal', self.catalog_database()), \
                patch.object(market.settings, 'allow_self_moderation', False), \
                patch('plugins_market.services.plugin.moderate_skill_asset_service') as decide:
            mine = await market.catalog(review='pending', actor='example')
            other = await market.catalog(review='pending', actor='example-reviewer')
            self.assertTrue(mine['items'][0]['self_review_blocked'])
            self.assertFalse(other['items'][0]['self_review_blocked'])
            for action in ('approve', 'reject'):
                result = await self.review(action=action, reason='example', actor='example-reviewer')
                self.assertEqual(result.status_code, 403)
            decide.assert_not_called()

    async def test_private_expert_is_reviewable_without_public_listing(self):
        from plugins_market.models.market_assets import MarketAssetDB

        local = self.catalog_database()
        with local() as session:
            item = session.get(MarketAssetDB, 'example-asset-1')
            item.visibility = 'private'
            item.plugin_type = 'agent-template'
            session.commit()
        self.user['user_id'] = 'example-reviewer'
        with patch('plugins_market.core.database.SessionLocal', local), \
                patch('plugins_market.core.s3_storage_client.get_storage_client'), \
                patch('plugins_market.services.plugin.moderate_skill_asset_service', return_value={}) as decide:
            public = await market.catalog(actor='example-reviewer')
            self.assertEqual((public['pending'], public['version_counts']['agent-template']), (1, 0))
            self.assertNotIn('example-asset-1', [item['asset_id'] for item in public['items']])
            queue = await market.catalog(review='pending', actor='example-reviewer')
            self.assertEqual([row['visibility'] for row in queue['items']], ['private'])
            self.assertEqual((await self.review()).status_code, 200)
            self.assertEqual(decide.call_args.kwargs['asset_id'], 'example-asset-1')
            with local() as session:
                self.assertEqual(session.get(MarketAssetDB, 'example-asset-1').visibility, 'private')

    async def test_only_current_manual_queue_items_can_be_reviewed(self):
        from plugins_market.models.market_assets import MarketAssetDB, MarketAssetVersionDB

        local = self.catalog_database()
        with patch('plugins_market.core.database.SessionLocal', local), \
                patch('plugins_market.services.plugin.moderate_skill_asset_service') as decide:
            self.assertEqual((await self.review(version_id='replaced')).status_code, 409)
            self.assertEqual((await self.review(version='2.0.0')).status_code, 409)
            for visibility, status, result in [('private', 'APPROVED', 'publish_success'),
                                               ('public', 'PENDING', 'reviewing'),
                                               ('public', 'APPROVED', 'publish_success'),
                                               ('public', 'REJECTED', 'publish_failed')]:
                with local() as session:
                    session.get(MarketAssetDB, 'example-asset-1').visibility = visibility
                    row = session.get(MarketAssetVersionDB, 'example-asset-1-v1')
                    row.moderation_status, row.publish_result = status, result
                    session.commit()
                self.assertEqual((await self.review()).status_code, 409)
                queue = await market.catalog(review='pending', actor='example-reviewer')
                self.assertEqual((queue['pending'], queue['items']), (0, []))
            decide.assert_not_called()

    async def test_review_checks_manager_permissions_and_reject_reason(self):
        self.assertEqual((await self.review(action='reject', reason='  ')).status_code, 422)
        self.assertEqual((await self.review(action='delete')).status_code, 400)
        with patch.dict(self.headers, {'Origin': 'https://other.example.org'}):
            self.assertEqual((await self.review()).status_code, 403)
        self.user['is_platform_admin'] = False
        self.assertEqual((await self.review()).status_code, 403)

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
            # The system channel publishes as the Hub system user, so the Manager operator goes into the notes.
            self.assertIn('example', submit.await_args.kwargs['data']['version_desc'])

    async def test_plugin_preview(self):
        self.file = {'file': ('kit.zip', bundle(plugin=True))}
        result = await self.submit()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['plugin_type'], 'agent-plugin')

    async def test_connector_expert_team_and_app_preview(self):
        for kind, files in ASSETS.items():
            with self.subTest(kind=kind):
                self.file = {'file': ('example-asset.zip', archive(files))}
                result = await self.submit()
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()['plugin_type'], kind)

    async def test_native_expert_without_version_has_an_initial_release(self):
        files = ASSETS['agent-template'].copy()
        files['manifest.json'] = files['manifest.json'].copy()
        del files['manifest.json']['version']
        self.file = {'file': ('example.zip', archive(files))}
        preview = await self.submit()
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()['version'], '1.0.0')

    async def test_unusable_experts_rejected_before_publish(self):
        for kind, missing in [('agent-template', 'persona/persona.md'), ('agent-group', 'agents/leader/AGENT.md'),
                              ('agent-group', 'agents/analyst/manifest.json')]:
            with self.subTest(missing=missing):
                files = ASSETS[kind].copy()
                del files[missing]
                self.file = {'file': ('example.zip', archive(files))}
                self.assertEqual((await self.submit()).status_code, 400)

    async def test_system_plugin_is_rejected(self):
        # A system plugin extends the shared AgentServer process, so it never enters the enterprise catalog.
        self.file = {'file': ('example-extension.zip', archive({'manifest.json': {
            'package_type': 'extension', 'schemaVersion': 1,
            'package': {'id': 'example-extension', 'version': '1.0.0', 'domain': 'agentserver'},
            'display': {'name': {'en': 'Example'}, 'description': {'en': 'Example'}}, 'extensions': [],
        }}))}
        result = await self.submit()
        self.assertEqual(result.status_code, 400, result.text)

    async def test_connector_identity_comes_from_manifest_not_archive_or_folder(self):
        files = ASSETS['agent-mcp']
        for prefix in ('', 'release_v1.0.0/'):
            self.file = {'file': ('other_v1.0.0.zip', archive({prefix + key: value for key, value in files.items()}))}
            preview = await self.submit()
            self.assertEqual(preview.status_code, 200, preview.text)
            self.assertEqual(preview.json()['name'], 'example-connector')
            with patch.object(market, 'hub_request', AsyncMock(return_value={'plugin_id': 'synthetic'})) as submit:
                result = await self.submit('publish', preview.json()['digest'])
                self.assertEqual(result.status_code, 200, result.text)
                wrapped = submit.await_args.kwargs['files']['file'][1]
                self.assertEqual(market.validate_runtime_bundle(wrapped)['name'], 'example-connector')
                self.assertEqual(market.inspect_bundle(wrapped, 'other.zip')[0], wrapped)
        invalid = dict(files, **{'manifest.json': dict(files['manifest.json'], id='not_valid')})
        self.file = {'file': ('valid.zip', archive(invalid))}
        self.assertEqual((await self.submit()).status_code, 400)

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
