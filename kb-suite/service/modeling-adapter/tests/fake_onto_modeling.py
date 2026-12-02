"""A fake onto-modeling (PR 555 ``/api/v1``) for the adapter's tests.

It follows the engine's code where the adapter depends on it (onto-modeling, branch
``feat/develop-onto-modeling-plugin-architecture``, ``modeling/onto-modeling/backend/app``):

- SSE envelopes ``{id, type, ts, project_id, conversation_id?, data}`` with no ``event:`` line; the conversation
  stream replays ``id > after`` (persistent events only, ``message.delta`` has no id); the project stream is live;
- ``Question`` from ``session_host/timeline.build_questions``: option ids ``<n>.<m>``, the last option is
  ``<n>.custom`` 「其他，我来说」, ``recommended`` when the label says 推荐; answers through S-11;
- flow nodes and states (FL-01), the suggestion item ids ``<node>#<n>`` / ``refresh:<node>`` and actions
  ``{type: send, text, command?}`` (FL-02, ``flow_state._node_items``); a verify action has no command;
- each round merged at its end (F3): a node is ``confirmed`` once its round finishes;
- the decision list (ADR-0113) is the blueprint's ``questions[]``: a card asks a registered decision with its
  registered title and its answer is written back; a decision can also stay registered without a card;
- validate is done only when no check report has an unhandled ``[ ]`` item; FL-01 ``stage`` is 校验待审阅 meanwhile;
- imported published packages: nodes with products are confirmed and flagged ``needs_review``; research makes
  objects and operations stale; new materials on a project with objects and operations show ``core.update`` and
  leave every other node as it was; with a report, research's primary command only re-checks it, its 「追加资料分析」
  variant (offered once there is a report) reads the materials; extraction adds only what is missing;
- auto build: units after research (metric only with ``include_optional``), suspensions (AB-14/15), states;
- publish check gates (``publish/gates.py``), releases with a Hub receipt, PB-07 download headers.

The "assistant" is scripted: what a node writes and which question it asks come from the ``Fake`` settings.
All synthetic: generic equipment-maintenance names only.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import itertools
import json
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse

MAINLINE = ("core.research", "core.object", "core.operation", "core.metric", "core.validate", "core.publish")
REQUIRED = ("core.research", "core.object", "core.operation", "core.validate")
TITLES = {"core.research": "资料分析", "core.object": "提取对象", "core.operation": "提取操作",
          "core.update": "增量更新", "core.metric": "提取规则与指标", "core.validate": "校验", "core.publish": "发布"}
COMMANDS = {"core.research": "/ontology-research 仅基于本地文档", "core.object": "/ontology-extract-object",
            "core.operation": "/ontology-extract-operation", "core.update": "/ontology-update",
            "core.metric": "/ontology-extract-rule-metric", "core.validate": "/ontology-validate"}
VERIFY_TEXT = "运行 python3 .claude/scripts/research_checker.py 核验资料分析报告"
COMMAND_NODES = {command.split()[0]: node for node, command in COMMANDS.items()}
# research's 「追加资料分析」 variant (flow.yaml ``when: [research_report]``)
RESEARCH_APPEND = "/ontology-research 追加"


def _appends(text: str) -> bool:
    words = (text or "").split()
    return words[:1] == ["/ontology-research"] and "追加" in words[1:]


class EngineError(Exception):
    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.status, self.code, self.message = status, code, message or code


def iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts or time.time()))


@dataclass
class Conversation:
    id: str
    title: str
    kind: str = "chat"
    run_id: str | None = None
    history: list[dict] = field(default_factory=list)
    subscribers: list[asyncio.Queue] = field(default_factory=list)
    state: str = "idle"
    questions: dict[str, dict] = field(default_factory=dict)
    waiters: dict[str, asyncio.Future] = field(default_factory=dict)
    seq: int = 0


@dataclass
class Project:
    id: str
    name: str
    goal: str
    owner: str
    build_mode: str = "L2"
    resources: dict[str, dict] = field(default_factory=dict)
    entries: dict[str, dict] = field(default_factory=dict)
    nodes: dict[str, dict] = field(default_factory=dict)
    read: set[str] = field(default_factory=set)
    conversations: dict[str, Conversation] = field(default_factory=dict)
    subscribers: list[asyncio.Queue] = field(default_factory=list)
    tasks: dict[str, dict] = field(default_factory=dict)
    execs: dict[str, dict] = field(default_factory=dict)
    blueprint: dict | None = None
    runs: dict[str, dict] = field(default_factory=dict)
    releases: list[dict] = field(default_factory=list)
    head: int = 1
    asked: set[str] = field(default_factory=set)
    research_rounds: int = 0
    # the messages of the research rounds that read the materials
    research_texts: list[str] = field(default_factory=list)
    imported: bool = False
    reports_pending: bool = False


@dataclass
class Fake:
    auth_enabled: bool = False
    accounts: dict[str, str] = field(default_factory=dict)
    # node -> {"title", "options": [labels], "background", "sources"?}: asked once, during that node's round;
    # with ``sources`` it is registered in the decision list first
    node_questions: dict[str, dict] = field(default_factory=dict)
    # a card nobody answers within this many seconds is withdrawn (「等待回答超时」) and the round goes on without
    # the answer; a registered decision stays unanswered in the decision list (the engine's permission timeout)
    question_timeout_s: float | None = None
    # how long the round goes on after the card was dropped; meanwhile BP-02 is refused (423 write_scope_locked),
    # as the decision list is in the round's copy the assistant is writing
    after_drop_s: float = 0.0
    goal_question: bool = False
    # decisions research registers in the blueprint without asking them on a card
    decisions: list[dict] = field(default_factory=list)
    # node -> a decision that node's round registers without a card, its reply saying it waits for the answer
    late_decisions: dict[str, dict] = field(default_factory=dict)
    # validate leaves an unhandled report item: "clears" when asked to handle report items, "stays" never
    pending_report: str = ""
    research_needs_verify: bool = False
    # node -> suspension asked during that auto-build unit
    suspension_at: str | None = None
    structure_fail: bool = False
    objects: tuple[str, ...] = ("设备", "工单", "巡检记录")
    operations: tuple[str, ...] = ("派发工单", "完成巡检", "关闭工单")
    rules: tuple[str, ...] = ("工单超时上报",)
    metrics: tuple[str, ...] = ("工单完成率",)
    round_delay: float = 0.02
    projects: dict[str, Project] = field(default_factory=dict)
    uploads: dict[str, dict] = field(default_factory=dict)
    requests: list[tuple[str, str, str]] = field(default_factory=list)
    _counter: Any = field(default_factory=lambda: itertools.count(1))
    _event: Any = field(default_factory=lambda: itertools.count(1))
    loop: asyncio.AbstractEventLoop | None = None

    def next(self) -> int:
        return next(self._counter)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _error(exc: EngineError) -> JSONResponse:
    return JSONResponse({"code": exc.code, "message": exc.message, "details": None, "trace_id": None},
                        status_code=exc.status)


def _user(fake: Fake, request: Request) -> str:
    if not fake.auth_enabled:
        return "local"
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    parts = token.split(":")
    if len(parts) != 3 or parts[0] != "at":
        raise EngineError(401, "unauthenticated", "未登录")
    return parts[1]


def _project(fake: Fake, request: Request, pid: str) -> Project:
    user = _user(fake, request)
    fake.requests.append((request.method, request.url.path, user))
    project = fake.projects.get(pid)
    if project is None:
        raise EngineError(404, "project_not_found", "项目不存在")
    if fake.auth_enabled and project.owner != user:
        raise EngineError(403, "forbidden", "不是项目所有者")
    return project


def _entry(project: Project, kind: str, name: str, anchored: bool = True) -> None:
    project.head += 1
    project.entries[f"{kind}:{name}"] = {"kind": kind, "key": name, "name": name,
                                         "updated_at": f"{iso()}#{project.head}", "anchored": anchored}


def _publish(subscribers: list[asyncio.Queue], envelope: dict) -> None:
    for queue in list(subscribers):
        queue.put_nowait(envelope)


def _project_event(fake: Fake, project: Project, kind: str, data: dict) -> None:
    envelope = {"id": f"1.{next(fake._event)}", "type": kind, "ts": iso(), "project_id": project.id, "data": data}
    _publish(project.subscribers, envelope)


def _conv_event(project: Project, conv: Conversation, kind: str, data: dict, transient: bool = False) -> None:
    envelope = {"type": kind, "ts": iso(), "project_id": project.id, "conversation_id": conv.id, "data": data}
    if not transient:
        conv.seq += 1
        envelope = {"id": str(conv.seq), **envelope}
        conv.history.append(envelope)
    _publish(conv.subscribers, envelope)


def _set_session(project: Project, conv: Conversation, state: str) -> None:
    conv.state = state
    data = {"state": state, "since": iso(), "turn_started_at": None, "reason": None}
    _conv_event(project, conv, "session.state", data)


def _node(project: Project, node: str) -> dict:
    return project.nodes.setdefault(node, {"state": "not_ready", "needs_review": False})


def _confirmed(project: Project, node: str) -> bool:
    item = _node(project, node)
    return item["state"] == "confirmed"


def _hit(project: Project, node: str) -> bool:
    """The node's done check holds on the mainline: confirmed, or stale (done before its inputs changed)."""
    return _node(project, node)["state"] in ("confirmed", "stale")


def _recompute(project: Project) -> None:
    """A node is ready once every required node before it is done, confirmed or stale (enough for the adapter's
    tests)."""
    previous_done = True
    for node in MAINLINE[:-1]:
        item = _node(project, node)
        if item["state"] in ("not_ready", "ready"):
            item["state"] = "ready" if previous_done else "not_ready"
        if node != "core.metric":
            previous_done = previous_done and item["state"] in ("confirmed", "stale")
    publish = _node(project, "core.publish")
    if publish["state"] != "confirmed":
        publish["state"] = "ready" if all(_confirmed(project, node) for node in REQUIRED) else "not_ready"


def _flow_view(project: Project) -> dict:
    _recompute(project)
    nodes = []
    for node in (*MAINLINE[:3], "core.update", *MAINLINE[3:]):
        if node not in project.nodes:
            continue
        item = project.nodes[node]
        actions = []
        if node in COMMANDS:
            if item["state"] == "stale":
                actions.append({"kind": "refresh", "label": TITLES[node], "target": f"{COMMANDS[node]} ",
                                "reason": "对象有变化"})
            actions.append({"kind": "start", "label": TITLES[node], "target": f"{COMMANDS[node]} "})
        if node == "core.research" and project.research_rounds:
            actions.append({"kind": "start", "label": "追加资料分析", "target": RESEARCH_APPEND})
            actions.append({"kind": "start", "label": "核验资料分析报告", "target": VERIFY_TEXT, "verify": True})
        nodes.append({"id": node, "title": TITLES[node], "state": item["state"],
                      "flags": {"needs_review": item["needs_review"], "disabled": False, "backfill": False},
                      "optional": node == "core.metric", "actions": actions})
    done = sum(1 for node in REQUIRED if _confirmed(project, node))
    return {"flow_hash": "fake", "nodes": nodes, "edges": [], "sections": [], "progress": {"done": done, "total": 5},
            "stage": "校验待审阅" if project.reports_pending else ""}


def _item(sid: str, label: str, action: dict, priority: int) -> dict:
    return {"id": sid, "label": label, "primary": True, "disabled": False, "reason": "", "priority": priority,
            "action": action}


def _send(command: str) -> dict:
    return {"type": "send", "text": command, "command": command.split()[0]}


def _suggestions(project: Project, cid: str) -> dict:
    conv = project.conversations.get(cid)
    if conv is not None and conv.state in ("running", "connecting", "queued"):
        return {"mode": "running", "primary": None, "secondary": [], "note": None}
    if conv is not None and any(q["state"] == "open" for q in conv.questions.values()):
        return {"mode": "waiting_decision", "primary": _item("answer", "去回答", {"type": "focus_question"}, 1),
                "secondary": [], "note": None}
    _recompute(project)
    if "core.update" in project.nodes and project.nodes["core.update"]["state"] == "ready":
        return {"mode": "normal", "primary": _item("core.update#0", "增量更新", _send(COMMANDS["core.update"]), 2),
                "secondary": [], "note": None}
    for node in REQUIRED:
        if project.nodes[node]["state"] == "stale":
            return {"mode": "normal", "primary": _item(f"refresh:{node}", TITLES[node], _send(COMMANDS[node]), 2),
                    "secondary": [], "note": None}
    for node in REQUIRED:
        state = project.nodes[node]["state"]
        if state == "confirmed":
            continue
        if state in ("running", "pending_confirm"):
            return {"mode": "normal", "primary": None, "secondary": [], "note": None}
        if node == "core.research" and project.research_rounds and project.nodes[node]["state"] != "confirmed":
            return {"mode": "normal", "primary": _item("core.research#0", "核验资料分析报告",
                                                       {"type": "send", "text": VERIFY_TEXT}, 3),
                    "secondary": [], "note": None}
        return {"mode": "normal", "primary": _item(f"{node}#0", TITLES[node], _send(COMMANDS[node]), 3),
                "secondary": [], "note": None}
    return {"mode": "normal", "primary": _item("core.publish#0", "发布", {"type": "navigate", "page": "publish"}, 3),
            "secondary": [], "note": None}


def _question(request_id: str, conv: Conversation, spec: dict) -> dict:
    options = [{"id": f"0.{n}", "key": chr(65 + n), "label": label, "consequence": None,
                "recommended": "推荐" in label, "preview": None, "custom": False}
               for n, label in enumerate(spec.get("options") or [])]
    options.append({"id": "0.custom", "key": chr(65 + len(options)), "label": "其他，我来说", "consequence": None,
                    "recommended": False, "preview": None, "custom": True})
    return {"question_id": request_id, "kind": "decision", "conversation_id": conv.id, "exec_id": None,
            "step_label": "", "eyebrow": "需要你决定", "title": spec["title"],
            "background_md": spec.get("background", ""), "anchors": [], "options": options, "multi": False,
            "allow_custom": True, "custom_placeholder": "说说你的想法", "state": "open", "answer": None,
            "inbox_item_id": f"decision:{request_id}", "affected": []}


# ---------------------------------------------------------------------------
# the scripted assistant
# ---------------------------------------------------------------------------


def _blueprint(project: Project) -> dict:
    if project.blueprint is None:
        project.blueprint = {"revision": "r1", "questions": []}
    return project.blueprint


def _rechecks_report(project: Project, text: str) -> bool:
    """ontology-research Step 1: with a report and no 「追加」 it re-checks the report, reads nothing new."""
    return bool(project.research_rounds) and not _appends(text) and _confirmed(project, "core.research")


def _apply(fake: Fake, project: Project, node: str, text: str = "") -> int:
    """What the node's round does; returns the files it wrote. Only a round that wrote something merges, and only a
    merge confirms the node (``wiring._confirm_nodes``): a round that wrote nothing leaves the node as it was."""
    if node == "core.research" and _rechecks_report(project, text):
        return 0
    if node == "core.research":
        project.read = set(project.resources)
        project.research_texts.append(text)
        project.research_rounds += 1
        if fake.research_needs_verify and project.research_rounds == 1:
            _node(project, node)["state"] = "ready"  # produced, report not yet verified
            return 1
        _node(project, node)["state"] = "confirmed"
        if fake.goal_question and not any(q.get("kind") == "goal" for q in _blueprint(project)["questions"]):
            _blueprint(project)["questions"].append({
                "id": "q1", "kind": "goal", "title": "资料只讲了巡检，目标里的工单还要建吗？",
                "background": "见 file:resource/others/巡检规程.pdf#p:3",
                "options": [{"id": "keep", "label": "保持原目标（推荐）"}, {"id": "narrow", "label": "只建巡检"}],
                "answer": None})
        for decision in fake.decisions:
            if not any(q["id"] == decision["id"] for q in _blueprint(project)["questions"]):
                _blueprint(project)["questions"].append({**decision, "answer": None})
        for later in ("core.object", "core.operation"):
            if _confirmed(project, later):
                _node(project, later)["state"] = "stale"  # the review flag of an import stays
        return 1
    written = 0
    if node == "core.object":
        for name in fake.objects:
            if f"object:{name}" not in project.entries:
                _entry(project, "object", name)
                written += 1
    elif node == "core.operation":
        for name in fake.operations:
            _entry(project, "operation", name)
        for name in fake.rules:
            _entry(project, "rule", name, anchored=False)
        written = len(fake.operations) + len(fake.rules)
    elif node == "core.metric":
        # supplements what is missing: metrics already there are left as they are
        for name in fake.metrics:
            if f"metric:{name}" not in project.entries:
                _entry(project, "metric", name)
                written += 1
    elif node == "core.update":
        pass
    if node == "core.validate":
        written = 1  # a check report
        # A5.4: answered decisions not yet in the documents are applied and marked
        for question in _blueprint(project)["questions"]:
            if question.get("answer") and not question.get("applied"):
                question["applied"] = True
    if node == "core.validate" and fake.pending_report:
        if project.reports_pending and "[ ]" in text and fake.pending_report == "clears":
            project.reports_pending = False
        else:
            project.reports_pending = True  # the round wrote a report with an item left for later
            _node(project, node)["state"] = "ready"
            return written
    if written:
        _node(project, node).update(state="confirmed", needs_review=False)
    return written


async def _ask(fake: Fake, project: Project, conv: Conversation, spec: dict) -> None:
    registered = None
    if spec.get("sources"):
        registered = {"id": f"q{len(_blueprint(project)['questions']) + 1}", "title": spec["title"],
                      "background": spec.get("background", ""), "sources": list(spec["sources"]),
                      "options": [{"id": chr(65 + n), "label": label} for n, label in enumerate(spec["options"])],
                      "answer": None}
        _blueprint(project)["questions"].append(registered)
    request_id = f"perm-{uuid.uuid4().hex[:8]}"
    question = _question(request_id, conv, spec)
    conv.questions[request_id] = question
    future = asyncio.get_running_loop().create_future()
    conv.waiters[request_id] = future
    _conv_event(project, conv, "question.asked", question)
    _set_session(project, conv, "waiting_user")
    try:
        answer = await asyncio.wait_for(asyncio.shield(future), fake.question_timeout_s)
    except asyncio.TimeoutError:
        question["state"] = "withdrawn"
        _conv_event(project, conv, "question.withdrawn", {"question_id": request_id, "reason": "等待回答超时"})
        _set_session(project, conv, "running")
        await asyncio.sleep(fake.after_drop_s)
        return
    question.update(state="answered", answer=answer)
    if registered is not None:
        registered["answer"] = {**answer, "by": "user"}
    _conv_event(project, conv, "question.answered", {"question_id": request_id, "answer": answer, "by": "user",
                                                     "summary": "已回答", "answered_at": iso()})
    _set_session(project, conv, "running")


async def _round(fake: Fake, project: Project, conv: Conversation, text: str, node: str | None,
                 task_id: str | None) -> None:
    _conv_event(project, conv, "message.user", {"message_id": f"u-{uuid.uuid4().hex[:6]}", "text": text,
                                                "delivery": "immediate"})
    _set_session(project, conv, "running")
    if task_id:
        project.tasks[task_id]["state"] = "running"
        _project_event(fake, project, "command.progress", dict(project.tasks[task_id]))
    before = dict(_node(project, node)) if node else {}
    if node:
        _node(project, node)["state"] = "running"
        _project_event(fake, project, "flow.updated", {"nodes": [{"id": node, "state": "running"}]})
    await asyncio.sleep(fake.round_delay)
    spec = fake.node_questions.get(node or "")
    if spec and node not in project.asked:
        project.asked.add(node)
        await _ask(fake, project, conv, spec)
    written = 0
    if node:
        written = _apply(fake, project, node, text)
        if not written and _node(project, node)["state"] == "running":
            project.nodes[node] = before  # nothing merged: the node is as it was
        reply = f"已完成{TITLES[node]}，写入 [[{fake.objects[0]}]] 等条目。" if written and fake.objects else \
            f"{TITLES[node]}做完了，没有要新增的。"
        if project.reports_pending and node == "core.validate":
            reply = "校验做完了。还要你定：**巡检点**要不要并到 [[设备]]？报告里留着这一条。"
        late = fake.late_decisions.get(node)
        if late and not any(q["id"] == late["id"] for q in _blueprint(project)["questions"]):
            _blueprint(project)["questions"].append({**late, "answer": None, "applied": False})
            reply = f"还有 1 个要你定：{late['title']}等你回答后我照着改。"
    elif text.startswith("运行 python3"):
        _apply(fake, project, "core.research")
        reply = "资料分析报告核验通过。"
    else:
        reply = f"关于「{text[:20]}」：按资料里的说法处理。"
    message_id = f"a-{uuid.uuid4().hex[:6]}"
    _conv_event(project, conv, "message.delta", {"message_id": message_id, "kind": "text", "text": reply[:4]},
                transient=True)
    _conv_event(project, conv, "message.assistant", {"message_id": message_id, "text_md": reply, "anchors": [],
                                                     "entry_links": [], "continued": False})
    _conv_event(project, conv, "turn.completed", {"turn_id": "t", "duration_ms": 10, "is_error": False,
                                                  "usage": {}, "cost": {"amount": 0, "currency": "USD"}})
    _set_session(project, conv, "idle")
    if task_id:
        record = project.execs.get(project.tasks[task_id].get("exec_id") or "")
        if record is not None:
            record.update(state="done", saved={"files": written, "version_label": f"v0.{project.head}"})
        project.tasks[task_id]["state"] = "done"
        _project_event(fake, project, "command.progress", dict(project.tasks[task_id]))
    _project_event(fake, project, "flow.updated", {"nodes": []})


def _dispatch(fake: Fake, project: Project, cid: str, text: str, node: str | None, command: bool) -> dict:
    conv = project.conversations.get(cid)
    if conv is None:
        raise EngineError(404, "conversation_not_found")
    if conv.state != "idle":
        raise EngineError(409, "session_busy", "对话正在运行")
    task_id = None
    if command:
        task_id = f"task-{fake.next()}"
        exec_id = f"ex-{fake.next()}"
        project.execs[exec_id] = {"id": exec_id, "conversation_id": cid, "node": {"id": node or "", "title": ""},
                                  "state": "running", "saved": {"files": 0, "version_label": None},
                                  "at": next(fake._counter)}
        project.tasks[task_id] = {"task_id": task_id, "state": "queued", "conversation_id": cid,
                                  "origin": {"page": "kb-suite", "label": ""}, "exec_id": exec_id}
    conv.state = "connecting"
    asyncio.get_running_loop().create_task(_round(fake, project, conv, text, node, task_id))
    task = project.tasks.get(task_id) if task_id else None
    return {"task": dict(task) if task else None, "conversation_id": cid, "message_id": "m", "delivery": "immediate",
            "next": None}


async def _autobuild(fake: Fake, project: Project, run: dict) -> None:
    conv = project.conversations[run["conversation_id"]]
    _set_session(project, conv, "running")
    for node in run["units"]:
        if run["state"] in ("stopping", "stopped"):
            break
        run["current"] = {"slice_id": node, "slice_name": TITLES[node], "step_label": TITLES[node]}
        _node(project, node)["state"] = "running"
        _project_event(fake, project, "autobuild.run.updated", {"run_id": run["run_id"], "state": run["state"]})
        await asyncio.sleep(fake.round_delay)
        # the policy answered a question on its own (no card): only question.answered
        _conv_event(project, conv, "question.answered", {"question_id": f"auto-{node}", "answer": {"option_id": "0.0"},
                                                         "by": "autobuild_policy", "summary": "已自动决定",
                                                         "answered_at": iso()})
        if fake.suspension_at == node:
            sid = f"sus-{fake.next()}"
            run["suspensions"].append({"id": sid, "run_id": run["run_id"], "slice": {"id": node, "name": TITLES[node]},
                                       "title": "「巡检记录」要不要按班次拆开？", "reason": "资料里两种说法都有",
                                       "handled_as": "跳过这一项，先做下一步", "kind": "question",
                                       "options": [{"id": "0.0", "key": "A", "label": "按班次拆开（推荐）",
                                                    "recommended": True, "custom": False},
                                                   {"id": "0.1", "key": "B", "label": "不拆", "recommended": False,
                                                    "custom": False}],
                                       "allow_custom": True, "actions": [], "state": "open"})
            _conv_event(project, conv, "card", {"card_id": f"c-{sid}", "card_type": "suspension", "suspension_id": sid})
        _apply(fake, project, node)
        _project_event(fake, project, "autobuild.safe_point", {"run_id": run["run_id"], "slice_id": node})
    run["current"] = None
    run["state"] = "stopped" if run["state"] in ("stopping", "stopped") else "completed"
    _set_session(project, conv, "idle")
    _project_event(fake, project, "autobuild.finished", {"run_id": run["run_id"], "state": run["state"]})


def _zip(project: Project, version: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        manifest = f"kind: ontology-package\nschema_version: '0.1'\nversion: {version}\n"
        archive.writestr(f"{project.id}/manifest.yaml", manifest)
        for entry in project.entries.values():
            folder = f"{entry['kind']}s"
            archive.writestr(f"{project.id}/{folder}/{entry['key']}.md", f"# {entry['name']}\n")
    return buffer.getvalue()


def package_zip(objects: list[str], operations: list[str]) -> bytes:
    """A small published package (ontology-package 0.1) for import tests."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("pkg/manifest.yaml", "kind: ontology-package\nschema_version: '0.1'\nversion: 1.2.0\n")
        for name in objects:
            archive.writestr(f"pkg/objects/{name}.md", f"# {name}\n")
        for name in operations:
            archive.writestr(f"pkg/operations/{name}.md", f"# {name}\n")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# app
# ---------------------------------------------------------------------------


def create_fake_app(fake: Fake) -> FastAPI:  # noqa: C901 - one route table
    app = FastAPI()

    @app.exception_handler(EngineError)
    async def _engine_error(_: Request, exc: EngineError):
        return _error(exc)

    @app.middleware("http")
    async def _remember_loop(request: Request, call_next):
        fake.loop = asyncio.get_running_loop()
        return await call_next(request)

    @app.get("/api/v1/client-config")
    async def client_config():
        return {"api_version": "1", "server_version": "0.0.fake", "auth": {"enabled": fake.auth_enabled}}

    @app.post("/api/v1/auth/login")
    async def login(request: Request):
        body = await request.json()
        if not fake.auth_enabled:
            raise EngineError(404, "not_found", "本地模式不需要登录")
        if fake.accounts.get(body.get("username")) != body.get("password"):
            raise EngineError(401, "invalid_credentials")
        user = body["username"]
        return {"access_token": f"at:{user}:{fake.next()}", "refresh_token": f"rt:{user}", "expires_in": 900,
                "token_type": "Bearer"}

    @app.post("/api/v1/auth/refresh")
    async def refresh(request: Request):
        body = await request.json()
        token = str(body.get("refresh_token") or "")
        if not token.startswith("rt:"):
            raise EngineError(401, "refresh_invalid")
        return {"access_token": f"at:{token[3:]}:{fake.next()}", "refresh_token": token, "expires_in": 900}

    @app.get("/api/v1/projects/name-check")
    async def name_check(request: Request, name: str = ""):
        user = _user(fake, request)
        taken = any(p.name == name and p.owner == user for p in fake.projects.values())
        return {"available": not taken, "normalized": name,
                "conflict": {"candidates": [f"{name} (2)"]} if taken else None}

    def _new_project(request: Request, name: str, goal: str, build_mode: str) -> Project:
        user = _user(fake, request)
        if any(p.name == name and p.owner == user for p in fake.projects.values()):
            raise EngineError(409, "name_conflict", "重名")
        pid = f"proj-{fake.next()}"
        project = Project(id=pid, name=name, goal=goal, owner=user, build_mode=build_mode)
        fake.projects[pid] = project
        _recompute(project)
        return project

    def _meta(project: Project) -> dict:
        return {"id": project.id, "name": project.name, "goal": project.goal, "build_mode": project.build_mode,
                "owner": project.owner}

    @app.post("/api/v1/projects")
    async def create_project(request: Request):
        body = await request.json()
        goal = str(body.get("goal") or "")
        if not goal:
            raise EngineError(400, "invalid_argument", "目标须为 1–2000 个字符")
        project = _new_project(request, body["name"], goal, body.get("build_mode") or "L2")
        return JSONResponse({**_meta(project), "landing_page": "wb-materials"}, status_code=201)

    @app.post("/api/v1/uploads")
    async def upload(request: Request, file: UploadFile = File(...), purpose: str = Form(...)):
        user = _user(fake, request)
        upload_id = f"up-{uuid.uuid4().hex[:20]}"
        fake.uploads[upload_id] = {"owner": user, "purpose": purpose, "filename": file.filename,
                                   "data": await file.read()}
        return JSONResponse({"upload_id": upload_id, "filename": file.filename}, status_code=201)

    @app.post("/api/v1/projects/import")
    async def import_project(request: Request):
        body = await request.json()
        staged = fake.uploads.get(body.get("upload_id"))
        if staged is None or staged["purpose"] != "project_import":
            raise EngineError(404, "upload_not_found")
        name = body["name"]
        user = _user(fake, request)
        taken = any(p.name == name and p.owner == user for p in fake.projects.values())
        if taken and body.get("name_strategy") == "suggested":
            name = f"{name} (2)"
        project = _new_project(request, name, "", body.get("build_mode") or "L2")
        project.imported = True
        with zipfile.ZipFile(io.BytesIO(staged["data"])) as archive:
            for path in archive.namelist():
                parts = path.split("/")
                kind = {"objects": "object", "operations": "operation", "rules": "rule", "metrics": "metric"}.get(
                    parts[1] if len(parts) > 2 else "")
                if kind:
                    _entry(project, kind, parts[-1][:-3], anchored=False)
        for node, kind in (("core.object", "object"), ("core.operation", "operation")):
            if any(entry["kind"] == kind for entry in project.entries.values()):
                project.nodes[node] = {"state": "confirmed", "needs_review": True}
        _recompute(project)
        return JSONResponse({**_meta(project), "landing_page": "wb-l2"}, status_code=201)

    @app.get("/api/v1/projects/{pid}")
    async def get_project(pid: str, request: Request):
        return _meta(_project(fake, request, pid))

    @app.patch("/api/v1/projects/{pid}")
    async def patch_project(pid: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        if "goal" in body:
            project.goal = body["goal"]
        return _meta(project)

    @app.put("/api/v1/projects/{pid}/build-mode")
    async def build_mode(pid: str, request: Request):
        project = _project(fake, request, pid)
        project.build_mode = (await request.json())["build_mode"]
        return {"build_mode": project.build_mode}

    @app.post("/api/v1/projects/{pid}/resources")
    async def upload_resource(pid: str, request: Request, file: UploadFile = File(...)):
        project = _project(fake, request, pid)
        data = await file.read()
        suffix = file.filename.rsplit(".", 1)[-1].lower()
        group = "excel" if suffix in ("xlsx", "xls", "csv") else "others"
        path = f"resource/{group}/{file.filename}"
        replaced = path in project.resources
        project.resources[path] = {"data": data, "text_state": "converted" if suffix in ("pdf", "docx") else "native"}
        has_model = _hit(project, "core.object") and _hit(project, "core.operation")
        if has_model:
            project.nodes["core.update"] = {"state": "ready", "needs_review": False}
        material = {"path": path, "name": file.filename, "title": file.filename, "group": group,
                    "text": {"state": project.resources[path]["text_state"]}}
        return JSONResponse({"material": material, "replaced": replaced, "commit": "c", "version_label": "v0.1"},
                            status_code=201)

    @app.get("/api/v1/projects/{pid}/resources")
    async def resources(pid: str, request: Request):
        project = _project(fake, request, pid)
        items = [{"path": path, "name": path.rsplit("/", 1)[-1], "title": path.rsplit("/", 1)[-1],
                  "group": path.split("/")[1], "text": {"state": item["text_state"]}}
                 for path, item in project.resources.items()]
        return {"groups": [{"key": key, "label": key, "items": [i for i in items if i["group"] == key]}
                           for key in ("diagrams", "excel", "others")], "purposes": []}

    @app.get("/api/v1/projects/{pid}/materials/map")
    async def material_map(pid: str, request: Request):
        project = _project(fake, request, pid)
        items = []
        for path in project.resources:
            read = path in project.read and not path.endswith(".csv")
            items.append({"path": path, "name": path.rsplit("/", 1)[-1], "read_pct": 100 if read else 0,
                          "status": "done" if read else "queued", "counts": {"objects": 1 if read else 0, "terms": 0}})
        pct = round(sum(i["read_pct"] for i in items) / len(items)) if items else 0
        return {"total": len(items), "read_pct": pct, "items": items, "problems": [],
                "verification": {"total": 0, "passed": 0, "unverifiable": 0, "pending": 0, "checked_at": None}}

    # ---- conversations ----

    @app.post("/api/v1/projects/{pid}/conversations")
    async def create_conversation(pid: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        conv = Conversation(id=f"c{fake.next()}", title=str(body.get("title") or "新对话"))
        project.conversations[conv.id] = conv
        return JSONResponse({"id": conv.id, "title": conv.title, "kind": "chat", "state": "idle"}, status_code=201)

    def _conv(project: Project, cid: str) -> Conversation:
        conv = project.conversations.get(cid)
        if conv is None:
            raise EngineError(404, "conversation_not_found")
        return conv

    @app.get("/api/v1/projects/{pid}/conversations/{cid}")
    async def conversation(pid: str, cid: str, request: Request):
        project = _project(fake, request, pid)
        conv = _conv(project, cid)
        return {"conversation_id": cid, "state": conv.state, "last_seq": conv.seq,
                "open_questions": [qid for qid, q in conv.questions.items() if q["state"] == "open"],
                "autobuild_run_id": conv.run_id}

    @app.post("/api/v1/projects/{pid}/conversations/{cid}/messages")
    async def send_message(pid: str, cid: str, request: Request):
        project = _project(fake, request, pid)
        conv = _conv(project, cid)
        text = str((await request.json()).get("text") or "")
        if conv.kind == "autobuild" or conv.state != "idle":
            _conv_event(project, conv, "message.user", {"message_id": "u", "text": text, "delivery": "deferred"})
            return JSONResponse({"message_id": "u", "seq": conv.seq, "conversation_id": cid, "state": conv.state,
                                 "delivery": "deferred"}, status_code=202)
        reply = _dispatch(fake, project, cid, text, None, command=False)
        return JSONResponse({**reply, "seq": conv.seq}, status_code=202)

    @app.post("/api/v1/projects/{pid}/conversations/{cid}/interrupt")
    async def interrupt(pid: str, cid: str, request: Request):
        project = _project(fake, request, pid)
        conv = _conv(project, cid)
        running = conv.state != "idle"
        for qid, waiter in conv.waiters.items():
            if not waiter.done():
                waiter.cancel()
                conv.questions[qid]["state"] = "withdrawn"
        for task in project.tasks.values():
            if task["conversation_id"] == cid and task["state"] in ("queued", "running"):
                task["state"] = "interrupted"
                record = project.execs.get(task.get("exec_id") or "")
                if record is not None:
                    record["state"] = "interrupted"
        for item in project.nodes.values():
            if item["state"] == "running":
                item["state"] = "ready"
        _set_session(project, conv, "idle")
        return {"interrupted": running, "exec": None, "returned": []}

    @app.post("/api/v1/projects/{pid}/conversations/{cid}/questions/{qid}/answer")
    async def answer(pid: str, cid: str, qid: str, request: Request):
        project = _project(fake, request, pid)
        conv = _conv(project, cid)
        question = conv.questions.get(qid)
        if question is None or question["state"] != "open":
            raise EngineError(410, "question_gone", "问题已回答、撤回或失效")
        body = await request.json()
        option_ids = {o["id"] for o in question["options"]}
        if body.get("option_id") and body["option_id"] not in option_ids:
            raise EngineError(400, "answer_invalid", "选项不存在")
        answer_body = {k: body[k] for k in ("option_id", "option_ids", "custom_text") if body.get(k)}
        conv.waiters[qid].set_result(answer_body)
        return {"question": {**question, "state": "answered", "answer": answer_body}}

    @app.post("/api/v1/projects/{pid}/conversations/{cid}/retry")
    async def retry(pid: str, cid: str, request: Request):
        project = _project(fake, request, pid)
        return JSONResponse(_dispatch(fake, project, cid, "重试", None, command=False), status_code=202)

    def _sse(queue: asyncio.Queue, subscribers: list, replay: list[dict]):
        async def body():
            yield "retry: 3000\n\n"
            try:
                for envelope in replay:
                    yield f"id: {envelope['id']}\ndata: {json.dumps(envelope, ensure_ascii=False)}\n\n"
                while True:
                    try:
                        envelope = await asyncio.wait_for(queue.get(), 15)
                    except asyncio.TimeoutError:
                        yield 'data: {"type":"ping"}\n\n'
                        continue
                    head = f"id: {envelope['id']}\n" if envelope.get("id") else ""
                    yield f"{head}data: {json.dumps(envelope, ensure_ascii=False)}\n\n"
            finally:
                if queue in subscribers:
                    subscribers.remove(queue)
        return StreamingResponse(body(), media_type="text/event-stream")

    @app.get("/api/v1/projects/{pid}/conversations/{cid}/events")
    async def conversation_events(pid: str, cid: str, request: Request, after: int | None = None):
        project = _project(fake, request, pid)
        conv = _conv(project, cid)
        start = after if after is not None else int(request.headers.get("last-event-id") or 0)
        queue: asyncio.Queue = asyncio.Queue()
        conv.subscribers.append(queue)
        return _sse(queue, conv.subscribers, [e for e in conv.history if int(e["id"]) > start])

    @app.get("/api/v1/projects/{pid}/events")
    async def project_events(pid: str, request: Request):
        project = _project(fake, request, pid)
        queue: asyncio.Queue = asyncio.Queue()
        project.subscribers.append(queue)
        return _sse(queue, project.subscribers, [])

    # ---- flow, commands ----

    @app.get("/api/v1/projects/{pid}/flow")
    async def flow(pid: str, request: Request, conversation_id: str = ""):
        return _flow_view(_project(fake, request, pid))

    @app.get("/api/v1/projects/{pid}/flow/suggestions")
    async def suggestions(pid: str, request: Request, conversation_id: str = ""):
        return _suggestions(_project(fake, request, pid), conversation_id)

    @app.post("/api/v1/projects/{pid}/flow/nodes/{node}/start")
    async def start_node(pid: str, node: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        if not (body.get("origin") or {}).get("page"):
            raise EngineError(400, "invalid_argument", "缺少 origin")
        if node not in COMMANDS:
            raise EngineError(400, "invalid_argument", "这个节点在页面里操作")
        return JSONResponse(_dispatch(fake, project, body.get("conversation_id") or "-", COMMANDS[node], node, True),
                            status_code=202)

    @app.post("/api/v1/projects/{pid}/flow/nodes/{node}/skip")
    async def skip_node(pid: str, node: str, request: Request):
        project = _project(fake, request, pid)
        if node == "core.update":
            project.nodes.pop(node, None)
            return {"node": None, "flow_hash": "fake"}
        if node != "core.metric":
            raise EngineError(409, "node_not_skippable")
        project.nodes[node]["state"] = "skipped"
        return {"node": {"id": node, "state": "skipped"}, "flow_hash": "fake"}

    @app.post("/api/v1/projects/{pid}/commands")
    async def command(pid: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        if not (body.get("origin") or {}).get("page"):
            raise EngineError(400, "invalid_argument", "缺少 origin")
        text = str(body["command"]).strip()
        node = COMMAND_NODES.get(text.split()[0])
        if body.get("text"):
            text = f"{text}\n\n{body['text']}"
        return JSONResponse(_dispatch(fake, project, body.get("conversation_id") or "-", text, node, True),
                            status_code=202)

    @app.get("/api/v1/projects/{pid}/commands/tasks")
    async def tasks(pid: str, request: Request, origin_page: str = "", state: str = ""):
        project = _project(fake, request, pid)
        states = [item for item in state.split(",") if item] or ["queued", "running", "waiting_user"]
        return {"items": [dict(task) for task in project.tasks.values() if task["state"] in states]}

    @app.get("/api/v1/projects/{pid}/execs")
    async def execs(pid: str, request: Request, conversation_id: str = "", state: str = "", limit: int = 0):
        project = _project(fake, request, pid)
        states = [item for item in state.split(",") if item]
        rows = sorted(project.execs.values(), key=lambda item: item["at"], reverse=True)
        items = []
        for row in rows:
            if conversation_id and row.get("conversation_id") != conversation_id:
                continue
            if states and row.get("state") not in states:
                continue
            items.append({k: v for k, v in row.items() if k != "at"})
        return {"items": items[:limit or 50], "next_cursor": None}

    # ---- blueprint ----

    @app.get("/api/v1/projects/{pid}/blueprint")
    async def blueprint(pid: str, request: Request):
        project = _project(fake, request, pid)
        if project.blueprint is None:
            raise EngineError(404, "blueprint_not_found", "还没有建模蓝图")
        return project.blueprint

    @app.put("/api/v1/projects/{pid}/blueprint")
    async def save_blueprint(pid: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        if project.blueprint is None:
            raise EngineError(404, "blueprint_not_found")
        if fake.after_drop_s and any(conv.state != "idle" for conv in project.conversations.values()):
            raise EngineError(423, "write_scope_locked", "助手正在改这个项目，先打断或等它停下")
        if body.get("base_revision") != project.blueprint["revision"]:
            raise EngineError(409, "revision_conflict")
        for answer_item in body.get("answers") or []:
            for question in project.blueprint["questions"]:
                if question["id"] == answer_item.get("question_id"):
                    question["answer"] = {k: v for k, v in answer_item.items() if k != "question_id"}
        project.blueprint["revision"] = f"r{fake.next()}"
        return project.blueprint

    # ---- autobuild ----

    @app.post("/api/v1/projects/{pid}/autobuild/runs/preview")
    async def preview(pid: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        include_optional = bool(((body.get("policy_overrides") or {}).get("scope") or {}).get("include_optional"))
        if any(run["state"] in ("queued", "running", "stopping") for run in project.runs.values()):
            raise EngineError(409, "autobuild_running")
        token = f"pv-{fake.next()}"
        project.runs[token] = {"preview": True, "include_optional": include_optional, "state": "preview"}
        return {"preview_token": token, "slices": [], "warnings": [], "queued": False, "busy": None}

    @app.post("/api/v1/projects/{pid}/autobuild/runs")
    async def start_run(pid: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        preview_item = project.runs.pop(body.get("preview_token"), None)
        if preview_item is None:
            raise EngineError(410, "preview_expired")
        optional = ["core.metric"] if preview_item["include_optional"] else []
        nodes = ["core.object", "core.operation", *optional, "core.validate"]
        units = [node for node in nodes if project.nodes[node]["state"] != "confirmed"]
        run_id = f"ab-{fake.next()}"
        conv = Conversation(id=f"c{fake.next()}", title="自主构建 · 运行 #1", kind="autobuild", run_id=run_id)
        project.conversations[conv.id] = conv
        run = {"run_id": run_id, "run_no": 1, "state": "running", "current": None, "units": units,
               "conversation_id": conv.id, "suspensions": []}
        project.runs[run_id] = run
        asyncio.get_running_loop().create_task(_autobuild(fake, project, run))
        return JSONResponse({k: v for k, v in run.items() if k != "suspensions"}, status_code=201)

    def _run(project: Project, run_id: str) -> dict:
        run = project.runs.get(run_id)
        if run is None or run.get("preview"):
            raise EngineError(404, "run_not_found")
        return run

    @app.get("/api/v1/projects/{pid}/autobuild/runs/{run_id}")
    async def get_run(pid: str, run_id: str, request: Request):
        run = _run(_project(fake, request, pid), run_id)
        return {k: v for k, v in run.items() if k != "suspensions"}

    @app.post("/api/v1/projects/{pid}/autobuild/runs/{run_id}/stop-at-safe-point")
    async def stop_run(pid: str, run_id: str, request: Request):
        run = _run(_project(fake, request, pid), run_id)
        if run["state"] not in ("running", "queued"):
            raise EngineError(409, "autobuild_not_running")
        run["state"] = "stopping"
        return {k: v for k, v in run.items() if k != "suspensions"}

    @app.post("/api/v1/projects/{pid}/autobuild/runs/{run_id}/acknowledge")
    async def acknowledge(pid: str, run_id: str, request: Request):
        project = _project(fake, request, pid)
        project.build_mode = "L2"
        return {k: v for k, v in _run(project, run_id).items() if k != "suspensions"}

    @app.get("/api/v1/projects/{pid}/autobuild/runs/{run_id}/suspensions")
    async def suspensions(pid: str, run_id: str, request: Request):
        return {"items": _run(_project(fake, request, pid), run_id)["suspensions"]}

    @app.post("/api/v1/projects/{pid}/autobuild/suspensions/{sid}/answer")
    async def answer_suspension(pid: str, sid: str, request: Request):
        project = _project(fake, request, pid)
        for run in project.runs.values():
            for item in run.get("suspensions") or []:
                if item["id"] == sid and item["state"] == "open":
                    item["state"] = "answered"
                    conv = project.conversations[run["conversation_id"]]
                    if run["state"] not in ("running", "stopping"):
                        asyncio.get_running_loop().create_task(
                            _round(fake, project, conv, f"「{item['title']}」的回答", None, None))
                    return {"suspension": item, "command_task": None}
        raise EngineError(404, "suspension_not_found")

    # ---- studio ----

    def _counts(project: Project) -> dict:
        kinds = [entry["kind"] for entry in project.entries.values()]
        return {"objects": kinds.count("object"), "operations": kinds.count("operation"), "rules": kinds.count("rule"),
                "metrics": kinds.count("metric"), "scripts": 0}

    @app.get("/api/v1/projects/{pid}/studio/stats")
    async def stats(pid: str, request: Request):
        project = _project(fake, request, pid)
        return {**_counts(project), "relations": 0, "version_label": f"v0.{project.head}", "head": f"h{project.head}"}

    @app.get("/api/v1/projects/{pid}/studio/entries")
    async def entries(pid: str, request: Request, cursor: str = "", limit: int = 0):
        project = _project(fake, request, pid)
        rows = [{"id": key, "kind": e["kind"], "key": e["key"], "name": e["name"], "updated_at": e["updated_at"]}
                for key, e in sorted(project.entries.items())]
        start = int(cursor or 0)
        size = min(limit or 50, 2)  # small pages so the client's paging runs
        page = rows[start:start + size]
        following = str(start + size) if start + size < len(rows) else None
        return {"items": page, "next_cursor": following, "counts": {}}

    @app.get("/api/v1/projects/{pid}/studio/entries/{entry_id}/evidence")
    async def evidence(pid: str, entry_id: str, request: Request):
        project = _project(fake, request, pid)
        entry = project.entries.get(entry_id)
        if entry is None:
            raise EngineError(404, "not_found")
        items = [{"anchor": "file:resource/others/巡检规程.pdf#p:2", "scheme": "file"}] if entry["anchored"] else []
        return {"snapshot_basis": [], "items": items}

    # ---- publish ----

    def _gates(project: Project) -> list[dict]:
        gates = []
        # publish/stages.py: each mainline stage has content (not the node's state)
        kinds = {entry["kind"] for entry in project.entries.values()}
        if not (_hit(project, "core.research") and {"object", "operation"} <= kinds
                and _hit(project, "core.validate")):
            gates.append({"id": "modeling_stages", "title": "建模阶段", "status": "fail",
                          "summary": "还没有完成质量检查", "blocking": True, "degradable": False, "findings": []})
        gates.append({"id": "data_binding", "title": "数据绑定", "status": "warn",
                      "summary": "3 个对象没有绑定数据表，数据问答查不到它们", "blocking": False, "degradable": True,
                      "findings": []})
        failing = fake.structure_fail
        gates.append({"id": "package_structure", "title": "知识包结构", "status": "fail" if failing else "pass",
                      "summary": "1 处对象关系写法有误" if failing else "都通过",
                      "blocking": failing, "degradable": False, "findings": []})
        return gates

    @app.get("/api/v1/projects/{pid}/publish/check")
    async def publish_check(pid: str, request: Request):
        project = _project(fake, request, pid)
        gates = _gates(project)
        return {"commit": f"h{project.head}", "gates": gates, "blocking_count": sum(1 for g in gates if g["blocking"])}

    @app.post("/api/v1/projects/{pid}/releases")
    async def release(pid: str, request: Request):
        project = _project(fake, request, pid)
        body = await request.json()
        for record in project.releases:
            if record["request_id"] == body.get("request_id"):
                return JSONResponse(record["view"], status_code=201)
        blocking = [g for g in _gates(project) if g["blocking"] and not (body.get("degrade") and g["degradable"])]
        if any(g["id"] == "modeling_stages" for g in blocking):
            raise EngineError(409, "modeling_stages_incomplete", "建模没做完")
        if blocking:
            raise EngineError(422, "gate_blocked", "门禁链有未通过项，不能发布")
        version = f"0.1.{len(project.releases) + 1}"
        data = _zip(project, version)
        sha = hashlib.sha256(data).hexdigest()
        view = {"project_id": pid, "version": version, "sha256": sha, "at": iso(), "commit": f"h{project.head}",
                "hub": {"ontology_id": f"onto-{pid}", "release_id": f"rel-{version}",
                        "package_digest": f"sha256:{sha}"}}
        project.releases.append({"request_id": body.get("request_id"), "view": view, "data": data})
        _node(project, "core.publish")["state"] = "confirmed"
        return JSONResponse(view, status_code=201)

    @app.get("/api/v1/projects/{pid}/releases/{version}/download")
    async def download(pid: str, version: str, request: Request):
        project = _project(fake, request, pid)
        for record in project.releases:
            if record["view"]["version"] == version:
                return Response(record["data"], media_type="application/zip",
                                headers={"X-Package-Version": version, "X-Package-Sha256": record["view"]["sha256"]})
        raise EngineError(404, "release_not_found", f"版本 {version} 不存在")

    return app
