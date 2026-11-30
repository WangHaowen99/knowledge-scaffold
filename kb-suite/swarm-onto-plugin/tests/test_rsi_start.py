# Tests intentionally inspect internal state and error paths.
# pylint: disable=protected-access
"""plugin.kb_onto.rsi_start: an RSI task from the question set onto-hub prepared.

The question set lands in the RSI dataset root, AgentServer creates and starts the task with the default model
and the target expert, and every refusal is a clear error. Swarm (config, paths, AgentServer) is a stand-in;
the plugin's own code is real. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "plugin" / "kb_onto"


def _sdk_stand_in() -> dict[str, types.ModuleType]:
    try:
        if importlib.util.find_spec("jiuwenswarm.extensions.sdk") is not None:
            return {}
    except ImportError:
        pass
    sdk = types.ModuleType("jiuwenswarm.extensions.sdk")

    class Contribution:
        def __init__(self, **kwargs: Any) -> None:
            self.__dict__.update(kwargs)

    sdk.ApplicationPluginExtension = type("ApplicationPluginExtension", (), {})
    sdk.FrontendContribution = Contribution
    sdk.WebSocketRouteContribution = Contribution
    return {"jiuwenswarm": types.ModuleType("jiuwenswarm"),
            "jiuwenswarm.extensions": types.ModuleType("jiuwenswarm.extensions"), "jiuwenswarm.extensions.sdk": sdk}


@pytest.fixture(scope="module")
def ext() -> Any:
    spec = importlib.util.spec_from_file_location("kb_onto_extension_rsi", PLUGIN / "extension.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, _sdk_stand_in()):
        spec.loader.exec_module(module)
    return module


class Host:
    """Swarm as the RSI call sees it: config switches, a dataset folder and AgentServer's answers."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.enabled = True
        self.model = "model-default"
        self.answers: dict[str, tuple[bool, dict]] = {
            "rsi.task.create": (True, {"task_id": "rsi-task-1", "status": "CREATED"}),
            "rsi.training.start": (True, {"status": "QUEUED"}),
        }
        self.calls: list[dict] = []
        self.raise_on: str | None = None

    def rsi_enabled(self) -> bool:
        return self.enabled

    def default_model(self) -> str:
        return self.model

    def dataset_dir(self) -> Path:
        return self.folder / "kb-onto"

    async def call(self, client: Any, method: str, params: dict, *, session_id: Any, user_id: Any) -> tuple:
        self.calls.append({"client": client, "method": method, "params": params, "session_id": session_id,
                           "user_id": user_id})
        if self.raise_on == method:
            raise ConnectionError("AgentServer gone")
        return self.answers[method]


REQUEST = {
    "name": "换热站运维本体 v1.3.0 · 失败题优化", "target_agent": "kb-consumer",
    "package": {"id": "pkg_demo000001", "version": "1.3.0"},
    "dataset": {"cases": [
        {"case_id": "c1", "input": "3 号站昨天的失水率是多少？", "reference": {"answer": "1.40%"}},
        {"case_id": "c2", "input": "补水泵频繁启停可能是什么原因？", "reference": {"answer": "定压点"}},
    ]},
}


def start(ext: Any, host: Host, params: Any = None, client: Any = "agent-client") -> Any:
    starter = ext.rsi.RsiStarter(host)
    return asyncio.run(starter.start(client, REQUEST if params is None else params, session_id="web-1",
                                     user_id="alice"))


def test_creates_and_starts_the_task(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    assert start(ext, host) == {"task_id": "rsi-task-1", "name": REQUEST["name"]}
    create, begin = host.calls
    assert create["method"] == "rsi.task.create" and begin["method"] == "rsi.training.start"
    params = create["params"]
    assert params == {
        "scenario": "HARNESS", "name": REQUEST["name"], "input_file": params["input_file"],
        "model_refs": {"optimizer": "model-default", "tester": "model-default"},
        "evaluation_method": "llm_as_judge", "max_iterations": 3, "target_agent_template": "kb-consumer",
    }
    written = Path(params["input_file"])
    assert written.parent == tmp_path / "kb-onto" and written.name.startswith("pkg_demo000001-1.3.0-")
    assert json.loads(written.read_text(encoding="utf-8")) == {
        "dataset_id": "kb-onto-pkg_demo000001-1.3.0", "cases": REQUEST["dataset"]["cases"]}
    assert begin["params"] == {"task_id": "rsi-task-1"}
    assert {c["session_id"] for c in host.calls} == {"web-1"} and {c["user_id"] for c in host.calls} == {"alice"}
    assert {c["client"] for c in host.calls} == {"agent-client"}


@pytest.mark.parametrize("change", [
    {"name": ""}, {"name": "x" * 101}, {"target_agent": "../kb"}, {"package": {"id": "p"}},
    {"package": "pkg"}, {"dataset": {"cases": []}}, {"dataset": {"cases": [{"case_id": "c1"}]}}, {"dataset": None},
])
def test_bad_requests(ext: Any, tmp_path: Path, change: dict) -> None:
    host = Host(tmp_path)
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, host, {**REQUEST, **change})
    assert err.value.code == "bad_request"
    assert host.calls == [] and not (tmp_path / "kb-onto").exists()


def test_rsi_switched_off(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.enabled = False
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, host)
    assert (err.value.code, err.value.status) == ("rsi_disabled", 409)
    assert host.calls == []


def test_no_default_model_or_agent_server(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.model = ""
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, host)
    assert err.value.code == "rsi_no_model"
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, Host(tmp_path), client=None)
    assert (err.value.code, err.value.status) == ("unavailable", 503)


def test_create_refused_removes_the_file(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.answers["rsi.task.create"] = (False, {"error": "当前没有可用的活动 Harness 配置", "code": "INVALID_HARNESS"})
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, host)
    assert err.value.code == "rsi_failed" and "INVALID_HARNESS" in err.value.message
    assert list((tmp_path / "kb-onto").iterdir()) == []
    assert [c["method"] for c in host.calls] == ["rsi.task.create"]


def test_start_refused_names_the_created_task(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.answers["rsi.training.start"] = (False, {"error": "任务状态不允许启动", "code": "INVALID_STATE"})
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, host)
    assert "已创建但没能启动" in err.value.message and "INVALID_STATE" in err.value.message


def test_agent_server_unreachable(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    host.raise_on = "rsi.task.create"
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, host)
    assert (err.value.code, err.value.status) == ("unavailable", 503)


def test_swarm_host_reads_switch_model_and_root(ext: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = {"rsi": {"enabled": "false"}, "models": {"default": {"model_client_config": {"model_name": "m-1"}}}}
    def read_config() -> dict:
        return config

    def default_models(cfg: dict) -> list:
        del cfg
        return [{"model_client_config": {"model_name": "m-2"}}]

    def rsi_dir() -> Path:
        return tmp_path / "rsi"

    fake = types.ModuleType("jiuwenswarm.common.config")
    fake.get_config_raw = read_config
    fake.get_config = read_config
    fake.get_default_models = default_models
    paths = types.ModuleType("jiuwenswarm.common.paths")
    paths.get_rsi_dir = rsi_dir
    modules = {"jiuwenswarm": types.ModuleType("jiuwenswarm"),
               "jiuwenswarm.common": types.ModuleType("jiuwenswarm.common"),
               "jiuwenswarm.common.config": fake, "jiuwenswarm.common.paths": paths}
    host = ext.rsi.SwarmHost()
    with mock.patch.dict(sys.modules, modules):
        assert host.rsi_enabled() is False
        config["rsi"] = {}
        assert host.rsi_enabled() is True
        assert host.default_model() == "m-1"
        config["models"] = {}
        assert host.default_model() == "m-2"
        monkeypatch.delenv("RSI_DATASET_ROOT", raising=False)
        assert host.dataset_dir() == tmp_path / "rsi" / "kb-onto"
        monkeypatch.setenv("RSI_DATASET_ROOT", str(tmp_path / "sets"))
        assert host.dataset_dir() == tmp_path / "sets" / "kb-onto"


class Channel:
    def __init__(self) -> None:
        self.methods: dict[str, Any] = {}
        self.responses: list[dict] = []

    def register_method(self, name: str, handler: Any, local_only: bool = False) -> None:
        del local_only
        self.methods[name] = handler

    async def send_response(self, ws: Any, req_id: str, **kwargs: Any) -> None:
        del ws
        self.responses.append({"id": req_id, **kwargs})


class Forwarder:
    async def whoami(self, principal: str) -> dict:
        return {"user": "alice" if principal else "local", "name": "", "roles": []}

    async def aclose(self) -> None:
        return None


def test_rpc_uses_the_hosts_agent_client(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    channel = Channel()
    def routed_client() -> str:
        return "routed-client"

    services = types.SimpleNamespace(require_agent_client=routed_client)
    plugin = ext.KbOntoPlugin(Forwarder(), ext.rsi.RsiStarter(host))
    plugin.bind_web_channel(channel, services)
    ws = types.SimpleNamespace(headers={})
    asyncio.run(channel.methods["plugin.kb_onto.rsi_start"](ws, "r1", REQUEST, "web-7"))
    host.enabled = False
    asyncio.run(channel.methods["plugin.kb_onto.rsi_start"](ws, "r2", REQUEST, "web-7"))
    ok, off = channel.responses
    assert ok == {"id": "r1", "ok": True, "payload": {"task_id": "rsi-task-1", "name": REQUEST["name"]}}
    assert off["ok"] is False and off["code"] == "rsi_disabled" and off["payload"] == {"status": 409}
    assert host.calls[0]["client"] == "routed-client" and host.calls[0]["session_id"] == "web-7"
    assert host.calls[0]["user_id"] is None  # no Swarm trust: no user to name


def test_rpc_without_agent_server(ext: Any, tmp_path: Path) -> None:
    def missing() -> Any:
        raise RuntimeError("application plugin requires the Core Agent service")

    channel = Channel()
    plugin = ext.KbOntoPlugin(Forwarder(), ext.rsi.RsiStarter(Host(tmp_path)))
    plugin.bind_web_channel(channel, types.SimpleNamespace(require_agent_client=missing))
    asyncio.run(channel.methods["plugin.kb_onto.rsi_start"](types.SimpleNamespace(headers={}), "r1", REQUEST, None))
    assert channel.responses[0]["code"] == "unavailable"
