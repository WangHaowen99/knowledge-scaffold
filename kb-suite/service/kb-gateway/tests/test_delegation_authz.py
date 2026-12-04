"""Delegation tokens (swarm-trust/v1) judged by the permission service on ``authz: true`` backends."""

from __future__ import annotations

import json
import secrets
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import SecretStr

from kb_gateway.access import Access
from kb_gateway.api.app import create_app
from kb_gateway.auth import KeyRing, parse_keys
from kb_gateway.authz import Authorization
from kb_gateway.config import Settings, parse_backends
from kb_gateway.deps import State
from kb_gateway.registry import Registry
from kb_gateway.trust import Trust, Verifier, parse_jwks

from conftest import KEYS, auth
from test_trust import AUDIENCE, ISSUER, _jwks, as_user, token

USER_ISSUER = "https://issuer.example.com"


class Policy:
    """The permission service: which user may do what on which knowledge base, and every request it got."""

    def __init__(self, rsa_key) -> None:
        self.key = secrets.token_urlsafe(32)
        self.rsa_key = rsa_key
        self.allowed: dict[str, set[str]] = {}
        self.calls: list[tuple[str, dict]] = []

    def grant(self, user: str, *kb_ids: str) -> None:
        self.allowed.setdefault(user, set()).update(kb_ids)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/jwks.json":
            jwk = {**jwt.algorithms.RSAAlgorithm.to_jwk(self.rsa_key.public_key(), as_dict=True),
                   "kid": "0", "alg": "RS256", "use": "sig"}
            return httpx.Response(200, json={"keys": [jwk]})
        assert request.headers["authorization"] == f"Bearer {self.key}"
        body = json.loads(request.content)
        path = request.url.path.removeprefix("/access/v1/")
        self.calls.append((path, body))
        if path == "unauthenticated":
            return httpx.Response(200, json={"recorded": True})
        allowed = self.allowed.get(body["subject"]["id"], set())
        if path == "search/resource":
            return httpx.Response(200, json={"results": [{"type": "kb", "id": kb} for kb in sorted(allowed)]})
        decisions = [{"decision": entry["resource"]["id"] in allowed} for entry in body["evaluations"]]
        return httpx.Response(200, json={"evaluations": decisions})

    def subjects(self) -> set[str]:
        return {body["subject"]["id"] for path, body in self.calls if "subject" in body}


@pytest.fixture(scope="module")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def policy(rsa_key):
    return Policy(rsa_key)


@pytest.fixture
def gateway(env, providers, policy, tmp_path, monkeypatch):
    monkeypatch.setenv("KBGW_STATE_DIR", str(tmp_path / "state"))
    from kb_gateway import config

    config.get_settings.cache_clear()

    def create(mode: str = "enforce") -> tuple[TestClient, State]:
        hosts = {f"{name}.example.com": provider for name, provider in providers.items()}
        transport = httpx.MockTransport(lambda request: hosts[request.url.host].handle(request))
        configs = parse_backends({"backends": [
            {"id": "kbs", "base_url": "https://kbs.example.com", "credential_env": "KBS_CRED", "default": True},
            {"id": "wk", "base_url": "https://wk.example.com", "credential_env": "WK_CRED", "id_prefix": "wk_",
             "authz": True},
        ]})
        authorization = Authorization(
            Settings(authz_mode=mode, user_issuer=USER_ISSUER, user_jwks_url=f"{USER_ISSUER}/jwks.json",
                     authz_url="https://policy.example.com", authz_key=SecretStr(policy.key), authz_timeout=0.5),
            httpx.MockTransport(policy.handle),
        )
        state = State(registry=Registry.from_configs(configs, transport=transport), keys=KeyRing(parse_keys(KEYS)),
                      authz=authorization,
                      trust=Trust(mode="required", verifier=Verifier("", ISSUER, AUDIENCE, keys=parse_jwks(_jwks())),
                                  required_keys=frozenset({"plugin", "mcp", "da"})))
        return TestClient(create_app(state)), state

    return create


def end_user(rsa_key, user: str) -> str:
    claims = {"iss": USER_ISSUER, "aud": "knowledge-scaffold", "sub": user, "typ": "access",
              "exp": int(time.time()) + 60}
    return "Bearer " + jwt.encode(claims, rsa_key, algorithm="RS256", headers={"kid": "0"})


def kb_ids(response) -> set[str]:
    return {kb["id"] for kb in response.json()["items"]}


def test_enforce_lists_what_the_permission_service_allows(gateway, policy):
    client, _ = gateway("enforce")
    with client:
        assert kb_ids(client.get("/v1/kbs", headers=as_user(token("alice")))) == {"kb1"}
        policy.grant("alice", "wk_kb1")
        listed = client.get("/v1/kbs", headers=as_user(token("alice"))).json()["items"]
    assert {kb["id"] for kb in listed} == {"kb1", "wk_kb1"}
    wk = next(kb for kb in listed if kb["id"] == "wk_kb1")
    assert wk["access"] == {"role": None, "shared": None, "owner": None, "managed_by": "authz"}
    assert policy.subjects() == {"alice"}


def test_enforce_ignores_the_local_table_for_governed_knowledge_bases(gateway, policy):
    client, state = gateway("enforce")
    with client:
        # private to bob in access.py; the permission service lets alice in, and its answer counts
        state.access.put(Access("wk_kb1", "default", owner="bob"), "bob")
        policy.grant("alice", "wk_kb1")
        assert client.get("/v1/kbs/wk_kb1", headers=as_user(token("alice"))).status_code == 200
        assert client.get("/v1/documents/wk_d1", headers=as_user(token("alice"))).status_code == 200
        # bob owns it locally but the permission service says no: hidden as missing
        assert client.get("/v1/kbs/wk_kb1", headers=as_user(token("bob"))).status_code == 404
        # knowledge bases of other backends keep the local table
        state.access.put(Access("kb1", "default", owner="bob"), "bob")
        assert client.get("/v1/kbs/kb1", headers=as_user(token("alice"))).status_code == 403


def test_shadow_keeps_the_local_table_and_asks_the_permission_service(gateway, policy):
    client, state = gateway("shadow")
    with client:
        state.access.put(Access("wk_kb1", "default", owner="bob"), "bob")
        policy.grant("alice", "wk_kb1")
        assert client.get("/v1/kbs/wk_kb1", headers=as_user(token("alice"))).status_code == 403
        assert client.get("/v1/kbs/wk_kb1", headers=as_user(token("bob"))).status_code == 200
    assert "bob" in policy.subjects()


def test_decisions_carry_trace_and_participant(gateway, policy):
    client, _ = gateway("enforce")
    policy.grant("alice", "wk_kb1")
    with client:
        response = client.get("/v1/kbs/wk_kb1",
                              headers=as_user(token("alice", actor="agent:deepanalyze", trace="a" * 32)))
    assert response.status_code == 200
    contexts = [body["context"] for path, body in policy.calls if path == "evaluations"]
    assert contexts and all(c["trace"] == "a" * 32 and c["participant"] == "agent:deepanalyze" for c in contexts)


def test_token_scope_still_caps_what_the_user_may_do(gateway, policy):
    client, _ = gateway("enforce")
    policy.grant("alice", "wk_kb1")
    with client:
        read_only = as_user(token("alice", scope="kb:read"))
        assert client.post("/v1/kbs/wk_kb1/documents/text", headers=read_only,
                           json={"title": "t", "content": "c"}).status_code == 403
        writer = as_user(token("alice"))
        written = client.post("/v1/kbs/wk_kb1/documents/text", headers=writer, json={"title": "t", "content": "c"})
    # past both checks: the synthetic backend itself has no text ingest
    assert written.status_code == 501
    eval_pairs = []
    for path, body in policy.calls:
        if path == "evaluations":
            eval_pairs.append((body["action"]["name"], body["subject"]["id"]))
    assert ("kb.write", "alice") in eval_pairs


def test_a_bound_da_session_is_judged_as_its_user(gateway, policy):
    client, _ = gateway("enforce")
    policy.grant("alice", "wk_kb1")
    with client:
        bound = client.put("/v1/trust/sessions/s1", headers=as_user(token("alice", actor="agent:deepanalyze")))
        assert bound.status_code == 200
        da = {**auth("da-key"), "X-Session-Id": "s1"}
        assert client.get("/v1/kbs/wk_kb1", headers=da).status_code == 200
        assert client.get("/v1/kbs/wk_kb1", headers={**auth("da-key"), "X-Session-Id": "s2"}).status_code != 200
    assert policy.subjects() == {"alice"}


def test_sharing_of_governed_knowledge_bases_lives_in_the_backend(gateway, policy):
    client, _ = gateway("enforce")
    policy.grant("alice", "wk_kb1")
    with client:
        shown = client.get("/v1/kbs/wk_kb1/access", headers=as_user(token("alice")))
        assert shown.json() == {"kb_id": "wk_kb1", "managed_by": "authz", "role": None}
        assert client.get("/v1/kbs/wk_kb1/access", headers=as_user(token("bob"))).status_code == 404
        changed = client.put("/v1/kbs/wk_kb1/access", headers=as_user(token("alice")),
                             json={"members": [], "tenant_read": True})
        assert changed.status_code == 409


def test_end_user_token_must_name_the_delegation_user(gateway, policy, rsa_key):
    client, _ = gateway("enforce")
    policy.grant("alice", "wk_kb1")
    with client:
        same = {**as_user(token("alice")), "X-End-User-Token": end_user(rsa_key, "alice")}
        assert client.get("/v1/kbs/wk_kb1", headers=same).status_code == 200
        other = {**as_user(token("alice")), "X-End-User-Token": end_user(rsa_key, "mallory")}
        assert client.get("/v1/kbs/wk_kb1", headers=other).status_code == 401


def test_knowledge_context_enforces_authz_for_governed_knowledge_bases(gateway, policy):
    client, _ = gateway("enforce")
    path = "/v1/sessions/sess-1/knowledge-context"
    alice = as_user(token("alice"))
    policy.grant("alice", "wk_kb1")
    with client:
        assert client.put(path, headers=alice, json={"kbs": [{"kb_id": "wk_kb2"}]}).status_code == 404
        saved = client.put(path, headers=alice, json={"kbs": [{"kb_id": "kb1"}, {"kb_id": "wk_kb1"}]})
        assert saved.status_code == 200
        assert [ref["kb_id"] for ref in saved.json()["kbs"]] == ["kb1", "wk_kb1"]
        policy.allowed["alice"].discard("wk_kb1")
        reloaded = client.get(path, headers=alice)
        assert reloaded.status_code == 200
        assert [ref["kb_id"] for ref in reloaded.json()["kbs"]] == ["kb1"]

