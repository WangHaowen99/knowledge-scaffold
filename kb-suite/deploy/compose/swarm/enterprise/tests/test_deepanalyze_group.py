"""Enterprise expert groups use the active user's DeepAnalyze installation."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness.schema.extension_spec import AgentRuntimeSpec, AgentTemplateSpec

from jiuwenswarm.agents.swarm import assembly
from jiuwenswarm.common import config
from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.trust import runtime


def template(name, provider=None):
    return AgentTemplateSpec(
        agent_card=AgentCard(id=name, name=name),
        runtime=AgentRuntimeSpec(provider_name=provider) if provider else None,
    )


def team():
    return SimpleNamespace(leader=SimpleNamespace(cli_agent=None), external_cli_agents=[], metadata={})


@pytest.fixture
def mixed(tmp_path, monkeypatch):
    monkeypatch.setenv("DA_BASE_URL", "https://example.org")
    monkeypatch.setenv(packages.EXTERNAL_HARNESS_PROVIDERS_ENV, "deepanalyze")
    monkeypatch.setattr(config, "get_config", lambda: {})
    monkeypatch.setattr(packages, "_agent_group_catalog_bound", lambda: True)
    monkeypatch.setattr(packages, "_package_allowed", lambda kind, name: (kind, name) == ("agent_template", "deepanalyze"))
    monkeypatch.setattr(packages, "get_agent_workspace_dir", lambda: tmp_path)
    folder = tmp_path / "plugins" / "agent_templates"
    expert = folder / "local" / "deepanalyze"
    expert.mkdir(parents=True)
    registry = {"plugins": [{"id": "deepanalyze", "installed": True, "source": "local"}]}
    (folder / "marketplace.json").write_text(json.dumps(registry), encoding="utf-8")
    manifest = {"package_type": "agent_template", "name": "deepanalyze", "runtime": {"provider_name": "deepanalyze"}}
    (expert / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return SimpleNamespace(templates={"leader": template("leader"), "analysis": template("analysis", "deepanalyze"),
                                      "review": template("review"), "quality": template("quality")})


def test_group_binds_only_the_current_session(mixed, monkeypatch):
    prepare = Mock(return_value={"SYNTHETIC_CONTEXT": "review"})
    monkeypatch.setattr(runtime, "member_env", prepare)
    assert packages.disabled_agent_group_runtimes(mixed) == []
    spec = team()
    policy = assembly._prepare_mixed_agent_group(spec, mixed, session_id="review-session")
    assert "expert=analysis; engine=deepanalyze" in policy
    assert spec.metadata["restrict_to_bound_group"] and spec.dispatch_mode == "scheduled"
    assert assembly._prepare_mixed_agent_group(spec, mixed) == policy
    prepare.assert_called_once_with("agent:deepanalyze", session_id="review-session")
    assert [entry.cli_agent for entry in spec.external_cli_agents] == ["deepanalyze"]
    entry = assembly.template_external_cli_config(spec, mixed.templates["analysis"])
    assert entry.env == {"SYNTHETIC_CONTEXT": "review"}
    assert team().external_cli_agents == []


@pytest.mark.parametrize("cause", ["endpoint", "provider", "denied", "unbound", "uninstalled", "mismatch", "other_user"])
def test_selection_and_assembly_recheck_availability(mixed, monkeypatch, tmp_path, cause):
    assert packages.disabled_agent_group_runtimes(mixed) == []
    if cause == "endpoint":
        monkeypatch.delenv("DA_BASE_URL")
    elif cause == "provider":
        monkeypatch.setenv(packages.EXTERNAL_HARNESS_PROVIDERS_ENV, "other")
    elif cause == "denied":
        monkeypatch.setattr(packages, "_package_allowed", lambda *args: False)
    elif cause == "unbound":
        monkeypatch.setattr(packages, "_agent_group_catalog_bound", lambda: False)
    elif cause == "uninstalled":
        (tmp_path / "plugins/agent_templates/marketplace.json").write_text('{"plugins": []}', encoding="utf-8")
    elif cause == "mismatch":
        manifest = tmp_path / "plugins/agent_templates/local/deepanalyze/manifest.json"
        manifest.write_text('{"package_type":"agent_template","runtime":{"provider_name":"codex"}}', encoding="utf-8")
    else:
        monkeypatch.setattr(packages, "get_agent_workspace_dir", lambda: tmp_path / "other")
    assert packages.disabled_agent_group_runtimes(mixed) == ["deepanalyze"]
    with pytest.raises(ValueError, match="DeepAnalyze is disabled"):
        assembly._prepare_mixed_agent_group(team(), mixed, session_id="review-session")


def test_native_group_and_cli_switches_are_unchanged(mixed, monkeypatch):
    mixed.templates.pop("analysis")
    spec = team()
    assert packages.disabled_agent_group_runtimes(mixed) == []
    assert assembly._prepare_mixed_agent_group(spec, mixed, session_id="review-session") == ""
    assert not spec.external_cli_agents
    mixed.templates["coding"] = template("coding", "codex")
    assert packages.disabled_agent_group_runtimes(mixed) == ["codex"]
    configured = {"modes": {"team": {"jiuwen_team": {"external_cli_agents": ["codex"]}}}}
    monkeypatch.setattr(config, "get_config", lambda: configured)
    assert packages.disabled_agent_group_runtimes(mixed) == []
