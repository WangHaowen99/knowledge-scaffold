"""Identity chain (delegation → Swarm → auth-server → consumer), service keys, static mode, the relay's checks."""

from __future__ import annotations

import asyncio
import importlib.util
import secrets
from pathlib import Path

import httpx

from conftest import PACKAGE_ID, open_session, read_events


def consumer_users(stack) -> set[str]:
    users = set()
    for _, path, headers in stack.consumer.requests:
        if path.startswith("/agentic/"):
            users.add(stack.consumer.tokens.get(headers.get("authorization", "")[7:]))
    return users


async def test_exchange_chain_reaches_the_consumer_as_the_federated_user(stack):
    async with stack.client("alice") as client:
        session_id = await open_session(stack, client)
        resp = await client.post(f"/v1/sessions/{session_id}/runs", json={"question": "P-07 正常吗"})
        await read_events(client, resp.json()["run_id"])
    # Swarm: narrowed to auth-server's audience, presented with the onto-hub delegation
    swarm = stack.identity.swarm_calls
    assert len(swarm) == 1
    assert swarm[0]["body"]["audience"] == "ks-auth"
    assert swarm[0]["body"]["scope"] == "ks:act"
    assert swarm[0]["body"]["actor"] == "agent:kb-consumer"
    presented = await stack.minter.verifier("onto-hub").verify(swarm[0]["token"])
    assert presented.user == "alice"
    # auth-server: RFC 8693 with client authentication, subject token addressed to ks-auth
    exchange = stack.identity.exchange_calls
    assert len(exchange) == 1
    assert exchange[0]["client"] == "consumer-adapter"
    assert exchange[0]["form"]["grant_type"] == "urn:ietf:params:oauth:grant-type:token-exchange"
    subject = await stack.minter.verifier("ks-auth").verify(exchange[0]["form"]["subject_token"])
    assert subject.user == "alice"
    # the consumer saw the federated user on every call; one exchange served them all
    assert {w["owner"] for w in stack.consumer.workspaces.values()} == {"kbs.default.alice"}
    assert consumer_users(stack) == {"kbs.default.alice"}


async def test_a_token_the_consumer_refuses_is_exchanged_again(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        stack.consumer.tokens.clear()  # e.g. revoked at auth-server
        resp = await client.post(f"/v1/sessions/{session_id}/runs", json={"question": "P-07 正常吗"})
        assert resp.status_code == 201, resp.text
        await read_events(client, resp.json()["run_id"])
    assert len(stack.identity.exchange_calls) == 2
    assert len(stack.identity.swarm_calls) == 2


async def test_delegation_is_required(stack):
    async with stack.client(None) as client:
        resp = await client.post("/v1/sessions", json={"package_id": PACKAGE_ID, "version": "1.3.0"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "auth_required"


async def test_wrong_service_key_is_refused(stack):
    async with stack.client(key=secrets.token_urlsafe(16)) as client:
        resp = await client.get("/v1/capabilities")
    assert resp.status_code == 401


async def test_delegation_without_ks_act_cannot_reach_the_consumer(stack):
    async with stack.client(scope="onto:read onto:write data:read") as client:
        resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=stack.publish("1.3.0"))
    assert resp.status_code == 401
    assert "ks:act" in resp.json()["error"]["message"]
    assert stack.consumer.workspaces == {}


async def test_capabilities_and_health(stack):
    async with stack.client() as client:
        caps = await client.get("/v1/capabilities")
        health = await client.get("/v1/health")
    assert caps.json()["contract"] == "consumer-agent/v1"
    assert caps.json()["features"] == ["interaction", "evidence.lookup", "tool_outputs", "data_gateway"]
    assert caps.json()["limits"] == {"max_package_mb": 64}
    assert health.json() == {"ok": True, "engine": {"reachable": True, "version": "fake-1"}}


async def test_read_only_key_cannot_write(stack_factory):
    stack = stack_factory(keys_spec="hub=T_CONSUMER_ADAPTER_HUB_KEY:read")
    async with stack.client() as client:
        assert (await client.get("/v1/capabilities")).status_code == 200
        resp = await client.post("/v1/sessions", json={"package_id": PACKAGE_ID, "version": "1.3.0"})
    assert resp.status_code == 403


async def test_static_identity_logs_in_once_and_keeps_users_apart(stack_factory):
    password = secrets.token_urlsafe(16)
    stack = stack_factory(identity="static", trust_mode="off", service_username="svc-consumer",
                          service_password=password)
    stack.consumer.add_user("svc-consumer", password)
    sessions = {}
    for user in ("u1", "u2"):
        async with stack.client(None) as client:
            client.headers["X-User-Id"] = user
            session_id = await open_session(stack, client)
            sessions[user] = session_id
            resp = await client.post(f"/v1/sessions/{session_id}/runs", json={"question": "P-07 正常吗"})
            await read_events(client, resp.json()["run_id"])
    logins = [r for r in stack.consumer.requests if r[1] == "/auth/login"]
    assert len(logins) == 1
    assert stack.identity.swarm_calls == [] and stack.identity.exchange_calls == []
    store = stack.state.store
    first, second = sessions.get("u1"), sessions.get("u2")
    assert store.session(first).workspace_id != store.session(second).workspace_id
    assert {w["owner"] for w in stack.consumer.workspaces.values()} == {"svc-consumer"}
    async with stack.client(None) as other:
        other.headers["X-User-Id"] = "u2"
        assert (await other.delete(f"/v1/sessions/{first}")).status_code == 404


async def relay_target(stack) -> tuple[str, str]:
    async with stack.client() as client:
        await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=stack.publish("1.3.0"))
    (config,) = [source["config"] for source in stack.consumer.data_sources.values()]
    return config["url"], config["token"]


async def test_relay_checks_secret_and_profile_and_forwards_with_the_real_token(stack):
    url, token = await relay_target(stack)
    profile = f"{PACKAGE_ID}@1.3.0"
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10) as relay:
        wrong = await relay.get("v1/catalog", params={"profile": profile},
                                headers={"Authorization": f"Bearer {secrets.token_urlsafe(16)}"})
        assert wrong.status_code == 401
        auth = {"Authorization": f"Bearer {token}"}
        other = await relay.get("v1/catalog", params={"profile": f"{PACKAGE_ID}@1.2.0"}, headers=auth)
        assert other.status_code == 403
        ok = await relay.get("v1/catalog", params={"profile": profile}, headers=auth)
        assert ok.status_code == 200 and ok.json()["revision"] == "r1"
        body = {"protocol_version": "1.0", "request_id": "request_" + "1" * 16, "profile": profile,
                "catalog_revision": "r1", "resource": "补水泵", "operation": "list", "arguments": {},
                "page": {"limit": 10}}
        query = await relay.post("v1/query", json=body, headers={**auth, "Idempotency-Key": body["request_id"]})
        spoofed = await relay.post("v1/query", json={**body, "profile": "pkg_other@1.0.0"}, headers=auth)
    assert query.status_code == 200 and query.json()["status"] == "succeeded"
    assert stack.gateway.queries[-1]["request_id"] == "request_" + "1" * 16
    assert stack.gateway.queries[-1]["idempotency_key"] == "request_" + "1" * 16
    assert spoofed.status_code == 403
    assert len(stack.gateway.queries) == 1


async def test_relay_refuses_unknown_bindings(stack):
    await relay_target(stack)
    async with httpx.AsyncClient(base_url=stack.adapter_url, trust_env=False, timeout=10) as relay:
        resp = await relay.get("/relay/unknown/v1/health", headers={"Authorization": "Bearer x"})
    assert resp.status_code == 401


async def test_direct_mode_gives_the_consumer_the_gateway_itself(stack_factory):
    stack = stack_factory(gateway_mode="direct")
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        resp = await client.post(f"/v1/sessions/{session_id}/runs", json={"question": "P-07 正常吗"})
        events = await read_events(client, resp.json()["run_id"])
    (config,) = [source["config"] for source in stack.consumer.data_sources.values()]
    assert config["url"] == stack.servers["gateway"].url()
    assert config["token"] == stack.gateway.token
    query = [e["data"] for e in events if e["type"] == "tool.finished" and "request_ids" in e["data"]["output"]]
    # without the relay the consumer reports no request ids (none of its events carries them)
    assert query[0]["output"]["request_ids"] == []
    assert len(stack.gateway.request_ids()) == 1


async def test_the_real_contract_script_passes_against_the_fake_stack(stack, monkeypatch):
    path = Path(__file__).parent / "contract" / "run_against_real.py"
    spec = importlib.util.spec_from_file_location("run_against_real", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    body = stack.publish("1.3.0")
    env = {"CA_CONTRACT_URL": stack.adapter_url, "CA_CONTRACT_KEY": stack.adapter_key,
           "CA_CONTRACT_DELEGATION": stack.delegation(), "CA_CONTRACT_PACKAGE_ID": PACKAGE_ID,
           "CA_CONTRACT_VERSION": "1.3.0", "CA_CONTRACT_ZIP_URL": body["zip_url"], "CA_CONTRACT_DIGEST": body["digest"],
           "CA_CONTRACT_GATEWAY_URL": body["data_gateway"]["url"], "CA_CONTRACT_QUESTION": "P-07 小时补水量正常吗"}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert await asyncio.to_thread(script.main) == 0
