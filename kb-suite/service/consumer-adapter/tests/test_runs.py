"""Runs end to end against the fake consumer: event normalization, request ids, follow-ups, resume, cancel."""

from __future__ import annotations

import asyncio

from conftest import PACKAGE_ID, ends_run, open_session, read_events


def by_type(events: list[dict], kind: str) -> list[dict]:
    return [e["data"] for e in events if e["type"] == kind]


def engine_run(stack, index: int = -1):
    return list(stack.consumer.runs.values())[index]


async def start(client, session_id: str, **body) -> str:
    resp = await client.post(f"/v1/sessions/{session_id}/runs", json={"question": "P-07 小时补水量正常吗", **body})
    assert resp.status_code == 201, resp.text
    return resp.json()["run_id"]


async def test_events_are_normalized_for_the_four_tool_kinds(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id)
        events = await read_events(client, run_id)
    started = by_type(events, "tool.started")
    finished = {e["call_id"]: e for e in by_type(events, "tool.finished")}
    assert [s["kind"] for s in started] == ["read_ontology", "read_ontology", "search_evidence", "query_data",
                                            "run_script"]
    assert [s["seq"] for s in started] == [1, 2, 3, 4, 5]
    assert started[0]["target"] == {"type": "root", "key": ""}
    assert started[1]["target"] == {"type": "object", "key": "补水泵"}
    assert started[1]["input"] == {"resource": "object", "key": "补水泵"}
    assert started[2]["target"] is None
    assert started[3]["target"] == {"type": "object", "key": "补水泵"}
    assert started[4]["target"] == {"type": "operation", "key": "补水量诊断"}
    assert started[4]["input"] == {"operation_key": "补水量诊断", "arguments": {"pump": "P-07"}}

    hits = finished[started[2]["call_id"]]["output"]["hits"]
    assert hits == [{"evidence_id": "ont_ev_" + "a" * 20, "key": "补水量异常", "resource": "rule", "section": "判定",
                     "snippet": "小时补水量超过阈值即为异常"}]
    assert finished[started[2]["call_id"]]["summary"] == "1 处命中"

    query = finished[started[3]["call_id"]]
    assert query["status"] == "ok"
    assert query["output"]["rows"] == [{"泵编号": "P-00", "小时补水量": 1.5}, {"泵编号": "P-01", "小时补水量": 2.5},
                                       {"泵编号": "P-02", "小时补水量": 3.5}]
    assert query["output"]["row_count"] == 3
    assert query["output"]["columns"] == ["泵编号", "小时补水量"]
    # exactly the request ids onto-data received from the consumer (they appear in no consumer event)
    assert query["output"]["request_ids"] == stack.gateway.request_ids()
    assert query["output"]["request_ids"][0].startswith("request_")
    assert stack.gateway.queries[0]["profile"] == f"{PACKAGE_ID}@1.3.0"
    assert stack.gateway.queries[0]["idempotency_key"] == query["output"]["request_ids"][0]

    # the script output was cut to 4096 by the consumer; the adapter fetched it in full
    script = finished[started[4]["call_id"]]
    assert script["output"]["stdout"].startswith("检修建议")
    assert len(script["output"]["stdout"]) == len("检修建议：P-07 补水量偏高\n") + 5000
    assert script["truncated"] is False

    progress = by_type(events, "tool.progress")
    assert any("Provider计划" in p["message"] for p in progress)
    answer = "".join(d["text"] for d in by_type(events, "answer.delta"))
    assert answer == "P-07 的小时补水量偏高 [ctx:k1]。"
    done = by_type(events, "finished")[-1]
    assert done["state"] == "completed"
    assert done["content"] == answer
    assert done["usage"] == {"input_tokens": 100, "output_tokens": 20}


async def test_full_tool_output_is_served(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id)
        events = await read_events(client, run_id)
        script_call = by_type(events, "tool.started")[4]["call_id"]
        resp = await client.get(f"/v1/runs/{run_id}/tool-outputs/{script_call}")
        missing = await client.get(f"/v1/runs/{run_id}/tool-outputs/nope")
    assert resp.status_code == 200
    assert len(resp.text) == len("检修建议：P-07 补水量偏高\n") + 5000
    assert missing.status_code == 404


async def test_many_rows_are_cut_to_fifty_and_marked(stack):
    stack.gateway.rows = 80
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id)
        events = await read_events(client, run_id)
    query = [e for e in by_type(events, "tool.finished") if "rows" in e["output"]][0]
    assert len(query["output"]["rows"]) == 50
    assert query["output"]["row_count"] == 80
    assert query["truncated"] is True
    assert query["output"]["request_ids"] == stack.gateway.request_ids()


async def test_revision_retry_reports_both_request_ids(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="重试：P-07 小时补水量")
        events = await read_events(client, run_id)
    query = [e for e in by_type(events, "tool.finished") if "request_ids" in e["output"]][0]
    assert len(stack.gateway.request_ids()) == 2
    assert query["output"]["request_ids"] == stack.gateway.request_ids()


async def test_request_ids_stay_with_their_own_run(stack):
    async with stack.client() as client:
        first = await open_session(stack, client)
        first_run = await start(client, first)
        first_events = await read_events(client, first_run)
        second_run = await start(client, first, question="再查一次 P-07 小时补水量")
        second_events = await read_events(client, second_run)
    ids_first = [e for e in by_type(first_events, "tool.finished") if "request_ids" in e["output"]][0]
    ids_second = [e for e in by_type(second_events, "tool.finished") if "request_ids" in e["output"]][0]
    assert ids_first["output"]["request_ids"] == stack.gateway.request_ids()[:1]
    assert ids_second["output"]["request_ids"] == stack.gateway.request_ids()[1:]


async def test_context_and_instructions_are_put_around_the_question(stack):
    context = [{"id": f"k{i}", "text": "补水泵巡检规程" + "。" * 2000, "source": {"title": "巡检手册"}}
               for i in range(8)]
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="P-07 正常吗", context=context,
                             instructions="只用本体包里的规则作答")
        await read_events(client, run_id)
    request = engine_run(stack).request
    assert request.startswith("【回答要求】\n只用本体包里的规则作答\n\n【问题】\nP-07 正常吗")
    assert "[ctx:k0]（来源：巡检手册）" in request
    assert "[ctx:k5]" in request and "[ctx:k6]" not in request
    assert "补水泵巡检规程" + "。" * 1493 + "\n" in request + "\n"
    # the session's version travels with every run
    assert engine_run(stack).arguments == {"selected_ontology_id": PACKAGE_ID, "selected_ontology_version": "1.3.0"}


async def test_plain_question_is_sent_as_is(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="P-07 正常吗")
        await read_events(client, run_id)
    assert engine_run(stack).request == "P-07 正常吗"


async def test_instructions_over_the_limit_are_refused(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        resp = await client.post(f"/v1/sessions/{session_id}/runs",
                                 json={"question": "P-07 正常吗", "instructions": "要" * 8001})
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "bad_request"
    assert stack.consumer.runs == {}


async def test_follow_up_question_continues_the_same_run(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="追问：本月补水量")
        first = await read_events(client, run_id)
        interaction = by_type(first, "interaction")[0]
        assert interaction["prompt"] == "按哪个站统计？"
        assert interaction["options"] == [{"id": "station_a", "label": "一号站"},
                                          {"id": "station_b", "label": "二号站"}]
        assert by_type(first, "finished")[-1]["state"] == "awaiting_input"
        resp = await client.post(f"/v1/runs/{run_id}/interactions/{interaction['interaction_id']}",
                                 json={"option_id": "station_b"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["run_id"] == run_id
        rest = await read_events(client, run_id, after=first[-1]["seq"])
    assert by_type(rest, "finished")[-1] == {"state": "completed", "content": "按你的选择，补水泵 P-07 需要检修。"}
    assert rest[0]["seq"] == first[-1]["seq"] + 1
    # the follow-up consumer run numbers its tool calls from call_1 again; the run keeps them apart
    ids = [e["call_id"] for e in by_type(first + rest, "tool.started")]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert [e["seq"] for e in by_type(first + rest, "tool.started")] == [1, 2]
    assert {e["call_id"] for e in by_type(rest, "tool.finished")} == {ids[1]}
    follow_up = engine_run(stack)
    assert follow_up.interaction_response == {"interaction_id": interaction["interaction_id"],
                                              "type": "single_choice", "option_id": "station_b"}
    assert follow_up.request == "二号站"
    assert len(stack.consumer.runs) == 2


async def test_follow_up_answer_by_label_and_free_text(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="追问：本月补水量")
        first = await read_events(client, run_id)
        iid = by_type(first, "interaction")[0]["interaction_id"]
        wrong = await client.post(f"/v1/runs/{run_id}/interactions/{iid}", json={"text": "三号站"})
        assert wrong.status_code == 400
        stale = await client.post(f"/v1/runs/{run_id}/interactions/other", json={"option_id": "station_a"})
        assert stale.status_code == 409
        ok = await client.post(f"/v1/runs/{run_id}/interactions/{iid}", json={"text": "一号站"})
        assert ok.status_code == 200
        await read_events(client, run_id, after=first[-1]["seq"])
    assert engine_run(stack).interaction_response["option_id"] == "station_a"

    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="填写：本月补水量")
        first = await read_events(client, run_id)
        iid = by_type(first, "interaction")[0]["interaction_id"]
        ok = await client.post(f"/v1/runs/{run_id}/interactions/{iid}", json={"text": "2026-11-01"})
        assert ok.status_code == 200
        await read_events(client, run_id, after=first[-1]["seq"])
    assert engine_run(stack).interaction_response == {"interaction_id": iid, "type": "input", "value": "2026-11-01"}


async def test_new_question_while_waiting_drops_the_pending_one(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        waiting = await start(client, session_id, question="追问：本月补水量")
        await read_events(client, waiting)
        run_id = await start(client, session_id)
        events = await read_events(client, run_id)
        old = await read_events(client, waiting, stop=ends_run)
    assert by_type(old, "finished")[-1]["state"] == "cancelled"
    assert by_type(events, "finished")[-1]["state"] == "completed"
    cancels = [r for r in stack.consumer.requests if r[1].endswith("/cancel") and "/interactions/" in r[1]]
    assert len(cancels) == 1


async def test_second_run_while_one_is_running_is_a_conflict(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        await start(client, session_id, question="慢慢说")
        resp = await client.post(f"/v1/sessions/{session_id}/runs", json={"question": "P-07"})
    assert resp.status_code == 409


async def test_stream_resumes_after_a_disconnect(stack):
    stack.consumer.drop_stream_after = 4
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id)
        events = await read_events(client, run_id)
    assert [s["seq"] for s in by_type(events, "tool.started")] == [1, 2, 3, 4, 5]
    assert by_type(events, "finished")[-1]["state"] == "completed"
    streams = [r for r in stack.consumer.requests if r[1].endswith("/events")]
    assert len(streams) >= 2


async def test_replay_gone_while_running_reports_an_interrupted_run(stack):
    """A 410 for a run that has not ended means the consumer lost it (restart): say so, keep what arrived."""
    original = stack.consumer.scenario

    async def scenario(run):
        await run.tool("ontology_context", {"ontology_id": run.ontology_id, "resource": "root"}, "# 根目录")
        stack.consumer.replay_gone.add(run.run_id)
        await asyncio.sleep(3)  # the "lost" run: nothing more is persisted while the adapter reconnects
        await original(run)

    stack.consumer.scenario = scenario
    stack.consumer.drop_stream_after = 4
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id)
        events = await read_events(client, run_id)
    assert [s["kind"] for s in by_type(events, "tool.started")] == ["read_ontology"]
    finished = by_type(events, "finished")[-1]
    assert finished["state"] == "failed"
    assert finished["error"]["code"] == "engine_run_interrupted"


async def test_replay_gone_after_the_run_ended_recovers_everything(stack):
    original = stack.consumer.scenario

    async def scenario(run):
        await original(run)
        stack.consumer.replay_gone.add(run.run_id)

    stack.consumer.scenario = scenario
    stack.consumer.drop_stream_after = 3
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id)
        await asyncio.sleep(0.5)
        events = await read_events(client, run_id)
    assert [s["seq"] for s in by_type(events, "tool.started")] == [1, 2, 3, 4, 5]
    query = [e for e in by_type(events, "tool.finished") if "request_ids" in e["output"]][0]
    assert query["output"]["request_ids"] == stack.gateway.request_ids()
    assert by_type(events, "finished")[-1]["state"] == "completed"


async def test_cancel_a_running_run(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="慢慢说")
        await asyncio.sleep(0.3)
        resp = await client.post(f"/v1/runs/{run_id}/cancel")
        assert resp.status_code == 200
        events = await read_events(client, run_id)
    assert by_type(events, "finished")[-1]["state"] == "cancelled"
    assert engine_run(stack).cancel_requested is True


async def test_cancel_while_waiting_for_an_answer(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id, question="追问：本月补水量")
        await read_events(client, run_id)
        resp = await client.post(f"/v1/runs/{run_id}/cancel")
        assert resp.json()["state"] == "cancelled"
        events = await read_events(client, run_id, stop=ends_run)
        again = await client.post(f"/v1/runs/{run_id}/cancel")
    assert by_type(events, "finished")[-1]["state"] == "cancelled"
    assert again.json()["state"] == "cancelled"
    session = stack.consumer.sessions[stack.state.store.session(session_id).engine_session_id]
    assert session["pending_interaction"] is None


async def test_runs_are_idempotent_per_key(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        body = {"question": "P-07 正常吗"}
        first = await client.post(f"/v1/sessions/{session_id}/runs", json=body, headers={"Idempotency-Key": "r-1"})
        second = await client.post(f"/v1/sessions/{session_id}/runs", json=body, headers={"Idempotency-Key": "r-1"})
        await read_events(client, first.json()["run_id"])
    assert first.json()["run_id"] == second.json()["run_id"]
    assert len(stack.consumer.runs) == 1


async def test_evidence_lookup(stack):
    async with stack.client() as client:
        session_id = await open_session(stack, client)
        run_id = await start(client, session_id)
        await read_events(client, run_id)
        static = await client.get(f"/v1/evidence/ont_ev_{'a' * 20}")
        runtime_id = next(key for _, key in stack.consumer.evidence if key.startswith("ev_"))
        runtime = await client.get(f"/v1/evidence/{runtime_id}")
        missing = await client.get(f"/v1/evidence/ont_ev_{'b' * 20}")
    assert static.status_code == 200
    assert static.json() == {"kind": "ontology_evidence", "resource": "rule", "key": "补水量异常", "section": "判定",
                             "content": "小时补水量超过阈值即为异常。", "source_path": "rules/补水量异常.md",
                             "evidence_id": "ont_ev_" + "a" * 20, "title": "补水量异常"}
    assert runtime.json()["kind"] == "provider_query"
    assert runtime.json()["key"] == "补水泵" and runtime.json()["row_count"] == 3
    assert missing.status_code == 404


async def test_runs_of_other_users_are_invisible(stack):
    async with stack.client("u1") as owner, stack.client("u2") as other:
        session_id = await open_session(stack, owner)
        run_id = await start(owner, session_id)
        await read_events(owner, run_id)
        assert (await other.get(f"/v1/runs/{run_id}/events")).status_code == 404
        assert (await other.post(f"/v1/runs/{run_id}/cancel")).status_code == 404
        assert (await other.get(f"/v1/evidence/ont_ev_{'a' * 20}")).status_code == 404
