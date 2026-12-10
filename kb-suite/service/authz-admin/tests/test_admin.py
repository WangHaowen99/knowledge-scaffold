"""Tests for authz-admin backend."""

from __future__ import annotations

import base64
import json
import secrets
from time import monotonic, time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from authz_admin.app import CSRF_HEADER, NON_ADMIN_MESSAGE, create_app
from authz_admin.config import Settings

CSRF = {CSRF_HEADER: "1"}
SECRET_ADAPTER = "super-secret-adapter-key-xyz"
SECRET_AUTHZ_ADMIN = "super-secret-authz-admin-xyz"
SECRET_AUTHZ_ACCESS = "super-secret-authz-access-xyz"
SECRET_AUTH_TOKEN = "super-secret-auth-server-admin-xyz"


def _make_jwt(payload: dict[str, Any]) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"{header}.{body}.sig"


def _sample_state() -> dict[str, Any]:
    return {
        "at": "2026-12-01T08:00:00+00:00",
        "workspaces": [
            {
                "id": "10001",
                "authz_id": "wk_t10001",
                "name": "研发工作空间",
                "members": [
                    {
                        "user_id": "u-wk-1",
                        "authz_user_id": "ext:wk/u-wk-1",
                        "email": "alice@example.com",
                        "username": "wk_alice",
                        "active": True,
                        "role": "viewer",
                        "status": "active",
                    }
                ],
            }
        ],
        "users": [
            {
                "id": "u-wk-1",
                "authz_id": "ext:wk/u-wk-1",
                "email": "alice@example.com",
                "username": "wk_alice",
                "active": True,
            },
            {
                "id": "u-wk-2",
                "authz_id": "ext:wk/u-wk-2",
                "email": "bob@example.com",
                "username": "wk_bob",
                "active": True,
            },
        ],
        "kbs": [
            {
                "id": "kb-1",
                "authz_id": "wk_kb-1",
                "name": "架构知识库",
                "workspace_id": "10001",
                "creator_id": "u-wk-1",
                "is_temporary": False,
            }
        ],
        "shared_spaces": [
            {
                "id": "sp-1",
                "name": "跨组共享空间",
                "workspaces": [{"workspace_id": "10001", "role": "admin"}],
            }
        ],
        "kb_shares": [
            {
                "id": "sh-1",
                "kb_id": "kb-1",
                "kb_authz_id": "wk_kb-1",
                "space_id": "sp-1",
                "source_workspace_id": "10001",
                "permission": "viewer",
            }
        ],
        "agent_shares": [],
    }


def _sample_sync() -> dict[str, Any]:
    return {
        "started_at": "2026-12-01T08:00:59+00:00",
        "finished_at": "2026-12-01T08:01:00+00:00",
        "duration_ms": 142,
        "deltas": {
            "resources": {"added": 0, "updated": 0, "deleted": 0},
            "identity": {"added": 1, "updated": 0, "deleted": 0},
            "grants": {"added": 2, "updated": 1, "deleted": 0},
        },
        "comparison": {"total": 6, "matched": 6, "differences": 0, "examples": []},
        "last_comparison_at": "2026-12-01T08:01:00+00:00",
        "error": None,
    }


def _settings(**overrides: Any) -> Settings:
    base = dict(
        auth_server_url="https://auth.example.test",
        auth_server_admin_token=SECRET_AUTH_TOKEN,
        authz_url="https://authz.example.test",
        authz_admin_key=SECRET_AUTHZ_ADMIN,
        authz_access_key=SECRET_AUTHZ_ACCESS,
        weknora_adapter_url="https://adapter.example.test",
        weknora_adapter_admin_key=SECRET_ADAPTER,
        allowed_hosts="testserver,localhost,127.0.0.1",
    )
    base.update(overrides)
    return Settings(**base)


class MockBackend:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.userinfo_role = "admin"
        self.userinfo_username = "admin"
        self.jwt_role = "admin"
        self.adapter_fail_on: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
        self.audit_fail = False
        self.links: list[dict[str, Any]] = [
            {
                "id": "lnk-1",
                "platform_user": "alice",
                "external_user": "ext:wk/u-wk-1",
                "method": "email_auto",
                "created_at": "2026-12-01T07:00:00+00:00",
            }
        ]

    def handler(self, request: httpx.Request) -> httpx.Response:
        body_json = None
        if request.content:
            try:
                body_json = json.loads(request.content.decode("utf-8"))
            except ValueError:
                body_json = None
        self.calls.append(
            {
                "method": request.method,
                "url": str(request.url),
                "path": request.url.path,
                "query": dict(request.url.params),
                "headers": dict(request.headers),
                "json": body_json,
            }
        )

        host = request.url.host
        path = request.url.path
        method = request.method

        if host == "auth.example.test":
            if method == "POST" and path == "/token":
                token = _make_jwt(
                    {"sub": self.userinfo_username, "role": self.jwt_role, "exp": int(time()) + 3600}
                )
                return httpx.Response(200, json={"access_token": token, "expires_in": 3600})
            if method == "GET" and path == "/userinfo":
                return httpx.Response(
                    200,
                    json={
                        "sub": self.userinfo_username,
                        "username": self.userinfo_username,
                        "email": f"{self.userinfo_username}@example.com",
                        "role": self.userinfo_role,
                    },
                )
            if method == "GET" and path == "/admin/users":
                assert request.headers.get("x-admin-token") == SECRET_AUTH_TOKEN
                return httpx.Response(
                    200,
                    json={
                        "users": [
                            {"username": "admin", "email": "admin@example.com", "role": "admin", "is_active": True},
                            {"username": "alice", "email": "alice@example.com", "role": "user", "is_active": True},
                        ]
                    },
                )
            if method == "POST" and path == "/admin/users":
                assert request.headers.get("x-admin-token") == SECRET_AUTH_TOKEN
                data = body_json or {}
                return httpx.Response(
                    201,
                    json={
                        "user": {
                            "username": data.get("username"),
                            "role": data.get("role", "user"),
                            "email": data.get("email"),
                        }
                    },
                )
            if method == "PUT" and path.startswith("/admin/users/"):
                assert request.headers.get("x-admin-token") == SECRET_AUTH_TOKEN
                uname = path.rsplit("/", 1)[-1]
                data = body_json or {}
                return httpx.Response(
                    200,
                    json={
                        "user": {
                            "username": uname,
                            "role": data.get("role", "user"),
                            "email": data.get("email"),
                        }
                    },
                )
            if method == "DELETE" and path.startswith("/admin/users/"):
                assert request.headers.get("x-admin-token") == SECRET_AUTH_TOKEN
                return httpx.Response(200, json={"ok": True})

        if host == "adapter.example.test":
            assert request.headers.get("authorization") == f"Bearer {SECRET_ADAPTER}"
            assert request.headers.get("x-operator")
            if (method, path) in self.adapter_fail_on:
                code, payload = self.adapter_fail_on[(method, path)]
                return httpx.Response(code, json=payload)
            if method == "GET" and path == "/v1/authz-admin/state":
                return httpx.Response(200, json=_sample_state())
            if method == "GET" and path == "/v1/authz-admin/sync":
                return httpx.Response(200, json={"enabled": True, "latest": _sample_sync()})
            if method == "POST" and path == "/v1/authz-admin/sync":
                return httpx.Response(200, json={"sync": _sample_sync()})
            if path.startswith("/v1/authz-admin/workspaces/") and "/members" in path:
                return httpx.Response(200, json={"weknora": {"ok": True}, "sync": _sample_sync()})
            if path.startswith("/v1/authz-admin/kbs/") and "/shares" in path:
                return httpx.Response(200, json={"weknora": {"share_id": "sh-new"}, "sync": _sample_sync()})

        if host == "authz.example.test":
            if path == "/access/v1/evaluations":
                assert request.headers.get("authorization") == f"Bearer {SECRET_AUTHZ_ACCESS}"
                evals = (body_json or {}).get("evaluations") or []
                return httpx.Response(200, json={"evaluations": [{"decision": i % 2 == 0} for i in range(len(evals))]})
            assert request.headers.get("authorization") == f"Bearer {SECRET_AUTHZ_ADMIN}"
            if method == "POST" and path == "/admin/v1/audit-events":
                if self.audit_fail:
                    return httpx.Response(503, json={"detail": "db down"})
                return httpx.Response(
                    201,
                    json={
                        "id": 99,
                        "created_at": "2026-12-01T08:02:00+00:00",
                        "caller": "authz-admin",
                        "actor": (body_json or {}).get("actor"),
                        "operation": (body_json or {}).get("operation"),
                        "object": (body_json or {}).get("object"),
                        "detail": (body_json or {}).get("detail"),
                    },
                )
            if method == "POST" and path == "/admin/v1/sync/platform-users":
                return httpx.Response(200, json={"added": 1, "updated": 0, "deleted": 0})
            if method == "GET" and path == "/admin/v1/links":
                return httpx.Response(200, json=self.links)
            if method == "POST" and path == "/admin/v1/links":
                created = {
                    "id": "lnk-2",
                    "platform_user": (body_json or {}).get("platform_user"),
                    "external_user": (body_json or {}).get("external_user"),
                    "method": "manual",
                    "created_at": "2026-12-01T08:03:00+00:00",
                }
                self.links.append(created)
                return httpx.Response(201, json=created)
            if method == "DELETE" and path.startswith("/admin/v1/links/"):
                return httpx.Response(204)
            if method == "GET" and path == "/admin/v1/explain":
                return httpx.Response(
                    200,
                    json={
                        "subject": {"type": "user", "id": "alice"},
                        "resource": {"type": "kb", "id": "wk_kb-1"},
                        "action": "kb.view",
                        "allowed": True,
                        "paths": [],
                        "notes": [],
                    },
                )
            if method == "GET" and path == "/admin/v1/access":
                return httpx.Response(
                    200,
                    json={"resource": {"type": "kb", "id": "wk_kb-1"}, "action": None, "principals": [], "notes": []},
                )
            if method == "GET" and path == "/admin/v1/access-log":
                return httpx.Response(200, json={"items": [], "next_cursor": None})
            if method == "GET" and path == "/admin/v1/audit-log":
                return httpx.Response(200, json={"items": [], "next_cursor": None})

        return httpx.Response(404, json={"detail": f"unhandled {method} {request.url}"})


def _login_client(mock: MockBackend, settings: Settings | None = None) -> tuple[TestClient, Any]:
    app = create_app(settings=settings or _settings(), transport=httpx.MockTransport(mock.handler))
    client = TestClient(app)
    resp = client.post(
        "/api/auth/login",
        json={"username": mock.userinfo_username, "password": secrets.token_hex(8)},
        headers=CSRF,
    )
    return client, resp


def test_non_admin_login_rejected() -> None:
    mock = MockBackend()
    mock.userinfo_username = "alice"
    mock.userinfo_role = "user"
    mock.jwt_role = "user"
    client, resp = _login_client(mock)
    assert resp.status_code == 403
    assert NON_ADMIN_MESSAGE in resp.json()["detail"]
    assert client.get("/api/overview").status_code == 401


def test_jwt_claims_admin_but_userinfo_non_admin_rejected() -> None:
    mock = MockBackend()
    mock.userinfo_username = "spoof"
    mock.jwt_role = "admin"
    mock.userinfo_role = "user"
    _, resp = _login_client(mock)
    assert resp.status_code == 403
    assert NON_ADMIN_MESSAGE in resp.json()["detail"]


def test_admin_recheck_before_mutation_rejects_demoted_user() -> None:
    mock = MockBackend()
    client, resp = _login_client(mock)
    assert resp.status_code == 200

    # User is demoted after login; next mutation must re-check /userinfo and reject.
    mock.userinfo_role = "user"
    res = client.post(
        "/api/workspaces/10001/members",
        json={"user_id": "u-wk-2", "role": "viewer"},
        headers=CSRF,
    )
    assert res.status_code == 403
    assert NON_ADMIN_MESSAGE in res.json()["detail"]
    adapter_calls = [c for c in mock.calls if "adapter.example.test" in c["url"]]
    assert adapter_calls == []


def test_csrf_header_required_for_mutations() -> None:
    mock = MockBackend()
    client, resp = _login_client(mock)
    assert resp.status_code == 200

    res = client.post("/api/sync")
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "csrf_rejected"


def test_member_mutations_call_adapter_with_operator_and_record_audit() -> None:
    mock = MockBackend()
    client, resp = _login_client(mock)
    assert resp.status_code == 200

    add_res = client.post(
        "/api/workspaces/10001/members",
        json={"user_id": "u-wk-2", "role": "contributor"},
        headers=CSRF,
    )
    assert add_res.status_code == 201
    assert add_res.json()["audit_recorded"] is True

    upd_res = client.put(
        "/api/workspaces/10001/members/u-wk-1",
        json={"role": "admin"},
        headers=CSRF,
    )
    assert upd_res.status_code == 200

    del_res = client.delete("/api/workspaces/10001/members/u-wk-1", headers=CSRF)
    assert del_res.status_code == 200

    # Owner role is rejected before reaching adapter.
    owner_res = client.post(
        "/api/workspaces/10001/members",
        json={"user_id": "u-wk-2", "role": "owner"},
        headers=CSRF,
    )
    assert owner_res.status_code == 422

    adapter_writes = [
        c for c in mock.calls if "adapter.example.test" in c["url"] and c["method"] in {"POST", "PUT", "DELETE"}
    ]
    assert [(c["method"], c["path"]) for c in adapter_writes] == [
        ("POST", "/v1/authz-admin/workspaces/10001/members"),
        ("PUT", "/v1/authz-admin/workspaces/10001/members/u-wk-1"),
        ("DELETE", "/v1/authz-admin/workspaces/10001/members/u-wk-1"),
    ]
    assert all(c["headers"]["x-operator"] == "admin" for c in adapter_writes)

    audits = [c["json"] for c in mock.calls if c["path"] == "/admin/v1/audit-events"]
    assert [a["operation"] for a in audits] == [
        "weknora.member.add",
        "weknora.member.role",
        "weknora.member.remove",
    ]
    assert audits[0]["detail"]["workspace_name"] == "研发工作空间"
    assert audits[0]["detail"]["user_name"] == "wk_bob"
    assert audits[1]["detail"]["workspace_name"] == "研发工作空间"
    assert audits[1]["detail"]["user_name"] == "wk_alice"
    assert audits[1]["detail"]["before"] == {"role": "viewer"}
    assert audits[1]["detail"]["after"] == {"role": "admin"}
    assert audits[2]["detail"]["workspace_name"] == "研发工作空间"
    assert audits[2]["detail"]["user_name"] == "wk_alice"
    assert audits[2]["detail"]["before"] == {"role": "viewer"}
    assert audits[2]["detail"]["after"] is None


def test_kb_share_mutations_and_audit() -> None:
    mock = MockBackend()
    client, _ = _login_client(mock)

    r1 = client.post("/api/kbs/kb-1/shares", json={"space_id": "sp-1", "permission": "editor"}, headers=CSRF)
    assert r1.status_code == 201
    r2 = client.put("/api/kbs/kb-1/shares/sh-1", json={"permission": "admin"}, headers=CSRF)
    assert r2.status_code == 200
    r3 = client.delete("/api/kbs/kb-1/shares/sh-1", headers=CSRF)
    assert r3.status_code == 200

    audits = [c["json"] for c in mock.calls if c["path"] == "/admin/v1/audit-events"]
    assert [a["operation"] for a in audits] == [
        "weknora.kb_share.add",
        "weknora.kb_share.update",
        "weknora.kb_share.remove",
    ]
    assert audits[0]["detail"]["kb_name"] == "架构知识库"
    assert audits[0]["detail"]["space_name"] == "跨组共享空间"
    assert audits[1]["detail"]["kb_name"] == "架构知识库"
    assert audits[1]["detail"]["space_id"] == "sp-1"
    assert audits[1]["detail"]["space_name"] == "跨组共享空间"
    assert audits[1]["detail"]["before"] == {"space_id": "sp-1", "permission": "viewer"}
    assert audits[1]["detail"]["after"] == {"permission": "admin"}
    assert audits[2]["detail"]["kb_name"] == "架构知识库"
    assert audits[2]["detail"]["space_id"] == "sp-1"
    assert audits[2]["detail"]["space_name"] == "跨组共享空间"


def test_downstream_failure_does_not_record_success_audit() -> None:
    mock = MockBackend()
    mock.adapter_fail_on[("POST", "/v1/authz-admin/workspaces/10001/members")] = (
        501,
        {"error": {"code": "admin_channel_not_configured", "message": "未配置管理密钥"}},
    )
    client, _ = _login_client(mock)

    res = client.post(
        "/api/workspaces/10001/members",
        json={"user_id": "u-wk-2", "role": "viewer"},
        headers=CSRF,
    )
    assert res.status_code == 501
    assert res.json()["error"]["code"] == "admin_channel_not_configured"
    assert "管理密钥" in res.json()["detail"]
    assert [c for c in mock.calls if c["path"] == "/admin/v1/audit-events"] == []


def test_audit_failure_returns_warning_without_failing_mutation() -> None:
    mock = MockBackend()
    mock.audit_fail = True
    client, _ = _login_client(mock)

    res = client.post("/api/sync", headers=CSRF)
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["audit_recorded"] is False
    assert body["audit_warning"] and "审计日志失败" in body["audit_warning"]


def test_links_and_sync_and_logs_and_no_secret_leak() -> None:
    mock = MockBackend()
    client, _ = _login_client(mock)

    responses = [
        client.get("/api/session"),
        client.get("/api/overview"),
        client.get("/api/users"),
        client.get("/api/users/alice/matrix"),
        client.get("/api/explain", params={"subject": "user:alice", "resource": "kb:wk_kb-1", "action": "kb.view"}),
        client.get("/api/kbs/wk_kb-1/access"),
        client.get("/api/links"),
        client.post("/api/links", json={"platform_user": "bob", "external_user": "u-wk-2"}, headers=CSRF),
        client.delete("/api/links/lnk-1", headers=CSRF),
        client.post("/api/sync", headers=CSRF),
        client.get("/api/access-log"),
        client.get("/api/audit-log", params={"actor_only": "true"}),
    ]
    for r in responses:
        assert r.status_code in {200, 201}, f"unexpected {r.status_code}: {r.text}"
        for secret in (SECRET_ADAPTER, SECRET_AUTHZ_ADMIN, SECRET_AUTHZ_ACCESS, SECRET_AUTH_TOKEN):
            assert secret not in r.text

    # Verify sync summary parsed real runner.py fields
    sync_resp = responses[9].json()
    assert sync_resp["sync_summary"]["ok"] is True
    assert sync_resp["sync_summary"]["deltas"]["grants"] == {"added": 2, "updated": 1, "deleted": 0}
    assert sync_resp["sync_summary"]["comparison"] == {"total": 6, "matched": 6, "differences": 0}

    # Verify /api/kbs/{id}/access includes links for frontend identity merging
    access_resp = responses[5].json()
    assert isinstance(access_resp.get("links"), list)
    assert len(access_resp["links"]) == 1

    # Verify /api/users/{username}/matrix includes resolved workspace_roles for grouping headers
    matrix_resp = responses[3].json()
    assert matrix_resp["workspace_roles"] == {"10001": "viewer"}

    # Verify actor_only forwarded to authz
    audit_log_calls = [c for c in mock.calls if c["path"] == "/admin/v1/audit-log"]
    assert audit_log_calls and audit_log_calls[-1]["query"].get("actor_only") == "true"

    audit_events = [c["json"] for c in mock.calls if c["path"] == "/admin/v1/audit-events"]
    assert [a["operation"] for a in audit_events] == ["authz.link.add", "authz.link.remove", "sync.run"]
    assert audit_events[0]["detail"]["external_user_name"] == "wk_bob"
    assert audit_events[1]["detail"]["external_user_name"] == "wk_alice"


def test_sync_unwraps_adapter_envelope_and_reports_sync_error() -> None:
    mock = MockBackend()
    client, _ = _login_client(mock)

    ok_res = client.post("/api/sync", headers=CSRF)
    assert ok_res.status_code == 200
    ok_body = ok_res.json()
    assert ok_body["sync_summary"]["ok"] is True
    assert ok_body["sync_summary"]["duration_ms"] == 142
    assert ok_body["sync_summary"]["comparison"]["matched"] == 6
    assert ok_body["sync"]["duration_ms"] == 142

    mock.adapter_fail_on[("POST", "/v1/authz-admin/sync")] = (
        200,
        {
            "sync": {
                "started_at": "2026-12-01T08:05:00+00:00",
                "finished_at": "2026-12-01T08:05:01+00:00",
                "duration_ms": 15,
                "error": "[read] InvalidPasswordError: auth failed",
            }
        },
    )
    err_res = client.post("/api/sync", headers=CSRF)
    assert err_res.status_code == 200
    err_body = err_res.json()
    assert err_body["sync_summary"]["ok"] is False
    assert err_body["sync_summary"]["error"] == "[read] InvalidPasswordError: auth failed"
    assert err_body["sync_summary"]["duration_ms"] == 15
    assert err_body["sync"]["error"] == "[read] InvalidPasswordError: auth failed"


def test_missing_optional_config_degrades_gracefully() -> None:
    mock = MockBackend()
    settings = _settings(
        auth_server_admin_token="",
        authz_admin_key="",
        authz_access_key="",
        weknora_adapter_admin_key="",
    )
    client, resp = _login_client(mock, settings=settings)
    assert resp.status_code == 200

    ov = client.get("/api/overview")
    assert ov.status_code == 200
    data = ov.json()
    assert data["config"]["auth_server_admin"] is False
    assert data["config"]["weknora_adapter"] is False
    assert data["sync"]["configured"] is False

    users = client.get("/api/users")
    assert users.status_code == 200
    assert users.json()["platform_users_configured"] is False

    matrix = client.get("/api/users/alice/matrix")
    assert matrix.status_code == 200
    assert matrix.json()["configured"] is False

    logs = client.get("/api/audit-log")
    assert logs.status_code == 200
    assert logs.json()["configured"] is False


def test_read_rechecks_admin_after_interval() -> None:
    mock = MockBackend()
    client, resp = _login_client(mock, settings=_settings(admin_recheck_seconds=60))
    assert resp.status_code == 200

    # Backdate verified_at to force re-check on read.
    for sess in client.app.state.runtime.sessions.values():
        sess.verified_at = monotonic() - 120
    mock.userinfo_role = "user"
    res = client.get("/api/overview")
    assert res.status_code == 403


def test_session_auto_refreshes_expired_access_token_within_ttl() -> None:
    expired_token = _make_jwt({"sub": "admin", "role": "admin", "exp": int(time()) + 900})
    fresh_token = _make_jwt({"sub": "admin", "role": "admin", "exp": int(time()) + 1800})
    state = {"refreshed": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "auth.example.test" and request.url.path == "/token":
            body = request.content.decode("utf-8")
            if "grant_type=password" in body:
                return httpx.Response(
                    200,
                    json={
                        "access_token": expired_token,
                        "refresh_token": "rt-1",
                        "expires_in": 900,
                    },
                )
            if "grant_type=refresh_token" in body and "refresh_token=rt-1" in body:
                state["refreshed"] = True
                return httpx.Response(
                    200,
                    json={
                        "access_token": fresh_token,
                        "refresh_token": "rt-2",
                        "expires_in": 900,
                    },
                )
            return httpx.Response(401, json={"detail": "bad token"})
        if request.url.host == "auth.example.test" and request.url.path == "/userinfo":
            auth = request.headers.get("authorization")
            if auth == f"Bearer {expired_token}" and state["refreshed"] is False:
                # First login succeeds, later recheck simulates expired access token.
                pass
            if auth == f"Bearer {fresh_token}":
                return httpx.Response(
                    200,
                    json={"sub": "admin", "username": "admin", "email": "admin@example.com", "role": "admin"},
                )
            if state.get("expire_first"):
                return httpx.Response(401, json={"detail": "expired"})
            return httpx.Response(
                200,
                json={"sub": "admin", "username": "admin", "email": "admin@example.com", "role": "admin"},
            )
        return MockBackend().handler(request)

    app = create_app(settings=_settings(), transport=httpx.MockTransport(handler))
    client = TestClient(app)
    resp = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": secrets.token_hex(8)},
        headers=CSRF,
    )
    assert resp.status_code == 200
    assert "Max-Age=18000" in resp.headers.get("set-cookie", "")

    state["expire_first"] = True
    for sess in client.app.state.runtime.sessions.values():
        sess.verified_at = monotonic() - 120

    res = client.get("/api/overview")
    assert res.status_code == 200
    assert state["refreshed"] is True
    sess = next(iter(client.app.state.runtime.sessions.values()))
    assert sess.token == fresh_token
    assert sess.refresh_token == "rt-2"


def test_sso_assertion_auth_and_non_admin_rejection() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    x_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b"=").decode("ascii")
    kid = "k1"

    def sign_assertion(claims: dict[str, Any]) -> str:
        hdr = base64.urlsafe_b64encode(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": kid}).encode()).rstrip(b"=")
        pld = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=")
        sig = base64.urlsafe_b64encode(priv.sign(hdr + b"." + pld)).rstrip(b"=")
        return f"{hdr.decode()}.{pld.decode()}.{sig.decode()}"

    mock = MockBackend()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "kbauth.example.test" and request.url.path == "/.well-known/jwks.json":
            return httpx.Response(
                200,
                json={"keys": [{"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "kid": kid, "x": x_b64}]},
            )
        return mock.handler(request)

    app = create_app(
        settings=_settings(kb_auth_jwks_url="https://kbauth.example.test/.well-known/jwks.json"),
        transport=httpx.MockTransport(handler),
    )
    client = TestClient(app)

    admin_token = sign_assertion(
        {
            "iss": "kb-auth",
            "aud": "swarm",
            "sub": "admin",
            "roles": ["kb-admin", "swarm-admin"],
            "exp": int(time()) + 300,
        }
    )
    sess_res = client.get("/api/session", headers={"X-Identity-Assertion": admin_token})
    assert sess_res.status_code == 200
    assert sess_res.json()["current"]["authenticated"] is True
    assert sess_res.json()["current"]["username"] == "admin"
    assert sess_res.json()["current"]["auth_mode"] == "sso"

    ov = client.get("/api/overview", headers={"X-Identity-Assertion": admin_token})
    assert ov.status_code == 200

    user_token = sign_assertion(
        {
            "iss": "kb-auth",
            "aud": "swarm",
            "sub": "alice",
            "roles": ["user"],
            "exp": int(time()) + 300,
        }
    )
    denied = client.get("/api/overview", headers={"X-Identity-Assertion": user_token})
    assert denied.status_code == 403
    assert NON_ADMIN_MESSAGE in denied.json()["detail"]

    sess_denied = client.get("/api/session", headers={"X-Identity-Assertion": user_token})
    assert sess_denied.status_code == 200
    assert sess_denied.json()["current"]["authenticated"] is False
    assert NON_ADMIN_MESSAGE in (sess_denied.json()["sso_error"] or "")


def test_platform_user_management_and_sync() -> None:
    mock = MockBackend()
    client, resp = _login_client(mock)
    assert resp.status_code == 200

    bob_secret = secrets.token_hex(8)
    created = client.post(
        "/api/users",
        json={"username": "bob", "password": bob_secret, "role": "user", "email": "bob@example.com"},
        headers=CSRF,
    )
    assert created.status_code == 201
    assert created.json()["sync_ok"] is True
    assert created.json()["audit_recorded"] is True

    updated = client.put(
        "/api/users/bob",
        json={"role": "admin", "email": "bob2@example.com"},
        headers=CSRF,
    )
    assert updated.status_code == 200
    assert updated.json()["sync_ok"] is True

    self_del = client.delete("/api/users/admin", headers=CSRF)
    assert self_del.status_code == 400
    assert self_del.json()["error"]["code"] == "cannot_delete_self"

    deleted = client.delete("/api/users/bob", headers=CSRF)
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] == "bob"

    synced = client.post("/api/sync/platform-users", headers=CSRF)
    assert synced.status_code == 200
    assert synced.json()["delta"] == {"added": 1, "updated": 0, "deleted": 0}

    sync_calls = [c for c in mock.calls if c["path"] == "/admin/v1/sync/platform-users"]
    assert len(sync_calls) == 4


