"""Management API contract tests. All identities, tenants and resources are synthetic."""

import httpx
import pytest
from pydantic import SecretStr

from authz_admin.app import CSRF_HEADER
from test_enterprise import API, INTERNAL_MEMBERS, TARGET, Services

MANAGEMENT = "/enterprise/v1/management"
ACTOR = dict(actor_id="operator_a", platform_admin=False)
ROLE = dict(TARGET, name="资料提交", scope="tenant", description="", enabled=True, actions=["upload"])
EDIT = dict(ROLE, role_id="role_a", version=3, enabled=False)
USER = dict(subject_type="user", subject_id="employee_0001")
ASSIGN = dict(TARGET, **USER, kb_id="dap_1", role_id="role_a", version=3, remove=False)
GROUP = dict(ASSIGN, subject_type="group", subject_id="group_a")
ALL = dict(ASSIGN, subject_type="all", subject_id="all")
REMOVE = dict(TARGET, **USER, kb_id="dap_1", remove=True)
LOOKUP = dict(TARGET, kb_id="dap_1", user_id="employee_0001")
LIMIT = dict(enabled=True, subjects=["user", "group"], actions=["read", "upload"], role_ids=None)
RULE = dict(TARGET, **LIMIT, space_id="space_a")
SAVE = dict(RULE, revision="revision_a")
IMPACT = dict(USER, kb_id="dap_1", role_name="示例角色", lost=["upload"])
CREATION = dict(space_id="space_a", name="空间甲", paths=[["组织全员", "employee_0001"]])
SOURCE = dict(source="admin", role_name="示例角色", version=2, actions=["read"],
              paths=[["组甲", "组乙", "employee_0001"]])
SNAPSHOT = dict(USER, source="admin", role_id="role_a", role_name="旧名称", version=2,
                kb_id="dap_1", actor_id="", actions=["read"])
REVOKE = dict(TARGET, **USER, kb_id="dap_1", role_id="role_a", version=2, shared_by="operator_a", actions=["read"])
REQUESTS = {"role": ROLE, "assignment": ASSIGN, "revoke-share": REVOKE, "policy-preview": RULE, "policy": SAVE,
            "lookup": LOOKUP}


class KnowledgeServices(Services):
    def __init__(self):
        super().__init__()
        self.results = {
            f"{MANAGEMENT}/policy-preview": dict(revision="revision_a", impacts=[IMPACT]),
            f"{MANAGEMENT}/lookup": dict(actions=["read"], owner=False, sources=[SOURCE], creatable_spaces=[CREATION]),
        }

    def handle(self, req):
        response = super().handle(req)
        if response.status_code == 201 and req.url.path in self.results:
            return httpx.Response(200, json=self.results[req.url.path])
        return response


@pytest.fixture
def service():
    svc = KnowledgeServices()
    svc.settings.membership_key = SecretStr(svc.membership)
    role = dict(role_id="role_a", version=3, scope="tenant", name="资料提交", description="",
                enabled=True, actions=["upload"], copied_from="viewer", usage_count=2)
    svc.overview.update(
        roles=[role, dict(role, role_id="viewer", scope="platform", actions=["read"], copied_from=None),
               dict(role, role_id="inactive", enabled=False)],
        groups=[
            dict(group_id="group_a", name="组甲", user_ids=[], group_ids=["group_b"]),
            dict(group_id="group_b", name="组乙", user_ids=["employee_0001"], group_ids=[]),
        ],
        assignments=[SNAPSHOT, dict(SNAPSHOT, source="owner", actor_id="operator_a")],
        policies=[dict(LIMIT, space_id=None), dict(LIMIT, space_id="space_a", role_ids=[])],
    )
    return svc


@pytest.mark.parametrize("action", REQUESTS)
def test_managed_routes_require_same_origin_explicit_tenant_and_trusted_actor(service, action):
    path = f"{API}/{action}"
    body = REQUESTS[action]
    with service.client() as client:
        for key in ("actor_id", "platform_admin", "source"):
            assert client.post(path, json={**body, key: "owner"}).status_code == 422
        assert client.post(path, json={k: v for k, v in body.items() if k != "tenant_id"}).status_code == 422
        client.headers.pop(CSRF_HEADER)
        assert client.post(path, json=body).status_code == 403
    service.settings.enterprise = False
    with service.client() as client:
        assert client.post(path, json=body).status_code == 404
    assert not service.posts


@pytest.mark.parametrize("action,body", [
    ("role", dict(ROLE, role_id="role_a")), ("role", dict(ROLE, version=1)),
    ("role", dict(EDIT, version=True)), ("role", dict(ROLE, actions=[])),
    ("role", dict(ROLE, actions=["kb.write"])), ("role", dict(ROLE, actions=["download"])),
    ("role", dict(ROLE, actions=["update"])), ("role", dict(ROLE, actions=["delete"])),
    ("assignment", dict(REMOVE, remove=False)), ("assignment", dict(ASSIGN, version=0)),
    ("assignment", dict(ALL, subject_id="group_a")), ("assignment", dict(ASSIGN, remove=1)),
    ("assignment", dict(ASSIGN, subject_type="owner")), ("lookup", dict(LOOKUP, user_id="")),
    ("revoke-share", dict(REVOKE, remove=False)), ("revoke-share", dict(REVOKE, actions=[])),
    ("revoke-share", dict(REVOKE, version=None)), ("revoke-share", dict(REVOKE, actions=["kb.write"])),
    ("policy-preview", dict(RULE, subjects=["unknown"])),
    ("policy-preview", dict(RULE, actions=["delete"])),
    ("policy-preview", dict(RULE, inherit=True, space_id=None)),
    ("policy", RULE), ("policy", dict(SAVE, revision=" ")), ("policy", dict(SAVE, enabled="true")),
])
def test_invalid_operations_never_reach_management(service, action, body):
    with service.client() as client:
        assert client.post(f"{API}/{action}", json=body).status_code == 422
    assert not service.posts


def test_menu_is_never_platform_scope_and_empty_scope_exposes_nothing(service):
    service.settings.platform_permissions = "knowledge:read,manager_access"
    service.settings.platform_role_ids = "knowledge_entry"
    service.access.update(permissions=["knowledge:read"], role_ids=["knowledge_entry"],
                          is_platform_admin=True, role_names=["platform_admin"])
    service.overview.update(scope="platform")
    with service.client() as client:
        assert client.post(f"{API}/role", json=ROLE).status_code == 403
        service.overview.update(scope="space", scopes=[])
        assert client.post(f"{API}/overview", json=TARGET).status_code == 403
        service.overview.update(tenants=[])
        assert client.post(f"{API}/overview", json={}).status_code == 403
    assert service.posts == [ACTOR | TARGET, ACTOR | TARGET, ACTOR]
    assert not service.membership_requests


@pytest.mark.parametrize("mapping", ["role_ids", "permissions"])
def test_platform_role_requires_exact_configured_mapping(service, mapping):
    service.overview["scope"] = "platform"
    key = "knowledge:admin" if mapping == "permissions" else "platform_admin"
    body = dict(ROLE, scope="platform")
    with service.client() as client:
        service.access[mapping] = [key]
        assert client.post(f"{API}/role", json=body).status_code == 204
        assert service.posts[-1] == dict(body, actor_id="operator_a", platform_admin=True)
        service.access[mapping] = [key + "_other"]
        assert client.post(f"{API}/role", json=body).status_code == 403
        assert service.calls.count(f"{MANAGEMENT}/role") == 1


def test_switch_tenant_always_uses_selected_scope_and_catalog(service):
    view = service.overview
    with service.client() as client:
        for body in (ROLE, dict(ROLE, copied_from="viewer"), EDIT):
            assert client.post(f"{API}/role", json=body).status_code == 204
            assert service.posts[-2:] == [ACTOR | TARGET, ACTOR | body]
        assert client.post(f"{API}/role", json=dict(ROLE, scope="platform")).status_code == 403
        assert client.post(f"{API}/role", json=dict(EDIT, role_id="viewer")).status_code == 403
        assert client.post(f"{API}/role", json=dict(EDIT, version=1)).status_code == 409
        view.update(tenant_id="tenant_b", scope="space")
        view["roles"][0] = dict(view["roles"][0], role_id="role_b")
        for action, body in [
            ("role", ROLE), ("policy", dict(SAVE, space_id=None)), ("assignment", ASSIGN),
        ]:
            assert client.post(f"{API}/{action}", json=dict(body, tenant_id="tenant_b")).status_code == 403
            assert service.posts[-1] == dict(ACTOR, tenant_id="tenant_b")
        assert not service.membership_requests
        allowed = dict(ASSIGN, tenant_id="tenant_b", role_id="role_b")
        assert client.post(f"{API}/assignment", json=allowed).status_code == 204
        assert service.membership_requests == [dict(group_id="tenant_b", user_ids=["employee_0001"])]
        assert service.posts[-1] == ACTOR | allowed
        view.update(scope="tenant")
        copy = dict(ROLE, tenant_id="tenant_b", copied_from="role_a")
        assert client.post(f"{API}/role", json=copy).status_code == 403


def test_space_lists_only_managed_resources_and_keeps_legacy_snapshot(service):
    view = service.overview
    view.update(scope="space")
    view["spaces"].append(dict(space_id="outside", backend_id="dap"))
    view["kbs"].append(dict(view["kbs"][0], space_id="outside", kb_id="dap_other"))
    view["policies"].extend(dict(LIMIT, space_id=s) for s in ("space_b", "outside"))
    view["assignments"].extend([
        dict(SNAPSHOT, kb_id="dap_other"), dict(SNAPSHOT, kb_id="ojw_1"), dict(SNAPSHOT, actions=[]),
    ])
    event = view["events"][0]
    event.update(summary="分配示例角色", source="admin")
    view["events"].append(dict(event, kb_id="dap_other", summary="discard"))
    with service.client() as client:
        empty = client.post(f"{API}/overview", json={}).json()
        assert empty["assignments"] == empty["policies"] == empty["roles"] == []
        response = client.post(f"{API}/overview", json=TARGET)
        assert response.status_code == 200
        data = response.json()
        assert data["roles"] == view["roles"][:2]
        assert data["assignments"] == view["assignments"][:2]
        assert data["policies"] == view["policies"][:2]
        assert data["events"][0]["summary"] == "分配示例角色"
        assert data["events"][0]["source"] == "admin"
        assert all(s not in response.text for s in ("discard", "outside", "dap_other", "ojw_1"))
        assert len(service.membership_requests) == 1


@pytest.mark.parametrize("body,status", [
    (dict(ASSIGN, subject_id="operator_a"), 409), (dict(ASSIGN, subject_id="employee_0002"), 403),
    (dict(GROUP, subject_id="unknown"), 403), (dict(ASSIGN, version=2), 409),
    (dict(ASSIGN, role_id="inactive"), 409), (dict(ASSIGN, role_id="unknown"), 403),
    (dict(ASSIGN, kb_id="ojw_1"), 403), (dict(ASSIGN, kb_id="dap_other"), 403),
    (dict(REMOVE, version=3), 409), (dict(REMOVE, role_id="viewer"), 409),
])
def test_invalid_assignment_without_directory_or_write(service, body, status):
    with service.client() as client:
        assert client.post(f"{API}/assignment", json=body).status_code == status
    assert service.calls[-1] == f"{MANAGEMENT}/overview"
    assert service.posts == [ACTOR | TARGET]


@pytest.mark.parametrize("scope", ["platform", "tenant", "space"])
def test_revoke_share_checks_snapshot_and_actor_separately_without_recipient_directory(service, scope):
    service.overview.update(scope=scope, users=[])
    if scope == "platform":
        service.access["role_ids"] = ["platform_admin"]
    service.overview["assignments"][1]["actor_id"] = "library_owner"
    body = dict(REVOKE, shared_by="library_owner")
    with service.client() as client:
        assert client.post(f"{API}/revoke-share", json=body).status_code == 204
        assert service.posts[-1] == dict(body, actor_id=ACTOR["actor_id"], platform_admin=scope == "platform")
        service.overview["assignments"] = [dict(SNAPSHOT, actor_id="library_owner")]
        assert client.post(f"{API}/revoke-share", json=body).status_code == 409
    assert service.calls.count(f"{MANAGEMENT}/revoke-share") == 1
    assert not service.membership_requests


@pytest.mark.parametrize("change,status", [
    (dict(kb_id="dap_other"), 403), (dict(kb_id="ojw_1"), 403), (dict(tenant_id="tenant_b"), 403),
    (dict(shared_by="other"), 409), (dict(version=3), 409), (dict(actions=["upload"]), 409),
])
def test_reject_out_of_scope_and_changed_shares_before_writing(service, change, status):
    service.overview["scope"] = "space"
    with service.client() as client:
        assert client.post(f"{API}/revoke-share", json=REVOKE | change).status_code == status
    assert service.calls[-1] == f"{MANAGEMENT}/overview"
    assert not service.membership_requests


@pytest.mark.parametrize("action,body", [("assignment", ASSIGN), ("assignment", GROUP), ("lookup", LOOKUP)])
def test_recheck_active_direct_and_nested_members_after_scope(service, action, body):
    service.overview["scope"] = "space"
    with service.client() as client:
        response = client.post(f"{API}/{action}", json=body)
        assert response.status_code == (200 if action == "lookup" else 204)
        assert service.posts[-1] == ACTOR | body
        assert service.calls[-3:] == [f"{MANAGEMENT}/overview", INTERNAL_MEMBERS, f"{MANAGEMENT}/{action}"]
        assert service.membership_requests == [dict(group_id="tenant_a", user_ids=["employee_0001"])]
        service.members[1]["status"] = "disabled"
        assert client.post(f"{API}/{action}", json=body).status_code == 403
        assert service.calls[-1] == INTERNAL_MEMBERS
        assert service.calls.count(f"{MANAGEMENT}/{action}") == 1


def test_dynamic_all_is_not_expanded_to_a_static_user_list(service):
    with service.client() as client:
        assert client.post(f"{API}/assignment", json=ALL).status_code == 204
    assert service.posts == [ACTOR | TARGET, ACTOR | ALL]
    assert not service.membership_requests


def test_space_admin_can_change_creation_rights_but_cannot_rename(service):
    service.overview.update(scope="space")
    service.overview["spaces"][0].update(name="空间甲")
    body = dict(TARGET, space_id="space_a", name="空间甲", create_all=False, create_users=[], create_groups=[])
    with service.client() as client:
        assert client.post(f"{API}/space", json=body).status_code == 204
        assert client.post(f"{API}/space", json=dict(body, name="空间乙")).status_code == 403
    assert service.posts == [ACTOR | TARGET, ACTOR | body, ACTOR | TARGET]


def test_directory_outage_preserves_admin_snapshot_revocation_and_owner_share(service):
    service.failures[INTERNAL_MEMBERS] = httpx.Response(503)
    with service.client() as client:
        view = client.post(f"{API}/overview", json=TARGET).json()
        assert view["directory_warning"] and not view["users"]
        assert [a["source"] for a in view["assignments"]] == ["admin", "owner"]
        assert client.post(f"{API}/assignment", json=GROUP).status_code == 502
        assert client.post(f"{API}/lookup", json=LOOKUP).status_code == 502
        service.overview["users"] = []
        for body in (REMOVE, dict(REMOVE, role_id="role_a", version=2)):
            assert client.post(f"{API}/assignment", json=body).status_code == 204
            assert service.posts[-1] == ACTOR | body
        service.overview["assignments"].pop(0)
        assert client.post(f"{API}/assignment", json=REMOVE).status_code == 403
        assert service.calls.count(f"{MANAGEMENT}/assignment") == 2
        assert service.calls.count(INTERNAL_MEMBERS) == 3


@pytest.mark.parametrize("body", [
    RULE, dict(RULE, role_ids=[]), dict(RULE, role_ids=["role_a"]), dict(RULE, inherit=True),
    {k: v for k, v in RULE.items() if k != "role_ids"},
])
def test_preview_and_write_keep_the_same_role_limit_and_revision(service, body):
    service.overview["scope"] = "space"
    with service.client() as client:
        response = client.post(f"{API}/policy-preview", json=body)
        assert response.status_code == 200
        assert response.json() == dict(revision="revision_a", impacts=[IMPACT])
        wire = dict(ACTOR | body, role_ids=body.get("role_ids"))
        assert service.posts[-1] == wire
        save = dict(body, revision=response.json()["revision"])
        response = client.post(f"{API}/policy", json=save)
        assert response.status_code == 204 and not response.content
        assert service.posts[-1] == dict(wire, revision="revision_a")
        assert not service.membership_requests


@pytest.mark.parametrize("body,status", [
    (dict(SAVE, space_id=None), 403), (dict(SAVE, space_id="space_b"), 403),
    (dict(SAVE, space_id="outside", inherit=True), 403), (dict(SAVE, role_ids=["unknown"]), 403),
    (dict(SAVE, subjects=["all"]), 409), (dict(SAVE, actions=["read", "download"]), 409),
    (dict(SAVE, role_ids=["viewer"]), 409), (dict(SAVE, role_ids=None), 409),
])
def test_preview_and_submission_enforce_space_and_parent_policy(service, body, status):
    service.overview.update(scope="space", policies=[dict(LIMIT, space_id=None, role_ids=["role_a"])])
    with service.client() as client:
        for action in ("policy-preview", "policy"):
            response = client.post(f"{API}/{action}", json=body)
            assert response.status_code == status
            assert service.calls[-1] == f"{MANAGEMENT}/overview"


def test_preview_must_never_confirm_an_incomplete_impact_list(service):
    service.results[f"{MANAGEMENT}/policy-preview"]["impacts"].append(dict(IMPACT, kb_id="dap_other"))
    with service.client() as client:
        response = client.post(f"{API}/policy-preview", json=RULE)
        assert response.status_code == 409 and "dap_other" not in response.text


def test_lookup_keeps_paths_and_only_managed_da_spaces(service):
    service.overview.update(scope="space")
    raw = service.results[f"{MANAGEMENT}/lookup"]
    raw.update(unrelated="discard", sources=[dict(SOURCE, extra="discard"), dict(SOURCE, source="owner")])
    raw["creatable_spaces"].extend(dict(CREATION, space_id=s) for s in ("outside", "space_b"))
    with service.client() as client:
        for body in (dict(LOOKUP, kb_id="ojw_1"), dict(LOOKUP, kb_id="dap_other"),
                     dict(LOOKUP, user_id="employee_0002")):
            assert client.post(f"{API}/lookup", json=body).status_code == 403
            assert service.calls[-1] == f"{MANAGEMENT}/overview"
        response = client.post(f"{API}/lookup", json=LOOKUP)
        assert response.json() == dict(actions=["read"], owner=False, creatable_spaces=[CREATION],
                                       sources=[SOURCE, dict(SOURCE, source="owner")])


@pytest.mark.parametrize("action", ["lookup", "policy-preview"])
def test_malformed_query_result_is_not_an_empty_success(service, action):
    service.results[f"{MANAGEMENT}/{action}"] = {"diagnostic": "discard"}
    with service.client() as client:
        response = client.post(f"{API}/{action}", json=REQUESTS[action])
        assert response.status_code == 502 and "discard" not in response.text


@pytest.mark.parametrize("status,reason,field", [
    (403, "共享角色超出当前组织范围", "detail"),
    (409, "策略或共享记录已变化，请重新预览后保存", "detail"),
    (409, "角色版本已变化，请刷新后再编辑", "error"),
    (422, "请选择有效的角色和版本", "message"),
])
def test_safe_structured_rejection_passes_only_business_reason(service, status, reason, field):
    structured = {"message": reason, "code": "discard", "diagnostic": "discard"}
    payload = {"detail": reason if field == "detail" else structured}
    if field == "error":
        payload = {"error": structured}
    service.failures[f"{MANAGEMENT}/policy"] = httpx.Response(status, json=payload)
    with service.client() as client:
        response = client.post(f"{API}/policy", json=SAVE)
        assert response.status_code == status and response.json()["detail"] == reason
        code = {403: "forbidden", 409: "conflict", 422: "validation_error"}[status]
        assert response.json()["error"] == {"code": code, "message": reason}
        assert "discard" not in response.text


@pytest.mark.parametrize("failure,excluded,expected", [
    (httpx.Response(403, text="成员已离开组织"), "成员已离开组织", 403),
    (httpx.Response(409, json={"detail": "角色版本变化 discard"}), "discard", 409),
    (httpx.Response(409, json={"detail": "成员甲已离开组织"}), "成员甲", 409),
    (httpx.Response(409, json={"detail": "共享角色服务密钥不可用"}), "密钥", 409),
    (httpx.Response(422, json={"detail": [{"input": "discard"}]}), "discard", 422),
    (httpx.Response(500, json={"detail": "成员已离开组织"}), "成员已离开组织", 502),
])
def test_no_free_text_diagnostics_or_server_errors(service, failure, excluded, expected):
    service.failures[f"{MANAGEMENT}/role"] = failure
    with service.client() as client:
        response = client.post(f"{API}/role", json=ROLE)
        assert response.status_code == expected and excluded not in response.text
