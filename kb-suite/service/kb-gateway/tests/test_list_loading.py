"""Synthetic loading regressions: fast known-base reads without weakening ACLs."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from pydantic import SecretStr

from conftest import KEYS, auth, count_kb_list_calls
from test_enterprise import Policy
from test_trust import AUDIENCE, ISSUER, _jwks

from kb_gateway import ops, registry as registry_module
from kb_gateway.auth import KeyRing, Principal, parse_keys
from kb_gateway.authz import Authorization
from kb_gateway.config import Settings, get_settings, parse_backends
from kb_gateway.deps import State, set_state
from kb_gateway.registry import Registry, UpstreamError
from kb_gateway.request_context import EnterpriseRequest, enterprise_request, request_id
from kb_gateway.trust import Delegation, Trust, Verifier, parse_jwks


def _enterprise_registry(handle):
    configs = parse_backends({"backends": [{"id": "dap", "default": True, "id_prefix": "dap_",
                                            "base_url": "https://dap.example.com"}]})
    registry = Registry.from_configs(configs, transport=httpx.MockTransport(handle))
    registry.enterprise_only()
    registry.backends[0].healthy = True
    return registry


def _enterprise_principal(user_id: str, tenant: str = "org_a", allowlist: tuple[str, ...] = ()) -> Principal:
    user = Delegation(user=user_id, tenant=tenant, actor="plugin")
    return Principal(
        name="plugin",
        capabilities=frozenset({"manage", "retrieve"}),
        kb_allowlist=allowlist,
        end_user=user_id,
        restricted=bool(allowlist),
        user=user,
    )


@pytest.mark.asyncio
async def test_enterprise_concurrent_reads_coalesce_and_isolate_per_user_access(tmp_path, monkeypatch):
    monkeypatch.setenv("KBGW_ENTERPRISE", "true")
    monkeypatch.setenv("KBGW_STATE_DIR", str(tmp_path))
    get_settings.cache_clear()
    policy = Policy()
    policy.members.update({("org_a", "user_a"), ("org_a", "user_b")})
    policy.owners["dap_kb_a"] = ("org_a", "user_a")
    policy.owners["dap_kb_b"] = ("org_a", "user_b")
    policy.viewers.add((("org_a", "user_b"), "dap_kb_a"))

    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    provider_items = [
        {"id": "dap_kb_a", "name": "KB A", "description": "a", "config": {}, "stats": {"documents": 1}},
        {"id": "dap_kb_b", "name": "KB B", "description": "b", "config": {}, "stats": {"documents": 2}},
        {"id": "foreign_kb", "name": "Foreign"},
    ]

    async def handle(request):
        if request.url.path == "/v1/kbs":
            calls.append((request.method, request.url.path))
            entered.set()
            await release.wait()
            return httpx.Response(200, json={"items": provider_items})
        return httpx.Response(404)

    settings = Settings(authz_mode="enforce", authz_url="https://policy.example.com",
                        authz_key=SecretStr(policy.key), authz_list_cache_seconds=0)
    registry = _enterprise_registry(handle)
    gateway = State(
        registry=registry,
        keys=KeyRing(parse_keys(KEYS, {"PLUGIN": "plugin-key", "MCP": "mcp-key", "DA": "da-key"})),
        authz=Authorization(settings, httpx.MockTransport(policy.handle)),
        trust=Trust(mode="optional", verifier=Verifier("", ISSUER, AUDIENCE, keys=parse_jwks(_jwks()))),
    )
    registry.backends[0].healthy = True
    set_state(gateway)
    try:
        async def list_for(user_id: str, tenant: str = "org_a"):
            principal = _enterprise_principal(user_id, tenant=tenant)
            req_token = request_id.set(f"req-{user_id}")
            ctx_token = enterprise_request.set(EnterpriseRequest(principal=principal))
            try:
                return await ops.list_kbs(registry, principal)
            finally:
                enterprise_request.reset(ctx_token)
                request_id.reset(req_token)

        users = [("user_a", "org_a")] * 10 + [("user_b", "org_a")] * 10
        tasks = [asyncio.create_task(list_for(uid, tenant)) for uid, tenant in users]
        await asyncio.wait_for(entered.wait(), timeout=5)
        release.set()
        results = await asyncio.gather(*tasks)

        assert len(calls) == 1
        assert not registry.backends[0].kb_names

        for items, unavailable in results[:10]:
            assert not unavailable
            assert [kb["id"] for kb in items] == ["dap_kb_a"]
            assert items[0]["access"]["role"] == "owner"

        for items, unavailable in results[10:]:
            assert not unavailable
            by_id = {kb["id"]: kb for kb in items}
            assert set(by_id) == {"dap_kb_a", "dap_kb_b"}
            assert by_id["dap_kb_a"]["access"]["role"] == "viewer"
            assert by_id["dap_kb_b"]["access"]["role"] == "owner"

        # Mutating one caller's returned metadata must not leak into cached snapshots or other callers.
        results[0][0][0]["name"] = "tampered"
        results[0][0][0]["access"]["role"] = "tampered"
        fresh_items, _ = await list_for("user_a", "org_a")
        assert len(calls) == 1
        assert fresh_items[0]["name"] == "KB A"
        assert fresh_items[0]["access"]["role"] == "owner"
    finally:
        set_state(None)
        await registry.close()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_enterprise_mutation_invalidates_kb_list_cache():
    calls = []
    kb_items = [{"id": "dap_kb1", "name": "initial"}]

    async def handle(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/v1/kbs" and request.method == "GET":
            return httpx.Response(200, json={"items": list(kb_items)})
        if request.url.path == "/v1/kbs" and request.method == "POST":
            kb_items.append({"id": "dap_kb2", "name": "created"})
            return httpx.Response(201, json={"id": "dap_kb2", "name": "created"})
        if request.url.path == "/v1/kbs/dap_kb2" and request.method == "PATCH":
            kb_items[1] = {"id": "dap_kb2", "name": "renamed"}
            return httpx.Response(200, json=kb_items[1])
        if request.url.path == "/v1/kbs/dap_kb2" and request.method == "DELETE":
            kb_items.pop(1)
            return httpx.Response(204)
        return httpx.Response(404)

    registry = _enterprise_registry(handle)
    backend = registry.backends[0]
    req_token = request_id.set("req-mutation")
    ctx_token = enterprise_request.set(EnterpriseRequest(principal=_enterprise_principal("operator_a")))
    try:
        # Warm cache; repeated reads reuse snapshot.
        first = await backend.knowledge_bases()
        second = await backend.knowledge_bases()
        assert [kb["id"] for kb in first] == ["dap_kb1"]
        assert [kb["id"] for kb in second] == ["dap_kb1"]
        assert sum(1 for method, path in calls if (method, path) == ("GET", "/v1/kbs")) == 1

        # POST /v1/kbs invalidates cache immediately.
        await backend.json("POST", "/v1/kbs", json={"name": "created"})
        after_create = await backend.knowledge_bases()
        assert [kb["id"] for kb in after_create] == ["dap_kb1", "dap_kb2"]
        assert sum(1 for method, path in calls if (method, path) == ("GET", "/v1/kbs")) == 2

        # PATCH /v1/kbs/{id} invalidates cache immediately.
        await backend.json("PATCH", "/v1/kbs/dap_kb2", json={"name": "renamed"})
        after_patch = await backend.knowledge_bases()
        assert after_patch[1]["name"] == "renamed"
        assert sum(1 for method, path in calls if (method, path) == ("GET", "/v1/kbs")) == 3

        # DELETE /v1/kbs/{id} invalidates cache immediately.
        await backend.send("DELETE", "/v1/kbs/dap_kb2")
        after_delete = await backend.knowledge_bases()
        assert [kb["id"] for kb in after_delete] == ["dap_kb1"]
        assert sum(1 for method, path in calls if (method, path) == ("GET", "/v1/kbs")) == 4
    finally:
        enterprise_request.reset(ctx_token)
        request_id.reset(req_token)
        await registry.close()


@pytest.mark.asyncio
async def test_enterprise_missing_context_cannot_read_cached_kb_list():
    calls = []

    async def handle(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={"items": [{"id": "dap_kb1", "name": "kb1"}]})

    registry = _enterprise_registry(handle)
    backend = registry.backends[0]
    try:
        # Warm the cache with a valid enterprise context.
        req_token = request_id.set("req-warm")
        ctx_token = enterprise_request.set(EnterpriseRequest(principal=_enterprise_principal("operator_a")))
        try:
            warmed = await backend.knowledge_bases()
            assert [kb["id"] for kb in warmed] == ["dap_kb1"]
        finally:
            enterprise_request.reset(ctx_token)
            request_id.reset(req_token)
        assert len(calls) == 1

        # Missing enterprise_request context must still fail with 401 even though cache is warm.
        with pytest.raises(UpstreamError) as exc_none:
            await backend.knowledge_bases()
        assert exc_none.value.status == 401

        # Empty EnterpriseRequest without principal must also fail with 401.
        empty_token = enterprise_request.set(EnterpriseRequest(principal=None))
        try:
            with pytest.raises(UpstreamError) as exc_empty:
                await backend.knowledge_bases()
            assert exc_empty.value.status == 401
        finally:
            enterprise_request.reset(empty_token)

        assert len(calls) == 1
    finally:
        await registry.close()


def test_successful_mutation_refreshes_metadata(client, providers):
    client.get("/v1/kbs", headers=auth())
    providers["kbs"].kbs["kb1"]["name"] = "synthetic updated name"
    assert client.patch("/v1/kbs/kb1", headers=auth(), json={"name": "synthetic updated name"}).status_code == 200
    listed = client.get("/v1/kbs", headers=auth()).json()["items"]
    assert next(kb for kb in listed if kb["id"] == "kb1")["name"] == "synthetic updated name"
    assert count_kb_list_calls(providers) == 3


@pytest.mark.parametrize("value", ["false", "true", None])
def test_document_summary_option_is_forwarded_only_when_requested(client, providers, value):
    params = {} if value is None else {"include_summary": value}
    response = client.get("/v1/kbs/kb1/documents", headers=auth(), params=params)
    assert response.status_code == 200
    calls = [call for call in providers["kbs"].calls if call[:2] == ("GET", "/v1/kbs/kb1/documents")]
    assert calls
    assert calls[-1][2]["params"].get("include_summary") == value


def _registry(handle):
    configs = parse_backends({"backends": [{"id": "synthetic", "default": True,
                                            "base_url": "https://example.com"}]})
    registry = Registry.from_configs(configs, transport=httpx.MockTransport(handle))
    registry.backends[0].healthy = True
    return registry


@pytest.mark.asyncio
async def test_concurrent_reads_share_one_snapshot_without_sharing_mutations():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        calls.append(request.url.path)
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb", "name": "synthetic"}]})

    registry = _registry(handle)
    try:
        tasks = [asyncio.create_task(ops.list_kbs(registry)) for _ in range(4)]
        await asyncio.wait_for(entered.wait(), timeout=5)
        release.set()
        results = await asyncio.gather(*tasks)
        assert len(calls) == 1
        results[0][0][0]["access"] = {"role": "owner"}
        assert all("access" not in result[0][0] for result in results[1:])
        assert "access" not in (await ops.list_kbs(registry))[0][0]
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_inflight_invalidation_does_not_store_old_snapshot():
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def handle(request):
        calls.append(request.url.path)
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        task = asyncio.create_task(ops.list_kbs(registry))
        await asyncio.wait_for(entered.wait(), timeout=5)
        registry.backends[0].forget_kb_list()
        release.set()
        await task
        await ops.list_kbs(registry)
        assert len(calls) == 2
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_cancelled_reader_does_not_poison_subsequent_reads():
    entered, release = asyncio.Event(), asyncio.Event()

    async def handle(_):
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        task = asyncio.create_task(ops.list_kbs(registry))
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        assert (await ops.list_kbs(registry))[0][0]["id"] == "synthetic_kb"
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_health_transition_invalidates_cached_metadata():
    async def handle(_):
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        assert (await ops.list_kbs(registry))[0]
        registry.backends[0].healthy = False
        registry.backends[0].last_error = "synthetic outage"
        items, unavailable = await ops.list_kbs(registry)
        assert not items and unavailable[0]["id"] == "synthetic"
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_failed_list_is_not_cached():
    attempts = []

    async def handle(request):
        attempts.append(request.url.path)
        if len(attempts) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb"}]})

    registry = _registry(handle)
    try:
        assert (await ops.list_kbs(registry))[1]
        assert (await ops.list_kbs(registry))[0][0]["id"] == "synthetic_kb"
        assert len(attempts) == 2
    finally:
        await registry.close()


@pytest.mark.asyncio
async def test_metadata_expiry_fetches_updates_without_a_write(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr(registry_module, "monotonic", lambda: clock[0])
    calls = []

    async def handle(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"items": [{"id": "synthetic_kb", "count": len(calls)}]})

    registry = _registry(handle)
    try:
        counts = []
        for stamp in (10.0, 14.9, 15.1):
            clock[0] = stamp
            counts.append((await ops.list_kbs(registry))[0][0]["count"])
        assert counts == [1, 1, 2]
    finally:
        await registry.close()
