"""Synthetic model settings and identities. No real provider calls."""

import json
import secrets
from ipaddress import IPv4Address, IPv6Address

import httpx
import pytest
from pydantic import SecretStr

from test_enterprise import API, TARGET, Services


MASK = "*" * 6
ROOT = f"{API}/weknora-settings"
CHAT = dict(name="chat", base_url="https://service.example.net/v1", provider="generic", api_key="", model_id="a")
EMBED = dict(CHAT, name="embedding", dimension=1024, api_key=MASK, model_id="b")
TEST = dict(EMBED, kind="embedding")
PUT = dict(chat=CHAT, embedding=EMBED)
ACTIONS = {"get": {}, "test": TEST, "put": PUT}
RESULT = dict(ok=True, kind="embedding", dimension=1024, elapsed_ms=10, observations={"dimension": 1024}, error=None)


class ModelServices(Services):
    def __init__(self):
        super().__init__()
        self.settings.weknora_adapter_url = "https://adapter.example.org/"
        self.settings.weknora_adapter_key = SecretStr(secrets.token_urlsafe())
        self.settings.weknora_adapter_admin_key = SecretStr(secrets.token_urlsafe())
        self.access["role_ids"] = ["platform_admin"]
        self.overview.update(scope="platform", enabled_backends=["weknora"])
        self.adapter_calls = []

    def handle(self, req):
        if req.url.host != "adapter.example.org":
            return super().handle(req)
        path = req.url.path
        assert secrets.compare_digest(req.headers["authorization"],
                                      f"Bearer {self.settings.weknora_adapter_key.get_secret_value()}")
        assert "cookie" not in req.headers and "x-operator" not in req.headers
        assert req.extensions["timeout"]["read"] >= 120
        self.adapter_calls.append((req.method, path, json.loads(req.content) if req.content else {}))
        if path in self.failures:
            return super().handle(req)
        if req.method == "POST":
            return httpx.Response(200, json=RESULT)
        view = dict(chat=dict(CHAT, configured=True), embedding=dict(EMBED, configured=True), providers=["generic"])
        if req.method == "PUT":
            view["test_results"] = {"embedding": RESULT}
        return httpx.Response(200, json=view)


def test_model_visibility_before_and_after_tenant_selection():
    svc = ModelServices()
    with svc.client() as client:
        def enabled(body):
            return client.post(f"{API}/overview", json=body).json()["weknora_settings_enabled"]

        assert enabled(TARGET) and enabled({})
        svc.overview["tenants"] = []
        assert enabled({})
        svc.overview["enabled_backends"] = ["dap"]
        assert not enabled({})
        svc.overview["enabled_backends"] = []
        assert enabled({})
        svc.settings.weknora_adapter_key = SecretStr("")
        assert not enabled({})


@pytest.mark.parametrize("action", ACTIONS)
def test_platform_proxy_and_denials(action):
    svc = ModelServices()
    url, body = f"{ROOT}/{action}", ACTIONS[action]
    with svc.client() as client:
        result = client.post(url, json=body)
        assert result.status_code == 200
        if action == "test":
            assert result.json() == RESULT
        else:
            assert result.json()["embedding"]["api_key"] == "******"
            if action == "put":
                assert result.json()["test_results"]["embedding"] == RESULT
        method = {"get": "GET", "put": "PUT", "test": "POST"}[action]
        path = "/v1/settings/test" if action == "test" else "/v1/settings"
        assert svc.adapter_calls == [(method, path, body)]
        svc.access["role_ids"] = []
        for scope in ("tenant", "space"):
            svc.overview.update(scope=scope, weknora_settings_enabled=True)
            assert not client.post(f"{API}/overview", json=TARGET).json()["weknora_settings_enabled"]
            assert client.post(url, json=body).status_code == 403
        svc.access["role_ids"] = ["platform_admin"]
        svc.settings.weknora_adapter_key = SecretStr("")
        assert client.post(url, json=body).status_code == 503
        assert len(svc.adapter_calls) == 1
    svc.settings.enterprise = False
    with svc.client() as client:
        assert client.post(url, json=body).status_code == 404


@pytest.mark.parametrize("action,body", [
    ("put", {}), ("put", {"chat": None}), ("put", dict(chat=EMBED)), ("put", dict(embedding=CHAT)),
    ("put", dict(PUT, tenant_id="tenant_a")), ("put", dict(chat=dict(CHAT, extra=True))),
    ("test", dict(TEST, kind="other")), ("test", dict(TEST, dimension=True)), ("test", dict(TEST, dimension=65537)),
    ("test", dict(TEST, dimension=0)), ("test", dict(TEST, kind="chat")), ("test", dict(TEST, provider=" ")),
    ("test", dict(TEST, base_url="https://example.com/?q=1")), ("test", dict(TEST, api_key=123)),
])
def test_invalid_model_parameters(action, body):
    svc = ModelServices()
    with svc.client() as client:
        assert client.post(f"{ROOT}/{action}", json=body).status_code == 422
        assert not svc.adapter_calls


def test_probe_and_save_error_redaction(caplog):
    svc = ModelServices()
    key = secrets.token_urlsafe()
    detail = f"模型不可用 {key}"
    probe = dict(RESULT, ok=False, error=detail, observations={"api_key": key, "reason": detail})
    svc.failures["/v1/settings/test"] = httpx.Response(200, json=probe)
    error = dict(code="model_test_failed", kind="chat", message=detail, upstream_error=detail, extra=key)
    svc.failures["/v1/settings"] = httpx.Response(400, json={"error": error})
    with svc.client() as client:
        response = client.post(f"{ROOT}/test", json=dict(TEST, api_key=key))
        assert key not in response.text and not response.json()["ok"]
        response = client.post(f"{ROOT}/put", json=dict(chat=dict(CHAT, api_key=key)))
        assert response.status_code == 400
        assert key not in response.text and key not in caplog.text
        assert response.json()["detail"] == "模型不可用 ******"
        assert response.json()["error"] == dict(code="model_test_failed", kind="chat",
                                                message="模型不可用 ******", upstream_error="模型不可用 ******")
        bad_body = {"error": {"code": "bad_request", "message": "参数无效"}}
        svc.failures["/v1/settings"] = httpx.Response(400, json=bad_body)
        assert client.post(f"{ROOT}/put", json=PUT).json()["error"]["message"] == "参数无效"


@pytest.mark.parametrize("failure,status", [(httpx.ReadTimeout(""), 504), (httpx.ConnectError(""), 502),
                                             (httpx.Response(200, json={}), 502)])
def test_unavailable_models(failure, status):
    svc = ModelServices()
    svc.failures["/v1/settings"] = failure
    with svc.client() as client:
        assert client.post(f"{ROOT}/get", json={}).status_code == status


def test_model_view_masks_keys_and_drops_extra_fields():
    svc = ModelServices()
    key = secrets.token_urlsafe()
    view = dict(chat=dict(CHAT, configured=True, api_key=key, extra=key),
                embedding=dict(EMBED, configured=True), providers=["generic"], extra=key)
    svc.failures["/v1/settings"] = httpx.Response(200, json=view)
    with svc.client() as client:
        response = client.post(f"{ROOT}/get", json={})
        assert key not in response.text
        assert response.json()["chat"]["api_key"] == "******"
        svc.settings.weknora_adapter_url = " "
        assert client.post(f"{ROOT}/get", json={}).status_code == 503


@pytest.mark.parametrize("status", [500, 502, 503])
@pytest.mark.parametrize("action", ACTIONS)
def test_proxy_preserves_sanitized_upstream_reason(status, action):
    svc = ModelServices()
    # Synthetic documentation addresses (RFC 5737 and RFC 3849).
    ipv4 = str(IPv4Address((192 << 24) | (2 << 8) | 7))
    ipv6 = str(IPv6Address((0x2001 << 112) | (0x0DB8 << 96) | 7))
    adapter_key = svc.settings.weknora_adapter_key.get_secret_value()
    key = secrets.token_urlsafe()
    bodies = {"get": {}, "test": dict(TEST, api_key=key), "put": dict(embedding=dict(EMBED, api_key=key))}
    reason = "502 upstream: invalid embedding dimension"
    echoed = f"{adapter_key} {key if action != 'get' else ''} {ipv4}:8443 [{ipv6}]:8080"
    error = dict(code="backend_error", kind="embedding", message=f"{reason} {echoed}",
                 upstream_error=f"{reason} {echoed}", extra=key)
    path = "/v1/settings/test" if action == "test" else "/v1/settings"
    svc.failures[path] = httpx.Response(status, json={"error": error})
    with svc.client() as client:
        response = client.post(f"{ROOT}/{action}", json=bodies.get(action))
    assert response.status_code == 502
    result = response.json()
    assert result["detail"].startswith("WeKnora 模型服务异常：" + reason)
    assert result["error"]["code"] == "backend_error" and result["error"]["kind"] == "embedding"
    assert reason in result["error"]["message"] and reason in result["error"]["upstream_error"]
    assert all(item not in response.text for item in (key, adapter_key, ipv4, ipv6, "8080", "8443"))


@pytest.mark.parametrize("status,body,expected", [
    (422, {"detail": "invalid dimension"}, 422), (400, {"error": "invalid dimension"}, 400),
    (504, {"error": {"upstream_error": "invalid dimension"}}, 504),
    (418, {"detail": "invalid dimension"}, 502),
])
def test_proxy_accepts_alternate_error_shapes(status, body, expected):
    svc = ModelServices()
    svc.failures["/v1/settings"] = httpx.Response(status, json=body)
    with svc.client() as client:
        response = client.post(f"{ROOT}/get", json={})
    assert response.status_code == expected
    assert "invalid dimension" in response.json()["detail"]
    assert response.json()["error"]["message"] == "invalid dimension"


def test_proxy_bounds_and_scrubs_every_error_field():
    svc = ModelServices()
    key = secrets.token_urlsafe()
    value = f"invalid_api_key {key}\n" + "x" * 500
    error = dict.fromkeys(("code", "kind", "message", "upstream_error"), value)
    svc.failures["/v1/settings/test"] = httpx.Response(503, json={"error": error})
    with svc.client() as client:
        response = client.post(f"{ROOT}/test", json=dict(TEST, api_key=key))
    assert response.status_code == 502 and key not in response.text
    result = response.json()
    assert result["error"]["code"] == "backend_error"
    assert all(len(item) <= 400 and "\n" not in item for item in (result["detail"], *result["error"].values()))


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("synthetic"), httpx.Response(502), httpx.Response(503, text="<html>synthetic</html>"),
    httpx.Response(500, json={"error": {"code": "backend_error"}}),
])
def test_proxy_unavailable_without_reason(failure):
    svc = ModelServices()
    svc.failures["/v1/settings"] = failure
    with svc.client() as client:
        response = client.post(f"{ROOT}/get", json={})
    assert response.status_code == 502
    assert response.json()["detail"] == "WeKnora 模型服务暂时不可用。"
    assert response.json()["error"] == {"code": "service_unavailable", "message": response.json()["detail"]}
