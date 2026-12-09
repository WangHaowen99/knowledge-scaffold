"""Synthetic deployment settings, including partial deployments and host switch failures."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("settings_under_test", Path(__file__).parents[1] / "plugin/kb_onto/settings.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Forwarder:
    def __init__(self): self.calls = []
    async def whoami(self, principal): return {"user": "synthetic-user"}
    async def request(self, principal, params):
        self.calls.append(params)
        if params["service"] == "hub": raise AssertionError("disabled ontology service must not be queried")
        return {"status": 200, "body": {"items": [{"id": "synthetic-kb"}]}}


class Host:
    def __init__(self): self.calls = []; self.ok = True
    async def call(self, client, method, params, **kwargs):
        self.calls.append((method, params, kwargs))
        return self.ok, {}


def fixture(tmp_path):
    forwarder, host = Forwarder(), Host()

    def environment():
        return {"ontology": False, "deepanalyze": True, "model": "synthetic-model",
                "versions": {"deepanalyze": "1.2.3"}}

    return module.Settings(forwarder, host, lambda: object(), environment=environment, state_root=tmp_path), forwarder, host


@pytest.mark.asyncio
async def test_partial_deployment_still_lists_standalone_agent_and_live_knowledge_count(tmp_path):
    settings, forwarder, _ = fixture(tmp_path)
    value = await settings.view("synthetic-principal")
    assert [a["enabled"] for a in value["agents"]] == [False, False, True]
    assert value["agents"][2]["version"] == "1.2.3"
    assert value["knowledge"] == {"kbs": 1, "packages": 0}
    assert not value["datasources"]["available"]
    assert len(forwarder.calls) == 1


@pytest.mark.asyncio
async def test_switch_persists_only_after_host_succeeds_and_survives_recreation(tmp_path):
    settings, _, host = fixture(tmp_path)
    await settings.toggle("synthetic-principal", {"id": "deepanalyze", "enabled": False})
    assert host.calls[0][:2] == ("agent_templates.uninstall", {"id": "deepanalyze"})
    recreated, _, new_host = fixture(tmp_path)
    assert not (await recreated.view("synthetic-principal"))["agents"][2]["enabled"]
    new_host.ok = False
    with pytest.raises(ValueError): await recreated.toggle("synthetic-principal", {"id": "deepanalyze", "enabled": True})
    assert not (await recreated.view("synthetic-principal"))["agents"][2]["enabled"]
    new_host.ok = True
    new_host.calls.clear()
    assert (await recreated.toggle("synthetic-principal", {"id": "deepanalyze", "enabled": True}))["agents"][2]["enabled"]
    assert [call[0] for call in new_host.calls] == ["agent_templates.show", "agent_templates.import_local", "agent_templates.install"]


@pytest.mark.asyncio
async def test_disabled_service_cannot_be_activated_by_ui(tmp_path):
    settings, _, host = fixture(tmp_path)
    with pytest.raises(ValueError): await settings.toggle("synthetic-principal", {"id": "kb-modeling", "enabled": True})
    assert not host.calls


@pytest.mark.asyncio
async def test_switcher_skips_unrelated_slow_services_and_reads_current_switch(tmp_path):
    settings, forwarder, _ = fixture(tmp_path)

    async def slow_request(principal, params):
        forwarder.calls.append(params)
        raise AssertionError("the standalone switcher must not query remote statistics")

    forwarder.request = slow_request
    value = await asyncio.wait_for(settings.view("synthetic-principal", agents_only=True), 0.5)
    assert set(value) == {"agents", "ontology_enabled"}
    assert [a["enabled"] for a in value["agents"]] == [False, False, True]
    assert not forwarder.calls
    settings._path("synthetic-user").write_text('{"deepanalyze": false}')
    value = await settings.view("synthetic-principal", agents_only=True)
    assert not value["agents"][2]["enabled"]


@pytest.mark.asyncio
async def test_switcher_preserves_live_ontology_health_and_switches(tmp_path):
    settings, forwarder, _ = fixture(tmp_path)
    original = settings.environment

    def ontology_environment():
        return {**original(), "ontology": True}

    settings.environment = ontology_environment

    async def agents_request(principal, params):
        forwarder.calls.append(params)
        assert params == {"service": "hub", "method": "GET", "path": "/v1/agents"}
        return {"status": 200, "body": [
            {"id": "kb-modeling", "enabled": False, "backend": {"healthy": True}},
            {"id": "kb-consumer", "enabled": True, "backend": {"healthy": False}},
        ]}

    forwarder.request = agents_request
    value = await settings.view("synthetic-principal", agents_only=True)
    assert [a["enabled"] for a in value["agents"]] == [False, False, True]
    assert [a["available"] for a in value["agents"]] == [True, False, True]
    assert forwarder.calls == [{"service": "hub", "method": "GET", "path": "/v1/agents"}]


@pytest.mark.asyncio
async def test_switcher_still_verifies_identity(tmp_path):
    settings, forwarder, _ = fixture(tmp_path)

    async def refused(principal):
        raise PermissionError("synthetic refusal")

    forwarder.whoami = refused
    with pytest.raises(PermissionError):
        await settings.view("synthetic-principal", agents_only=True)
