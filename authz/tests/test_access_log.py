from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from authz_service.access_journal import Logs
from authz_service.config import ROOT, Settings, load_sources
from authz_service.deps import KeyRing
from authz_service.main import create_app

SUBJECT = {"type": "user", "id": "employee_0001"}
ACTOR = {"type": "agent", "id": "agent_demo"}
RESOURCE = {"type": "kb", "id": "wk_demo"}
TRACE_DEMO = "trace-demo-0001"
CONTEXT = {"request_id": "request-demo", "operation": "rest:search", "mode": "enforce", "client": "service_demo",
           "trace": TRACE_DEMO, "participant": "plugin:kb-manager"}
REQUEST = {"subject": SUBJECT, "action": {"name": "kb.retrieve"}}
ACCESS = {"Authorization": "Bearer synthetic-access"}
ADMIN = {"Authorization": "Bearer synthetic-admin"}


@pytest.fixture
async def api(monkeypatch):
    monkeypatch.setenv("AUTHZ_TEST_ACCESS", "synthetic-access")
    monkeypatch.setenv("AUTHZ_TEST_ADMIN", "synthetic-admin")
    monkeypatch.setenv("AUTHZ_SOURCE_KEY", "synthetic-bound")
    app = create_app()
    app.state.keys = KeyRing(
        "service=AUTHZ_TEST_ACCESS:access;admin=AUTHZ_TEST_ADMIN:admin;bound@wk=AUTHZ_SOURCE_KEY:admin",
        load_sources(ROOT / "deploy/sources.yaml"),
    )
    policy = app.state.pdp = AsyncMock()
    pool = AsyncMock()
    app.state.logs = Logs(pool, required=True, days=90)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.com") as client:
        yield client, app, policy, pool


@pytest.mark.parametrize("field", CONTEXT)
@pytest.mark.parametrize("value", ["a" * 129, "bad\n", "bad\u0085", 12])
async def test_invalid_context(api, field, value):
    client, _, policy, pool = api
    body = {**REQUEST, "resource": RESOURCE, "context": {field: value}}
    response = await client.post("/access/v1/evaluation", headers=ACCESS, json=body)
    assert response.status_code == 422
    assert "input" not in response.json()["detail"][0]
    policy.evaluate.assert_not_awaited()
    pool.execute.assert_not_awaited()


async def test_records_evaluation_batch_and_search(api):
    client, _, policy, pool = api
    policy.evaluate.side_effect = [[True], [False, True]]
    policy.search.return_value = ["wk_demo", "wk_other"]
    common = {
        "caller": "service", "subject_type": "user", "subject_id": "employee_0001", "actor_type": "agent",
        "actor_id": "agent_demo", "action": "kb.retrieve", "resource_type": "kb", **CONTEXT,
    }
    single = await client.post("/access/v1/evaluation", headers=ACCESS, json={
        **REQUEST, "resource": RESOURCE, "actor": ACTOR, "context": CONTEXT,
    })
    assert single.json() == {"decision": True}
    batch = await client.post("/access/v1/evaluations", headers=ACCESS, json={
        **REQUEST, "resource": RESOURCE, "actor": ACTOR, "context": CONTEXT,
        "evaluations": [{}, {"resource": {**RESOURCE, "id": "wk_other"}, "actor": None}],
    })
    assert batch.json() == {"evaluations": [{"decision": False}, {"decision": True}]}
    search = await client.post("/access/v1/search/resource", headers=ACCESS, json={
        **REQUEST, "resource": {"type": "kb"}, "actor": ACTOR,
    })
    assert search.json() == {"results": [RESOURCE, {**RESOURCE, "id": "wk_other"}]}
    assert pool.execute.await_count == 3
    single_rows, batch_rows, search_rows = [call.args[1] for call in pool.execute.await_args_list]
    assert single_rows == [{
        **common, "endpoint": "evaluation", "resource_id": "wk_demo", "decision": True,
        "result_count": None, "result_ids": None,
    }]
    assert batch_rows == [
        {**single_rows[0], "endpoint": "evaluations", "decision": False},
        {**single_rows[0], "endpoint": "evaluations", "resource_id": "wk_other", "actor_type": None, "actor_id": None},
    ]
    assert search_rows == [{
        **common, "endpoint": "search", "resource_id": None, "decision": None,
        "result_count": 2, "result_ids": ["wk_demo", "wk_other"], "request_id": None,
        "operation": None, "mode": None, "client": "service", "trace": None, "participant": None,
    }]


@pytest.mark.parametrize("required,status", [(True, 503), (False, 200)])
async def test_access_log_write_failure(api, monkeypatch, caplog, required, status):
    client, app, policy, pool = api
    monkeypatch.setenv("AUTHZ_ACCESS_LOG_REQUIRED", str(required))
    app.state.logs.required = Settings(database_url="synthetic").access_log_required
    policy.evaluate.return_value = [True]
    pool.execute.side_effect = OSError("synthetic database failure")
    response = await client.post("/access/v1/evaluation", headers=ACCESS, json={**REQUEST, "resource": RESOURCE})
    assert response.status_code == status
    assert response.json() == ({"detail": "access log unavailable"} if required else {"decision": True})
    assert "access log write failed" in caplog.text
    assert "synthetic database failure" not in caplog.text


async def test_retention(api, monkeypatch):
    _, app, _, pool = api
    monkeypatch.setenv("AUTHZ_ACCESS_LOG_DAYS", "30")
    assert app.state.logs.days == 90
    app.state.logs.days = Settings(database_url="synthetic").access_log_days
    await app.state.logs.prune()
    sql, interval = pool.execute.await_args.args
    assert sql.startswith("DELETE FROM access_log WHERE created_at < now() - ")
    assert interval == timedelta(days=30)


@pytest.mark.parametrize("endpoint,filters,conditions,values,row", [
    ("access-log", {"subject": "employee_0001", "resource": "wk_demo", "action": "kb.retrieve", "decision": "false",
                    "request_id": "request-demo", "operation": "rest:search", "exclude_operation": "sync:compare",
                    "trace": TRACE_DEMO},
     ["subject_id = $1", "resource_id = $2 OR result_ids @> ARRAY[$2]", "action = $3", "decision = $4",
      "request_id = $5", "operation = $6", "operation IS DISTINCT FROM $7", "trace = $8"],
     ["employee_0001", "wk_demo", "kb.retrieve", False, "request-demo", "rest:search", "sync:compare",
      TRACE_DEMO],
     {"caller": "service", "subject_type": "user", "subject_id": "employee_0001", "actor_type": None,
      "actor_id": None, "action": "kb.retrieve", "endpoint": "evaluation", "resource_type": "kb",
      "resource_id": "wk_demo", "decision": False, "result_count": None, "result_ids": None, **CONTEXT}),
    ("audit-log", {"caller": "admin", "operation": "add", "object": "wk_demo"},
     ["caller = $1", "operation = $2", "object = $3"], ["admin", "add", "wk_demo"],
     {"caller": "admin", "operation": "add", "object": "wk_demo"}),
])
async def test_log_filter_pagination_and_access(api, endpoint, filters, conditions, values, row):
    client, _, _, pool = api
    path = f"/admin/v1/{endpoint}"
    date = datetime(2026, 1, 2, tzinfo=timezone.utc)
    start, end = date - timedelta(days=1), date + timedelta(days=1)
    first, second = [{**row, "id": number, "created_at": date} for number in (2, 1)]
    pool.fetch.side_effect = [[first, second], [second]]
    params = {**filters, "start": start.isoformat(), "end": end.isoformat(), "limit": 1}
    page = await client.get(path, headers=ADMIN, params=params)
    assert page.status_code == 200
    body = page.json()
    assert [entry["id"] for entry in body["items"]] == [2]
    sql, *args = pool.fetch.await_args.args
    assert "SELECT *" not in sql and "tenant_id" not in sql
    assert all(condition in sql for condition in conditions)
    assert args == [*values, start, end, 2]
    page = await client.get(path, headers=ADMIN, params={**params, "cursor": body["next_cursor"]})
    assert [entry["id"] for entry in page.json()["items"]] == [1]
    assert page.json()["next_cursor"] is None
    assert pool.fetch.await_args.args[-3:] == (date, 2, 2)
    assert (await client.get(path, headers={"Authorization": "Bearer synthetic-bound"})).status_code == 403
    assert (await client.get(path, headers=ACCESS)).status_code == 403
    assert (await client.get(path, headers=ADMIN, params={"limit": 501})).status_code == 422
    assert (await client.get(path, headers=ADMIN, params={"cursor": "invalid"})).status_code == 422
    assert pool.fetch.await_count == 2
