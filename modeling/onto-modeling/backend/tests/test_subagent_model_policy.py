# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Synthetic session-model policy regression tests; no external gateway."""

import asyncio
import json
import subprocess
from types import SimpleNamespace

import pytest

from app import config
from app.services import auth, model_settings, personal_model_settings
from app.services.engines import claude
from app.services.engines.base import EngineContext


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(auth, "ENABLED", True)
    monkeypatch.setattr(claude, "_mcp_servers", lambda *_: {})
    monkeypatch.setattr(claude, "_mark_workspace_trusted", lambda *_: None)
    monkeypatch.delenv("ONTO_WEB_MODEL_SECRET_KEY", raising=False)
    return tmp_path


def context(path, owner="", resume=None):
    return EngineContext(
        project_id="project_alpha", cwd=path, model_owner=owner,
        request_permission=None, load_resume_token=lambda: resume,
        save_resume_token=lambda _: None, clear_resume_token=lambda: None,
        log_error=lambda *_: None,
    )


@pytest.mark.parametrize("owner,personal_model,expected", [
    ("", "", "admin-model"),
    ("operator_a", "", "admin-model"),
    ("operator_a", "personal-model", "personal-model"),
])
@pytest.mark.parametrize("resume", [None, "synthetic-session"])
def test_effective_model_is_protected_for_new_and_resumed_sessions(
    isolated, owner, personal_model, expected, resume,
):
    model_settings.save("https://gateway.example.com", "synthetic-admin-key", "admin-model")
    if owner:
        personal_model_settings.save(owner, "claude", "", "synthetic-personal-key", personal_model)
    options = claude.ClaudeEngine(context(isolated, owner))._build_options(resume)
    settings_env = json.loads(options.settings)["env"]
    assert options.model == expected
    assert options.resume == resume
    for env in [options.env, settings_env]:
        assert env["ANTHROPIC_MODEL"] == expected
        assert env["CLAUDE_CODE_SUBAGENT_MODEL"] == expected
        assert env["CLAUDE_CODE_WORKFLOW_SUBAGENT_MODEL"] == expected
        assert env["CLAUDE_CODE_SUBAGENT_MODEL_FORCE"] == "1"
    if owner:
        assert "synthetic-admin-key" not in json.dumps(settings_env)


def test_deployment_only_model_uses_cli_inherit(isolated, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SUBAGENT_MODEL", "sonnet")
    monkeypatch.setenv("CLAUDE_CODE_SUBAGENT_MODEL_FORCE", "0")
    options = claude.ClaudeEngine(context(isolated))._build_options(None)
    assert options.model is None
    assert "ANTHROPIC_MODEL" not in options.env
    assert json.loads(options.settings)["env"]["CLAUDE_CODE_SUBAGENT_MODEL"] == "inherit"
    assert options.env["CLAUDE_CODE_SUBAGENT_MODEL_FORCE"] == "1"


@pytest.mark.parametrize("owner", ["", "operator_a"])
def test_settings_read_failure_prevents_unconstrained_connection(isolated, monkeypatch, owner):
    def fail(*args):
        raise OSError("synthetic settings unavailable")

    monkeypatch.setattr(model_settings, "session_env", fail)
    with pytest.raises(OSError, match="settings unavailable"):
        claude.ClaudeEngine(context(isolated, owner))._build_options(None)


@pytest.mark.parametrize("output,accepted", [
    ("2.1.331 (Claude Code)", False),
    ("2.1.332 (Claude Code)", True),
    ("2.1.333 (Claude Code)", True),
    ("invalid", False),
])
def test_cli_compatibility_fails_closed(monkeypatch, output, accepted):
    claude._check_cli_model_policy.cache_clear()

    def probe(args, **kwargs):
        assert args == ["/synthetic/cli", "--version"]
        assert kwargs["shell"] is False
        assert kwargs["timeout"] == 10
        assert kwargs["check"] is True
        return SimpleNamespace(stdout=output)

    monkeypatch.setattr(claude.subprocess, "run", probe)
    if accepted:
        claude._check_cli_model_policy("/synthetic/cli", 1, 1)
    else:
        with pytest.raises(RuntimeError, match="2.1.332"):
            claude._check_cli_model_policy("/synthetic/cli", 1, 1)
    claude._check_cli_model_policy.cache_clear()


@pytest.mark.parametrize("error", [OSError("synthetic"), subprocess.TimeoutExpired("synthetic", 10)])
def test_cli_probe_failure_does_not_start_client(monkeypatch, error):
    claude._check_cli_model_policy.cache_clear()
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(claude.subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="无法核实"):
        claude._check_cli_model_policy("/synthetic/cli", 1, 1)


def test_changed_model_reconnects_with_new_child_policy(isolated, monkeypatch):
    model_settings.save("https://gateway.example.com", "synthetic-key", "model-a")
    class Client:
        async def connect(self):
            pass
    monkeypatch.setattr(claude.ClaudeEngine, "_create_client", lambda *args: Client())
    engine = claude.ClaudeEngine(context(isolated))
    asyncio.run(engine.connect())
    assert not engine.config_stale()
    model_settings.save("https://gateway.example.com", "", "model-b")
    assert engine.config_stale()
    assert engine._build_options("synthetic-session").env["CLAUDE_CODE_SUBAGENT_MODEL"] == "model-b"


def test_alternative_cli_is_the_executable_checked(isolated, monkeypatch):
    executable = isolated / "synthetic-cli"
    executable.write_text("synthetic", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setattr(config, "CLI_PATH", str(executable))
    checked = []
    monkeypatch.setattr(claude, "_check_cli_model_policy", lambda *args: checked.append(args))
    assert claude._model_policy_cli_path() == str(executable)
    assert checked[0][0] == str(executable)


def test_client_keeps_isolation_wrapper_and_uses_verified_cli(isolated, monkeypatch):
    from app.governance import agent_exec, agent_identity

    monkeypatch.setattr(agent_identity, "real_cli_path", lambda: "/synthetic/configured-cli")
    monkeypatch.setattr(claude, "_model_policy_cli_path", lambda: "/synthetic/verified-cli")
    monkeypatch.setattr(claude, "ClaudeSDKClient", lambda options: options)
    engine = claude.ClaudeEngine(context(isolated))
    options = engine._build_options(None)
    assert options.cli_path == str(agent_identity.CLI_SHIM)

    client_options = engine._create_client(options)

    assert client_options.cli_path == str(agent_identity.CLI_SHIM)
    assert client_options.env[agent_exec.REAL_CLI_ENV] == "/synthetic/verified-cli"
    assert client_options.env["CLAUDE_CODE_SUBAGENT_MODEL_FORCE"] == "1"


def test_client_without_wrapper_uses_verified_cli(isolated, monkeypatch):
    monkeypatch.setattr(claude, "_model_policy_cli_path", lambda: "/synthetic/verified-cli")
    monkeypatch.setattr(claude, "ClaudeSDKClient", lambda options: options)
    engine = claude.ClaudeEngine(context(isolated))
    options = SimpleNamespace(cli_path=None, env={})

    assert engine._create_client(options).cli_path == "/synthetic/verified-cli"
