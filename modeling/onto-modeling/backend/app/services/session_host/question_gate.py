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


def record_chat_reply(root: Path, text: str) -> bool:
    """只在助手的建模副本中写入明确答复，随本轮走正常合入流程。"""
    from ...kernel.changesets import worktree

    if not text.strip().startswith(('决定', '统一', '我选', '选')) or not worktree.is_copy(root):
        return False
    module = ledger(root)
    if not module or not hasattr(module, 'record_chat_reply'):
        return False
    # 存量项目可能锁定旧版脚本。旧版按编号直接写入自由文本，不能让它自动处理带编号的消息。
    if text.lstrip().startswith('决定') and not getattr(module, 'CHAT_CHOICE_ONLY', False):
        return False
    try:
        return module.record_chat_reply(root, text)
    except (OSError, ValueError, module.blueprint.BlueprintError):
        _log.warning("本轮文字答复未自动写入蓝图，保留助手处理", exc_info=True)
        return False


def check(root: Path, tool_input: dict, *, events: list[dict] | None = None, session=None) -> Gate | None:
    """核对一张决策卡；不设门槛（老 core、读不出）时 None。"""
    return _check(root, tool_input, required=True, events=events, session=session)


def registered(root: Path, tool_input: dict, *, events: list[dict] | None = None, session=None) -> Gate | None:
    """其他步骤关联完全匹配的已登记问题，答过的沿用答案；不要求普通问题先登记。"""
    return _check(root, tool_input, required=False, events=events, session=session)


def history_decision(root: Path, question: dict, events: list[dict], *, require_ticket=False) -> dict | None:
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
            if event.get("auto") or str(payload.get("question_id")).startswith("node-"):
                continue
            options = [option for option in payload.get("options") or [] if not option.get("custom")]
            asked_labels = sorted(module.plain_label(option.get("label")) for option in options)
            ticket = event.get("decision_id") or module.ticket_of(payload.get("background_md"))
            same_decision = (ticket == question.get("id") or (not ticket and not require_ticket)) and (
                payload.get("title") == title and asked_labels == labels)
            if same_decision and payload.get("question_id"):
                question_id = payload["question_id"]
                by_id[question_id] = {"state": "open", "question_id": question_id, "asked": payload,
                                      "ts": _time(event)}
                latest = by_id[question_id]
        elif kind in ("question_answered", "question_withdrawn"):
            previous = by_id.get(payload.get("question_id"))
            if previous is not None:
                previous["state"] = "answered" if kind == "question_answered" else "withdrawn"
                if kind == "question_answered":
                    previous["answer"] = payload.get("answer") or {}
                    previous["by"] = payload.get("by")
                    previous["answered_at"] = payload.get("answered_at")
                    previous["answer_ts"] = _time(event)
    if latest is None:
        return None
    return dict(latest)


def _time(event: dict) -> float:
    try:
        return float(event.get("ts") or 0)
    except (TypeError, ValueError):
        return 0


def _ambiguous_ticket(questions, question):
    """同文字和选项有多个落点时，只有带原登记号的历史才能复用。"""
    def signature(item):
        return item.get('title'), sorted(option.get('label') or '' for option in item.get('options') or [])
    if question.get('recheck'):
        return True
    key = signature(question)
    return any(other is not question and signature(other) == key for other in questions)


def project_history(project_id: str, session=None):
    from .. import agent_sessions, conversation_store

    def questions(events):
        kinds = ("question_asked", "question_answered", "question_withdrawn")
        return [event for event in events if event.get("type") in kinds]

    session = session or agent_sessions.manager.get(project_id)
    histories = [questions(list(session.events))] if session and getattr(session, "kind", None) != "plugin" else []
    try:
        for conversation in conversation_store.list_conversations(project_id):
            if conversation.get("kind") == "plugin" or (session and session.conversation_id == conversation["id"]):
                continue
            histories.append(questions(agent_sessions.load_history(project_id, conversation["id"])))
    except Exception:  # noqa: BLE001 - 保留当前会话里能核对的答复
        _log.warning("无法读取全部会话的回答", exc_info=True)
    return [events for events in histories if events]


def recover_answers(root: Path, doc: dict, histories: list, *, project_id: str = "") -> dict:
    """按原编号、题目及选项恢复人工回答，保留清单中已有的人工决定。"""
    from ..autobuild import decide
    from .views import iso

    questions = doc.get("questions") or []
    if not any((q.get("answer") or {}).get("by") != "user" and q.get("kind") != "goal" for q in questions):
        return doc
    module = ledger(root)
    if not module:
        return doc
    reviews = decide.reviewed_answers(project_id) if project_id else {}
    result = copy.deepcopy(doc)
    for original, item in zip(questions, result.get('questions') or []):
        if item.get("kind") == "goal" or (item.get("answer") and item["answer"].get("by") != "auto"):
            continue
        reviewed = reviews.get(decide.decision_key(item["id"], item))
        text, at = "", None
        if not item.get("answer") and histories:
            require_ticket = _ambiguous_ticket(questions, original)
            states = [history_decision(root, item, events, require_ticket=require_ticket) for events in histories]
            latest = max(filter(None, states), key=lambda state: state["ts"], default=None)
            if latest and latest["state"] == "answered" and latest.get("by") in (None, "user"):
                text, at = _historical_answer(module, latest), latest.get("answered_at")
                if reviewed and latest.get("answer_ts", 0) > reviewed[0]:
                    reviewed = None
        if reviewed:
            text, at = module.plain_label(reviewed[1]), iso(reviewed[0])
        if not text:
            continue
        options = [o['id'] for o in item.get('options') or [] if module.plain_label(o['label']) == text]
        answer = {'option_id': options[0]} if len(options) == 1 else {'custom_text': text}
        item["answer"] = {**answer, "by": "user", "at": at}
        item.pop("assumption", None)
        if module.answer_text(original) != text:
            item["applied"] = False
    if hasattr(module.blueprint, 'sync_terms'):
        module.blueprint.sync_terms(result)
    return result


def _check(root: Path, tool_input: dict, *, required: bool, events: list[dict] | None, session) -> Gate | None:
    module = ledger(root)
    if module is None:
        return None
    try:
        doc = module.blueprint.load(Path(root)) or {}
    except Exception:  # noqa: BLE001 - 清单文件坏了：和没登记一样退回，助手重新登记时脚本会报
        doc = {}
    from ...kernel.changesets import worktree

    original = {item.get("id"): item for item in doc.get("questions") or [] if isinstance(item, dict)}
    project_id = session.project_id if session else worktree.project_id_of(root)
    histories = [events] if events else []
    if session and any(not q.get("answer") for q in original.values()):
        histories = project_history(project_id, session)
    resolved = recover_answers(root, doc, histories, project_id=project_id)
    by_id = {item.get("id"): item for item in resolved.get("questions") or [] if isinstance(item, dict)}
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
        if question.get("kind") == "goal" and not question.get("answer"):
            problems.append("建模目标需由用户在蓝图中确认")
            continue
        if text != question.get("title"):
            problems.append(f"{module.ticket(question_id)}的问题文字要和登记时一样")
            continue
        if labels != sorted(option["label"] for option in question.get("options") or []):
            problems.append(f"{module.ticket(question_id)}的选项要和登记时一样")
            continue
        if question.get("answer"):
            answer = module.answer_text(question)
            if question["answer"] != original[question_id].get("answer"):
                try:
                    recorded = module.record_answer(Path(root), question_id, label=answer)
                    if not recorded:
                        refreshed = module.blueprint.load(Path(root)) or {}
                        saved = next((item for item in refreshed.get("questions") or []
                                      if item.get("id") == question_id), None)
                        if saved and (saved.get("answer") or {}).get("by") == "user":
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
