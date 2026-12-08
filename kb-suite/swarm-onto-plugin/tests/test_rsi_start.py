# Tests intentionally inspect internal state and error paths.
# pylint: disable=protected-access
"""plugin.kb_onto.rsi_start, rsi_status, rsi_adopt: RSI tasks for a package.

The question set lands in the RSI dataset root, AgentServer creates the task for the target expert with the
package as its session context, onto-hub records it, then it starts; the status reads the task and its report;
adopting puts the best prompt before the package's answer guide. Every refusal is a clear error. Swarm (config,
paths, AgentServer) and onto-hub are stand-ins; the plugin's own code is real. Synthetic data only.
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
            "rsi.task.get": (True, {"task_id": "rsi-task-1", "name": "优化", "status": "RUNNING",
                                    "config": {"max_iterations": 3}, "progress": {"iteration": 2, "baseline": 0.61}}),
            "rsi.report.get": (True, {"status": "RUNNING", "best_score": 0.78, "baseline": 0.6,
                                      "metrics": {"iterations": 2}}),
            "rsi.harness.install": (True, {"task_id": "rsi-task-1", "instructions": "先确认锁定的版本，再查数据。",
                                           "system_prompt": "人设\n\n先确认锁定的版本，再查数据。",
                                           "prompt_sections": [{"name": "answer"}]}),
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


class Hub:
    """onto-hub as the RSI calls see it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.status = 200

    async def __call__(self, method: str, path: str, body: Any) -> dict:
        self.calls.append((method, path, body))
        if self.status >= 400:
            return {"status": self.status, "body": {"error": {"code": "forbidden", "message": "要 owner"}}}
        return {"status": self.status, "body": {"ok": True}}


REQUEST = {
    "name": "换热站运维本体 v1.3.0 · 失败题优化", "target_agent": "kb-consumer", "optimization_id": "opt_demo01",
    "package": {"id": "pkg_demo000001", "version": "1.3.0"},
    "dataset": {"cases": [
        {"case_id": "c1", "input": "3 号站昨天的失水率是多少？", "reference": {"answer": "1.40%"}},
        {"case_id": "c2", "input": "补水泵频繁启停可能是什么原因？", "reference": {"answer": "定压点"}},
    ]},
}


def start(ext: Any, host: Host, params: Any = None, client: Any = "agent-client", hub: Hub | None = None) -> Any:
    starter = ext.rsi.RsiStarter(host)
    return asyncio.run(starter.start(client, REQUEST if params is None else params, hub=hub or Hub(),
                                     session_id="web-1", user_id="alice"))


def test_creates_records_and_starts_the_task(ext: Any, tmp_path: Path) -> None:
    host, hub = Host(tmp_path), Hub()
    assert start(ext, host, hub=hub) == {"task_id": "rsi-task-1", "name": REQUEST["name"]}
    create, begin = host.calls
    assert create["method"] == "rsi.task.create" and begin["method"] == "rsi.training.start"
    params = create["params"]
    assert params == {
        "scenario": "HARNESS", "name": REQUEST["name"], "input_file": params["input_file"],
        "model_refs": {"optimizer": "model-default"},
        "evaluation_method": "llm_as_judge", "max_iterations": 3, "target_agent_template": "kb-consumer",
        "target_agent_metadata": {"session_context": {"package": {"id": "pkg_demo000001", "version": "1.3.0",
                                                                  "mode": "locked"}}},
    }
    assert hub.calls == [("POST", "/v1/packages/pkg_demo000001/optimizations/opt_demo01/rsi-task",
                          {"task_id": "rsi-task-1"})]
    written = Path(params["input_file"])
    assert written.parent == tmp_path / "kb-onto" and written.name.startswith("pkg_demo000001-1.3.0-")
    assert json.loads(written.read_text(encoding="utf-8")) == {
        "dataset_id": "kb-onto-pkg_demo000001-1.3.0", "cases": REQUEST["dataset"]["cases"]}
    assert begin["params"] == {"task_id": "rsi-task-1"}
    assert {c["session_id"] for c in host.calls} == {"web-1"} and {c["user_id"] for c in host.calls} == {"alice"}
    assert {c["client"] for c in host.calls} == {"agent-client"}


@pytest.mark.parametrize("change", [
    {"name": ""}, {"name": "x" * 101}, {"target_agent": "../kb"}, {"package": {"id": "p"}},
    {"package": {"id": "../x", "version": "1.0.0"}}, {"optimization_id": None}, {"optimization_id": "a/b"},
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


def test_a_task_onto_hub_did_not_record_is_not_started(ext: Any, tmp_path: Path) -> None:
    host, hub = Host(tmp_path), Hub()
    hub.status = 403
    with pytest.raises(ext.rsi.RsiError) as err:
        start(ext, host, hub=hub)
    assert (err.value.code, err.value.status) == ("forbidden", 403)
    assert "rsi-task-1" in err.value.message and "没有启动" in err.value.message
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


def test_status_reads_task_and_report(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    starter = ext.rsi.RsiStarter(host)
    status = asyncio.run(starter.status("c", {"task_id": "rsi-task-1"}, session_id="web-1", user_id="alice"))
    assert status == {"task_id": "rsi-task-1", "state": "running", "name": "优化", "iteration": 2,
                      "max_iterations": 3, "best_score": 0.78, "baseline": 0.6}
    assert [c["method"] for c in host.calls] == ["rsi.task.get", "rsi.report.get"]
    host.answers["rsi.report.get"] = (False, {"error": "还没有报告", "code": "NOT_READY"})
    host.answers["rsi.task.get"] = (True, {"status": "FAILED", "progress": {"iteration": 0, "baseline": 0.5},
                                           "failure_reason": "专家没有应答"})
    assert asyncio.run(starter.status("c", {"task_id": "rsi-task-1"})) == {
        "task_id": "rsi-task-1", "state": "failed", "iteration": 0, "baseline": 0.5, "failure_reason": "专家没有应答"}
    with pytest.raises(ext.rsi.RsiError):
        asyncio.run(starter.status("c", {"task_id": "../x"}))
    host.answers["rsi.task.get"] = (False, {"error": "任务不存在", "code": "TASK_NOT_FOUND"})
    with pytest.raises(ext.rsi.RsiError) as err:
        asyncio.run(starter.status("c", {"task_id": "rsi-task-9"}))
    assert "TASK_NOT_FOUND" in err.value.message


def test_adopt_puts_the_best_prompt_before_the_answer_guide(ext: Any, tmp_path: Path) -> None:
    host, hub = Host(tmp_path), Hub()
    starter = ext.rsi.RsiStarter(host)
    adopted = asyncio.run(starter.adopt("c", {"task_id": "rsi-task-1", "package_id": "pkg_demo000001"}, hub=hub))
    guide = "先确认锁定的版本，再查数据。"
    assert adopted == {"task_id": "rsi-task-1", "instructions": guide, "answer_guide": {"ok": True}}
    assert host.calls[0]["method"] == "rsi.harness.install"
    assert hub.calls == [("POST", "/v1/packages/pkg_demo000001/answer-guide",
                          {"instructions": guide, "mode": "prepend", "rsi_task_id": "rsi-task-1"})]
    hub.status = 403
    with pytest.raises(ext.rsi.RsiError) as err:
        asyncio.run(starter.adopt("c", {"task_id": "rsi-task-1", "package_id": "pkg_demo000001"}, hub=hub))
    assert err.value.code == "forbidden"
    host.answers["rsi.harness.install"] = (True, {"instructions": "  "})
    with pytest.raises(ext.rsi.RsiError) as err:
        asyncio.run(starter.adopt("c", {"task_id": "rsi-task-1", "package_id": "pkg_demo000001"}, hub=Hub()))
    assert err.value.code == "rsi_no_result"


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
    def __init__(self) -> None:
        self.requests: list[dict] = []

    async def whoami(self, principal: str) -> dict:
        return {"user": "alice" if principal else "local", "name": "", "roles": []}

    async def request(self, principal: str, params: dict) -> dict:
        self.requests.append({"principal": principal, **params})
        return {"status": 201, "body": {"ok": True}, "headers": {}}

    async def aclose(self) -> None:
        return None


def test_rpc_uses_the_hosts_agent_client(ext: Any, tmp_path: Path) -> None:
    host = Host(tmp_path)
    channel = Channel()
    def routed_client() -> str:
        return "routed-client"

    services = types.SimpleNamespace(require_agent_client=routed_client)
    forwarder = Forwarder()
    plugin = ext.KbOntoPlugin(forwarder, ext.rsi.RsiStarter(host))
    plugin.bind_web_channel(channel, services)
    ws = types.SimpleNamespace(headers={})
    asyncio.run(channel.methods["plugin.kb_onto.rsi_start"](ws, "r1", REQUEST, "web-7"))
    assert forwarder.requests == [{"principal": "", "service": "hub", "method": "POST",
                                   "path": "/v1/packages/pkg_demo000001/optimizations/opt_demo01/rsi-task",
                                   "body": {"task_id": "rsi-task-1"}}]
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
