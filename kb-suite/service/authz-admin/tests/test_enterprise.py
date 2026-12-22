"""Enterprise control plane contract tests with synthetic identities and resources only."""

import json
import secrets

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from authz_admin.app import CSRF_HEADER, create_app
from authz_admin.config import Settings

API = "/api/enterprise"
ORGS = "/v1/auth/me/orgs"
MEMBERS = "/v1/orgs/tenant_a/members"
INTERNAL_MEMBERS = "/v1/internal/knowledge/members"
TARGET = {"tenant_id": "tenant_a"}
GRANT = dict(TARGET, user_id="employee_0001", kb_id="dap_1", role="viewer", remove=False)
TENANT = dict(TARGET, user_id="employee_0001", role="tenant", remove=False)
SPACE = dict(TENANT, role="space", space_id="space_a")


class Services:
    def __init__(self):
        self.bearer = secrets.token_urlsafe()
        self.admin = secrets.token_urlsafe()
        self.membership = secrets.token_urlsafe()
        self.settings = Settings(
            enterprise=True, allowed_hosts="testserver", membership_key="",
            manager_url="https://manager.example.org", identity_url="https://identity.example.org",
            authz_url="https://authz.example.org", authz_admin_key=self.admin,
            platform_role_ids="platform_admin", platform_permissions="knowledge:admin",
        )
        self.identity = {"user_id": "operator_a", "status": "active"}
        self.orgs = [{"group_id": "tenant_a"}, {"group_id": "tenant_b"}]
        self.members = [
            {"user_id": "operator_a", "status": "active"},
            {"user_id": "employee_0001", "status": "active"},
            {"user_id": "employee_0002", "status": "active"},
        ]
        self.membership_requests = []
        self.batch_failures = {}
        self.access = {
            "user_id": "operator_a", "manager_access": True, "is_platform_admin": True,
            "permissions": [], "role_ids": ["admin"],
        }
        event = {"user_id": "employee_0001", "operation": "read", "result": "success",
                 "created_at": "2026-01-01T00:00:00Z", "extra": "discard"}
        self.overview = {
            "tenants": [TARGET, {"tenant_id": "tenant_b"}], **TARGET, "scope": "tenant",
            "users": [{"user_id": "operator_a"}, {"user_id": "employee_0001"}],
            "spaces": [
                {"space_id": "space_a", "backend_id": "dap"},
                {"space_id": "space_b", "backend_id": "ojw"},
            ],
            "kbs": [
                {"kb_id": "dap_1", "name": "示例库甲", "owner": "operator_a",
                 "space_id": "space_a", "backend_id": "dap"},
                {"kb_id": "ojw_1", "name": "示例库乙", "owner": "operator_a",
                 "space_id": "space_b", "backend_id": "ojw"},
            ],
            "scopes": [
                {"user_id": "operator_a", "role": "space", "space_id": "space_a"},
                {"user_id": "employee_0001", "role": "space", "space_id": "space_b"},
                {"user_id": "employee_0001", "role": "tenant"},
            ],
            "grants": [{"user_id": "employee_0001", "role": "viewer", "kb_id": "dap_1"}],
            "events": [dict(event, kb_id=kb_id) for kb_id in ("dap_1", "ojw_1", None)],
        }
        self.calls = []
        self.posts = []
        self.failures = {}

    def handle(self, req: httpx.Request):
        path = req.url.path
        self.calls.append(path)
        assert not req.headers.get("cookie")
        assert not req.headers.get("x-identity-assertion")
        if path in self.failures:
            if isinstance(self.failures[path], Exception):
                raise self.failures[path]
            return self.failures[path]
        if path == INTERNAL_MEMBERS:
            assert req.method == "POST" and req.url.host == "identity.example.org"
            assert "x-jiuwen-web-surface" not in req.headers
            assert secrets.compare_digest(req.headers["authorization"], f"Bearer {self.membership}")
            body = json.loads(req.content)
            self.membership_requests.append(body)
            assert 1 <= len(body["user_ids"]) <= 128
            if len(self.membership_requests) in self.batch_failures:
                failure = self.batch_failures[len(self.membership_requests)]
                if isinstance(failure, Exception):
                    raise failure
                return failure
            confirmed = []
            for item in self.members:
                if item["user_id"] in body["user_ids"] and item["status"] == "active":
                    member = {"user_id": item["user_id"], "status": item["status"]}
                    if req.headers.get("X-Knowledge-Member-Labels") == "1" and "display_name" in item:
                        member["display_name"] = item["display_name"]
                    confirmed.append(member)
            return httpx.Response(200, json={"users": confirmed})
        if req.url.host == "authz.example.org":
            assert req.method == "POST" and path.startswith("/enterprise/v1/management/")
            assert secrets.compare_digest(req.headers["authorization"], f"Bearer {self.admin}")
            self.posts.append(json.loads(req.content))
            if path.endswith("/overview"):
                return httpx.Response(200, json=self.overview)
            return httpx.Response(201, text="discard")
        assert req.method == "GET"
        assert secrets.compare_digest(req.headers["authorization"], f"Bearer {self.bearer}")
        if req.url.host == "identity.example.org":
            assert req.headers["x-jiuwen-web-surface"] == "manager"
            if path == ORGS:
                return httpx.Response(200, json={"orgs": self.orgs})
            if path in {MEMBERS, "/v1/orgs/tenant_b/members"}:
                return httpx.Response(200, json={"users": self.members})
            assert path == "/v1/auth/me"
            return httpx.Response(200, json=self.identity)
        assert req.url.host == "manager.example.org" and path == "/api/v1/authz/me"
        return httpx.Response(200, json={"code": 200, "data": self.access})

    def client(self):
        app = create_app(settings=self.settings, transport=httpx.MockTransport(self.handle))
        return TestClient(app, headers={
            CSRF_HEADER: "1", "Authorization": f"Bearer {self.bearer}", "X-Jiuwen-Web-Surface": "user",
        })


@pytest.fixture
def services():
    return Services()


@pytest.fixture
def readonly(services):
    services.settings.membership_key = SecretStr(services.membership)
    return services


def test_enterprise_routes_and_same_origin_embedding(services, tmp_path):
    (tmp_path / "index.html").write_text("personal")
    (tmp_path / "enterprise.html").write_text("enterprise")
    services.settings.static_dir = str(tmp_path)
    with services.client() as client:
        response = client.get("/")
        assert response.text == "enterprise"
        assert "frame-ancestors 'self'" in response.headers["content-security-policy"]
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/healthz").status_code == 200
        for path in ("session", "users", "users/employee_0001/matrix", "sync", "links", "audit-log"):
            assert client.get(f"/api/{path}").status_code == 404
        for path in ("users", "auth/login", "auth/logout", "sync/platform-users", "sync"):
            assert client.post(f"/api/{path}", json={}).status_code == 404
        assert client.put("/api/users/employee_0001", json={}).status_code == 404
        assert client.delete("/api/users/employee_0001").status_code == 404
        assert services.calls == []
    services.settings.enterprise = False
    with services.client() as client:
        response = client.get("/")
        assert response.text == "personal"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert client.post(f"{API}/overview", json={}).status_code == 404


def test_no_fallback_or_browser_trust(services):
    with services.client() as client:
        client.headers.pop("authorization")
        headers = {"X-Identity-Assertion": "synthetic", "X-Platform-Admin": "true"}
        assert client.post(f"{API}/overview", json={}, headers=headers).status_code == 401
        client.headers.pop(CSRF_HEADER)
        assert client.post(f"{API}/grant", json=GRANT).status_code == 403
        assert services.calls == []


def test_session_binding_and_immediate_recheck(services):
    with services.client() as client:
        assert client.post(f"{API}/overview", json={}).status_code == 200
        services.access["manager_access"] = False
        assert client.post(f"{API}/grant", json=GRANT).status_code == 403
        services.access.update(manager_access=True, user_id="operator_b")
        assert client.post(f"{API}/scope", json=SPACE).status_code == 403
        services.identity["status"] = "disabled"
        assert client.post(f"{API}/overview", json=TARGET).status_code == 403
        assert services.calls.count("/v1/auth/me") == 4
        assert services.calls.count("/api/v1/authz/me") == 3
        assert len(services.posts) == 1


@pytest.mark.parametrize("source", ["role", "permission", "neither"])
def test_verified_platform_membership_and_enumeration(services, source):
    if source == "role":
        services.access["role_ids"] = ["platform_admin"]
    if source == "permission":
        services.access["permissions"] = ["knowledge:admin"]
    platform = source != "neither"
    services.overview["scope"] = "platform" if platform else "tenant"
    with services.client() as client:
        response = client.post(f"{API}/overview", json={})
        assert response.status_code == 200
        assert services.posts == [{"actor_id": "operator_a", "platform_admin": platform}]
        assert response.json()["tenants"] == services.overview["tenants"]
        assert response.json()["tenant_id"] is None
        assert response.json()["users"] == response.json()["events"] == []


@pytest.mark.parametrize("action, body", [
    ("overview", {"platform_admin": True}), ("grant", dict(GRANT, actor_id="operator_b")),
    ("scope", dict(SPACE, platform_admin=True)), ("grant", dict(GRANT, role="owner")),
    ("grant", dict(GRANT, remove="false")), ("scope", dict(SPACE, tenant_id=None)),
    ("scope", dict(SPACE, tenant_id=" ")), ("scope", dict(SPACE, role="platform")),
    ("scope", dict(TENANT, space_id="space_a")), ("scope", dict(TENANT, role="space")),
])
def test_reject_invalid_or_spoofed_body(services, action, body):
    with services.client() as client:
        assert client.post(f"{API}/{action}", json=body).status_code == 422
        assert not services.posts


@pytest.mark.parametrize("scope,action,body", [
    ("tenant", "scope", TENANT), ("space", "scope", SPACE),
    ("tenant", "grant", dict(GRANT, tenant_id="tenant_b")),
    ("tenant", "grant", dict(GRANT, user_id="outsider")),
    ("tenant", "grant", dict(GRANT, kb_id="dap_unknown")),
    ("tenant", "grant", dict(GRANT, kb_id="ojw_1")),
    ("tenant", "scope", dict(SPACE, space_id="space_b")),
    ("space", "grant", dict(GRANT, kb_id="ojw_1")),
    ("platform", "scope", TENANT),
])
def test_denied_targets_never_written(services, scope, action, body):
    services.overview["scope"] = scope
    with services.client() as client:
        for remove in (True, False):
            assert client.post(f"{API}/{action}", json=dict(body, remove=remove)).status_code == 403
        assert all(path.endswith("/overview") for path in services.calls if "management" in path)


@pytest.mark.parametrize("scope,action,body", [
    ("platform", "scope", TENANT), ("platform", "scope", SPACE),
    ("tenant", "scope", SPACE), ("tenant", "grant", GRANT), ("space", "grant", GRANT),
])
def test_allowed_changes_bind_actor_and_target(services, scope, action, body):
    services.overview["scope"] = scope
    if scope == "platform":
        services.access["role_ids"] = ["platform_admin"]
    actor = {"actor_id": "operator_a", "platform_admin": scope == "platform"}
    with services.client() as client:
        for remove in (False, True):
            data = dict(body, remove=remove)
            response = client.post(f"{API}/{action}", json=data)
            assert response.status_code == 204 and not response.content
            expected = ["/v1/auth/me", "/api/v1/authz/me"]
            if scope != "platform":
                expected.append(ORGS)
            expected.append("/enterprise/v1/management/overview")
            if not remove:
                expected.append(MEMBERS)
            expected.append(f"/enterprise/v1/management/{action}")
            assert services.calls[-len(expected):] == expected
            assert services.posts[-2:] == [actor | TARGET, actor | data]


def test_space_only_sees_assigned_resources_and_own_audit(services):
    services.overview["scope"] = "space"
    services.overview["users"].append({"user_id": "employee_0002"})
    services.overview["grants"].append({"user_id": "operator_a", "kb_id": "ojw_1", "role": "viewer"})
    with services.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        for key in ("spaces", "scopes", "kbs", "grants", "events"):
            assert len(response.json()[key]) == 1
        assert response.json()["events"][0]["kb_id"] == "dap_1"
        assert not any(text in response.text for text in ("ojw_1", "space_b", "discard"))
        assert response.json()["users"] == services.overview["users"]
        assert client.post(f"{API}/grant", json=dict(GRANT, user_id="employee_0002")).status_code == 204
        services.overview["scopes"] = []
        assert client.post(f"{API}/grant", json=GRANT).status_code == 403


@pytest.mark.parametrize("path, status, expected", [
    ("/v1/auth/me", 401, 401), ("/v1/auth/me", 403, 403),
    ("/api/v1/authz/me", 200, 502), ("/api/v1/authz/me", 302, 502),
    ("/enterprise/v1/management/overview", 200, 502),
    ("/enterprise/v1/management/overview", 403, 403),
    ("/enterprise/v1/management/grant", 500, 502),
])
def test_fail_closed_without_exposing_upstream_details(services, path, status, expected):
    services.failures[path] = httpx.Response(status, json={"detail": "discard"})
    with services.client() as client:
        response = client.post(f"{API}/grant", json=GRANT)
        assert response.status_code == expected
        assert "discard" not in response.text
        assert services.calls[-1] == path


def test_owner_and_misregistered_library_are_not_grant_targets(services):
    with services.client() as client:
        owner = dict(GRANT, user_id="operator_a")
        assert client.post(f"{API}/grant", json=owner).status_code == 409
        services.overview["kbs"][0]["kb_id"] = "ojw_2"
        assert client.post(f"{API}/grant", json=dict(GRANT, kb_id="ojw_2")).status_code == 403
        assert all(path.endswith("/overview") for path in services.calls if "management" in path)


def test_platform_role_change_and_empty_allowlist_fail_closed(services):
    services.overview["scope"] = "platform"
    services.access["role_ids"] = ["platform_admin"]
    with services.client() as client:
        assert client.post(f"{API}/scope", json=TENANT).status_code == 204
        services.access["role_ids"] = []
        assert client.post(f"{API}/scope", json=TENANT).status_code == 403
        services.access["role_ids"] = ["platform_admin"]
        services.settings.platform_role_ids = ""
        assert client.post(f"{API}/scope", json=TENANT).status_code == 403
        assert services.calls.count("/enterprise/v1/management/scope") == 1


@pytest.mark.parametrize("action, body", [
    ("overview", TARGET), ("scope", SPACE), ("grant", GRANT),
    ("scope", dict(SPACE, remove=True)), ("grant", dict(GRANT, remove=True)),
])
def test_operator_leaving_organization_denies_next_request(services, action, body):
    services.identity["groups"] = ["tenant_a", "tenant_b"]
    services.orgs = [{"group_id": "tenant_a"}, {"group_id": "__none__"}]
    with services.client() as client:
        for query in ({}, TARGET):
            response = client.post(f"{API}/overview", json=query)
            assert response.json()["tenants"] == [TARGET]
        assert services.calls.count(MEMBERS) == 1
        services.orgs = [{"group_id": "tenant_b"}]
        assert client.post(f"{API}/{action}", json=body).status_code == 403
        assert services.calls[-1] == ORGS
        assert len(services.posts) == 2


@pytest.mark.parametrize("orgs", [
    [], [{"group_id": "__none__"}], [{"group_id": "tenant_a", "status": "disabled"}],
])
def test_no_real_organization_has_no_access(services, orgs):
    services.orgs = orgs
    with services.client() as client:
        assert client.post(f"{API}/overview", json={}).status_code == 403
        assert not services.posts


@pytest.mark.parametrize("failure, expected", [
    (httpx.Response(403), 403), (httpx.Response(200, json={"orgs": [{}]}), 502),
    (httpx.ReadTimeout("synthetic timeout"), 504),
])
def test_operator_organization_verification_failure_blocks_removal(services, failure, expected):
    services.failures[ORGS] = failure
    with services.client() as client:
        response = client.post(f"{API}/grant", json=dict(GRANT, remove=True))
        assert response.status_code == expected
        assert not services.posts


def test_configured_platform_can_manage_outside_own_organizations(services):
    services.access["permissions"] = ["knowledge:admin"]
    services.overview["scope"] = "platform"
    services.overview["tenants"].append({"tenant_id": "__none__"})
    services.orgs = [{"group_id": "tenant_b"}]
    with services.client() as client:
        response = client.post(f"{API}/overview", json={})
        assert response.json()["tenants"] == [TARGET, {"tenant_id": "tenant_b"}]
        assert client.post(f"{API}/overview", json={"tenant_id": "__none__"}).status_code == 403
        assert client.post(f"{API}/scope", json=TENANT).status_code == 204
        assert ORGS not in services.calls
        services.members[1]["status"] = "disabled"
        assert client.post(f"{API}/grant", json=GRANT).status_code == 403
        assert services.calls.count(MEMBERS) == 2


@pytest.mark.parametrize("action, body", [("scope", SPACE), ("grant", GRANT)])
@pytest.mark.parametrize("left", [True, False])
def test_registration_and_current_membership_are_both_required(services, action, body, left):
    services.members[1]["display_name"] = "discard"
    with services.client() as client:
        view = client.post(f"{API}/overview", json=TARGET)
        assert view.json()["users"] == services.overview["users"]
        assert "discard" not in view.text
        # The directory-only member cannot be added through a direct write.
        unregistered = dict(body, user_id="employee_0002")
        assert client.post(f"{API}/{action}", json=unregistered).status_code == 403
        if left:
            services.members.pop(1)
        else:
            services.members[1]["status"] = "disabled"
        assert client.post(f"{API}/{action}", json=body).status_code == 403
        assert services.calls[-1] == MEMBERS
        view = client.post(f"{API}/overview", json=TARGET).json()
        assert view["users"] == [{"user_id": "operator_a"}]
        assert view["grants"] and view["scopes"]
        assert all(path.endswith("/overview") for path in services.calls if "management" in path)
        assert client.post(f"{API}/{action}", json=dict(body, remove=True)).status_code == 204


@pytest.mark.parametrize("failure, expected", [
    (httpx.Response(403), 403), (httpx.Response(503), 502), (httpx.ReadTimeout("synthetic timeout"), 504),
    (httpx.Response(200, json={"users": [{"user_id": "employee_0001"}]}), 502),
])
def test_missing_directory_access_allows_review_and_revocation_only(services, failure, expected):
    services.failures[MEMBERS] = failure
    with services.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        view = response.json()
        assert view["directory_warning"] and view["users"] == []
        assert view["kbs"] and view["scopes"] and view["events"] and view["grants"]
        for action, body in (("scope", SPACE), ("grant", GRANT)):
            assert client.post(f"{API}/{action}", json=body).status_code == expected
            assert services.calls[-1] == MEMBERS
            before = services.calls.count(MEMBERS)
            assert client.post(f"{API}/{action}", json=dict(body, remove=True)).status_code == 204
            assert services.calls.count(MEMBERS) == before
        assert all(post.get("remove", True) for post in services.posts)
        assert client.post(f"{API}/scope", json=dict(TENANT, remove=True)).status_code == 403


def test_revocation_of_visible_assignment_does_not_require_candidate(services):
    services.overview["users"] = []
    services.overview["scopes"] = [{"user_id": "employee_0001", "role": "space", "space_id": "space_a"}]
    with services.client() as client:
        for action, body in (("scope", SPACE), ("grant", GRANT)):
            assert client.post(f"{API}/{action}", json=dict(body, remove=True)).status_code == 204
            missing = dict(body, user_id="outsider", remove=True)
            assert client.post(f"{API}/{action}", json=missing).status_code == 403
        assert MEMBERS not in services.calls


def test_member_directory_401_allows_review_and_revocation_but_not_add(services):
    services.failures[MEMBERS] = httpx.Response(401)
    with services.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        assert response.json()["directory_warning"]
        assert response.json()["kbs"] and response.json()["grants"]
        assert client.post(f"{API}/grant", json=dict(GRANT, remove=True)).status_code == 204
        assert client.post(f"{API}/grant", json=GRANT).status_code == 401


def test_manager_session_invalid_still_denies_revocation(services):
    services.failures["/api/v1/authz/me"] = httpx.Response(401)
    with services.client() as client:
        response = client.post(f"{API}/grant", json=dict(GRANT, remove=True))
        assert response.status_code == 401
        assert not services.posts


def test_authz_must_confirm_scope_before_member_lookup(services):
    services.failures["/enterprise/v1/management/overview"] = httpx.Response(403)
    with services.client() as client:
        assert client.post(f"{API}/grant", json=GRANT).status_code == 403
        assert MEMBERS not in services.calls


def test_no_enterprise_services_configured(services):
    services.settings.identity_url = ""
    with services.client() as client:
        assert client.post(f"{API}/overview", json={}).status_code == 503
        assert services.calls == []


def test_optional_readonly_key_filters_candidates_without_directory_admin(readonly):
    readonly.members[1]["status"] = "disabled"
    with readonly.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        assert response.json()["users"] == [{"user_id": "operator_a"}]
        assert response.json()["directory_warning"] is None
        assert readonly.membership_requests == [{
            "group_id": "tenant_a", "user_ids": ["operator_a", "employee_0001"],
        }]
        assert INTERNAL_MEMBERS in readonly.calls
        assert MEMBERS not in readonly.calls
        assert client.post(f"{API}/grant", json=GRANT).status_code == 403
        assert readonly.membership_requests[-1] == {
            "group_id": "tenant_a", "user_ids": ["employee_0001"],
        }
        assert MEMBERS not in readonly.calls
        assert readonly.membership not in response.text


def test_directory_names_do_not_change_assignment_subjects(readonly):
    ids = ["fuser_00000001", "12000000-aaaa-4aaa-baaa-120000000002"]
    readonly.overview["users"] = [{"user_id": uid} for uid in ids]
    readonly.members = [dict(user_id=uid, status="active", display_name="示例成员") for uid in reversed(ids)]
    with readonly.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        expected = [{"user_id": uid, "name": f"示例成员 · {uid[-8:]}"} for uid in ids]
        assert response.json()["users"] == expected


def test_membership_key_uses_its_environment_setting(monkeypatch):
    key = secrets.token_urlsafe()
    monkeypatch.setenv("AUTHZ_ADMIN_MEMBERSHIP_KEY", key)
    settings = Settings(_env_file=None)
    assert secrets.compare_digest(settings.membership_key.get_secret_value(), key)


def test_readonly_members_are_requested_in_batches_of_128(readonly):
    users = [{"user_id": f"member_{index:03d}"} for index in range(260)]
    readonly.overview["users"] = users
    readonly.members = [dict(users[index], status="active") for index in (0, 128, 259)]
    with readonly.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        assert response.json()["users"] == [users[0], users[128], users[259]]
        assert [len(batch["user_ids"]) for batch in readonly.membership_requests] == [128, 128, 4]
        assert all(batch["group_id"] == "tenant_a" for batch in readonly.membership_requests)
        ids = [user_id for batch in readonly.membership_requests for user_id in batch["user_ids"]]
        assert ids == [user["user_id"] for user in users]


def test_failed_readonly_batch_discards_partial_candidates_and_never_falls_back(readonly):
    users = [{"user_id": f"member_{index:03d}"} for index in range(130)]
    readonly.overview["users"] = users
    readonly.members = [dict(users[0], status="active")]
    readonly.batch_failures[2] = httpx.Response(503, json={"detail": "discard"})
    with readonly.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        assert response.json()["users"] == []
        assert response.json()["directory_warning"]
        assert len(readonly.membership_requests) == 2
        assert MEMBERS not in readonly.calls
        assert "discard" not in response.text


@pytest.mark.parametrize("failure, status", [
    (httpx.Response(403), 502),
    (httpx.Response(200, json={"users": [{}]}), 502),
    (httpx.ReadTimeout("synthetic timeout"), 504),
])
def test_readonly_lookup_failure_blocks_new_grant_without_admin_fallback(readonly, failure, status):
    readonly.batch_failures[1] = failure
    with readonly.client() as client:
        response = client.post(f"{API}/grant", json=GRANT)
        assert response.status_code == status
        assert readonly.calls[-1] == INTERNAL_MEMBERS
        assert MEMBERS not in readonly.calls
        assert readonly.membership not in response.text
        assert readonly.posts == [dict(TARGET, actor_id="operator_a", platform_admin=False)]


@pytest.mark.parametrize("action, body", [("scope", SPACE), ("grant", GRANT)])
def test_readonly_rechecks_single_registered_target_after_scope_check(readonly, action, body):
    with readonly.client() as client:
        assert client.post(f"{API}/{action}", json=body).status_code == 204
        assert readonly.calls == [
            "/v1/auth/me", "/api/v1/authz/me", ORGS, "/enterprise/v1/management/overview",
            INTERNAL_MEMBERS, f"/enterprise/v1/management/{action}",
        ]
        assert readonly.membership_requests == [{"group_id": "tenant_a", "user_ids": [body["user_id"]]}]
        readonly.orgs = [{"group_id": "tenant_b"}]
        assert client.post(f"{API}/{action}", json=body).status_code == 403
        assert readonly.calls[-1] == ORGS


def test_readonly_lookup_failure_does_not_block_revocation(readonly):
    readonly.batch_failures[1] = httpx.Response(503)
    with readonly.client() as client:
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200 and response.json()["directory_warning"]
        assert client.post(f"{API}/grant", json=dict(GRANT, remove=True)).status_code == 204
        assert readonly.calls.count(INTERNAL_MEMBERS) == 1
        assert MEMBERS not in readonly.calls


# Synthetic DA policies and document metadata.
POLICY = dict(TARGET, space_id="space_a", name="示例空间", create_all=False,
              create_users=["employee_0001"], create_groups=["group_a"])
GROUP = dict(TARGET, group_id="group_c", name="示例组丙", remove=False,
             user_ids=["operator_a"], group_ids=["group_a"])
DOCUMENT = dict(TARGET, kb_id="dap_1", doc_id="dap_doc", inherit=False)
GROUP_GRANT = dict(TARGET, kb_id="dap_1", group_id="group_a", role="reader", remove=False)


@pytest.fixture
def da(readonly):
    view = readonly.overview
    view["spaces"][0].update(name="示例空间", create_all=True, create_users=[], create_groups=[])
    view["groups"] = [
        dict(group_id="group_a", name="示例组甲", user_ids=[], group_ids=["group_b"]),
        dict(group_id="group_b", name="示例组乙", user_ids=["employee_0001"], group_ids=[]),
    ]
    view["documents"] = [dict(kb_id="dap_1", doc_id="dap_doc", name="示例文档", inherit=True)]
    return readonly


@pytest.mark.parametrize("action, body", [
    ("space", dict(POLICY, platform_admin=True)), ("space", dict(POLICY, create_all="false")),
    ("space", dict(POLICY, name="  ")), ("space", dict(POLICY, create_users=None)),
    ("group", dict(GROUP, actor_id="operator_b")), ("group", dict(GROUP, name="\n")),
    ("group", dict(GROUP, user_ids=[""])), ("document", dict(DOCUMENT, inherit=1)),
    ("document", dict(DOCUMENT, doc_id="doc")), ("document", dict(DOCUMENT, content="discard")),
    ("grant", dict(GRANT, group_id="group_b")), ("grant", dict(GRANT, user_id=None)),
    ("grant", dict(GROUP_GRANT, role="owner")), ("grant", dict(GRANT, doc_id="ojw_doc")),
])
def test_da_changes_require_strict_explicit_targets(da, action, body):
    with da.client() as client:
        assert client.post(f"{API}/{action}", json=body).status_code == 422
        assert not da.posts


@pytest.mark.parametrize("scope,action,body,users", [
    ("tenant", "space", dict(POLICY, space_id="dap_new"), ["employee_0001"]),
    ("space", "space", POLICY, ["employee_0001"]),
    ("platform", "group", GROUP, ["employee_0001", "operator_a"]),
    ("tenant", "group", dict(GROUP, group_id="group_a", group_ids=[]), ["operator_a"]),
    ("space", "document", DOCUMENT, []),
    ("tenant", "document", dict(DOCUMENT, inherit=True), []),
    ("space", "grant", GROUP_GRANT, ["employee_0001"]),
    ("space", "grant", dict(GRANT, doc_id="dap_doc", role="reader"), ["employee_0001"]),
    ("tenant", "grant", dict(GROUP_GRANT, doc_id="dap_doc", role="viewer"), ["employee_0001"]),
])
def test_da_actions_bind_actor_and_verify_nested_subjects(da, scope, action, body, users):
    da.overview["scope"] = scope
    if scope == "platform":
        da.access["role_ids"] = ["platform_admin"]
    actor = dict(actor_id="operator_a", platform_admin=scope == "platform")
    with da.client() as client:
        response = client.post(f"{API}/{action}", json=body)
        assert response.status_code == 204 and not response.content
        assert da.calls[-1] == f"/enterprise/v1/management/{action}"
        assert da.posts == [actor | TARGET, actor | body]
        assert da.membership_requests == ([{"group_id": "tenant_a", "user_ids": users}] if users else [])


@pytest.mark.parametrize("scope,action,body", [
    ("space", "space", dict(POLICY, space_id="dap_new")),
    ("tenant", "space", dict(POLICY, space_id="space_b")),
    ("tenant", "space", dict(POLICY, space_id="ojw_default")),
    ("tenant", "space", dict(POLICY, create_groups=["missing"])),
    ("tenant", "space", dict(POLICY, create_users=["employee_0002"])),
    ("space", "group", GROUP), ("space", "group", dict(GROUP, group_id="group_b", remove=True)),
    ("tenant", "group", dict(GROUP, group_ids=["missing"])),
    ("tenant", "group", dict(GROUP, user_ids=["employee_0002"])),
    ("tenant", "document", dict(DOCUMENT, kb_id="ojw_1")),
    ("space", "document", dict(DOCUMENT, doc_id="dap_missing")),
    ("space", "grant", dict(GRANT, doc_id="dap_missing")),
    ("tenant", "grant", dict(GROUP_GRANT, group_id="missing")),
    ("tenant", "grant", dict(GROUP_GRANT, kb_id="ojw_1")),
])
def test_denied_da_operations_do_not_query_directory_or_write(da, scope, action, body):
    da.overview["scope"] = scope
    with da.client() as client:
        assert client.post(f"{API}/{action}", json=body).status_code == 403
        assert da.calls[-1] == "/enterprise/v1/management/overview"


def test_reject_self_and_indirect_group_cycles_before_lookup(da):
    with da.client() as client:
        for group_id in ["group_a", "group_b"]:
            body = dict(GROUP, group_id=group_id, group_ids=["group_a"])
            assert client.post(f"{API}/group", json=body).status_code == 409
            assert da.calls[-1] == "/enterprise/v1/management/overview"


@pytest.mark.parametrize("action,body", [
    ("space", dict(POLICY, create_users=[])), ("group", GROUP), ("grant", GROUP_GRANT),
])
def test_inactive_nested_member_stops_new_grants(da, action, body):
    da.members[1]["status"] = "disabled"
    with da.client() as client:
        assert client.post(f"{API}/{action}", json=body).status_code == 403
        assert da.calls[-1] == INTERNAL_MEMBERS


def test_document_revocation_matches_exact_resource_and_subject_during_outage(da):
    da.overview["users"] = []
    da.overview["grants"].append(dict(kb_id="dap_1", doc_id="dap_doc", group_id="group_a", role="reader"))
    with da.client() as client:
        for body in (dict(GRANT, doc_id="dap_doc"), GROUP_GRANT, dict(GROUP_GRANT, doc_id="dap_doc", role="viewer")):
            assert client.post(f"{API}/grant", json=dict(body, remove=True)).status_code == 403
        body = dict(GROUP_GRANT, doc_id="dap_doc", remove=True)
        assert client.post(f"{API}/grant", json=body).status_code == 204
        assert da.posts[-1] == dict(body, actor_id="operator_a", platform_admin=False)
        assert not da.membership_requests


def test_reducing_group_or_space_assignments_during_directory_outage(da):
    da.failures[INTERNAL_MEMBERS] = httpx.Response(503)
    da.overview["spaces"][0].update(create_all=False, create_users=["employee_0001"], create_groups=["group_a"])
    with da.client() as client:
        assert client.post(f"{API}/space", json=dict(POLICY, create_groups=[])).status_code == 204
        reduced = dict(GROUP, group_id="group_a", user_ids=[], group_ids=[])
        assert client.post(f"{API}/group", json=reduced).status_code == 204
        assert client.post(f"{API}/group", json=dict(reduced, remove=True)).status_code == 204
        assert INTERNAL_MEMBERS not in da.calls
        assert client.post(f"{API}/grant", json=GROUP_GRANT).status_code == 502
        assert da.calls[-1] == INTERNAL_MEMBERS


def test_da_overview_excludes_unscoped_metadata_and_preserves_space_events(da):
    view = da.overview
    view["scope"] = "space"
    view["spaces"].append(dict(space_id="outside", backend_id="dap"))
    view["kbs"].append(dict(view["kbs"][0], kb_id="dap_outside", space_id="outside"))
    doc = view["documents"][0]
    doc["content"] = "discard"
    view["documents"].extend([
        dict(doc, kb_id="dap_outside", doc_id="dap_other"), dict(doc, kb_id="ojw_1"),
        dict(doc, doc_id="unqualified"),
    ])
    view["grants"].extend([
        dict(kb_id="dap_1", doc_id="dap_doc", user_id=None, group_id="group_a", role="reader"),
        dict(kb_id="dap_1", doc_id="dap_other", user_id="employee_0001", role="viewer"),
        dict(kb_id="dap_outside", user_id="employee_0001", role="reader"),
    ])
    event = view["events"][0]
    view["events"].extend([
        dict(event, operation="management.document", inherit=False, doc_id="dap_doc"),
        dict(event, operation="management.space", space_id="space_a", kb_id=None, create_all=True),
        dict(event, space_id="outside"), dict(event, doc_id="dap_other"),
        dict(event, space_id="space_a", kb_id="dap_outside"),
    ])
    with da.client() as client:
        listing = client.post(f"{API}/overview", json={}).json()
        assert not any(listing[k] for k in ("groups", "documents", "grants", "events", "spaces"))
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        assert all(s not in response.text for s in ("outside", "dap_other", "discard", "unqualified"))
        data = response.json()
        assert len(data["documents"]) == 1 and len(data["groups"]) == 2
        assert len(data["grants"]) == 2 and data["grants"][1]["group_id"] == "group_a"
        assert len(data["events"]) == 3
        assert data["events"][1]["inherit"] is False and data["events"][2]["create_all"] is True
        assert client.post(f"{API}/document", json=dict(DOCUMENT, doc_id="dap_other")).status_code == 403
        assert client.post(f"{API}/space", json=dict(POLICY, space_id="outside")).status_code == 403


def test_da_writes_only_exposed_in_enterprise_with_same_origin_header(da):
    actions = {"space": POLICY, "group": GROUP, "document": DOCUMENT, "grant": GROUP_GRANT}
    with da.client() as client:
        client.headers.pop(CSRF_HEADER)
        for action, body in actions.items():
            assert client.post(f"{API}/{action}", json=body).status_code == 403
    da.settings.enterprise = False
    with da.client() as client:
        for action, body in actions.items():
            assert client.post(f"{API}/{action}", json=body).status_code == 404
    assert not da.calls
