import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jiuwenswarm.server.runtime.agent_adapter import management_requests as routes
from jiuwenswarm.server.runtime.skill.source_registry import SourceRegistry


class ProbeManager:
    def __init__(self):
        self._source_registry = SourceRegistry()

    async def apply_skill_source_configs(self, records):
        self._source_registry.names = (records or [{}])[0].get('custom_config', {}).get('skill_sources')
        await asyncio.sleep(0)
        return {'applied': self._source_registry.names is not None}

    def _register_builtin_skill_sources(self):
        self._source_registry.names = []

    async def handle_skills_source_providers(self, params):
        await asyncio.sleep(0)
        return self._source_registry.names


class SourceRequests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.manager = ProbeManager()
        self.request = SimpleNamespace(req_method=routes.ReqMethod.SKILLS_SOURCE_PROVIDERS)
        self.entry = {'source_id': 'example-skills'}
        self.legacy = [{'custom_config': {'skill_sources': [self.entry]}}]

    async def invoke(self, policy):
        request = SimpleNamespace(req_method=self.request.req_method, metadata=policy)
        return await routes._run_source_request(self.manager, request, {})

    async def test_concurrent_assistants_before_chat(self):
        async def effective(request, *, slots):
            return request.metadata

        enabled = SimpleNamespace(source_config=[{'kind': 'skill', 'source_entry': self.entry}])
        disabled = SimpleNamespace(source_config=[{'kind': 'skill', 'enabled': False}], extension_config=self.legacy)
        legacy = SimpleNamespace(extension_config=self.legacy)
        with patch('jiuwenswarm.enterprise.is_enterprise', return_value=True), patch(
            'jiuwenswarm.enterprise.config.effective.loader.load_effective_enterprise_config', effective
        ):
            results = await asyncio.gather(*(self.invoke(policy) for policy in (enabled, None, disabled, legacy)))
        self.assertEqual(results, [[self.entry], [], [], [self.entry]])
        self.assertFalse(hasattr(self.manager._source_registry, 'names'))

    async def test_non_enterprise_keeps_original_manager(self):
        self.manager._source_registry.names = ['default']
        with patch('jiuwenswarm.enterprise.is_enterprise', return_value=False):
            self.assertEqual(await self.invoke(None), ['default'])
