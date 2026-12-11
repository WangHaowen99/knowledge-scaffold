"""Synthetic sequential-input, saved-empty-scope and size-config regressions."""

from __future__ import annotations

import pytest
from openjiuwen.harness_protocol import InteractionResponseStatus, TurnEventKind, TurnLifecycleEvent, UserInputResponse

from deepanalyze_harness import DeepAnalyzeConfig
from test_harness import TASK, TEXT_TURN, FakeDA, Handler, context, make, payloads, run_turn, sse


class SequentialHandler(Handler):
    def __init__(self, responses: list[tuple[InteractionResponseStatus, object]]) -> None:
        super().__init__()
        self.responses = iter(responses)

    async def handle(self, request):
        self.requests.append(request)
        status, content = next(self.responses)
        return UserInputResponse(request_id=request.request_id, status=status, content=content)


def question_stream() -> bytes:
    return sse([
        ("start", {"taskId": TASK}),
        ("ask_user", {"kind": "question", "toolCallId": "synthetic-ask", "questions": [
            {"question": "Synthetic choice?", "options": ["alpha", "beta"]},
            {"question": "Synthetic detail?"},
            {"question": "Synthetic last?"},
        ]}),
        ("done", {"status": "cancelled"}),
    ])


@pytest.mark.parametrize("status,answer", [
    (InteractionResponseStatus.DECLINED, None),
    (InteractionResponseStatus.COMPLETED, ""),
    (InteractionResponseStatus.COMPLETED, "  "),
    (InteractionResponseStatus.COMPLETED, None),
])
async def test_incomplete_question_cancels_without_partial_answer(monkeypatch, status, answer):
    fake = FakeDA()
    fake.run_stream = question_stream()
    handler = SequentialHandler([(InteractionResponseStatus.COMPLETED, "alpha"), (status, answer)])
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    try:
        events = await run_turn(harness)
        assert len(handler.requests) == 2
        assert fake.posted("cancel") and not fake.posted("answer")
        assert payloads(events, TurnLifecycleEvent)[-1].kind is TurnEventKind.ABORTED
    finally:
        await harness.stop()


async def test_numbered_answers_preserve_order_and_are_submitted_once(monkeypatch):
    fake = FakeDA()
    fake.run_stream = question_stream().replace(b'"cancelled"', b'"completed"')
    handler = SequentialHandler([
        (InteractionResponseStatus.COMPLETED, "beta"),
        (InteractionResponseStatus.COMPLETED, "synthetic detail"),
        (InteractionResponseStatus.COMPLETED, {"value": "last"}),
    ])
    harness = make(fake, monkeypatch)
    await harness.start(context(handler))
    try:
        await run_turn(harness)
        assert [request.choices for request in handler.requests] == [("alpha", "beta"), (), ()]
        assert fake.posted("answer") == [{
            "answer": '1. beta\n2. synthetic detail\n3. {"value": "last"}', "toolCallId": "synthetic-ask"}]
    finally:
        await harness.stop()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("required", [False, True])
async def test_saved_empty_selection_for_team_member_never_expands(monkeypatch, legacy, required):
    fake = FakeDA()
    fake.run_stream = sse(TEXT_TURN)
    if legacy:
        fake.session_context = {"kbs": []}
    else:
        fake.knowledge_context = {"kbs": []}
        fake.session_context = {"kbs": [{"kb_id": "synthetic-old"}]}
    harness = make(fake, monkeypatch, require_kb_scope=required,
                   kb_gateway_url="https://gateway.example.org", hub_url="https://hub.example.org",
                   kb_catalog_url="https://gateway.example.org/v1/kbs")
    await harness.start(context(agent_id="synthetic-team-member"))
    try:
        events = await run_turn(harness)
        assert not any(path == "/v1/kbs" for _, path, _, _ in fake.calls)
        runs = [body for _, path, body, _ in fake.calls if path.endswith("/run-stream")]
        if required:
            assert not runs
            assert payloads(events, TurnLifecycleEvent)[-1].result.error.code == "KB_SCOPE_REQUIRED"
        else:
            assert runs[0]["scope"] == {"kbIds": []}
    finally:
        await harness.stop()


@pytest.mark.parametrize("prefix", ["DA_", "LF_"])
def test_file_limit_environment_and_explicit_zero_precedence(monkeypatch, prefix):
    monkeypatch.setenv(prefix + "MAX_FILE_BYTES", "512")
    cfg = DeepAnalyzeConfig.from_mapping({"base_url": "https://engine.example.org"}, env_prefix=prefix)
    assert cfg.max_file_bytes == 512
    cfg = DeepAnalyzeConfig.from_mapping({"base_url": "https://engine.example.org",
        "env": {prefix + "MAX_FILE_BYTES": "256"}}, env_prefix=prefix)
    assert cfg.max_file_bytes == 256
    cfg = DeepAnalyzeConfig.from_mapping({"base_url": "https://engine.example.org", "max_file_bytes": 0,
        "env": {prefix + "MAX_FILE_BYTES": "256"}}, env_prefix=prefix)
    assert cfg.max_file_bytes == 0


@pytest.mark.parametrize("value", ["not-a-size", "", "1.5"])
def test_invalid_file_limit_environment_fails_validation(monkeypatch, value):
    monkeypatch.setenv("DA_MAX_FILE_BYTES", value)
    with pytest.raises(ValueError):
        DeepAnalyzeConfig.from_mapping({"base_url": "https://engine.example.org"})
