"""openJiuwen DeepAgent 引擎：进程内实例，无子进程（方案 Phase 2）。

与 Claude 引擎的形态差异（详见 docs/openjiuwen-engine-migration.md §3.2 与 §9 PoC 结论）：
- 进程内对象：空闲会话 ≈3MB / 活跃轮次 ≈12MB（Claude CLI 子进程 ~400MB）
- 逐轮驱动：send() 启动一个 turn 任务消费 Runner.run_agent_streaming 的 chunk 流，
  桥接为平台事件推入内部队列；events() 从队列产出
- 确认卡：ask_user / 审批 interaction 桥到 ctx.request_permission（与 Claude 引擎
  同一张前端卡），答案经 InteractiveInput 回填后续跑
- resume = 框架 checkpoint 续接：会话状态（含工具调用/结果、思考的完整上下文）
  落 DATA_DIR 下的 SQLite，回收、重启后凭续接 token 由 Runner 恢复；无可用存档时
  （首次切到本引擎、显式关闭过会话、上一轮停在确认卡上）退回历史回放——
  把事件历史里的问答文本注水 create_new_context_engine，历史里有压缩摘要时从摘要接续
- 上下文压缩：ContextProcessorRail 挂三个压缩器，窗口与触发比例按配置页 / .env
  推算（model_settings.jiuwen_effective_context）；上下文用量与压缩以 context_usage /
  context_compacted 事件呈现，与稳定引擎同一套前端展示
- 目录分层：DeepAgentConfig.cwd = 项目 git 工作区（文件/Shell 工具的根），
  workspace = DATA_DIR/jiuwen/<pid>（框架私有工件区），互不污染；子代理工件区
  再下沉到 workspace/sub_agents（必须与主 agent 分开，见 _general_purpose_spec）
- hook：只执行 PreToolUse 守卫（jiuwen_assets.ClaudeHooksRail）；阶段提示、统一下一步与
  包的提示规则由宿主注入（session_host/injection.Injector，两个引擎
  同一份），每条消息送达模型时拼在 query 前面

同步 task_tool 的子代理执行步骤由 jiuwen_progress.py 通过 Rail 回调送回主事件队列；
成本无单价来源，只报 tokens：每次模型调用发 model_usage 逐次记账，result 只给单轮合计。
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import importlib.util
import json
import logging
import re
import time
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ... import config
from ...governance.telemetry import redact_endpoints
from ..session_host import injection
from . import project_guard
from .base import FRIENDLY_ERROR, EngineContext, ObservableEngine, config_error_for, result_fingerprint, safe_json
from .jiuwen_progress import JiuwenProgressTracker, build_progress_rail, progress_scope

JIUWEN_AVAILABLE = importlib.util.find_spec("openjiuwen") is not None

UNAVAILABLE_MESSAGE = "openjiuwen 未安装（需 Python 3.11+ 镜像），无法启动 Jiuwen 引擎会话"
UNCONFIGURED_MESSAGE = (
    "Jiuwen 引擎未配置模型。请管理员在「配置中心 → 模型接入 → OpenAI 兼容（Jiuwen 引擎）」"
    "填写网关地址、API Key 与模型名。"
)

# jiuwen 工具名 → 前端已知的工具语义名（TOOL_VERBS 映射所依赖）；
# 参数键（file_path/content/command/description）两边一致，无需转换
_TOOL_NAME_MAP = {
    "read_file": "Read",
    "write_file": "Write",
    "edit_file": "Edit",
    "bash": "Bash",
    "powershell": "Bash",
    "list_files": "Glob",
    "glob": "Glob",
    "grep": "Grep",
    "task_tool": "Task",
    "todo": "TodoWrite",
    "web_search": "WebSearch",
    "web_fetch": "WebFetch",
}

# 历史回放的上下文预算（字符）：从最近往前取，避免超长历史撑爆上下文。
# 连接时按模型窗口的四分之一折算（中文约一字一 token，取保守口径）；
# 超过压缩触发点的部分在首次请求前会被压缩器压掉，预算只防极端长的历史
_REPLAY_CHAR_BUDGET = 24_000
_REPLAY_WINDOW_SHARE = 0.25

# 摘要覆盖此前全部对话的压缩器：续接时用最近一次的摘要代替压缩前的历史。
# CurrentRoundCompressor 只压当轮的工具往返，摘要不覆盖之前的对话，不用于续接
_PREFIX_COMPRESSORS = frozenset({"DialogueCompressor", "RoundLevelCompressor"})
_COMPRESSORS = _PREFIX_COMPRESSORS | {"CurrentRoundCompressor"}
_RUNNER_STARTED = False
_RUNNER_LOCK: asyncio.Lock | None = None
# 硬终止时等 agent 停下的上限：调用方整体只给 KILL_TIMEOUT_SECONDS，还要留时间取消轮任务
_ABORT_TIMEOUT_SECONDS = 2.0
# 提问前等已入队事件处理完的上限（_drain_events）
DRAIN_TIMEOUT_SECONDS = 2.0
# SDK 在步数用完、外层轮数用完或连续没有进展时收口：不是故障，但这一轮可能没做完
ROUND_LIMIT_NOTICE = "这一轮已达到执行上限（步数用完或连续没有进展），任务可能还没做完。可以发送“继续”接着做。"


def shadow_dir(project_id: str) -> Path:
    """框架私有工件区（见模块文档「目录分层」）；删除项目时随之清除。"""
    return Path(config.DATA_DIR) / "jiuwen" / project_id


def model_config(owner: str = "") -> dict:
    """Jiuwen 引擎的 OpenAI 兼容模型配置：UI 配置优先，env 兜底。

    owner 非空时 Key 换成该用户的个人 Key，网关地址 / 模型个人未填则沿用上述结果；
    个人配置读取失败直接抛错，不回落到管理员 Key。

    context 为生效的上下文窗口、最大输出与压缩触发比例，一并计入配置指纹：
    改了上下文参数，空闲会话同样按新配置重建。个人配置不含上下文参数，
    与稳定引擎一样沿用管理员配置。
    """
    from .. import model_settings

    cfg = {
        "base_url": config.JIUWEN_BASE_URL,
        "api_key": config.JIUWEN_API_KEY,
        "model": config.JIUWEN_MODEL,
    }
    try:
        ui = model_settings.jiuwen_config()
        for key in cfg:
            if ui.get(key):
                cfg[key] = ui[key]
    except Exception:
        pass
    if owner:
        from .. import personal_model_settings

        personal = personal_model_settings.resolve(owner, "jiuwen")
        cfg = {
            "base_url": personal["base_url"] or cfg["base_url"],
            "api_key": personal["api_key"],
            "model": personal["model"] or cfg["model"],
        }
    cfg["context"] = model_settings.jiuwen_effective_context()
    # 思考开关计入配置指纹：管理员改了，会话在下一条消息前按新配置重建
    cfg["thinking"] = model_settings.thinking_enabled()
    cfg["api_mode"] = config.JIUWEN_API_MODE
    return cfg


def _create_model(cfg: dict, extra_body: dict | None = None):
    """协议属于 SDK 客户端配置，不能作为请求 extras 发给模型网关。"""
    from openjiuwen.core.foundation.llm import init_model
    from openjiuwen.core.foundation.llm.schema.config import LLMApiMode

    from .jiuwen_stream import preserve_tool_call_fragments

    context = cfg["context"]
    model = init_model(
        provider="OpenAI",
        model_name=cfg["model"],
        api_key=cfg["api_key"],
        api_base=cfg["base_url"],
        max_tokens=context["max_output_tokens"],
        context_window=context["max_context_tokens"],
        timeout=300.0,
        **({"extra_body": extra_body} if extra_body else {}),
    )
    model.model_client_config.api_mode = LLMApiMode(cfg.get("api_mode", "chat_completions"))
    preserve_tool_call_fragments(model)
    return model


def _fingerprint(cfg: dict) -> str:
    return hashlib.sha256(
        json.dumps(cfg, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


def _checkpoint_db_path() -> Path:
    return Path(config.DATA_DIR) / "jiuwen" / "checkpoints.db"


async def _ensure_runner_started(log_error: Callable[[str, str], None]) -> None:
    global _RUNNER_STARTED, _RUNNER_LOCK
    if _RUNNER_LOCK is None:
        _RUNNER_LOCK = asyncio.Lock()
    async with _RUNNER_LOCK:
        if _RUNNER_STARTED:
            return
        from openjiuwen.core.runner import Runner
        from openjiuwen.core.runner.runner_config import (
            get_runner_config,
            set_runner_config,
        )
        from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig

        # 默认的内存 checkpointer 随进程消失；改为持久化，Runner.start 据此装配
        checkpointer = CheckpointerConfig(
            type="persistence",
            conf={"db_type": "sqlite", "db_path": str(_checkpoint_db_path())},
        )
        set_runner_config(
            get_runner_config().model_copy(update={"checkpointer_config": checkpointer})
        )
        try:
            await Runner.start()
        except Exception as exc:
            # 持久化存档装配失败（如缺 aiosqlite）：退回内存版，续接降级为历史回放，不阻断会话
            log_error("checkpoint", redact_endpoints(f"持久化存档不可用，已退回内存存档：{exc}"))
            set_runner_config(
                get_runner_config().model_copy(update={"checkpointer_config": None})
            )
            await Runner.start()
        _RUNNER_STARTED = True


# 系统提示词与命令/守卫由资产装载器提供（jiuwen_assets.py，Phase 3：
# workspace-rules + 命令索引 + 运行时适配注记；单一资产事实源）


class _ChunkBridge:
    """openjiuwen chunk 流 → 平台事件（契约见 engines/base.py 模块文档）。

    按进度 Rail 携带的原生调用 id 配对（主引擎并行执行同一条消息里的调用）；
    chunk 没有 id 时退回 FIFO 配对（只有串行执行时才准）。

    子代理的 chunk 留在 task_tool 内部不进主流，这里的上下文用量与压缩都属于主 agent。
    """

    def __init__(self):
        self._text: list[str] = []
        self._thinking: list[str] = []
        self._open_calls: deque[str] = deque()
        # 最近一次模型调用占用的上下文，随下一条 assistant_message 带出
        self._context_tokens: int | None = None
        # SDK 判定这一轮失败时给的原因；空 = 没有失败
        self.failure = ""
        # SDK 在执行上限处收口时给的原因；空 = 没有触顶
        self.round_limit = ""

    @staticmethod
    def _payload_text(payload: Any) -> str:
        if isinstance(payload, str):
            return payload
        if isinstance(payload, dict):
            return str(payload.get("content") or payload.get("output") or "")
        return str(getattr(payload, "content", "") or "")

    def _flush_blocks(self, extra: list[dict] | None = None) -> list[dict]:
        blocks: list[dict] = []
        thinking = "".join(self._thinking).strip()
        if thinking:
            blocks.append({"kind": "thinking", "text": thinking})
        text = "".join(self._text).strip()
        if text:
            blocks.append({"kind": "text", "text": text})
        self._text.clear()
        self._thinking.clear()
        blocks.extend(extra or [])
        if not blocks:
            return []
        event = {
            "type": "assistant_message",
            "blocks": blocks,
            "model": None,
            "subagent": False,
        }
        if self._context_tokens:
            event["context_tokens"] = self._context_tokens
            self._context_tokens = None
        return [event]

    def _note_context_usage(self, ctype: str, payload: Any) -> None:
        """context.usage 给出发给模型的上下文（服务端未报时为本地估算）；
        llm_usage 随后给出服务端实报的输入与输出，口径与稳定引擎一致（输入 + 输出）。"""
        if not isinstance(payload, dict):
            return
        if ctype == "context.usage":
            window = payload.get("context_window") or {}
            tokens = window.get("input_tokens") or window.get("local_estimated_input_tokens")
        else:
            usage = payload.get("usage_metadata") or {}
            tokens = usage.get("input_tokens") or 0
            if tokens:
                tokens += usage.get("output_tokens") or 0
        if isinstance(tokens, int) and tokens > 0:
            self._context_tokens = tokens

    def _compaction_events(self, payload: Any) -> list[dict]:
        """压缩器完成一次压缩 → context_compacted；前缀压缩器的摘要随事件落盘，供续接回放。"""
        if not isinstance(payload, dict) or payload.get("status") != "completed":
            return []
        processor = payload.get("processor") or ""
        if processor not in _COMPRESSORS:
            return []
        before = payload.get("before") or {}
        after = payload.get("after") or {}
        event = {
            "type": "context_compacted",
            "trigger": "auto",
            "pre_tokens": before.get("tokens") or None,
            "post_tokens": after.get("tokens") or None,
        }
        if processor in _PREFIX_COMPRESSORS and payload.get("compact_summary"):
            event["summary"] = payload["compact_summary"]
        events = self._flush_blocks()
        self._context_tokens = None  # 压缩前的用量已过时，以 post_tokens 为准
        return events + [event]

    def feed(self, chunk: Any) -> tuple[list[dict], tuple[str, Any] | None]:
        """返回 (平台事件列表, 待回填 interaction 或 None)。"""
        ctype = getattr(chunk, "type", "")
        payload = getattr(chunk, "payload", None)

        if ctype == "llm_output":
            text = self._payload_text(payload)
            if not text:
                return [], None
            self._text.append(text)
            return [{"type": "stream_delta", "kind": "text", "text": text}], None

        if ctype == "llm_reasoning":
            text = self._payload_text(payload)
            if not text:
                return [], None
            self._thinking.append(text)
            return [{"type": "stream_delta", "kind": "thinking", "text": text}], None

        if ctype == "tool_call":
            raw_name = ""
            args: Any = {}
            if isinstance(payload, dict):
                raw_name = str(payload.get("tool_name") or "")
                args = payload.get("tool_args")
            native_id = payload.get("tool_use_id") if isinstance(payload, dict) else None
            call_id = str(native_id or uuid.uuid4().hex[:12])
            self._open_calls.append(call_id)
            tool_block = {
                "kind": "tool_use",
                "tool": _TOOL_NAME_MAP.get(raw_name, raw_name or "tool"),
                "input": safe_json(args if isinstance(args, dict) else {"input": args}),
                "tool_use_id": call_id,
            }
            return self._flush_blocks([tool_block]), None

        if ctype == "tool_result":
            native_id = payload.get("tool_use_id") if isinstance(payload, dict) else None
            if native_id:
                call_id = str(native_id)
                if call_id in self._open_calls:
                    self._open_calls.remove(call_id)
            else:
                call_id = self._open_calls.popleft() if self._open_calls else ""
            excerpt = ""
            is_error = False
            fingerprint = None
            if isinstance(payload, dict):
                fingerprint = result_fingerprint(payload.get("tool_result"))
                excerpt = str(payload.get("tool_result") or "")
                is_error = bool(payload.get("is_error"))
            excerpt = excerpt.strip()
            if len(excerpt) > 400:
                excerpt = excerpt[:400] + "…"
            return [
                {
                    "type": "tool_results",
                    "blocks": [
                        {
                            "kind": "tool_result",
                            "tool_use_id": call_id,
                            "is_error": is_error,
                            "excerpt": excerpt,
                            "result_fingerprint": fingerprint,
                        }
                    ],
                }
            ], None

        if ctype == "__interaction__":
            if isinstance(payload, dict):
                iid = payload.get("interaction_id", "unknown")
                request = payload
            else:
                iid = getattr(payload, "id", "unknown")
                request = getattr(payload, "value", payload)
            return self._flush_blocks(), (str(iid), request)

        if ctype in ("context.usage", "llm_usage"):
            self._note_context_usage(ctype, payload)
            return [], None

        if ctype == "context.compression_state":
            return self._compaction_events(payload), None

        if ctype == "answer" and isinstance(payload, dict) and payload.get("stop_reason") == TRUNCATED_STOP_REASON:
            # 主 agent 截断兜底结束（见 _truncation_rail）：answer 平时不展示，这里要让用户知道这一步没产出；
            # 截断前流出的残片（如只有一个字）不留
            self._text[:] = [TRUNCATION_USER_TEXT]
            return self._flush_blocks(), None

        if ctype == "answer" and isinstance(payload, dict):
            # SDK 把失败和执行上限都收成一条 answer，流照常结束、不抛异常，靠字段区分：
            # - 模型调用失败、轮次超时：error 有值（模型失败时 result_type 是空串）；
            # - 用户停止：error 为 aborted，由取消路径收尾，这里不管；
            # - 步数、外层轮数用完或连续没有进展：result_type 为 error 但没有 error 字段
            error = str(payload.get("error") or "")
            if error and error != "aborted":
                self.failure = str(payload.get("output") or error)
            elif not error and payload.get("result_type") == "error":
                self.round_limit = str(payload.get("stop_reason") or payload.get("output") or "")
                events = self._flush_blocks()
                self._text.append(ROUND_LIMIT_NOTICE)
                return events + self._flush_blocks(), None
            return [], None

        # answer 是 llm_output 的汇总（避免重复）；其余运行时噪音一律忽略
        return [], None

    def finish(self) -> list[dict]:
        return self._flush_blocks()


def _general_purpose_spec(
    model: Any, system_prompt: str, rails: list, workspace_root: Path, sys_operation: Any
):
    """自带的 general-purpose 子代理 spec（必须与主 agent 的 workspace 根分开）。

    openjiuwen 的 ``add_general_purpose_agent=True`` 会注入一个把**父 agent 的
    workspace 原样带上**的子代理 spec，父子共用同一个 workspace 根时子代理会在
    首个模型调用之前永久挂住（父 agent 停在 task_tool 的子流迭代上，子代理一个
    Rail 回调都发不出）。这里显式提供同名 spec 抢在注入之前，并给子代理独立的
    工件目录；spec 的 sys_operation 只在 workspace 同时给出时才被采纳，必须一起
    传，否则子代理会自建 LOCAL sysop、丢掉沙箱三根。

    这里给的只是初值，真正生效的是每次派发时 _bind_subagent_workspace_rotation
    换上的按派遣命名的目录。
    """
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from openjiuwen.harness.prompts.tools.task_tool import GENERAL_PURPOSE_AGENT_DESC
    from openjiuwen.harness.schema.config import SubAgentConfig
    from openjiuwen.harness.workspace.workspace import Workspace

    return SubAgentConfig(
        agent_card=AgentCard(
            name="general-purpose",
            description=GENERAL_PURPOSE_AGENT_DESC["cn"],
        ),
        system_prompt=system_prompt,
        model=model,
        rails=list(rails),
        workspace=Workspace(root_path=str(workspace_root), language="cn"),
        sys_operation=sys_operation,
        restrict_to_work_dir=False,
    )


# 子代理的 agent 文件第一行写这句，派发时这个子代理关闭思考（只跑脚本、对清单的机械型子任务）。
# 用 HTML 注释不用 frontmatter：`.claude/agents/*.md` 带 frontmatter 会被稳定引擎当成自定义子代理
QUIET_MARKER = "<!-- onto: thinking=off -->"
_AGENT_FILE = re.compile(r"\.claude/agents/([A-Za-z0-9_.-]+\.md)")
# 这次派发的任务说明：TaskTool 派发入口记下，create_subagent（拿不到说明）据此挑模型。
# 并行派发时每个工具调用在各自的 asyncio 任务里跑，ContextVar 互不串
_DISPATCH_BRIEF: contextvars.ContextVar[str] = contextvars.ContextVar("onto_jiuwen_dispatch_brief", default="")
_brief_capture_installed = False


def quiet_dispatch(brief: str, cwd: Path) -> bool:
    """任务说明开头引用的 agent 文件第一行是 QUIET_MARKER → 这次派发关闭思考。"""
    head = "\n".join(str(brief or "").splitlines()[:3])
    match = _AGENT_FILE.search(head)
    if not match:
        return False
    try:
        with (Path(cwd) / ".claude" / "agents" / match.group(1)).open(encoding="utf-8") as handle:
            return handle.readline().strip() == QUIET_MARKER
    except OSError:
        return False


def _json_body(raw: Any, name: str) -> dict | None:
    """配置里的 JSON 对象；空、写错或不是对象 = None（写错时记一条警告）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        body = json.loads(text)
    except ValueError:
        logging.getLogger(__name__).warning("%s 不是 JSON，按没配处理", name)
        return None
    return body if isinstance(body, dict) and body else None


def call_extra_body(thinking: bool = True) -> dict | None:
    """每次调用附带的请求参数。思考关（SY-19，默认）= 和关思考的子任务一样（`quiet_extra_body`）；
    思考开 = ONTO_WEB_JIUWEN_EXTRA_BODY（默认给思考封顶，一次调用不会再思考到输出上限）。"""
    base = _json_body(config.JIUWEN_EXTRA_BODY, "ONTO_WEB_JIUWEN_EXTRA_BODY")
    if thinking:
        return base
    return quiet_extra_body() or base


def quiet_extra_body() -> dict | None:
    """关闭思考时附带的请求参数（ONTO_WEB_JIUWEN_QUIET_EXTRA_BODY 叠在 ONTO_WEB_JIUWEN_EXTRA_BODY 上）；没配 = 不关。"""
    quiet = _json_body(config.JIUWEN_QUIET_EXTRA_BODY, "ONTO_WEB_JIUWEN_QUIET_EXTRA_BODY")
    base = _json_body(config.JIUWEN_EXTRA_BODY, "ONTO_WEB_JIUWEN_EXTRA_BODY")
    return {**(base or {}), **quiet} if quiet else None


def _install_dispatch_brief_capture() -> None:
    """包一层 TaskTool 的派发入口，记下这次的任务说明。幂等。"""
    global _brief_capture_installed
    if _brief_capture_installed:
        return
    from openjiuwen.harness.tools.subagent.task_tool import TaskTool

    def brief_of(inputs: Any) -> str:
        getter = getattr(inputs, "get", None)
        return str(getter("task_description") or "") if callable(getter) else ""

    original_invoke, original_stream = TaskTool.invoke, TaskTool.stream

    def scoped(inputs):
        brief = brief_of(inputs)
        if not brief or not isinstance(inputs, dict) or brief.startswith(project_guard.SCOPE_NOTE):
            return inputs
        return {**inputs, "task_description": project_guard.turn_scope.get() + "\n" + brief}

    async def invoke(self, inputs, **kwargs):
        _DISPATCH_BRIEF.set(brief_of(inputs))
        return await original_invoke(self, scoped(inputs), **kwargs)

    async def stream(self, inputs, **kwargs):
        _DISPATCH_BRIEF.set(brief_of(inputs))
        async for item in original_stream(self, scoped(inputs), **kwargs):
            yield item

    invoke.__wrapped__ = original_invoke  # type: ignore[attr-defined]
    stream.__wrapped__ = original_stream  # type: ignore[attr-defined]
    TaskTool.invoke, TaskTool.stream = invoke, stream
    _brief_capture_installed = True


def _bind_subagent_workspace_rotation(agent: Any, spec: Any, root: Path, *, quiet_model: Any = None,
                                      cwd: Path | None = None) -> None:
    """每次派发都给子代理一个独立工件目录（不能复用同一个根）。

    openjiuwen 的文件锁按"目标路径哈希"建 SQLite 锁库，而租约释放后进程内的
    锁并不会立刻放掉。两次派发若共用同一个 workspace 根，第二个子代理写同名
    脚手架文件（sub_agents/memory/.workspace 等）会卡满 ``write_file`` 的 300 秒
    lock_timeout 再失败——界面上就是子任务卡一直停在"已启动，等待子代理反馈"。

    ``create_subagent`` 是所有派发路径的唯一汇聚点（SDK 自己的 observability
    也挂在这里），派发前把 spec 的 workspace 换成按 subsession 命名的目录即可。
    赋值与调用之间没有 await，并发派发也不会互相串台；spec.workspace 必须保持
    非空，否则 SDK 不采纳我们的 sys_operation（沙箱三根会丢）。

    给了 quiet_model 时同一处顺带挑模型：任务说明引用的 agent 文件标了不思考就用它，否则用原模型。
    """
    from openjiuwen.harness.workspace.workspace import Workspace

    original = agent.create_subagent
    default_model = spec.model

    def create_subagent(subagent_type: str, subsession_id: str, *args: Any, **kwargs: Any):
        spec.workspace = Workspace(
            root_path=str(root / str(subsession_id)), language="cn"
        )
        if quiet_model is not None and cwd is not None:
            spec.model = quiet_model if quiet_dispatch(_DISPATCH_BRIEF.get(), cwd) else default_model
        return original(subagent_type, subsession_id, *args, **kwargs)

    agent.create_subagent = create_subagent


def _context_processor_rail(trigger_ratio: float):
    """上下文压缩 Rail：只挂三个压缩器，上下文达到「窗口 × trigger_ratio」时压缩。

    不用 SDK 预设链：预设里的 MessageSummaryOffloader 会把大的工具结果换成摘要（模型要原文
    只能重跑工具），SessionMemoryCompressor 默认关闭。Rail 在 init 时绑定所属 agent，
    主 agent 与子代理各用一个实例，不能共用。
    """
    from openjiuwen.core.context_engine.processor import forked
    from openjiuwen.harness.rails.context_engineer import ContextProcessorRail

    # 用 forked 版压缩器顶替同名的旧实现；preset=False 时 Rail 不会替我们注册
    forked.activate()
    return ContextProcessorRail(
        preset=False,
        processors=[
            (
                "DialogueCompressor",
                forked.DialogueCompressorConfig(trigger_context_ratio=trigger_ratio),
            ),
            (
                "CurrentRoundCompressor",
                forked.CurrentRoundCompressorConfig(trigger_context_ratio=trigger_ratio),
            ),
            (
                "RoundLevelCompressor",
                forked.RoundLevelCompressorConfig(trigger_context_ratio=trigger_ratio),
            ),
        ],
    )


def _cache_tokens(ctx: Any) -> int:
    """这次调用的缓存命中数（框架按 OpenAI 的 prompt_tokens_details.cached_tokens 等写法解析好的）。"""
    response = getattr(getattr(ctx, "inputs", None), "response", None)
    usage = getattr(response, "usage", None) or getattr(response, "usage_metadata", None)
    for key in ("cache_tokens", "cache_read_tokens"):
        value = getattr(usage, key, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return int(value)
    return 0


def _call_usage_rail(on_call_usage: Callable[[int, int, int], None], on_activity: Callable[[], None] | None = None):
    """在 TokenTrackingRail 的累计之外，每次模型调用返回后把这次的（输入, 输出, 缓存命中）交给回调。

    输入是 OpenAI 口径的 prompt_tokens，含缓存命中部分；拆成 Anthropic 口径由回调做。

    项目用量按这些逐次增量记账：长命令跑的过程中数字就会增长，打断超时、会话回收、进程重启
    也只丢在飞的那一次调用。子代理 spec 沿用同一个实例（没有 fork_for_agent），一并计入。
    on_activity：每次模型调用开始时调，引擎据此判断一轮有没有挂住。
    """
    from openjiuwen.harness.cli.rails import TokenTrackingRail

    class CallUsageRail(TokenTrackingRail):
        total_cache_tokens = 0

        async def before_model_call(self, ctx: Any) -> None:
            if on_activity is not None:
                on_activity()
            parent = getattr(super(), "before_model_call", None)
            if parent is not None:
                await parent(ctx)

        async def after_model_call(self, ctx: Any) -> None:
            input_before, output_before = self.total_input_tokens, self.total_output_tokens
            await super().after_model_call(ctx)
            input_tokens = self.total_input_tokens - input_before
            output_tokens = self.total_output_tokens - output_before
            if input_tokens or output_tokens:
                cached = min(_cache_tokens(ctx), input_tokens)
                self.total_cache_tokens += cached
                on_call_usage(input_tokens, output_tokens, cached)

    return CallUsageRail()


# 输出被长度截断、又没调工具、正文几乎为空：思考把 max_tokens 用光了（内测引擎实测一次空等约 8 分钟，
# 子代理只回一个字）。框架把这种回复当正常完成，这里先带提示续一次，连续两次就按失败结束
_TRUNCATED_FINISH = frozenset({"length", "max_tokens"})
_TRUNCATED_TEXT_MAX = 80
_TRUNCATION_STATE = "_onto_truncation"
TRUNCATED_STOP_REASON = "OutputTruncated"
TRUNCATION_NUDGE = "上一次输出因长度截断、思考过长，请直接调用工具写结果，不要再长篇推理。"
TRUNCATION_FAILURE = (
    "连续两次模型输出都因长度截断（思考过长）而没有产出结果，已按失败结束。"
    "请缩小这次任务的范围后重新派发，或直接完成。"
)
TRUNCATION_USER_TEXT = "这一步模型的输出被截断（思考过长），没有产出结果。可以发「继续」让助手接着做。"


def is_truncated_empty(response: Any) -> bool:
    finish = str(getattr(response, "finish_reason", "") or "").strip().lower()
    if finish not in _TRUNCATED_FINISH or getattr(response, "tool_calls", None):
        return False
    content = getattr(response, "content", "")
    text = content if isinstance(content, str) else str(content or "")
    return len(text.strip()) < _TRUNCATED_TEXT_MAX


def _truncation_rail():
    """截断兜底 Rail。主 agent 与子代理共用一个实例（同 _call_usage_rail），计数放在每次调用
    自己的 ctx.extra 里；只数连续的截断，中间有一次正常回复就清零。"""
    from openjiuwen.core.foundation.llm import UserMessage
    from openjiuwen.harness.rails.base import DeepAgentRail

    class TruncationRail(DeepAgentRail):
        async def before_model_call(self, ctx: Any) -> None:
            state = ctx.extra.get(_TRUNCATION_STATE)
            if not state or not state.get("nudge"):
                return
            state["nudge"] = False
            # 截断的那条回复已经进了上下文，提示要排在它后面，只能等下一次调用前加
            model_context = getattr(ctx.inputs, "model_context", None) or ctx.context
            await model_context.add_messages(UserMessage(content=TRUNCATION_NUDGE))

        async def after_model_call(self, ctx: Any) -> None:
            if not is_truncated_empty(getattr(ctx.inputs, "response", None)):
                ctx.extra.pop(_TRUNCATION_STATE, None)
                return
            state = ctx.extra.setdefault(_TRUNCATION_STATE, {"count": 0, "nudge": False})
            state["count"] += 1
            if state["count"] == 1:
                logging.getLogger(__name__).warning("模型输出因长度截断且没有产出，带提示续一次")
                state["nudge"] = True
                ctx.request_model_continue()
                return
            logging.getLogger(__name__).warning("模型输出连续两次因长度截断且没有产出，按失败结束")
            # 子代理：task_tool 见 result_type=error 抛错，主 agent 拿到的是失败的工具结果
            ctx.request_force_finish(
                {"output": TRUNCATION_FAILURE, "result_type": "error", "stop_reason": TRUNCATED_STOP_REASON}
            )

    return TruncationRail()


# 插话（契约 EC-10 delivery=steer）：一轮进行中用户发来的文字，主 agent 下次调模型前插进上下文
STEER_NOTE = (
    "<system-reminder>\n用户在你工作时发来一条新消息：\n{text}\n\n"
    "这条消息是在这一轮进行中送到的，不是新的一轮：继续这一轮的工作，同时处理这条消息。\n</system-reminder>"
)


def _steer_rail(take: Callable[[], list], delivered: Callable[[list], Any]):
    """插话 Rail：只挂在主 agent 上（子代理的 rails 不含它，回调里再按子代理上下文挡一次），
    每次调模型前把积压的插话加进主 agent 的上下文，随存档落盘。"""
    from openjiuwen.core.foundation.llm import UserMessage
    from openjiuwen.harness.rails.base import DeepAgentRail

    from .jiuwen_progress import in_subagent

    class SteerRail(DeepAgentRail):
        async def before_model_call(self, ctx: Any) -> None:
            if in_subagent():
                return
            items = take()
            if not items:
                return
            model_context = getattr(ctx.inputs, "model_context", None) or ctx.context
            for _message_id, text in items:
                await model_context.add_messages(UserMessage(content=STEER_NOTE.format(text=text)))
            await delivered([message_id for message_id, _ in items])

    return SteerRail()


def _req_get(request: Any, key: str, default: Any = None) -> Any:
    """interaction 请求兼容取值：runtime 可能给对象也可能给 dict。"""
    if isinstance(request, dict):
        return request.get(key, default)
    return getattr(request, key, default)


def _interaction_to_permission(request: Any) -> tuple[str, dict]:
    """interaction 请求 → 确认卡的 (tool_name, tool_input)。

    ask_user 的 questions 结构（question/header/options[].label/multiSelect）
    与前端 AskUserQuestion 卡的契约同形，直接透传。
    """
    tool_name = str(_req_get(request, "tool_name", "") or "")
    if tool_name == "ask_user":
        questions = _req_get(request, "questions")
        if not questions:
            # rail 只认规范的 questions 列表；模型传参不规范时（字符串化 JSON、
            # 单数 question、纯 query 文本）从 tool_args 里尽量恢复出卡片
            args = _req_get(request, "tool_args")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (ValueError, TypeError):
                    args = {}
            args = args if isinstance(args, dict) else {}
            raw_questions = args.get("questions")
            if isinstance(raw_questions, str):
                try:
                    raw_questions = json.loads(raw_questions)
                except (ValueError, TypeError):
                    raw_questions = None
            if isinstance(raw_questions, list) and raw_questions:
                questions = raw_questions
            elif args.get("question"):
                questions = [{
                    "question": str(args["question"]),
                    "options": args.get("options") or [],
                }]
            else:
                text = args.get("query") or args.get("prompt") or args.get("message") or ""
                questions = [{"question": str(text or "请确认"), "options": []}]
        if isinstance(questions, list):
            questions = [
                {**question, "options": [
                    {"label": option} if isinstance(option, str) else option
                    for option in question["options"]
                ]} if isinstance(question, dict) and isinstance(question.get("options"), list)
                else question
                for question in questions
            ]
        return "AskUserQuestion", {"questions": safe_json(questions)}
    args = _req_get(request, "tool_args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, TypeError):
            args = {"input": args}
    return tool_name or "tool", safe_json(args if isinstance(args, dict) else {})


def _fill_interactive_input(ii: Any, iid: str, request: Any, decision: dict) -> None:
    """中立决策 dict → InteractiveInput 回填。"""
    tool_name = str(_req_get(request, "tool_name", "") or "")
    if tool_name == "ask_user":
        answers = (decision.get("updated_input") or {}).get("answers") or {}
        questions = _req_get(request, "questions")
        if decision.get("behavior") != "allow":
            reason = decision.get("message") or "用户取消了该提问"
            if isinstance(questions, list) and questions:
                keys = [q.get("question") for q in questions if isinstance(q, dict)]
                ii.update(iid, {"answers": {
                    key: reason for key in keys if isinstance(key, str) and key
                } or {"__declined__": reason}})
            else:
                ii.update(iid, {"answer": reason})
            return
        if questions:
            filled = {}
            for q in questions:
                qtext = str(q.get("question", ""))
                filled[qtext] = str(
                    answers.get(qtext) or next(iter(answers.values()), "") or "确认"
                )
            ii.update(iid, {"answers": filled})
        else:
            ii.update(iid, {"answer": str(next(iter(answers.values()), "") or "确认")})
        return
    approved = decision.get("behavior") == "allow"
    ii.update(
        iid,
        {
            "approved": approved,
            "feedback": "" if approved else (decision.get("message") or "用户拒绝了该操作"),
            "auto_confirm": False,
        },
    )


def _history_to_messages(events: list[dict], char_budget: int = _REPLAY_CHAR_BUDGET):
    """平台事件历史 → 模型消息（历史回放续接的注水材料）。

    历史里有带摘要的压缩事件时从最近一次接续：摘要（压缩器生成的记忆块，原样作为用户消息）
    在前，其后是压缩所在那一轮起的对话；更早的对话已在摘要里，不再回放。
    """
    from openjiuwen.core.foundation.llm.schema.message import (
        AssistantMessage,
        UserMessage,
    )

    summary = ""
    start = 0
    for index, event in enumerate(events):
        if event.get("type") == "context_compacted" and event.get("summary"):
            summary, start = event["summary"], index
    # 压缩发生在该轮请求模型之前，该轮的用户消息在压缩器保留的尾部，从它开始回放
    while start > 0 and events[start].get("type") != "user_message":
        start -= 1

    pairs: list[tuple[str, str]] = []
    for event in events[start:]:
        etype = event.get("type")
        if etype == "user_message":
            # 宿主记下的发给模型的原文（附件说明、引用条目）优先，没有时用界面显示的原文
            text = (event.get("prompt") or event.get("text") or "").strip()
            if text:
                pairs.append(("user", text))
        elif etype == "assistant_message":
            texts = [
                b.get("text", "")
                for b in event.get("blocks", [])
                if b.get("kind") == "text"
            ]
            text = "\n".join(t for t in texts if t).strip()
            if text:
                # 相邻 assistant 段合并，保持 user/assistant 交替尽量干净
                if pairs and pairs[-1][0] == "assistant":
                    pairs[-1] = ("assistant", pairs[-1][1] + "\n" + text)
                else:
                    pairs.append(("assistant", text))
    # 尾部未获回复的用户消息不注水：它们即将作为 pending prompt 重发，
    # 注水会让模型看到两遍（也避免首轮被误标为"已续接"）
    while pairs and pairs[-1][0] == "user":
        pairs.pop()
    # 从最近往前收进预算；摘要总是保留，占用的预算先扣掉
    kept: list[tuple[str, str]] = []
    budget = char_budget - len(summary)
    for role, text in reversed(pairs):
        cost = len(text)
        if budget - cost < 0 and kept:
            break
        budget -= cost
        kept.append((role, text[:char_budget]))
    kept.reverse()
    if summary:
        kept.insert(0, ("user", summary))
    return [
        UserMessage(content=text) if role == "user" else AssistantMessage(content=text)
        for role, text in kept
    ]


# openjiuwen 自己的日志器（LogManager.get_logger 的类型名）：不经根日志器、自己写 stdout，
# 有的以 INFO 打出 api_base（ImageModalityProbe）。挂脱敏过滤器，不改包本身
_OPENJIUWEN_LOGGERS = (
    "common", "interface", "prompt_builder", "performance", "agent", "agent_builder", "auto_research", "candidates",
    "context_engine", "controller", "execution", "graph", "harness_providers", "llm", "mcp", "memory", "multi_agent",
    "operator", "probe", "prompt", "provision", "puct", "restore", "retrieval", "runner", "script", "server",
    "session", "store", "sys_operation", "team", "tool", "workflow",
)


def install_log_redaction() -> None:
    """给 openjiuwen 的日志器挂上地址、密钥脱敏（重复调用不重复挂）；进程内与 worker 子进程都调。"""
    from ...governance.telemetry import RedactingFilter

    names = set(_OPENJIUWEN_LOGGERS)
    try:
        from openjiuwen.core.common.logging.manager import LogManager

        names |= set(getattr(LogManager, "_loggers", {}) or {})
    except Exception:  # noqa: BLE001 - 取不到运行时登记的就按上面的名单
        pass
    for name in names:
        target = logging.getLogger(name)
        if not any(isinstance(item, RedactingFilter) for item in target.filters):
            target.addFilter(RedactingFilter())


class JiuwenEngine(ObservableEngine):
    """openjiuwen DeepAgent 引擎实现（AgentEngine 协议）。"""

    name = "jiuwen"
    UNAVAILABLE_MESSAGE = UNAVAILABLE_MESSAGE

    def __init__(self, ctx: EngineContext):
        install_log_redaction()
        self._ctx = ctx
        self.source_note = None
        self.client: Any = None  # DeepAgent 实例（协议观察点：None = 未连接）
        self.resume_attempted = False
        self._queue: asyncio.Queue = asyncio.Queue()
        self._readers = 0  # 正在读 events() 的会话宿主数（_drain_events 没人读时不等）
        self._turn_task: asyncio.Task | None = None
        # 插话（用户原文）：(message_id, 原文)。主 agent 下次调模型前插进去；本轮结束时还没插的拿来开下一轮
        self._steers: list[tuple[str, str]] = []
        # 这一轮消耗的消息（开这一轮的那条 + 插进来的），随 result 报给会话层
        self._turn_ids: list[str] = []
        # 宿主注入（session_host.injection.Injector，方案 B4）：宿主经 ctx 给，单测直接构造时自建
        self._injector = ctx.injector or injection.Injector(ctx.cwd, ctx.conversation_id)
        # 上下文引擎与流式运行都按这个 id 寻址：每条会话一个，default 沿用单会话时期的值
        self._sid = f"onto-{ctx.project_id}"
        if ctx.conversation_id != "default":
            self._sid += f"-{ctx.conversation_id}"
        # 续接 token：本引擎每轮正常收尾后写下，表示 checkpoint 可用于续接
        self._resume_token = f"jiuwen:{self._sid}"
        from .jiuwen_assets import JiuwenAssetLoader

        # 读项目 .claude 指向的装配目录（方案 D6）：命令、规则、守卫都按本项目锁定的版本
        self._loader = (
            JiuwenAssetLoader(dotclaude=ctx.assembly_dir) if ctx.assembly_dir is not None
            else JiuwenAssetLoader.for_workspace(ctx.cwd)
        )
        self._fingerprint = ""
        self._tracker: Any = None
        self._closed = False
        self._progress_tracker: JiuwenProgressTracker | None = None
        # 上下文用量：以 context_usage 下发（与稳定引擎同一事件），每次模型调用后变了就报，轮末没变不重复
        self._context_used: int | None = None
        self._context_reported: int | None = None
        self._context_window: int | None = None
        self._compact_at: int | None = None
        # 挂起兜底：最近一次动静、是否在等用户回答确认卡、是否是兜底掐断的这一轮
        self._last_activity = time.monotonic()
        self._awaiting_user = False
        self._stalled = False

    @classmethod
    def available(cls) -> bool:
        return JIUWEN_AVAILABLE

    # ---- 连接生命周期 ----

    async def connect(self) -> bool:
        if not JIUWEN_AVAILABLE:
            raise RuntimeError(UNAVAILABLE_MESSAGE)
        cfg = model_config(self._ctx.model_owner)
        if not (cfg.get("base_url") and cfg.get("api_key") and cfg.get("model")):
            raise RuntimeError(UNCONFIGURED_MESSAGE)
        # openjiuwen 首次 import 较重（秒级），放线程避免卡住事件循环
        agent, tracker = await asyncio.to_thread(self._build_agent, cfg)
        await _ensure_runner_started(self._ctx.log_error)
        context = cfg["context"]
        # 存档里是压缩后的上下文（压缩摘要也在其中），能续接就不再看事件历史
        resumed = await self._resume_from_checkpoint()
        if not resumed:
            history = list(self._ctx.load_history()) if self._ctx.load_history else []
            replayed = _history_to_messages(
                history, int(context["max_context_tokens"] * _REPLAY_WINDOW_SHARE)
            )
            if replayed:
                await agent.create_new_context_engine(
                    session_id=self._sid, messages=replayed
                )
            resumed = bool(replayed)
        self.client = agent
        self._tracker = tracker
        self._fingerprint = _fingerprint(cfg)
        self._context_window = context["max_context_tokens"]
        self._compact_at = int(context["max_context_tokens"] * context["trigger_ratio"])
        self.resume_attempted = resumed
        return resumed

    async def _resume_from_checkpoint(self) -> bool:
        """续接 token 有效且存档仍在：首轮由 Runner 从 checkpoint 恢复完整上下文。

        否则清掉残留存档，交给历史回放——显式关闭过会话（token 已清）、
        上一轮停在确认卡上（存档带挂起中断，普通消息会被当成卡片答复）都走这里。
        """
        from openjiuwen.core.session.checkpointer import CheckpointerFactory

        checkpointer = CheckpointerFactory.get_checkpointer()
        if self._ctx.load_resume_token() == self._resume_token:
            if await checkpointer.session_exists(self._sid):
                return True
        await checkpointer.release(self._sid)
        return False

    def _build_agent(self, cfg: dict):
        """测试替换点：单测注入假 agent，不触碰真实框架。"""
        from openjiuwen.core.runner import Runner
        from openjiuwen.core.single_agent import AgentCard
        from openjiuwen.core.sys_operation import (
            LocalWorkConfig,
            OperationMode,
            SysOperationCard,
        )
        from openjiuwen.harness import create_deep_agent
        from openjiuwen.harness.rails import AskUserRail
        from openjiuwen.harness.rails.sys_operation_rail import SysOperationRail
        from openjiuwen.harness.workspace.workspace import Workspace

        from ...governance import agent_identity
        from . import jiuwen_sandbox
        from .jiuwen_assets import build_hooks_rail

        # 方案 E10：agent 执行的命令只给最小环境、以 agent 用户运行（进程内引擎，包一层命令执行）
        agent_identity.install_jiuwen_shell_isolation()
        # 助手副本顶层的 resource 链接（指向主线资料区）文件工具只读放行（F2 第 9 条）
        jiuwen_sandbox.install()
        context = cfg["context"]
        call_body = call_extra_body(bool(cfg.get("thinking")))
        model = _create_model(cfg, call_body)
        quiet_body = quiet_extra_body()
        quiet_model = _create_model(cfg, quiet_body) if quiet_body else None
        _install_dispatch_brief_capture()
        # 框架私有工件区与项目 git 工作区分离（官方 cwd/workspace 分层）
        shadow = shadow_dir(self._ctx.project_id)
        shadow.mkdir(parents=True, exist_ok=True)
        # 文件沙箱三根：项目区 + 私有工件区 + 装配目录（工作区 .claude/CLAUDE.md
        # 是指向装配目录的符号链接，沙箱按 resolve 后路径判定，不加它则读不穿；
        # 写保护由 toolset_write_guard 经 ClaudeHooksRail 承担）
        # 按装配目录注册：切换到新装配目录后重新注册，沙箱根跟着换（方案 D6）
        sysop_id = f"onto-jiuwen-{self._ctx.project_id}-{self._loader.assets_dir.name[:16]}"
        if Runner.resource_mgr.get_sys_operation(sysop_id) is None:
            Runner.resource_mgr.add_sys_operation(
                SysOperationCard(
                    id=sysop_id,
                    mode=OperationMode.LOCAL,
                    work_config=LocalWorkConfig(
                        shell_allowlist=None,
                        restrict_to_sandbox=True,
                        sandbox_root=[
                            str(self._ctx.cwd),
                            str(shadow),
                            str(self._loader.assets_dir),
                        ],
                    ),
                )
            )
        sys_operation = Runner.resource_mgr.get_sys_operation(sysop_id)
        tracker = _call_usage_rail(self._record_call_usage, on_activity=self._touch)
        progress_rail = build_progress_rail(_TOOL_NAME_MAP)
        system_prompt = self._loader.system_prompt()
        subagent_root = shadow / "sub_agents"
        rails = [
            tracker,
            _truncation_rail(),
            progress_rail,
            SysOperationRail(),
            AskUserRail(),
            build_hooks_rail(self._loader, self._ctx.cwd),
        ]
        steer_rail = _steer_rail(self._take_steers, self._steers_delivered)
        gp_spec = _general_purpose_spec(
            model=model,
            system_prompt=system_prompt,
            rails=[*rails, _context_processor_rail(context["trigger_ratio"])],
            workspace_root=subagent_root,
            sys_operation=sys_operation,
        )
        agent = create_deep_agent(
            model=model,
            # checkpoint 按（会话 id, agent id）存取：agent id 默认每个实例随机，
            # 重建的实例读不到上一个实例的存档，故按项目固定
            card=AgentCard(
                id=f"onto-jiuwen-{self._ctx.project_id}",
                name="deep_agent",
                description="DeepAgent instance",
            ),
            system_prompt=system_prompt,
            # 插话只给主 agent：子代理的 rails（gp_spec）不带它
            rails=[*rails, steer_rail, _context_processor_rail(context["trigger_ratio"])],
            workspace=Workspace(root_path=str(shadow), language="cn"),
            sys_operation=sys_operation,
            enable_task_loop=True,
            # 命令资产的 Task 派遣模式：读 agents/*.md 内容作为子代理 prompt
            add_general_purpose_agent=True,
            # 子代理工件区与主 agent 分开，否则子代理会挂死（见 _general_purpose_spec）
            subagents=[gp_spec],
            max_iterations=config.JIUWEN_MAX_ITERATIONS,
            # 框架默认一轮最多等 600 秒，到点取消却按正常结束上报（做了一半的修改照样出卡、命令锁不放）；
            # 也比 task_tool 自己的 720 秒短，到点时子任务的工具结果发不出来、卡片停在运行中。
            # 真实模型下资料分析、对象提取常超过 10 分钟。一轮的长短由最大迭代数、用户打断与无响应判定兜底
            completion_timeout=None,
            language="cn",
            # 同一条消息里的多个调用（如语义检查三个部分的子任务）并行执行：桥接层按调用的原生 id 配对，
            # 进度 Rail 按子任务 id 分开记；串行时三个部分只能一个接一个跑
            parallel_tool_calls=True,
            cwd=str(self._ctx.cwd),
            project_root=str(self._ctx.cwd),
        )
        # 每次派发再换一个独立子目录，避免第二个子任务撞上第一个留下的文件锁
        _bind_subagent_workspace_rotation(agent, gp_spec, subagent_root, quiet_model=quiet_model, cwd=self._ctx.cwd)
        return agent, tracker

    async def send(self, text: str, context: str | None = None, message_id: str | None = None) -> None:
        # 存用户原文：命令展开与注入等真正送达模型时再做，积压的消息拿到的是那时的阶段。
        # 宿主显式给的上下文（P2 两引擎统一注入）放在原文前，同样不进会话历史
        if context:
            text = injection.compose_query(text, context)
        if self._turn_task and not self._turn_task.done():
            # 会话层只在空闲时开新一轮；直接调引擎的旧调用方在跑的时候发来的按插话处理
            self._steers.append((message_id or "", text))
            return
        self._turn_ids = [message_id] if message_id else []
        self._turn_task = asyncio.create_task(self._run_turn(text))

    async def steer(self, text: str, message_id: str) -> None:
        if self._turn_task and not self._turn_task.done():
            self._steers.append((message_id, text))
            return
        # 这一轮刚好结束了：拿它开下一轮
        await self._queue.put({"type": "_delivery", "message_id": message_id, "state": "new_turn"})
        self._turn_ids = [message_id]
        self._turn_task = asyncio.create_task(self._run_turn(text))

    def _take_steers(self) -> list[tuple[str, str]]:
        items, self._steers = self._steers, []
        return items

    async def _steers_delivered(self, message_ids: list[str]) -> None:
        self._touch()
        for message_id in message_ids:
            if message_id:
                self._turn_ids.append(message_id)
                await self._queue.put({"type": "_delivery", "message_id": message_id, "state": "seen"})

    async def _model_query(self, text: str) -> str:
        """发给模型的 query：斜杠命令展开后，前面附上宿主注入的阶段提示与包的提示规则。

        Jiuwen 不执行 SessionStart / UserPromptSubmit hook，由这里补上（ADR-0022）。
        会话历史里的用户消息由会话层按原文记录，不受影响；注入出错只留档，照常发送。
        """
        expanded = self._loader.expand_command(text)
        try:
            context = await asyncio.to_thread(self._injector.context_for, text)
        except Exception as exc:
            self._ctx.log_error("injection", redact_endpoints(str(exc)))
            return expanded
        return injection.compose_query(expanded, context)

    async def interrupt(self, cancel_queued: bool = False) -> list[str] | None:
        withdrawn = None
        if cancel_queued:
            # 还没插进去的插话撤回：打断之后不能再自己拿它们开一轮
            withdrawn = [message_id for message_id, _ in self._take_steers() if message_id]
        agent = self.client
        if agent is not None:
            try:
                result = agent.abort()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                pass
        task = self._turn_task
        if task and not task.done():
            # abort 会取消轮任务，轮任务以 CancelledError 收尾；asyncio.wait 只等结束、不抛出任务的异常，
            # 否则 CancelledError 冒到接口层，打断请求返回 500
            await asyncio.wait({task}, timeout=5)
            if not task.done():
                task.cancel()
        return withdrawn

    async def disconnect(self) -> None:
        if self._progress_tracker is not None:
            await self._progress_tracker.finish_all("stopped")
        self._closed = True
        self._steers = []
        if self._turn_task and not self._turn_task.done():
            self._turn_task.cancel()
        agent = self.client
        self.client = None
        if agent is not None:
            try:
                result = agent.cleanup_task_resources()
                if asyncio.iscoroutine(result):  # openjiuwen 0.1.19 起是协程
                    await result
            except Exception:
                pass

    async def kill(self) -> None:
        """硬终止：先让 agent 停下，再取消轮任务并释放实例（阻塞在 interaction 等待中的轮也能停）。

        只取消轮任务不够：SDK 的 task loop 在自己起的后台任务里跑，一轮刚开始时被取消，
        它还会接着请求模型、执行工具，和用户随后新开的一轮同时动工作区。
        """
        agent = self.client
        if agent is not None:
            try:
                result = agent.abort()
                if asyncio.iscoroutine(result):
                    await asyncio.wait_for(result, timeout=_ABORT_TIMEOUT_SECONDS)
            except Exception:  # noqa: BLE001 - 含 wait_for 的 TimeoutError；停不掉也照样释放
                pass
        await self.disconnect()

    def model_fingerprint(self) -> str:
        return _fingerprint(model_config(self._ctx.model_owner))

    def config_stale(self) -> bool:
        return bool(self._fingerprint) and self._fingerprint != self.model_fingerprint()

    def context_limits(self) -> tuple[int | None, int | None]:
        return self._context_window, self._compact_at

    # ---- 事件流 ----

    async def events(self):
        self._readers += 1
        try:
            while True:
                event = await self._queue.get()
                self._notify(event)
                try:
                    yield event
                finally:
                    self._queue.task_done()  # 会话宿主处理完这一条（取下一条时）才算完，见 _drain_events
                if event.get("type") == "_engine_end":
                    return
        finally:
            self._readers -= 1

    async def _drain_events(self) -> None:
        """等已入队的事件都被会话宿主处理完。提问卡（question_asked）由宿主直接广播、不经队列：
        不等的话，提问前那段话（随轮收尾才整段入队）会排在卡片之后落盘，重开对话时卡片跑到话前面。"""
        if not self._readers:
            return
        try:
            await asyncio.wait_for(self._queue.join(), timeout=DRAIN_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            pass  # 宿主卡住了：不为顺序卡住提问

    def _usage_snapshot(self) -> dict:
        tracker = self._tracker
        cached = int(getattr(tracker, "total_cache_tokens", 0) or 0)
        return {
            "input_tokens": int(getattr(tracker, "total_input_tokens", 0) or 0) - cached,
            "cache_read_input_tokens": cached,
            "output_tokens": int(getattr(tracker, "total_output_tokens", 0) or 0),
        }

    def _touch(self) -> None:
        self._last_activity = time.monotonic()

    async def _progress_put(self, event: dict) -> None:
        # 子代理「思考中」只说明还在等模型，不算有动静：网关不响应时照样由挂起兜底掐断
        if event.get("kind") != "thinking":
            self._touch()
        await self._queue.put(event)

    async def _watch_stall(self, turn: asyncio.Task) -> None:
        """一轮里超过 JIUWEN_STALL_SECONDS 没有动静：停掉 agent、取消这一轮，由 _run_turn 按出错收尾。"""
        limit = float(config.JIUWEN_STALL_SECONDS or 0)
        if limit <= 0:
            return
        while not turn.done():
            await asyncio.sleep(min(limit / 4, 15.0))
            if self._awaiting_user or time.monotonic() - self._last_activity < limit:
                continue
            self._stalled = True
            agent = self.client
            try:
                result = agent.abort() if agent is not None else None
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001 - 停不掉也照样取消这一轮
                pass
            turn.cancel()
            return

    def _record_call_usage(self, input_tokens: int, output_tokens: int, cache_tokens: int = 0) -> None:
        """一次模型调用（含子代理）的用量即时下发，会话层落盘后就计入项目用量。

        口径同稳定引擎：input_tokens 不含缓存命中，命中记 cache_read_input_tokens（配额、计费、
        项目用量都按「输入 + 缓存读 + 输出」算，总数和拆开前一样）。"""
        self._touch()
        self._queue.put_nowait(
            {
                "type": "model_usage",
                "usage": {"input_tokens": input_tokens - cache_tokens, "cache_read_input_tokens": cache_tokens,
                          "output_tokens": output_tokens},
            }
        )

    def _turn_result(
        self, subtype: str, started: float, before: dict, is_error: bool = False
    ) -> dict:
        """一轮终态。usage 是本轮开始以来的增量（打断、出错也照实给），供单轮展示；
        项目用量已由逐次的 model_usage 计入，usage_per_call 标明统计时不再累加。"""
        after = self._usage_snapshot()
        return {
            "type": "result",
            "subtype": subtype,
            "is_error": is_error,
            "duration_ms": int((time.time() - started) * 1000),
            "total_cost_usd": None,  # 无单价来源，成本以 tokens 呈现
            "num_turns": 1,
            "usage": {key: after[key] - before[key] for key in after},
            "usage_per_call": True,
            "message_ids": list(self._turn_ids),
        }

    def _track_context(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "assistant_message" and event.get("context_tokens"):
            self._context_used = event["context_tokens"]
        elif kind == "context_compacted" and event.get("post_tokens"):
            self._context_used = event["post_tokens"]

    def _context_usage_event(self) -> dict | None:
        """上下文用量事件，格式与稳定引擎一致；还没有用量、和上次报的一样时不发。

        一轮里每次模型调用后都看一次，不等一轮结束：资料分析一轮常跑半小时以上，只在轮末报的话
        上下文环一直是 0%（F2 第 6 条）。"""
        if not self._context_used or self._context_used == self._context_reported:
            return None
        self._context_reported = self._context_used
        return {
            "type": "context_usage",
            "used": self._context_used,
            "window": self._context_window,
            "compact_at": self._compact_at,
        }

    async def _put_turn_events(self, events: list[dict]) -> None:
        self._touch()
        for event in events:
            self._track_context(event)
            await self._queue.put(event)
            if event.get("type") in ("assistant_message", "context_compacted"):
                context_usage = self._context_usage_event()
                if context_usage:
                    await self._queue.put(context_usage)

    async def _end_stalled_turn(self, started: float, before: dict) -> None:
        self._stalled = False
        self._injector.forget()
        await self._progress_tracker.finish_all("failed")
        self._ctx.log_error("session", f"模型请求 {config.JIUWEN_STALL_SECONDS} 秒没有响应，这一轮按出错结束")
        await self._queue.put(self._turn_result("error_during_execution", started, before, is_error=True))
        await self._queue.put({"type": "_engine_end", "reason": "error", "error": FRIENDLY_ERROR})

    async def _run_turn(self, text: str) -> None:
        from openjiuwen.core.runner import Runner
        from openjiuwen.core.session import InteractiveInput
        from openjiuwen.core.sys_operation.cwd import init_cwd

        # SDK 只在 agent 第一次初始化的那个任务里设 cwd（ContextVar），之后每一轮都是新任务：不按轮设的话，
        # 工具解析相对路径时退回进程目录，读本体被沙箱以「越界」拒掉。值与 SDK 初始化时相同
        init_cwd(str(self._ctx.cwd), project_root=str(self._ctx.cwd), workspace=str(shadow_dir(self._ctx.project_id)))
        history = self._ctx.load_history() if self._ctx.load_history else []
        project_guard.turn_scope.set(self.source_note or project_guard.instructions(history, text))
        started = time.time()
        before = self._usage_snapshot()
        if self._progress_tracker is None:
            self._progress_tracker = JiuwenProgressTracker(self._progress_put)
        self._touch()
        self._stalled = False
        watchdog = asyncio.create_task(self._watch_stall(asyncio.current_task()))
        try:
            queries: list[str] = [text]
            while queries:
                round_query: Any = await self._model_query(queries.pop(0))
                while True:
                    bridge = _ChunkBridge()
                    pending: list[tuple[str, Any]] = []
                    with progress_scope(self._progress_tracker):
                        stream = Runner.run_agent_streaming(
                            self.client, {"query": round_query}, session=self._sid
                        )
                        async for chunk in stream:
                            events, interaction = bridge.feed(chunk)
                            await self._put_turn_events(events)
                            if interaction:
                                pending.append(interaction)
                    await self._put_turn_events(bridge.finish())
                    if bridge.failure:
                        # 走下面的出错收尾：子任务卡收成失败，用户看到错误，不再记成成功
                        raise RuntimeError(bridge.failure)
                    if bridge.round_limit:
                        # 已给用户提示，照常收轮；留档便于运维判断是否要调大最大迭代数
                        self._ctx.log_error("round_limit", bridge.round_limit)
                    if not pending:
                        # 一轮真正走完：仍挂着的子任务卡收成"已停止"。
                        # 有待确认 interaction 时流只是被挂起，下一轮会接着跑，
                        # 这里不能把在飞的子任务判成停止
                        await self._progress_tracker.finish_all("stopped")
                        break
                    # 此刻存档带着挂起中断：等确认期间若进程重启，下次连接不能用它续接
                    self._ctx.clear_resume_token()
                    await self._drain_events()
                    ii = InteractiveInput()
                    self._awaiting_user = True  # 等用户回答的时间不算挂起
                    try:
                        for iid, request in pending:
                            tool_name, tool_input = _interaction_to_permission(request)
                            decision = await self._ctx.request_permission(
                                tool_name, tool_input, None, None
                            )
                            _fill_interactive_input(ii, iid, request, decision)
                    finally:
                        self._awaiting_user = False
                        self._touch()
                    round_query = ii
                # 本轮正常收尾，Runner 已把会话状态落盘
                self._ctx.save_resume_token(self._resume_token)
                context_usage = self._context_usage_event()
                if context_usage:
                    await self._queue.put(context_usage)
                await self._queue.put(self._turn_result("success", started, before))
                started = time.time()
                before = self._usage_snapshot()
                if self._steers:
                    # 这一轮结束时还没插进去的插话：拿第一条开下一轮，其余照旧等下一轮的模型调用前插
                    message_id, follow = self._steers.pop(0)
                    if message_id:
                        await self._queue.put({"type": "_delivery", "message_id": message_id, "state": "new_turn"})
                    self._turn_ids = [message_id] if message_id else []
                    queries.append(follow)
        except asyncio.CancelledError:
            if self._stalled:
                # 挂起兜底掐断的这一轮：按出错收尾（执行记为中断、出续跑卡），不是用户打断
                task = asyncio.current_task()
                if task is not None and hasattr(task, "uncancel"):
                    task.uncancel()
                await self._end_stalled_turn(started, before)
                return
            # 被打断的这轮未必进了存档，模型不一定看到了这次的阶段提示：下一条重新带上
            self._injector.forget()
            await self._progress_tracker.finish_all("stopped")
            context_usage = self._context_usage_event()
            if context_usage:
                self._queue.put_nowait(context_usage)
            # 打断：以 interrupted 终态收轮，会话保持可用
            self._queue.put_nowait(self._turn_result("interrupted", started, before))
            raise
        except Exception as exc:
            await self._progress_tracker.finish_all("failed")
            if self._closed:
                return
            self._ctx.log_error("session", redact_endpoints(str(exc)))
            friendly = (
                config_error_for(self._ctx.model_owner)
                if any(
                    marker in str(exc).lower()
                    for marker in ("401", "unauthorized", "api key", "authentication")
                )
                else FRIENDLY_ERROR
            )
            # 先以出错终态收轮，带上出错前已用的 token，再结束引擎
            await self._queue.put(
                self._turn_result("error_during_execution", started, before, is_error=True)
            )
            await self._queue.put(
                {"type": "_engine_end", "reason": "error", "error": friendly}
            )
        finally:
            watchdog.cancel()
            await self._progress_tracker.finish_all("stopped")
