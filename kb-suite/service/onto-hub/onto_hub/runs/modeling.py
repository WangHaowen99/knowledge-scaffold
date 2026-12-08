"""A modeling run: knowledge-base files into the modeling engine, a build, questions, checks and publishing.

Calls the modeling adapter (contract modeling-agent/v1) and turns its build events into the cards and text
of the prototype (``task.js`` ``modelStream`` / ``modelPanel``):
- ``materials`` → ``material_analysis`` card; ``message`` → a text paragraph;
- ``question`` → ``question`` card (answered through the adapter);
- ``check`` → ``check`` card; ``ready_to_publish`` → ``publish`` card;
- publishing: the adapter renders a zip, the registry records it as the next version, a ``published_line``
  card says so; ``steps`` → the six ``todo`` items of the right panel.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any
from pathlib import PurePosixPath

from onto_kit.errors import ApiError

from ..cards import types as ct
from ..evidence import format as fmt
from .context import ActionCall, RunContext, Services
from .http import SseEvent, Who, package_zip_url

logger = logging.getLogger(__name__)

STEP_TITLES = {"research": "资料分析", "objects": "提取对象", "operations": "提取操作",
               "rules_metrics": "提取规则与指标", "validate": "校验", "publish": "发布"}
STEP_ORDER = list(STEP_TITLES)
STEP_STATES = {"pending": "pending", "running": "running", "waiting_user": "waiting", "done": "done",
               "skipped": "done", "failed": "failed"}
WAITING = "等你确认"
CHECK_LABELS = {"structure": "结构与引用检查", "provenance": "条目出处"}
NO_DATA_LABEL = "还没接数据源，属性对不上数据"
TYPE_WORDS = {"objects": "对象", "operations": "操作", "rules": "规则", "metrics": "指标", "scripts": "脚本"}
SINGULAR = {"objects": "object", "operations": "operation", "rules": "rule", "metrics": "metric", "scripts": "script"}
# rows of the publish card's change list (ontology-package/v1 §7 caps a diff at the same number)
CHANGES_SHOWN = 500
_PLAIN_MODIFY = re.compile(r"^修改「[^」]*」$")
UPLOADS_IN_PARALLEL = 4
RECONNECTS = 5
_PAGE_ANCHOR = re.compile(r"#p:(\d+)")


def next_version(package: dict) -> str:
    """A modeling release bumps the minor number (ontology-package/v1 §1.1); the first one is 1.0.0."""
    latest = package.get("latest_version") or package.get("current_version")
    if not latest:
        return "1.0.0"
    parts = (str(latest).split(".") + ["0", "0"])[:3]
    try:
        return f"{int(parts[0])}.{int(parts[1]) + 1}.0"
    except ValueError:
        return "1.0.0"


# a name in 「」 right before 本体包/本体/包, or right after 本体包/包名/名为/叫/命名为 (not any quoted word: 「运行班组」
# in 「给对象「运行班组」补出处」 is an object)
_PACKAGE_NAMED = re.compile(r"「([^「」\n]{1,40})」\s*的?\s*(?:本体包|本体|包)|(?:本体包|包名|名为|叫做|叫|命名为)\s*[:：]?\s*「([^「」\n]{1,40})」")


# a whole message that is only a greeting, thanks or small talk: no build, no model call
_SMALL_TALK = re.compile(
    r"^\s*(?:你好|您好|哈喽|嗨|hi|hello|hey|在吗|在不在|早上好|上午好|中午好|下午好|晚上好|谢谢|多谢|感谢|谢了|"
    r"你是谁|你能做什么|你会什么|你可以做什么)[\s!！。.?？~～,，]*(?:你好|谢谢)?[\s!！。.?？~～]*$",
    re.IGNORECASE)
# longer messages are taken for an instruction without asking the model
INTENT_MAX_CHARS = 40
INTENT_TIMEOUT_S = 8.0
INTENT_SYSTEM = (
    "你在判断用户发给「建模」助手的一条消息是不是要开始一次本体包构建或修改。建模助手只做一件事：用选中的资料构建或修改本体包，"
    "一次要几十分钟。寒暄、道谢、问你是谁或能做什么、和构建无关的闲聊，都不是；要求构建、补充、修改、检查、继续、重来，"
    "或说了要处理的资料、对象、规则，都是；拿不准时算是。输出 {\"build\": true|false}。"
)
NOT_A_BUILD_REPLY = (
    "我是建模助手：把知识库里的资料整理成本体包（业务对象、操作、规则、指标）。"
    "在下方选好知识库（可以具体到目录）后，告诉我要构建或修改什么，"
    "比如「用新上传的检修记录补充设备对象」。一次构建要几十分钟，中途有拿不准的地方我会问你。"
)


async def wants_build(model: Any, message: str) -> bool:
    """Whether a chat message asks for a build.

    Small talk never does; a long message always does; a short one is up to the model, and a build when the model
    gives no clear answer (a build is never refused by mistake).
    """
    text = (message or "").strip()
    if not text or _SMALL_TALK.match(text):
        return False
    if len(text) > INTENT_MAX_CHARS or model is None or not model.available:
        return True
    answer = await model.ask(INTENT_SYSTEM, {"message": text}, timeout_s=INTENT_TIMEOUT_S)
    return not (isinstance(answer, dict) and answer.get("build") is False)


def package_name_for(kbs: list[dict], message: str) -> str:
    """A new package takes the name the user gave it in 「」 (「构建「补水系统」本体包」→「补水系统」); otherwise it is
    named after the knowledge base it is built from (「换热站运维知识库」→「换热站运维本体」)."""
    named = _PACKAGE_NAMED.search(message or "")
    if named:
        return (named.group(1) or named.group(2)).strip()
    for kb in kbs:
        name = str(kb.get("name") or "").strip()
        if name:
            return (name[:-3] if name.endswith("知识库") else name) + "本体"
    text = (message or "").strip()
    return text[:24] or "新本体包"


def build_instruction(instructions: str, message: str) -> str:
    """The host's system prompt (if any) goes before the user's message as a preamble."""
    if not instructions.strip():
        return message
    return f"{instructions.strip()}\n\n{message}"


def delta_words(added: dict | None) -> str:
    parts = [f"{TYPE_WORDS[k]} +{v}" for k, v in (added or {}).items() if k in TYPE_WORDS and v]
    return " · ".join(parts)


def step_items(items: list[dict], *, publish_state: str | None, publish_result: str | None) -> list[dict]:
    by_id = {str(i.get("id")): i for i in items if isinstance(i, dict)}
    out = []
    for step_id in STEP_ORDER + [k for k in by_id if k not in STEP_TITLES]:
        item = by_id.get(step_id)
        if item is None and step_id != "publish":
            continue
        state = STEP_STATES.get(str((item or {}).get("state") or "pending"), "pending")
        result = (item or {}).get("result")
        if step_id == "publish" and publish_state:
            state, result = publish_state, publish_result
        if state == "waiting" and not result:
            result = WAITING
        entry = {"id": step_id, "title": STEP_TITLES.get(step_id) or str((item or {}).get("title") or step_id),
                 "state": state}
        if result:
            entry["result"] = str(result)
        out.append(entry)
    return out


def change_rows(data: dict) -> list[dict]:
    """The build's changes as the publish card lists them: ``[{op: add|modify|remove, type, key, title, summary}]``,
    the item shape of a version diff (ontology-package/v1 §7). An adapter that only counts what it added gives one
    row per type; a summary that only repeats the name is left empty."""
    def row(op: str, item: Any) -> dict | None:
        if not isinstance(item, dict):
            return None
        key = str(item.get("key") or "")
        title = str(item.get("name") or item.get("title") or key)
        if not title:
            return None
        summary = str(item.get("summary") or "") if op == "modify" else ""
        return {"op": op, "type": str(item.get("type") or ""), "key": key, "title": title,
                "summary": "" if _PLAIN_MODIFY.match(summary) else summary}

    rows: list[dict | None] = []
    if isinstance(data.get("added_items"), list):
        rows += [row("add", item) for item in data["added_items"]]
    else:
        for plural, count in (data.get("added") or {}).items():
            if isinstance(count, int) and count > 0:
                word = "条" if plural == "rules" else "个"
                rows.append({"op": "add", "type": SINGULAR.get(plural, plural), "key": "",
                             "title": f"{count} {word}{TYPE_WORDS.get(plural, plural)}", "summary": ""})
    rows += [row("modify", item) for item in data.get("modified") or []]
    rows += [row("remove", item) for item in data.get("removed") or []]
    return [item for item in rows if item]


def _option(option: dict) -> dict:
    return {"id": str(option.get("id")), "label": str(option.get("label") or ""),
            "recommended": bool(option.get("recommended"))}


def check_items(items: list[dict]) -> list[dict]:
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "")
        status = str(item.get("status") or "ok")
        blocking = bool(item.get("blocking"))
        label = CHECK_LABELS.get(item_id) or str(item.get("label") or item_id)
        value = item.get("value")
        if item_id == "structure" and status == "ok":
            value = "通过"
        if item_id == "mapping" and status != "ok":
            label = NO_DATA_LABEL
            value = value if blocking else "不挡发布"
        out.append({"id": item_id, "label": label, "status": status, "value": "" if value is None else str(value),
                    "blocking": blocking})
    return out


def _relative_group(name: str, prefixes: list[str]) -> str:
    """A material group's folder, relative to the folder the user chose (「运行规程/一次网」→「一次网」)."""
    clean = PurePosixPath(name.strip("/"))
    for prefix in prefixes:
        if clean == PurePosixPath(prefix):
            return clean.name
        if clean.is_relative_to(prefix):
            return str(clean.relative_to(prefix))
    return str(clean) if str(clean) != "." else "未分组"


async def ensure_workspace(services: Services, who: Who, *, package: dict, base_version: str | None,
                           idempotency_key: str) -> str:
    """The package's modeling workspace (one per package, reused across versions), created when missing.

    The workspace gets no goal: a chat message or a build request says what to do this time, not what the package
    is for (a first 「你好」 would become the goal), so the modeling adapter's default goal names the package.

    Also the entry for modeling work that does not come from a chat: requests such as「请建模补出处」and
    the modeling share of an RSI optimization call this, then ``start_build``.
    """
    pid = package["id"]
    workspace_id = services.db.workspace_of(pid)
    if not workspace_id and base_version:
        version = await services.registry.get_version(pid, base_version) or {}
        workspace_id = (version.get("origin") or {}).get("workspace_id")
    if workspace_id:
        try:
            await services.modeling.get_workspace(who, workspace_id)
        except ApiError as exc:
            if exc.code != "not_found":
                raise
            workspace_id = None
    if not workspace_id:
        base = None
        if base_version:
            base = {"version": base_version,
                    "zip_url": package_zip_url(services.settings.public_url, pid, base_version)}
        workspace_id = await services.modeling.create_workspace(
            who, package_id=pid, name=str(package.get("name") or pid), base=base,
            idempotency_key=idempotency_key)
    services.db.set_workspace(pid, workspace_id)
    return workspace_id


async def start_build(services: Services, who: Who, *, package: dict, base_version: str | None, instruction: str,
                      mode: str = "auto", key: str) -> tuple[str, str]:
    """Start a build in the package's workspace without a chat; returns (workspace ID, engine run ID)."""
    workspace_id = await ensure_workspace(services, who, package=package, base_version=base_version,
                                          idempotency_key=f"{key}:workspace")
    engine_run = await services.modeling.start_run(who, workspace_id, instruction=instruction, mode=mode,
                                                   idempotency_key=f"{key}:start")
    return workspace_id, engine_run


class ModelingFlow:
    def __init__(self, ctx: RunContext, session: dict) -> None:
        self.ctx = ctx
        self.s = ctx.services
        self.session = session
        self.context = session.get("context") or {}
        self.handle = ctx.handle
        self.package: dict = {}
        self.base_version: str | None = None
        self.next: str = "1.0.0"
        self.workspace_id = ""
        self.engine_run = ""
        self.cursor = 0
        self.resume = asyncio.Event()
        self.published = asyncio.Event()
        self.ready = False
        self.version: dict | None = None
        self.cards: dict[str, str] = {}
        self.questions: dict[str, str] = {}
        self.last_steps: list[dict] = []
        self.changes: dict = {}
        self.change_list: list[dict] = []
        self.materials_used: int | None = None
        self.materials_total = 0
        self.delta_text = ""
        self._publishing = asyncio.Lock()

    # ---- the run ----------------------------------------------------------------

    async def run(self) -> None:
        if not await wants_build(self.s.model, self.handle.message):
            await self.ctx.paragraph(NOT_A_BUILD_REPLY)
            return
        try:
            await self._prepare()
            await self._follow()
            if self.ready and not self.published.is_set():
                await self.ctx.set_state("waiting_user", "publish")
                await self.published.wait()
        finally:
            if self.package.get("id"):
                await self.s.registry.set_building(self.package["id"], run_id=None, progress=None)

    async def _prepare(self) -> None:
        who = await self.handle.identity.hub()
        await self._resolve_package()
        await self._workspace(who)
        await self._report_references()
        await self._artifact("草稿")
        await self._import_materials(who)
        await self._require_materials(who)
        self.engine_run = await self.s.modeling.start_run(
            who, self.workspace_id, instruction=build_instruction(self.handle.instructions, self.handle.message),
            mode="guided", idempotency_key=f"{self.handle.run_id}:start")
        self.handle.on_steer = self._steer
        self.handle.on_cancel.append(self._cancel)
        for text in self.handle.steer_queue:
            await self._steer(text)
        self.handle.steer_queue.clear()
        await self.s.registry.set_building(self.package["id"], run_id=self.handle.run_id,
                                           progress={"done": 0, "total": len(STEP_ORDER)})

    async def _resolve_package(self) -> None:
        chosen = self.context.get("package") or {}
        registry = self.s.registry
        if chosen.get("id"):
            package = await registry.get_package(chosen["id"])
            if package is None:
                raise ApiError("not_found", "选中的本体包不存在")
            self.base_version = chosen.get("version") or package.get("current_version")
        else:
            name = package_name_for(self.context.get("kbs") or [], self.handle.message)
            package = await registry.create_package(name=name, description="", owner=self.handle.owner)
            self.context["package"] = {"id": package["id"], "name": package.get("name") or name, "version": None,
                                       "mode": "base"}
            self.session["context"] = self.context
            self.s.db.put_session(self.session)
        self.package = package
        self.next = next_version(package)
        self.handle.package = {"id": package["id"], "version": self.base_version}
        self.s.db.set_run_package(self.handle.run_id, self.handle.package)

    async def _workspace(self, who) -> None:
        self.workspace_id = await ensure_workspace(
            self.s, who, package=self.package, base_version=self.base_version,
            idempotency_key=f"{self.handle.run_id}:workspace")

    # ---- materials ----------------------------------------------------------------

    def _folders(self) -> list[str]:
        return [str(((kb.get("folder") or {}).get("path")) or "").strip("/") for kb in self.context.get("kbs") or []]

    async def _import_materials(self, who) -> None:
        kbs = [kb for kb in self.context.get("kbs") or [] if kb.get("kb_id")]
        if not kbs:
            return
        caps = await self.s.modeling.capabilities()
        limits = caps.get("limits") or {}
        max_files = int(limits.get("max_materials") or 500)
        max_bytes = int(float(limits.get("max_material_mb") or 20) * 1024 * 1024)
        kb_who = await self.handle.identity.for_audience("kb-gateway", "kb:read")
        uploaded = self.s.db.uploaded_docs(self.workspace_id)
        pending: list[tuple[dict, dict]] = []
        for kb in kbs:
            folder = (kb.get("folder") or {}).get("path")
            for doc in await self.s.kb.documents(kb_who, kb["kb_id"], folder=folder, limit=max_files):
                if str(doc.get("id")) not in uploaded:
                    pending.append((kb, doc))
        pending = pending[: max(0, max_files - len(uploaded))]
        gate = asyncio.Semaphore(UPLOADS_IN_PARALLEL)

        async def one(kb: dict, doc: dict) -> None:
            async with gate:
                await self._upload(who, kb_who, kb, doc, max_bytes)

        await asyncio.gather(*(one(kb, doc) for kb, doc in pending))

    async def _require_materials(self, who) -> None:
        """Building reads materials: with none in the workspace the engine could only stop and ask for uploads."""
        if await self.s.modeling.materials(who, self.workspace_id):
            return
        if not any(kb.get("kb_id") for kb in self.context.get("kbs") or []):
            raise ApiError("bad_request", "请先在输入框下方选择知识库：建模要从里面的资料提取")
        raise ApiError("bad_request", "选中的知识库里没有能交给建模的资料（没有原文件，或超过大小上限）")

    async def _upload(self, who, kb_who, kb: dict, doc: dict, max_bytes: int) -> None:
        doc_id = str(doc.get("id"))
        title = str(doc.get("title") or doc.get("file_name") or doc_id)
        try:
            content, content_type = await self.s.kb.download(kb_who, doc_id)
        except ApiError as exc:
            logger.info("skip a document without an original file: %s", exc.code)
            return
        if len(content) > max_bytes:
            logger.info("skip a document over the modeling size limit")
            return
        folder = str(doc.get("folder_path") or "").strip("/")
        source = {"kind": "kb", "kb_id": kb["kb_id"], "doc_id": doc_id, "folder": folder, "title": title}
        out = await self.s.modeling.upload_material(
            who, self.workspace_id, file_name=str(doc.get("file_name") or title), content=content,
            content_type=content_type, source=source, idempotency_key=f"{self.workspace_id}:{doc_id}")
        path = str(out.get("path") or "")
        self.s.db.add_material(self.workspace_id, doc_id, path)
        await self.s.registry.remember_material(self.package["id"], path=path,
                                                source={**source, "kb_name": kb.get("name") or ""})

    # ---- events ---------------------------------------------------------------------

    async def _follow(self) -> None:
        failures = 0
        while True:
            finished: dict | None = None
            try:
                who = await self.handle.identity.hub()
                async for event in self.s.modeling.run_events(who, self.workspace_id, self.engine_run,
                                                               after=self.cursor):
                    self.cursor = max(self.cursor, event.seq)
                    failures = 0
                    finished = await self._on_event(event)
                    if finished is not None:
                        break
            except ApiError as exc:
                if exc.code != "unavailable":
                    raise
                logger.warning("modeling event stream broke: %s", exc.message)
            if finished is None:
                failures += 1
                if failures > RECONNECTS:
                    raise ApiError("unavailable", "建模适配服务的事件流一直断开")
                await asyncio.sleep(min(8.0, 0.5 * 2 ** (failures - 1)))
                continue
            state = str(finished.get("state") or "completed")
            if state == "waiting_user":
                self.resume.clear()
                await self.resume.wait()
                continue
            if state == "completed":
                return
            error = finished.get("error") or {}
            raise ApiError(str(error.get("code") or ("cancelled" if state == "cancelled" else "failed")),
                           str(error.get("message") or "建模没有完成"))

    async def _on_event(self, event: SseEvent) -> dict | None:
        data = event.data if isinstance(event.data, dict) else {}
        if event.type == "finished":
            return data
        handler = {
            "steps": self._on_steps, "materials": self._on_materials, "message": self._on_message,
            "message.delta": self._on_message_delta, "question": self._on_question,
            "question.resolved": self._on_question_resolved, "check": self._on_check, "changes": self._on_changes,
            "ready_to_publish": self._on_ready,
        }.get(event.type)
        if handler is not None:
            await handler(data)
        return None

    async def _on_steps(self, data: dict) -> None:
        self.last_steps = [i for i in data.get("items") or [] if isinstance(i, dict)]
        await self._emit_steps()

    async def _emit_steps(self) -> None:
        if self.published.is_set():
            publish = ("done", f"v{(self.version or {}).get('version') or self.next}")
        elif self.ready:
            publish = ("waiting", WAITING)
        else:
            publish = (None, None)
        items = step_items(self.last_steps, publish_state=publish[0], publish_result=publish[1])
        await self.ctx.todo(items)
        done = sum(1 for i in items if i["state"] == "done")
        running = next((i["title"] for i in items if i["state"] in ("running", "waiting")), None)
        if not self.published.is_set():
            await self.s.registry.set_building(self.package["id"], run_id=self.handle.run_id,
                                               progress={"done": done, "total": len(items), "step": running})

    async def _on_materials(self, data: dict) -> None:
        prefixes = [p for p in self._folders() if p]
        groups = [{"name": _relative_group(str(g.get("name") or ""), prefixes), "used": int(g.get("used") or 0),
                   "total": int(g.get("total") or 0)} for g in data.get("groups") or [] if isinstance(g, dict)]
        total = sum(g["total"] for g in groups)
        used = sum(g["used"] for g in groups)
        done = bool(data.get("done"))
        summary = f"{total} 份 · 选用 {used} 份" if done else f"读取{self._material_label()} {total} 份"
        state = {"summary": summary, "done": done, "groups": groups}
        card_id = self.cards.get(ct.MATERIAL_ANALYSIS)
        if card_id is None:
            card = await self.ctx.card(ct.MATERIAL_ANALYSIS, state)
            self.cards[ct.MATERIAL_ANALYSIS] = card["card_id"]
        else:
            await self.ctx.update_card(card_id, lambda s: s.update(state))
        self.materials_total = total
        if done:
            self.materials_used = used
            await self._report_references()

    def _material_label(self) -> str:
        for kb in self.context.get("kbs") or []:
            folder = kb.get("folder") or {}
            name = folder.get("name") or str(folder.get("path") or "").strip("/").rsplit("/", 1)[-1]
            return str(name or kb.get("name") or "")
        return "资料"

    async def _on_message(self, data: dict) -> None:
        text = str(data.get("text") or "").strip()
        streamed, self.delta_text = self.delta_text, ""
        if not text or text == streamed.strip():
            return
        await self.ctx.paragraph(text)

    async def _on_message_delta(self, data: dict) -> None:
        text = str(data.get("text") or "")
        if not self.delta_text:
            await self.ctx.paragraph(text)
        else:
            await self.ctx.text(text)
        self.delta_text += text

    async def _cite(self, anchor: str) -> dict:
        doc = await self.s.registry.resolve_anchor(self.package["id"], anchor)
        page = _PAGE_ANCHOR.search(anchor)
        resolvable = doc is not None
        if doc is None:
            path = anchor.split(":", 1)[-1].split("#", 1)[0]
            doc = {"kind": "upload", "title": os.path.basename(path)}
        if page and not isinstance(doc.get("page"), int):
            doc = {**doc, "page": int(page.group(1))}
        return {"anchor": anchor, "quote": "", "doc": doc, "resolvable": resolvable, "label": fmt.source_label(doc),
                "kind": fmt.file_kind(str(doc.get("title") or ""))}

    async def _on_question(self, data: dict) -> None:
        self.delta_text = ""
        question_id = str(data.get("question_id") or "")
        anchors = [a for a in data.get("anchors") or [] if isinstance(a, str)]
        options = [_option(o) for o in data.get("options") or [] if isinstance(o, dict)]
        recommended = next((o["id"] for o in options if o["recommended"]), None)
        state: dict[str, Any] = {"title": str(data.get("title") or ""), "background": str(data.get("background") or ""),
                                 "options": options, "selected": recommended, "answered": False,
                                 "allow_custom": bool(data.get("allow_custom")), "question_id": question_id}
        if anchors:
            state["cite"] = await self._cite(anchors[0])
        card = await self.ctx.card(ct.QUESTION, state)
        self.questions[question_id] = card["card_id"]
        self.ctx.on_action(card["card_id"], self.answer)
        await self.ctx.set_state("waiting_user", "question")

    async def _on_question_resolved(self, data: dict) -> None:
        card_id = self.questions.get(str(data.get("question_id") or ""))
        if card_id is None:
            return

        def resolve(state: dict) -> None:
            if data.get("withdrawn"):
                # nobody answered: the engine dropped the question; the preselected option was not chosen
                state["withdrawn"] = True
                return
            state["answered"] = True
            if data.get("option_id"):
                state["selected"] = str(data["option_id"])
            if data.get("custom_text"):
                state["custom_text"] = str(data["custom_text"])
            state["by"] = data.get("by") or "user"

        card = self.s.cards.get(card_id)
        if card and not card["state"].get("answered"):
            await self.ctx.update_card(card_id, resolve, enable={"select": False, "answer": False})
        await self.ctx.set_state("running")

    async def _on_check(self, data: dict) -> None:
        state = {"passed": bool(data.get("passed")), "items": check_items(data.get("items") or [])}
        card_id = self.cards.get(ct.CHECK)
        if card_id is None:
            card = await self.ctx.card(ct.CHECK, state)
            self.cards[ct.CHECK] = card["card_id"]
        else:
            await self.ctx.update_card(card_id, lambda s: s.update(state))

    async def _on_changes(self, data: dict) -> None:
        self.changes = {"added": data.get("added") or {}, "modified": data.get("modified") or [],
                        "removed": data.get("removed") or []}
        self.change_list = change_rows(data)
        words = delta_words(self.changes["added"])
        await self._artifact(f"草稿 · {words}" if words else "草稿")

    async def _on_ready(self, data: dict) -> None:
        counts = data.get("counts") or {}
        delta = data.get("delta") or self.changes.get("added") or {}
        # the version does not exist before publishing: the card carries its change list (「查看变更」 opens it in
        # place; ``view_changes`` only records that it was opened)
        state = {"version": self.next, "package_id": (getattr(self, "package", None) or {}).get("id"),
                 "counts": {k: int(counts.get(k) or 0) for k in ("objects", "operations", "rules", "metrics")},
                 "delta": delta, "published": False, "changes": self.change_list[:CHANGES_SHOWN],
                 "changes_total": len(self.change_list), "changes_open": False}
        actions = [{"id": "view_changes", "label": "查看变更", "enabled": True},
                   {"id": "publish", "label": f"发布 v{self.next}", "enabled": True}]
        card = await self.ctx.card(ct.PUBLISH, state, actions)
        self.cards[ct.PUBLISH] = card["card_id"]
        self.ctx.on_action(card["card_id"], self._publish_action)
        self.ready = True
        await self._emit_steps()
        await self.ctx.set_state("waiting_user", "publish")

    # ---- actions ---------------------------------------------------------------------

    async def answer(self, card_id: str, action: str, args: dict, call: ActionCall) -> None:
        card = self.s.cards.get(card_id)
        if card is None:
            raise ApiError("not_found", "卡片不存在")
        state = card["state"]
        if state.get("answered"):
            raise ApiError("conflict", "这个问题已经回答过了")
        if state.get("withdrawn"):
            raise ApiError("conflict", "这个问题已经失效")
        option_ids = {o["id"] for o in state.get("options") or []}
        option_id = args.get("option_id")
        if option_id is not None and str(option_id) not in option_ids:
            raise ApiError("bad_request", "没有这个选项")
        if action == "select":
            if option_id is None:
                raise ApiError("bad_request", "请选一个选项")
            await self.ctx.update_card(card_id, lambda s: s.update(selected=str(option_id)))
            return
        custom = str(args.get("custom_text") or "").strip()
        chosen = str(option_id) if option_id is not None else (None if custom else state.get("selected"))
        if not chosen and not custom:
            raise ApiError("bad_request", "请选一个选项或填写回答")
        who = await call.identity.hub()
        await self.s.modeling.answer(who, self.workspace_id, str(state.get("question_id") or ""),
                                     option_id=chosen, custom_text=None if chosen else custom,
                                     idempotency_key=f"{card_id}:answer")

        def answered(s: dict) -> None:
            s["answered"] = True
            s["selected"] = chosen
            if not chosen:
                s["custom_text"] = custom
            s["by"] = "user"

        await self.ctx.update_card(card_id, answered, enable={"select": False, "answer": False})
        await self.ctx.set_state("running")
        self.resume.set()

    async def publish(self, card_id: str, call: ActionCall) -> None:
        async with self._publishing:
            if self.published.is_set():
                raise ApiError("conflict", "已经发布过了")
            if not self.ready:
                raise ApiError("conflict", "还不能发布")
            who = await call.identity.hub()
            release = await self.s.modeling.release(who, self.workspace_id, request_id=f"{self.handle.run_id}:release")
            zip_bytes = await self.s.modeling.release_zip(who, self.workspace_id, str(release["release_ref"]))
            pid = self.package["id"]
            origin = {"kind": "modeling", "workspace_id": self.workspace_id,
                      "release_ref": release.get("release_ref"), "run_id": self.handle.run_id}
            if isinstance(release.get("hub_ref"), dict):
                origin["hub_ref"] = release["hub_ref"]
            # the publisher's delegation: "evaluate before publishing" runs the evaluation as them
            version = await self.s.registry.register_release(pid, zip_bytes=zip_bytes, created_by=call.identity.brief,
                                                             origin=origin, delegation=call.identity.delegation)
            self.version = version
            number = str(version.get("version") or self.next)
            await self.ctx.update_card(card_id, lambda s: s.update(published=True, version=number),
                                       enable={"publish": False})
            current = bool(version.get("is_current", True))
            await self.ctx.card(ct.PUBLISHED_LINE, {"package_id": pid, "version": number, "default_for_new": current,
                                                    "link": self.ctx.link(pid, number, "overview")})
            await self._refresh_provenance(version)
            self.published.set()
            await self._emit_steps()
            await self._artifact("已发布 · 当前" if current else "已发布", number)
            self._remember_version(number)
            await self.s.registry.set_building(pid, run_id=None, progress=None)

    async def _publish_action(self, card_id: str, action: str, args: dict, call: ActionCall) -> None:
        del args
        if action == "publish":
            await self.publish(card_id, call)

    def _remember_version(self, number: str) -> None:
        session = self.s.db.get_session(self.handle.session_id) or self.session
        context = session.get("context") or {}
        package = context.get("package") or {}
        package.update({"id": self.package["id"], "name": self.package.get("name"), "version": number,
                        "mode": "base"})
        context["package"] = package
        session["context"] = context
        self.s.db.put_session(session)

    async def _refresh_provenance(self, version: dict) -> None:
        card_id = self.cards.get(ct.CHECK)
        provenance = ((version.get("health") or {}).get("provenance")) or {}
        if card_id is None or "total" not in provenance:
            return

        def update(state: dict) -> None:
            for item in state.get("items") or []:
                if item.get("id") == "provenance":
                    item["value"] = f"{provenance.get('with', 0)} / {provenance['total']}"

        await self.ctx.update_card(card_id, update)

    # ---- right panel -------------------------------------------------------------------

    async def _report_references(self) -> None:
        items = []
        for kb in self.context.get("kbs") or []:
            folder = kb.get("folder") or {}
            folder_name = folder.get("name") or str(folder.get("path") or "").strip("/").rsplit("/", 1)[-1]
            title = f"{kb.get('name')} / {folder_name}" if folder_name else str(kb.get("name") or "")
            if self.materials_used is not None:
                meta = f"选用 {self.materials_used} 份"
            else:
                meta = f"{folder.get('documents')} 份资料" if folder.get("documents") else "读取中"
            items.append({"kind": "kb", "id": kb.get("kb_id"), "title": title, "meta": meta})
        if self.base_version:
            items.append({"kind": "package", "id": self.package["id"],
                          "title": f"{self.package.get('name')} v{self.base_version}", "meta": "基础版本"})
        await self.ctx.reference(items)

    async def _artifact(self, meta: str, version: str | None = None) -> None:
        number = version or self.next
        link_version = version or self.base_version
        link = self.ctx.link(self.package["id"], link_version, "overview") if link_version else None
        await self.ctx.artifact([{"kind": "package_version", "title": f"{self.package.get('name')} v{number}",
                                  "meta": meta, "link": link}])

    # ---- steer, cancel -------------------------------------------------------------------

    async def _steer(self, text: str) -> bool:
        who = await self.handle.identity.hub()
        await self.s.modeling.steer(who, self.workspace_id, self.engine_run, text)
        return True

    async def _cancel(self) -> None:
        if self.engine_run:
            who = await self.handle.identity.hub()
            await self.s.modeling.cancel(who, self.workspace_id, self.engine_run)
