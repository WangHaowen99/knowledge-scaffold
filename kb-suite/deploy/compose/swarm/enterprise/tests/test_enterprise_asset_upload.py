import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from e2a.gateway_normalize import e2a_from_agent_fields
from agent_gateway.channel_manager.web import enterprise_files
from agent_gateway.southbound.data.rest_map import assemble_rest_request
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.runtime.assets import service
from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import WorkspaceFileAdapter


class AssetUploadTests(unittest.IsolatedAsyncioTestCase):
    async def deliver(self, **kwargs):
        envelope = e2a_from_agent_fields(
            request_id='upload', channel_id='example', session_id=kwargs['session_id'],
            req_method=kwargs['req_method'], params=kwargs['params'], is_stream=False,
            timestamp=1, user_id=kwargs['user_id'], metadata=kwargs['metadata'],
        )
        outbound = assemble_rest_request(envelope, base_url='http://localhost')
        self.assertTrue(outbound.url.endswith('/files/chunks'))
        request = SimpleNamespace(request_id='upload', channel_id='example', metadata=kwargs['metadata'],
                                  params=kwargs['params'], req_method=ReqMethod.FILE_UPLOAD_CHUNK)
        response = await WorkspaceFileAdapter().handle(request)
        return response.ok, response.payload

    async def test_market_archive_in_root(self):
        await self.upload_expert('')

    async def test_expert_zip_stays_in_request_workspace_and_can_be_imported(self):
        await self.upload_expert('sample-expert/')

    async def test_market_wrapper_upload(self):
        await self.upload_expert('sample-expert-1.0.0/sample-expert/', wrapped=True)

    async def upload_expert(self, prefix, wrapped=False):
        self.enterContext(patch.dict(os.environ, {'JIUWENSWARM_EDITION': 'enterprise'}))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.enterContext(patch.object(TenantContext, 'current_agent_workspace_root', return_value=root))
        identity = dict(group_id='example', bot_id='demo', user_id='sample')
        self.enterContext(patch.object(enterprise_files, 'file_routing_identity', return_value=identity))
        transfer = self.enterContext(patch('agent_gateway.routing.e2a_proxy.fetch_agent_unary', side_effect=self.deliver))
        app = FastAPI()
        enterprise_files.register_enterprise_file_routes(app, SimpleNamespace(agent_client=None, channel_id='example'))

        def require_test_user():
            return None

        app.dependency_overrides[enterprise_files.require_user_plane] = require_test_user
        payload = io.BytesIO()
        manifest = dict(package_type='agent_template', name='sample-expert', id='sample-expert',
                        persona={'dir': './persona'}, version='1.0.0', description='Sample expert')
        with zipfile.ZipFile(payload, 'w') as archive:
            if wrapped:
                archive.writestr('sample-expert-1.0.0/plugin.yaml',
                                 'name: sample-expert\nversion: 1.0.0\nruntime:\n  type: agent-template\n')
            archive.writestr(prefix + 'manifest.json', json.dumps(manifest))
            archive.writestr(prefix + 'README.md', '# Example')
            archive.writestr(prefix + 'persona/AGENT.md', '# Example')
            archive.writestr(prefix + 'persona/sample.txt', b'A' * 2100000)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url='https://example.org') as client:
            path = '/file-api/assets/upload-temp'
            bad = await client.post(path, files={'file': ('demo.txt', b'x')})
            self.assertEqual(bad.status_code, 400)
            result = await client.post(path, files={'file': ('demo.zip', payload.getvalue())})
        self.assertEqual(result.status_code, 200)
        self.assertGreater(transfer.await_count, 1)
        target = Path(result.json()['path'])
        self.assertEqual(target.read_bytes(), payload.getvalue())
        params = dict(path=str(target), kind='agent_template')
        with patch.object(TenantContext, 'current_agent_workspace_root', return_value=root / 'other'):
            with self.assertRaises(service.AssetError):
                service.import_asset(params)
        with patch('jiuwenswarm.server.runtime.extension_package_manager.import_agent_template',
                   return_value={'id': 'sample-expert'}) as install:
            self.assertEqual(service.import_asset(params)['kind'], 'agent_template')
            install.assert_called_once()
