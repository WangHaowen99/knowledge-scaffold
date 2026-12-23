"""External engines get the same session context as the native engine (synthetic data only)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from jiuwenswarm.server.runtime import extension_package_manager as equipment
from jiuwenswarm.server.runtime.agent_adapter import external_harness_helpers as helpers
from jiuwenswarm.trust import enterprise, skills_mcp

SESSION = "web_synthetic_session"
SECRET = "synthetic-placeholder-key"


def _skill(root: Path, name: str, description: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n# {name}\n", encoding="utf-8")


def _package(root: Path, name: str, manifest: dict) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


class ExternalEngineContext(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.tenant = base / "tenant"
        self.skills_dir = self.tenant / "agent" / "workspace" / "skills"
        _skill(self.skills_dir, "weekly-report", "Synthetic weekly report skill")
        self.project = self.tenant / "projects" / "demo"
        _skill(self.project / ".agents" / "skills", "project-check", "Synthetic project skill")
        self.outside = base / "outside"
        _skill(self.outside / ".agents" / "skills", "foreign-skill", "Must stay hidden")
        self.plugin = _package(base / "plugins", "demo-plugin", {
            "name": "demo-plugin", "version": "1.2.0",
            "display_name": {"zh": "演示插件", "en": "Demo plugin"},
            "description": "Synthetic plugin", "mcps": [{"connector": "plugin-connector"}],
        })
        _skill(self.plugin / "skills", "plugin-skill", "Synthetic plugin skill")
        self.expert = _package(base / "experts", "deepanalyze", {
            "name": "deepanalyze", "version": "0.1.0",
            "display_name": {"zh": "DeepAnalyze", "en": "DeepAnalyze"},
            "display_description": {"zh": "长程分析", "en": "Long-horizon analysis"},
        })
        self.mcp_skills = base / "mcp-skills" / "kb-search"
        _skill(self.mcp_skills, "connector-skill", "Synthetic connector skill")
        self.meta = {
            "project_dir": str(self.project),
            "session_runtime_binding": {
                "kind": "external_harness", "agent_template_name": "deepanalyze", "provider_name": "deepanalyze",
            },
            "model_selection": {"type": "model", "id": "mdl_second"},
        }
        self.equipment = {"agent_template_name": "deepanalyze", "plugin_names": ["demo-plugin"], "mcp": ["kb-search"]}
        settings = {
            "mcp": {"servers": [
                {"name": "kb-search", "description": "Synthetic knowledge search",
                 "url": "https://mcp.example.org/kb", "headers": {"Authorization": SECRET}},
                {"name": "plugin-connector", "url": "https://mcp.example.org/plugin"},
            ]},
            "models": {"defaults": [
                {"model_id": "mdl_first", "alias": "Synthetic Fast",
                 "model_client_config": {"model_name": "synthetic-fast", "api_key": SECRET,
                                         "api_base": "https://llm.example.org/v1"}},
                {"model_id": "mdl_second", "alias": "Synthetic Pro",
                 "model_client_config": {"model_name": "synthetic-pro", "api_key": SECRET}},
            ]},
        }
        connectors = {entry["name"]: entry for entry in settings["mcp"]["servers"]}
        context = enterprise._MCP_ENTRIES.set(connectors)
        self.addCleanup(enterprise._MCP_ENTRIES.reset, context)
        self.token = enterprise._SETTINGS.set(settings)
        packages = {"demo-plugin": self.plugin}

        def plugin_dir(name):
            # 与真实实现一致：未安装的插件抛 ValueError。
            found = packages.get(name)
            if found is None:
                raise ValueError(f"plugin package not found: {name}")
            return found

        patches = [
            patch("jiuwenswarm.enterprise.is_enterprise", return_value=True),
            patch.object(skills_mcp, "_enterprise_tenant_root", return_value=(True, self.tenant)),
            patch.object(skills_mcp, "_disabled_skill_names", return_value=set()),
            patch.object(skills_mcp, "_session_metadata", return_value=self.meta),
            patch.object(skills_mcp, "_session_equipment", side_effect=lambda _sid: dict(self.equipment)),
            patch.object(skills_mcp, "_preferred_language", return_value="zh"),
            patch("jiuwenswarm.common.utils.get_agent_skills_dir", return_value=self.skills_dir),
            patch.object(equipment, "resolve_plugin_dir", side_effect=plugin_dir),
            patch.object(equipment, "resolve_agent_template_dir", return_value=self.expert),
            patch("jiuwenswarm.server.runtime.mcp.state_store.connected_mcp_skill_dirs",
                  return_value=[{"name": "kb-search", "dir": str(self.mcp_skills)},
                                {"name": "unselected", "dir": str(self.outside)}]),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        enterprise._SETTINGS.reset(self.token)
        self.temp.cleanup()

    def call(self, name, arguments=None):
        reply = skills_mcp.dispatch_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}},
            session_id=SESSION,
        )
        return reply["result"]["content"][0]["text"]

    def test_enterprise_scans_the_same_skill_roots_as_native(self):
        skills = skills_mcp.collect_session_skills(SESSION)
        self.assertEqual(
            {name: entry.source for name, entry in skills.items()},
            {"weekly-report": "host", "project-check": "project",
             "plugin-skill": "plugin:demo-plugin", "connector-skill": "mcp:kb-search"},
        )

    def test_project_outside_tenant_and_unbound_tenant_are_hidden(self):
        self.meta["project_dir"] = str(self.outside)
        self.assertNotIn("foreign-skill", skills_mcp.collect_session_skills(SESSION))
        with patch.object(skills_mcp, "_enterprise_tenant_root", return_value=(True, None)):
            self.assertEqual(skills_mcp.collect_session_skills(SESSION), {})

    def test_session_context_matches_native_equipment_without_secrets(self):
        text = self.call(skills_mcp.CONTEXT_TOOL_NAME)
        context = json.loads(text)
        self.assertEqual(context["expert"]["name"], "DeepAnalyze")
        self.assertEqual(context["expert"]["engine"], "deepanalyze")
        self.assertEqual(context["plugins"][0]["name"], "演示插件")
        self.assertEqual(context["plugins"][0]["skills"], ["plugin-skill"])
        self.assertEqual([c["name"] for c in context["connectors"]], ["kb-search", "plugin-connector"])
        self.assertTrue(all(c["available"] for c in context["connectors"]))
        self.assertEqual([m["alias"] for m in context["models"] if m["current"]], ["Synthetic Pro"])
        self.assertEqual(context["skills"]["count"], 4)
        for hidden in (SECRET, "example.org", "api_base", "headers"):
            self.assertNotIn(hidden, text)
        self.assertLessEqual(len(text), skills_mcp.MAX_CONTEXT_CHARS)

    def test_session_context_is_capped(self):
        self.equipment["mcp"] = [f"connector-{index}" for index in range(80)]
        text = self.call(skills_mcp.CONTEXT_TOOL_NAME)
        context = json.loads(text)
        self.assertTrue(context["truncated"])
        self.assertLessEqual(len(context["connectors"]), skills_mcp.MAX_CONTEXT_CONNECTORS)
        self.assertLessEqual(len(text), skills_mcp.MAX_CONTEXT_CHARS)

    def test_skill_list_is_paged(self):
        first = json.loads(self.call("list_host_skills", {"limit": 3}))
        self.assertEqual((first["count"], len(first["skills"]), first["next_offset"]), (4, 3, 3))
        rest = json.loads(self.call("list_host_skills", {"offset": first["next_offset"], "limit": 3}))
        self.assertEqual((len(rest["skills"]), rest["next_offset"]), (1, None))

    def test_start_note_lists_expert_plugins_connectors_and_model(self):
        with patch("jiuwenswarm.server.runtime.session.session_metadata.get_session_equipment",
                   return_value=dict(self.equipment)):
            note = helpers._skills_system_hint(SESSION, {}, current_model="synthetic-pro")
        self.assertIn("当前专家：DeepAnalyze（deepanalyze）：长程分析（执行引擎：deepanalyze）", note)
        self.assertIn("已启用插件：演示插件（demo-plugin）", note)
        self.assertIn("已启用连接器：kb-search、plugin-connector", note)
        self.assertIn("当前模型：Synthetic Pro", note)
        self.assertIn(skills_mcp.CONTEXT_TOOL_NAME, note)
        self.assertIn("weekly-report", note)
        self.assertNotIn(SECRET, note)

    def test_host_mcp_is_mounted_without_skills(self):
        entry = {"name": "swarm_skills", "url": "https://host.example.net/trust/v1/skills/mcp", "headers": {}}
        with patch("jiuwenswarm.enterprise.is_enterprise", return_value=False), patch(
            "jiuwenswarm.server.runtime.session.session_metadata.get_session_equipment", return_value={}
        ), patch("jiuwenswarm.trust.runtime.session_skills_mcp_entry", return_value=entry):
            servers = helpers._build_external_mcp_servers(session_id=SESSION, provider_name="deepanalyze", params={})
        self.assertEqual([server.name for server in servers], ["swarm_skills"])


class EnterpriseContextRoute(unittest.TestCase):
    def test_context_call_loads_agent_template_first(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from jiuwenswarm.trust import enterprise_routes

        routing = {"group_id": "group-a", "bot_id": "bot-a", "user_id": "user-a"}
        app = FastAPI()
        app.include_router(enterprise_routes.router)
        settings = AsyncMock(return_value={})
        replies = []

        def dispatch(payload, *, session_id):
            replies.append((payload["params"]["name"], settings.await_count, session_id))
            return {"jsonrpc": "2.0", "id": payload["id"], "result": {}}

        with patch.object(enterprise_routes, "_ticket", return_value={"sid": SESSION, "routing": routing}), patch.object(
            enterprise_routes, "_settings", settings
        ), patch.object(skills_mcp, "dispatch_jsonrpc", dispatch):
            client = TestClient(app)
            for name in ("list_host_skills", skills_mcp.CONTEXT_TOOL_NAME):
                response = client.post(
                    f"/trust/v1/skills/mcp?session_id={SESSION}",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name}},
                )
                self.assertEqual(response.status_code, 200)
        self.assertEqual(replies, [("list_host_skills", 0, SESSION), (skills_mcp.CONTEXT_TOOL_NAME, 1, SESSION)])


if __name__ == "__main__":
    unittest.main()
