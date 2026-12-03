"""Package cache, per-user workspaces, data source setup and version-locked sessions (consumer-agent/v1 §4)."""

from __future__ import annotations

from conftest import PACKAGE_ID, ends_run, open_session, read_events


async def test_put_package_imports_into_the_users_workspace_and_points_the_data_source_at_the_relay(stack):
    async with stack.client() as client:
        body = stack.publish("1.3.0")
        resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=body)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ready": True, "digest": body["digest"],
                           "data_gateway": {"ok": True, "message": "第三方数据 API Adapter 连接正常"}}
    # downloaded from onto-hub with the adapter's key and the user's delegation
    assert stack.identity.downloads[0]["authorization"] == f"Bearer {stack.identity.hub_key}"
    assert stack.identity.downloads[0]["delegation"]
    # one workspace owned by the federated user, the package imported byte for byte
    (workspace_id, workspace), = stack.consumer.workspaces.items()
    assert workspace["owner"] == "kbs.default.u1"
    assert stack.consumer.imports == [(workspace_id, PACKAGE_ID, "1.3.0")]
    assert stack.consumer.ontologies[(workspace_id, PACKAGE_ID)]["versions"]["1.3.0"] == \
        stack.identity.packages[(PACKAGE_ID, "1.3.0")]
    source = stack.consumer.data_sources[(workspace_id, PACKAGE_ID)]
    config = source["config"]
    assert source["provider"] == "api_gateway"
    assert config["profile"] == f"{PACKAGE_ID}@1.3.0"
    assert config["url"].startswith(stack.adapter_url) and "/relay/" in config["url"]
    # the consumer never holds onto-data's token
    assert config["token"] and config["token"] != stack.gateway.token
    assert config["max_result_rows"] == stack.settings.gateway_max_rows
    # the data source test went through the relay to onto-data with the real token
    assert stack.gateway.catalogs == [f"{PACKAGE_ID}@1.3.0"]


async def test_same_digest_is_idempotent_and_a_new_digest_reimports(stack):
    async with stack.client() as client:
        body = stack.publish("1.3.0")
        await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=body)
        again = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=body)
        assert again.status_code == 200 and again.json()["ready"] is True
        assert len(stack.consumer.imports) == 1
        assert len(stack.identity.downloads) == 1
        # mappings filled in: same version, new digest → re-import with overwrite before the next run
        refilled = stack.publish("1.3.0", note="补空")
        resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=refilled)
        assert resp.status_code == 200
    assert len(stack.consumer.imports) == 2
    (workspace_id, _), = stack.consumer.workspaces.items()
    stored = stack.consumer.ontologies[(workspace_id, PACKAGE_ID)]["versions"]["1.3.0"]
    assert stored == stack.identity.packages[(PACKAGE_ID, "1.3.0")]


async def test_wrong_digest_is_refused(stack):
    async with stack.client() as client:
        body = stack.publish("1.3.0")
        body["digest"] = "sha256:" + "0" * 64
        resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=body)
    assert resp.status_code == 400
    assert stack.consumer.imports == []


async def test_token_env_outside_the_allow_list_is_refused(stack):
    async with stack.client() as client:
        body = stack.publish("1.3.0")
        body["data_gateway"]["token_env"] = "CONSUMER_ADAPTER_AUTH_CLIENT_SECRET"  # noqa: S105 - an env var name
        resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=body)
    assert resp.status_code == 400
    assert "token_env" in resp.json()["error"]["message"]


async def test_session_locks_the_requested_version(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client, "1.3.0")
    record = stack.state.store.session(session_id)
    engine_session = stack.consumer.sessions[record.engine_session_id]
    assert engine_session["metadata"]["selected_ontology_id"] == PACKAGE_ID
    assert engine_session["metadata"]["selected_ontology_version"] == "1.3.0"


async def test_two_versions_get_two_workspaces_with_their_own_profile(stack):
    async with stack.client() as client:
        first = await open_session(stack, client, "1.2.0")
        second = await open_session(stack, client, "1.3.0")
    store = stack.state.store
    ws_first, ws_second = store.session(first).workspace_id, store.session(second).workspace_id
    assert ws_first != ws_second
    assert stack.consumer.data_sources[(ws_first, PACKAGE_ID)]["config"]["profile"] == f"{PACKAGE_ID}@1.2.0"
    assert stack.consumer.data_sources[(ws_second, PACKAGE_ID)]["config"]["profile"] == f"{PACKAGE_ID}@1.3.0"
    versions = {stack.consumer.sessions[store.session(s).engine_session_id]["metadata"]["selected_ontology_version"]
                for s in (first, second)}
    assert versions == {"1.2.0", "1.3.0"}


async def test_a_full_workspace_rolls_over_instead_of_letting_the_consumer_prune(stack_factory):
    stack = stack_factory(sessions_per_workspace=2)
    async with stack.client() as client:
        await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=stack.publish("1.3.0"))
        replies = []
        for _ in range(3):
            resp = await client.post("/v1/sessions", json={"package_id": PACKAGE_ID, "version": "1.3.0"})
            assert resp.status_code == 201, resp.text
            replies.append(resp.json())
    assert "notice" not in replies[0] and "notice" not in replies[1]
    assert "notice" in replies[2]
    store = stack.state.store
    workspaces = {store.session(r["session_id"]).workspace_id for r in replies}
    assert len(workspaces) == 2
    # every engine session is still there
    assert len(stack.consumer.sessions) == 3


async def test_sessions_are_idempotent_per_key(stack):
    async with stack.client() as client:
        await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=stack.publish("1.3.0"))
        body = {"package_id": PACKAGE_ID, "version": "1.3.0"}
        first = await client.post("/v1/sessions", json=body, headers={"Idempotency-Key": "k-1"})
        second = await client.post("/v1/sessions", json=body, headers={"Idempotency-Key": "k-1"})
    assert first.json() == second.json()
    assert len(stack.consumer.sessions) == 1


async def test_session_needs_a_pushed_version(stack):
    async with stack.client() as client:
        resp = await client.post("/v1/sessions", json={"package_id": PACKAGE_ID, "version": "9.9.9"})
    assert resp.status_code == 409


async def test_session_without_a_package_runs_without_an_ontology(stack):
    async with stack.client() as client:
        first = await client.post("/v1/sessions", json={"title": "你好"})
        second = await client.post("/v1/sessions", json={})
        assert first.status_code == 201, first.text
        assert second.status_code == 201, second.text
        session_id = first.json()["session_id"]
        run = await client.post(f"/v1/sessions/{session_id}/runs", json={"question": "你好"})
        assert run.status_code == 201, run.text
        events = await read_events(client, run.json()["run_id"], stop=ends_run)
    assert events[-1]["data"]["state"] == "completed"
    # one package-less workspace for both sessions, made once; nothing imported, no data source
    (workspace_id, workspace), = stack.consumer.workspaces.items()
    assert workspace["name"] == "kb-suite 无本体包"
    assert [p for m, p, _ in stack.consumer.requests if (m, p) == ("POST", "/agentic/workspaces")] == \
        ["/agentic/workspaces"]
    assert stack.consumer.imports == []
    assert stack.consumer.data_sources == {}
    record = stack.state.store.session(session_id)
    assert record.workspace_id == stack.state.store.session(second.json()["session_id"]).workspace_id == workspace_id
    assert "selected_ontology_id" not in stack.consumer.sessions[record.engine_session_id]["metadata"]
    assert list(stack.consumer.runs.values())[-1].arguments == {}


async def test_package_and_version_go_together(stack):
    async with stack.client() as client:
        resp = await client.post("/v1/sessions", json={"package_id": PACKAGE_ID})
    assert resp.status_code == 400
    assert stack.consumer.sessions == {}


async def test_delete_session(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        engine_session_id = stack.state.store.session(session_id).engine_session_id
        resp = await client.delete(f"/v1/sessions/{session_id}")
        assert resp.status_code == 200
        again = await client.delete(f"/v1/sessions/{session_id}")
        assert again.status_code == 404
    assert engine_session_id not in stack.consumer.sessions


async def test_other_users_cannot_touch_a_session(stack):
    async with stack.client("u1") as owner, stack.client("u2") as other:
        session_id = await open_session(stack, owner)
        resp = await other.post(f"/v1/sessions/{session_id}/runs", json={"question": "补水泵怎么样"})
        assert resp.status_code == 404
        resp = await other.delete(f"/v1/sessions/{session_id}")
        assert resp.status_code == 404


async def test_workspace_limit_of_the_consumer_is_reported(stack):
    stack.consumer.workspace_limit = 1
    async with stack.client() as client:
        await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.2.0", json=stack.publish("1.2.0"))
        resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=stack.publish("1.3.0"))
    assert resp.status_code == 409
    assert "WORKSPACE_MAX_COUNT" in resp.json()["error"]["message"]


async def test_token_env_defaults_to_onto_datas_gateway_key(stack):
    # onto-hub sends token_env ONTODATA_GATEWAY_KEY; without it the adapter uses the same name
    async with stack.client() as client:
        body = stack.publish("1.3.0")
        body["data_gateway"].pop("token_env")
        resp = await client.put(f"/v1/packages/{PACKAGE_ID}/versions/1.3.0", json=body)
    assert resp.status_code == 200
    assert resp.json()["data_gateway"]["ok"] is True
    # the name of an environment variable, not a secret
    assert stack.state.store.package(PACKAGE_ID, "1.3.0").token_env == "ONTODATA_GATEWAY_KEY"  # noqa: S105
