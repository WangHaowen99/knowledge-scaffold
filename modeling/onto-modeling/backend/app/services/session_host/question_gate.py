"""提问门槛（ADR-0113）：建模命令运行中的决策卡，每题都要先在决定清单里登记。

助手先用 core 的 `blueprint.py ask` 登记（查落点、选项、用词、有没有问过），拿到登记号写在卡片小标题里再问。
这里在出卡、自主构建代答之前核对：

- 没有登记号、登记号不在清单里、问题文字或选项和登记的不一样 → 退回，说明怎么改；
- 登记过而且已经答了的题不出卡，直接把答案交回；
- 其余照常出卡（小标题位置显示登记时写的背景），附上登记的把握、出处给自主构建代答用。

答完（用户回答、自主构建代答）后把答案写回清单。清单在助手所在的工作区里（这一轮的副本），这时助手正等着回答，
不会同时写它；写入另有文件锁。

只对主线上照提问规程写的那几步（资料分析、提取对象、提取操作、提取规则与指标、校验）强制登记，而且工作区里
要有登记脚本（老 core 的命令照旧出卡）。其他命令和自由对话不强制登记；只关联题目、选项完全匹配的已登记决定，
未回答时把本次答案写回清单，已回答时沿用历史答案。插件开发对话不经这里。
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

_log = logging.getLogger(__name__)

# 出卡入参里每题附带的登记信息（只在平台内部流转，交回引擎的入参用原样那份）
META_KEY = "_decision"
LEDGER_SCRIPT = "decisions"
ASK_HINT = ("先把要问的写进草稿，运行 `python3 .claude/scripts/blueprint.py ask <草稿>`，把输出里的卡片原样放进确认卡再问；"
            "输出 decided 的照答案做，不再问")


# 照提问规程写的节点：命令里的业务问题都先登记
GATED_NODES = frozenset(("core.research", "core.object", "core.operation", "core.metric", "core.validate"))


def applies_to(record: dict | None) -> bool:
    """这次执行要不要过门槛：执行记录落在上面这几个节点上。"""
    return ((record or {}).get("node") or {}).get("id") in GATED_NODES


@dataclass
class Gate:
    deny: str = ""
    # 出卡、交给自主构建代答用的入参；None 表示没有要问的了（都答过）
    display: dict | None = None
    # 答过的题：问题文字 → 答案
    preset: dict = field(default_factory=dict)
    # 要出卡的题：问题文字 → 问题编号
    tickets: dict = field(default_factory=dict)


def ledger(root: Path | None) -> ModuleType | None:
    """项目锁定的 core 里的决定清单脚本；老 core 没有它、读不出时 None（不设门槛）。
    不走 contracts.module_for：那里缺文件会退回镜像版本，老项目就被新规矩卡住了。"""
    # 助手照着读的命令说明在工作区的 .claude 里：那里没有登记脚本，助手就不会登记
    if root is None or not (Path(root) / ".claude" / "scripts" / f"{LEDGER_SCRIPT}.py").is_file():
        return None
    from ..packs import contracts

    try:
        library = contracts.for_project(Path(root))
        if not library.path(LEDGER_SCRIPT).is_file():
            return None
        return library.load(LEDGER_SCRIPT)
    except Exception:  # noqa: BLE001 - 读不出清单脚本按没有门槛处理，不挡提问
        _log.warning("工作区 %s 的决定清单脚本读不出来，这次不设提问门槛", root, exc_info=True)
        return None


def _short(text: str) -> str:
    text = str(text or "").strip()
    return text if len(text) <= 24 else text[:24] + "…"


def check(root: Path, tool_input: dict, *, events: list[dict] | None = None) -> Gate | None:
    """核对一张决策卡；不设门槛（老 core、读不出）时 None。"""
    return _check(root, tool_input, required=True, events=events)


def registered(root: Path, tool_input: dict, *, events: list[dict] | None = None) -> Gate | None:
    """其他步骤关联完全匹配的已登记问题，答过的沿用答案；不要求普通问题先登记。"""
    return _check(root, tool_input, required=False, events=events)


def history_decision(root: Path, question: dict, events: list[dict]) -> dict | None:
    """同一决定编号、题目和选项完全匹配时，只返回最新状态供 Inbox 去重。"""
    module = ledger(root)
    if module is None:
        return None
    title = str(question.get("title") or "")
    labels = sorted(module.plain_label(option.get("label")) for option in question.get("options") or [])
    by_id = {}
    latest = None
    for event in events or []:
        payload = event.get("payload") or {}
        kind = event.get("type")
        if kind == "question_asked":
            options = [option for option in payload.get("options") or [] if not option.get("custom")]
            asked_labels = sorted(module.plain_label(option.get("label")) for option in options)
            ticket = event.get("decision_id") or module.ticket_of(payload.get("background_md"))
            same_decision = (not ticket or ticket == question.get("id")) and (
                payload.get("title") == title and asked_labels == labels)
            if same_decision and payload.get("question_id"):
                question_id = payload["question_id"]
                by_id[question_id] = {"state": "open", "question_id": question_id, "asked": payload}
                latest = by_id[question_id]
        elif kind in ("question_answered", "question_withdrawn"):
            previous = by_id.get(payload.get("question_id"))
            if previous is not None:
                previous["state"] = "answered" if kind == "question_answered" else "withdrawn"
                if kind == "question_answered":
                    previous["answer"] = payload.get("answer") or {}
    if latest is None:
        return None
    return dict(latest)


def _check(root: Path, tool_input: dict, *, required: bool, events: list[dict] | None = None) -> Gate | None:
    module = ledger(root)
    if module is None:
        return None
    try:
        doc = module.blueprint.load(Path(root)) or {}
    except Exception:  # noqa: BLE001 - 清单文件坏了：和没登记一样退回，助手重新登记时脚本会报
        doc = {}
    by_id = {item.get("id"): item for item in doc.get("questions") or [] if isinstance(item, dict)}
    gate, kept, problems = Gate(), [], []
    for raw in tool_input.get("questions") or []:
        raw = raw if isinstance(raw, dict) else {"question": str(raw)}
        text = str(raw.get("question") or "")
        question_id = module.ticket_of(raw.get("header"))
        explicit_ticket = question_id is not None
        question = by_id.get(question_id) if question_id else None
        labels = sorted(module.plain_label(option.get("label") if isinstance(option, dict) else option)
                        for option in raw.get("options") or [])
        if not required and question_id is None:
            # Ordinary steps need not register questions, but an exact, unique match can link an existing decision.
            matches = []
            for candidate in by_id.values():
                if text != candidate.get('title'):
                    continue
                candidate_labels = sorted(option['label'] for option in candidate.get('options') or [])
                if labels == candidate_labels:
                    matches.append(candidate)
            if len(matches) == 1:
                question = matches[0]
                question_id = str(question.get("id") or "")
        optional_gate = not required
        changed_title = optional_gate and (question is None or text != question.get("title"))
        if changed_title or (optional_gate and labels != sorted(option["label"] for option in question.get("options") or [])):
            kept.append(copy.deepcopy(raw))
            continue
        if question_id is None:
            problems.append(f"「{_short(text)}」没有登记号")
            continue
        if question is None:
            problems.append(f"{module.ticket(question_id)}不在决定清单里")
            continue
        if text != question.get("title"):
            problems.append(f"{module.ticket(question_id)}的问题文字要和登记时一样")
            continue
        if labels != sorted(option["label"] for option in question.get("options") or []):
            problems.append(f"{module.ticket(question_id)}的选项要和登记时一样")
            continue
        if question.get("answer"):
            gate.preset[text] = module.answer_text(question)
            continue
        historical = history_decision(root, question, events or []) if events else None
        if historical and historical.get("state") == "answered":
            answer = _historical_answer(module, historical)
            if answer:
                try:
                    recorded = module.record_answer(Path(root), question_id, label=answer)
                    if not recorded:
                        refreshed = module.blueprint.load(Path(root)) or {}
                        saved = next((item for item in refreshed.get("questions") or []
                                      if item.get("id") == question_id), None)
                        if saved and saved.get("answer"):
                            answer = module.answer_text(saved)
                except Exception:  # noqa: BLE001 - 已回答的历史仍可沿用，写回失败不要求用户重新回答
                    _log.warning("决定 %s 的历史回答没写进清单", question_id, exc_info=True)
                gate.preset[text] = answer
                continue
        recommended = next((option["label"] for option in question.get("options") or []
                            if option["id"] == question.get("recommended")), "")
        shown = copy.deepcopy(raw)
        if required or explicit_ticket:
            shown["header"] = question.get("background") or ""
        shown[META_KEY] = {"question_id": question_id, "confidence": question.get("confidence"),
                           "recommended": recommended, "sources": list(question.get("sources") or []),
                           "target": module.target_label(question.get("target"))}
        kept.append(shown)
        gate.tickets[text] = question_id
    if problems:
        gate.deny = f"这张卡没过提问门槛：{'；'.join(problems)}。{ASK_HINT}"
        return gate
    if not required and not (gate.tickets or gate.preset):
        return None
    gate.display = {**tool_input, "questions": kept} if kept else None
    return gate


def _historical_answer(module: ModuleType, history: dict) -> str:
    """从已回答的会话卡提取答案标签，写回当前决定清单。"""
    answer = history.get("answer") or {}
    asked = history.get("asked") or {}
    options = {str(option.get("id")): str(option.get("label") or "")
               for option in asked.get("options") or [] if not option.get("custom")}
    selected = answer.get("option_id")
    selected = [selected] if selected else answer.get("option_ids") or []
    labels = [options[item] for item in selected if item in options]
    custom = str(answer.get("custom_text") or "").strip()
    if custom:
        labels.append(custom)
    return "、".join(module.plain_label(label) for label in labels if label)


def record(root: Path | None, tickets: dict, answers: dict, *, by: str, skip: tuple = ()) -> list[str]:
    """把回答写回清单：answers 是交回引擎的「问题文字 → 答案」。返回写进去的问题编号。"""
    module = ledger(root) if tickets else None
    if module is None or not isinstance(answers, dict):
        return []
    written = []
    for text, question_id in tickets.items():
        value = answers.get(text)
        if isinstance(value, list):
            value = "、".join(str(item) for item in value)
        if not value or value in skip:
            continue
        try:
            if module.record_answer(Path(root), question_id, label=str(value), by=by):
                written.append(question_id)
        except Exception:  # noqa: BLE001 - 写不进清单不影响把回答交给助手；之后助手重新登记会再问
            _log.warning("决定 %s 的回答没写进清单", question_id, exc_info=True)
    return written
