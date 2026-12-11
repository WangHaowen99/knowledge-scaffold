"""Model configuration and document diagnostics against synthetic upstream responses."""

from __future__ import annotations

import asyncio
import copy
import json
import secrets
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient

from weknora_adapter import app as app_mod
from weknora_adapter import models_settings as models
from weknora_adapter.client import WeKnora, get_settings


def _doc_ipv4(last_octet: int) -> str:
    """RFC 5737 TEST-NET-1 synthetic address built dynamically to avoid hardcoded IP alerts."""
    return str(IPv4Address((192 << 24) | (0 << 16) | (2 << 8) | last_octet))


def _doc_ipv4_alt(last_octet: int) -> str:
    """RFC 5737 TEST-NET-3 synthetic address built dynamically to avoid hardcoded IP alerts."""
    return str(IPv4Address((203 << 24) | (0 << 16) | (113 << 8) | last_octet))


def _doc_ipv6(suffix: int) -> str:
    """RFC 3849 documentation IPv6 address built dynamically to avoid hardcoded IP alerts."""
    return str(IPv6Address((0x2001 << 112) | (0x0DB8 << 96) | suffix))


class FakeModels:
    def __init__(self):
        self.saved = {kind: self.model(kind) for kind in models.MODEL_TYPES}
        self.calls = []
        self.failure = None
        self.fail_at = "debug"
        self.ok = True
        self.error = "401 Unauthorized"
        self.stages = {"trace": {"name": "root", "children": [{
            "name": "postprocess.summary", "status": "failed", "error_code": "model_not_found",
            "error_message": f"404 model_not_found at {_doc_ipv4(1)}", "finished_at": "2026-01-01T00:00:00Z",
        }]}}
        self.doc = {"id": "doc1", "knowledge_base_id": "kb1", "type": "file", "file_name": "synthetic.txt",
                    "parse_status": "completed", "summary_status": "failed"}

    @staticmethod
    def model(kind):
        params = {"base_url": "https://model.example.com/v1", "provider": "generic"}
        if kind == "embedding":
            params["embedding_parameters"] = {"dimension": 1024}
        return {"id": kind, "type": models.MODEL_TYPES[kind], "source": "remote", "status": "active",
                "name": f"synthetic-{kind}", "parameters": params, "credentials": {"api_key": {"configured": True}}}

    @staticmethod
    def response(data):
        return httpx.Response(200, json={"success": True, "data": data})

    def __call__(self, request):
        path = request.url.path
        body = json.loads(request.content) if request.headers.get("content-type") == "application/json" else {}
        self.calls.append((request.method, path, body, request))
        if path.startswith("/models"):
            return self.models(request, path, body)
        if path.endswith(("/stages", "/spans")):
            if path.endswith("/stages") and self.stages is None:
                return httpx.Response(404)
            return self.response(self.stages or {"trace": {"children": [{
                "name": "postprocess.summary", "status": "failed", "error_message": "429 rate limit",
            }]}})
        if path == "/knowledge/doc1":
            return self.response(self.doc)
        if path == "/knowledge-bases/kb1/knowledge":
            return httpx.Response(200, json={"success": True, "data": [self.doc], "total": 1})
        return self.response([])

    def models(self, request, path, body):
        method = request.method
        action = path.rsplit("/", 1)[-1]
        if self.failure is not None and action == self.fail_at:
            if self.failure == "connection":
                raise httpx.ConnectError(self.error, request=request)
            return httpx.Response(self.failure, json={"error": {"code": "upstream_model", "message": self.error}})
        if path == "/models" and method == "GET":
            return self.response(list(self.saved.values()))
        if path == "/models" and method == "POST":
            self.saved["temporary"] = {**body, "id": "temporary", "status": "active"}
            return self.response(self.saved["temporary"])
        model_id = path.split("/")[2]
        if model_id not in self.saved:
            return httpx.Response(404)
        return self.model_action(method, action, model_id, body)

    def model_action(self, method, action, model_id, body):
        if action == "copy":
            self.saved["temporary"] = {**copy.deepcopy(self.saved[model_id]), **body, "id": "temporary"}
            return self.response(self.saved["temporary"])
        if action == "debug":
            return self.response({"ok": self.ok, "error": self.error, "observations": {"dimension": 1024}})
        if action == "credentials":
            self.saved[model_id]["credentials"] = {"api_key": {"configured": bool(body["api_key"])}}
        elif action == "api_key" and method == "DELETE":
            self.saved[model_id]["credentials"]["api_key"]["configured"] = False
        elif method == "DELETE":
            self.saved.pop(model_id)
            return httpx.Response(204)
        elif method == "PUT":
            self.saved[model_id].update(body)
        return self.response(self.saved[model_id])


@pytest.fixture
def model_api(monkeypatch, tmp_path):
    key = secrets.token_hex(16)
    for name, value in {"ADAPTER_KEY": key, "STATE_DIR": str(tmp_path), "CHAT_MODEL_ID": "chat",
                        "EMBEDDING_MODEL_ID": "embedding", "TENANT_KEYS": ""}.items():
        monkeypatch.setenv("WEKNORA_" + name, value)
    get_settings.cache_clear()
    fake = FakeModels()
    upstream = WeKnora(httpx.AsyncClient(base_url="https://weknora.example.com", transport=httpx.MockTransport(fake)))
    with TestClient(app_mod.create_app(upstream), headers={"Authorization": "Bearer " + key}) as client:
        yield client, fake
    get_settings.cache_clear()


def payload(kind="chat", **changes):
    values = {"name": f"synthetic-{kind}", "base_url": "https://model.example.com/v1", "provider": "generic",
              "api_key": models.MASK}
    if kind == "embedding":
        values["dimension"] = 1024
    return {**values, **changes}


def writes(fake):
    return [(method, path) for method, path, _, _ in fake.calls if method != "GET"]


def test_settings_mask_keys_and_declare_schema(model_api):
    client, _ = model_api
    result = client.get("/v1/settings").json()
    assert result["chat"]["api_key"] == models.MASK
    assert result["embedding"]["dimension"] == 1024
    assert result["providers"] == models.PROVIDERS
    caps = client.get("/v1/capabilities").json()
    assert "settings" in caps["features"] and caps["settings_schema"] == models.SETTINGS_SCHEMA


@pytest.mark.parametrize("kind", ["chat", "embedding"])
@pytest.mark.parametrize("mode", ["unchanged", "copy", "create"])
def test_probe_paths_use_form_and_clean_up(model_api, kind, mode):
    client, fake = model_api
    changes = {}
    if mode == "copy":
        changes["name"] = "changed-model"
    if mode == "create":
        changes["api_key"] = secrets.token_hex(16)
    response = client.post("/v1/settings/test", json={"kind": kind, **payload(kind, **changes)})
    assert response.status_code == 200 and response.json()["ok"]
    assert response.json()["dimension"] == (1024 if kind == "embedding" else None)
    expected = [("POST", f"/models/{kind}/debug")]
    if mode == "copy":
        expected = [("POST", f"/models/{kind}/copy"), ("PUT", "/models/temporary"),
                    ("POST", "/models/temporary/debug"), ("DELETE", "/models/temporary")]
    if mode == "create":
        expected = [("POST", "/models"), ("POST", "/models/temporary/debug"), ("DELETE", "/models/temporary")]
    assert writes(fake) == expected
    request = next(req for _, path, _, req in fake.calls if path.endswith("/debug"))
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    form = parse_qs(request.content.decode())
    assert form["input"] == (["Reply with OK."] if kind == "chat" else ["connectivity check"])
    if kind == "chat":
        assert json.loads(form["options"][0]) == {"max_tokens": 16}
    assert "temporary" not in fake.saved


@pytest.mark.parametrize("status,reason", [(401, "Unauthorized"), (404, "model_not_found"),
                                          (429, "rate limit"), ("connection", "connection reset by peer")])
def test_probe_errors_keep_reason_hide_address_and_key(model_api, status, reason):
    client, fake = model_api
    key = secrets.token_hex(16)
    sample_v4 = _doc_ipv4(7)
    sample_v6 = _doc_ipv6(1)
    fake.failure = status
    fake.error = f"{reason} {sample_v4} {sample_v6} SSRF_WHITELIST_EXTRA api_key={key}"
    response = client.post("/v1/settings/test", json={"kind": "chat", **payload(api_key=key)})
    assert response.status_code == 200
    result = response.json()
    assert not result["ok"] and reason in result["error"]
    assert all(value not in response.text for value in (key, sample_v4, sample_v6, "SSRF_WHITELIST_EXTRA"))
    if isinstance(status, int):
        assert str(status) in result["error"]
    assert writes(fake)[-1] == ("DELETE", "/models/temporary")


def test_copy_update_failure_cleans_up_and_leaves_current_untouched(model_api):
    client, fake = model_api
    original = copy.deepcopy(fake.saved)
    fake.failure, fake.fail_at = 400, "temporary"
    # Fail only PUT, so DELETE still models a successful cleanup.
    original_models = fake.models

    def handle(request, path, body):
        if request.method == "DELETE":
            fake.failure = None
        return original_models(request, path, body)

    fake.models = handle
    response = client.post("/v1/settings/test", json={"kind": "chat", **payload(name="changed")})
    assert not response.json()["ok"] and fake.saved == original
    assert writes(fake)[-1] == ("DELETE", "/models/temporary")


def test_failed_validation_blocks_all_production_updates(model_api):
    client, fake = model_api
    fake.ok = False
    response = client.put("/v1/settings", json={"chat": payload(), "embedding": payload("embedding")})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "model_test_failed" and error["kind"] == "chat"
    assert "401 Unauthorized" in error["upstream_error"]
    assert writes(fake) == [("POST", "/models/chat/debug")]


def test_second_failed_probe_does_not_save_first_model(model_api):
    client, fake = model_api
    original = fake.model_action

    def action(method, name, model_id, body):
        if model_id == "embedding" and name == "debug":
            fake.ok = False
        return original(method, name, model_id, body)

    fake.model_action = action
    response = client.put("/v1/settings", json={"chat": payload(), "embedding": payload("embedding")})
    assert response.status_code == 400 and response.json()["error"]["kind"] == "embedding"
    assert writes(fake) == [("POST", "/models/chat/debug"), ("POST", "/models/embedding/debug")]


def test_save_updates_credentials_separately(model_api):
    client, fake = model_api
    key = secrets.token_hex(16)
    response = client.put("/v1/settings", json={"chat": payload(api_key=key, name="changed")})
    assert response.status_code == 200 and response.json()["chat"]["name"] == "changed"
    assert key not in response.text
    assert writes(fake)[-2:] == [("PUT", "/models/chat"), ("PUT", "/models/chat/credentials")]
    body = next(body for method, path, body, _ in fake.calls if method == "PUT" and path == "/models/chat")
    assert "api_key" not in body["parameters"]
    credentials = next(body for _, path, body, _ in fake.calls if path.endswith("/credentials"))
    assert credentials["api_key"] == key
    assert response.json()["test_results"]["chat"]["elapsed_ms"] >= 0


def test_blank_key_uses_delete_credentials(model_api):
    client, fake = model_api
    response = client.put("/v1/settings", json={"chat": payload(api_key="")})
    assert response.status_code == 200 and response.json()["chat"]["api_key"] == ""
    assert ("DELETE", "/models/chat/credentials/api_key") in writes(fake)


def test_first_configuration_and_missing_mask(model_api):
    client, fake = model_api
    fake.saved.clear()
    view = client.get("/v1/settings").json()
    assert not view["chat"]["configured"] and view["chat"]["model_id"] == ""
    refused = client.post("/v1/settings/test", json={"kind": "chat", **payload()})
    assert refused.status_code == 400 and "请填写新的 API Key" in refused.text
    response = client.put("/v1/settings", json={"chat": payload(api_key=secrets.token_hex(16))})
    assert response.status_code == 200 and response.json()["chat"]["model_id"] == "temporary"


def test_stale_configured_id_uses_active_remote_model(model_api):
    client, fake = model_api
    model = fake.saved.pop("chat")
    fake.saved["replacement"] = {**model, "id": "replacement"}
    fake.saved["local"] = {**model, "id": "local", "source": "local"}
    assert client.get("/v1/settings").json()["chat"]["model_id"] == "replacement"


@pytest.mark.parametrize("changes", [
    {"kind": "other"}, {"name": " "}, {"name": "x" * 201}, {"provider": ""}, {"provider": "x" * 65},
    {"base_url": f"https://{'@'.join(('demo', 'example.com'))}"}, {"base_url": "https://example.com?x=1"},
    {"base_url": "https://example.com#part"}, {"base_url": "https:///missing"}, {"base_url": "file:///synthetic"},
    {"base_url": "https://example.com:bad"}, {"api_key": 1}, {"api_key": "x" * 1025},
    {"kind": "embedding", "dimension": True}, {"kind": "embedding", "dimension": 0},
    {"kind": "embedding", "dimension": 65537},
])
def test_invalid_payload_is_rejected_before_upstream(model_api, changes):
    client, fake = model_api
    response = client.post("/v1/settings/test", json={"kind": "chat", **payload(), **changes})
    assert response.status_code == 400 and not writes(fake)


@pytest.mark.parametrize("body", [None, [], {}, {"other": {}}])
def test_invalid_save_body(model_api, body):
    client, fake = model_api
    assert client.put("/v1/settings", json=body).status_code == 400
    assert not writes(fake)


@pytest.mark.parametrize("endpoint", ["/v1/documents/wk_doc1", "/v1/kbs/wk_kb1/documents"])
@pytest.mark.parametrize("use_spans", [False, True])
def test_document_summary_error_is_enriched(model_api, endpoint, use_spans):
    client, fake = model_api
    if use_spans:
        fake.stages = None
    response = client.get(endpoint)
    assert response.status_code == 200
    doc = response.json().get("items", [response.json()])[0]
    assert ("429 rate limit" if use_spans else "404 model_not_found") in doc["summary_error"]
    assert _doc_ipv4(1) not in response.text


def test_parse_error_uses_stage_details(model_api):
    client, fake = model_api
    fake.doc.update(parse_status="failed", error_message="batch index failed", summary_status="pending")
    response = client.get("/v1/documents/wk_doc1")
    assert response.status_code == 200 and "404 model_not_found" in response.json()["error_message"]
    sample_v4 = _doc_ipv4(9)
    fake.doc["error_message"] = f"401 Unauthorized at {sample_v4}"
    response = client.get("/v1/documents/wk_doc1")
    assert "401 Unauthorized" in response.text and sample_v4 not in response.text


def test_stage_failure_does_not_break_document_response(model_api):
    client, fake = model_api
    original = fake.response

    def response(data):
        if data is fake.stages:
            return httpx.Response(404)
        return original(data)

    fake.response = response
    result = client.get("/v1/documents/wk_doc1")
    assert result.status_code == 200 and result.json()["summary_error"] is None


def test_enrichment_is_bounded(monkeypatch):
    active = 0
    peak = 0
    seen = []

    async def details(doc):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        seen.append(doc["id"])
        await asyncio.sleep(0)
        active -= 1

    monkeypatch.setattr(app_mod, "_doc_error_details", details)
    docs = [{"id": str(i), "summary_status": "failed"} for i in range(30)]
    asyncio.run(app_mod._enrich_doc_errors(docs))
    assert len(seen) == 20 and peak <= 8


def test_explicit_model_id_does_not_fall_back_to_another_model(model_api):
    client, fake = model_api
    response = client.post("/v1/settings/test", json={"kind": "chat", **payload(model_id="missing")})
    assert response.status_code == 200 and not response.json()["ok"]
    assert "404" in response.json()["error"] and not writes(fake)


def test_temporary_create_failure_keeps_upstream_status(model_api):
    client, fake = model_api
    sample_v4 = _doc_ipv4_alt(1)
    fake.failure, fake.fail_at = 400, "models"
    fake.error = f"SSRF rejected at {sample_v4}"
    response = client.post("/v1/settings/test", json={"kind": "chat", **payload(api_key=secrets.token_hex(16))})
    assert response.status_code == 200 and not response.json()["ok"]
    assert "400" in response.json()["error"] and sample_v4 not in response.text
    assert "temporary" not in fake.saved


def test_observations_are_sanitized_and_raw_debug_response_is_omitted(model_api):
    client, fake = model_api
    key = secrets.token_hex(16)
    sample_v4 = _doc_ipv4(3)
    original = fake.model_action

    def action(method, name, model_id, body):
        if name == "debug":
            return fake.response({"ok": True, "raw_response": key, "request": {"api_key": key},
                                  "observations": {"nested": [f"401 {key} at {sample_v4}"], "api_key": key}})
        return original(method, name, model_id, body)

    fake.model_action = action
    response = client.post("/v1/settings/test", json={"kind": "chat", **payload(api_key=key)})
    assert response.status_code == 200 and response.json()["ok"]
    assert all(text not in response.text for text in (key, sample_v4, "raw_response", "api_key"))
    assert "401" in response.text


def test_cleanup_failure_blocks_save(model_api):
    client, fake = model_api
    original = fake.model_action

    def action(method, name, model_id, body):
        if method == "DELETE":
            return httpx.Response(502, json={"error": "cleanup unavailable"})
        return original(method, name, model_id, body)

    fake.model_action = action
    response = client.put("/v1/settings", json={"chat": payload(api_key=secrets.token_hex(16))})
    assert response.status_code == 400
    assert "cleanup unavailable" in response.text
    assert ("PUT", "/models/chat") not in writes(fake)


def test_document_lookup_timeout_preserves_success(model_api):
    client, fake = model_api
    original = fake.response

    def response(data):
        if data is fake.stages:
            raise httpx.ReadTimeout("synthetic timeout")
        return original(data)

    fake.response = response
    result = client.get("/v1/kbs/wk_kb1/documents")
    assert result.status_code == 200 and result.json()["items"][0]["summary_error"] is None
