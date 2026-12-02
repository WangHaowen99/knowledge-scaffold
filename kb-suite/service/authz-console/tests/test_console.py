from __future__ import annotations

import base64
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from authz_console.app import create_app
from authz_console.config import Settings

CONSOLE_HEADERS = {"X-Console-Request": "1"}
EDITOR_PASS = secrets.token_hex(8)
VIEWER_PASS = secrets.token_hex(8)
WRONG_PASS = secrets.token_hex(8)


def _fake_jwt(sub: str, exp: int) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps({"sub": sub, "exp": exp, "typ": "access"}).encode()).decode().rstrip("=")
    return f"{header}.{payload}.sig"


class UpstreamStub:
    def __init__(self) -> None:
        self.gateway_key = "gw-secret-key-example"
        self.authz_access_key = "az-access-secret-example"
        self.authz_admin_key = "az-admin-secret-example"
        self.adapter_key = "adapter-secret-example"
        self.gw_mode = "shadow"
        self.users = {
            "u_editor": EDITOR_PASS,
            "u_viewer": VIEWER_PASS,
        }
        self.kbs = [
            {"id": "kbs_1", "name": "内置库", "backend": {"id": "kbs", "label": "kb-service"}},
            {"id": "wk_alpha", "name": "示例库 A", "backend": {"id": "weknora", "label": "WeKnora"}},
            {"id": "wk_beta", "name": "示例库 B", "backend": {"id": "weknora", "label": "WeKnora"}},
        ]
        self.write_upload_status = 201
        self.write_upload_error: dict[str, Any] | None = None
        self.write_delete_status = 204
        self.write_delete_error: dict[str, Any] | None = None
        self.decisions: dict[tuple[str, str, str], bool] = {
            ("u_editor", "wk_alpha", "kb.view"): True,
            ("u_editor", "wk_alpha", "kb.retrieve"): True,
            ("u_editor", "wk_alpha", "kb.export"): True,
            ("u_editor", "wk_alpha", "kb.write"): True,
            ("u_editor", "wk_alpha", "kb.configure"): False,
            ("u_editor", "wk_alpha", "kb.delete"): False,
            ("u_editor", "wk_beta", "kb.view"): True,
            ("u_editor", "wk_beta", "kb.retrieve"): True,
            ("u_viewer", "wk_alpha", "kb.view"): True,
        }
        self.gateway_calls: list[tuple[str, str, dict[str, str]]] = []
        self.access_log_queries: list[dict[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path

        if host == "auth.example.com":
            if path == "/token" and request.method == "POST":
                form = dict(httpx.QueryParams(request.content.decode("utf-8")))
                username = form.get("username", "")
                password = form.get("password", "")
                if self.users.get(username) == password:
                    exp = int(time.time()) + 900
                    return httpx.Response(
                        200,
                        json={
                            "access_token": _fake_jwt(username, exp),
                            "token_type": "Bearer",
                            "expires_in": 900,
                        },
                    )
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "bad credentials"})
            return httpx.Response(404)

        if host == "gateway.example.com":
            if path == "/healthz":
                return httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "version": "0.1.0",
                        "authz_mode": self.gw_mode,
                        "backends": {"kbs": "ok", "weknora": "ok"},
                    },
                )
            assert request.headers.get("authorization") == f"Bearer {self.gateway_key}"
            self.gateway_calls.append((request.method, path, dict(request.headers)))
            user_header = request.headers.get("x-end-user-token")
            if path == "/v1/backends":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {"id": "kbs", "label": "kb-service", "type": "kbs", "healthy": True, "error": None},
                            {"id": "weknora", "label": "WeKnora", "type": "weknora", "healthy": True, "error": None},
                        ]
                    },
                )
            if path == "/v1/kbs":
                if self.gw_mode == "enforce" and not user_header:
                    return httpx.Response(
                        200,
                        json={
                            "items": [kb for kb in self.kbs if kb["backend"]["id"] != "weknora"],
                            "unavailable_backends": [
                                {"id": "weknora", "code": "end_user_token_required", "error": "需要用户令牌"}
                            ],
                        },
                    )
                return httpx.Response(200, json={"items": self.kbs, "unavailable_backends": []})
            if path == "/v1/kbs/wk_alpha":
                return httpx.Response(200, json={"id": "wk_alpha", "name": "示例库 A"})
            if path == "/v1/kbs/wk_alpha/documents":
                return httpx.Response(200, json={"items": [{"id": "wk_doc1", "title": "示例文档"}]})
            if path == "/v1/search" and request.method == "POST":
                body = json.loads(request.content)
                return httpx.Response(200, json={"query": body["query"], "items": [{"kb_id": "wk_alpha", "score": 0.9}]})
            if path == "/v1/kbs/wk_alpha/documents/text" and request.method == "POST":
                if self.write_upload_status >= 400:
                    return httpx.Response(self.write_upload_status, json=self.write_upload_error or {"error": {"code": "not_found", "message": "无权"}})
                return httpx.Response(201, json={"id": "wk_tmp_doc", "title": "temp"})
            if path == "/v1/documents/wk_tmp_doc" and request.method == "DELETE":
                if self.write_delete_status >= 400:
                    return httpx.Response(self.write_delete_status, json=self.write_delete_error or {"error": {"code": "authz_unavailable", "message": "服务异常"}})
                return httpx.Response(204)
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "not found"}})

        if host == "authz.example.com":
            if path == "/healthz":
                return httpx.Response(200, json={"status": "ok"})
            if path == "/access/v1/evaluations" and request.method == "POST":
                assert request.headers.get("authorization") == f"Bearer {self.authz_access_key}"
                body = json.loads(request.content)
                user_id = body["subject"]["id"]
                out = []
                for ev in body["evaluations"]:
                    allowed = self.decisions.get((user_id, ev["resource"]["id"], ev["action"]["name"]), False)
                    out.append({"decision": allowed})
                return httpx.Response(200, json={"evaluations": out})
            if path == "/admin/v1/access-log" and request.method == "GET":
                assert request.headers.get("authorization") == f"Bearer {self.authz_admin_key}"
                self.access_log_queries.append(dict(request.url.params))
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": 1,
                                "created_at": "2026-12-01T10:00:00Z",
                                "caller": "gateway",
                                "subject_type": "user",
                                "subject_id": "u_editor",
                                "action": "kb.view",
                                "endpoint": "evaluations",
                                "resource_type": "kb",
                                "resource_id": "wk_alpha",
                                "decision": True,
                                "operation": "rest:get_doc",
                                "mode": "shadow",
                            },
                            {
                                "id": 2,
                                "created_at": "2026-12-01T10:01:02.123456Z",
                                "caller": "gateway",
                                "subject_type": "user",
                                "subject_id": "u_editor",
                                "action": "kb.retrieve",
                                "endpoint": "search",
                                "resource_type": "kb",
                                "resource_id": None,
                                "decision": None,
                                "result_count": 0,
                                "operation": "rest:search",
                                "mode": "shadow",
                            },
                        ],
                        "next_cursor": None,
                    },
                )
            return httpx.Response(404)

        if host == "adapter.example.com":
            if path == "/v1/authz-sync/status":
                assert request.headers.get("authorization") == f"Bearer {self.adapter_key}"
                return httpx.Response(
                    200,
                    json={
                        "enabled": True,
                        "latest": {
                            "finished_at": "2026-12-01T10:00:00Z",
                            "error": None,
                            "comparison": {"total": 10, "matched": 10, "differences": 0},
                        },
                    },
                )
            return httpx.Response(404)

        return httpx.Response(404)


@pytest.fixture
def fixture_files(tmp_path: Path):
    backends_yaml = tmp_path / "backends.yaml"
    backends_yaml.write_text(
        """backends:
  - id: kbs
    label: kb-service
    base_url: http://kbs-api:8080
    credential_env: KBS_PLUGIN_KEY
  - id: weknora
    label: WeKnora
    base_url: http://weknora-adapter:8080
    credential_env: KBGW_WEKNORA_ADAPTER_KEY
    id_prefix: wk_
    authz: true
""",
        encoding="utf-8",
    )
    presets_json = tmp_path / "presets.json"
    presets_json.write_text(
        json.dumps(
            [
                {"username": "u_editor", "password": EDITOR_PASS, "label": "示例编辑"},
                {"username": "u_viewer", "password": VIEWER_PASS, "label": "示例访客"},
            ]
        ),
        encoding="utf-8",
    )
    os.chmod(presets_json, 0o600)
    return backends_yaml, presets_json


def _make_client(
    stub: UpstreamStub,
    backends_yaml: Path | None,
    presets_json: Path | None,
    *,
    minimal: bool = False,
    static_dir: Path | None = None,
):
    if minimal:
        settings = Settings(
            gateway_url="https://gateway.example.com",
            gateway_key=SecretStr(stub.gateway_key),
            allowed_hosts="testserver,localhost,127.0.0.1",
            static_dir=str(static_dir) if static_dir else "",
        )
    else:
        settings = Settings(
            auth_server_url="https://auth.example.com",
            gateway_url="https://gateway.example.com",
            gateway_key=SecretStr(stub.gateway_key),
            authz_url="https://authz.example.com",
            authz_access_key=SecretStr(stub.authz_access_key),
            authz_admin_key=SecretStr(stub.authz_admin_key),
            weknora_adapter_url="https://adapter.example.com",
            weknora_adapter_key=SecretStr(stub.adapter_key),
            backends_file=str(backends_yaml) if backends_yaml else "",
            preset_accounts_file=str(presets_json) if presets_json else "",
            allowed_hosts="testserver,localhost,127.0.0.1",
            static_dir=str(static_dir) if static_dir else "",
        )
    app = create_app(settings=settings, transport=httpx.MockTransport(stub.handle))
    return TestClient(app)


def test_login_switch_and_anonymous_identity(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        # Initial anonymous identity
        ident = client.get("/api/identity").json()
        assert ident["current"]["mode"] == "anonymous"
        assert len(ident["presets"]) == 2
        assert EDITOR_PASS not in json.dumps(ident)

        # Login with preset account
        res = client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"preset": "u_editor"})
        assert res.status_code == 200
        body = res.json()
        assert body["current"]["username"] == "u_editor"
        assert body["current"]["expires_at"] is not None
        assert "access_token" not in json.dumps(body)

        # Switch to manual login
        res2 = client.post(
            "/api/identity/login",
            headers=CONSOLE_HEADERS,
            json={"username": "u_viewer", "password": VIEWER_PASS},
        )
        assert res2.status_code == 200
        assert res2.json()["current"]["username"] == "u_viewer"

        # Wrong password does not leak upstream details
        bad = client.post(
            "/api/identity/login",
            headers=CONSOLE_HEADERS,
            json={"username": "u_viewer", "password": WRONG_PASS},
        )
        assert bad.status_code == 401
        assert "bad credentials" not in bad.text

        # Switch to anonymous (no user token)
        anon = client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"anonymous": True})
        assert anon.status_code == 200
        assert anon.json()["current"]["mode"] == "anonymous"

        # Subsequent gateway call has no X-End-User-Token
        stub.gateway_calls.clear()
        client.get("/api/backends")
        assert stub.gateway_calls
        assert "x-end-user-token" not in {k.lower() for k in stub.gateway_calls[-1][2]}


def test_backends_list_authz_flag_and_matrix(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"preset": "u_editor"})

        backends = client.get("/api/backends").json()["items"]
        by_id = {b["id"]: b for b in backends}
        assert by_id["weknora"]["authz"] is True
        assert by_id["kbs"]["authz"] is False

        # authz: true backend gets 6-action matrix
        wk = client.get("/api/backends/weknora/overview").json()
        assert wk["authz"] is True
        assert len(wk["matrix"]["actions"]) == 6
        rows = {r["kb_id"]: r["decisions"] for r in wk["matrix"]["rows"]}
        assert rows["wk_alpha"]["kb.view"] is True
        assert rows["wk_alpha"]["kb.write"] is True
        assert rows["wk_alpha"]["kb.delete"] is False
        assert rows["wk_beta"]["kb.write"] is False

        # authz: false backend shows non-authz note
        kbs = client.get("/api/backends/kbs/overview").json()
        assert kbs["authz"] is False
        assert "没有接入用户权限" in kbs["matrix"]["note"]
        assert kbs["matrix"]["rows"] == []


def test_write_test_two_steps_and_failure_display(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"preset": "u_editor"})

        # Must confirm
        unconfirmed = client.post("/api/kbs/wk_alpha/write-test", headers=CONSOLE_HEADERS, json={"confirm": False})
        assert unconfirmed.status_code == 400

        # Both upload and delete succeed
        ok = client.post("/api/kbs/wk_alpha/write-test", headers=CONSOLE_HEADERS, json={"confirm": True}).json()
        assert ok["upload"]["status"] == 201
        assert ok["doc_id"] == "wk_tmp_doc"
        assert ok["delete"]["status"] == 204
        assert ok["delete"]["ok"] is True

        # Upload fails with 404 -> skip delete and report code + Chinese explanation
        stub.write_upload_status = 404
        stub.write_upload_error = {"error": {"code": "not_found", "message": "资源不存在"}}
        fail_upload = client.post("/api/kbs/wk_alpha/write-test", headers=CONSOLE_HEADERS, json={"confirm": True}).json()
        assert fail_upload["upload"]["status"] == 404
        assert fail_upload["upload"]["error_code"] == "not_found"
        assert "404" in fail_upload["upload"]["explanation"]
        assert fail_upload["delete"] is None

        # Upload succeeds, delete fails with 503
        stub.write_upload_status = 201
        stub.write_delete_status = 503
        stub.write_delete_error = {"error": {"code": "authz_unavailable", "message": "权限服务不可用"}}
        fail_del = client.post("/api/kbs/wk_alpha/write-test", headers=CONSOLE_HEADERS, json={"confirm": True}).json()
        assert fail_del["upload"]["status"] == 201
        assert fail_del["delete"]["status"] == 503
        assert fail_del["delete"]["error_code"] == "authz_unavailable"
        assert "权限服务" in fail_del["delete"]["explanation"]


def test_curl_masks_secrets_and_tokens(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"preset": "u_editor"})
        res = client.post("/api/search", headers=CONSOLE_HEADERS, json={"query": "示例问题", "kb_id": "wk_alpha"}).json()
        cmd = res["curl"]["command"]
        assert "Authorization: Bearer ****" in cmd
        assert "X-End-User-Token: Bearer ****" in cmd
        assert stub.gateway_key not in cmd
        assert "sig" not in cmd

        # Anonymous mode omits X-End-User-Token in curl
        client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"anonymous": True})
        res2 = client.post("/api/search", headers=CONSOLE_HEADERS, json={"query": "示例问题"}).json()
        cmd2 = res2["curl"]["command"]
        assert "Authorization: Bearer ****" in cmd2
        assert "X-End-User-Token" not in cmd2


def test_optional_configs_missing_do_not_error():
    stub = UpstreamStub()
    with _make_client(stub, None, None, minimal=True) as client:
        status = client.get("/api/status").json()
        assert status["gateway"]["healthy"] is True
        assert status["gateway"]["authz_mode"] == "shadow"
        assert status["authz"]["configured"] is False
        assert status["sync"]["configured"] is False
        assert status["access_log_configured"] is False

        ident = client.get("/api/identity").json()
        assert ident["auth_configured"] is False
        assert ident["presets"] == []

        logs = client.get("/api/access-log").json()
        assert logs["configured"] is False
        assert logs["items"] == []

        overview = client.get("/api/backends/weknora/overview").json()
        assert overview["kbs"]


def test_access_log_filters_and_security_headers(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        # Missing CSRF header on POST is rejected
        blocked = client.post("/api/identity/login", json={"anonymous": True})
        assert blocked.status_code == 403
        assert blocked.headers["cache-control"] == "no-store"
        assert blocked.headers["x-content-type-options"] == "nosniff"

        client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"preset": "u_editor"})
        r1 = client.get("/api/access-log?only_current_user=true").json()
        assert r1["configured"] is True
        assert len(r1["items"]) == 2
        assert stub.access_log_queries[-1]["subject"] == "u_editor"

        client.get("/api/access-log?only_unauthenticated=true")
        assert stub.access_log_queries[-1]["endpoint"] == "unauthenticated"


def test_kb_test_results_include_identity_and_executed_at(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"preset": "u_editor"})
        read_res = client.get("/api/kbs/wk_alpha/read").json()
        assert read_res["identity"]["username"] == "u_editor"
        assert read_res["executed_at"]

        write_res = client.post(
            "/api/kbs/wk_alpha/write-test", headers=CONSOLE_HEADERS, json={"confirm": True}
        ).json()
        assert write_res["identity"]["username"] == "u_editor"
        assert write_res["executed_at"]

        search_res = client.post("/api/search", headers=CONSOLE_HEADERS, json={"query": "示例", "kb_id": "wk_alpha"}).json()
        assert search_res["identity"]["username"] == "u_editor"
        assert search_res["executed_at"]


def test_backends_endpoint_does_not_emit_curl_example(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        res = client.get("/api/backends").json()
        assert "curl" not in res["call"]


def test_static_dist_serving_and_csp(fixture_files, tmp_path: Path):
    backends_yaml, presets_json = fixture_files
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div><script type="module" src="/assets/app.js"></script></body></html>',
        encoding="utf-8",
    )
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json, static_dir=dist_dir) as client:
        index_resp = client.get("/")
        assert index_resp.status_code == 200
        assert '<div id="root"></div>' in index_resp.text
        csp = index_resp.headers["content-security-policy"]
        assert "script-src 'self'" in csp
        assert "unsafe-eval" not in csp

        asset_resp = client.get("/assets/app.js")
        assert asset_resp.status_code == 200
        assert "console.log" in asset_resp.text


def test_access_log_formats_local_time_and_search_result_count(fixture_files):
    backends_yaml, presets_json = fixture_files
    stub = UpstreamStub()
    with _make_client(stub, backends_yaml, presets_json) as client:
        client.post("/api/identity/login", headers=CONSOLE_HEADERS, json={"preset": "u_editor"})
        items = client.get("/api/access-log").json()["items"]
        assert items[0]["decision_label"] == "允许"
        assert items[1]["decision_label"] == "结果 0 个库"
        for row in items:
            formatted = row["created_at_local"]
            assert "T" not in formatted
            assert "Z" not in formatted
            assert "." not in formatted
            assert len(formatted) == 19

