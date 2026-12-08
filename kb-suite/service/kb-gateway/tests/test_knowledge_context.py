"""Synthetic native-agent context persistence and tenant/user/session isolation."""

from __future__ import annotations

import pytest

from kb_gateway.access import Access
from kb_gateway.trust import Trust, Verifier, parse_jwks

from conftest import auth, make_client
from test_trust import AUDIENCE, ISSUER, _jwks, as_user, token

PATH = "/v1/sessions/sess-1/knowledge-context"


@pytest.fixture
def context_client(env, providers, tmp_path, monkeypatch):
    def build(mode="required"):
        trust = Trust(mode=mode, verifier=Verifier("", ISSUER, AUDIENCE, keys=parse_jwks(_jwks())),
                      required_keys=frozenset({"plugin", "mcp", "da"}))
        return make_client(env, providers, tmp_path, monkeypatch, trust=trust)

    return build


def test_native_context_persists_and_uses_backend_names(context_client, providers):
    headers = as_user(token("operator_a", scope="kb:read"), "mcp-key")
    with context_client() as client:
        assert client.get(PATH, headers=headers).status_code == 404
        result = client.put(PATH, headers=headers, json={"kbs": [
            {"kb_id": "kb1", "name": "untrusted label", "folder": {
                "path": "synthetic/folder", "name": "untrusted folder", "documents": 2}},
        ]})
        assert result.status_code == 200
        assert result.json() == {"agent": None, "kbs": [{
            "kb_id": "kb1", "name": providers["kbs"].kbs["kb1"]["name"],
            "folder": {"path": "synthetic/folder", "name": "folder", "documents": 2},
        }], "package": None, "connectors": [], "locked": False}
    with context_client() as recreated:
        providers["kbs"].kbs["kb1"]["name"] = "Synthetic renamed KB"
        assert recreated.get(PATH, headers=headers).json()["kbs"][0]["name"] == "Synthetic renamed KB"
        assert recreated.put(PATH, headers=headers, json={"kbs": []}).status_code == 200
    with context_client() as recreated:
        assert recreated.get(PATH, headers=headers).json()["kbs"] == []


@pytest.mark.parametrize("other", [
    {"user": "operator_b"}, {"user": "operator_a", "tenant": "tenant-b"},
])
def test_cannot_read_or_overwrite_another_owner(context_client, other):
    with context_client() as client:
        owner = as_user(token("operator_a"))
        outsider = as_user(token(**other))
        assert client.put(PATH, headers=owner, json={"kbs": []}).status_code == 200
        assert client.get(PATH, headers=outsider).status_code == 403
        assert client.put(PATH, headers=outsider, json={"kbs": []}).status_code == 403
        assert client.get(PATH, headers=owner).json()["kbs"] == []


@pytest.mark.parametrize("mode", ["optional", "required"])
def test_explicit_delegation_must_name_requested_session(context_client, mode):
    with context_client(mode) as client:
        headers = as_user(token("operator_a"))
        assert client.get(PATH, headers=auth()).status_code == 401
        assert client.put(PATH, headers=auth(), json={"kbs": []}).status_code == 401
        other = "/v1/sessions/sess-2/knowledge-context"
        assert client.get(other, headers=headers).status_code == 403
        assert client.put(other, headers=headers, json={"kbs": []}).status_code == 403
        # A bound engine session is intentionally insufficient for persistent composer settings.
        assert client.put("/v1/trust/sessions/engine-session", headers=headers).status_code == 200
        bound = {**auth("da-key"), "X-Session-Id": "engine-session"}
        assert client.put(PATH, headers=bound, json={"kbs": []}).status_code == 401


def test_permissions_are_checked_on_save_and_after_they_change(context_client, providers):
    with context_client() as client:
        gateway = client.app.state.gateway
        headers = as_user(token("operator_a"))
        outsider = as_user(token("operator_a", tenant="tenant-b"))
        assert client.put(PATH, headers=outsider, json={"kbs": [{"kb_id": "kb1"}]}).status_code == 403
        assert client.put(PATH, headers=headers, json={"kbs": [{"kb_id": "kb1"}, {"kb_id": "wk_kb1"}]}).status_code == 200
        gateway.access.put(Access("kb1", "default", owner="operator_b"), "operator_b")
        assert [ref["kb_id"] for ref in client.get(PATH, headers=headers).json()["kbs"]] == ["wk_kb1"]
        assert client.put(PATH, headers=headers, json={"kbs": [{"kb_id": "kb1"}]}).status_code == 403
        providers["wk"].kbs.clear()
        assert client.get(PATH, headers=headers).json()["kbs"] == []


def test_temporary_backend_error_does_not_replace_saved_selection(context_client, providers):
    with context_client() as client:
        headers = as_user(token("operator_a"))
        assert client.put(PATH, headers=headers, json={"kbs": [{"kb_id": "kb1"}]}).status_code == 200
        providers["kbs"].down = True
        assert client.get(PATH, headers=headers).status_code == 503
        providers["kbs"].down = False
        assert client.get(PATH, headers=headers).json()["kbs"][0]["kb_id"] == "kb1"


@pytest.mark.parametrize("body", [
    {}, {"kbs": [], "package": None}, {"kbs": [], "agent": "consumer"},
    {"kbs": [{"kb_id": "../kb1"}]}, {"kbs": [{"kb_id": "kb1", "package": {}}]},
    {"kbs": [{"kb_id": "kb1", "name": "x" * 501}]}, {"kbs": [{}]},
    {"kbs": [{"kb_id": "kb1", "folder": {"path": "a/../b"}}]},
    {"kbs": [{"kb_id": "kb1", "folder": {"path": "a\nb"}}]},
    {"kbs": [{"kb_id": "kb1", "folder": {"path": ""}}]},
    {"kbs": [{"kb_id": "kb1", "folder": {"path": "a", "documents": True}}]},
    {"kbs": [{"kb_id": "kb1"}] * 51}, {"kbs": "kb1"},
])
def test_only_bounded_knowledge_references_are_accepted(context_client, body):
    with context_client() as client:
        headers = as_user(token("operator_a"))
        assert client.put(PATH, headers=headers, json=body).status_code == 400
        assert client.get(PATH, headers=headers).status_code == 404


def test_unknown_kbs_json_and_body_limits(context_client):
    with context_client() as client:
        headers = as_user(token("operator_a"))
        assert client.put(PATH, headers=headers, json={"kbs": [{"kb_id": "missing"}]}).status_code == 404
        assert client.put(PATH, headers=headers, content=b"not json").status_code == 400
        assert client.put(PATH, headers=headers, content=b"\xff").status_code == 400
        assert client.put(PATH, headers=headers, content=b"x" * 65537).status_code == 413


def test_trust_off_uses_local_single_tenant_context(client):
    assert client.put(PATH, headers=auth("mcp-key"), json={"kbs": [{"kb_id": "kb1"}]}).status_code == 200
    assert client.get(PATH, headers=auth()).json()["kbs"][0]["kb_id"] == "kb1"
    assert client.get(PATH, headers={}).status_code == 401
