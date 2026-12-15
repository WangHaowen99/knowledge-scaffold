"""Synthetic model responses: probes never save drafts or echo credentials."""

import http.client
import io
import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock

import pytest

from app import config
from app.services import model_connection as connection, model_settings


@pytest.fixture()
def saved(tmp_path, monkeypatch):
    monkeypatch.setattr(model_settings, "_file", lambda: tmp_path / "models.json")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cli"))
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "JIUWEN_BASE_URL", "https://gateway.example.com/v1")
    monkeypatch.setattr(config, "JIUWEN_API_KEY", "synthetic-deploy-key")
    monkeypatch.setattr(config, "JIUWEN_MODEL", "synthetic-model")
    monkeypatch.setattr(config, "JIUWEN_API_MODE", "chat_completions")
    model_settings.save("https://gateway.example.com", "synthetic-admin-key", "synthetic-model")
    model_settings.save_jiuwen("", "synthetic-jiuwen-key", "")
    return model_settings._file()


@pytest.mark.parametrize("engine,mode,field,suffix", [
    ("claude", "chat_completions", "content", "/v1/messages"),
    ("jiuwen", "chat_completions", "choices", "/v1/chat/completions"),
    ("jiuwen", "responses", "output", "/v1/responses"),
])
def test_probe_protocol_and_no_save(saved, monkeypatch, engine, mode, field, suffix):
    monkeypatch.setattr(config, "JIUWEN_API_MODE", mode)
    opener = Mock()
    payloads = {
        "content": {"content": [{"type": "text", "text": "OK"}]},
        "choices": {"choices": [{"message": {"role": "assistant", "content": "OK"}}]},
        "output": {"status": "completed", "output": [{"content": [{"type": "output_text", "text": "OK"}]}]},
    }
    payload = payloads.get(field)
    assert payload is not None, f"Missing synthetic response for {field}"
    opener.open.return_value = io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr(connection.urllib.request, "build_opener", lambda *args: opener)
    before = saved.read_bytes()
    result = connection.probe(engine, {"model": "draft-model"})
    assert result["ok"] and saved.read_bytes() == before
    request = opener.open.call_args.args[0]
    assert request.full_url.endswith(suffix)
    assert json.loads(request.data)["model"] == "draft-model"
    assert "synthetic-" not in str(result)


@pytest.mark.parametrize("code,category", [(401, "authentication"), (403, "authentication"),
    (404, "model_or_protocol"), (400, "model_or_protocol"), (429, "rate_limit"), (500, "upstream"), (302, "upstream")])
def test_upstream_errors_redacted(saved, monkeypatch, code, category):
    opener = Mock()
    opener.open.side_effect = urllib.error.HTTPError(
        "https://gateway.example.com", code, "synthetic-secret", {}, io.BytesIO(b"synthetic-secret")
    )
    monkeypatch.setattr(connection.urllib.request, "build_opener", lambda *args: opener)
    result = connection.probe("claude", {})
    assert not result["ok"] and result["category"] == category
    assert "synthetic-secret" not in str(result)


@pytest.mark.parametrize("payload", [b"<html>OK</html>", b'{}', b'{"error":"synthetic-secret"}',
    b'{"content":[{}]}', b'{"content":[{"text":"  "}]}', b'x' * 65537])
def test_invalid_success_response_rejected(saved, monkeypatch, payload):
    opener = Mock()
    opener.open.return_value = io.BytesIO(payload)
    monkeypatch.setattr(connection.urllib.request, "build_opener", lambda *args: opener)
    assert connection.probe("claude", {})["category"] == "protocol"


def test_clear_each_key_preserves_other_engine_and_deploy(saved):
    model_settings.clear_engine_key("jiuwen")
    assert model_settings.load()["api_key"] == "synthetic-admin-key"
    assert "api_key" not in model_settings.load()["jiuwen"]
    assert connection.resolve("jiuwen", {})["api_key"] == "synthetic-deploy-key"
    model_settings.clear_key()
    assert "api_key" not in model_settings.load()
    assert model_settings.load()["model"] == "synthetic-model"


def test_redirect_never_forwards_key():
    assert connection._NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.example.com") is None


def test_timeout_and_invalid_config(saved, monkeypatch):
    opener = Mock()
    opener.open.side_effect = TimeoutError("synthetic-secret")
    monkeypatch.setattr(connection.urllib.request, "build_opener", lambda *args: opener)
    assert connection.probe("claude", {})["category"] == "network"
    # Negative input only: the probe must reject FTP before opening a connection.
    invalid_url = "ftp://example.com"  # NOSONAR: synthetic unsupported protocol; never requested.
    opener.open.reset_mock()
    assert connection.probe("claude", {"base_url": invalid_url})["category"] == "configuration"
    opener.open.assert_not_called()


@pytest.mark.parametrize("mode,payload", [
    ("chat_completions", {"choices": [{}]}),
    ("chat_completions", {"choices": [{"message": {"content": " "}}]}),
    ("responses", {"status": "failed", "output": [{"content": [{"text": "OK"}]}]}),
    ("responses", {"status": "completed", "output": [{}]}),
])
def test_openai_empty_or_failed_generation(saved, monkeypatch, mode, payload):
    monkeypatch.setattr(config, "JIUWEN_API_MODE", mode)
    opener = Mock()
    opener.open.return_value = io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr(connection.urllib.request, "build_opener", lambda *args: opener)
    assert connection.probe("jiuwen", {})["category"] == "protocol"


@pytest.mark.parametrize("engine,mode", [
    ("claude", "chat_completions"),
    ("jiuwen", "chat_completions"),
    ("jiuwen", "responses"),
])
def test_truncated_chunked_response_is_redacted_failure(saved, monkeypatch, engine, mode):
    class TruncatedResponse(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(b"40\r\nsynthetic-private-response")
            self.wfile.flush()
            self.close_connection = True

        def log_message(self, *args):
            pass

    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setattr(config, "JIUWEN_API_MODE", mode)
    before = saved.read_bytes()
    with HTTPServer(("127.0.0.1", 0), TruncatedResponse) as server:
        server.timeout = 2
        worker = threading.Thread(target=server.handle_request, daemon=True)
        worker.start()
        try:
            result = connection.probe(engine, {
                "base_url": f"http://127.0.0.1:{server.server_port}",
                "api_key": "synthetic-draft-key",
            })
        finally:
            worker.join(timeout=5)
        assert not worker.is_alive()
    assert not result["ok"] and result["category"] == "protocol"
    assert "synthetic-" not in str(result)
    assert saved.read_bytes() == before


@pytest.mark.parametrize("failure", [
    http.client.BadStatusLine("synthetic-private-response"),
    http.client.LineTooLong("synthetic-private-response"),
    http.client.RemoteDisconnected("synthetic-private-response"),
])
def test_http_protocol_errors_are_redacted(saved, monkeypatch, failure):
    opener = Mock()
    opener.open.side_effect = failure
    monkeypatch.setattr(connection.urllib.request, "build_opener", lambda *args: opener)
    result = connection.probe("claude", {})
    assert not result["ok"] and result["category"] == "protocol"
    assert "synthetic-" not in str(result)


@pytest.mark.parametrize("base,path", [
    ("https://gateway.example.com", "/v1/messages"),
    ("https://gateway.example.com/", "/v1/messages"),
    ("https://gateway.example.com/v1", "/v1/v1/messages"),
    ("https://gateway.example.com/v1/", "/v1/v1/messages"),
    ("https://gateway.example.com/proxy", "/proxy/v1/messages"),
])
def test_claude_path_matches_cli(saved, base, path):
    request = connection._request("claude", connection.resolve("claude", {"base_url": base}))
    assert request.full_url == "https://gateway.example.com" + path


@pytest.mark.parametrize("settings", [
    {"env": {"ANTHROPIC_BASE_URL": "https://gateway.example.com"}},
    {"env": {"ANTHROPIC_AUTH_TOKEN": "synthetic-private-key"}},
    {"env": {"ANTHROPIC_MODEL": "synthetic-model"}},
    {"model": "sonnet"},
    {"apiKeyHelper": "synthetic-helper"},
    {"env": []},
    [],
])
def test_cli_only_config_explicitly_unsupported(saved, tmp_path, monkeypatch, settings):
    directory = tmp_path / "cli"
    directory.mkdir()
    path = directory / "settings.json"
    path.write_text(json.dumps(settings))
    before = path.read_bytes(), saved.read_bytes()
    opener = Mock()
    monkeypatch.setattr(connection.urllib.request, "build_opener", opener)
    # Even complete form values must not hide a conflicting CLI configuration.
    result = connection.probe("claude", {"base_url": "https://other.example.com",
                                         "model": "synthetic-model", "api_key": "synthetic-key"})
    assert result["category"] == "unsupported_configuration" and not result["ok"]
    assert "synthetic" not in str(result)
    opener.assert_not_called()
    assert (path.read_bytes(), saved.read_bytes()) == before


def test_unrelated_cli_settings_do_not_block_probe(saved, tmp_path):
    directory = tmp_path / "cli"
    directory.mkdir()
    (directory / "settings.json").write_text(json.dumps({"env": {"EDITOR": "vi"}}))
    assert connection.resolve("claude", {})["model"] == "synthetic-model"


def test_cli_settings_default_home_and_invalid_json(saved, tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    monkeypatch.setattr(connection.Path, "home", lambda: tmp_path)
    directory = tmp_path / ".claude"
    directory.mkdir()
    (directory / "settings.json").write_text('{"env":')
    assert connection.probe("claude", {})["category"] == "unsupported_configuration"


@pytest.mark.parametrize("engine,mode,payload", [
    ("claude", "chat_completions", {
        "stop_reason": "max_tokens", "content": [{"text": "partial"}],
    }),
    ("jiuwen", "chat_completions", {
        "choices": [{"finish_reason": "length", "message": {"content": "partial"}}],
    }),
    ("jiuwen", "responses", {
        "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
        "output": [{"type": "reasoning", "summary": []}],
    }),
])
def test_output_budget_is_not_protocol_failure_or_success(saved, monkeypatch, engine, mode, payload):
    monkeypatch.setattr(config, "JIUWEN_API_MODE", mode)
    opener = Mock()
    opener.open.return_value = io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr(connection.urllib.request, "build_opener", lambda *args: opener)
    result = connection.probe(engine, {})
    assert not result["ok"] and result["category"] == "output_budget"
    assert opener.open.call_count == 1  # No hidden retry or repeated inference.


def test_other_incomplete_reason_is_not_misreported_as_budget(saved, monkeypatch):
    monkeypatch.setattr(config, "JIUWEN_API_MODE", "responses")
    data = {"status": "incomplete", "incomplete_details": {"reason": "content_filter"}}
    assert not connection._budget_exhausted("jiuwen", data)
