from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import SecretStr

from kb_gateway.api.app import create_app
from kb_gateway.auth import KeyRing, parse_keys
from kb_gateway.authz import Authorization
from kb_gateway.config import Settings, parse_backends
from kb_gateway.deps import State
from kb_gateway.registry import Registry

ISSUER = "https://issuer.example.com"
USER = "employee_0001"


@pytest.fixture(scope="module")
def rsa_keys():
    return [rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2)]


class PolicyStub:
    def __init__(self, keys):
        self.keys = keys
        self.key = secrets.token_urlsafe(32)
        self.jwks = [0]
        self.jwks_requests = 0
        self.listed = {"wk_kb1"}
        self.allowed = {"wk_kb1"}
        self.calls = []
        self.fail = None
        self.timeout = None
        self.malformed = None

    async def handle(self, request):
        if request.url.path == "/jwks.json":
            self.jwks_requests += 1
            return httpx.Response(
                200,
                json={
                    "keys": [
                        {
                            **jwt.algorithms.RSAAlgorithm.to_jwk(self.keys[index].public_key(), as_dict=True),
                            "kid": str(index),
                            "alg": "RS256",
                            "use": "sig",
                        }
                        for index in self.jwks
                    ]
                },
            )
        assert request.headers["authorization"] == f"Bearer {self.key}"
        body = json.loads(request.content)
        path = request.url.path.removeprefix("/access/v1/")
        self.calls.append((path, body))
        if path == self.timeout:
            await asyncio.sleep(1)
        if path == self.fail:
            return httpx.Response(503)
        if path == "unauthenticated":
            return httpx.Response(200, json={"recorded": True})
        assert body["subject"] == {"type": "user", "id": USER}
        if path == "search/resource":
            assert body["resource"] == {"type": "kb"}
            return httpx.Response(200, json={"results": [{"type": "kb", "id": kb_id} for kb_id in self.listed]})
        assert path == "evaluations"
        if path == self.malformed:
            return httpx.Response(200, json={"evaluations": [{"decision": "true"}]})
        return httpx.Response(
            200,
            json={
                "evaluations": [{"decision": entry["resource"]["id"] in self.allowed} for entry in body["evaluations"]]
            },
        )

    def evaluated(self):
        return [
            (body["action"]["name"], {entry["resource"]["id"] for entry in body["evaluations"]})
            for path, body in self.calls
            if path == "evaluations"
        ]


@pytest.fixture
def policy(rsa_keys):
    return PolicyStub(rsa_keys)


@pytest.fixture
def gateway(providers, policy, rsa_keys):
    service_key = secrets.token_urlsafe(32)

    def create(mode="enforce", *, register_wk=True, header="X-End-User-Token"):
        configs = parse_backends(
            {
                "backends": [
                    {"id": "kbs", "base_url": "https://kbs.example.com", "default": True},
                    {"id": "wk", "base_url": "https://wk.example.com", "id_prefix": "wk_", "authz": register_wk},
                ]
            }
        )
        transport = httpx.MockTransport(lambda request: providers[request.url.host.split(".")[0]].handle(request))
        authorization = Authorization(
            Settings(
                authz_mode=mode,
                user_token_header=header,
                user_issuer=ISSUER,
                user_jwks_url=f"{ISSUER}/jwks.json",
                authz_timeout=0.2,
                authz_url="https://policy.example.com",
                authz_key=SecretStr(policy.key),
            ),
            httpx.MockTransport(policy.handle),
        )
        ring = KeyRing(parse_keys("service=SERVICE:retrieve,manage,ingest,reprocess", {"SERVICE": service_key}))
        return TestClient(
            create_app(
                State(
                    registry=Registry.from_configs(configs, transport=transport),
                    keys=ring,
                    authz=authorization,
                )
            )
        )

    def headers(*, kid="0", signing_key=0, token_header="X-End-User-Token", with_service=True, **claims):
        token = jwt.encode(
            {
                "iss": ISSUER,
                "aud": "knowledge-scaffold",
                "sub": USER,
                "typ": "access",
                "exp": int(time.time()) + 60,
                **claims,
            },
            rsa_keys[signing_key],
            algorithm="RS256",
            headers={"kid": kid},
        )
        return {**({"Authorization": f"Bearer {service_key}"} if with_service else {}), token_header: f"Bearer {token}"}

    return create, headers


def test_user_token_and_configurable_header(gateway, policy):
    create, headers = gateway
    with create(header="X-Caller-Token") as client:
        for _ in range(2):
            assert client.get("/v1/kbs/wk_kb1", headers=headers(token_header="X-Caller-Token")).status_code == 200
    assert policy.jwks_requests == 1
    assert policy.evaluated() == [("kb.meta", {"wk_kb1"})] * 2


@pytest.mark.parametrize("mode", ["shadow", "enforce"])
@pytest.mark.parametrize(
    "claims",
    [
        {"exp": 1},
        {"signing_key": 1},
        {"aud": "other"},
        {"iss": "https://other.example.org"},
        {"typ": "refresh"},
        {"sub": " "},
        {"kid": "unknown"},
    ],
    ids=["expired", "signature", "audience", "issuer", "refresh", "empty-sub", "unknown-kid"],
)
def test_invalid_user_token_fails_closed_when_enabled(gateway, policy, mode, claims):
    create, headers = gateway
    with create(mode) as client:
        assert client.get("/v1/kbs", headers=headers(**claims)).status_code == 401
    assert not policy.calls


def test_off_mode_ignores_user_token(gateway, policy):
    create, headers = gateway
    policy.allowed.clear()
    policy.listed.clear()
    service_only = {"Authorization": headers()["Authorization"]}
    with create("off") as client:
        for req_headers in [
            {**service_only, "X-End-User-Token": "Bearer not-a-jwt"},
            headers(exp=1),
            headers(),
        ]:
            response = client.get("/v1/kbs", headers=req_headers)
            assert response.status_code == 200
            assert {entry["id"] for entry in response.json()["items"]} == {"kb1", "wk_kb1"}
            assert client.get("/v1/documents/wk_d1", headers=req_headers).status_code == 200
    assert policy.jwks_requests == 0
    assert not policy.calls


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_healthz_reports_authz_mode(gateway, mode):
    create, _ = gateway
    with create(mode) as client:
        body = client.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["authz_mode"] == mode
    assert body["backends"] == {"kbs": "ok", "wk": "ok"}


def test_unknown_kid_refreshes_jwks(gateway, policy):
    create, headers = gateway
    with create() as client:
        assert client.get("/v1/me", headers=headers()).status_code == 200
        policy.jwks = [1]
        assert client.get("/v1/me", headers=headers(kid="1", signing_key=1)).status_code == 200
        assert client.get("/v1/me", headers=headers(kid="1", signing_key=1)).status_code == 200
        assert policy.jwks_requests == 2


def test_user_token_never_replaces_service_key(gateway, policy):
    create, headers = gateway
    with create() as client:
        assert client.get("/v1/kbs", headers=headers(with_service=False)).status_code == 401
    assert policy.jwks_requests == 0 and not policy.calls


@pytest.mark.parametrize(
    "mode, with_user, registered",
    [
        ("off", True, True),
        ("off", False, True),
        ("enforce", True, False),
        ("enforce", False, False),
    ],
)
def test_authz_bypass_preserves_existing_results(gateway, policy, mode, with_user, registered):
    create, headers = gateway
    policy.allowed.clear()
    policy.listed.clear()
    request_headers = headers()
    if not with_user:
        request_headers.pop("X-End-User-Token")
    with create(mode, register_wk=registered) as client:
        assert {entry["id"] for entry in client.get("/v1/kbs", headers=request_headers).json()["items"]} == {
            "kb1",
            "wk_kb1",
        }
        assert client.get("/v1/documents/wk_d1", headers=request_headers).status_code == 200
        result = client.post("/v1/search", headers=request_headers, json={"query": "synthetic"}).json()
    assert {hit["kb_id"] for hit in result["items"]} == {"kb1", "wk_kb1"}
    assert not policy.calls


def test_shadow_reports_removals_without_changing_results(gateway, policy, caplog):
    create, headers = gateway
    policy.allowed.clear()
    policy.listed.clear()
    with create("shadow") as client, caplog.at_level(logging.INFO, logger="kb_gateway.authz"):
        service_only = {"Authorization": headers()["Authorization"]}
        for path, body in [("/v1/kbs", None), ("/v1/search", {"query": "synthetic", "kb_ids": ["wk_kb1"]})]:
            method = "GET" if body is None else "POST"
            expected = client.request(method, path, headers=service_only, json=body)
            actual = client.request(method, path, headers=headers(), json=body)
            assert actual.content == expected.content
    records = [record for record in caplog.records if record.msg == "authz_shadow_filtered"]
    assert {(record.action, record.phase) for record in records} == {
        ("kb.meta", "list"),
        ("kb.retrieve", "scope"),
        ("kb.retrieve", "results"),
    }
    assert all(
        (record.user, record.removed_kb_count, record.removed_kb_ids) == (USER, 1, ["wk_kb1"]) for record in records
    )


def test_shadow_failure_keeps_results(gateway, policy, caplog):
    create, headers = gateway
    policy.fail = "evaluations"
    with create("shadow") as client:
        assert client.get("/v1/documents/wk_d1", headers=headers()).status_code == 200
    assert "authz_shadow_unavailable" in caplog.text


def test_shadow_does_not_replace_native_da_results(gateway, policy, providers, monkeypatch, caplog):
    create, headers = gateway
    wk = providers["wk"]
    wk.features.append("tools.da")
    handle = wk.handle

    def native_search(request):
        response = handle(request)
        if request.url.path == "/v1/tools/kb_search":
            return httpx.Response(200, json=[{"pageId": "wk_d1:L1", "kbId": "wk_kb1", "docId": "wk_d1"}])
        return response

    monkeypatch.setattr(wk, "handle", native_search)
    policy.allowed.clear()
    request_headers = {
        **headers(),
        "X-Session-Id": "session-demo",
        "X-Tenant-Id": "default",
        "X-Request-Id": "request-demo",
        "X-Kb-Scope": "wk_kb1",
    }
    with create("shadow") as client, caplog.at_level(logging.INFO, logger="kb_gateway.authz"):
        result = client.post("/v1/tools/kb_search", headers=request_headers, json={"query": "synthetic"})
    assert result.status_code == 200 and result.json()[0]["docId"] == "wk_d1"
    assert policy.evaluated() == [("kb.retrieve", {"wk_kb1"})]
    assert any(record.msg == "authz_shadow_filtered" and record.phase == "results" for record in caplog.records)


def test_enforce_list_and_intersect_search_scope(gateway, policy, providers):
    create, headers = gateway
    providers["wk"].kbs["wk_kb2"] = {"id": "wk_kb2", "name": "Synthetic Library"}
    policy.listed = {"wk_kb1", "wk_other"}
    with create() as client:
        assert {entry["id"] for entry in client.get("/v1/kbs", headers=headers()).json()["items"]} == {"kb1", "wk_kb1"}
        response = client.post(
            "/v1/search", headers=headers(), json={"query": "synthetic", "kb_ids": ["wk_kb1", "wk_kb2"]}
        )
    assert response.status_code == 200 and response.json()["items"]
    assert [call[2]["body"]["kb_ids"] for call in providers["wk"].calls if call[1] == "/v1/search"] == [["wk_kb1"]]


@pytest.mark.parametrize(
    "path, body, result_key",
    [
        ("/v1/search", {"query": "synthetic"}, "items"),
        ("/v1/grep", {"pattern": "synthetic"}, "matches"),
    ],
)
def test_empty_scope_never_calls_search_backend(gateway, policy, providers, path, body, result_key):
    create, headers = gateway
    policy.listed.clear()
    with create() as client:
        response = client.post(path, headers=headers(), json={**body, "kb_ids": ["wk_kb1"]})
    assert response.status_code == 200 and response.json()[result_key] == []
    assert not any(call[1] == path for call in providers["wk"].calls)
    assert not policy.evaluated()


def test_cached_list_cannot_bypass_fresh_batch_decisions(gateway, policy):
    create, headers = gateway
    body = {"query": "synthetic", "kb_ids": ["wk_kb1"], "include_wiki": False, "trace": True}
    with create() as client:
        assert client.post("/v1/search", headers=headers(), json=body).json()["items"]
        policy.allowed.clear()
        result = client.post("/v1/search", headers=headers(), json=body).json()
    assert result["items"] == [] and "trace" not in result
    assert [path for path, _ in policy.calls].count("search/resource") == 1
    assert policy.evaluated() == [("kb.retrieve", {"wk_kb1"})] * 2


def test_wiki_hit_requires_all_source_libraries(gateway, policy, providers, monkeypatch):
    create, headers = gateway
    wk = providers["wk"]
    wk.docs["wk_d2"] = {"id": "wk_d2", "kb_id": "wk_kb2"}
    handle = wk.handle

    def with_cross_library_wiki(request):
        response = handle(request)
        if request.url.path == "/v1/search":
            data = response.json()
            data["items"][1]["wiki_sources"].append("wk_d2")
            return httpx.Response(200, json=data)
        return response

    monkeypatch.setattr(wk, "handle", with_cross_library_wiki)
    with create() as client:
        payload = {"query": "synthetic", "kb_ids": ["wk_kb1"]}
        assert [
            hit["chunk_type"] for hit in client.post("/v1/search", headers=headers(), json=payload).json()["items"]
        ] == ["text"]
        policy.allowed.add("wk_kb2")
        assert [
            hit["chunk_type"] for hit in client.post("/v1/search", headers=headers(), json=payload).json()["items"]
        ] == ["text", "wiki_page"]
    assert policy.evaluated() == [("kb.retrieve", {"wk_kb1", "wk_kb2"})] * 2


@pytest.mark.parametrize(
    "path, action",
    [
        ("/v1/kbs/wk_kb1", "kb.meta"),
        ("/v1/documents/wk_d1", "kb.view"),
        ("/v1/documents/wk_d1/chunks", "kb.view"),
        ("/v1/documents/wk_d1/content", "kb.view"),
        ("/v1/documents/wk_d1/file", "kb.export"),
    ],
)
def test_denied_metadata_document_and_file_are_404(gateway, policy, providers, path, action):
    create, headers = gateway
    policy.allowed.clear()
    with create() as client:
        assert client.get(path, headers=headers()).status_code == 404
    assert policy.evaluated() == [(action, {"wk_kb1"})]
    if path != "/v1/documents/wk_d1":
        assert not any(call[1] == path for call in providers["wk"].calls)


def test_evidence_uses_retrieve_before_releasing_backend_result(gateway, policy, providers, monkeypatch):
    create, headers = gateway
    wk = providers["wk"]
    wk.features.append("evidence")
    path = "/v1/evidence/wk_d1:paragraph:0"
    handle = wk.handle

    def evidence(request):
        if request.url.path == path:
            return httpx.Response(200, json={"kb_id": "wk_kb1", "text": "synthetic"})
        return handle(request)

    monkeypatch.setattr(wk, "handle", evidence)
    with create() as client:
        assert client.get(path, headers=headers()).json()["text"] == "synthetic"
        policy.allowed.clear()
        assert client.get(path, headers=headers()).status_code == 404
    assert policy.evaluated() == [("kb.retrieve", {"wk_kb1"})] * 2


@pytest.mark.parametrize("mode,with_user,registered", [
    ("off", False, True), ("enforce", False, False), ("enforce", True, False), ("off", True, True),
])
def test_write_authz_bypass(gateway, policy, mode, with_user, registered):
    create, headers = gateway
    policy.allowed.clear()
    request_headers = headers()
    if not with_user:
        request_headers.pop("X-End-User-Token")
    with create(mode, register_wk=registered) as client:
        response = client.post("/v1/documents/wk_d1/reprocess", headers=request_headers)
    assert response.status_code == 200 and not policy.calls


@pytest.mark.parametrize("method,path,action,feature", [
    ("PATCH", "/v1/kbs/wk_kb1", "kb.configure", "kbs.write"),
    ("POST", "/v1/kbs/wk_kb1/profile/generate", "kb.configure", "profile"),
    ("DELETE", "/v1/kbs/wk_kb1", "kb.delete", "kbs.write"),
    ("POST", "/v1/kbs/wk_kb1/reprocess", "kb.write", "kbs.reprocess"),
    ("POST", "/v1/kbs/wk_kb1/documents", "kb.write", "ingest.file"),
    ("POST", "/v1/kbs/wk_kb1/documents/text", "kb.write", "ingest.text"),
    ("POST", "/v1/kbs/wk_kb1/documents/url", "kb.write", "ingest.url"),
    ("DELETE", "/v1/kbs/wk_kb1/folders?path=demo", "kb.write", "folders.delete"),
    ("POST", "/v1/documents/wk_d1/reprocess", "kb.write", "documents.reprocess"),
    ("POST", "/v1/documents/wk_d1/cancel", "kb.write", "documents.cancel"),
    ("DELETE", "/v1/documents/wk_d1", "kb.write", "documents.delete"),
    ("POST", "/v1/documents/wk_d1/questions/regenerate", "kb.write", "questions"),
    ("PUT", "/v1/chunks/wk_c1/questions", "kb.write", "questions"),
    ("POST", "/v1/kbs/wk_kb1/actions/demo", "kb.write", "actions"),
    ("POST", "/v1/documents/wk_d1/actions/demo", "kb.write", "actions"),
    ("POST", "/v1/jobs/wk_job/cancel", "kb.write", "jobs"),
    ("PUT", "/v1/kbs/wk_kb1/wiki/page", "kb.write", "wiki.write"),
])
def test_write_authorizes_before_forwarding(gateway, policy, providers, monkeypatch, method, path, action, feature):
    create, headers = gateway
    backend = providers["wk"]
    handle = backend.handle
    forwarded = []

    def provider(request):
        if request.url.path == "/v1/capabilities":
            data = handle(request).json()
            data["features"].append(feature)
            data["actions"] = [{"id": "demo", "scope": scope} for scope in ("kb", "document")]
            return httpx.Response(200, json=data)
        if request.method == method and request.url.path == path.partition("?")[0]:
            forwarded.append(request.method)
            return httpx.Response(200, json={"id": "wk_result"})
        if request.url.path in {"/v1/chunks/wk_c1", "/v1/jobs/wk_job"}:
            return httpx.Response(200, json={"doc_id": "wk_d1"})
        return handle(request)

    monkeypatch.setattr(backend, "handle", provider)
    args = {"files": {"file": ("demo.txt", b"synthetic")}} if path.endswith("/documents") else {"json": {}}
    with create() as client:
        assert client.request(method, path, headers=headers(), **args).is_success
        policy.allowed.clear()
        assert client.request(method, path, headers=headers(), **args).status_code == 404
    assert forwarded == [method]
    assert policy.evaluated() == [(action, {"wk_kb1"})] * 2


def test_upload_sessions_recheck_write_access(gateway, policy, providers):
    create, headers = gateway
    body = {"kb_id": "wk_kb1", "file_name": "demo.txt", "file_size": 9}
    begin = "/v1/uploads"
    part = "/v1/uploads/wk_up1/parts/0"
    complete = "/v1/uploads/wk_up1/complete"
    with create() as client:
        assert client.post(complete, headers=headers()).status_code == 404
        policy.allowed.clear()
        assert client.post(begin, headers=headers(), json=body).status_code == 404
        assert not providers["wk"].uploads
        policy.allowed.add("wk_kb1")
        assert client.post(begin, headers=headers(), json=body).status_code == 201
        policy.allowed.clear()
        assert client.put(part, headers=headers(), content=b"synthetic").status_code == 404
        assert client.post(complete, headers=headers()).status_code == 404
        policy.allowed.add("wk_kb1")
        assert client.put(part, headers=headers(), content=b"synthetic").status_code == 200
        assert client.post(complete, headers=headers()).status_code == 201


@pytest.mark.parametrize("mode,status", [("enforce", 403), ("shadow", 201)])
def test_create_on_protected_backend(gateway, policy, mode, status, caplog):
    create, headers = gateway
    with caplog.at_level(logging.INFO), create(mode) as client:
        response = client.post("/v1/kbs", headers=headers(), json={"backend": "wk", "name": "synthetic"})
    assert response.status_code == status
    if mode == "enforce":
        assert response.json()["error"]["code"] == "create_in_backend_ui"
    else:
        assert any(getattr(record, "action", None) == "create_in_backend_ui" for record in caplog.records)
    assert not policy.calls


def test_shadow_write_denial_forwards_and_logs(gateway, policy, caplog):
    create, headers = gateway
    policy.allowed.clear()
    with create("shadow") as client, caplog.at_level(logging.INFO):
        assert client.post("/v1/documents/wk_d1/reprocess", headers=headers()).is_success
    assert policy.evaluated() == [("kb.write", {"wk_kb1"})]
    assert any(record.message == "authz_shadow_filtered" and record.phase == "write" for record in caplog.records)


def test_write_context_failures_and_missing_document(gateway, policy):
    create, headers = gateway
    path = "/v1/documents/wk_d1/reprocess"
    request_headers = headers() | {"X-Request-ID": "write-demo"}
    policy.fail = "evaluations"
    with create() as client:
        assert client.post(path, headers=request_headers).status_code == 503
        assert client.post("/v1/documents/wk_missing/reprocess", headers=request_headers).status_code == 404
    with create("shadow") as client:
        assert client.post(path, headers=request_headers).is_success
    assert [body["context"] for _, body in policy.calls] == [
        {"request_id": "write-demo", "operation": "rest:reprocess_doc", "client": "service", "mode": mode}
        for mode in ("enforce", "shadow")
    ]


def test_da_reprocess_authorization(gateway, policy, providers, monkeypatch):
    create, headers = gateway
    request_headers = headers() | {"X-Session-ID": "session-demo", "X-Tenant-ID": "tenant-demo",
                                   "X-KB-Scope": "wk_kb1"}
    backend = providers["wk"]
    handle = backend.handle
    forwarded = []

    def provider(request):
        if request.url.path == "/v1/tools/reprocess_document":
            forwarded.append(request.method)
            return httpx.Response(200, json={"status": "queued"})
        return handle(request)

    monkeypatch.setattr(backend, "handle", provider)
    with create() as client:
        path = "/v1/tools/reprocess_document"
        response = client.post(path, headers=request_headers, json={"docId": "wk_d1"})
        assert response.is_success and response.json()["status"] == "queued"
        policy.allowed.clear()
        assert client.post(path, headers=request_headers, json={"docId": "wk_d1"}).status_code == 404
    assert len(forwarded) <= 1
    assert policy.evaluated() == [("kb.write", {"wk_kb1"})] * 2


@pytest.mark.parametrize(
    "failure, path",
    [
        ("fail", "search/resource"),
        ("fail", "evaluations"),
        ("timeout", "evaluations"),
        ("malformed", "evaluations"),
    ],
)
def test_authz_failure_is_http_503(gateway, policy, failure, path):
    create, headers = gateway
    setattr(policy, failure, path)
    with create() as client:
        response = client.post("/v1/search", headers=headers(), json={"query": "synthetic", "kb_ids": ["wk_kb1"]})
    assert response.status_code == 503
    assert response.json()["error"] == {"code": "authz_unavailable", "message": "权限服务不可用"}


def _mcp(client, headers, tool, **arguments):
    return client.post(
        "/mcp/",
        headers={**headers, "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
    )


@pytest.mark.parametrize("mode", ["shadow", "enforce"])
def test_request_id_and_access_context(gateway, policy, mode):
    create, headers = gateway
    with create(mode) as client:
        rest = client.post("/v1/search", headers=headers(), json={"query": "synthetic", "kb_ids": ["wk_kb1"]})
        assert rest.status_code == 200
        rest_id = rest.headers["X-Request-Id"]
        assert re.fullmatch(r"[0-9a-f]{32}", rest_id)
        assert [path for path, _ in policy.calls] == ["search/resource", "evaluations"]
        assert all(body["context"] == {
            "request_id": rest_id, "operation": "rest:search", "mode": mode, "client": "service",
        } for _, body in policy.calls)
        policy.calls.clear()

        mcp_headers = {**headers(), "X-KB-Scope": "wk_kb1", "X-Request-Id": "demo-mcp:1"}
        mcp = _mcp(client, mcp_headers, "search_knowledge", query="synthetic")
        assert mcp.status_code == 200 and mcp.headers["X-Request-Id"] == "demo-mcp:1"
        assert [path for path, _ in policy.calls] == ["evaluations"]
        assert policy.calls[0][1]["context"] == {
            "request_id": "demo-mcp:1", "operation": "mcp:search_knowledge", "mode": mode, "client": "service",
        }
        policy.calls.clear()

        da = client.post("/v1/tools/kb_search", json={"query": "synthetic"}, headers={
            **headers(), "X-Session-Id": "session-demo", "X-Tenant-Id": "default", "X-KB-Scope": "wk_kb1",
            "X-Request-Id": "bad request id",
        })
        assert da.status_code == 200
        da_id = da.headers["X-Request-Id"]
        assert re.fullmatch(r"[0-9a-f]{32}", da_id) and da_id != rest_id
        assert policy.calls and all(body["context"] == {
            "request_id": da_id, "operation": "da:kb_search", "mode": mode, "client": "service",
        } for _, body in policy.calls)

        denied = client.get("/v1/kbs", headers={"X-Request-Id": "demo-error"})
        assert denied.status_code == 401 and denied.headers["X-Request-Id"] == "demo-error"
        oversized = client.get("/missing", headers={"X-Request-Id": "a" * 129})
        assert oversized.status_code == 404 and re.fullmatch(r"[0-9a-f]{32}", oversized.headers["X-Request-Id"])


def test_request_id_on_unhandled_error(gateway):
    create, _ = gateway
    client = create()
    client._transport.raise_server_exceptions = False

    @client.app.get("/error-demo")
    async def fail():
        raise RuntimeError("synthetic failure")

    with client:
        response = client.get("/error-demo", headers={"X-Request-Id": "demo-internal-error"})
    assert response.status_code == 500
    assert response.headers["X-Request-Id"] == "demo-internal-error"


def test_mcp_token_scope_filter_and_http_errors(gateway, policy):
    create, headers = gateway
    with create() as client:
        request_headers = {**headers(), "X-KB-Scope": "wk_kb1"}
        result = _mcp(client, request_headers, "search_knowledge", query="synthetic")
        assert result.status_code == 200 and "wk_d1" in result.text
        policy.allowed.clear()
        denied = _mcp(client, request_headers, "read_document", doc_id="wk_d1")
        assert denied.status_code == 404 and "资源不存在" in denied.text
        policy.fail = "evaluations"
        unavailable = _mcp(client, request_headers, "search_knowledge", query="synthetic")
        assert unavailable.status_code == 503 and "权限服务不可用" in unavailable.text


def test_da_search_checks_protected_scope_and_native_does_not_bypass(gateway, policy, providers):
    create, headers = gateway
    providers["wk"].features.append("tools.da")
    providers["wk"].kbs["wk_kb2"] = {"id": "wk_kb2", "name": "Synthetic Library"}
    request_headers = {
        **headers(),
        "X-Session-Id": "session-demo",
        "X-Tenant-Id": "default",
        "X-Request-Id": "request-demo",
        "X-Kb-Scope": "wk_kb1,wk_kb2",
    }
    with create() as client:
        result = client.post("/v1/tools/kb_search", headers=request_headers, json={"query": "synthetic"})
        assert result.status_code == 200 and {hit["kbId"] for hit in result.json()} == {"wk_kb1"}
        policy.allowed.clear()
        assert client.post("/v1/tools/expand", headers=request_headers, json={"docId": "wk_d1"}).status_code == 404
        policy.fail = "evaluations"
        assert client.post("/v1/tools/doc_grep", headers=request_headers, json={"pattern": "每"}).status_code == 503
    assert [meta["body"]["kb_ids"] for _, path, meta in providers["wk"].calls if path == "/v1/search"] == [["wk_kb1"]]
    assert not any(path.startswith("/v1/tools/") for _, path, _ in providers["wk"].calls)


def _service_only(headers):
    return {"Authorization": headers()["Authorization"]}


def _unauthenticated_calls(policy):
    return [body for path, body in policy.calls if path == "unauthenticated"]


@pytest.mark.parametrize(
    "method, path, body, expected_action, expected_resource",
    [
        ("GET", "/v1/kbs/wk_kb1", None, "kb.meta", {"type": "kb", "id": "wk_kb1"}),
        ("GET", "/v1/kbs/wk_missing", None, "kb.meta", {"type": "kb", "id": "wk_missing"}),
        ("GET", "/v1/documents/wk_d1", None, "kb.view", None),
        ("GET", "/v1/documents/wk_missing", None, "kb.view", None),
        ("GET", "/v1/documents/wk_d1/chunks", None, "kb.view", None),
        ("GET", "/v1/documents/wk_d1/content", None, "kb.view", None),
        ("GET", "/v1/documents/wk_d1/file", None, "kb.export", None),
        ("POST", "/v1/kbs", {"backend": "wk", "name": "synthetic"}, "kb.create", None),
        ("PATCH", "/v1/kbs/wk_kb1", {"name": "changed"}, "kb.configure", {"type": "kb", "id": "wk_kb1"}),
        ("DELETE", "/v1/kbs/wk_kb1", None, "kb.delete", {"type": "kb", "id": "wk_kb1"}),
        ("POST", "/v1/documents/wk_d1/reprocess", None, "kb.write", None),
        ("DELETE", "/v1/documents/wk_d1", None, "kb.write", None),
        ("PUT", "/v1/chunks/wk_c1/questions", {"questions": []}, "kb.write", None),
        ("POST", "/v1/uploads", {"kb_id": "wk_kb1", "file_name": "demo.txt", "file_size": 9}, "kb.write",
         {"type": "kb", "id": "wk_kb1"}),
        ("POST", "/v1/uploads/wk_up1/complete", None, "kb.write", None),
        ("GET", "/v1/jobs/wk_job", None, "kb.view", None),
        ("POST", "/v1/jobs/wk_job/cancel", None, "kb.write", None),
        ("GET", "/v1/evidence/wk_d1:paragraph:0", None, "kb.retrieve", None),
        ("POST", "/v1/search", {"query": "synthetic", "kb_ids": ["wk_kb1"]}, "kb.retrieve",
         {"type": "kb", "id": "wk_kb1"}),
        ("POST", "/v1/search", {"query": "synthetic", "kb_ids": ["kb1", "wk_kb1"]}, "kb.retrieve",
         {"type": "kb", "id": "wk_kb1"}),
        ("POST", "/v1/grep", {"pattern": "每", "kb_ids": ["wk_kb1"]}, "kb.retrieve",
         {"type": "kb", "id": "wk_kb1"}),
    ],
)
def test_enforce_missing_user_token_rejects_protected_targets_and_records_once(
    gateway, policy, providers, method, path, body, expected_action, expected_resource
):
    create, headers = gateway
    request_headers = {**_service_only(headers), "X-Request-Id": "unauth-single"}
    with create("enforce") as client:
        providers["wk"].calls.clear()
        response = client.request(method, path, headers=request_headers, json=body)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "end_user_token_required"
    assert not providers["wk"].calls
    recorded = _unauthenticated_calls(policy)
    assert len(recorded) == 1
    assert recorded[0]["action"] == {"name": expected_action}
    assert recorded[0].get("resource") == expected_resource
    assert recorded[0]["context"]["request_id"] == "unauth-single"
    assert recorded[0]["context"]["mode"] == "enforce"
    assert recorded[0]["context"]["client"] == "service"


def test_enforce_missing_user_token_aggregate_endpoints_omit_protected_backend(gateway, policy, providers):
    create, headers = gateway
    request_headers = {**_service_only(headers), "X-Request-Id": "unauth-agg"}
    with create("enforce") as client:
        providers["wk"].calls.clear()
        listed = client.get("/v1/kbs", headers=request_headers)
        assert listed.status_code == 200
        body = listed.json()
        assert {entry["id"] for entry in body["items"]} == {"kb1"}
        assert len(body["unavailable_backends"]) == 1
        unavail = body["unavailable_backends"][0]
        assert unavail["id"] == "wk"
        assert unavail["code"] == "end_user_token_required"
        assert unavail["knowledge_bases"] == []
        assert len(_unauthenticated_calls(policy)) == 1
        assert _unauthenticated_calls(policy)[0]["action"] == {"name": "kb.meta"}
        policy.calls.clear()

        searched = client.post("/v1/search", headers=request_headers, json={"query": "synthetic"})
        assert searched.status_code == 200
        search_body = searched.json()
        assert {hit["kb_id"] for hit in search_body["items"]} == {"kb1"}
        assert len(search_body["failed_backends"]) == 1
        assert search_body["failed_backends"][0]["id"] == "wk"
        assert search_body["failed_backends"][0]["code"] == "end_user_token_required"
        assert len(_unauthenticated_calls(policy)) == 1
        assert _unauthenticated_calls(policy)[0]["action"] == {"name": "kb.retrieve"}
        policy.calls.clear()

        grepped = client.post("/v1/grep", headers=request_headers, json={"pattern": "每"})
        assert grepped.status_code == 200
        grep_body = grepped.json()
        assert all(match["kb_id"] == "kb1" for match in grep_body["matches"])
        assert len(grep_body["failed_backends"]) == 1
        assert grep_body["failed_backends"][0]["id"] == "wk"
        assert grep_body["failed_backends"][0]["code"] == "end_user_token_required"
        assert len(_unauthenticated_calls(policy)) == 1
        assert not providers["wk"].calls


def test_enforce_missing_user_token_mcp_and_da(gateway, policy, providers):
    create, headers = gateway
    service_headers = _service_only(headers)
    with create("enforce") as client:
        providers["wk"].calls.clear()
        listed = _mcp(client, service_headers, "list_knowledge_bases")
        assert listed.status_code == 200
        assert "end_user_token_required" in listed.text
        assert "wk_kb1" not in listed.text
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        unscoped_search = _mcp(client, service_headers, "search_knowledge", query="synthetic")
        assert unscoped_search.status_code == 200
        assert "wk_d1" not in unscoped_search.text
        assert "用户令牌" in unscoped_search.text
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        scoped_search = _mcp(client, service_headers, "search_knowledge", query="synthetic", kb_ids=["wk_kb1"])
        assert scoped_search.status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        read_doc = _mcp(client, service_headers, "read_document", doc_id="wk_d1")
        assert read_doc.status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        read_missing = _mcp(client, service_headers, "read_document", doc_id="wk_missing")
        assert read_missing.status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        da_headers = {
            **service_headers,
            "X-Session-Id": "session-demo",
            "X-Tenant-Id": "default",
            "X-Request-Id": "da-unauth",
            "X-Kb-Scope": "wk_kb1",
        }
        assert client.post("/v1/tools/kb_search", headers=da_headers, json={"query": "synthetic"}).status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        assert client.post("/v1/tools/expand", headers=da_headers, json={"docId": "wk_d1"}).status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        assert client.post("/v1/tools/doc_grep", headers=da_headers, json={"pattern": "每"}).status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        assert client.post("/v1/tools/wiki_browse", headers=da_headers, json={"kbId": "wk_kb1"}).status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        assert client.post("/v1/tools/wiki_browse", headers=da_headers, json={"pageId": "wk_d1:L1"}).status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        assert client.post(
            "/v1/tools/reprocess_document", headers=da_headers, json={"docId": "wk_d1"}
        ).status_code == 401
        assert len(_unauthenticated_calls(policy)) == 1
        assert not providers["wk"].calls


def test_shadow_missing_user_token_allows_and_records_once_per_request(gateway, policy):
    create, headers = gateway
    request_headers = {**_service_only(headers), "X-Request-Id": "shadow-unauth"}
    with create("shadow") as client:
        listed = client.get("/v1/kbs", headers=request_headers)
        assert listed.status_code == 200
        assert {entry["id"] for entry in listed.json()["items"]} == {"kb1", "wk_kb1"}
        assert len(_unauthenticated_calls(policy)) == 1
        assert _unauthenticated_calls(policy)[0]["context"]["mode"] == "shadow"
        policy.calls.clear()

        doc = client.get("/v1/documents/wk_d1", headers=request_headers)
        assert doc.status_code == 200
        assert len(_unauthenticated_calls(policy)) == 1
        policy.calls.clear()

        searched = client.post("/v1/search", headers=request_headers, json={"query": "synthetic", "kb_ids": ["wk_kb1"]})
        assert searched.status_code == 200
        assert {hit["kb_id"] for hit in searched.json()["items"]} == {"wk_kb1"}
        assert len(_unauthenticated_calls(policy)) == 1


def test_missing_user_token_on_unprotected_backend_or_off_mode_makes_no_authz_calls(gateway, policy):
    create, headers = gateway
    service_headers = _service_only(headers)
    with create("enforce") as client:
        assert client.get("/v1/kbs/kb1", headers=service_headers).status_code == 200
        assert client.get("/v1/documents/d1", headers=service_headers).status_code == 200
        assert client.post("/v1/search", headers=service_headers, json={"query": "synthetic", "kb_ids": ["kb1"]}).status_code == 200
        assert client.post("/v1/kbs", headers=service_headers, json={"backend": "kbs", "name": "synthetic"}).status_code == 201
    assert not policy.calls

    with create("off") as client:
        assert client.get("/v1/kbs", headers=service_headers).status_code == 200
        assert client.get("/v1/documents/wk_d1", headers=service_headers).status_code == 200
        assert client.post("/v1/search", headers=service_headers, json={"query": "synthetic", "kb_ids": ["wk_kb1"]}).status_code == 200
    assert not policy.calls


@pytest.mark.parametrize("mode, expected_status", [("enforce", 401), ("shadow", 200)])
def test_unauthenticated_record_failure_does_not_mask_decision(gateway, policy, caplog, mode, expected_status):
    create, headers = gateway
    policy.fail = "unauthenticated"
    service_headers = _service_only(headers)
    with create(mode) as client, caplog.at_level(logging.WARNING, logger="kb_gateway.authz"):
        response = client.get("/v1/documents/wk_d1", headers=service_headers)
    assert response.status_code == expected_status
    if mode == "enforce":
        assert response.json()["error"]["code"] == "end_user_token_required"
    assert any(record.msg == "authz_unauthenticated_record_failed" for record in caplog.records)



def test_metadata_cache_rechecks_policy_and_skips_protected_sources_without_identity(gateway, policy, providers):
    create, headers = gateway
    with create() as client:
        def visible(request_headers):
            response = client.get("/v1/kbs", headers=request_headers)
            assert response.status_code == 200
            return {item["id"] for item in response.json()["items"]}

        identity = headers()
        assert visible(identity) == {"kb1", "wk_kb1"}
        policy.allowed.clear()
        assert visible(identity) == {"kb1"}
        policy.allowed.add("wk_kb1")
        assert visible({"Authorization": identity["Authorization"]}) == {"kb1"}
        assert visible(identity) == {"kb1", "wk_kb1"}
        assert len([call for call in providers["wk"].calls if call[1] == "/v1/kbs"]) == 1
        assert len(policy.evaluated()) == 3
