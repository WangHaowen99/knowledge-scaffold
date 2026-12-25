"""provision_swarm.py: the image's system plugin package replaces the copy an earlier image installed."""

import asyncio
import importlib.util
import json
import logging
import sys
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "provision_swarm.py"


def load():
    spec = importlib.util.spec_from_file_location("provision_swarm", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSwarm:
    def __init__(self, module, *, installed_differs: bool) -> None:
        self.module = module
        self.installed_differs = installed_differs
        self.calls: list[tuple[str, dict]] = []

    async def call(self, method: str, params: dict | None = None, timeout_s: float = 120) -> dict:
        self.calls.append((method, params or {}))
        if method == "extensions.v2.install" and self.installed_differs:
            self.installed_differs = False
            raise self.module.RpcFailed("extensions.v2.install: EXTENSION_PACKAGE_EXISTS standalone "
                                        "kb-onto-settings@0.1.0 is already installed with different content")
        return {"reports": [{"package_id": "kb-onto-settings", "status": "success"}]}


def package(tmp_path: Path) -> Path:
    archive = tmp_path / "kb-onto-settings-0.1.0.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("manifest.json", json.dumps({"package": {"id": "kb-onto-settings", "version": "0.1.0"}}))
    return archive


@pytest.mark.parametrize("installed_differs", [True, False])
def test_the_images_package_is_the_one_installed(tmp_path, installed_differs):
    module = load()
    archive = package(tmp_path)
    module.EXTENSION_PKGS = tmp_path
    swarm = FakeSwarm(module, installed_differs=installed_differs)
    asyncio.run(module.install_system_packages(swarm))
    expected = [("extensions.v2.install", {"paths": [str(archive)]})]
    if installed_differs:
        expected = [expected[0], ("extensions.v2.uninstall", {"package_id": "kb-onto-settings"}), expected[0]]
    assert swarm.calls == expected


def test_other_install_errors_still_fail(tmp_path):
    module = load()
    package(tmp_path)
    module.EXTENSION_PKGS = tmp_path

    class Broken(FakeSwarm):
        async def call(self, method, params=None, timeout_s=120):
            raise self.module.RpcFailed("extensions.v2.install: INVALID_PACKAGE bad manifest")

    with pytest.raises(module.RpcFailed):
        asyncio.run(module.install_system_packages(Broken(module, installed_differs=False)))


def test_no_optional_experts_does_not_import_runtime(tmp_path, monkeypatch):
    module = load()
    module.EXPERTS = tmp_path / "not-installed"
    monkeypatch.setattr(module, "_workspace_dir", lambda: pytest.fail("no expert needs switches"))
    asyncio.run(module.install_experts(FakeSwarm(module, installed_differs=False)))


@pytest.mark.parametrize("release", ["paths", "utils"])
def test_experts_respect_disabled_switch_on_both_workspace_apis(tmp_path, monkeypatch, release):
    module = load()
    for name in ("jiuwenswarm", "jiuwenswarm.common"):
        package = ModuleType(name)
        package.__path__ = []
        monkeypatch.setitem(sys.modules, name, package)
    monkeypatch.delitem(sys.modules, "jiuwenswarm.common.paths", raising=False)

    def get_user_workspace_dir():
        return tmp_path

    name = "jiuwenswarm.common." + release
    api = ModuleType(name)
    api.get_user_workspace_dir = get_user_workspace_dir
    monkeypatch.setitem(sys.modules, name, api)
    module.EXPERTS = tmp_path / "experts"
    switches = tmp_path / "kb-suite/agent-settings/deployment.json"
    switches.parent.mkdir(parents=True)
    switches.write_text('{"disabled": false}')
    for key in ("enabled", "disabled"):
        folder = module.EXPERTS / key
        folder.mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps({"name": key}))
    swarm = FakeSwarm(module, installed_differs=False)
    asyncio.run(module.install_experts(swarm))
    assert [p["id"] for m, p in swarm.calls if m == "agent_templates.install"] == ["enabled"]


@pytest.mark.parametrize("base, expected_status", [
    ("https://example.org", "https://example.org/api/v1/auth/status"),
    ("https://example.org/workspace/", "https://example.org/workspace/api/v1/auth/status"),
])
def test_ready_probe_retries_auth_expert_and_connector(monkeypatch, caplog, base, expected_status):
    monkeypatch.setenv("SWARM_LOCAL_URL", base)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--wait-ready"])
    caplog.set_level(logging.WARNING, logger="httpx")
    caplog.set_level(logging.INFO, logger="provision")
    module = load()
    attempts = []
    sleeps = []

    class Web:
        def __init__(self):
            self.message: dict = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url):
            assert url == expected_status
            attempts.append(url)
            status = 502 if len(attempts) == 1 else 200
            return module.httpx.Response(status, json={}, request=module.httpx.Request("GET", url))

        async def send(self, request):
            self.message = json.loads(request)
            expected = {
                "agent_templates.show": {"id": module.EXPERT_ID},
                "mcp.list": {"filter": "local"},
                "mcp.show": {"name": module.MCP_NAME},
            }
            method = self.message.get("method")
            assert method in expected
            assert self.message.get("params") == expected.get(method)
            assert self.message.get("id")

        async def recv(self):
            connector = {"name": module.MCP_NAME, "connection_state": "connected"}
            payload = {}
            method = self.message.get("method")
            if method == "mcp.list":
                payload = {"items": [connector] if len(attempts) >= 4 else []}
            elif method == "mcp.show":
                tools = [{"name": "search_knowledge"}] if len(attempts) >= 5 else []
                payload = {"item": {**connector, "tools": tools}}
            return json.dumps({
                "type": "res", "id": self.message.get("id"), "ok": len(attempts) >= 3, "payload": payload,
            })

    async def delay(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(module.asyncio, "sleep", delay)
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: Web())
    monkeypatch.setattr(module.websockets, "connect", lambda *args, **kwargs: Web())
    assert asyncio.run(module.main()) == 0
    ready = "WorkSwarm auth, knowledge expert and MCP search are ready."
    assert ("provision", logging.INFO, ready) in caplog.record_tuples
    assert len(attempts) == 5 and sleeps == [1, 1, 1, 1]
    assert asyncio.run(module.wait_for_web_expert(0)) == 1
    assert ("provision", logging.ERROR,
            "WorkSwarm auth, knowledge expert or MCP search unavailable. Check swarm logs.") in caplog.record_tuples


def test_knowledge_expert_requires_new_evidence_on_follow_up():
    rules = load().EXPERT_PERSONA
    assert "只引用本轮检索返回的证据" in rules and "不能沿用之前回答的链接" in rules


@pytest.mark.parametrize("item", [
    {"name": "another-service", "connection_state": "connected"},
    {"name": "kb-service", "connection_state": "disconnected"},
    {"name": "kb-service", "connection_state": "connecting"},
    None,
])
def test_unavailable_connector_does_not_query_marketplace(item):
    module = load()

    class Catalog:
        async def call(self, method, params, timeout_s):
            assert method == "mcp.list" and params == {"filter": "local"}
            return {"items": [item]}

    with pytest.raises(module.RpcFailed, match="connector unavailable"):
        asyncio.run(module._check_knowledge_tools(Catalog()))
