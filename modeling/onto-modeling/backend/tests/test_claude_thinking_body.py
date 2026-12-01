"""稳定引擎接非 Claude 模型时，思考开关真的生效（ADR-0114）。

CLI 不认识 GLM、千问这类模型，MAX_THINKING_TOKENS=0 什么也不发，模型按网关默认照常思考、不封顶；
平台经 CLAUDE_CODE_EXTRA_BODY 明确带上关闭或封顶参数。
"""

from __future__ import annotations

import json

import pytest

from app import config
from app.services import model_settings
from app.services.engines import claude


@pytest.fixture()
def glm(monkeypatch):
    monkeypatch.setattr(model_settings, "session_env", lambda owner="": {"ANTHROPIC_MODEL": "glm-5.2"})
    monkeypatch.delenv("CLAUDE_CODE_EXTRA_BODY", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)


def _thinking(monkeypatch, on: bool) -> None:
    monkeypatch.setattr(model_settings, "thinking_enabled", lambda: on)


def test_thinking_off_disables_it_for_non_claude_models(glm, monkeypatch):
    _thinking(monkeypatch, False)
    env = claude._session_env()
    assert env["MAX_THINKING_TOKENS"] == "0"
    assert json.loads(env["CLAUDE_CODE_EXTRA_BODY"]) == {"thinking": {"type": "disabled"}}


def test_thinking_on_caps_it_for_non_claude_models(glm, monkeypatch):
    _thinking(monkeypatch, True)
    env = claude._session_env()
    assert json.loads(env["CLAUDE_CODE_EXTRA_BODY"]) == {"thinking": {"type": "enabled", "budget_tokens": 16000}}


def test_switch_changes_the_session_fingerprint(glm, monkeypatch):
    _thinking(monkeypatch, False)
    off = claude._env_fingerprint()
    _thinking(monkeypatch, True)
    assert claude._env_fingerprint() != off  # 在线会话下一条消息前重连


@pytest.mark.parametrize("model", ["claude-sonnet-4-5", "us.anthropic.claude-opus-4", ""])
def test_claude_models_and_cli_default_are_left_to_the_cli(monkeypatch, model):
    monkeypatch.setattr(model_settings, "session_env", lambda owner="": {"ANTHROPIC_MODEL": model} if model else {})
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_EXTRA_BODY", raising=False)
    _thinking(monkeypatch, False)
    env = claude._session_env()
    assert env["MAX_THINKING_TOKENS"] == "0" and "CLAUDE_CODE_EXTRA_BODY" not in env


def test_model_from_deployment_env_counts(monkeypatch):
    monkeypatch.setattr(model_settings, "session_env", lambda owner="": {})
    monkeypatch.setenv("ANTHROPIC_MODEL", "qwen3-max")
    monkeypatch.delenv("CLAUDE_CODE_EXTRA_BODY", raising=False)
    _thinking(monkeypatch, False)
    assert json.loads(claude._session_env()["CLAUDE_CODE_EXTRA_BODY"]) == {"thinking": {"type": "disabled"}}


def test_existing_extra_body_fields_are_kept(glm, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_EXTRA_BODY", '{"metadata": {"team": "demo"}, "thinking": {"type": "adaptive"}}')
    _thinking(monkeypatch, False)
    body = json.loads(claude._session_env()["CLAUDE_CODE_EXTRA_BODY"])
    assert body == {"metadata": {"team": "demo"}, "thinking": {"type": "disabled"}}


def test_empty_or_invalid_config_sends_nothing(glm, monkeypatch):
    _thinking(monkeypatch, False)
    monkeypatch.setattr(config, "CLAUDE_QUIET_EXTRA_BODY", "")
    assert "CLAUDE_CODE_EXTRA_BODY" not in claude._session_env()
    monkeypatch.setattr(config, "CLAUDE_QUIET_EXTRA_BODY", "{not json")
    assert "CLAUDE_CODE_EXTRA_BODY" not in claude._session_env()


def test_personal_key_model_is_used(monkeypatch):
    def session_env(owner=""):
        return {"ANTHROPIC_MODEL": "glm-5.2" if owner else "claude-sonnet-4-5"}

    monkeypatch.setattr(model_settings, "session_env", session_env)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_EXTRA_BODY", raising=False)
    _thinking(monkeypatch, True)
    assert "CLAUDE_CODE_EXTRA_BODY" not in claude._session_env()
    assert "budget_tokens" in claude._session_env("employee_0001")["CLAUDE_CODE_EXTRA_BODY"]
