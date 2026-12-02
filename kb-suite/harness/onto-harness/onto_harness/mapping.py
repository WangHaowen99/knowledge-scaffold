"""onto-hub run events (ontology-agent/v1 §5) -> HarnessProtocol events.

| run event | protocol event |
|---|---|
| ``output.delta`` | ``OutputEvent`` answer text delta (cards stay ``kb-card`` code blocks in the text) |
| ``todo`` | ``todo`` item, the whole list (right panel "进度") |
| ``reference`` | ``reference`` item, the whole list (right panel "参考信息") |
| ``artifact`` | an :class:`ArtifactFetch` the harness turns into ``file`` items (right panel "产物") |
| ``usage`` | ``UsageUpdatedEvent`` (delta) |
| ``state`` | kept as ``ProviderEvent`` |
| ``finished`` | the turn's result |
| anything else | ``ProviderEvent("onto-hub", ...)``, not dropped |
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from openjiuwen.harness_protocol import (
    ContentBlock,
    ItemEventKind,
    ItemLifecycleEvent,
    MessageRole,
    OutputChannel,
    OutputEvent,
    OutputKind,
    OutputOperation,
    ProviderEvent,
    TurnError,
    TurnEventKind,
    TurnMessage,
    TurnResult,
    TurnStatus,
    TurnTermination,
    TurnTerminationKind,
    TurnUsage,
    UsageUpdatedEvent,
    UsageUpdateMode,
)

PROVIDER = "onto-hub"
# ontology-agent/v1 §5 todo state -> the host's todo status (Swarm format_todos_for_frontend)
TODO_STATUS = {
    "pending": "pending",
    "running": "in_progress",
    "waiting": "in_progress",
    "done": "completed",
    "failed": "cancelled",
}
WAITING_NOTE = "等你确认"
REFERENCE_KINDS = frozenset({"package", "kb", "connector", "script"})


def json_safe(value: Any) -> Any:
    """``value`` as plain JSON types (unknown objects become their text)."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


@dataclass(frozen=True)
class Mapped:
    """One protocol event and the item it belongs to."""

    payload: Any
    item_id: str | None = None


@dataclass(frozen=True)
class ArtifactFetch:
    """A package version a run produced: the harness downloads ``link`` into the working directory."""

    item_id: str
    title: str
    meta: str
    link: str


def todo_entry(item: dict[str, Any]) -> dict[str, str] | None:
    """One run todo as a host todo: the result (or "等你确认") follows the title."""
    todo_id = _text(str(item.get("id"))) if item.get("id") is not None else ""
    title = _text(item.get("title"))
    if not todo_id or not title:
        return None
    state = item.get("state")
    note = _text(item.get("result"))
    if not note and state == "waiting":
        note = WAITING_NOTE
    return {
        "id": todo_id,
        "content": title,
        "activeForm": f"{title} · {note}" if note else title,
        "status": TODO_STATUS.get(state, "pending") if isinstance(state, str) else "pending",
    }


def reference_entry(item: dict[str, Any]) -> dict[str, Any] | None:
    title = _text(item.get("title"))
    if not title:
        return None
    kind = item.get("kind")
    entry: dict[str, Any] = {
        "kind": kind if kind in REFERENCE_KINDS else "other",
        "title": title,
        "meta": _text(item.get("meta")),
        "locked": item.get("locked") is True,
    }
    if isinstance(item.get("id"), str) and item["id"]:
        entry["id"] = item["id"]
    return entry


def _dicts(data: dict[str, Any]) -> list[dict[str, Any]]:
    items = data.get("items")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


@dataclass
class RunTurnState:
    """What one run produced so far, and the turn result it adds up to."""

    run_id: str
    user_text: str
    answer: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    state: str | None = None
    error: TurnError | None = None
    last_seq: int = 0
    artifacts: int = 0
    # set by the ``finished`` event only: onto-hub sends ``state: failed`` first and the error with ``finished``
    ended: bool = False

    def _output_id(self) -> str:
        return f"{self.run_id}:answer"

    def consume(self, event: str, data: dict[str, Any]) -> list[Any]:
        """Protocol events (``Mapped``) and artifact fetches for one run event."""
        if event == "output.delta":
            text = data.get("text")
            if not isinstance(text, str) or not text:
                return []
            self.answer.append(text)
            return [Mapped(OutputEvent(
                output_id=self._output_id(), kind=OutputKind.TEXT, content=text,
                operation=OutputOperation.DELTA, channel=OutputChannel.ANSWER,
            ))]
        if event == "todo":
            todos = [entry for entry in map(todo_entry, _dicts(data)) if entry is not None]
            return [Mapped(
                ItemLifecycleEvent(kind=ItemEventKind.UPDATED, item_type="todo", data={"todos": todos}),
                item_id=f"{self.run_id}:todo",
            )]
        if event == "reference":
            references = [entry for entry in map(reference_entry, _dicts(data)) if entry is not None]
            return [Mapped(
                ItemLifecycleEvent(kind=ItemEventKind.UPDATED, item_type="reference", data={"items": references}),
                item_id=f"{self.run_id}:reference",
            )]
        if event == "artifact":
            return [self._provider_event(event, data), *self._artifact_fetches(data)]
        if event == "usage":
            return self._usage(data)
        if event == "finished":
            self._finish(data)
            return []
        if event == "state":
            state = data.get("state")
            if isinstance(state, str):
                self.state = state
        return [self._provider_event(event, data)]

    def _artifact_fetches(self, data: dict[str, Any]) -> list[ArtifactFetch]:
        fetches = []
        for item in _dicts(data):
            link = _text(item.get("link"))
            title = _text(item.get("title"))
            if not link or not title:
                continue
            self.artifacts += 1
            fetches.append(ArtifactFetch(
                item_id=f"{self.run_id}:artifact:{self.artifacts}", title=title, meta=_text(item.get("meta")),
                link=link,
            ))
        return fetches

    def _usage(self, data: dict[str, Any]) -> list[Mapped]:
        delta = {"input_tokens": _int(data.get("input_tokens")), "output_tokens": _int(data.get("output_tokens"))}
        if delta["input_tokens"] is None and delta["output_tokens"] is None:
            return []
        for key, value in delta.items():
            if value is not None:
                self.usage[key] = self.usage.get(key, 0) + value
        return [Mapped(UsageUpdatedEvent(usage=TurnUsage(**delta), mode=UsageUpdateMode.DELTA))]

    def _finish(self, data: dict[str, Any]) -> None:
        self.ended = True
        state = data.get("state")
        self.state = state if isinstance(state, str) else "failed"
        error = data.get("error")
        if isinstance(error, dict):
            self.error = TurnError(
                message=str(error.get("message") or "onto-hub run failed")[:500],
                code=str(error.get("code") or "RUN_FAILED"), category="sdk_error",
            )

    @staticmethod
    def _provider_event(event: str, data: dict[str, Any]) -> Mapped:
        return Mapped(ProviderEvent(provider=PROVIDER, event_type=event, schema_version="1", payload=json_safe(data)))

    @property
    def finished(self) -> bool:
        return self.ended

    def _messages(self, final_text: str) -> tuple[TurnMessage, ...]:
        messages = [TurnMessage(
            message_id=f"user-{uuid.uuid4().hex[:12]}", role=MessageRole.USER,
            content=(ContentBlock(block_id="b0", kind="text", content=self.user_text),),
        )]
        if final_text:
            messages.append(TurnMessage(
                message_id=f"assistant-{self.run_id or uuid.uuid4().hex[:12]}", role=MessageRole.ASSISTANT,
                content=(ContentBlock(block_id="b0", kind="text", content=final_text),),
            ))
        return tuple(messages)

    def result(self, *, started_at: float, started_monotonic: float, aborted: bool = False,
               stopped: bool = False, failure: TurnError | None = None) -> tuple[TurnEventKind, TurnResult]:
        elapsed = max(0.0, time.monotonic() - started_monotonic)
        final_text = "".join(self.answer)
        common = {
            "messages": self._messages(final_text),
            "final_output": final_text,
            "usage": TurnUsage(**self.usage) if self.usage else None,
            "started_at": started_at,
            "completed_at": started_at + elapsed,
            "duration_ms": int(elapsed * 1000),
            "provider_data": {"run_id": self.run_id, "state": self.state, "last_seq": self.last_seq},
        }
        cancelled = aborted or stopped or self.state == "cancelled"
        if cancelled and failure is None:
            kind = TurnTerminationKind.HARNESS_STOP if stopped else TurnTerminationKind.USER_ABORT
            return TurnEventKind.ABORTED, TurnResult(
                status=TurnStatus.INTERRUPTED,
                termination=TurnTermination(kind=kind, message="onto-hub run was cancelled"),
                **common,
            )
        error = failure or self.error
        if error is not None or self.state != "completed":
            return TurnEventKind.FAILED, TurnResult(
                status=TurnStatus.FAILED,
                error=error or TurnError(message="onto-hub run did not complete", category="sdk_error"),
                **common,
            )
        return TurnEventKind.FINISHED, TurnResult(status=TurnStatus.COMPLETED, stop_reason="completed", **common)
