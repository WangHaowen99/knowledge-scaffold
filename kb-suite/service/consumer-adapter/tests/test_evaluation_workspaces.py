"""Evaluation workspaces (consumer-agent/v1 §4 ``POST /v1/evaluation-workspaces``)."""

from __future__ import annotations

from conftest import PACKAGE_ID, open_session


async def create(client, package_id: str = PACKAGE_ID):
    return await client.post("/v1/evaluation-workspaces", json={"package_id": package_id})


async def test_one_evaluation_workspace_per_user_and_package(stack):
    async with stack.client("alice") as client:
        first = await create(client)
        again = await create(client)
        other_package = await create(client, "pkg_other000001")
    assert first.status_code == 200, first.text
    workspace_id = first.json()["workspace_id"]
    assert again.json() == {"workspace_id": workspace_id}
    assert other_package.json()["workspace_id"] != workspace_id
    created = stack.consumer.workspaces[workspace_id]
    assert created["owner"] == "kbs.default.alice"
    assert "eval" in created["name"] and PACKAGE_ID in created["name"]
    creations = [r for r in stack.consumer.requests if r[0] == "POST" and r[1] == "/agentic/workspaces"]
    assert len(creations) == 2
    assert stack.state.store.evaluation_workspace("default", "alice", PACKAGE_ID) == workspace_id


async def test_not_shared_between_users(stack):
    async with stack.client("alice") as alice, stack.client("bob") as bob:
        mine = (await create(alice)).json()["workspace_id"]
        theirs = (await create(bob)).json()["workspace_id"]
    assert mine != theirs
    assert stack.consumer.workspaces[theirs]["owner"] == "kbs.default.bob"


async def test_never_used_for_sessions(stack):
    async with stack.client() as client:
        evaluation = (await create(client)).json()["workspace_id"]
        session_id = await open_session(stack, client, "1.3.0")
    session_workspace = stack.state.store.session(session_id).workspace_id
    assert session_workspace != evaluation
    # nothing was imported or configured in the evaluation workspace by the adapter
    assert all(ws != evaluation for ws, _, _ in stack.consumer.imports)
    assert all(ws != evaluation for ws, _ in stack.consumer.data_sources)
    assert evaluation not in [w.workspace_id for w in stack.state.store.user_workspaces("default", "u1")]


async def test_recreated_when_the_consumer_lost_it(stack):
    async with stack.client() as client:
        workspace_id = (await create(client)).json()["workspace_id"]
        stack.consumer.workspaces.pop(workspace_id)
        again = await create(client)
    assert again.json()["workspace_id"] == workspace_id
    assert workspace_id in stack.consumer.workspaces


async def test_found_again_after_the_local_store_was_lost(stack):
    async with stack.client() as client:
        workspace_id = (await create(client)).json()["workspace_id"]
        stack.state.store._run("DELETE FROM evaluation_workspaces")
        again = await create(client)
    assert again.json()["workspace_id"] == workspace_id
    assert len([w for w in stack.consumer.workspaces if w == workspace_id]) == 1


async def test_needs_a_delegation_and_write(stack_factory):
    stack = stack_factory(keys_spec="hub=T_CONSUMER_ADAPTER_HUB_KEY:read")
    async with stack.client() as reader:
        assert (await create(reader)).status_code == 403
    async with stack.client(None) as anonymous:
        assert (await create(anonymous)).status_code == 401
    async with stack.client() as client:
        missing = await client.post("/v1/evaluation-workspaces", json={})
    assert missing.status_code == 400
    assert stack.consumer.workspaces == {}


async def test_workspace_limit_is_reported(stack):
    stack.consumer.workspace_limit = 0
    async with stack.client() as client:
        resp = await create(client)
    assert resp.status_code == 409
    assert "WORKSPACE_MAX_COUNT" in resp.json()["error"]["message"]
