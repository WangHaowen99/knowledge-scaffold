"""System plugin kb-onto-settings against a fake onto-hub; runs inside a Swarm image (needs jiuwenswarm).

Run from ``swarm-onto-plugin/system-package``: ``python -m pytest -q tests``.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

pytest.importorskip("jiuwenswarm.extensions_v2.webui.models")

from jiuwenswarm.extensions_v2.event_types.prompt_context import (  # noqa: E402
    PromptContextBlock,
    PromptContextInput,
    PromptContextResult,
)
from jiuwenswarm.extensions_v2.webui.schema import validate_root  # noqa: E402
from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionInput  # noqa: E402

PACKAGE = Path(__file__).resolve().parents[1]

from kb_onto_settings import extension as ext  # noqa: E402
from kb_onto_settings.hub import OntoHub  # noqa: E402
from kb_onto_settings.views import agents_view, context_text, shared_rows, shared_view  # noqa: E402

AGENTS = [
    {"id": "kb-modeling", "name": "建模", "description": "本体包构建", "version": "0.9.0", "enabled": True},
    {"id": "kb-consumer", "name": "消费", "description": "本体包消费", "version": "0.9.0", "enabled": False},
]
CONTEXT = {"agent": None, "kbs": [{"kb_id": "kb_1", "name": "示例知识库",
                                   "folder": {"path": "/运行规程", "name": "运行规程", "documents": 16}}],
           "package": {"id": "pkg_1", "name": "示例本体", "version": "1.3.0", "mode": "locked"},
           "connectors": [{"id": "c1", "name": "运行数据库"}], "locked": True}
SHARED = {"model": {"name": "example-model"}, "knowledge": {"kbs": 4, "packages": [1, 2]},
          "datasources": {"connectors": 2}, "sandbox": {"enabled": True}}


class FakeHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any, dict[str, str]]] = []
        self.put_status = 200
        self.context: dict[str, Any] | None = CONTEXT
        self.key = ""

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body, dict(request.headers)))
        path = request.url.path
        if path == "/v1/agents":
            return httpx.Response(200, json=AGENTS)
        if path.startswith("/v1/agents/"):
            if self.put_status != 200:
                refused = {"error": {"code": "forbidden", "message": "需要 onto-admin"}}
                return httpx.Response(self.put_status, json=refused)
            return httpx.Response(200, json={"ok": True})
        if path == "/v1/shared-settings":
            return httpx.Response(200, json=SHARED)
        if path.endswith("/context") and self.context is not None:
            return httpx.Response(200, json=self.context)
        return httpx.Response(404, json={"error": {"code": "not_found", "message": path}})


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> FakeHub:
    monkeypatch.setenv("ONTOHUB_URL", "https://hub.example.com")
    hub = FakeHub()
    hub.key = secrets.token_hex(8)
    monkeypatch.setenv("ONTOHUB_PLUGIN_KEY", hub.key)
    return hub


class FakeOps:
    def __init__(self, session_id: str = "") -> None:
        self.rendered: list[Any] = []
        self.session_context = SimpleNamespace(session_id=session_id) if session_id else None
        self.ui = SimpleNamespace(render=self._render, asset_url=self._asset_url)

    async def _render(self, request: Any) -> None:
        self.rendered.append(request)

    @staticmethod
    async def _asset_url(path: str) -> str:
        return f"/webui-resources/route/rid/{path}"


def tree(node: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"component": node.component, "props": dict(node.props)}
    if node.children:
        out["children"] = [tree(child) for child in node.children]
    if node.events:
        out["events"] = {key: dict(value) for key, value in node.events.items()}
    return out


def texts(node: Any) -> list[str]:
    found = [node.props["value"]] if node.component == "Text" else []
    for child in node.children:
        found += texts(child)
    return found


def settings_event(instance: str, event_type: str = "ui.ready", payload: dict[str, Any] | None = None,
                   package: str = ext.PACKAGE_ID) -> Any:
    target = RenderTarget("", "application.settings", package, instance, scope="application", connection_id="c1")
    return SimpleNamespace(event_input=UiActionInput(event_type, target, payload or {}))


async def passthrough(event: Any) -> str:
    del event
    return "next"


def test_views_match_the_demo_rows() -> None:
    view = agents_view(AGENTS, {"kb-modeling": "/webui-resources/a/b/kb-modeling.png"})
    assert texts(view) == ["建模", "本体包构建 · v0.9.0", "消费", "本体包消费 · v0.9.0"]
    switches = []
    for row in view.children:
        switches += [child for child in row.children if child.component == "Switch"]
    assert [s.props["checked"] for s in switches] == [True, False]
    assert switches[1].events == {"ui.change": {"id": "agent.toggle", "args": {"id": "kb-consumer"}}}
    settings = {"model": {"name": "example-model"}, "knowledge": {"kbs": 4, "packages": 4},
                "datasources": {"connectors": 2}, "sandbox": {"enabled": True}}
    assert shared_rows(settings) == [("模型", "example-model"), ("知识", "4 个知识库 · 4 个本体包"),
                                     ("数据源", "2 个连接器"), ("沙箱", "已开启")]
    assert shared_rows({})[3] == ("沙箱", "未开启")
    assert texts(shared_view(settings))[:2] == ["模型", "example-model"]


def test_views_pass_the_host_component_rules() -> None:
    views = [agents_view(AGENTS, {"kb-modeling": "/webui-resources/a/b/x.png"}, note="没有改成"), shared_view({})]
    for view in views:
        report = validate_root(view)
        assert report.ok, report.message


@pytest.mark.asyncio
async def test_agents_section_renders_and_a_switch_calls_the_hub(hub: FakeHub) -> None:
    plugin = ext.KbOntoSettings(OntoHub(transport=httpx.MockTransport(hub.handle)))
    ops = FakeOps()
    assert await plugin.on_ui(settings_event("agents"), ops, passthrough) == "next"
    assert texts(ops.rendered[-1].root)[0] == "建模"
    avatar = ops.rendered[-1].root.children[0].children[0].children[0]
    assert avatar.component == "Avatar" and avatar.props["src"].endswith("kb-modeling.png")

    toggle = {"action_id": "agent.toggle", "args": {"id": "kb-consumer"}, "data": {"checked": True}}
    await plugin.on_ui(settings_event("agents", "ui.change", toggle), ops, passthrough)
    put = [call for call in hub.calls if call[0] == "PUT"]
    assert put[0][1:3] == ("/v1/agents/kb-consumer", {"enabled": True})
    assert put[0][3]["authorization"] == f"Bearer {hub.key}"

    hub.put_status = 403
    await plugin.on_ui(settings_event("agents", "ui.change", toggle), ops, passthrough)
    assert texts(ops.rendered[-1].root)[-1] == "没有改成：需要 onto-admin"


@pytest.mark.asyncio
async def test_shared_section_and_other_packages(hub: FakeHub) -> None:
    plugin = ext.KbOntoSettings(OntoHub(transport=httpx.MockTransport(hub.handle)))
    ops = FakeOps()
    await plugin.on_ui(settings_event("shared"), ops, passthrough)
    assert texts(ops.rendered[-1].root)[:4] == ["模型", "example-model", "知识", "4 个知识库 · 2 个本体包"]
    other = FakeOps()
    assert await plugin.on_ui(settings_event("agents", package="someone-else"), other, passthrough) == "next"
    assert other.rendered == [] and len(hub.calls) == 1


@pytest.mark.asyncio
async def test_hub_down_shows_a_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONTOHUB_URL", raising=False)
    plugin = ext.KbOntoSettings()
    ops = FakeOps()
    await plugin.on_ui(settings_event("agents"), ops, passthrough)
    assert texts(ops.rendered[-1].root) == ["没有配置 onto-hub 地址（ONTOHUB_URL）"]


@pytest.mark.asyncio
async def test_prompt_context_adds_the_session_picks(hub: FakeHub) -> None:
    plugin = ext.KbOntoSettings(OntoHub(transport=httpx.MockTransport(hub.handle)))
    base = PromptContextResult(blocks=[PromptContextBlock(name="currentDate", text="now")], instructionFiles=None)
    event = SimpleNamespace(event_input=PromptContextInput(blocks=list(base.blocks)))

    async def core(_event: Any) -> Any:
        return base

    result = await plugin.on_prompt_context(event, FakeOps("sess-1"), core)
    assert [block.name for block in result.blocks] == ["currentDate", "kbOntoContext"]
    note = result.blocks[1].text
    for expected in ("示例知识库 / 运行规程（16 份文档）", "示例本体 v1.3.0（锁定此版本"):
        assert expected in note
    assert "运行数据库" not in note
    assert hub.calls[-1][1] == "/v1/sessions/sess-1/context"

    hub.context = None  # no context stored for this session
    assert await plugin.on_prompt_context(event, FakeOps("sess-2"), core) is base
    assert await plugin.on_prompt_context(event, FakeOps(""), core) is base


def test_context_text_leaves_out_data_sources() -> None:
    # data sources are no longer picked under the composer; one left in an older session is not mentioned
    assert "数据源" not in context_text(CONTEXT)


def test_context_text_is_empty_without_picks() -> None:
    assert context_text({"kbs": [], "package": None, "connectors": []}) == ""
    assert context_text({"package": {"id": "p", "name": "包", "version": "1.0.0", "mode": "base"}}).endswith(
        "- 本体包：包 v1.0.0（基于此版本，package_id=p）")


def test_create_extension_registers_three_handlers() -> None:
    registered: list[tuple[str, str]] = []
    registrar = SimpleNamespace(register_event_handler=lambda event, handler, pattern, level: registered.append(
        (event, level)))
    ext.create_extension().register(registrar)
    assert registered == [("ui.ready", "user"), ("ui.change", "user"), ("prompt.context", "user")]


def test_manifest_leaves_settings_to_the_bundled_application() -> None:
    manifest = json.loads((PACKAGE / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["ui"]["items"] == []
    assert all((PACKAGE / "assets" / f"{name}.png").is_file() for name in ("kb-modeling", "kb-consumer", "deepanalyze"))


@pytest.mark.asyncio
async def test_native_prompt_context_uses_gateway_without_ontology(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONTOHUB_URL", raising=False)
    monkeypatch.delenv("ONTOHUB_PLUGIN_KEY", raising=False)
    monkeypatch.setenv("KBONTO_KBGW_URL", "https://gateway.example.org")
    monkeypatch.setenv("KBS_MCP_KEY", secrets.token_hex(16))
    calls = []
    delegations = []
    from kb_onto_settings import hub as hub_module
    def issue(user, scopes, session, audience):
        delegations.append((user, scopes, session, audience))
        return {"X-Delegation-Token": "synthetic-delegation"}
    monkeypatch.setattr(hub_module, "_issue", issue)

    def answer(request):
        calls.append(request)
        return httpx.Response(200, json={"kbs": [{"kb_id": "synthetic-kb", "name": "Synthetic knowledge"}]})

    plugin = ext.KbOntoSettings(OntoHub(transport=httpx.MockTransport(answer)))
    base = PromptContextResult(blocks=[PromptContextBlock(name="existing", text="keep")], instructionFiles=None)
    async def core(_event): return base
    result = await plugin.on_prompt_context(SimpleNamespace(), FakeOps("synthetic-session"), core)
    assert "synthetic-kb" in result.blocks[-1].text
    assert result.blocks[0] == base.blocks[0]
    assert calls[0].url.path == "/v1/sessions/synthetic-session/knowledge-context"
    assert calls[0].headers["x-delegation-token"] == "synthetic-delegation"
    assert delegations == [("", frozenset({"kb:read"}), "synthetic-session", "kb-gateway")]


@pytest.mark.asyncio
async def test_gateway_empty_context_overrides_legacy_native_selection(hub: FakeHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KBONTO_KBGW_URL", "https://gateway.example.org")
    monkeypatch.setenv("KBS_MCP_KEY", secrets.token_hex(16))
    def answer(request):
        if request.url.host == "gateway.example.org":
            return httpx.Response(200, json={"kbs": []})
        return hub.handle(request)
    client = OntoHub(transport=httpx.MockTransport(answer))
    assert await client.prompt_context("", "synthetic-session") == {"kbs": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["modeling", "consumer"])
async def test_ontology_context_keeps_package_and_lock(hub: FakeHub, monkeypatch: pytest.MonkeyPatch, agent: str) -> None:
    monkeypatch.setenv("KBONTO_KBGW_URL", "https://gateway.example.org")
    monkeypatch.setenv("KBS_MCP_KEY", secrets.token_hex(16))
    hub.context = {**CONTEXT, "agent": agent}
    client = OntoHub(transport=httpx.MockTransport(hub.handle))
    assert await client.prompt_context("", "synthetic-session") == hub.context
    assert len(hub.calls) == 1 and hub.calls[0][1].endswith("/context")


@pytest.mark.asyncio
async def test_missing_gateway_context_preserves_legacy_native_session(hub: FakeHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KBONTO_KBGW_URL", "https://gateway.example.org")
    monkeypatch.setenv("KBS_MCP_KEY", secrets.token_hex(16))
    def answer(request):
        if request.url.host == "gateway.example.org":
            return httpx.Response(404)
        return hub.handle(request)
    client = OntoHub(transport=httpx.MockTransport(answer))
    assert await client.prompt_context("", "synthetic-session") == CONTEXT
