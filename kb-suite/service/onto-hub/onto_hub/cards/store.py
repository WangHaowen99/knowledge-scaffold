"""Card states (contract ontology-agent/v1 §6).

A card is created by a run, referenced once in the run's output text as a ``kb-card`` code block, and
updated in place: every change bumps ``rev`` and pushes the whole card on the run's card feed. The state
carries ``t`` (ISO 8601) for when the card appeared; steps and log lines carry their own times.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from onto_kit.sse import EventLog

from ..runs.db import Db
from .types import ACTIONS

FEED_MAX_EVENTS = 5000


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def card_block(card: dict) -> str:
    """The text a card takes in the output: a ``kb-card`` code block with only its ID and type."""
    ref = json.dumps({"card": card["card_id"], "type": card["type"]}, ensure_ascii=False)
    return f"```kb-card\n{ref}\n```"


def public(card: dict) -> dict:
    return copy.deepcopy({"card_id": card["card_id"], "run_id": card["run_id"], "type": card["type"],
                          "rev": card["rev"], "state": card["state"], "actions": card["actions"]})


def default_actions(card_type: str) -> list[dict]:
    return [{"id": action_id, "label": spec.label, "enabled": spec.enabled_at_start}
            for action_id, spec in ACTIONS.get(card_type, {}).items()]


class CardStore:
    def __init__(self, db: Db) -> None:
        self._db = db
        self._cards: dict[str, dict] = {}
        self._feeds: dict[str, EventLog] = {}

    def feed(self, run_id: str) -> EventLog | None:
        return self._feeds.get(run_id)

    def open_feed(self, run_id: str) -> EventLog:
        log = self._feeds.get(run_id)
        if log is None:
            log = EventLog(max_events=FEED_MAX_EVENTS)
            self._feeds[run_id] = log
        return log

    async def close_feed(self, run_id: str) -> None:
        log = self._feeds.get(run_id)
        if log is not None:
            await log.close()

    def drop_feed(self, run_id: str) -> None:
        self._feeds.pop(run_id, None)

    def get(self, card_id: str) -> dict | None:
        card = self._cards.get(card_id)
        if card is None:
            card = self._db.get_card(card_id)
            # only cards of runs still going stay in memory; older ones are read from the database each time
            if card is not None and card["run_id"] in self._feeds:
                self._cards[card_id] = card
        return card

    def of_run(self, run_id: str) -> list[dict]:
        return self._db.cards_of_run(run_id)

    async def create(self, *, run_id: str, session_id: str, card_type: str, state: dict[str, Any],
                     actions: list[dict] | None = None) -> dict:
        card = {"card_id": new_id("crd"), "run_id": run_id, "session_id": session_id, "type": card_type, "rev": 1,
                "state": {**state, "t": state.get("t") or iso_now()},
                "actions": actions if actions is not None else default_actions(card_type)}
        await self._save(card)
        return card

    async def update(self, card_id: str, mutate: Callable[[dict], None] | None = None, *,
                     enable: dict[str, bool] | None = None) -> dict:
        card = self.get(card_id)
        if card is None:
            raise KeyError(card_id)
        if mutate is not None:
            mutate(card["state"])
        for action in card["actions"]:
            if enable and action["id"] in enable:
                action["enabled"] = enable[action["id"]]
        card["rev"] += 1
        await self._save(card)
        return card

    async def _save(self, card: dict) -> None:
        self._cards[card["card_id"]] = card
        self._db.put_card(card)
        log = self.open_feed(card["run_id"])
        if not log.closed:
            # a snapshot: the card keeps changing in place, the event must not
            await log.append("card", copy.deepcopy({"card_id": card["card_id"], "rev": card["rev"],
                                                    "state": card["state"], "actions": card["actions"]}))

    def forget_run(self, run_id: str) -> None:
        for card_id in [cid for cid, card in self._cards.items() if card["run_id"] == run_id]:
            self._cards.pop(card_id, None)
        self.drop_feed(run_id)
