# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

import unittest
from unittest.mock import AsyncMock, patch

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient

from jiuwenswarm.channels.web import enterprise_kb_suite as suite


ROUTING = {"group_id": "example-group", "bot_id": "example-bot", "user_id": "example-user"}


class ComposerSecurity(unittest.TestCase):
    def test_context_requires_one_granted_scope(self):
        row = {**ROUTING, "cluster_id": "example-cluster"}
        self.assertEqual(suite.selected_context([row], ROUTING, "example-cluster"), row)
        for selected, cluster, rows in [({"user_id": "other-user"}, "example-cluster", [row]),
                                         (ROUTING, "other-cluster", [row]), ({}, "", [row, row])]:
            with self.assertRaises(HTTPException):
                suite.selected_context(rows, selected, cluster)

    def test_context_session_is_namespaced_and_refuses_path_segments(self):
        self.assertTrue(suite.session_key(ROUTING, "example-session").endswith(":example-session"))
        other = {**ROUTING, "bot_id": "other-bot"}
        self.assertNotEqual(suite.session_key(ROUTING, "example-session"), suite.session_key(other, "example-session"))
        for sid in ("../other", "a/b", "", None, "a%2fb"):
            with self.assertRaises(HTTPException):
                suite.session_key(ROUTING, sid)

    def client(self, *, denied=False):
        app = FastAPI()
        router = APIRouter(prefix="/api/v1/user-console")
        identity = AsyncMock(return_value=(ROUTING, {}, object()))
        if denied:
            identity.side_effect = HTTPException(403, "not granted")
        gateway = AsyncMock(return_value={"ok": True})
        suite.register(router, identity, gateway)
        app.include_router(router)
        return TestClient(app), gateway

    def test_request_allowlist_and_refusal(self):
        client, _ = self.client()
        with patch.object(suite, "knowledge", AsyncMock(return_value={"status": 200, "body": {"items": []}})) as call:
            path = "/api/v1/user-console/kb-suite/request"
            good = {"service": "kb", "method": "GET", "path": "/v1/kbs"}
            self.assertEqual(client.post(path, json=good).status_code, 200)
            for body in ({**good, "path": "/v1/settings"}, {**good, "method": "DELETE"}, {**good, "service": "hub"}):
                self.assertEqual(client.post(path, json=body).status_code, 403)
            self.assertEqual(call.await_count, 1)
        denied, _ = self.client(denied=True)
        self.assertEqual(denied.post(path, json=good).status_code, 403)

    def test_optional_agents_stay_disabled_without_services(self):
        client, _ = self.client()
        result = client.get("/api/v1/user-console/kb-suite/settings?agents_only=true")
        self.assertEqual(result.status_code, 200)
        agents = {item["id"]: item for item in result.json()["agents"]}
        for name in ("kb-modeling", "kb-consumer"):
            self.assertFalse(agents[name]["enabled"])
            self.assertFalse(agents[name]["available"])
        self.assertFalse(agents["deepanalyze"]["enabled"])

    def test_switcher_uses_user_catalog_and_requires_live_installed_provider(self):
        client, gateway = self.client()
        path = "/api/v1/user-console/kb-suite/settings?agents_only=true"
        package = {"id": "deepanalyze", "runtime": {"provider_name": "deepanalyze"}, "installed": True}
        gateway.return_value = {"ok": True, "data": {"templates": [package]}}
        with (
            patch.dict(suite.os.environ, {"DA_BASE_URL": "http://example.org"}),
            patch.object(suite, "_da_health", AsyncMock(return_value=True)) as health,
            patch.object(suite, "knowledge", AsyncMock()) as knowledge,
        ):
            def enabled():
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                return next(a["enabled"] for a in response.json()["agents"] if a["id"] == "deepanalyze")

            self.assertTrue(enabled())
            self.assertEqual(gateway.await_args.args[-1], "/api/v1/agent-templates?filter=mine")
            package["installed"] = False
            self.assertFalse(enabled())
            package["installed"] = True
            health.return_value = False
            self.assertFalse(enabled())
            health.return_value = True
            package["runtime"]["provider_name"] = "other"
            self.assertFalse(enabled())
            knowledge.assert_not_awaited()
            denied, unused_gateway = self.client(denied=True)
            self.assertEqual(denied.get(path).status_code, 403)
            unused_gateway.assert_not_awaited()

    def test_session_gate_and_namespaced_delegation(self):
        client, gateway = self.client()
        with patch.object(suite, "knowledge", AsyncMock(return_value={"status": 200, "body": {"kbs": []}})) as call:
            params = {"session_id": "example-session", "method": "PUT", "body": {"kbs": []}}
            path = "/api/v1/user-console/kb-suite/knowledge-context"
            self.assertEqual(client.post(path, json=params).status_code, 200)
            qualified = suite.session_key(ROUTING, params["session_id"])
            self.assertEqual(call.await_args.kwargs["session"], qualified)
            self.assertEqual(call.await_args.args[2], f"/v1/sessions/{qualified}/knowledge-context")
            gateway.side_effect = HTTPException(403, "session denied")
            self.assertEqual(client.post(path, json=params).status_code, 403)
            self.assertEqual(call.await_count, 1)


    def test_revisions_verify_session_and_restrict_destination(self):
        client, gateway = self.client()
        path = "/api/v1/user-console/kb-suite/revisions"
        params = {"session_id": "example-session", "body": {"kb": "sample", "action": "list"}}
        with patch.object(suite, "knowledge", AsyncMock(return_value={"status": 200, "body": {}})) as call:
            self.assertEqual(client.post(path, json=params).status_code, 200)
            sid = suite.session_key(ROUTING, params["session_id"])
            call.assert_awaited_once_with(ROUTING, "POST", f"/v1/sessions/{sid}/revisions",
                                          body=params["body"], session=sid, review=False)
            self.assertEqual(client.post(path, json={**params, "path": "/v1/settings"}).status_code, 400)
            gateway.side_effect = HTTPException(403, "session denied")
            self.assertEqual(client.post(path, json=params).status_code, 403)
            self.assertEqual(call.await_count, 1)


if __name__ == "__main__":
    unittest.main()
