"""Detect bounded text cycles and completed tool cycles without progress."""

import hashlib
import json
import re
from collections import Counter, deque

_SENTENCE_END = re.compile(r"[.!?。！？\n]")
_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_WINDOW = 18
_MAX_SENTENCE = 160
_FRAGMENT_STEP = 64
_FRAGMENT_LIMIT = 4096
_FRAGMENT_MIN = 384
_LINE_LIMIT = 2048
_LINE_WINDOW = 12
_LINE_MIN_LENGTH = 160
_LINE_SHINGLE_SIZE = 8
_LINE_SHINGLE_OVERLAP = 8
_LINE_INTERNAL_REPEATS = 4
_FENCE = re.compile(r"^\s*(?:`{3,}|~{3,})")
_SPACE = re.compile(r"\s")
_READ_TOOLS = frozenset({"Read", "Grep", "Glob", "LS"})
_INTERACTION_TOOLS = frozenset({"AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "Task", "Agent"})
_TOOL_WINDOW = 24
_TOOL_PERIOD = 4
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
            if len(self._recent) == _WINDOW:
                counts = Counter(self._recent)
                repeated = sum(count for count in counts.values() if count > 1)
                if len(counts) <= 4 or (repeated >= _WINDOW - 4 and max(counts.values()) >= 4):
                    return True
        self._append(text, start, len(text))
        return False

    def _append(self, text: str, start: int, end: int) -> None:
        limit = _MAX_SENTENCE + 1 - len(self._tail)
        self._tail += text[start:min(end, start + limit)]

    def copy(self):
        other = Repetition()
        other._tail = self._tail
        other._recent = self._recent.copy()
        return other

    def message(self, event: dict) -> bool:
        blocks = event.get("blocks") or []
        if event.get("parent_tool_use_id") or event.get("subagent") or any(
                block.get("kind") == "tool_use" for block in blocks):
            return False
        for block in blocks:
            if block.get("kind") == "text" and self.feed((block.get("text") or "") + "\n"):
                return True
        return False


class ContentRepetition:
    """Track repeated sentences, fragments, and long prose across chunks."""

    def __init__(self):
        self._tail = ""
        self._line = ""
        self._line_text = ""
        self._line_since_check = 0
        self._recent_lines = deque(maxlen=_LINE_WINDOW)
        self._line_kind = None
        self._fenced = False
        self._since_check = 0
        self._sentences = Repetition()

    def copy(self):
        other = ContentRepetition()
        other._tail = self._tail
        other._line = self._line
        other._line_text = self._line_text
        other._line_since_check = self._line_since_check
        other._recent_lines = self._recent_lines.copy()
        other._line_kind = self._line_kind
        other._fenced = self._fenced
        other._since_check = self._since_check
        other._sentences = self._sentences.copy()
        return other

    def feed(self, text: str) -> bool:
        for index, line in enumerate(text.split("\n")):
            if index:
                if self._line_kind == "fence":
                    self._fenced = not self._fenced
                if self._line_kind == "prose" and self._append("\n"):
                    return True
                if self._line_kind == "prose" and self._repeated_line(record=True):
                    return True
                self._line = ""
                self._line_text = ""
                self._line_since_check = 0
                self._line_kind = None
            if self._line_kind is None:
                line = self._line + line
                prefix = line.lstrip()
                if len(line) < 32 and prefix in ("", "`", "``", "~", "~~"):
                    self._line = line
                    continue
                self._line_kind = ("fence" if _FENCE.match(line) else
                                   "excluded" if self._fenced or prefix.startswith("|") else "prose")
                if self._line_kind != "prose":
                    self._tail = ""
                    self._line_text = ""
                    self._recent_lines.clear()
                    self._since_check = 0
                    self._sentences = Repetition()
            if self._line_kind == "prose" and self._append(line):
                return True
            if self._line_kind == "prose":
                self._line_text = (self._line_text + line)[-_LINE_LIMIT:]
                self._line_since_check += len(line)
                if self._line_since_check >= _FRAGMENT_STEP:
                    self._line_since_check %= _FRAGMENT_STEP
                    if self._repeated_line():
                        return True
        return False

    def _repeated_line(self, *, record: bool = False) -> bool:
        if len(self._line_text) < _LINE_MIN_LENGTH:
            if record:
                self._recent_lines.append(None)
            return False
        words = _WORDS.findall(self._line_text.casefold())
        units = words if len(words) >= _LINE_SHINGLE_SIZE + 4 else [
            char for char in self._line_text.casefold() if char.isalnum()
        ]
        if len(units) < _LINE_SHINGLE_SIZE + 4:
            if record:
                self._recent_lines.append(None)
            return False
        shingles = Counter(
            tuple(units[index:index + _LINE_SHINGLE_SIZE])
            for index in range(len(units) - _LINE_SHINGLE_SIZE + 1)
        )
        numbers = tuple(word for word in words if any(char.isdecimal() for char in word))
        repeated = [count for count in shingles.values() if count >= _LINE_INTERNAL_REPEATS]
        if len(set(numbers)) <= 1 and len(repeated) >= _LINE_SHINGLE_OVERLAP:
            return True
        if record:
            similar = 0
            for entry in self._recent_lines:
                if not entry:
                    continue
                previous, previous_numbers = entry
                if numbers != previous_numbers:
                    continue
                overlap = sum(min(count, previous.get(shingle, 0)) for shingle, count in shingles.items())
                if (overlap >= _LINE_SHINGLE_OVERLAP
                        and overlap >= 0.65 * max(sum(shingles.values()), sum(previous.values()))):
                    similar += 1
                    if similar >= 3:
                        return True
            self._recent_lines.append((shingles, numbers))
        return False

    def _append(self, text: str) -> bool:
        if self._sentences.feed(text):
            return True
        text = _SPACE.sub(" ", text.casefold())
        start = 0
        while start < len(text):
            end = min(len(text), start + _FRAGMENT_STEP - self._since_check)
            self._tail = (self._tail + text[start:end])[-_FRAGMENT_LIMIT:]
            self._since_check += end - start
            start = end
            if self._since_check == _FRAGMENT_STEP:
                self._since_check = 0
                if _fragment_cycle(self._tail):
                    return True
        return False


def _fragment_cycle(text: str) -> bool:
    if len(text) < _FRAGMENT_MIN:
        return False
    anchor = text[-16:]
    start = len(text) - len(anchor)
    search = start
    for _ in range(16):
        previous = text.rfind(anchor, max(0, start - 1024), search)
        if previous < 0:
            break
        search = previous + len(anchor) - 1
        period = start - previous
        repeats = max(4, (_FRAGMENT_MIN + period - 1) // period)
        unit = text[-period:]
        if text.endswith(unit * repeats) and any(char.isalnum() for char in unit):
            return True
    return False


def malformed_tool_output(event: dict) -> bool:
    """A trailing broken invocation is prose, never an executable tool call."""
    if event.get("type") != "assistant_message":
        return False
    if event.get("subagent") or event.get("parent_tool_use_id"):
        return False
    blocks = event.get("blocks") or []
    if any(block.get("kind") == "tool_use" for block in blocks):
        return False
    for block in blocks:
        if block.get("kind") != "text":
            continue
        text = str(block.get("text") or "").rstrip()
        if not re.search(r"</parameter>\s*</invoke>\s*$", text):
            continue
        fenced = False
        for line in text.splitlines():
            if _FENCE.match(line):
                fenced = not fenced
        if not fenced:
            return True
    return False


class OutputRepetition:
    """Track text and thinking across messages, accounting for streamed replays."""

    def __init__(self):
        self._messages = {kind: ContentRepetition() for kind in ("text", "thinking")}
        self._deltas = {}

    def event(self, event: dict) -> bool:
        if event.get("subagent") or event.get("parent_tool_use_id"):
            return False
        kind = event.get("type")
        if kind == "stream_delta" and event.get("kind") in self._messages:
            channel = event["kind"]
            if channel not in self._deltas:
                self._deltas[channel] = self._messages[channel].copy()
            return self._deltas[channel].feed(event.get("text") or "")
        if kind == "assistant_message":
            blocks = event.get("blocks") or []
            # Full messages replay their deltas. Commit each message once, keeping
            # the preceding completed messages for short-message repetition.
            self._deltas.clear()
            for block in blocks:
                channel = block.get("kind")
                text = block.get("text") or ""
                if channel in self._messages and self._messages[channel].feed(text + "\n"):
                    return True
            if any(block.get("kind") == "tool_use" for block in blocks):
                self.__init__()
        elif kind in ("tool_results", "result", "_delivery", "subagent_started", "subagent_finished"):
            self.__init__()
        return False


class ToolRepetition:
    """Propose a progress check after a cycle of identical completed calls."""

    def __init__(self):
        self._calls = {}
        self._recent = deque(maxlen=_TOOL_WINDOW)
        self._completed = 0
        self._cycle = None
        self._baseline = None
        self.can_replay = True

    def event(self, event: dict) -> bool:
        if event.get("subagent") or event.get("parent_tool_use_id"):
            self.pause()
            return False
        kind = event.get("type")
        if kind == "assistant_message":
            for block in event.get("blocks") or []:
                if block.get("kind") != "tool_use":
                    continue
                tool, call_id = block.get("tool"), block.get("tool_use_id")
                if not isinstance(tool, str) or tool not in _READ_TOOLS:
                    self.can_replay = False
                invalid_tool = not isinstance(tool, str) or not tool
                invalid_call = invalid_tool or not isinstance(call_id, str) or not call_id
                if (invalid_call or tool in _INTERACTION_TOOLS or len(self._calls) >= _TOOL_WINDOW):
                    self.pause()
                    continue
                try:
                    args = block.get("input")
                    if tool == "Bash" and isinstance(args, dict):
                        # The UI label can change while the shell invocation stays identical.
                        args = {key: value for key, value in args.items() if key != "description"}
                    args = json.dumps(args, sort_keys=True, ensure_ascii=True)
                except (TypeError, ValueError, RecursionError):
                    self.pause()
                    continue
                self._calls[call_id] = (tool, hashlib.sha256(args.encode()).digest())
        elif kind == "tool_results":
            for block in event.get("blocks") or []:
                call_id = block.get("tool_use_id")
                call = self._calls.pop(call_id, None) if isinstance(call_id, str) else None
                digest = block.get("result_fingerprint")
                if not call or not isinstance(digest, str) or not digest:
                    self._break_cycle()
                    continue
                self._completed += 1
                self._recent.append((*call, bool(block.get("is_error")), digest))
            return not self._calls and self._probe()
        elif kind == "result":
            self.__init__()
        elif kind in ("_delivery", "subagent_started", "subagent_finished"):
            self.pause()
        return False

    def pause(self):
        self._calls.clear()
        self._break_cycle()
        self.can_replay = False

    def _break_cycle(self):
        self._recent.clear()
        self._cycle = self._baseline = None

    def _probe(self) -> bool:
        history = list(self._recent)
        for period in range(1, _TOOL_PERIOD + 1):
            if len(history) < 3 * period:
                break
            cycle = tuple(history[-period:])
            if tuple(history[-3 * period:]) != cycle * 3:
                continue
            key = min(cycle[i:] + cycle[:i] for i in range(period))
            if key != self._cycle:
                self._cycle = key
                self._baseline = None
                return True
            return self._baseline is None or self._completed - self._baseline[0] >= 2 * period
        self._cycle = self._baseline = None
        return False

    def stalled(self, progress: tuple | None) -> bool:
        if progress is None:
            self._break_cycle()
            return False
        if self._baseline is not None and progress == self._baseline[1]:
            return True
        self._baseline = (self._completed, progress)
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
