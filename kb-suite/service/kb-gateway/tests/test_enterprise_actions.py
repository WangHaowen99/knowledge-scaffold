"""Synthetic DA action grants exercised through the signed enterprise gateway."""

import httpx
import pytest

from conftest import auth
from test_end_user_authz import _mcp
from test_enterprise import create, delegated, enterprise
from test_trust import as_user, token

MEMBER = ("org_a", "operator_b")
READ = {"kb.view", "kb.retrieve"}
DOC = "/v1/documents/dap_d1"
CONTEXT = "/v1/sessions/sess-1/knowledge-context"


def test_shares_use_delegated_owner_and_forward_only_the_target(enterprise):
    build, policy, _ = enterprise
    owner = delegated()
    policy.share_options.update(users=[{"user_id": "operator_b"}], policy={"enabled": True, "role_ids": None})
    with build() as client:
        kb = create(client)
        endpoint = f"/v1/kbs/{kb}/shares"
        identity = dict(kb_id=kb, user_id="operator_a", group_id="org_a", tenant_id="org_a")
        assert client.get(endpoint, headers=owner).json() == policy.share_options
        assert ("/enterprise/v1/shares/query", identity) in policy.calls
        for kind, target in [("user", "operator_b"), ("group", "group_demo"), ("all", "all")]:
            payload = dict(subject_type=kind, subject_id=target)
            for change in (dict(role_id="viewer", version=1, remove=False),
                           dict(role_id="reader", version=2, remove=False), dict(remove=True)):
                response = client.post(endpoint, headers=owner, json={**payload, **change})
                assert response.json() == {"recorded": True}
                assert ("/enterprise/v1/shares/change", {**identity, **payload, **change}) in policy.calls
        before = len([p for p, _ in policy.calls if "/shares/" in p])
        for extra in ({"tenant_id": "org_b"}, {"user_id": "operator_b"}, {"actor_id": "operator_b"},
                      {"group_id": "org_b"}, {"kb_id": "dap_other"}, {"source": "admin"},
                      {"subject_id": "operator_b"}, {"remove": False}, {"remove": 1}, {"version": True}):
            response = client.post(endpoint, headers=owner, json={**payload, "remove": True, **extra})
            assert response.status_code == 422, extra
        assert len([p for p, _ in policy.calls if "/shares/" in p]) == before
        for status in (403, 409, 422):
            policy.share_error = status, "共享策略或角色版本已变化"
            response = client.post(endpoint, headers=owner, json={**payload, "remove": True})
            assert response.status_code == status and response.json()["error"]["message"] == policy.share_error[1]
        policy.fail = "/enterprise/v1/shares/query"
        assert client.get(endpoint, headers=owner).status_code == 503


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_shares_require_enforced_da_ownership(enterprise, mode):
    build, policy, _ = enterprise
    with build(mode) as client:
        kb = create(client)
        policy.owners["ojw_kb1"] = ("org_a", "operator_a")
        policy.permissions[MEMBER, kb] = READ | {"kb.configure", "kb.remove_document", "kb.update", "kb.upload"}
        cases = [(kb, delegated("operator_b")), (kb, delegated(tenant="org_b")),
                 ("ojw_kb1", delegated()), (kb, delegated(scope="kb:read"))]
        if mode != "enforce":
            cases.append((kb, delegated()))
        for target, headers in cases:
            endpoint = f"/v1/kbs/{target}/shares"
            assert client.get(endpoint, headers=headers).status_code in (403, 404)
            body = {"subject_type": "all", "subject_id": "all", "remove": True}
            assert client.post(endpoint, headers=headers, json=body).status_code in (403, 404)
        assert not any("/shares/" in path for path, _ in policy.calls)


def test_config_only_renames_without_exposing_documents_or_ownership(enterprise):
    build, policy, providers = enterprise
    member = delegated("operator_b")
    with build() as client:
        kb = create(client)
        path = f"/v1/kbs/{kb}"
        providers["dap"].kbs[kb].update(stats={"documents": 42}, profile="hidden")
        policy.permissions[MEMBER, kb] = {"kb.configure"}
        for invalid in ({"owner": "operator_b"}, {"config": {}}, {"visibility": "public"},
                        {"name": " "}, {"name": "invalid\nname"}, {"description": {}}):
            assert client.patch(path, headers=member, json=invalid).status_code == 400
        response = client.patch(path, headers=member, json={"name": " example ", "description": "synthetic"})
        assert response.status_code == 200
        changed = response.json()
        assert changed["access"]["actions"] == ["config"] and changed["access"]["owner"] is None
        assert changed["access"]["role"] != "owner" and changed["features"] == ["kbs.write"]
        assert changed["name"] == "example" and changed["description"] == "synthetic"
        assert not changed["stats"] and "hidden" not in response.text
        assert changed == client.get(path, headers=member).json()
        assert changed == client.get("/v1/kbs", headers=member).json()["items"][0]
        assert ("/enterprise/v1/kbs/rename", {"name": "example", "kb_id": kb, "tenant_id": "org_a",
                                              "group_id": "org_a", "user_id": "operator_b"}) in policy.calls
        assert client.delete(path, headers=member).status_code == 404
        assert client.get(f"{path}/documents", headers=member).status_code == 404
        assert client.post(f"{path}/profile/generate", headers=member).status_code == 404
        assert client.post(f"{path}/actions/preprocess", headers=member).status_code == 404
        assert client.post("/v1/uploads", headers=member, json={"kb_id": kb}).status_code == 404
        assert not any(p.endswith("/documents/check") for p, _ in policy.calls)
        policy.permissions[MEMBER, kb] = READ
        assert client.patch(path, headers=member, json={"name": "other"}).status_code == 404


def test_upload_is_independent_and_rechecked_on_each_part_and_completion(enterprise):
    build, policy, providers = enterprise
    member = delegated("operator_b")
    with build() as client:
        kb = create(client)
        path = f"/v1/kbs/{kb}"
        permissions = policy.permissions[MEMBER, kb] = READ | {"kb.upload"}
        assert client.put(CONTEXT, headers=member, json={"kbs": [{"kb_id": kb}]}).status_code == 200
        revisions = client.app.url_path_for("revisions", session_id="sess-1")
        assert client.post(revisions, headers=member, json={"kb": kb, "action": "list"}).status_code == 403
        providers["dap"].kbs[kb].update(description="hidden", stats={"documents": 17})
        permissions.difference_update(READ)
        detail = client.get(path, headers=member).json()
        assert detail["access"]["actions"] == ["upload"] and detail["features"] == ["ingest.file", "uploads"]
        assert not detail["stats"] and "hidden" not in str(detail)
        assert client.get(f"{path}/access", headers=member).json() == {"kb_id": kb, **detail["access"]}
        assert client.get(CONTEXT, headers=member).json()["kbs"] == []
        assert client.put(CONTEXT, headers=member, json={"kbs": [{"kb_id": kb}]}).status_code == 404
        mcp = as_user(token("operator_b", "org_a"), "mcp-key")
        assert kb not in _mcp(client, mcp, "list_knowledge_bases").text
        assert "synthetic-source" not in _mcp(client, mcp, "show_source", doc_id="dap_d1", anchor_id="dap_d1:p:1").text
        for endpoint in (f"{path}/documents", f"{path}/folders", DOC, f"{DOC}/file", f"{DOC}/content",
                         "/v1/evidence/dap_d1:p:1"):
            assert client.get(endpoint, headers=member).status_code == 404
        assert client.post("/v1/search", headers=member, json={"query": "test"}).json()["items"] == []
        assert client.post("/v1/grep", headers=member, json={"pattern": "test"}).json()["matches"] == []
        assert client.post(f"{DOC}/reprocess", headers=member).status_code == 404
        assert client.delete(DOC, headers=member).status_code == 404
        assert client.delete(f"{path}/folders?path=demo", headers=member).status_code == 404
        assert client.post(f"{path}/documents/url", headers=member, json={"url": "example.org"}).status_code == 501
        body = {"kb_id": kb, "file_name": "demo.md", "file_size": 4}
        response = client.post("/v1/uploads", headers=member, json={**body, "id": "dap_d1", "dedupe": True})
        assert response.status_code == 201 and providers["dap"].uploads[-1] == {"begin": body}
        upload = f"/v1/uploads/{response.json()['upload_id']}"
        part = f"{upload}/parts/0"
        assert client.put(part, headers=member, content=b"demo").status_code == 200
        assert client.put(part, headers=delegated(), content=b"other").status_code == 409
        permissions.clear()
        permissions.update(READ | {"kb.update"})
        assert client.put(part, headers=member, content=b"other").status_code == 404
        assert client.post(f"{upload}/complete", headers=member).status_code == 404
        assert providers["dap"].parts == {0: b"demo"} and (kb, "dap_new") not in policy.documents
        permissions.add("kb.upload")
        assert client.post(f"{upload}/complete", headers=member).status_code == 201
        assert (kb, "dap_new") in policy.documents
        assert client.post(f"{upload}/complete", headers=member).status_code == 404


def test_owner_folder_delete_cancels_pending_uploads_of_other_members(enterprise, monkeypatch):
    build, policy, providers = enterprise
    dap = providers["dap"]
    dap.features.append("folders.delete")
    handle = dap.handle

    def delete_folder(request):
        if request.method == "DELETE" and request.url.path.endswith("/folders"):
            return httpx.Response(204)
        return handle(request)

    monkeypatch.setattr(dap, "handle", delete_folder)
    with build() as client:
        kb = create(client)
        member = delegated("operator_b")
        policy.permissions[MEMBER, kb] = {"kb.upload"}
        body = {"kb_id": kb, "file_name": "demo.md", "file_size": 4,
                "folder_path": "sample/sub", "upload_batch_id": "example"}
        upload_id = client.post("/v1/uploads", headers=member, json=body).json()["upload_id"]
        upload = f"/v1/uploads/{upload_id}"
        folder = f"/v1/kbs/{kb}/folders?path=sample"
        assert client.delete(folder, headers=delegated()).status_code == 204
        assert client.put(f"{upload}/parts/0", headers=member, content=b"demo").status_code == 409
        assert client.post(f"{upload}/complete", headers=member).status_code == 409
        assert client.post("/v1/uploads", headers=member, json=body).status_code == 409
        assert not dap.parts and (kb, "dap_new") not in policy.documents


def test_document_mutations_check_live_access_and_inheritance_for_rest_and_tools(enterprise):
    build, policy, providers = enterprise
    member = delegated("operator_b")
    with build() as client:
        kb = create(client)
        path = f"/v1/kbs/{kb}"
        permissions = policy.permissions[MEMBER, kb] = READ | {"kb.update", "kb.remove_document", "kb.configure"}
        sid = "engine:demo"
        binding = delegated("operator_b", session=sid, actor="agent:deepanalyze", engine_binding=True)
        assert client.put(f"/v1/trust/sessions/{sid}", headers=binding).status_code == 200
        tool = {**auth("da-key"), "X-Session-Id": sid, "X-Tenant-Id": "engine", "X-Kb-Scope": kb}
        tool_path = "/v1/tools/reprocess_document"
        doc = {"docId": "dap_d1"}
        detail = client.get(path, headers=member).json()
        assert detail["access"]["actions"] == ["read", "update", "delete", "config"]
        assert {"documents.reprocess", "documents.delete", "kbs.write"} <= set(detail["features"])
        assert {"jobs", "actions", "documents.file", "folders.delete"}.isdisjoint(detail["features"])
        assert client.post(f"{path}/actions/preprocess", headers=member).status_code == 404
        assert client.post(f"{path}/reprocess", headers=member).status_code == 404
        inherited = client.get(f"{path}/documents", headers=member).json()["items"][0]
        assert inherited["can_update"] and inherited["can_delete"] and not inherited["can_download"]
        assert client.post(f"{DOC}/reprocess", headers=member).status_code == 200
        assert client.post(tool_path, headers=tool, json=doc).json()["status"] == "queued"
        policy.detached.add("dap_d1")
        policy.grants[MEMBER, kb, "dap_d1"] = "reader"
        for item in [client.get(f"{path}/documents", headers=member).json()["items"][0],
                     client.get(DOC, headers=member).json()]:
            assert not item["can_update"] and not item["can_delete"] and item["can_download"]
        assert client.get(f"{DOC}/file", headers=member).status_code == 200
        assert client.post(f"{DOC}/reprocess", headers=member).status_code == 404
        assert client.post(tool_path, headers=tool, json=doc).status_code == 404
        assert client.delete(DOC, headers=member).status_code == 404
        assert client.post(f"{DOC}/reprocess", headers=delegated()).status_code == 200
        policy.detached.clear()
        del policy.documents[kb, "dap_d1"]
        assert client.delete(DOC, headers=member).status_code == 404
        policy.documents[kb, "dap_d1"] = "demo.md"
        permissions.remove("kb.update")
        detail = client.get(DOC, headers=member).json()
        assert not detail["can_update"] and detail["can_delete"]
        assert client.post(tool_path, headers=tool, json=doc).status_code == 404
        assert client.post(f"{DOC}/reprocess", headers=member).status_code == 404
        assert client.delete(DOC, headers=member).status_code == 204
        assert (kb, "dap_d1") not in policy.documents and "dap_d1" not in providers["dap"].docs
        checked = [body for path, body in policy.calls if path.endswith("/documents/mutable")]
        assert {row["action"] for row in checked} == {"update", "delete"}
        assert all(row["doc_ids"] == ["dap_d1"] and row["user_id"] == "operator_b" for row in checked)


def test_mutable_denies_unavailable_or_invalid_decisions(enterprise, monkeypatch):
    build, policy, providers = enterprise
    with build() as client:
        kb = create(client)
        policy.permissions[MEMBER, kb] = READ | {"kb.remove_document"}
        policy.fail = "/enterprise/v1/documents/mutable"
        assert client.delete(DOC, headers=delegated("operator_b")).status_code == 503
        handle = policy.handle

        def invalid(request):
            if request.url.path == policy.fail:
                return httpx.Response(200, json={"allowed": ["dap_other"]})
            return handle(request)

        monkeypatch.setattr(client.app.state.gateway.authz._client, "_transport", httpx.MockTransport(invalid))
        assert client.delete(DOC, headers=delegated("operator_b")).status_code == 503
        assert "dap_d1" in providers["dap"].docs
