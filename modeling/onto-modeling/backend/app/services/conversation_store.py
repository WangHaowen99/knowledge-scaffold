"""多会话存储：项目的会话索引，以及各会话的历史 / 续接点文件路径。

会话 default 沿用单会话时期的路径 sessions/{pid}.jsonl，存量项目不搬文件；
其余会话存 sessions/{pid}/{cid}.jsonl。索引是"会话是否存在"的唯一依据，
"当前选中哪条"由前端决定，服务端不记（docs/decisions/0013）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .. import config

DEFAULT_ID = "default"
# 对话类型（契约 7.7 Conversation.kind）：陪伴建模、自主构建的运行、插件开发（ADR-0087）
KINDS = ("chat", "autobuild", "plugin")
PLUGIN_TITLE = "新插件"
TITLE_MAX = 60
AUTO_TITLE_MAX = 30

_ID_PATTERN = re.compile(r"^(default|[0-9a-f]{12})$")
# 界面上传资料时前端拼在消息最前面的说明行，不该成为会话标题
_UPLOAD_PREFIX = re.compile(r"^（我通过界面上传了资料[^\n]*）\n")
# 同步路由在线程池里跑，send() 在事件循环里跑：索引的读改写必须互斥
_lock = threading.Lock()


class ConversationError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---- 路径 ----


def _sessions_dir() -> Path:
    path = Path(config.DATA_DIR) / "sessions"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _project_dir(project_id: str) -> Path:
    return _sessions_dir() / project_id


def history_path(project_id: str, conversation_id: str = DEFAULT_ID) -> Path:
    if conversation_id == DEFAULT_ID:
        return _sessions_dir() / f"{project_id}.jsonl"
    if not _ID_PATTERN.match(conversation_id):
        raise ConversationError("会话不存在或已删除", 404)
    directory = _project_dir(project_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"{conversation_id}.jsonl"


def meta_path(project_id: str, conversation_id: str = DEFAULT_ID) -> Path:
    return history_path(project_id, conversation_id).with_suffix(".meta.json")


def _index_path(project_id: str) -> Path:
    return _project_dir(project_id) / "index.json"


def _deleted_usage_path(project_id: str) -> Path:
    return _project_dir(project_id) / "deleted-usage.jsonl"


# ---- 索引 ----


def auto_title(text: str) -> str:
    """由首条用户消息生成标题：去掉上传说明行，压缩空白后截断。"""
    text = _UPLOAD_PREFIX.sub("", text or "")
    return " ".join(text.split())[:AUTO_TITLE_MAX]


def _seed_entry(project_id: str, conversation_id: str) -> dict:
    """由已有历史推出索引条目：标题取首条用户消息，创建时间取首个事件。"""
    title, created_at = "", None
    try:
        with open(history_path(project_id, conversation_id), encoding="utf-8") as f:
            for line in f:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if created_at is None:
                    created_at = event.get("ts")
                if event.get("type") == "user_message":
                    title = auto_title(event.get("text") or "")
                    break
    except OSError:
        pass
    return {"title": title, "title_manual": False, "created_at": created_at or time.time()}


def _load(project_id: str) -> dict[str, dict]:
    """读索引（调用方持有 _lock）。索引缺失或损坏时由磁盘上的历史文件推出，

    不在读路径落盘：首次变更时才写入，此后以索引为准（删掉的 default 不会复活）。
    """
    try:
        conversations = json.loads(_index_path(project_id).read_text(encoding="utf-8")).get(
            "conversations"
        )
        if isinstance(conversations, dict) and conversations:
            return conversations
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    ids = [DEFAULT_ID]
    directory = _project_dir(project_id)
    if directory.is_dir():
        ids += sorted(
            path.stem
            for path in directory.glob("*.jsonl")
            if path.stem != DEFAULT_ID and _ID_PATTERN.match(path.stem)
        )
    return {cid: _seed_entry(project_id, cid) for cid in ids}


def _write(project_id: str, conversations: dict[str, dict]) -> None:
    directory = _project_dir(project_id)
    directory.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory, prefix="index-", suffix=".tmp")
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            json.dump({"conversations": conversations}, f, ensure_ascii=False, indent=2)
        os.replace(temporary_path, _index_path(project_id))
    finally:
        if fd is not None:
            os.close(fd)
        temporary_path.unlink(missing_ok=True)


def _view(project_id: str, conversation_id: str, entry: dict) -> dict:
    created_at = entry.get("created_at") or 0
    try:
        updated_at = history_path(project_id, conversation_id).stat().st_mtime
    except OSError:
        updated_at = created_at
    return {
        "id": conversation_id,
        "title": entry.get("title") or "",
        "title_manual": bool(entry.get("title_manual")),
        "created_at": created_at,
        "updated_at": updated_at,
        # 自主构建的对话（契约 7.7 Conversation.kind、run_id）：标题固定「自主构建 · 运行 #n」
        "kind": entry.get("kind") or "chat",
        "run_id": entry.get("run_id"),
        # 插件对话绑定的草稿（plugins/<包名>/），还没写出草稿时为 None（ADR-0087）
        "plugin": entry.get("plugin"),
    }


def _sorted_views(project_id: str, conversations: dict[str, dict]) -> list[dict]:
    views = [_view(project_id, cid, entry) for cid, entry in conversations.items()]
    return sorted(views, key=lambda item: item["updated_at"], reverse=True)


def _new_entry() -> dict:
    return {"title": "", "title_manual": False, "created_at": time.time()}


# ---- 对外操作 ----


def list_conversations(project_id: str) -> list[dict]:
    """全部会话，最近更新的在前；至少有一条。"""
    with _lock:
        return _sorted_views(project_id, _load(project_id))


def exists(project_id: str, conversation_id: str) -> bool:
    if not isinstance(conversation_id, str) or not _ID_PATTERN.match(conversation_id):
        return False
    with _lock:
        return conversation_id in _load(project_id)


def create(project_id: str, *, kind: str = "chat", run_id: str | None = None, title: str = "") -> dict:
    if kind not in KINDS:
        raise ConversationError("对话类型不对")
    with _lock:
        conversations = _load(project_id)
        conversation_id = uuid.uuid4().hex[:12]
        conversations[conversation_id] = _new_entry()
        if kind == "plugin":
            conversations[conversation_id].update(kind=kind, plugin=None)
        elif kind != "chat":
            conversations[conversation_id].update(kind=kind, run_id=run_id)
        title = title or (PLUGIN_TITLE if kind == "plugin" else "")
        if title:
            conversations[conversation_id]["title"] = title
        _write(project_id, conversations)
        return _view(project_id, conversation_id, conversations[conversation_id])


def entry(project_id: str, conversation_id: str | None) -> dict | None:
    """索引里这条对话的条目（副本）；不存在时 None。"""
    if not isinstance(conversation_id, str) or not _ID_PATTERN.match(conversation_id):
        return None
    with _lock:
        found = _load(project_id).get(conversation_id)
        return dict(found) if found is not None else None


def kind_of(project_id: str, conversation_id: str | None) -> str:
    return ((entry(project_id, conversation_id) or {}).get("kind")) or "chat"


def bind_plugin(project_id: str, conversation_id: str, name: str, label: str = "") -> dict | None:
    """插件对话第一次写出草稿时绑定包名；没手工改过标题的改成草稿的 label。已绑定的不换，返回 None。"""
    with _lock:
        conversations = _load(project_id)
        found = conversations.get(conversation_id)
        if found is None or found.get("kind") != "plugin" or found.get("plugin"):
            return None
        found["plugin"] = name
        if not found.get("title_manual"):
            found["title"] = (label or name)[:TITLE_MAX]
        _write(project_id, conversations)
        return _view(project_id, conversation_id, found)


def sync_plugin_title(project_id: str, name: str, label: str) -> list[str]:
    """草稿改了名字（label）：绑定它、没手工改过标题的插件对话跟着改名。返回改了标题的对话。"""
    title = (label or "").strip()[:TITLE_MAX]
    if not title:
        return []
    changed = []
    with _lock:
        conversations = _load(project_id)
        for conversation_id, entry in conversations.items():
            matching_plugin = entry.get('kind') == 'plugin' and entry.get('plugin') == name
            if (matching_plugin and not entry.get('title_manual') and entry.get('title') != title):
                entry["title"] = title
                changed.append(conversation_id)
        if changed:
            _write(project_id, conversations)
    return changed


def plugin_conversation(project_id: str, name: str) -> str | None:
    """绑定这份草稿的插件对话（最近更新的那条）；没有时 None。"""
    with _lock:
        views = _sorted_views(project_id, _load(project_id))
    return next((view["id"] for view in views if view["kind"] == "plugin" and view["plugin"] == name), None)


def rename(project_id: str, conversation_id: str, title: str) -> dict:
    title = " ".join((title or "").split())
    if not 1 <= len(title) <= TITLE_MAX:
        raise ConversationError(f"会话名称须为 1–{TITLE_MAX} 个字符")
    with _lock:
        conversations = _load(project_id)
        entry = conversations.get(conversation_id)
        if entry is None:
            raise ConversationError("会话不存在或已删除", 404)
        entry["title"] = title
        entry["title_manual"] = True
        _write(project_id, conversations)
        return _view(project_id, conversation_id, entry)


def note_message(project_id: str, conversation_id: str, text: str) -> None:
    """首条用户消息落定自动标题；已有标题（含手动命名）不覆盖。插件对话建时的「新插件」只是占位，
    没绑草稿前照样换成首条消息（不然几条新对话都叫「新插件」，只能靠时间区分）；绑了草稿后标题是插件名。"""
    with _lock:
        conversations = _load(project_id)
        entry = conversations.get(conversation_id)
        placeholder = (entry is not None and entry.get("kind") == "plugin" and not entry.get("plugin")
                       and not entry.get("title_manual") and entry.get("title") == PLUGIN_TITLE)
        if entry is None or (entry.get("title") and not placeholder):
            return
        title = auto_title(text)
        if not title:
            return
        entry["title"] = title
        try:
            _write(project_id, conversations)
        except OSError:
            pass  # 标题只是展示信息，落盘失败不阻断发送


def delete(project_id: str, conversation_id: str) -> list[dict]:
    """删除会话的历史与续接点，返回剩余会话；删到一条不剩时补一条空会话。"""
    with _lock:
        conversations = _load(project_id)
        if conversation_id not in conversations:
            raise ConversationError("会话不存在或已删除", 404)
        del conversations[conversation_id]
        if not conversations:
            conversations[uuid.uuid4().hex[:12]] = _new_entry()
        # 先改索引再删文件：索引是存在性的依据，文件删到一半失败也不会让会话复活
        _write(project_id, conversations)
        _keep_usage(project_id, conversation_id)
        for path in (
            history_path(project_id, conversation_id),
            meta_path(project_id, conversation_id),
        ):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return _sorted_views(project_id, conversations)


def counted_usage(event: dict) -> dict | None:
    """事件计入用量统计的 token 数；不是用量事件时为 None。

    逐次记账的引擎每次模型调用发一条 model_usage；它的 result 带 usage_per_call，只算一轮、
    不再累加 token。其余引擎的 token 全在 result 里。
    """
    kind = event.get("type")
    if kind == "model_usage":
        return event.get("usage") or {}
    if kind == "result":
        return {} if event.get("usage_per_call") else event.get("usage") or {}
    return None


_KEPT_USAGE_FIELDS = ("type", "ts", "total_cost_usd", "usage", "usage_per_call")


def _keep_usage(project_id: str, conversation_id: str) -> None:
    """删除前留存用量事件（result 与 model_usage）：只含成本与 token、不含对话内容，

    用量统计（项目累计与运维按日聚合）不因删除会话而减少。
    """
    kept = []
    try:
        with open(history_path(project_id, conversation_id), encoding="utf-8") as f:
            for line in f:
                if '"result"' not in line and '"model_usage"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if counted_usage(event) is not None:
                    kept.append({key: event[key] for key in _KEPT_USAGE_FIELDS if key in event})
        if kept:
            with open(_deleted_usage_path(project_id), "a", encoding="utf-8") as f:
                for event in kept:
                    f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 用量留存是统计口径的补偿，失败不阻断删除


def load_deleted_usage(project_id: str) -> list[dict]:
    events = []
    try:
        for line in _deleted_usage_path(project_id).read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return events


def purge(project_id: str) -> None:
    """删除项目：清除全部会话的历史、续接点、索引与留存用量，不留可回放的对话。"""
    with _lock:
        for path in (history_path(project_id), meta_path(project_id)):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        shutil.rmtree(_project_dir(project_id), ignore_errors=True)


def clear_all_resume_tokens(project_id: str) -> None:
    """全部会话的续接点一并作废（切换引擎）；直接按文件清，不依赖索引。"""
    paths = [meta_path(project_id)]
    directory = _project_dir(project_id)
    if directory.is_dir():
        paths += list(directory.glob("*.meta.json"))
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
