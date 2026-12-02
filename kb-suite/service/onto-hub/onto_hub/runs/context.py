"""What a running flow (modeling or consumer) works with: the services, and the run it writes events to."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from onto_kit.sse import EventLog

from ..cards.store import CardStore, card_block
from ..clients.consumer import ConsumerClient
from ..clients.kbsearch import KbSearch
from ..clients.modeling import ModelingClient
from ..evidence.store import EvidenceStore
from .datasvc import DataService
from .db import Db
from .identity import Identity
from .llm import StructuredModel
from .ports import RegistryPort
from .settings import RunsSettings

TERMINAL = ("completed", "failed", "cancelled")
RUN_LOG_MAX = 20000

# (card_id, action_id, args, who took it)
ActionHandler = Callable[[str, str, dict, "ActionCall"], Awaitable[None]]


@dataclass
class Services:
    registry: RegistryPort
    settings: RunsSettings
    db: Db
    cards: CardStore
    evidence: EvidenceStore
    modeling: ModelingClient
    consumer: ConsumerClient
    data: DataService
    kb: KbSearch
    model: StructuredModel


@dataclass
class ActionCall:
    """Who took a card action, to act for them downstream (their own token, not the run's)."""

    identity: Identity
    user: str


@dataclass
class RunHandle:
    run_id: str
    session_id: str
    agent: str
    owner: str
    message: str
    turn: int
    identity: Identity
    # the host's system prompt for the agent (ontology-agent/v1 §4 ``instructions``)
    instructions: str = ""
    state: str = "queued"
    log: EventLog = field(default_factory=lambda: EventLog(max_events=RUN_LOG_MAX))
    task: asyncio.Task | None = None
    finished_at: float | None = None
    handlers: dict[str, ActionHandler] = field(default_factory=dict)
    steer_queue: list[str] = field(default_factory=list)
    on_steer: Callable[[str], Awaitable[bool]] | None = None
    on_cancel: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    tail: str = ""
    package: dict | None = None

    @property
    def done(self) -> bool:
        return self.state in TERMINAL


class RunContext:
    """Event writing helpers for one run. Text goes out as ``output.delta``; cards as code blocks."""

    def __init__(self, handle: RunHandle, services: Services) -> None:
        self.handle = handle
        self.services = services

    @property
    def run_id(self) -> str:
        return self.handle.run_id

    @property
    def session_id(self) -> str:
        return self.handle.session_id

    async def event(self, type_: str, data: dict[str, Any]) -> None:
        if not self.handle.log.closed:
            await self.handle.log.append(type_, data)

    async def text(self, delta: str) -> None:
        if not delta:
            return
        self.handle.tail = (self.handle.tail + delta)[-2:]
        await self.event("output.delta", {"text": delta})

    async def paragraph(self, text: str) -> None:
        """A text paragraph of its own: a blank line before it when the output already has text."""
        await self.text(self._gap() + text.strip())

    def _gap(self) -> str:
        if not self.handle.tail:
            return ""
        if self.handle.tail.endswith("\n\n"):
            return ""
        return "\n" if self.handle.tail.endswith("\n") else "\n\n"

    async def card(self, card_type: str, state: dict[str, Any], actions: list[dict] | None = None) -> dict:
        """Create a card and put its code block in the text, with a blank line before and after."""
        card = await self.services.cards.create(run_id=self.run_id, session_id=self.session_id,
                                                card_type=card_type, state=state, actions=actions)
        await self.text(f"{self._gap()}{card_block(card)}\n\n")
        return card

    async def update_card(self, card_id: str, mutate: Callable[[dict], None] | None = None, *,
                          enable: dict[str, bool] | None = None) -> dict:
        return await self.services.cards.update(card_id, mutate, enable=enable)

    def on_action(self, card_id: str, handler: ActionHandler) -> None:
        self.handle.handlers[card_id] = handler

    async def set_state(self, state: str, reason: str | None = None) -> None:
        if self.handle.done or self.handle.state == state:
            return
        self.handle.state = state
        self.services.db.set_run_state(self.run_id, state)
        data = {"state": state}
        if reason:
            data["reason"] = reason
        await self.event("state", data)

    async def todo(self, items: list[dict]) -> None:
        await self.event("todo", {"items": items})

    async def reference(self, items: list[dict]) -> None:
        await self.event("reference", {"items": items})

    async def artifact(self, items: list[dict]) -> None:
        await self.event("artifact", {"items": items})

    async def usage(self, input_tokens: int, output_tokens: int) -> None:
        await self.event("usage", {"input_tokens": input_tokens, "output_tokens": output_tokens})

    def link(self, package_id: str, version: str, tab: str) -> str:
        return self.services.settings.package_link.format(package_id=package_id, version=version, tab=tab)

    @staticmethod
    def now() -> float:
        return time.time()
