"""Runtime view and model setting (consumer-agent/v1 §7)."""

from __future__ import annotations

import secrets


async def test_runtime_reports_local_scripts_by_default(stack):
    async with stack.client() as client:
        resp = await client.get("/v1/runtime")
    assert resp.json() == {"sandbox": {"mode": "local", "network": "on", "files": "workspace", "timeout_s": 120,
                                       "effective": {"mode": "local", "network": "on", "files": "workspace"}},
                           "model": {"name": "model-a"}}


async def test_runtime_reports_jiuwenbox_when_the_deployment_declares_it(stack_factory):
    stack = stack_factory(sandbox_mode="jiuwenbox")
    stack.consumer.system_config["llm_profiles"]["profiles"] = [
        {"id": "p1", "model": "model-b", "is_default": True}, {"id": "p2", "model": "model-c", "is_default": False}]
    async with stack.client() as client:
        resp = await client.get("/v1/runtime")
    sandbox = resp.json()["sandbox"]
    assert {k: sandbox[k] for k in ("mode", "network", "files", "timeout_s")} == {
        "mode": "jiuwenbox", "network": "off", "files": "read_only_package", "timeout_s": 120}
    # scripts of a package bound to the data gateway still run locally
    assert sandbox["effective"]["mode"] == "local" and "api_gateway" in sandbox["effective"]["reason"]
    assert resp.json()["model"] == {"name": "model-b"}


async def test_runtime_without_a_delegation(stack):
    # trust mode required: the key alone is not enough
    async with stack.client(None) as client:
        assert (await client.get("/v1/runtime")).status_code == 401


async def test_runtime_without_any_consumer_identity_still_answers(stack_factory):
    stack = stack_factory(trust_mode="optional")
    async with stack.client(None) as client:
        resp = await client.get("/v1/runtime")
    assert resp.status_code == 200
    assert resp.json()["model"] == {"name": None}
    assert resp.json()["sandbox"]["timeout_s"] == 300


async def test_setting_the_model_needs_a_service_account(stack):
    async with stack.client() as client:
        resp = await client.put("/v1/runtime/model", json={"name": "model-z"})
    assert resp.status_code == 501


async def test_admin_service_account_sets_the_model(stack_factory, monkeypatch):
    password = secrets.token_urlsafe(16)
    stack = stack_factory(service_username="svc-admin", service_password=password)
    stack.consumer.add_user("svc-admin", password, role="admin")
    base_url = "https://llm.example.com/v1"
    monkeypatch.setenv("CONSUMER_ADAPTER_MODEL_BASE_URL", base_url)
    async with stack.client() as client:
        resp = await client.put("/v1/runtime/model", json={"name": "model-z",
                                                           "base_url_env": "CONSUMER_ADAPTER_MODEL_BASE_URL"})
        refused = await client.put("/v1/runtime/model", json={"name": "model-z",
                                                              "base_url_env": "CONSUMER_ADAPTER_AUTH_CLIENT_SECRET"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["model"] == {"name": "model-z"}
    assert stack.consumer.system_config["llm"]["model"] == "model-z"
    assert stack.consumer.system_config["llm"]["base_url"] == base_url
    assert refused.status_code == 400


async def test_non_admin_service_account_cannot_set_the_model(stack_factory):
    password = secrets.token_urlsafe(16)
    stack = stack_factory(service_username="svc-user", service_password=password)
    stack.consumer.add_user("svc-user", password)
    async with stack.client() as client:
        resp = await client.put("/v1/runtime/model", json={"name": "model-z"})
    assert resp.status_code == 403
    assert stack.consumer.system_config["llm"]["model"] == "model-a"


async def test_setting_the_model_needs_the_manage_capability(stack_factory):
    stack = stack_factory(keys_spec="hub=T_CONSUMER_ADAPTER_HUB_KEY:read,write")
    async with stack.client() as client:
        resp = await client.put("/v1/runtime/model", json={"name": "model-z"})
    assert resp.status_code == 403
