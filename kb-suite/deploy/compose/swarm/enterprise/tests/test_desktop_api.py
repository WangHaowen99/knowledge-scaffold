"""Exercise desktop endpoints with synthetic accounts in the execution image."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from jiuwenswarm.channels.web import desktop_api, enterprise_kb_suite
from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.server.runtime.skill import skill_manager


class DesktopRoutes(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        self.auth = app.state.identity = AsyncMock()
        app.state.upstream = object()
        self.authorize = AsyncMock(side_effect=HTTPException(403, "Not admitted"))
        desktop_api.register(app, "https://identity.example.net", self.authorize,
                             lambda target: "https://gateway.example.net", websocket_enabled=True)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_exchange_selects_user_surface_and_keeps_native_refresh(self):
        response = {"user_id": "employee_0001", "access_token": "synthetic", "refresh_token": "synthetic"}
        self.auth.request.return_value = httpx.Response(200, json=response)
        reply = self.client.post("/desktop/v1/auth/redeem", json={"key": "synthetic", "surface": "manager"})
        self.assertEqual(reply.json(), response)
        self.assertEqual(reply.headers["cache-control"], "no-store")
        self.auth.request.assert_awaited_once_with(
            "POST", "https://identity.example.net/v1/auth/desktop-key",
            headers={"X-Jiuwen-Web-Surface": "user"}, json={"key": "synthetic"})

    def test_invalid_keys_are_rejected_without_contacting_identity(self):
        for body in ({}, [], {"key": ""}, {"key": "x" * 8193}):
            self.assertEqual(self.client.post("/desktop/v1/auth/redeem", json=body).status_code, 400)
        oversized = b'{"key":"' + b"a" * (16 * 1024 + 1) + b'"}'
        self.assertEqual(
            self.client.post("/desktop/v1/auth/redeem", content=oversized,
                             headers={"content-type": "application/json"}).status_code,
            413,
        )
        self.auth.request.assert_not_awaited()

    def test_malformed_json_to_skills_returns_400(self):
        scope = {"user_id": "employee_0001", "group_id": "workspace_demo", "bot_id": "demo"}
        self.authorize.side_effect = None
        self.authorize.return_value = scope, {}, object()
        reply = self.client.post("/desktop/v1/skills", content=b"{invalid",
                                 headers={"content-type": "application/json"})
        self.assertEqual(reply.status_code, 400)

    def test_denial_and_unavailable_identity_do_not_disclose_upstream_details(self):
        self.auth.request.return_value = httpx.Response(401, text="private diagnostic")
        reply = self.client.post("/desktop/v1/auth/redeem", json={"key": "synthetic"})
        self.assertEqual(reply.status_code, 401)
        self.assertNotIn("private diagnostic", reply.text)
        self.auth.request.side_effect = httpx.ConnectError("offline")
        self.assertEqual(self.client.get("/desktop/v1/auth/public-key").status_code, 503)

    def test_model_and_tool_endpoints_require_agent_access(self):
        for path in ("chat/completions", "skills", "connectors/demo", "knowledge-context"):
            self.assertEqual(self.client.post(f"/desktop/v1/{path}", json={}).status_code, 403)
        self.assertEqual(self.client.post("/desktop/v1/da/chat/completions", json={}).status_code, 401)

    def test_local_selection_is_isolated_from_cloud_and_other_workspaces(self):
        path = "/desktop/v1/knowledge-context"
        routing = {"group_id": "workspace_demo", "bot_id": "assistant_a", "user_id": "operator_a"}
        context = {"cluster_id": "cluster_demo"}
        self.authorize.side_effect = None
        self.authorize.return_value = routing, context, object()
        params = {"session_id": "synthetic_session", "method": "GET"}
        refs = {"kbs": [{"kb_id": "demo-a"}]}
        selections = {}

        async def store(scope, method, target, *, body=None, session):
            self.assertEqual(scope, routing)
            self.assertEqual(target, f"/v1/sessions/{session}/knowledge-context")
            self.assertNotEqual(session, enterprise_kb_suite.session_key(scope, params["session_id"]))
            if method == "PUT":
                selections[session] = body
            if session not in selections:
                return {"status": 404}
            return {"status": 200, "body": selections[session]}

        with patch.object(enterprise_kb_suite, "knowledge", side_effect=store):
            saved = self.client.post(path, json={**params, "method": "PUT", "body": refs})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(self.client.post(path, json=params).json()["body"], refs)
            for source, field in ((context, "cluster_id"), (routing, "group_id"), (routing, "bot_id"),
                                  (routing, "user_id"), (params, "session_id")):
                with self.subTest(field=field), patch.dict(source, {field: "other_demo"}):
                    self.assertEqual(self.client.post(path, json=params).json()["status"], 404)
            cleared = self.client.post(path, json={**params, "method": "PUT", "body": {"kbs": []}})
            self.assertEqual(cleared.status_code, 200)
            self.assertEqual(self.client.post(path, json=params).json()["body"]["kbs"], [])

    def test_local_selection_rejects_invalid_requests_and_preserves_denials(self):
        path = "/desktop/v1/knowledge-context"
        routing = {"group_id": "workspace_demo", "bot_id": "assistant_a", "user_id": "operator_a"}
        self.authorize.side_effect = None
        self.authorize.return_value = routing, {"cluster_id": "cluster_demo"}, object()
        params = {"session_id": "synthetic_session", "method": "PUT", "body": {"kbs": []}}
        with patch.object(enterprise_kb_suite, "knowledge", return_value={"status": 403}) as call:
            for change in ({"session_id": "../other"}, {"method": "DELETE"}, {"method": "GET"},
                           {"user_id": "other_demo"}, {"body": {"path": "/v1/kbs"}}):
                self.assertEqual(self.client.post(path, json={**params, **change}).status_code, 400)
            call.assert_not_awaited()
            self.assertEqual(self.client.post(path, json=params).json()["status"], 403)
            self.assertEqual(call.await_count, 1)

    def test_only_granted_scope_reaches_the_model(self):
        scope = {"user_id": "employee_0001", "group_id": "workspace_demo", "bot_id": "demo"}
        self.authorize.side_effect = None
        self.authorize.return_value = scope, {}, object()
        with patch.object(desktop_api.desktop_model, "complete", AsyncMock(return_value={"ok": True})) as model:
            result = self.client.post("/desktop/v1/chat/completions", json={"user_id": "operator_a"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(model.await_args.args[1], scope)

    def test_websocket_keeps_gateway_prefix_and_encodes_routing(self):
        routing = {"group_id": "workspace_demo", "bot_id": "agent+1", "user_id": "employee_0001"}
        for scheme, expected in (("http", "ws"), ("https", "wss")):
            with self.subTest(scheme=scheme):
                upstream = f"{scheme}://gateway.example.net:8080/service/"
                target = urlsplit(desktop_api.desktop_mcp.websocket_url(upstream, routing, "events"))
                self.assertEqual(target.scheme, expected)
                self.assertEqual(target.netloc, "gateway.example.net:8080")
                self.assertEqual(target.path, "/service/ws/events")
                self.assertEqual(parse_qs(target.query), {key: [value] for key, value in routing.items()})


class DesktopExtensionSkill(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(packages, "get_agent_workspace_dir", return_value=Path(root)))
        self.enterContext(patch.object(skill_manager, "is_enterprise", return_value=True))
        extension = packages.get_local_root("plugin_packages") / "extension_demo"
        skill = extension / "skills" / "guide"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("Synthetic extension guide", encoding="utf-8")
        manifest = {"package_type": "plugin", "name": extension.name, "skills": ["skills/guide"]}
        (extension / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.registry = packages.marketplace_path("plugin_packages")
        self.registry.write_text(json.dumps({"plugins": [{"id": extension.name, "installed": True}]}),
                                 encoding="utf-8")
        self.manager = object.__new__(skill_manager.SkillManager)
        self.manager._skills_dir = Path(root) / "skills"
        ordinary = self.manager._skills_dir / "guide"
        ordinary.mkdir(parents=True)
        (ordinary / "SKILL.md").write_text("Synthetic workspace guide", encoding="utf-8")

    async def test_extension_reads_its_own_guide_and_preserves_normal_lookup(self):
        params = {"name": "guide", "path": "SKILL.md"}
        ordinary = await self.manager.handle_skills_files_get(params)
        self.assertEqual(ordinary["content"], "Synthetic workspace guide")
        params["desktop_extension"] = "extension_demo"
        extension = await self.manager.handle_skills_files_get(params)
        self.assertEqual(extension["content"], "Synthetic extension guide")
        self.registry.write_text('{"plugins":[]}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await self.manager.handle_skills_files_get(params)

    async def test_unlisted_or_missing_extension_cannot_fall_back_to_workspace(self):
        for extension, name in (("missing", "guide"), ("extension_demo", "unlisted"), ("", "guide")):
            with self.subTest(extension=extension, name=name), self.assertRaises(ValueError):
                await self.manager.handle_skills_files_get({
                    "desktop_extension": extension, "name": name, "path": "SKILL.md",
                })

    async def test_bridge_forwards_the_selected_extension(self):
        async def read(_ws, method, params):
            self.assertEqual(method, "skills.files.get")
            return await self.manager.handle_skills_files_get(params)

        args = {"name": "guide", "extension": "extension_demo"}
        with patch.object(desktop_api.desktop_mcp, "_rpc", read):
            result = await desktop_api.desktop_mcp._skills(None, "tools/call", {
                "name": "read_skill", "arguments": args,
            })
        self.assertEqual(result["content"][0]["text"], "Synthetic extension guide")


class DesktopModel(unittest.IsolatedAsyncioTestCase):
    async def test_chat_keeps_model_api_prefix(self):
        request = AsyncMock()
        request.json.return_value = {"messages": []}
        config = {"model_client_config": {"api_base": "https://service.example.net/models/v1/", "model_name": "demo"}}

        async def respond(outgoing):
            self.assertEqual(str(outgoing.url), "https://service.example.net/models/v1/chat/completions")
            return httpx.Response(200, json={"content": "ok"})

        model = desktop_api.desktop_model
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with patch.object(model, "resolve_model", AsyncMock(return_value=config)):
                response = await model.complete(request, {}, client=client)
            self.assertEqual(response.status_code, 200)
            self.assertTrue([chunk async for chunk in response.body_iterator])
