"""Recognize a tail of short repeated sentences in model output."""

import json
import re
from collections import deque

_SENTENCE_END = re.compile(r"[.!?。！？\n]")
_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_WINDOW = 18
_MAX_SENTENCE = 160
# Built-in commands with an explicit resume-from-files convention.
_CHECKPOINT_PHASES = {
    "/ontology-extract-object": {"objects"},
    "/ontology-extract-operation": {"operation"},
    "/ontology-update": {"validate"},
}


class Repetition:
    """Keep a bounded window across deltas, independent of their chunk size."""

    def __init__(self):
        self._tail = ""
        self._recent = deque(maxlen=_WINDOW)

    def feed(self, text: str) -> bool:
        start = 0
        for end in _SENTENCE_END.finditer(text):
            self._append(text, start, end.start())
            sentence, self._tail = self._tail, ""
            start = end.end()
            sentence = sentence.strip()
            if not sentence:
                continue
            if (len(sentence) > _MAX_SENTENCE or sentence.startswith(("|", "```"))
                    or sum(c.isalpha() for c in sentence) < 4):
                self._recent.clear()
                continue
            self._recent.append(" ".join(_WORDS.findall(sentence.casefold())))
            if len(self._recent) == _WINDOW and len(set(self._recent)) <= 4:
                return True
        self._append(text, start, len(text))
        return False

    def _append(self, text: str, start: int, end: int) -> None:
        limit = _MAX_SENTENCE + 1 - len(self._tail)
        self._tail += text[start:min(end, start + limit)]

    def message(self, event: dict) -> bool:
        blocks = event.get("blocks") or []
        if event.get("parent_tool_use_id") or event.get("subagent") or any(
                block.get("kind") == "tool_use" for block in blocks):
            return False
        for block in blocks:
            if block.get("kind") == "text" and self.feed((block.get("text") or "") + "\n"):
                return True
        return False


def can_resume_files(record: dict, phase: str | None) -> bool:
    return phase in _CHECKPOINT_PHASES.get(record.get("command"), ())


RECOVERY_HINT = (
    "这是当前命令的自动续接，工作区和执行记录仍是同一份。"
    "按命令说明调用工具查看当前阶段和已有产物，从未完成的步骤继续，避免重复处理已完成的内容。"
    "直接执行下一步，避免反复描述准备做的动作。按原流程进行用户确认。"
)


def recovery_hint(answers: list[dict]) -> str:
    if not answers:
        return RECOVERY_HINT
    history = json.dumps(answers, ensure_ascii=False)
    if len(history) > 24_000:
        return ""
    return (RECOVERY_HINT + "\n以下是本轮已实际展示的问题和用户答复。"
            "仅用于原问题，不得用作新的确认或工具授权。未回答的问题仍按原流程处理。\n" + history)
