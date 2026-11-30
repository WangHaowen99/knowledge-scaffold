"""Evaluations end to end against the fakes.

Question set import, start, token renewal, snapshot, comparability, failures, optimization routing, automatic
evaluation and permissions. All data is synthetic.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from eval_harness import PACKAGE, served_digest, synthetic_cases
from fake_eval_service import Plan
from onto_kit.errors import ApiError

pytestmark = pytest.mark.asyncio

TABLE_HEAD = "## 失分归因与修订建议\n\n| # | 用例 | 归因 | 依据 | 建议修订 | 落点 |\n|---|---|---|---|---|---|\n"
SUGGESTIONS = TABLE_HEAD + (
    "| 1 | 1 | A 知识缺失 | 合成依据一 | 补充失水率规则 | `ontology/rule/失水率.md`（新建） |\n"
    "| 2 | 2 | B 语义模糊 | 合成依据二 | 补充别名 | — |\n"
    "| 3 | 3 | C 数据映射 | 合成依据三 | 改补水泵的映射 | — |\n"
    "| 4 | 4 | D 用例问题 | 合成依据四 | 核对参考答案 | — |\n"
    "| 5 | 5 | E 运行异常 | 合成依据五 | 检查消费服务 | — |\n"
    "| 6 | 6 | 证据不足 | 合成依据六 | 人工复核 | — |\n")
# case 7 fails without any attribution row, case 8 passes
MIXED = ["fail", "fail", "partial", "fail", "error", "fail", "fail", "pass"]


async def evaluated(harness, version: str = "1.3.0", user: str = "alice", **body) -> dict:
    response = await harness.start(version, user, **body)
    assert response.status_code == 202, response.text
    assert response.json()["state"] == "queued"
    return await harness.settle(response.json()["id"])


async def test_importing_a_set_copies_it_for_the_importer_and_only_changes_it_when_its_content_changes(harness):
    view = await harness.import_set(synthetic_cases(3), auto_before_publish=True)
    assert view == {"set_id": view["set_id"], "cases": 3, "auto_before_publish": True}
    remote = harness.evals.of_owner("alice", "eval-sets")
    assert len(remote) == 1 and remote[0]["body"]["cases"][2]["question"] == synthetic_cases(3)[2]["question"]
    again = await harness.import_set(synthetic_cases(3))
    assert again["set_id"] == view["set_id"] and harness.evals.of_owner("alice", "eval-sets")[0]["revision"] == 1
    assert harness.service.store.eval_set(view["set_id"])["revision"] == 1
    changed = await harness.import_set(synthetic_cases(4))
    assert changed == {"set_id": view["set_id"], "cases": 4, "auto_before_publish": True}
    assert harness.service.store.eval_set(view["set_id"])["revision"] == 2
    assert harness.evals.of_owner("alice", "eval-sets")[0]["revision"] == 2
    cleared = await harness.service.update_settings(PACKAGE, {"set_id": None, "cases": 4},
                                                    await harness.caller("alice"))
    assert cleared == {"set_id": None, "cases": 0, "auto_before_publish": True}


async def test_a_set_the_evaluation_service_refuses_is_not_imported(harness):
    harness.evals.refuse_sets = True
    with pytest.raises(ApiError) as caught:
        await harness.import_set(synthetic_cases(2))
    assert caught.value.code == "bad_request" and "用例问题格式无效" in caught.value.message
    assert harness.service.settings_view(PACKAGE)["set_id"] is None
    for body in ({"import": []}, {"set_id": "es_other"}, {"auto_before_publish": "yes"}, {"surprise": 1}, []):
        with pytest.raises(ApiError):
            await harness.service.update_settings(PACKAGE, body, await harness.caller("alice"))


async def test_an_evaluation_runs_as_its_starter_and_its_snapshot_is_readable_by_every_member(harness):
    await harness.import_set(synthetic_cases(5))
    harness.evals.plan = Plan(verdicts=["pass", "pass", "partial", "fail", "error"], polls=3, suggestions=TABLE_HEAD)
    row = await evaluated(harness)
    assert row["state"] == "completed", row["error"]
    # the evaluation service got a gateway data source on this version's profile, in the consumer adapter's workspace
    prep = harness.evals.preparations[0]
    workspace = harness.upstreams.workspace_calls[0]
    assert workspace == {"user": "alice", "package_id": PACKAGE}
    assert prep["owner"] == "alice" and prep["request_id"] == f"{row['id']}-prep"
    # onto-hub's own version through its Hub-compatible API
    assert prep["package_ref"] == {"ontology_id": PACKAGE, "release_id": "1-3-0",
                                   "package_digest": served_digest("1.3.0")}
    assert prep["connection"] == {"url": "https://data.example.com/gateway", "profile": f"{PACKAGE}@1.3.0",
                                  "token": harness.config.gateway_token, "evaluation_workspace_id": row["workspace_id"]}
    assert row["workspace_id"].startswith("kbs-eval-")
    run = harness.evals.runs[row["run_id"]]
    assert run["concurrency"] == 4 and run["owner"] == "alice"
    # identity: aud=onto-hub narrowed to ks-auth at Swarm, then exchanged at auth-server
    assert harness.upstreams.swarm_calls[0] == {"audience": "ks-auth", "scope": "ks:act", "from": "onto-hub"}
    listing = await harness.client.get(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations",
                                       headers=harness.headers("bob"))
    assert listing.status_code == 200, listing.text
    item = listing.json()["items"][0]
    assert {k: item[k] for k in ("id", "state", "score", "cases", "passed", "partial", "failed")} == {
        "id": row["id"], "state": "completed", "score": 62, "cases": 5, "passed": 2, "partial": 1, "failed": 2}
    assert item["by"] == {"id": "alice", "name": "alice"} and item["attribution"] == "ready"
    results = await harness.client.get(f"/v1/evaluations/{row['id']}/results?limit=2&offset=3",
                                       headers=harness.headers("bob"))
    assert results.json()["total"] == 5
    assert [r["verdict"] for r in results.json()["items"]] == ["fail", "error"]
    assert results.json()["items"][0]["expected"] == "合成参考答案 4"
    detail = (await harness.client.get(f"/v1/evaluations/{row['id']}", headers=harness.headers("bob"))).json()
    assert detail["summary"]["score"] == 62 and detail["summary"]["case_revision"] == 1
    assert harness.service.latest_summary(PACKAGE, "1.3.0", parent="1.2.0") == {
        "score": 62, "cases": 5, "failed": 2, "at": row["finished_at"], "previous": None, "evaluation_id": row["id"]}
    states = [data["state"] for kind, _, data in harness.registry.events if kind == "evaluation.updated"]
    assert states[0] == "queued" and "running" in states and states[-1] == "completed"


async def test_the_token_is_exchanged_again_and_handed_to_a_long_run(harness):
    await harness.import_set(synthetic_cases(2))
    # 20 status reads a minute apart: the first auth-server token (15 minutes) would expire in the middle
    harness.evals.plan = Plan(verdicts=["pass"], polls=20)
    row = await evaluated(harness)
    assert row["state"] == "completed", row["error"]
    pushes = harness.evals.pushes
    assert len(pushes) >= 2 and all(run_id == row["run_id"] for run_id, _ in pushes)
    assert len({token for _, token in pushes}) == len(pushes)
    # the delegation (10 minutes) was renewed at Swarm for onto-hub before it expired
    renewals = [c for c in harness.upstreams.swarm_calls if c["audience"] == "onto-hub"]
    run = harness.evals.runs[row["run_id"]]
    # handed over before the old one expired: the run never stopped to wait for a login
    assert renewals and run["status"] == "completed" and "waiting_auth" not in run["history"]
    assert run["login"] == pushes[-1][1]


async def test_an_evaluation_whose_task_was_lost_resumes_when_its_starter_comes_back(harness):
    await harness.import_set(synthetic_cases(1))
    harness.evals.plan = Plan(verdicts=["pass"], polls=6)
    eid = (await harness.start("1.3.0")).json()["id"]
    for _ in range(200):
        if harness.service.evaluation(eid)["state"] == "running":
            break
        await asyncio.sleep(0)
    # as after a restart: the task and the tokens in memory are gone, the record says running
    harness.service._tasks[eid].cancel()
    await harness.service.wait(eid)
    assert harness.service.evaluation(eid)["state"] == "running"
    await harness.client.get(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations", headers=harness.headers("bob"))
    assert harness.service._tasks[eid].done()
    await harness.client.get(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations", headers=harness.headers("alice"))
    row = await harness.settle(eid)
    assert row["state"] == "completed" and len(harness.evals.runs) == 1


async def test_past_the_grant_the_evaluation_waits_for_its_starter_and_resumes_with_a_new_delegation(harness):
    await harness.import_set(synthetic_cases(2))
    harness.evals.plan = Plan(verdicts=["pass"], polls=30)
    started = harness.clock()
    response = await harness.client.post(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations",
                                         headers=harness.headers("alice", gnt=int(started + 900)))
    assert response.status_code == 202, response.text
    row = await harness.settle(response.json()["id"])
    assert row["state"] == "waiting_auth" and row["error"]["code"] == "auth_required"
    # another member's visit does not resume it; the starter's does
    await harness.client.get(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations", headers=harness.headers("bob"))
    assert harness.service.evaluation(row["id"])["state"] == "waiting_auth"
    await harness.client.get(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations", headers=harness.headers("alice"))
    row = await harness.settle(row["id"])
    assert row["state"] == "completed", row["error"]
    assert harness.evals.runs[row["run_id"]]["status"] == "completed"


async def test_an_interrupted_run_is_resumed(harness):
    await harness.import_set(synthetic_cases(1))
    harness.evals.plan = Plan(verdicts=["pass"], polls=3, interrupt_at=2)
    row = await evaluated(harness)
    assert row["state"] == "completed" and harness.evals.pushes


async def test_the_previous_score_shows_only_on_the_same_set_revision(harness):
    await harness.import_set(synthetic_cases(4))
    harness.evals.plan = Plan(verdicts=["pass", "pass", "pass", "fail"], polls=1, suggestions=TABLE_HEAD)
    older = await evaluated(harness, "1.2.0")
    harness.evals.plan = Plan(verdicts=["pass"], polls=1)
    newer = await evaluated(harness, "1.3.0")
    assert (older["summary"]["score"], newer["summary"]["score"]) == (75, 100)
    assert harness.service.latest_summary(PACKAGE, "1.3.0", parent="1.2.0")["previous"] == 75
    await harness.import_set(synthetic_cases(5))
    again = await evaluated(harness, "1.3.0")
    summary = harness.service.latest_summary(PACKAGE, "1.3.0", parent="1.2.0")
    assert summary["evaluation_id"] == again["id"] and summary["previous"] is None
    assert harness.service.latest_summary(PACKAGE, "9.9.9") is None


async def test_a_mapping_revision_is_evaluated_as_itself(harness):
    harness.registry.add_version("1.3.1", kind="revision", parent="1.3.0")
    await harness.import_set(synthetic_cases(1))
    row = await evaluated(harness, "1.3.1")
    assert row["state"] == "completed", row["error"]
    prep = harness.evals.preparations[0]
    assert prep["package_ref"] == {"ontology_id": PACKAGE, "release_id": "1-3-1",
                                   "package_digest": served_digest("1.3.1")}
    assert prep["connection"]["profile"] == f"{PACKAGE}@1.3.1"


async def test_failures_carry_their_category_and_optimization_routes_them_once(harness):
    await harness.import_set(synthetic_cases(8))
    harness.evals.plan = Plan(verdicts=MIXED, polls=2, suggestions=SUGGESTIONS, suggestions_polls=2)
    row = await evaluated(harness)
    assert row["attribution"]["state"] == "ready"
    failures = await harness.client.get(f"/v1/evaluations/{row['id']}/failures", headers=harness.headers("bob"))
    items = failures.json()["items"]
    assert [(i["case_id"], i["verdict"], i["category"]) for i in items] == [
        ("q1", "fail", "knowledge"), ("q2", "fail", "knowledge"), ("q3", "partial", "data"), ("q4", "fail", "usage"),
        ("q5", "error", "usage"), ("q6", "fail", "usage"), ("q7", "fail", "usage")]
    assert items[0]["attributions"][0]["targets"] == ["ontology/rule/失水率.md"]
    assert items[0]["question"] == synthetic_cases(1)[0]["question"] and items[0]["actual"] == "合成回答 1"
    only_data = await harness.client.get(f"/v1/evaluations/{row['id']}/failures?category=data",
                                         headers=harness.headers("bob"))
    assert [i["case_id"] for i in only_data.json()["items"]] == ["q3"]
    assert (await harness.client.get(f"/v1/evaluations/{row['id']}/failures?category=other",
                                     headers=harness.headers("bob"))).status_code == 400
    body = {"version": "1.3.0", "evaluation_id": row["id"]}
    denied = await harness.client.post(f"/v1/packages/{PACKAGE}/optimizations", json=body,
                                       headers=harness.headers("bob"))
    assert denied.status_code == 403
    routed = await harness.client.post(f"/v1/packages/{PACKAGE}/optimizations", json=body,
                                       headers=harness.headers("alice"))
    assert routed.status_code == 200, routed.text
    value = routed.json()
    assert value["routed"] == {"modeling": 2, "mapping": 1, "case_fix": 1, "retest": 1}
    assert value["requests"] == ["req_0001", "req_0002"] and value["retest"] == ["q5"]
    requests = harness.registry.requests
    assert [(r[1]["kind"], r[1]["attribution"], [c["case_id"] for c in r[1]["cases"]]) for r in requests] == [
        ("eval_fix", "A", ["q1"]), ("eval_fix", "B", ["q2"])]
    assert requests[0][1]["evaluation_id"] == row["id"] and requests[0][2] == "alice"
    assert harness.service.todos(PACKAGE, "1.3.0") == [
        {"kind": "eval_mapping", "count": 1, "goto": "datasource"},
        {"kind": "eval_case_fix", "count": 1, "goto": "settings"}]
    rsi = value["rsi"]
    assert rsi["target_agent"] == "kb-consumer" and rsi["package"] == {"id": PACKAGE, "version": "1.3.0"}
    assert rsi["optimization_id"] == value["id"]
    # D (the question) and E (a runtime error) stay out of RSI; an unknown or missing attribution goes in
    assert rsi["dataset"]["cases"] == [
        {"case_id": "q6", "input": synthetic_cases(6)[5]["question"], "reference": {"answer": "合成参考答案 6"}},
        {"case_id": "q7", "input": synthetic_cases(7)[6]["question"], "reference": {"answer": "合成参考答案 7"}}]
    assert "换热站运维本体" in rsi["name"]
    again = await harness.client.post(f"/v1/packages/{PACKAGE}/optimizations", json=body,
                                      headers=harness.headers("olga"))
    assert again.json() == value and len(harness.registry.requests) == 2
    # the plugin backend records the RSI task it started from this optimization
    url = f"/v1/packages/{PACKAGE}/optimizations"
    listed = (await harness.client.get(f"{url}?version=1.3.0", headers=harness.headers("bob"))).json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == value["id"] and listed["items"][0]["rsi"] is None
    assert listed["items"][0]["routed"] == value["routed"] and listed["items"][0]["cases"] == 2
    task = {"task_id": "rsi-task-0001"}
    assert (await harness.client.post(f"{url}/{value['id']}/rsi-task", json=task,
                                      headers=harness.headers("bob"))).status_code == 403
    recorded = await harness.client.post(f"{url}/{value['id']}/rsi-task", json=task, headers=harness.headers("alice"))
    assert recorded.status_code == 200 and recorded.json()["rsi"] == {"task_id": "rsi-task-0001", "adopted": False}
    other = await harness.client.post(f"{url}/{value['id']}/rsi-task", json={"task_id": "rsi-task-0002"},
                                      headers=harness.headers("alice"))
    assert other.status_code == 409
    assert (await harness.client.post(f"{url}/opt_unknown/rsi-task", json=task,
                                      headers=harness.headers("alice"))).status_code == 404
    assert harness.service.mark_adopted(PACKAGE, "rsi-task-0001") == 1
    adopted = (await harness.client.get(url, headers=harness.headers("bob"))).json()["items"][0]["rsi"]
    assert adopted == {"task_id": "rsi-task-0001", "adopted": True}
    wrong = await harness.client.post(f"/v1/packages/{PACKAGE}/optimizations",
                                      json={"version": "1.2.0", "evaluation_id": row["id"]},
                                      headers=harness.headers("alice"))
    assert wrong.status_code == 400


async def test_optimization_waits_for_the_attribution_and_without_one_sends_everything_to_rsi(harness):
    await harness.import_set(synthetic_cases(2))
    harness.evals.plan = Plan(verdicts=["fail", "pass"], polls=1, suggestions=SUGGESTIONS, suggestions_polls=10_000)
    response = await harness.start("1.3.0")
    eid = response.json()["id"]
    for _ in range(200):
        if harness.service.evaluation(eid)["state"] == "completed":
            break
        await asyncio.sleep(0)
    body = {"version": "1.3.0", "evaluation_id": eid}
    early = await harness.client.post(f"/v1/packages/{PACKAGE}/optimizations", json=body,
                                      headers=harness.headers("alice"))
    assert early.status_code == 409 and "归因" in early.json()["error"]["message"]
    row = await harness.settle(eid)
    assert row["attribution"]["state"] == "unavailable"
    routed = await harness.client.post(f"/v1/packages/{PACKAGE}/optimizations", json=body,
                                       headers=harness.headers("alice"))
    assert routed.json()["routed"] == {"modeling": 0, "mapping": 0, "case_fix": 0, "retest": 0}
    assert [c["case_id"] for c in routed.json()["rsi"]["dataset"]["cases"]] == ["q1"]


async def test_suggestions_that_failed_for_an_expired_login_are_drafted_again(harness):
    await harness.import_set(synthetic_cases(1))
    harness.evals.plan = Plan(verdicts=["fail"], polls=1, suggestions=SUGGESTIONS,
                              suggestions_failure="登录已过期，请重新登录后点击“重新生成”")
    row = await evaluated(harness)
    assert harness.evals.regenerations == 1 and row["attribution"]["state"] == "ready"
    harness.evals.plan = Plan(verdicts=["fail"], polls=1, suggestions_failure="判分模型未返回有效的优化建议")
    other = await evaluated(harness)
    assert other["attribution"] == {"state": "failed", "rows": [], "error": "判分模型未返回有效的优化建议"}
    assert harness.evals.regenerations == 1


async def test_one_open_evaluation_per_user_and_errors_of_the_evaluation_service_fail_it(harness):
    await harness.import_set(synthetic_cases(1))
    harness.evals.plan = Plan(verdicts=["pass"], polls=5)
    first = await harness.start("1.3.0")
    second = await harness.start("1.2.0")
    assert second.status_code == 409 and second.json()["error"]["evaluation_id"] == first.json()["id"]
    await harness.settle(first.json()["id"])
    harness.evals.releases.clear()  # the evaluation service cannot fetch the version
    failed = await evaluated(harness, "1.2.0")
    assert failed["state"] == "failed" and failed["error"]["code"] == "not_found"
    assert failed["error"]["message"].startswith("评测服务：")


async def test_starting_needs_a_set_a_version_and_a_builder(harness):
    no_set = await harness.start("1.3.0")
    assert no_set.status_code == 400 and "题集" in no_set.json()["error"]["message"]
    await harness.import_set(synthetic_cases(1))
    assert (await harness.start("9.9.9")).status_code == 404
    assert (await harness.start("1.3.0", "bob")).status_code == 403
    assert (await harness.start("1.3.0", "mallory")).status_code == 404
    assert (await harness.start("1.3.0", set_id="es_unknown")).status_code == 400
    bare = await harness.client.post(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations",
                                     headers=harness.headers(None))
    assert bare.status_code == 401
    read_only = await harness.client.post(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations",
                                          headers=harness.headers("alice", scope="onto:read"))
    assert read_only.status_code == 403
    listing = await harness.client.get(f"/v1/packages/{PACKAGE}/versions/9.9.9/evaluations",
                                       headers=harness.headers("bob"))
    assert listing.status_code == 404
    unknown = await harness.client.get("/v1/evaluations/ev_unknown/failures", headers=harness.headers("bob"))
    assert unknown.status_code == 404


async def test_an_unconfigured_evaluation_service_answers_unavailable(harness):
    await harness.import_set(synthetic_cases(1))
    harness.service.config = dataclasses.replace(harness.service.config, service_url="")
    response = await harness.start("1.3.0")
    assert response.status_code == 503 and "ONTOHUB_EVAL_URL" in response.json()["error"]["message"]


async def test_publishing_a_version_starts_an_evaluation_when_the_switch_is_on(harness):
    delegation = (await harness.caller("alice")).delegation
    hook = harness.service.on_version_created
    assert await hook(PACKAGE, "1.3.0", delegation=delegation, name="Alice") is None
    await harness.import_set(synthetic_cases(1), auto_before_publish=True)
    started = await hook(PACKAGE, "1.3.0", delegation=delegation, name="Alice")
    assert started["state"] == "queued"
    row = await harness.settle(started["id"])
    assert (row["auto"], row["state"], row["user_name"]) == (1, "completed", "Alice")
    unknown = await hook(PACKAGE, "9.9.9", delegation=delegation)
    assert unknown["error"]["code"] == "not_found"
    anonymous = await hook(PACKAGE, "1.3.0", delegation=None)
    assert anonymous["error"]["code"] == "auth_required"


async def test_forgetting_a_package_drops_its_evaluations(harness):
    await harness.import_set(synthetic_cases(1))
    row = await evaluated(harness)
    harness.service.forget_package(PACKAGE)
    assert harness.service.store.evaluation(row["id"]) is None
    assert harness.service.settings_view(PACKAGE) == {"set_id": None, "cases": 0, "auto_before_publish": False}


async def test_an_attribution_wait_cut_by_the_grant_stays_pending_until_the_starter_returns(harness):
    await harness.import_set(synthetic_cases(1))
    harness.evals.plan = Plan(verdicts=["fail"], polls=2, suggestions=SUGGESTIONS, suggestions_polls=10)
    response = await harness.client.post(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations",
                                         headers=harness.headers("alice", gnt=int(harness.clock() + 400)))
    row = await harness.settle(response.json()["id"])
    assert row["state"] == "completed" and row["attribution"]["state"] == "pending"
    await harness.client.get(f"/v1/packages/{PACKAGE}/versions/1.3.0/evaluations", headers=harness.headers("alice"))
    row = await harness.settle(row["id"])
    assert row["state"] == "completed" and row["attribution"]["state"] == "ready"
    assert [r["code"] for r in row["attribution"]["rows"]][:1] == ["A"]
