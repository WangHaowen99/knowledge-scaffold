"""Run events -> protocol events (ontology-agent/v1 §5)."""

from __future__ import annotations

from openjiuwen.harness_protocol import ItemLifecycleEvent, ProviderEvent, TurnEventKind

from onto_harness.mapping import ArtifactFetch, RunTurnState, reference_entry, todo_entry


def test_todo_states_map_to_host_statuses_with_the_result_after_the_title() -> None:
    items = (
        {"id": "a", "title": "资料分析", "state": "done", "result": "16 份"},
        {"id": "b", "title": "提取操作", "state": "waiting"},
        {"id": "c", "title": "校验", "state": "running"},
        {"id": "d", "title": "发布", "state": "failed", "result": "被拦"},
        {"id": 7, "title": "未知", "state": "weird"},
        {"id": "e"},
    )
    rows = [todo_entry(item) for item in items]
    assert rows[:5] == [
        {"id": "a", "content": "资料分析", "activeForm": "资料分析 · 16 份", "status": "completed"},
        {"id": "b", "content": "提取操作", "activeForm": "提取操作 · 等你确认", "status": "in_progress"},
        {"id": "c", "content": "校验", "activeForm": "校验", "status": "in_progress"},
        {"id": "d", "content": "发布", "activeForm": "发布 · 被拦", "status": "cancelled"},
        {"id": "7", "content": "未知", "activeForm": "未知", "status": "pending"},
    ]
    assert rows[5] is None


def test_references_keep_known_kinds_and_the_lock() -> None:
    assert reference_entry({"kind": "package", "id": "p@1.3.0", "title": "本体 v1.3.0", "meta": "锁定",
                            "locked": True}) == {"kind": "package", "title": "本体 v1.3.0", "meta": "锁定",
                                                 "locked": True, "id": "p@1.3.0"}
    assert reference_entry({"kind": "secret", "title": "x"})["kind"] == "other"
    assert reference_entry({"kind": "kb"}) is None


def test_lists_replace_whole_and_artifacts_become_fetches() -> None:
    state = RunTurnState(run_id="run_1", user_text="q")
    [todo] = state.consume("todo", {"items": [{"id": "a", "title": "t", "state": "pending"}, "junk"]})
    assert isinstance(todo.payload, ItemLifecycleEvent) and todo.item_id == "run_1:todo"
    assert len(state.consume("todo", {"items": "not a list"})[0].payload.data["todos"]) == 0
    mapped = state.consume("artifact", {"items": [{"title": "包 v1", "meta": "m", "link": "/v1/x.zip"},
                                                  {"title": "no link"}]})
    assert isinstance(mapped[0].payload, ProviderEvent)
    assert mapped[1:] == [ArtifactFetch(item_id="run_1:artifact:1", title="包 v1", meta="m", link="/v1/x.zip")]


def test_cancelled_and_unfinished_runs() -> None:
    cancelled = RunTurnState(run_id="r", user_text="q")
    cancelled.consume("finished", {"state": "cancelled"})
    assert cancelled.result(started_at=0.0, started_monotonic=0.0)[0] is TurnEventKind.ABORTED
    open_run = RunTurnState(run_id="r", user_text="q")
    open_run.consume("state", {"state": "running"})
    assert open_run.result(started_at=0.0, started_monotonic=0.0)[0] is TurnEventKind.FAILED
    assert open_run.consume("usage", {"input_tokens": -1}) == []
