"""Who may do what.

Service keys, delegation scopes, package roles from onto-hub, and the token exchange at Swarm before calling
onto-hub for a user.
"""

from __future__ import annotations

import pytest

from conftest import PKG, FakeSwarm, add_connector, make_env, mapping_of, run_auto, sqlite_opener
from onto_data.mapping.model import empty_set
from onto_kit.testing import TokenMinter


@pytest.fixture
def trusted(tmp_path, engine):
    minter = TokenMinter()
    swarm = FakeSwarm(minter)
    env = make_env(tmp_path, opener=sqlite_opener(engine), trust_mode="required",
                   verifier=minter.verifier("onto-data"), swarm=swarm)
    env.minter, env.swarm = minter, swarm
    with env.client:
        yield env


def _token(env, user: str, scope: str = "data:read data:manage onto:read onto:write") -> dict[str, str]:
    return {"X-Delegation-Token": env.minter.mint(audience="onto-data", user=user, scope=scope,
                                                  actor="plugin:kb-onto")}


def _headers(env, user=None, scope="data:read data:manage onto:read onto:write", key="plugin"):
    headers = env.headers(key, user=None)
    if user:
        headers.update(_token(env, user, scope))
    return headers


def test_required_mode_needs_a_token(trusted):
    resp = trusted.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=_headers(trusted))
    assert resp.status_code == 401
    resp = trusted.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=_headers(trusted, "u-asker"))
    assert resp.status_code == 200, resp.text


def test_token_is_exchanged_for_onto_hub_and_cached(trusted):
    headers = _headers(trusted, "u-owner")
    for _ in range(2):
        assert trusted.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping",
                                  headers=headers).status_code == 200
    calls = trusted.swarm.calls
    assert len(calls) == 1
    body = calls[0]["body"]
    assert {k: body[k] for k in ("audience", "scope", "actor")} == {
        "audience": "onto-hub", "scope": "onto:read onto:write", "actor": "plugin:kb-onto"}
    assert set(body) <= {"audience", "scope", "actor", "session", "trace"}
    assert calls[0]["presented"] == headers["X-Delegation-Token"]
    sent = [r.headers.get("x-delegation-token") for r in trusted.hub.calls]
    assert sent and headers["X-Delegation-Token"] not in sent
    claims = trusted.minter.verifier("onto-hub")
    import asyncio
    delegation = asyncio.run(claims.verify(sent[0]))
    assert delegation.user == "u-owner" and delegation.scopes == {"onto:read", "onto:write"}


def test_exchange_defaults_to_onto_read(trusted):
    trusted.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=_headers(trusted, "u-owner", "data:read"))
    assert trusted.swarm.calls[-1]["body"]["scope"] == "onto:read"


def test_onto_hub_drops_a_deleted_package_without_a_token(trusted):
    trusted.store.put_mapping(empty_set(PKG, "1.3.0"))
    trusted.hub.deleted.add(PKG)
    path = f"/v1/packages/{PKG}/mapping"
    assert trusted.client.delete(path, headers=_headers(trusted)).status_code == 401
    assert trusted.client.delete(path, headers=_headers(trusted, key="hub")).status_code == 204
    asked = trusted.hub.calls[-1]
    assert "x-delegation-token" not in asked.headers and "x-user-id" not in asked.headers
    assert not trusted.store.has_package(PKG)


def test_trust_off_sends_user_header_and_no_token(env):
    env.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=env.headers(user="u-builder"))
    first = env.hub.calls[0]
    assert first.headers.get("x-user-id") == "u-builder" and "x-delegation-token" not in first.headers
    assert first.headers["authorization"] == f"Bearer {env.keys['ONTOHUB_DATA_KEY']}"


def test_scope_and_role_limits(trusted):
    connector = trusted.client.post("/v1/connectors", headers=_headers(trusted, "u-owner"),
                                    json={"name": "运行数据库", "type": "postgresql",
                                          "config": {"host": "db.example.com", "database": "ops", "user": "reader"},
                                          "secrets": {"password": "p" + "w" * 9}})
    assert connector.status_code == 201
    run = trusted.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/auto",
                              headers=_headers(trusted, "u-builder"), json={})
    assert run.status_code == 202
    read_only = _headers(trusted, "u-owner", "data:read")
    resp = trusted.client.patch(f"/v1/packages/{PKG}/versions/1.3.0/mapping", json={"ops": []},
                                headers={**read_only, "If-Match": "0"})
    assert resp.status_code == 403
    asker = _headers(trusted, "u-asker")
    resp = trusted.client.post(f"/v1/packages/{PKG}/versions/1.3.0/mapping/auto", headers=asker, json={})
    assert resp.status_code == 403
    stranger = _headers(trusted, "u-nobody")
    resp = trusted.client.get(f"/v1/packages/{PKG}/versions/1.3.0/mapping", headers=stranger)
    assert resp.status_code == 404


def test_builder_edits_owner_publishes(mapped):
    rev = mapping_of(mapped)["rev"]
    edit = [{"op": "skip", "object": "调度中心", "attribute": "值班电话"}]
    resp = mapped.client.patch(f"/v1/packages/{PKG}/versions/1.3.0/mapping", json={"ops": edit},
                               headers=mapped.headers(user="u-asker", **{"If-Match": str(rev)}))
    assert resp.status_code == 403
    resp = mapped.client.patch(f"/v1/packages/{PKG}/versions/1.3.0/mapping", json={"ops": edit},
                               headers=mapped.headers(user="u-builder", **{"If-Match": str(rev)}))
    assert resp.status_code == 200
    assert mapped.client.post(f"/v1/packages/{PKG}/mapping/draft/publish",
                              headers=mapped.headers(user="u-builder")).status_code == 403
    assert mapped.client.post(f"/v1/packages/{PKG}/mapping/draft/publish",
                              headers=mapped.headers(user="u-owner")).status_code == 200


def test_connector_changes_by_creator_or_admin(env):
    cid = add_connector(env)
    other = env.client.patch(f"/v1/connectors/{cid}", json={"name": "改名"}, headers=env.headers(user="u-builder"))
    assert other.status_code == 403
    mine = env.client.patch(f"/v1/connectors/{cid}", json={"name": "改名"}, headers=env.headers(user="u-owner"))
    assert mine.status_code == 200 and mine.json()["name"] == "改名"
    admin = env.client.patch(f"/v1/connectors/{cid}", json={"name": "运行库"}, headers=env.headers(user="local"))
    assert admin.status_code == 200


def test_service_keys_have_their_own_capabilities(env):
    assert env.client.post("/v1/connectors", headers=env.headers("gateway"), json={}).status_code == 403
    assert env.client.get("/v1/connectors", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert env.client.get("/v1/connectors").status_code == 401


def test_job_events_only_for_its_user(env):
    add_connector(env)
    events = run_auto(env)
    assert events[-1][0] == "finished"
    job_id = next(iter(env.state.jobs))
    resp = env.client.get(f"/v1/jobs/{job_id}/events", headers=env.headers(user="u-builder"))
    assert resp.status_code == 404
