"""Synthetic enterprise calls using signed delegations, in-memory providers and a tenant-aware policy."""

import base64
import importlib.util
import json
import secrets
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from kb_gateway.access import Access, AccessStore
from kb_gateway.api.app import create_app, trust_from
from kb_gateway.auth import KeyRing, parse_keys
from kb_gateway.authz import Authorization
from kb_gateway.config import Settings, get_settings, parse_backends
from kb_gateway.deps import State
from kb_gateway.registry import Registry
from kb_gateway.trust import Trust, Verifier, parse_jwks

from conftest import KEYS, FakeProvider, auth
from test_end_user_authz import _mcp
from test_trust import AUDIENCE, ISSUER, SIGNING, _b64, _jwks, as_user, ids, token


def delegated(user="operator_a", tenant="org_a", **claims):
    return as_user(token(user, tenant, **claims))


def with_signed_claims(**extra):
    parts = token("operator_a", "org_a").split(".")
    claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    claims.update(extra)
    signed = f"{parts[0]}.{_b64(json.dumps(claims).encode())}"
    return as_user(signed + "." + _b64(SIGNING.sign(signed.encode())))


class Policy:
    def __init__(self):
        self.key = secrets.token_urlsafe()
        self.calls = []
        self.members = set()
        self.disabled = set()
        self.owners = {}
        self.viewers = set()
        self.readers = set()
        self.permissions = {}
        self.share_options = {"users": [], "groups": [], "roles": [], "policy": {}, "assignments": []}
        self.share_error = None
        self.manual_id = None
        self.spaces = {"dap_default": "Default"}
        self.weknora_spaces = {"wk_default": "WeKnora"}
        self.documents = {("dap_kb9", "dap_d1"): "a.md"}
        self.detached = set()
        self.grants = {}
        self.fail = ""

    def check(self, actor, kb, ids):
        assert len(ids) <= 200
        owner = self.owners.get(kb) == actor
        permissions = self.permissions.get((actor, kb), set())
        viewer = (actor, kb) in self.viewers or "kb.view" in permissions
        reader = (actor, kb) in self.readers or "kb.export" in permissions
        restricted = not (owner or viewer or reader) or bool(self.detached or self.grants)
        read, download = [], []
        for doc in ids:
            if (kb, doc) not in self.documents:
                restricted = True
                continue
            grant = self.grants.get((actor, kb, doc))
            inherits = doc not in self.detached
            inherited_read = (viewer or reader) and inherits
            inherited_download = reader and inherits
            if owner or grant or inherited_read:
                read.append(doc)
            if owner or grant == "reader" or inherited_download:
                download.append(doc)
        return {"restricted": bool(restricted), "read": read, "download": download}

    def handle(self, request):
        if request.headers.get("authorization") != f"Bearer {self.key}":
            return httpx.Response(401)
        path = request.url.path
        body = json.loads(request.content)
        self.calls.append((path, body))
        if path == self.fail:
            return httpx.Response(503)
        context = body.get("context", body)
        org = context["tenant_id"]
        assert org and context["group_id"] == org
        if path.startswith("/enterprise/v1/"):
            actor = org, body["user_id"]
            if path.endswith("/session"):
                if actor in self.disabled:
                    return httpx.Response(403)
                self.members.add(actor)
                if self.manual_id:
                    return httpx.Response(200, json={"recorded": True, "manual_id": self.manual_id})
                return httpx.Response(200)
            if path.endswith("/spaces"):
                if body.get("backend_id") == "weknora":
                    items = []
                    for key, value in self.weknora_spaces.items():
                        items.append({"space_id": key, "name": value, "backend_id": "weknora"})
                    return httpx.Response(200, json={"items": items})
                return httpx.Response(200, json={"items": [{"space_id": k, "name": v} for k, v in self.spaces.items()]})
            if path.endswith("/documents/check"):
                return httpx.Response(200, json=self.check(actor, body["kb_id"], body["doc_ids"]))
            if path.endswith("/documents/mutable"):
                assert 1 <= len(body["doc_ids"]) <= 200
                kb = body["kb_id"]
                permission = {"update": "kb.update", "delete": "kb.remove_document"}[body["action"]]
                assert permission in self.permissions.get((actor, kb), set())
                mutable = []
                for doc in body["doc_ids"]:
                    if (kb, doc) in self.documents and doc not in self.detached:
                        mutable.append(doc)
                return httpx.Response(200, json={"allowed": mutable})
            if path.endswith("/kbs/rename"):
                return httpx.Response(200, json={"recorded": True})
            if "/shares/" in path:
                assert self.owners[body["kb_id"]] == actor
                if self.share_error:
                    return httpx.Response(self.share_error[0], json={"detail": self.share_error[1]})
                if path.endswith("/shares/query"):
                    return httpx.Response(200, json=self.share_options)
                assert path.endswith("/shares/change")
                return httpx.Response(200, json={"recorded": True})
            if path.endswith("/documents/sync"):
                kb = body["kb_id"]
                assert self.owners[kb][0] == org
                prefix = "wk_" if kb.startswith("wk_") else "dap_"
                for item in body["items"]:
                    assert set(item) == {"doc_id", "name"} and item["doc_id"].startswith(prefix)
                    self.documents[kb, item["doc_id"]] = item["name"]
                for doc in body.get("remove_ids", []):
                    assert doc.startswith(prefix)
                    self.documents.pop((kb, doc), None)
            elif path.endswith("/kbs"):
                kb = body["kb_id"]
                if body["backend_id"] == "weknora":
                    assert body["space_id"] in self.weknora_spaces
                    assert kb.startswith("wk_")
                else:
                    assert body["space_id"] in self.spaces
                    assert kb.startswith(body["backend_id"] + "_")
                if kb in self.owners:
                    return httpx.Response(409)
                self.owners[kb] = actor
            elif path.endswith("/kbs/remove"):
                assert self.owners.pop(body["kb_id"]) == actor
            else:
                assert path.endswith("/events")
            return httpx.Response(204)
        actor = org, body["subject"]["id"]
        assert actor in self.members and body["subject"]["type"] == "user"
        readable = body["action"]["name"] in ("kb.meta", "kb.view", "kb.retrieve")
        export = body["action"]["name"] == "kb.export"
        docs = {kb for user, kb, _ in self.grants if user == actor}
        allowed = set()
        for kb, owner in self.owners.items():
            if owner == actor:
                allowed.add(kb)
            elif org == owner[0]:
                reader = (actor, kb) in self.readers
                can_read = (actor, kb) in self.viewers or reader or kb in docs
                can_export = export and reader
                if (readable and can_read) or can_export:
                    allowed.add(kb)
        for (user, kb), permissions in self.permissions.items():
            if actor == user and permissions and self.owners.get(kb, (None,))[0] == org:
                if body["action"]["name"] in permissions | {"kb.meta"}:
                    allowed.add(kb)
        if path == "/access/v1/search/resource":
            return httpx.Response(200, json={"results": [{"id": i, "type": "kb"} for i in sorted(allowed)]})
        if path == "/access/v1/evaluation":
            return httpx.Response(200, json={"decision": body["resource"]["id"] in allowed})
        assert path == "/access/v1/evaluations"
        evaluations = [{"decision": item["resource"]["id"] in allowed} for item in body["evaluations"]]
        return httpx.Response(200, json={"evaluations": evaluations})

    @property
    def events(self):
        return [body for path, body in self.calls if path == "/enterprise/v1/events"]


class Provider(FakeProvider):
    def __init__(self, name):
        super().__init__(name, name + "_", ["kbs.write", "documents.file", "ingest.file", "uploads", "grep",
                                           "folders", "documents.delete", "documents.reprocess",
                                           "tools.da", "content.structure", "actions", "jobs", "evidence"])
        self.job = {"id": "dap_job", "kb_id": "dap_kb9", "status": "running"}
        self.cross_hit = False
        self.evidence_kb = "dap_kb9"

    def handle(self, request):
        path = request.url.path
        if path == "/v1/capabilities":
            data = super().handle(request).json()
            return self._json({**data, "actions": [{"scope": "kb", "id": "preprocess"}]})
        assert request.headers["x-tenant-id"] == request.headers["x-group-id"]
        if path == "/v1/kbs" and request.method == "POST":
            kb = super().handle(request).json()
            self.kbs[kb["id"]] = kb
            self.docs["dap_d1"]["kb_id"] = kb["id"]
            return self._json(kb, 201)
        if path == "/v1/kbs/dap_kb9" and request.method == "DELETE":
            self.kbs.pop("dap_kb9", None)
            return httpx.Response(204)
        if path == "/v1/kbs/dap_kb9" and request.method == "PATCH":
            self.kbs["dap_kb9"].update(json.loads(request.content))
        if path == "/v1/documents/dap_d1" and request.method == "DELETE":
            self.docs.pop("dap_d1")
            return httpx.Response(204)
        if path == "/v1/kbs/dap_kb9/actions/preprocess":
            return self._json({"job": self.job})
        if path == "/v1/kbs/dap_kb9/jobs":
            return self._json({"items": [self.job, dict(self.job, id="dap_unregistered")]})
        if path == "/v1/jobs/dap_job":
            return self._json({**self.job, "report": "synthetic-report"})
        if path == "/v1/jobs/dap_job/cancel":
            return self._json({"status": "cancelled"})
        if path == "/v1/evidence/dap_d1:p:1":
            return self._json({"doc_id": "dap_d1", "kb_id": self.evidence_kb, "text": "synthetic-source"})
        if path == "/v1/grep" and self.cross_hit:
            data = super().handle(request).json()
            for match in data["matches"]:
                match["kb_id"] = "dap_kb9"
            return self._json(data)
        if path == "/v1/search" and self.cross_hit:
            data = super().handle(request).json()
            hit = data["items"][0]
            data["items"].extend([
                dict(hit, kb_id="dap_kb1", content="unregistered-hit"),
                dict(hit, kb_id="unknown", content="unknown-hit"),
                dict(hit, doc_id="dap_other", content="other-document"),
                dict(hit, doc_id="", content="no-document"),
                dict(hit, anchor_id="dap_other:p:1", content="other-anchor"),
            ])
            return self._json(data)
        return super().handle(request)


@pytest.fixture
def enterprise(tmp_path, env, monkeypatch):
    monkeypatch.setenv("KBGW_ENTERPRISE", "true")
    monkeypatch.setenv("KBGW_STATE_DIR", str(tmp_path))
    get_settings.cache_clear()
    policy = Policy()
    providers = {name: Provider(name) for name in ("dap", "ojw")}

    def build(mode="enforce", *, adapter=None):
        settings = Settings(authz_mode=mode, authz_url="https://policy.example.com",
                            authz_key=SecretStr(policy.key), authz_list_cache_seconds=600)
        backends = []
        for name in ("personal", *providers):
            backends.append({
                "id": name, "id_prefix": "wk_" if name == "weknora" else name + "_",
                "base_url": f"https://{name}.example.com",
                "default": name == "personal",
                "credential_env": "DA_KB_ADAPTER_KEY" if name == "dap" and adapter else "",
            })
        configs = parse_backends({"backends": backends})

        async def handle(req):
            if adapter and req.url.host == "dap.example.com":
                return await adapter.handle_async_request(req)
            return providers[req.url.host.split(".")[0]].handle(req)

        transport = httpx.MockTransport(handle)
        gateway = State(
            registry=Registry.from_configs(configs, transport), keys=KeyRing(parse_keys(KEYS)),
            authz=Authorization(settings, httpx.MockTransport(policy.handle)),
            trust=Trust(mode="optional", verifier=Verifier("", ISSUER, AUDIENCE, keys=parse_jwks(_jwks()))),
        )
        return TestClient(create_app(gateway))

    yield build, policy, providers
    get_settings.cache_clear()


def create(client):
    response = client.post("/v1/kbs", headers=delegated(), json={"name": "demo", "description": "synthetic"})
    assert response.status_code == 201
    assert response.json()["access"]["role"] == "owner"
    return response.json()["id"]


def test_enterprise_requires_delegation_even_for_optional_keys(enterprise):
    build, policy, _ = enterprise
    with build() as client:
        for headers in (auth(), delegated(tenant=""), delegated(tenant=" "), delegated(ttl=-1),
                        with_signed_claims(tenant_id="org_b"), with_signed_claims(group_id="org_b")):
            assert client.get("/v1/me", headers=headers).status_code == 401
        assert not policy.calls
        for header in ("X-Group-Id", "X-Tenant-Id"):
            assert client.get("/v1/me", headers={**delegated(), header: "org_b"}).status_code == 403
        me = client.get("/v1/me", headers=delegated(roles=["kb-admin"])).json()
        assert me["tenant_id"] == me["group_id"] == "org_a"
        assert me["user"]["roles"] == []
        assert policy.members == {("org_a", "operator_a")}
        policy.disabled.add(("org_a", "operator_a"))
        assert client.get("/v1/me", headers=delegated()).status_code == 403
        assert policy.events[-1]["result"] == "denied"
        assert client.get("/v1/me", headers=delegated(tenant="org_b")).status_code == 200
        policy.fail = "/enterprise/v1/session"
        assert client.get("/v1/kbs", headers=delegated()).status_code == 503
        assert policy.events[-1]["result"] == "error"


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_no_organization_sentinel_never_provisions_a_tenant(enterprise, mode):
    build, policy, providers = enterprise
    with build(mode) as client:
        sid = "engine:sess-1"
        missing = delegated(tenant="__none__", session=sid, engine_binding=True)
        invalid = (missing, with_signed_claims(group_id="__none__"), delegated(groups=["__none__"]),
                   delegated(groups=[{"group_id": "__none__"}]))
        for headers in invalid:
            assert client.get("/v1/me", headers=headers).status_code == 401
            assert client.get("/v1/kbs", headers=headers).status_code == 401
            assert client.post("/v1/kbs", headers=headers, json={"name": "demo"}).status_code == 401
            assert client.put(f"/v1/trust/sessions/{sid}", headers=headers).status_code == 401
            assert _mcp(client, headers, "list_knowledge_bases").status_code == 401
        assert not policy.calls and not policy.members
        assert client.app.state.gateway.authz.store.binding(sid) is None
        assert all(path == "/v1/capabilities" for p in providers.values() for _, path, _ in p.calls)


def test_qualified_da_binding_survives_gateway_restart_and_is_da_key_only(enterprise):
    build, _, _ = enterprise
    sid = "org_a:engine-synthetic"
    qualified = delegated(session=sid, engine_binding=True, actor="agent:deepanalyze")
    with build() as first:
        kb = create(first)
        assert first.put(f"/v1/trust/sessions/{sid}", headers=qualified).status_code == 200
    with build() as second:
        da_headers = {**auth("da-key"), "X-Session-Id": sid, "X-Tenant-Id": "org_a"}
        assert ids(second.get("/v1/kbs", headers=da_headers)) == {kb}
        assert second.get("/v1/kbs", headers={**auth("mcp-key"), "X-Session-Id": sid}).status_code == 401
        wrong = delegated("operator_b", session=sid, engine_binding=True, actor="agent:deepanalyze")
        assert second.delete(f"/v1/trust/sessions/{sid}", headers=wrong).status_code == 403
        assert second.delete(f"/v1/trust/sessions/{sid}", headers=qualified).status_code == 204
        assert second.get("/v1/kbs", headers=da_headers).status_code == 401


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_private_kb_lifecycle_and_tenant_switch(enterprise, mode, tmp_path):
    build, policy, providers = enterprise
    legacy = AccessStore(tmp_path / "access.db", "org_a")
    legacy.put(Access("dap_kb1", "org_a", owner="operator_a", tenant_read=True), "operator_a")
    with build(mode) as client:
        current = client.app.state.gateway
        a = delegated(roles=["kb-admin"])
        b = delegated(tenant="org_b", roles=["kb-admin"])
        assert ids(client.get("/v1/kbs", headers=a)) == set()
        assert client.get("/v1/kbs/dap_kb1", headers=a).status_code == 404
        assert client.post("/v1/kbs", headers=delegated(scope="kb:read"), json={"name": "demo"}).status_code == 403
        kb = create(client)
        assert kb == "dap_kb9"
        assert policy.owners == {kb: ("org_a", "operator_a")}
        assert policy.events[-1]["kb_id"] == kb and policy.events[-1]["status_code"] == 201
        if mode != "enforce":
            policy.owners["dap_kb1"] = ("org_a", "operator_a")
            policy.viewers.add((("org_a", "operator_b"), kb))
        result = client.get("/v1/kbs", headers=a)
        assert ids(result) == {kb}
        assert result.json()["items"][0]["access"]["role"] == "owner"
        assert ids(client.get("/v1/kbs", headers=b)) == set()
        assert ids(client.get("/v1/kbs", headers=delegated("operator_b", roles=["kb-admin"]))) == set()
        assert client.get("/v1/kbs/dap_kb9", headers=b).status_code == 404
        assert client.put("/v1/kbs/dap_kb9/access", headers=a, json={"tenant_read": True}).status_code == 409
        assert client.get("/v1/documents/dap_d1/content", headers=a).status_code == 200
        assert client.get("/v1/documents/dap_d1/content", headers=b).status_code == 404
        assert client.post("/v1/search", headers=b, json={"query": "q", "kb_ids": [kb]}).status_code == 403
        assert not current.authz._lists
        assert not current.registry.default.kb_names
        assert client.delete("/v1/kbs/dap_kb9", headers=b).status_code == 404
        assert client.delete("/v1/kbs/dap_kb9", headers=a).status_code == 204
        assert kb not in policy.owners
        assert client.get("/v1/kbs/dap_kb9", headers=a).status_code == 404
        assert any(path.startswith("/access/") for path, _ in policy.calls) == (mode != "off")
        assert set(current.registry.by_id) == set(providers)


def test_viewer_search_evidence_context_and_immediate_revoke(enterprise):
    build, policy, providers = enterprise
    with build() as client:
        kb = create(client)
        viewer = delegated("operator_b", roles=["kb-admin"])
        other = delegated("operator_b", tenant="org_b")
        selection = "/v1/sessions/sess-1/knowledge-context"
        assert ids(client.get("/v1/kbs", headers=viewer)) == set()
        grant = (("org_a", "operator_b"), kb)
        policy.viewers.add(grant)
        assert ids(client.get("/v1/kbs", headers=viewer)) == {kb}
        viewer_kb = client.get(f"/v1/kbs/{kb}", headers=viewer).json()
        assert viewer_kb["access"]["role"] == "viewer"
        assert not {"kbs.write", "ingest.file", "documents.file", "actions"}.intersection(viewer_kb["features"])
        assert "content.structure" in viewer_kb["features"]
        assert client.get("/v1/kbs", headers=viewer).json()["items"][0]["features"] == viewer_kb["features"]
        assert "kbs.write" in client.get("/v1/kbs", headers=delegated()).json()["items"][0]["features"]
        assert ids(client.get("/v1/kbs", headers=other)) == set()
        assert client.get(f"/v1/kbs/{kb}/access", headers=viewer).json()["role"] == "viewer"
        assert client.put(selection, headers=viewer, json={"kbs": [{"kb_id": kb}]}).status_code == 200
        assert client.get(selection, headers=other).status_code == 403
        assert client.get(f"/v1/kbs/{kb}/documents", headers=viewer).json()["total"] == 1
        assert client.delete(f"/v1/kbs/{kb}", headers=viewer).status_code == 404
        assert client.get("/v1/documents/dap_d1/file", headers=viewer).status_code == 404
        providers["dap"].cross_hit = True
        search = {"query": "synthetic-query", "trace": True}
        result = client.post("/v1/search", headers={**viewer, "X-Request-Id": "example-42"}, json=search)
        assert [hit["doc_id"] for hit in result.json()["items"]] == ["dap_d1"]
        assert "trace" not in result.json()
        assert policy.events[-1] == {
            "user_id": "operator_b", "tenant_id": "org_a", "group_id": "org_a", "trace": "t-1",
            "request_id": "example-42", "operation": "rest:search", "result": "success",
            "kb_id": kb, "status_code": 200,
        }
        assert "synthetic-query" not in str(policy.events)
        assert result.headers["cache-control"] == "private, no-store"
        assert client.get("/v1/evidence/dap_d1:p:1", headers=viewer).json()["text"] == "synthetic-source"
        providers["dap"].evidence_kb = "dap_kb1"
        assert client.get("/v1/evidence/dap_d1:p:1", headers=viewer).status_code == 404
        policy.viewers.remove(grant)
        assert ids(client.get("/v1/kbs", headers=viewer)) == set()
        assert client.get(selection, headers=viewer).json()["kbs"] == []
        assert client.get("/v1/documents/dap_d1/chunks", headers=viewer).status_code == 404
        assert client.get("/v1/evidence/dap_d1:p:1", headers=viewer).status_code == 404
        assert client.post("/v1/search", headers=viewer, json=search).status_code == 403
        assert sum(path == "/v1/search" for _, path, _ in providers["dap"].calls) == 1


def test_search_and_grep_verify_document_ownership(enterprise):
    build, _, providers = enterprise
    with build() as client:
        kb = create(client)
        dap = providers["dap"]
        dap.cross_hit = True
        dap.docs["dap_other"] = dict(dap.docs["dap_d1"], id="dap_other", kb_id="dap_kb1", _l1="other-document")
        result = client.post("/v1/search", headers=delegated(), json={"query": "example"})
        assert [hit["doc_id"] for hit in result.json()["items"]] == ["dap_d1"]
        assert sum(path == "/v1/documents/dap_d1" for _, path, _ in dap.calls) == 1
        # Simulate an inconsistent search index that still associates the moved document with the old KB.
        assert client.post("/v1/grep", headers=delegated(), json={"pattern": "other"}).json()["matches"] == []
        dap.docs["dap_other"].update(id="dap_d1", kb_id=kb)
        result = client.post("/v1/search", headers=delegated(), json={"query": "example"})
        assert [hit["doc_id"] for hit in result.json()["items"]] == ["dap_d1"]


def test_ojw_readonly_and_unregistered_kbs_hidden(enterprise):
    build, policy, providers = enterprise
    with build() as client:
        owner = delegated()
        backends = client.get("/v1/backends", headers=owner).json()["items"]
        assert {b["id"]: b["readonly"] for b in backends} == {"dap": False, "ojw": True}
        assert ids(client.get("/v1/kbs", headers=owner)) == set()
        policy.owners["ojw_kb1"] = ("org_a", "operator_a")
        assert ids(client.get("/v1/kbs", headers=owner)) == {"ojw_kb1"}
        assert client.get("/v1/documents/ojw_d1/content", headers=owner).status_code == 200
        assert client.get("/v1/documents/ojw_d1/content", headers=delegated(tenant="org_b")).status_code == 404
        assert client.post("/v1/kbs", headers=owner, json={"name": "demo", "backend": "ojw"}).status_code == 404
        assert client.delete("/v1/kbs/ojw_kb1", headers=owner).status_code == 404
        assert client.delete("/v1/documents/ojw_d1", headers=owner).status_code == 404
        assert all(method == "GET" for method, _, _ in providers["ojw"].calls)


def test_enterprise_mineru_for_delegated_users(enterprise):
    build, _, _ = enterprise
    with build() as client:
        body = {"enabled": False, "api_url": "", "mode": "pipeline"}
        assert client.get("/v1/mineru", headers=auth()).status_code == 401
        assert client.put("/v1/mineru", headers=auth(), json=body).status_code == 401
        assert client.put("/v1/mineru", headers=delegated(), json=body).status_code == 200
        assert client.get("/v1/mineru", headers=delegated()).json()["saved"] == body
        assert client.get("/v1/mineru", headers=delegated("operator_b")).json()["saved"] is None
        assert client.get("/v1/mineru", headers=delegated(tenant="org_b")).json()["saved"] is None
        for kind in ("asr", "video"):
            path = f"/v1/media/{kind}"
            value = dict(enabled=True, model="demo", api_url="https://media.example.org", api_key=secrets.token_hex(16))
            saved = client.put(path, headers=delegated(), json=value)
            assert saved.status_code == 200 and saved.json()["saved"]["api_key"] == "******"
            assert client.get(path, headers=delegated("operator_b")).json()["saved"] is None
            assert client.get(f"{path}/status", headers=delegated("operator_b")).status_code == 200
        path = "/v1/settings?backend=dap"
        assert client.put(path, headers=delegated(), json={"parse_pdf": False}).status_code == 200
        assert client.get(path, headers=delegated("operator_b")).json() == {}
        assert client.put(path, headers=delegated(), json={"user_id": "other"}).status_code == 400
        assert client.get("/v1/mineru/status", headers=delegated()).status_code == 200
        for action in ("test", "check"):
            assert client.post(f"/v1/mineru/{action}", headers=delegated(), json={}).status_code == 400


@pytest.mark.parametrize("formats", [None, ["pdf", "png", "docx", "pptx"], ["pdf", "docx", "pptx", "doc", "ppt"]])
def test_personal_mineru_office_formats_follow_user_and_adapter(enterprise, monkeypatch, formats):
    build, _, providers = enterprise
    dap = providers["dap"]
    original = dap.handle

    def handle(request):
        response = original(request)
        if request.url.path == "/v1/capabilities" and formats is not None:
            return httpx.Response(200, json={**response.json(), "personal_mineru_file_types": formats})
        return response

    monkeypatch.setattr(dap, "handle", handle)
    with build() as client:
        def types(headers, backend="dap"):
            items = client.get("/v1/backends", headers=headers).json()["items"]
            return set(next(row["file_types"] for row in items if row["id"] == backend))

        owner = delegated()
        before = types(owner)
        setting = {"enabled": True, "api_url": "https://mineru.example.org", "mode": "hybrid"}
        client.put("/v1/mineru", headers=owner, json=setting).raise_for_status()
        received = types(owner)
        assert received == before | set(formats or ["pdf", "jpg", "jpeg", "png", "bmp", "webp", "tiff"])
        assert types(delegated("operator_b")) == types(delegated(tenant="org_b")) == before
        assert not {"docx", "pptx"}.intersection(types(owner, "ojw"))
        assert not dap.mineru["enabled"]
        client.put("/v1/mineru", headers=owner, json={**setting, "enabled": False}).raise_for_status()
        assert types(owner) == before


def test_enterprise_denies_other_deployment_settings_and_masks_backend_errors(enterprise):
    build, _, providers = enterprise
    with build() as client:
        owner = delegated(roles=["kb-admin"])
        create(client)
        assert client.get("/v1/audit", headers=owner, params={"user": "operator_b"}).status_code == 403
        assert client.get("/v1/media/asr", headers=owner).json()["saved"] is None
        providers["dap"].down = True
        response = client.get("/v1/kbs", headers=owner)
        assert ids(response) == set()
        assert response.json()["unavailable_backends"][0]["knowledge_bases"] == []
        assert response.json()["unavailable_backends"][0]["error"] == "backend unavailable"


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_da_binding_search_and_expand(enterprise, mode):
    build, policy, providers = enterprise
    with build(mode) as client:
        kb = create(client)
        sid = "engine:sess-1"
        path = f"/v1/trust/sessions/{sid}"
        engine = {"session": sid, "engine_binding": True, "actor": "agent:deepanalyze"}
        tool = {**auth("da-key"), "X-Session-Id": sid, "X-Tenant-Id": "engine", "X-Kb-Scope": kb}
        assert client.put(path, headers=delegated(session=sid)).status_code == 403
        assert client.put(path, headers=delegated(**engine)).status_code == 200
        assert client.put(path, headers=delegated(tenant="org_b", **engine)).status_code == 403
        assert client.delete(path, headers=delegated("operator_b", **engine)).status_code == 403
        providers["dap"].cross_hit = True
        response = client.post("/v1/tools/kb_search", headers=tool, json={"query": "synthetic"})
        assert response.status_code == 200
        assert [hit["kbId"] for hit in response.json()] == [kb]
        assert policy.events[-1]["operation"] == "da:kb_search"
        assert policy.events[-1]["tenant_id"] == "org_a"
        page = {"pageId": "dap_d1:L1"}
        assert client.post("/v1/tools/expand", headers=tool, json=page).json()["content"]
        missing = client.post("/v1/tools/expand", headers=tool, json={"pageId": "dap_hidden:L1"})
        assert missing.status_code == 200 and "error" in missing.json()
        assert policy.events[-1]["result"] == "denied" and policy.events[-1]["status_code"] == 200
        assert not any(path.startswith("/v1/tools/") for _, path, _ in providers["dap"].calls)
        other = {**tool, "X-Tenant-Id": "org_b"}
        assert client.post("/v1/tools/expand", headers=other, json=page).status_code == 403
        policy.disabled.add(("org_a", "operator_a"))
        assert client.post("/v1/tools/expand", headers=tool, json=page).status_code == 403
        policy.disabled.clear()

        def expired_clock():
            return time.time() + 601

        client.app.state.gateway.authz.store.clock = expired_clock
        assert client.post("/v1/tools/expand", headers=tool, json=page).status_code == 401


def test_mcp_uses_same_scope_and_events(enterprise):
    build, policy, _ = enterprise
    with build() as client:
        kb = create(client)
        headers = as_user(token("operator_a", "org_a"), "mcp-key")
        result = _mcp(client, headers, "search_knowledge", query="demo")
        assert kb in result.text
        assert policy.events[-1]["operation"] == "mcp:search_knowledge"
        assert "synthetic-source" in _mcp(client, headers, "show_source", doc_id="dap_d1",
                                          anchor_id="dap_d1:p:1").text
        assert _mcp(client, auth("mcp-key"), "list_knowledge_bases").status_code == 401
        policy.owners.clear()
        assert kb not in _mcp(client, headers, "list_knowledge_bases").text
        assert "synthetic-source" not in _mcp(client, headers, "show_source", doc_id="dap_d1",
                                             anchor_id="dap_d1:p:1").text
        assert policy.events[-1]["result"] == "denied"
        assert policy.events[-1]["operation"] == "mcp:show_source"


def test_jobs_and_uploads_bound_to_actor_and_tenant(enterprise):
    build, policy, providers = enterprise
    owner = delegated()
    job_path = "/v1/jobs/dap_job"
    with build() as client:
        kb = create(client)
        assert client.get(job_path, headers=owner).status_code == 404
        assert client.post(f"/v1/kbs/{kb}/actions/preprocess", headers=owner).json()["job"]["id"] == "dap_job"
        assert client.get(job_path, headers=owner, params={"report": True}).json()["report"] == "synthetic-report"
        upload = client.post("/v1/uploads", headers=owner, json={"kb_id": kb}).json()["upload_id"]
        part = f"/v1/uploads/{upload}/parts/0"
        assert client.put(part, headers=owner, content=b"demo").status_code == 200
        policy.viewers.add((("org_a", "operator_b"), kb))
        for outsider in (delegated("operator_b"), delegated(tenant="org_b")):
            assert client.get(job_path, headers=outsider).status_code == 404
            assert client.post(f"{job_path}/cancel", headers=outsider).status_code == 404
            assert client.put(part, headers=outsider, content=b"other").status_code == 409
        assert client.get(f"/v1/kbs/{kb}/jobs", headers=delegated("operator_b")).json()["items"] == []
        assert len(client.get(f"/v1/kbs/{kb}/jobs", headers=owner).json()["items"]) == 1
        policy.disabled.add(("org_a", "operator_a"))
        assert client.get(job_path, headers=owner).status_code == 403
        assert client.put(part, headers=owner, content=b"other").status_code == 403
        policy.disabled.clear()
        policy.owners.clear()
        assert client.get(job_path, headers=owner).status_code == 404
        assert client.post(f"/v1/uploads/{upload}/complete", headers=owner).status_code == 404
        assert providers["dap"].parts == {0: b"demo"}
    policy.owners[kb] = ("org_a", "operator_a")
    with build() as client:
        assert client.get(job_path, headers=owner).status_code == 200
        providers["dap"].job["kb_id"] = "dap_kb1"
        assert client.get(job_path, headers=owner).status_code == 404
        assert client.post(f"{job_path}/cancel", headers=owner).status_code == 404


def test_failures_are_closed_and_audit_does_not_mask_result(enterprise):
    build, policy, _ = enterprise
    with build() as client:
        owner = delegated()
        for invalid in ("", "    ", "hidden\ntext", "x" * 513):
            assert client.post("/v1/kbs", headers=owner, json={"name": invalid}).status_code == 400
        assert all(path != "/enterprise/v1/kbs" for path, _ in policy.calls)
        policy.fail = "/enterprise/v1/kbs"
        assert client.post("/v1/kbs", headers=owner, json={"name": "demo"}).status_code == 503
        assert policy.events[-1]["result"] == "error"
        assert ids(client.get("/v1/kbs", headers=owner)) == set()
        policy.fail = "/access/v1/search/resource"
        assert client.get("/v1/kbs", headers=owner).status_code == 503
        policy.fail = "/access/v1/evaluation"
        assert client.get("/v1/kbs/dap_kb9", headers=owner).status_code == 503
        policy.fail = "/enterprise/v1/events"
        assert client.get("/v1/kbs/dap_kb9", headers=owner).status_code == 404
        assert client.get("/v1/me", headers=owner).status_code == 200


def test_da_spaces_are_rechecked_before_create(enterprise):
    build, policy, providers = enterprise
    with build() as client:
        owner = delegated()
        policy.spaces["space_a"] = "Example"
        backends = {b["id"]: b for b in client.get("/v1/backends", headers=owner).json()["items"]}
        assert "spaces" not in backends["ojw"]
        assert backends["dap"]["spaces"] == [{"space_id": k, "name": v} for k, v in policy.spaces.items()]
        create_path = "/v1/kbs"
        assert client.post(create_path, headers=owner, json={"name": "demo"}).status_code == 400
        policy.spaces.clear()
        payload = {"name": "demo", "space_id": "space_a", "kb_id": "dap_assigned", "backend": "dap"}
        assert client.post(create_path, headers=owner, json=payload).status_code == 403
        assert not providers["dap"].kbs.get("dap_kb9")
        policy.spaces.update(dap_default="Default", space_a="Example")
        result = client.post(create_path, headers=owner, json=payload)
        assert result.status_code == 201 and result.json()["space_id"] == "space_a"
        registration, = [body for path, body in policy.calls if path == "/enterprise/v1/kbs"]
        assert registration["space_id"] == "space_a" and registration["kb_id"] == "dap_kb9"
        calls = providers["dap"].calls
        creation = next(call for method, path, call in calls if method == "POST" and path == create_path)
        assert creation["body"] == {"name": "demo"}


def test_da_document_only_reader_and_revoke(enterprise):
    build, policy, providers = enterprise
    actor = ("org_a", "operator_b")
    reader = delegated("operator_b")
    dap = providers["dap"]
    with build() as client:
        kb = create(client)
        path = f"/v1/kbs/{kb}"
        doc = "/v1/documents/dap_d2"
        dap.kbs[kb].update(description="hidden", stats={"documents": 2, "completed": 2})
        dap.docs["dap_d1"].update(folder_path="hidden", file_name="hidden.md", summary="hidden")
        dap.docs["dap_d2"] = dict(dap.docs["dap_d1"], id="dap_d2", file_name="visible.md",
                                  title="visible", folder_path="parent/child", summary="visible")
        grant = (actor, kb, "dap_d2")
        policy.grants[grant] = "reader"
        assert client.get(doc, headers=reader).status_code == 404
        page = client.get(f"{path}/documents", params={"limit": 1}, headers=reader).json()
        assert page["total"] == 1 and "hidden" not in str(page)
        assert page["items"][0]["id"] == "dap_d2" and page["items"][0]["can_download"]
        assert policy.documents[kb, "dap_d2"] == "visible.md"
        assert client.get(f"{path}/documents", params={"offset": 1}, headers=reader).json()["items"] == []
        detail = client.get(path, headers=reader).json()
        assert detail == client.get("/v1/kbs", headers=reader).json()["items"][0]
        assert detail["access"]["actions"] == ["read"]
        assert detail["stats"]["documents"] == 1 and "hidden" not in str(detail)
        assert "documents.file" in detail["features"] and "kbs.write" not in detail["features"]
        folders = client.get(f"{path}/folders", headers=reader).json()
        assert [f["path"] for f in folders["items"]] == ["parent", "parent/child"]
        assert folders["stats"] == detail["stats"]
        assert folders["items"][0]["file_types"] == {"md": 1}
        assert client.get(doc, headers=reader).json()["can_download"] is True
        assert client.get(f"{doc}/file", headers=reader).content.startswith(b"%PDF")
        assert client.delete(doc, headers=reader).status_code == 404
        assert client.post(f"{path}/actions/preprocess", headers=reader).status_code == 404
        assert client.post("/v1/uploads", headers=reader, json={"kb_id": kb}).status_code == 404
        assert client.get(doc, headers=delegated("operator_b", tenant="org_b")).status_code == 404
        policy.grants[grant] = "viewer"
        assert client.get(doc, headers=reader).json()["can_download"] is False
        for suffix in ("/file", "/export/md", "/assets/preview"):
            assert client.get(doc + suffix, headers={**reader, "Range": "bytes=1-3"}).status_code == 404
        del policy.grants[grant]
        assert ids(client.get("/v1/kbs", headers=reader)) == set()
        assert client.get(doc, headers=reader).status_code == 404


def test_da_detached_document_excluded_from_all_single_reads_and_aggregates(enterprise):
    build, policy, providers = enterprise
    viewer = delegated("operator_b")
    dap = providers["dap"]
    with build() as client:
        kb = create(client)
        policy.readers.add((("org_a", "operator_b"), kb))
        assert client.get(f"/v1/kbs/{kb}/access", headers=viewer).json()["role"] == "reader"
        path = "/v1/documents/dap_d1"
        assert client.get(f"{path}/file", headers=viewer).status_code == 200
        dap.docs["dap_d1"]["folder_path"] = "parent"
        selection = "/v1/sessions/sess-1/knowledge-context"
        payload = {"kbs": [{"kb_id": kb, "folder": {"path": "parent", "documents": 1}}]}
        assert client.put(selection, headers=viewer, json=payload).status_code == 200
        policy.detached.add("dap_d1")
        assert client.get(selection, headers=viewer).json()["kbs"] == []
        assert client.get(f"/v1/kbs/{kb}/documents", headers=viewer).json() == {"items": [], "total": 0}
        for suffix in ("", "/chunks", "/structure", "/content", "/file", "/views/raw", "/export/md"):
            assert client.get(path + suffix, headers=viewer).status_code == 404
        assert client.get("/v1/evidence/dap_d1:p:1", headers=viewer).status_code == 404
        for suffix in ("/views/timeline", "/wiki/graph", "/wiki/pages", "/wiki/status"):
            assert client.get(f"/v1/kbs/{kb}" + suffix, headers=viewer).status_code == 404
        assert client.get(f"{path}/file", headers=delegated()).status_code == 200
        policy.grants[("org_a", "operator_b"), kb, "dap_d1"] = "viewer"
        assert client.get(f"{path}/content", headers=viewer).status_code == 200
        assert client.get(f"{path}/file", headers=viewer).status_code == 404


def test_da_paginate_after_filter_and_batch_check(enterprise, monkeypatch):
    build, policy, providers = enterprise
    dap = providers["dap"]
    with build() as client:
        kb = create(client)
        rows = [dict(dap._doc(dap.docs["dap_d1"]), id=f"dap_row{i}", file_name=f"{i}.md") for i in range(503)]
        path = f"/v1/kbs/{kb}/documents"
        handle = dap.handle

        def paged(req):
            if req.url.path != path:
                return handle(req)
            start, limit = int(req.url.params["offset"]), int(req.url.params["limit"])
            assert req.url.params["q"] == "md" and req.url.params["include_summary"] == "false"
            return dap._json({"total": len(rows), "items": rows[start:start + limit]})

        monkeypatch.setattr(dap, "handle", paged)
        actor = ("org_a", "operator_b")
        policy.grants[actor, kb, "dap_row101"] = "viewer"
        policy.grants[actor, kb, "dap_row502"] = "reader"
        params = {"q": "md", "offset": 1, "limit": 1, "include_summary": False}
        result = client.get(path, headers=delegated("operator_b"), params=params).json()
        assert result["total"] == 2
        assert result["items"] == [dict(rows[502], can_download=True, can_update=False, can_delete=False)]
        batches = [len(b["doc_ids"]) for p, b in policy.calls if p.endswith("documents/check")]
        assert max(batches) <= 200 and sum(batches) == len(rows)
        assert policy.documents[kb, "dap_row502"] == "502.md"
        policy.permissions[actor, kb] = {"kb.view", "kb.retrieve", "kb.update", "kb.remove_document"}
        policy.detached.add("dap_row101")
        result = client.get(path, headers=delegated("operator_b"),
                            params={**params, "offset": 0, "limit": 500}).json()
        assert len(result["items"]) == 500
        assert result["items"][100]["can_update"] and result["items"][100]["can_delete"]
        assert not result["items"][101]["can_update"] and not result["items"][101]["can_delete"]
        mutable = [b for p, b in policy.calls if p.endswith("documents/mutable")]
        for action in ("update", "delete"):
            assert [len(b["doc_ids"]) for b in mutable if b["action"] == action] == [200, 200, 100]
        rows[0]["kb_id"] = "dap_other"
        assert client.get(path, headers=delegated("operator_b"), params=params).status_code == 404


@pytest.mark.parametrize("mode", ["off", "shadow", "enforce"])
def test_da_check_unavailable_and_private_fallback(enterprise, mode):
    build, policy, _ = enterprise
    with build(mode) as client:
        kb = create(client)
        policy.readers.add((("org_a", "operator_b"), kb))
        path = "/v1/documents/dap_d1/file"
        assert client.get(path, headers=delegated("operator_b")).status_code == (200 if mode == "enforce" else 404)
        policy.fail = "/enterprise/v1/documents/check"
        assert client.get(path, headers=delegated()).status_code == (503 if mode == "enforce" else 200)
        assert any(p == policy.fail for p, _ in policy.calls) == (mode != "off")


def test_da_invalid_document_decision_is_unavailable(enterprise, monkeypatch):
    build, policy, _ = enterprise
    with build() as client:
        create(client)
        for decision in (
            {"read": [], "download": []},
            {"restricted": "false", "read": ["dap_d1"], "download": []},
            {"restricted": True, "read": ["dap_other"], "download": []},
            {"restricted": True, "read": [], "download": ["dap_d1"]},
        ):
            monkeypatch.setattr(policy, "check", lambda *args, decision=decision: decision)
            assert client.get("/v1/documents/dap_d1/file", headers=delegated()).status_code == 503


def test_enterprise_trust_configuration():
    with pytest.raises(ValueError):
        trust_from(Settings(enterprise=True, trust_jwks_url="", authz_url=""))
    trust = trust_from(Settings(enterprise=True, trust_mode="off", trust_jwks_url="https://issuer.example.com/jwks",
                                authz_url="https://policy.example.com", authz_key=SecretStr(secrets.token_urlsafe())))
    assert trust.enabled and trust.require_qualified_binding


async def test_kb_manager_plugin_round_trip(enterprise, monkeypatch):
    """Run the repository plugin's RPC handler and actual header hook against the ASGI app."""
    build, policy, _ = enterprise
    path = Path(__file__).resolve().parents[3] / "swarm-kb-plugin/plugin/kb-manager/extension.py"
    sdk = SimpleNamespace(ApplicationPluginExtension=object, FrontendContribution=object)
    monkeypatch.setitem(sys.modules, "jiuwenswarm.extensions.sdk", sdk)
    spec = importlib.util.spec_from_file_location("synthetic_kb_manager", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    plugin = module.KbManagerPlugin()
    app = build().app
    plugin._delegation.token = AsyncMock(return_value=token("operator_a", "org_a", scope=module.SCOPE))
    channel = SimpleNamespace(send_response=AsyncMock())

    async def rpc_call(method, **params):
        await plugin._rpc_handler(channel, method)(None, "request", params, None)
        answer = channel.send_response.call_args.kwargs
        assert answer["ok"]
        return answer["payload"]["result"]

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), headers=auth(), base_url="https://gateway.example.com",
        event_hooks={"request": [module._stamp_delegation]},
    ) as plugin._client:
        assert (await rpc_call("status"))["me"]["tenant_id"] == "org_a"
        kb = await rpc_call("kbs.create", backend="dap", name="demo")
        assert kb["access"]["role"] == "owner"
        assert (await rpc_call("kbs.list"))["items"][0]["id"] == kb["id"]
        assert await rpc_call("shares.list", kb_id=kb["id"]) == policy.share_options
        target = {"kb_id": kb["id"], "subject_type": "user", "subject_id": "operator_b"}
        shared = await rpc_call("shares.change", **target, role_id="viewer", version=1, remove=False)
        assert shared == {"recorded": True}
        assert await rpc_call("shares.change", **target, remove=True) == {"recorded": True}
        result = await rpc_call("search", query="demo", kb_ids=[kb["id"]])
        doc_id = result["items"][0]["doc_id"]
        assert (await rpc_call("docs.get", doc_id=doc_id))["kb_id"] == kb["id"]
        assert (await rpc_call("docs.chunks", doc_id=doc_id))["items"]
        assert await rpc_call("docs.content", doc_id=doc_id, level="L1")
        plugin._delegation.token.return_value = token("operator_a", "org_b", scope=module.SCOPE)
        assert (await rpc_call("kbs.list"))["items"] == []
