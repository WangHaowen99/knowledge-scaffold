"""Delegation tokens, per-knowledge-base access and the decision log (contract swarm-trust/v1)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kb_gateway.access import Access
from kb_gateway.api import mcp_server
from kb_gateway.deps import resolve, set_state
from kb_gateway.trust import Trust, Verifier, parse_jwks

from conftest import auth, da, make_client

ISSUER, AUDIENCE = "swarm", "kb-gateway"
SIGNING = Ed25519PrivateKey.generate()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwks(key=SIGNING) -> dict:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": _b64(raw), "kid": "k1"}]}


def token(user="alice", tenant="default", *, groups=(), roles=(), scope="kb:read kb:write kb:manage",
          actor="plugin:kb-manager", aud=AUDIENCE, iss=ISSUER, ttl=600, key=SIGNING, typ="deleg+jwt",
          trace="t-1", kid="k1", session="sess-1", engine_binding=False) -> str:
    now = int(time.time())
    header = {"alg": "EdDSA", "typ": typ, "kid": kid}
    claims = {"iss": iss, "aud": aud, "sub": user, "tenant": tenant, "groups": list(groups), "roles": list(roles),
              "act": {"sub": actor}, "scope": scope, "sid": session, "trace": trace, "iat": now, "exp": now + ttl,
              "gnt": now + 3600, "jti": uuid.uuid4().hex}
    if engine_binding:
        claims["engine_binding"] = True
    signing_input = ".".join(_b64(json.dumps(p).encode()) for p in (header, claims))
    return signing_input + "." + _b64(key.sign(signing_input.encode()))


def as_user(tok: str, key: str = "plugin-key") -> dict:
    return {**auth(key), "X-Delegation-Token": tok}


@pytest.fixture
def trusted(env, providers, tmp_path, monkeypatch):
    """The test gateway with trust on (``optional``) and the test issuer's key."""

    def build(mode="optional", *, qualified_binding=False):
        trust = Trust(mode=mode, verifier=Verifier("", ISSUER, AUDIENCE, keys=parse_jwks(_jwks())),
                      required_keys=frozenset({"plugin", "mcp", "da"}),
                      require_qualified_binding=qualified_binding)
        return make_client(env, providers, tmp_path, monkeypatch, trust=trust)

    return build


def ids(resp) -> set[str]:
    return {kb["id"] for kb in resp.json()["items"]}


def test_bad_tokens_are_refused(trusted):
    with trusted() as client:
        forged = token(key=Ed25519PrivateKey.generate())
        for bad, why in [(forged, "signature"), (token(aud="swarm"), "audience"), (token(iss="other"), "issuer"),
                         (token(ttl=-120), "expired"), (token(typ="JWT"), "not a delegation token"),
                         ("a.b", "malformed")]:
            resp = client.get("/v1/kbs", headers=as_user(bad))
            assert resp.status_code == 401, why
            assert why in resp.json()["error"]["message"]


def test_without_a_token_a_key_keeps_its_reach_unless_required(trusted):
    with trusted("optional") as client:
        assert ids(client.get("/v1/kbs", headers=auth())) == {"kb1", "wk_kb1"}
    with trusted("required") as client:
        # no user: the call works but reaches no knowledge base and changes nothing
        assert ids(client.get("/v1/kbs", headers=auth())) == set()
        assert client.get("/v1/kbs/kb1", headers=auth()).status_code == 403
        assert client.get("/v1/documents/d1", headers=auth()).status_code == 403
        assert client.post("/v1/kbs", headers=auth(), json={"name": "x"}).status_code == 403
        assert client.put("/v1/mineru", headers=auth(),
                          json={"enabled": False, "api_url": "", "mode": "pipeline"}).status_code == 403


def test_legacy_knowledge_bases_are_visible_in_their_tenant_only(trusted):
    with trusted() as client:
        assert ids(client.get("/v1/kbs", headers=as_user(token()))) == {"kb1", "wk_kb1"}
        assert ids(client.get("/v1/kbs", headers=as_user(token("carol", tenant="tenant-b")))) == set()
        # legacy: readable by the tenant, managed by kb-admins only
        assert client.patch("/v1/kbs/kb1", headers=as_user(token()), json={"name": "x"}).status_code == 403
        assert client.patch("/v1/kbs/kb1", headers=as_user(token(roles=["kb-admin"])),
                            json={"name": "x"}).status_code == 200


def test_new_knowledge_base_is_private_until_shared(trusted, providers):
    with trusted() as client:
        resp = client.post("/v1/kbs", headers=as_user(token()), json={"name": "财务资料"})
        assert resp.status_code == 201
        kb_id = resp.json()["id"]
        providers["kbs"].kbs[kb_id] = {"id": kb_id, "name": "财务资料", "description": "", "config": {}, "stats": {}}
        mine = client.get("/v1/kbs", headers=as_user(token())).json()["items"]
        assert {kb["id"]: kb["access"]["role"] for kb in mine}[kb_id] == "owner"
        bob = as_user(token("bob", groups=["finance"]))
        assert kb_id not in ids(client.get("/v1/kbs", headers=bob))
        assert client.get(f"/v1/kbs/{kb_id}", headers=bob).status_code == 403
        # bob cannot share it to himself
        assert client.put(f"/v1/kbs/{kb_id}/access", headers=bob,
                          json={"members": [{"type": "user", "id": "bob", "role": "owner"}]}).status_code == 403
        shared = client.put(f"/v1/kbs/{kb_id}/access", headers=as_user(token()),
                            json={"members": [{"type": "group", "id": "finance", "role": "viewer"}]})
        assert shared.status_code == 200 and shared.json()["members"][0]["id"] == "finance"
        assert kb_id in ids(client.get("/v1/kbs", headers=bob))
        assert client.get(f"/v1/kbs/{kb_id}/access", headers=bob).json()["role"] == "viewer"
        # a viewer cannot write; an editor can
        assert client.post(f"/v1/kbs/{kb_id}/documents", headers=bob,
                           files={"file": ("a.txt", b"x")}).status_code == 403
        client.put(f"/v1/kbs/{kb_id}/access", headers=as_user(token()),
                   json={"members": [{"type": "user", "id": "bob", "role": "editor"}]})
        assert client.post(f"/v1/kbs/{kb_id}/documents", headers=bob,
                           files={"file": ("a.txt", b"x")}).status_code == 201
        # only a kb-admin may hand the knowledge base to another owner
        assert client.put(f"/v1/kbs/{kb_id}/access", headers=as_user(token()),
                          json={"owner": "bob"}).status_code == 403
        assert client.put(f"/v1/kbs/{kb_id}/access", headers=as_user(token("root", roles=["kb-admin"])),
                          json={"owner": "bob"}).json()["owner"] == "bob"


def test_token_scopes_narrow_the_key(trusted):
    with trusted() as client:
        reader = as_user(token(scope="kb:read", roles=["kb-admin"]))
        assert client.get("/v1/kbs", headers=reader).status_code == 200
        assert client.post("/v1/kbs", headers=reader, json={"name": "x"}).status_code == 403
        # the token cannot widen the key: the MCP key has no manage capability
        assert client.post("/v1/kbs", headers=as_user(token(roles=["kb-admin"]), "mcp-key"),
                           json={"name": "x"}).status_code == 403


def test_documents_follow_their_knowledge_base(trusted):
    with trusted() as client:
        outsider = as_user(token("carol", tenant="tenant-b"))
        assert client.get("/v1/documents/d1", headers=outsider).status_code == 403
        assert client.get("/v1/documents/d1/file", headers=outsider).status_code == 403
        assert client.get("/v1/documents/d1", headers=as_user(token())).status_code == 200
        assert client.delete("/v1/documents/d1", headers=as_user(token())).status_code == 403


def test_search_covers_only_readable_knowledge_bases(trusted, providers):
    with trusted() as client:
        outsider = as_user(token("carol", tenant="tenant-b"))
        assert client.post("/v1/search", headers=outsider, json={"query": "压力"}).status_code == 403
        assert client.post("/v1/search", headers=outsider, json={"query": "压力", "kb_ids": ["kb1"]}).status_code == 403
        assert client.post("/v1/search", headers=as_user(token()), json={"query": "压力"}).status_code == 200


def test_deployment_settings_need_a_kb_admin(trusted):
    with trusted() as client:
        body = {"enabled": False, "api_url": "", "mode": "pipeline"}
        assert client.put("/v1/mineru", headers=as_user(token()), json=body).status_code == 403
        assert client.put("/v1/mineru", headers=as_user(token(roles=["kb-admin"])), json=body).status_code == 200


def test_da_session_binding(trusted):
    with trusted("required") as client:
        # an unbound DA session cannot act for anybody
        assert client.post("/v1/tools/kb_search", headers=da("kb1"), json={"query": "x"}).status_code == 403
        resp = client.put("/v1/trust/sessions/s1", headers=as_user(token("carol", tenant="tenant-b",
                                                                         actor="agent:deepanalyze"), "mcp-key"))
        assert resp.status_code == 200 and resp.json()["user"] == "carol"
        # carol's tenant has no knowledge base: DA's declared scope is cut to nothing
        assert client.post("/v1/tools/kb_search", headers=da("kb1"), json={"query": "x"}).status_code == 403
        client.put("/v1/trust/sessions/s1", headers=as_user(token(actor="agent:deepanalyze"), "mcp-key"))
        assert client.post("/v1/tools/kb_search", headers=da("kb1"), json={"query": "x"}).status_code == 200
        # someone else cannot drop alice's binding
        assert client.delete("/v1/trust/sessions/s1", headers=as_user(token("bob"), "mcp-key")).status_code == 403


def test_enterprise_binding_requires_engine_delegation_for_exact_session(trusted):
    with trusted("required", qualified_binding=True) as client:
        path = "/v1/trust/sessions/synthetic-enterprise-session"
        ordinary = token(session="synthetic-enterprise-session")
        assert client.put(path, headers=as_user(ordinary, "mcp-key")).status_code == 403
        mismatched = token(session="another-session", engine_binding=True)
        assert client.put(path, headers=as_user(mismatched, "mcp-key")).status_code == 403
        qualified = token(session="synthetic-enterprise-session", engine_binding=True)
        result = client.put(path, headers=as_user(qualified, "mcp-key"))
        assert result.status_code == 200
        assert result.json()["session_id"] == "synthetic-enterprise-session"


def test_mcp_connection_for_a_user(trusted):
    with trusted() as client:
        gateway = client.app.state.gateway
        set_state(gateway)
        headers = {"authorization": "Bearer mcp-key", "x-delegation-token": token("carol", tenant="tenant-b")}
        principal = asyncio.run(resolve(headers))
        ctx = mcp_server._principal.set(principal)
        try:
            listed = json.loads(asyncio.run(mcp_server.list_knowledge_bases()))
            assert listed["total"] == 0
        finally:
            mcp_server._principal.reset(ctx)


def test_decisions_are_logged_with_the_trace(trusted):
    with trusted() as client:
        client.delete("/v1/documents/d1", headers=as_user(token(trace="trace-42")))
        mine = client.get("/v1/audit", headers=as_user(token())).json()["items"]
        assert any(e["trace"] == "trace-42" and e["outcome"] == "denied" for e in mine)
        assert client.get("/v1/audit?user=bob", headers=as_user(token())).status_code == 403
        admin = client.get("/v1/audit?trace=trace-42", headers=as_user(token("root", roles=["kb-admin"]))).json()
        assert admin["items"] and all(e["user"] == "alice" for e in admin["items"])


def test_jwks_is_fetched_once_and_again_for_a_new_key(monkeypatch):
    calls = []

    class FakeResponse:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self.data

    rotated = Ed25519PrivateKey.generate()
    served = [_jwks()]

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            calls.append(url)
            return FakeResponse(served[0])

    import kb_gateway.trust as trust_mod

    monkeypatch.setattr(trust_mod.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(trust_mod, "JWKS_MIN_REFRESH_S", 0.0)
    verifier = Verifier("https://swarm.example.com/jwks", ISSUER, AUDIENCE)
    assert asyncio.run(verifier.verify(token())).user == "alice"
    assert asyncio.run(verifier.verify(token())).user == "alice"
    assert len(calls) == 1
    raw = rotated.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    served[0] = {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": _b64(raw), "kid": "k2"}]}
    assert asyncio.run(verifier.verify(token(key=rotated, kid="k2"))).user == "alice"
    assert len(calls) == 2


def test_trust_needs_a_jwks_url():
    with pytest.raises(ValueError):
        Trust(mode="required")
    with pytest.raises(ValueError):
        Trust(mode="sometimes", verifier=Verifier("", ISSUER, AUDIENCE))


def test_trust_is_off_by_default():
    assert not Trust().enabled


def test_contract_vectors():
    """The fixed samples in contracts/swarm-trust/v1/tests/vectors.json."""
    from pathlib import Path

    from kb_gateway.auth import AuthError
    from kb_gateway.trust import decode

    vectors = json.loads((Path(__file__).resolve().parents[3] / "contracts/swarm-trust/v1/tests/vectors.json")
                         .read_text(encoding="utf-8"))
    keys = parse_jwks(vectors["jwks"])
    for case in vectors["cases"]:
        if case["expect"] == "valid":
            claims = decode(case["token"], keys, issuer=vectors["issuer"], audience=vectors["audience"],
                            now=vectors["now"])
            assert claims == vectors["valid_claims"]
        else:
            with pytest.raises(AuthError):
                decode(case["token"], keys, issuer=vectors["issuer"], audience=vectors["audience"], now=vectors["now"])


def _metadata_calls(providers):
    return [call for provider in providers.values() for call in provider.calls
            if call[:2] == ("GET", "/v1/kbs")]


def test_known_base_and_metadata_do_not_enumerate_other_backends(trusted, providers):
    with trusted() as client:
        headers = as_user(token())
        for path in ("/v1/backends", "/v1/me", "/v1/kbs/kb1", "/v1/kbs/kb1/documents", "/v1/documents/d1"):
            assert client.get(path, headers=headers).status_code == 200
        assert _metadata_calls(providers) == []
        outsider = as_user(token("user_b", tenant="tenant-b"))
        for path in ("/v1/kbs/kb1", "/v1/kbs/kb1/documents", "/v1/documents/d1"):
            assert client.get(path, headers=outsider).status_code == 403
        assert _metadata_calls(providers) == []


def test_menu_lists_once_and_rechecks_acl_for_cached_metadata(trusted, providers):
    with trusted() as client:
        headers = as_user(token())
        assert ids(client.get("/v1/kbs", headers=headers)) == {"kb1", "wk_kb1"}
        assert len(_metadata_calls(providers)) == 2
        client.app.state.gateway.access.put(Access("kb1", "default", owner="user_b"), "user_b")
        assert ids(client.get("/v1/kbs", headers=headers)) == {"wk_kb1"}
        assert client.get("/v1/kbs/kb1/documents", headers=headers).status_code == 403
        assert len(_metadata_calls(providers)) == 2
        outsider = as_user(token("user_c", tenant="tenant-b"))
        assert ids(client.get("/v1/kbs", headers=outsider)) == set()
        assert len(_metadata_calls(providers)) == 2


def test_offline_backend_names_follow_current_user_permissions(trusted):
    with trusted() as client:
        owner = as_user(token())
        assert "wk_kb1" in ids(client.get("/v1/kbs", headers=owner))
        client.app.state.gateway.registry.by_id["wk"].healthy = False
        entries = client.get("/v1/kbs", headers=owner).json()["unavailable_backends"]
        assert entries[0]["knowledge_bases"][0]["id"] == "wk_kb1"
        outsider = as_user(token("user_b", tenant="tenant-b"))
        entries = client.get("/v1/kbs", headers=outsider).json()["unavailable_backends"]
        assert entries[0]["knowledge_bases"] == []
