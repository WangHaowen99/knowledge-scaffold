"""Card types and their actions (contract ontology-agent/v1 §6.3), with who may take each action.

``capability`` is the service-key capability the call needs after the token's scopes (``read`` from
``onto:read``, ``write`` from ``onto:write``). ``role`` is the least role on the card's package. Every action
also needs the caller to own the session the card belongs to (or be ``onto-admin``). ``live`` actions need
the run to be still running; the others work on cards of finished runs too (they only read).
Labels are the prototype's button texts.
"""

from __future__ import annotations

from dataclasses import dataclass

MATERIAL_ANALYSIS = "material_analysis"
QUESTION = "question"
CHECK = "check"
PUBLISH = "publish"
PUBLISHED_LINE = "published_line"
OPEN_PACKAGE = "open_package"
DATASOURCE_SETUP = "datasource_setup"
STEPS = "steps"
REASONING_PATH = "reasoning_path"
ANSWER = "answer"
EVIDENCE_CHAIN = "evidence_chain"

CARD_TYPES = (MATERIAL_ANALYSIS, QUESTION, CHECK, PUBLISH, PUBLISHED_LINE, OPEN_PACKAGE, DATASOURCE_SETUP, STEPS,
              REASONING_PATH, ANSWER, EVIDENCE_CHAIN)


@dataclass(frozen=True)
class ActionSpec:
    label: str
    capability: str = "read"
    role: str | None = None
    live: bool = False
    enabled_at_start: bool = True


ACTIONS: dict[str, dict[str, ActionSpec]] = {
    QUESTION: {
        "select": ActionSpec("选择", "write", "builder", live=True),
        "answer": ActionSpec("确认", "write", "builder", live=True),
    },
    PUBLISH: {
        "view_changes": ActionSpec("查看变更"),
        "publish": ActionSpec("发布", "write", "builder", live=True),
    },
    PUBLISHED_LINE: {"open_package": ActionSpec("打开本体包")},
    DATASOURCE_SETUP: {
        "auto": ActionSpec("AI 自动配置", live=True),
        "manual": ActionSpec("手动配置", live=True),
        "adjust": ActionSpec("去调整", live=True, enabled_at_start=False),
        "confirm": ActionSpec("确认并继续", live=True, enabled_at_start=False),
    },
    ANSWER: {"open_evidence": ActionSpec("查看证据")},
    EVIDENCE_CHAIN: {"open_evidence": ActionSpec("查看证据")},
}


def action_spec(card_type: str, action_id: str) -> ActionSpec | None:
    return ACTIONS.get(card_type, {}).get(action_id)
