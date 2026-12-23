import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from plugins_market.core.auth import require_auth

import enterprise_market as market
import preset_catalog
import test_enterprise_market as fixtures


class PresetTests(unittest.IsolatedAsyncioTestCase):
    catalog_database = fixtures.MarketTests.catalog_database
    identity = fixtures.MarketTests.identity

    async def asyncSetUp(self):
        await fixtures.MarketTests.asyncSetUp(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.source = root / 'catalog.json'
        self.store = root / 'catalog.sqlite'
        self.catalog = preset_catalog.PresetCatalog(self.source, self.store)
        self.enterContext(patch.object(market, 'presets', self.catalog))
        self.enterContext(patch.object(preset_catalog, 'presets', self.catalog))
        self.enterContext(patch('plugins_market.core.database.SessionLocal', self.catalog_database()))
        self.enterContext(patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', self.identity))
        self.enterContext(patch.dict(market.app.dependency_overrides, {require_auth: lambda: 'example'}))
        self.connector = dict(key='preset-connector', title='Sample connector', kind='agent-mcp',
                              revision='', description='Synthetic', updated='2026-01-01')
        self.skill = dict(key='preset-skill', kind='skill', title='Sample skill', revision='1.0.0',
                          description='Synthetic', updated='2026-01-01', asset_id='example-asset-0')

    def save(self, *items):
        previous = self.source.stat().st_mtime_ns if self.source.exists() else 0
        self.source.write_text(json.dumps(items), encoding='utf-8')
        if previous:
            os.utime(self.source, ns=(previous + 1000000, previous + 1000000))

    async def gallery(self):
        response = await self.client.get('https://gallery.example.org/api/v1/enterprise-presets')
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_skill_archive_keeps_signed_https_url_and_trusts_managed_edge(self):
        source = 'https://skills.example.org/enterprise-skills/demo.zip?part=one%2Ftwo'
        response = httpx.Response(200, request=httpx.Request('GET', source), content=b'sample')
        with patch('preset_catalog.ssl.create_default_context') as context, patch('preset_catalog.httpx.stream') as stream:
            stream.return_value.__enter__.return_value = response
            self.assertEqual(preset_catalog.skill_archive({'source_url': source}), b'sample')
        context.assert_called_once_with(cafile='/etc/skillhub/roots.pem')
        stream.assert_called_once_with('GET', source, verify=context.return_value, timeout=25,
                                       trust_env=False, follow_redirects=False)

    def test_skill_archive_rejects_invalid_sources_before_download(self):
        sources = ('https://unlisted.example.org/demo.zip', 'https://skills.example.org/other/demo.zip',
                   'https://skills.example.org:8080/enterprise-skills/demo.zip',
                   'https://skills.example.org/enterprise-skills/../demo.zip')
        with patch('preset_catalog.httpx.stream') as stream:
            for source in sources:
                with self.subTest(source=source), self.assertRaises(preset_catalog.HTTPException) as error:
                    preset_catalog.skill_archive({'source_url': source})
                self.assertEqual(error.exception.status_code, 409)
            stream.assert_not_called()

    async def test_public_download_requires_login_and_rechecks_offline(self):
        import io
        import zipfile

        self.save(dict(self.connector, transport='streamable-http', service='sample-link',
                       fields=['Authorization'], url='https://private.example.org', headers={'Authorization': 'private'}))
        endpoint = 'https://gallery.example.org/api/v1/enterprise-presets/preset-connector'
        metadata = await self.client.get(f'{endpoint}/artifact')
        link = httpx.URL(endpoint).join(metadata.json()['data']['download_url'])
        response = await self.client.get(link)
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            self.assertTrue(any(name.endswith('/manifest.json') for name in names))
            self.assertTrue(any(name.endswith('/token-schema.json') for name in names))
            self.assertNotIn(b'private', b''.join(archive.read(name) for name in names))
        self.catalog.set_visibility(self.connector['key'], False)
        self.assertEqual((await self.client.get(link)).status_code, 404)
        market.app.dependency_overrides.clear()
        self.assertEqual((await self.client.get(link)).status_code, 401)

    async def test_shared_preset_uses_existing_skill_and_preserves_pagination(self):
        self.save(self.connector, self.skill)
        result = await self.gallery()
        self.assertEqual(result['linked'], ['example-asset-0'])
        self.assertEqual(result['titles']['example-asset-0'], 'Sample skill')
        linked = await market.catalog(name='Sample skill', actor='example')
        self.assertEqual([item['display_name'] for item in linked['items']], ['Sample skill'])
        self.assertEqual([item['display_name'] for item in result['items']], ['Sample connector'])
        pages = [await market.catalog(page=page, page_size=2, actor='example') for page in (1, 2, 3)]
        self.assertEqual(pages[0]['total'], 5)
        self.assertEqual(pages[0]['counts']['agent-mcp'], 1)
        self.assertEqual(len({item['version_id'] for page in pages for item in page['items']}), 5)
        self.assertEqual((await market.catalog(review='pending', actor='example'))['total'], 1)
        self.assertEqual((await market.catalog(kind='skill', actor='example'))['total'], 1)

    async def test_downstream_restarts_and_retries_do_not_relist_hidden_entries(self):
        self.save(self.connector)
        path = f"presets/{self.connector['key']}"
        response = await self.client.delete(path, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.save(dict(self.connector, title='Edited connector'))
        with patch.object(preset_catalog, 'presets', preset_catalog.PresetCatalog(self.source, self.store)):
            self.assertEqual((await self.gallery())['items'], [])
        self.user['is_platform_admin'] = False
        restore = f'{path}/restore'
        self.assertEqual((await self.client.post(restore, headers=self.headers)).status_code, 403)
        self.user['is_platform_admin'] = True
        self.assertEqual((await self.client.post(restore, headers=self.headers)).status_code, 200)
        entry, = (await self.gallery())['items']
        self.assertEqual((entry['display_name'], entry['version']), ('Edited connector', '2'))
        self.save()
        self.assertEqual((await self.gallery())['items'], [])

    async def test_runtime_only_offers_active_listed_templates(self):
        endpoint = 'https://gallery.example.org/api/v1/runtime-presets'
        runtime = {'x-enterprise-catalog': 'runtime'}
        template = dict(self.connector, template_id='sample', enabled=True)
        self.save(template)
        self.assertEqual((await self.client.get(endpoint)).status_code, 404)
        self.assertNotIn('template_id', (await self.gallery())['items'][0])
        result = await self.client.get(endpoint, headers=runtime)
        self.assertEqual([item['template_id'] for item in result.json()['items']], ['sample'])
        self.catalog.set_visibility(template['key'], False)
        self.assertEqual((await self.client.get(endpoint, headers=runtime)).json()['items'], [])
        self.catalog.set_visibility(template['key'], True)
        self.save(dict(template, enabled=False))
        self.assertEqual((await self.client.get(endpoint, headers=runtime)).json()['items'], [])
        self.assertEqual((await self.gallery())['items'], [])

    async def test_column_filters_combine_across_catalog_sources(self):
        self.save(self.connector, self.skill)
        filtered = await market.catalog(name='sample', version='1', publisher='官方', status='publish_success',
                                        moderation='APPROVED', action='offline', page_size=1, actor='example')
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(filtered['items'][0]['display_name'], 'Sample connector')
        self.assertEqual((await market.catalog(name='%', actor='example'))['total'], 0)
        base = await market.catalog(kind='agent-plugin', name='ASSET', publisher='example', version='0.9',
                                    moderation='APPROVED', page_size=1, actor='example')
        self.assertEqual([item['version'] for item in base['items']], ['0.9.0'])
        self.assertEqual(base['total'], 1)
        from plugins_market.models.market_assets import MarketAssetVersionDB
        from plugins_market.core.database import SessionLocal

        with SessionLocal() as session:
            session.get(MarketAssetVersionDB, 'example-asset-2-v1').publish_result = 'publish_success'
            session.commit()
        published = await market.catalog(status='publish_success', actor='example')
        identifiers = {item['asset_id'] for item in published['items']}
        self.assertIn('preset-connector', identifiers)
        self.assertIn('example-asset-2', identifiers)
        self.catalog.set_visibility('preset-connector', False)
        self.assertEqual((await market.catalog(action='restore', status='offline', actor='example'))['total'], 1)
        self.assertEqual((await market.catalog(name='sample', status='publish_success', actor='example'))['total'], 0)

    async def test_unavailable_source_preserves_last_snapshot(self):
        self.save(self.connector, dict(self.skill, asset_id='new-skill'))
        previous = await self.gallery()
        self.assertEqual(len(previous['items']), 2)
        self.source.unlink()
        self.assertEqual(previous, await self.gallery())
        self.assertTrue((await market.catalog(actor='example'))['preset_sync_delayed'])
        market.app.dependency_overrides.clear()
        response = await self.client.get('https://gallery.example.org/api/v1/enterprise-presets')
        self.assertEqual(response.status_code, 401)
