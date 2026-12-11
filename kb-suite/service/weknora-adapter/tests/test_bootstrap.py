# Tests intentionally inspect internal state and error paths.
# pylint: disable=protected-access
"""deploy/compose/weknora/bootstrap.py against a fake WeKnora (synthetic data)."""

from __future__ import annotations

import importlib.util
import json
import secrets
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "deploy" / "compose" / "weknora" / "bootstrap.py"
FAKE_SECRET = secrets.token_hex(8)
ENV = {"WEKNORA_ADMIN_EMAIL": "owner@example.com", "WEKNORA_ADMIN_PASSWORD": FAKE_SECRET,
       "KBS_LLM_BASE_URL": "https://llm.example.com/v1", "KBS_LLM_API_KEY": FAKE_SECRET}


@pytest.fixture(scope="module")
def bootstrap():
    spec = importlib.util.spec_from_file_location("weknora_bootstrap", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeWeKnora:
    def __init__(self) -> None:
        self.keys: dict[int, str] = {}
        self.models: list[dict] = []
        self.fail_embedding = False
        self.next_id = 1

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path == "/health":
            return httpx.Response(200)
        if path == "/api/v1/auth/login":
            return httpx.Response(200, json={"token": "t", "active_tenant": {"id": 7}})
        if path == "/api/v1/tenants/7/api-keys" and method == "GET":
            return httpx.Response(200, json={"data": [{"id": i, "name": n} for i, n in self.keys.items()]})
        if path == "/api/v1/tenants/7/api-keys" and method == "POST":
            self.next_id += 1
            self.keys[self.next_id] = body["name"]
            return httpx.Response(201, json={"data": {"id": self.next_id, "token": f"key-{self.next_id}"}})
        if path.startswith("/api/v1/tenants/7/api-keys/") and method == "DELETE":
            self.keys.pop(int(path.rsplit("/", 1)[1]))
            return httpx.Response(200, json={"success": True})
        if path == "/api/v1/models" and method == "GET":
            return httpx.Response(200, json={"data": self.models})
        if path == "/api/v1/models" and method == "POST":
            if body["type"] == "Embedding" and self.fail_embedding:
                return httpx.Response(400, json={"error": "bad model"})
            self.models.append({"id": f"m{len(self.models)}", "name": body["name"], "type": body["type"]})
            return httpx.Response(201, json={"data": self.models[-1]})
        return httpx.Response(404)


def _run(bootstrap, fake: FakeWeKnora, out: Path) -> int:
    with httpx.Client(base_url="https://weknora.example.com", transport=httpx.MockTransport(fake)) as client:
        return bootstrap.run(client, out, ENV)


def test_partial_failure_leaves_no_orphan_key(bootstrap, tmp_path):
    out, fake = tmp_path / "weknora.env", FakeWeKnora()
    fake.fail_embedding = True
    with pytest.raises(httpx.HTTPStatusError):
        _run(bootstrap, fake, out)
    # the key and the chat model reached the env file before the failure
    first = bootstrap._env_file(out)
    assert set(first) == {"WEKNORA_API_KEY", "WEKNORA_CHAT_MODEL_ID"} and len(fake.keys) == 1
    fake.fail_embedding = False
    assert _run(bootstrap, fake, out) == 1
    values = bootstrap._env_file(out)
    assert values["WEKNORA_API_KEY"] == first["WEKNORA_API_KEY"] and len(fake.keys) == 1
    assert len(fake.models) == 2 and out.stat().st_mode & 0o777 == 0o600
    assert _run(bootstrap, fake, out) == 0


def test_unrecorded_key_is_revoked_before_a_new_one(bootstrap, tmp_path):
    fake = FakeWeKnora()
    fake.keys = {1: "kb-gateway", 5: "someone-else"}
    _run(bootstrap, fake, tmp_path / "weknora.env")
    assert sorted(fake.keys.values()) == ["kb-gateway", "someone-else"] and 1 not in fake.keys


def test_weknora_url_is_required(bootstrap, monkeypatch, tmp_path):
    monkeypatch.delenv("WEKNORA_URL", raising=False)
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(bootstrap.BootstrapError, match="WEKNORA_URL"):
        bootstrap.main(["bootstrap.py", str(tmp_path / "weknora.env")])


@pytest.mark.parametrize("prefix,kind,default_name", [
    ("CHAT", "KnowledgeQA", "qwen-plus"), ("EMBED", "Embedding", "text-embedding-v4"),
])
@pytest.mark.parametrize("url_set,key_set", [(True, True), (True, False), (False, True), (False, False)])
def test_model_config_independent_fallbacks(bootstrap, caplog, prefix, kind, default_name, url_set, key_set):
    independent_key = secrets.token_hex(16)
    env = {**ENV, f"WEKNORA_{prefix}_BASE_URL": " https://model.example.net/v1/// " if url_set else "  ",
           f"WEKNORA_{prefix}_API_KEY": independent_key if key_set else "  ",
           f"WEKNORA_{prefix}_PROVIDER": "openai", "WEKNORA_EMBED_DIM": "2048"}
    with caplog.at_level("INFO", logger="weknora-bootstrap"):
        result = bootstrap._model_config(env, prefix, kind, default_name)
    assert result["name"] == default_name and result["parameters"]["provider"] == "openai"
    expected_url = "https://model.example.net/v1" if url_set else ENV["KBS_LLM_BASE_URL"]
    assert result["parameters"]["base_url"] == expected_url
    assert result["parameters"]["api_key"] == (independent_key if key_set else FAKE_SECRET)
    if kind == "Embedding":
        assert result["parameters"]["embedding_parameters"]["dimension"] == 2048
    assert independent_key not in caplog.text and FAKE_SECRET not in caplog.text
    source = f"WEKNORA_{prefix}_BASE_URL" if url_set else "KBS_LLM_BASE_URL(fallback)"
    assert f"base_url_source={source}" in caplog.text


def test_run_registers_distinct_model_configs(bootstrap, tmp_path):
    fake = FakeWeKnora()
    registered = []

    def handler(request):
        if request.method == "POST" and request.url.path == "/api/v1/models":
            registered.append(json.loads(request.content))
        return fake(request)

    env = {**ENV, "WEKNORA_CHAT_MODEL": "synthetic-chat", "WEKNORA_EMBED_MODEL": "synthetic-embedding",
           "WEKNORA_CHAT_BASE_URL": "https://chat.example.com/v1", "WEKNORA_CHAT_API_KEY": secrets.token_hex(16),
           "WEKNORA_EMBED_BASE_URL": "https://embed.example.net/v1", "WEKNORA_EMBED_API_KEY": secrets.token_hex(16),
           "WEKNORA_CHAT_PROVIDER": "openai", "WEKNORA_EMBED_PROVIDER": "dashscope", "WEKNORA_EMBED_DIM": "512"}
    with httpx.Client(base_url="https://weknora.example.com", transport=httpx.MockTransport(handler)) as client:
        bootstrap.run(client, tmp_path / "weknora.env", env)
    chat, embedding = registered
    assert chat["name"] == "synthetic-chat" and embedding["name"] == "synthetic-embedding"
    assert chat["parameters"]["base_url"] == env["WEKNORA_CHAT_BASE_URL"]
    assert embedding["parameters"]["base_url"] == env["WEKNORA_EMBED_BASE_URL"]
    assert chat["parameters"]["api_key"] == env["WEKNORA_CHAT_API_KEY"]
    assert embedding["parameters"]["api_key"] == env["WEKNORA_EMBED_API_KEY"]
    assert embedding["parameters"]["embedding_parameters"]["dimension"] == 512


def test_blank_optional_model_values_use_defaults(bootstrap):
    env = {**ENV, "WEKNORA_CHAT_MODEL": " ", "WEKNORA_CHAT_PROVIDER": " ", "WEKNORA_EMBED_DIM": " "}
    chat = bootstrap._model_config(env, "CHAT", "KnowledgeQA", "qwen-plus")
    embed = bootstrap._model_config(env, "EMBED", "Embedding", "text-embedding-v4")
    assert chat["name"] == "qwen-plus" and chat["parameters"]["provider"] == "generic"
    assert embed["parameters"]["embedding_parameters"]["dimension"] == 1024
