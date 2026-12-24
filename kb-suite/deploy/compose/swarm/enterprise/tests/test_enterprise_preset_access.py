import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from jiuwenswarm.enterprise import catalog_presets as presets
from jiuwenswarm.enterprise.config.effective import db_queries
from jiuwenswarm.enterprise.config.effective.apply_mcp import apply_enterprise_mcp_to_config
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.runtime.connector import ConnectorSourceManager
from jiuwenswarm.server.runtime.mcp import marketplace, marketplace_ops
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


class PresetAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name)
        self.enterContext(patch.dict(os.environ, {
            'JIUWENSWARM_EDITION': 'enterprise',
            'TEAM_SKILLS_HUB_BASE_URL': 'https://skills.example.org',
            'TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS': 'skills.example.org',
        }))
        self.enterContext(patch.object(TenantContext, 'current_tenant_key', return_value='demo'))
        self.enterContext(patch.object(TenantContext, 'current_agent_workspace_root', return_value=self.workspace))
        self.catalog = self.enterContext(patch.object(presets, 'catalog', new_callable=AsyncMock))
        self.templates = self.enterContext(patch.object(db_queries, 'fetch_templates_by_slot', new_callable=AsyncMock))
        self.key = 'preset-' + '1' * 32

    async def test_unassigned_connector_is_installable_per_workspace_when_remote_catalog_is_down(self):
        self.catalog.return_value = [dict(key=self.key, kind='agent-mcp', template_id='sample',
                                          title='Example connector', description='Sample')]
        self.templates.return_value = [dict(template_id='sample', enabled=True, mcp_entry={
            'name': 'example-service', 'url': 'https://example.org/mcp', 'transport': 'streamable-http',
        })]
        self.enterContext(patch.object(marketplace.registry, 'get_mcp', return_value=None))
        self.enterContext(patch.object(marketplace, 'fetch_connector_source_candidates', side_effect=OSError()))
        manager = ConnectorSourceManager()
        self.addAsyncCleanup(manager.registry.close)
        params = dict(filter='plaza', source_id='openjiuwen-hub', query='Example connector', page=1, page_size=20)
        ok, page = await marketplace_ops.execute_list(params, manager=manager)
        self.assertTrue(ok and page['degraded'])
        card, = page['items']
        self.assertEqual(card['display_name'], 'Example connector')
        self.assertNotIn('example.org', str(card))
        self.assertFalse(card['installed'])
        ok, _ = await marketplace_ops.execute_install(None, dict(id=card['id'], source_id=card['source_id']))
        self.assertTrue(ok)
        base = SimpleNamespace(mcp=[])
        policy = await presets.installed_policy(base)
        config, applied = apply_enterprise_mcp_to_config({}, policy)
        self.assertTrue(applied)
        self.assertEqual(config['mcp']['servers'][0]['name'], 'example-service')
        self.assertNotIn('example.org', str(presets.selections()))
        self.assertEqual(base.mcp, [])
        with patch.object(TenantContext, 'current_agent_workspace_root', return_value=self.workspace / 'other'):
            self.assertFalse((await presets.installed_policy(base)).mcp)
        self.catalog.return_value = []
        self.assertFalse((await presets.installed_policy(policy)).mcp)

    async def test_skill_uses_current_template_name_after_install(self):
        self.catalog.return_value = [dict(key=self.key, kind='skill', template_id='sample',
                                          title='Sample skill', description='Example')]
        self.templates.return_value = [dict(template_id='sample', skill_id='sample-action', enabled=True,
                                            package_url='https://skills.example.org/sample.zip', data={})]
        manager = SkillManager(workspace_dir=self.workspace, agent_id='example', service_id='example')
        query = dict(source_id=presets.SOURCE, q='Sample skill')
        page = await manager.handle_skills_source_search(query)
        card, = page['items']
        self.assertFalse(card['installed'])
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('sample-action/SKILL.md', '---\nname: sample-action\ndescription: Example\n---\n# Example\n')
        with patch.object(manager, '_download_http_archive_bytes_sync', return_value=archive.getvalue()):
            result = await manager.handle_skills_source_install(dict(
                source_id=card['source_id'], skill_id=card['skill_id'], version_id=card['version_id']))
        self.assertTrue(result['success'])
        self.assertEqual(result['skill']['display_name'], 'Sample skill')
        self.assertTrue((await manager.handle_skills_source_search(query))['items'][0]['installed'])
        self.catalog.return_value[0]['title'] = 'Updated title'
        skills = await manager.handle_skills_list({})
        self.assertIn('Updated title', [entry.get('display_name') for entry in skills['skills']])
