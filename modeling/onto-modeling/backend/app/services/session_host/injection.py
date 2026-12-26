"""两轮对话之间由宿主注入给模型的上下文（详设 4.2 目标 4、6.10；方案 B4；ADR-0022、ADR-0034）。

两个引擎都由宿主注入，不再靠 SessionStart、UserPromptSubmit 两个 hook（Jiuwen 只执行 PreToolUse，
原来收不到；Claude 的两个 hook 已退役）。注入三样东西：

- 阶段提示：当前阶段、进行中的命令、最近报告（原 `session_start_hook.sh` 的内容，逐字一致）；
- 统一「下一步」：与界面建议条（FL-02）同一份结果，仅供模型判断接下来该做什么，不在回复里列出（建议条会给，
  和 INTERACTION_CONVENTIONS「不列下一步」一致）。计算由登记的提供方给（`register_next_step_provider`：在助手
  工作目录里跑 `state_helper suggest`，ADR-0048），没登记时用 FL-02；
- 包的提示规则（详设 5.6；ADR-0040、0045）：生效中的装配里各包声明的 `prompts`，按用户原话匹配，
  每条消息单独判断，探测的是用户原文，不是斜杠命令展开后的全文；没启用声明规则的包的项目不提示。规则由登记的数据源算
  （`register_prompt_hint_provider`，启动时在 `app/wiring.py` 登记；Jiuwen worker 进程自己登记一份）。

- 自主构建（方案 B12）：运行中给这条对话注入台账摘要与用户补充，每条都带（`register_autobuild_hint_provider`）。
- 交接说明：自主构建结束后，运行开始前就有的对话带一段「运行改了主线什么、之前说的以主线为准」，和阶段提示一起
  按摘要去重（`register_handover_provider`）。
- 资料文本版：建模命令开始时仍没有文本版的资料（`material_wait.note`），点名按未读处理，每条建模命令都带。

宿主给每个引擎实例建一个 `Injector`（经 EngineContext 交给引擎）：引擎在消息真正送到模型的那一刻
调 `context_for(原文)`——Claude 在 send() 时，Jiuwen 在轮内积压的消息开始跑时——阶段与下一步按
那一刻算。实例的第一条消息必带阶段与下一步，之后内容不变不重复；这一轮被打断（模型不一定看到了）
时 `forget()`，下一条重新带上。注入内容只进发给模型的消息，不进用户可见的会话历史。
"""

from __future__ import annotations

import hashlib
import logging
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ... import config
from ..script_env import minimal_env

_log = logging.getLogger(__name__)

# 与 Jiuwen 守卫 hook 的超时一致；超时按 hook 超时处理，本条不带阶段提示
_STAGE_TIMEOUT_SECONDS = 15


_next_step_provider: "Callable[[Path], dict | None] | None" = None


def register_next_step_provider(provider: "Callable[[Path], dict | None] | None") -> None:
    """统一下一步的数据源（详设 6.10）：项目根目录 → Suggestions（契约 7.8）。B4b 的 suggest 接这里。"""
    global _next_step_provider
    _next_step_provider = provider


def _default_next_steps(project_root: Path) -> dict | None:
    from ...kernel.changesets import worktree
    from ..flow import view

    return view.build(worktree.main_root(Path(project_root))).get("suggestions")


def next_step_hint(project_root: Path) -> str:
    """把 Suggestions 写成给模型看的一行；不是本体项目工作区、没有建议时返回空串。"""
    root = Path(project_root)
    if not (root / ".claude" / "scripts").is_dir():
        return ""
    provider = _next_step_provider or _default_next_steps
    try:
        suggestions = provider(root) or {}
    except Exception:  # noqa: BLE001 - 算不出下一步不挡消息，本条不带
        return ""
    items = [item for item in [suggestions.get("primary"), *(suggestions.get("secondary") or [])] if item]
    if not items:
        return ""
    parts = []
    for item in items[:3]:
        action = item.get("action") or {}
        command = str(action.get("text") or action.get("command") or "").strip()
        target = f"（{command}）" if command.startswith("/") else ""
        parts.append(f"{item.get('label')}{target}")
    return (
        "下一步建议（与界面上的建议按钮同一份，仅供判断，不要在回复里列出）："
        + "；".join(parts) + "。"
        "工作台会按本轮结束后的项目状态在回答末尾显示下一环节。收尾时只说明实际结果和待确认事项，"
        "不要主动建议恢复历史中断任务。若校验未完成或已过期，先校验再做场景模拟。"
    )


@dataclass(frozen=True)
class InjectionResult:
    """一条用户消息要附加给模型的上下文。"""

    text: str  # 拼好的注入文本；空串 = 本条不注入
    digest: str | None  # 模型已看到的阶段提示摘要，下一条消息作为 last_injected 传回
    stage_hint: str = ""  # 本条带上的阶段提示，没带为空
    prompt_hint: str = ""  # 本条命中的包提示规则（如领域包扩展的「结束本轮」），没命中为空


def goal_hint(project_root: Path) -> str:
    """建项目时用户写的建模目标（F4b）：蓝图「要解决的问题」以它为准。从主线工作区的项目信息读，
    助手的副本里没有这份文件，也改不了它；读不到时返回空串。"""
    import json

    from ...kernel.changesets import worktree
    from ..workspace.layout import META_FILE

    try:
        meta = json.loads((worktree.main_root(Path(project_root)) / META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    goal = str((meta or {}).get("goal") or "").strip() if isinstance(meta, dict) else ""
    if not goal:
        return ""
    return f"建模目标（建项目时用户写的，以它为准；不要改写，也不要另拟一份）：{goal}"


SCHEMA_MODE_HINTS = {
    "schema": "对象来源：数据表。一张表一个对象，一列一个属性；不新增、不删除对象；算出来的属性加「派生」标签。",
    "free": "对象来源：业务资料。表只当证据。主操作或可独立执行的操作明确交付的业务结果可以无表建对象，"
            "在入口操作的「输出数据的对象」或「输出」中链接。内部临时结果只写进操作的「输出」。"
            "算出来的属性加「派生」标签。",
}


def schema_mode_hint(project_root: Path) -> str:
    """项目的对象来源（schema 模式 / schema free 模式）：从主线元数据读，没设置的旧项目按 free；
    读不到元数据（不是项目工作区）时返回空串。"""
    from .. import schema_mode

    meta = schema_mode.main_meta(Path(project_root))
    return "" if meta is None else SCHEMA_MODE_HINTS[schema_mode.of_meta(meta)["mode"]]


def terms_hint(project_root: Path) -> str:
    """资料分析定下的统一叫法（F8：不分段以后由这里带给建模命令，原来在段说明里）。读助手所在的工作区
    （副本里刚写的蓝图也算）；没有蓝图、没有定下的叫法、项目锁定的旧 core 没有这个函数时返回空串。"""
    from ...kernel.changesets import worktree
    from ..flow import blueprint

    root = Path(project_root)
    try:
        module = blueprint.script(worktree.main_root(root))
        line = module.terms_line(module.load(root)) if hasattr(module, "terms_line") else ""
    except Exception:  # noqa: BLE001 - 蓝图读不出来不挡消息，本条不带
        return ""
    return f"{line}（资料分析定的，条目命名和正文照用）" if line else ""


def decisions_hint(project_root: Path) -> str:
    """决定清单里已答的决定和还没落实的（ADR-0113）：照着建、不再问；读助手所在的工作区。老 core 没有决定清单、
    读不出时返回空串。"""
    from ...kernel.changesets import worktree
    from ..flow import blueprint
    from .question_gate import ledger

    module = ledger(Path(project_root))
    if module is None:
        return ""
    try:
        root = Path(project_root)
        doc = module.blueprint.load(root)
        if doc:
            doc = blueprint.with_answers(root, worktree.project_id_of(root), doc)
        pending = module.reply_hint(doc) if hasattr(module, 'reply_hint') else ''
        return '\n'.join(filter(None, (module.decisions_line(doc), pending)))
    except Exception:  # noqa: BLE001 - 清单读不出来不挡消息，本条不带
        return ""


def object_coverage_hint(project_root: Path) -> str:
    """Bounded candidate reminder; full details remain in the paged coverage command."""
    from ..packs import contracts
    from .. import schema_mode

    root = Path(project_root)
    if schema_mode.is_schema(root):
        return ""
    coverage = contracts.for_project(root).load("object_coverage")
    result = coverage.status(root)
    if not result['applicable'] or result['complete']:
        return ""
    if hasattr(coverage, 'guidance') and coverage.needs_recovery(result):
        return coverage.guidance(result)
    pending = [item for item in result['items'] if item['status'] == 'pending']
    labels = '、'.join(f"{item['item_id'][:60]}（{item['name'][:80]}）" for item in pending[:10])
    return (f"对象提取尚未完整覆盖资料候选，待处理 {len(pending)} 项：{labels or result['reason']}。"
            "本轮只做一部分不等于排除其余候选；自主构建接续剩余项，保留已生成对象。"
            "运行 python3 .claude/scripts/object_coverage.py status 查看（超过 50 项用 --offset 翻页）；"
            "来源验收后用 sync 同步，同名唯一对象可自动对应，异名或合并用 resolve --item 业务项ID --objects 对象路径。"
            "明确不建的业务项只可引用用户确认的范围决定（具体候选的选项“不纳入本项目”），临时延期仍待处理。"
            "将 .onto/object-coverage.json 与本轮对象一起提交；仍有待处理项时不要声称整个对象提取已完成。")


def reconciliation_conflict(project_root: Path) -> bool:
    """The assistant result differs from the visible mainline and its merge is blocked."""
    from ...kernel.changesets import store, worktree
    from .. import schema_reconcile

    root = Path(project_root)
    main = worktree.main_root(root)
    if main is None:
        return False
    record = store.current(main)
    if not record or record.get("state") != "conflict":
        return False
    copy = worktree.copy_path(main)
    try:
        return (copy / schema_reconcile.RESULT_REL).read_bytes() != (main / schema_reconcile.RESULT_REL).read_bytes()
    except OSError:
        return False


def changeset_hint(project_root: Path) -> str:
    """Prevent a saved assistant draft from being described as already effective."""
    from ...kernel.changesets import store, worktree

    main = worktree.main_root(Path(project_root))
    record = store.current(main) if main is not None else None
    if main is None:
        return ""
    if not record or record.get("state") != "conflict":
        if not worktree.is_copy(Path(project_root)):
            return ""
        return ("你的回复先于宿主收尾保存。报告、索引等文件的修改也会形成项目版本；检查不通过不等于未提交。"
                "正文与报告只描述检查结论和修改内容，不预判本轮已提交或未提交、不写死版本号。"
                "最终保存状态由平台回执展示；项目版本保存与 Hub 发布分别以各自回执为准。")
    return ("本轮修改存在合入冲突，尚未对用户生效。你读取的助手副本可能已经保存决定，界面提示仍按主线结果显示。"
            "不要把副本中的已保存说成已生效、已清除待处理；说明需要先在待处理中解决冲突，不要覆盖用户修改。")


def reconciliation_hint(user_text: str) -> str:
    """The UI's directed handoff is different from a batch reconciliation command."""
    if not user_text.lstrip().startswith("数据表对照 · "):
        return ""
    return ("用户从数据表对照界面点了具体项的“交给助手”。先读取 reports/schema-reconcile.json，按消息中的两边名称、"
            "原因与证据定位这一项；对不上在结果中是 category=mismatch，主键不一致和一表多对象也是其中的原因。"
            "这是定向处理，不能按批量规程跳过，也不能把扫描不到待判断项说成没有差异。按来源依据核对并修正，"
            "重算报告后回读；依据不足时说明所缺信息。只处理用户点名的对照项，不自动执行 /ontology-validate，"
            "不因阶段建议转入规则检查、语义检查或下一建模步骤。需要检查修改时仅核对本项涉及的定义，"
            "完成后说明该项是否仍有差异并结束本轮。副本已改但存在合入冲突时，明确说明尚未生效。")


def report_repair_hint(project_root: Path) -> str:
    """A report repair is a bounded review candidate, not a full modeling run."""
    from ...kernel.changesets import store, worktree

    main = worktree.main_root(Path(project_root))
    record = store.current(main) if main is not None else None
    scope = (record or {}).get("repair_scope")
    if not isinstance(scope, dict):
        return ""
    if scope.get("mode") == "report_review":
        return ("本轮是历史检查报告复核候选，原报告：" + str(scope.get("report") or "") +
                "。只读核对已选问题的原始引用与当前条目；引用条目已删除或改名时，不重建条目、不猜测替代目标。"
                "必须逐项更新原报告，保留原小节标题和问题正文：确认已失效时，将 [ ] 改为 ⏭️，"
                "并在原正文末尾追加（复核：已失效；原因：具体依据）；仍无法判定时保留 [ ]，"
                "追加（复核：仍待处理；原因：缺少的依据）。只生成新报告不算完成，不能声称待处理已清零。"
                "有效问题可另写复核报告。只允许更新报告，不修改本体、蓝图、业务问题或其他项目文件，"
                "不调用 blueprint.py，不进入全量校验或自动修复。候选等待用户查看并应用后才在主线生效。")
    paths = [str(path) for path in scope.get("paths") or []]
    return ("本轮是检查报告修复候选，只处理已选问题及以下文件：\n" + "\n".join(paths) +
            "\n原报告：" + str(scope.get("report") or "") +
            "\n不得修改建模蓝图、登记新的业务问题或扩大目标范围；不调用 blueprint.py。"
            "如需其他文件或新的业务判断，停止该项并保留待处理。核对后更新原报告中已选条目的状态，"
            "修复候选等待用户查看并应用，主线报告和待处理在应用前保持原样，不声称已经生效。")


def build_context(
    project_root: Path,
    *,
    user_text: str,
    session_start: bool,
    last_injected: str | None,
    conversation_id: str | None = None,
) -> InjectionResult:
    """引擎无关的注入入口：一条用户消息送达模型前调用一次（同步，会起子进程）。

    session_start 为真表示这是引擎实例（新建或续接）收到的第一条消息，阶段提示必带；
    last_injected 是上一条消息结果里的 digest。阶段读不出来（不是本体项目工作区、
    脚本超时）时本条不带阶段提示，digest 原样传回。

    插件对话（ADR-0087）只带草稿状态一段，不带阶段、下一步、目标、包提示、自主构建、资料。
    """
    plugin = _plugin_hint(project_root, conversation_id)
    if plugin is not None:
        digest = _digest(plugin)
        text = plugin if session_start or digest != last_injected else ""
        return InjectionResult(text=text, digest=digest, stage_hint=text)
    reconcile = reconciliation_hint(user_text)
    from ..publish import readiness

    publish_repair = readiness.script_repair_hint(user_text)
    hint = stage_hint(project_root)
    hints = (command_scope_hint(project_root), goal_hint(project_root), schema_mode_hint(project_root), terms_hint(project_root),
             decisions_hint(project_root), object_coverage_hint(project_root), changeset_hint(project_root),
             handover_hint(project_root, conversation_id))
    goal = '\n'.join(part for part in hints if part)
    digest = last_injected
    stage_part = ""
    if hint is not None or goal:
        parts = [hint] if hint is not None else []
        directed_repair = reconcile or publish_repair
        if hint is not None and not directed_repair:
            next_steps = next_step_hint(project_root)
            if next_steps:
                parts.append(next_steps)
        if goal:
            parts.append(goal)
        hint = "\n".join(parts)
        digest = _digest(hint)
        if session_start or digest != last_injected:
            stage_part = hint
    rules = prompt_hint(project_root, user_text)
    autobuild = autobuild_hint(project_root, conversation_id)
    materials = material_hint(project_root, user_text)
    repair = report_repair_hint(project_root)
    parts = (stage_part, autobuild, materials, rules, reconcile, repair, publish_repair)
    text = "\n\n".join(part for part in parts if part)
    return InjectionResult(text=text, digest=digest, stage_hint=stage_part, prompt_hint=rules)


def command_scope_hint(root: Path) -> str:
    import json

    try:
        marker = json.loads((Path(root) / ".onto/run/exec.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    node = marker.get("node")
    if node != "trace.trace":
        return ""
    return ("本轮执行场景模拟，按当前命令重新读取规程。上一轮校验与修复任务不在本轮继续；"
            "只写场景、示例数据、推演索引与报告，不改对象、操作、规则、指标或脚本。"
            "发现缺陷时保存失败结果，待用户明确发起修复；不要先执行语义修复再推演。")


def _plugin_hint(project_root: Path, conversation_id: str | None) -> str | None:
    """插件对话的草稿状态；不是插件对话时 None。读不出时给一句兜底，不退回建模的注入。"""
    if not conversation_id or conversation_id == "default":  # 缺省对话总是建模对话
        return None
    from ...kernel.changesets import worktree
    from .. import plugin_mode

    project_id = worktree.project_id_of(Path(project_root))
    try:
        if not plugin_mode.is_plugin(project_id, conversation_id):
            return None
    except Exception:  # noqa: BLE001 - 对话索引读不出按建模对话处理
        return None
    try:
        return plugin_mode.injection_text(project_id, conversation_id)
    except Exception:  # noqa: BLE001 - 算不出草稿状态不挡消息
        _log.warning("项目 %s 插件草稿状态算不出", project_id, exc_info=True)
        return f"插件开发：只改 {plugin_mode.DRAFTS_DIR}/ 下这条对话的草稿，本体只读。"


ASSEMBLY_CHANGED_NOTE = (
    "建模能力有更新（插件或流程换了版本）：这条对话里之前读过的命令说明、子代理说明、流程说明都作废，"
    "执行命令前重新读 `.claude/commands/`、`.claude/agents/` 下现在的文件，不按记忆里的旧版本做；"
    "`plugins/` 下是还在开发的插件草稿，不是生效的版本，不要照它做。"
)


class Injector:
    """一个引擎实例的注入状态（宿主建、交给引擎）：第一条必带，之后内容不变不重复。"""

    def __init__(self, project_root: Path, conversation_id: str | None = None, *, assembly_changed: bool = False,
                 recovery_hint: str = ""):
        self.project_root = Path(project_root)
        self.conversation_id = conversation_id
        self.started = False
        self.digest: str | None = None
        # 装配（插件、流程）换了版本后续接的实例：模型上下文里还留着旧版命令说明，第一条消息提醒它作废
        self.assembly_changed = assembly_changed
        self._noted = False
        self.recovery_hint = recovery_hint

    def context_for(self, user_text: str) -> str:
        """消息送到模型前调一次（同步，会起子进程）；返回要放在消息前面的注入文本。"""
        result = build_context(self.project_root, user_text=user_text, session_start=not self.started,
                               last_injected=self.digest, conversation_id=self.conversation_id)
        recovery = self.recovery_hint if not self.started else ""
        self.started = True
        self.digest = result.digest
        self._noted = self.assembly_changed
        self.assembly_changed = False
        return "\n\n".join(part for part in (ASSEMBLY_CHANGED_NOTE if self._noted else "", recovery, result.text) if part)

    def forget(self) -> None:
        """这一轮被打断，模型不一定看到了这次的注入：下一条重新带上。"""
        self.digest = None
        self.assembly_changed = self.assembly_changed or self._noted


def compose_query(user_text: str, context: str) -> str:
    """把注入文本放在发给模型的消息前面；没有要注入的内容时原样返回。"""
    if not context:
        return user_text
    return (
        "<system-reminder>\n以下是平台附加的上下文，不是用户的原话：\n"
        f"{context}\n</system-reminder>\n\n{user_text}"
    )


# ---- 阶段提示（原 session_start_hook.sh）----


def stage_hint(project_root: Path) -> str | None:
    """阶段提示，与已退役的 session_start_hook.sh 的 additionalContext 逐字一致。

    工作区没有 `.claude/scripts`（不是本体项目工作区）或阶段读不出来时返回 None。
    """
    root = Path(project_root)
    if not (root / ".claude" / "scripts").is_dir():
        return None
    stage = detect_stage(root)
    if stage is None:
        return None
    parts = [f"本体项目当前阶段：{stage or '未开始'}。"]
    commands = running_commands(root)
    if commands:
        parts.append(f"进行中的命令：{' '.join(commands)}。")
    report = latest_report(root)
    if report:
        name, pending = report
        parts.append(f"最近报告：{name}（{pending} 个 [ ] 待处理）" if pending > 0 else f"最近报告：{name}")
    return " ".join(parts)


def _state_helper(project_root: Path) -> Path:
    # 跑装配目录里哈希核对过的那份（本项目锁定的 core 版本），否则跑镜像里的；不跑工作区 .claude/ 下可被改写的副本
    from ..packs.assembler import trusted_script

    return trusted_script(project_root, "state_helper.py", Path(config.ASSETS_DIR))


def detect_stage(project_root: Path) -> str | None:
    """`state_helper.py detect-stage` 的输出，去掉全部空白。

    超时或起不来返回 None；脚本出错、没有输出时返回空串，调用方与 hook 一样按「未开始」处理。
    """
    try:
        proc = subprocess.run(  # NOSONAR(S4721) 固定参数列表跑受信的工作区脚本，不经 shell
            ["python3", str(_state_helper(project_root)), "detect-stage"],
            cwd=project_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_STAGE_TIMEOUT_SECONDS,
            env=minimal_env(),
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return "".join((proc.stdout or "").split())


def running_commands(project_root: Path) -> list[str]:
    """`.ontology-state/lock-<命令>.json` 里的命令名，按名字排序。"""
    state_dir = Path(project_root) / ".ontology-state"
    try:
        locks = sorted(state_dir.glob("lock-*.json"))
    except OSError:
        return []
    return [path.name[len("lock-"):-len(".json")] for path in locks if path.is_file()]


def latest_report(project_root: Path) -> tuple[str, int] | None:
    """取最近一份报告的顶层待办。索引、代码块里的示例和已处理项不作为建模提示。"""
    from .. import report_items

    reports_dir = Path(project_root) / "reports"
    if reports_dir.is_symlink():
        return None
    try:
        candidates = []
        for path in reports_dir.glob("*.md"):
            if path.name.startswith(".") or path.name.lower() == "index.md":
                continue
            if not path.is_symlink() and path.is_file():
                candidates.append((path.stat().st_mtime_ns, path))
    except OSError:
        return None
    if not candidates:
        return None
    _, latest = min(candidates, key=lambda item: (-item[0], item[1].name))
    try:
        text = latest.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return latest.name, 0

    def nested_task(line: str) -> bool:
        return line[:1].isspace() and line.lstrip().startswith(("- [ ]", "* [ ]", "+ [ ]"))

    top_level = "\n".join(line for line in text.splitlines() if not nested_task(line))
    return latest.name, report_items.pending_count(top_level)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ---- 包的提示规则 ----

_prompt_hint_provider: "Callable[[Path, str], list[str]] | None" = None


def register_prompt_hint_provider(provider: "Callable[[Path, str], list[str]] | None") -> None:
    """包提示规则的数据源：(项目根目录, 用户原文) → 命中的提示文本（packs/registry.prompt_hints）。"""
    global _prompt_hint_provider
    _prompt_hint_provider = provider


def prompt_hint(project_root: Path, user_text: str) -> str:
    """用户原文命中的包提示规则，多条之间空一行；没登记数据源、没命中、算不出来时返回空串（不挡消息）。"""
    provider = _prompt_hint_provider
    if provider is None or not (user_text or "").strip():
        return ""
    try:
        hints = provider(Path(project_root), user_text) or []
    except Exception:  # noqa: BLE001 - 提示规则是增强信息
        _log.warning("项目 %s 的提示规则算不出来，本条不带", Path(project_root).name, exc_info=True)
        return ""
    return "\n\n".join(hint for hint in hints if hint)


# ---- 自主构建（方案 B12）----

_autobuild_hint_provider: "Callable[[Path, str | None], str] | None" = None
_handover_provider: "Callable[[Path, str | None], str] | None" = None


def register_autobuild_hint_provider(provider: "Callable[[Path, str | None], str] | None") -> None:
    """自主构建的注入：(助手工作目录, 对话) → 段说明与台账摘要；不在运行中返回空串。"""
    global _autobuild_hint_provider
    _autobuild_hint_provider = provider


def register_handover_provider(provider: "Callable[[Path, str | None], str] | None") -> None:
    """登记切回陪伴建模后的交接说明：(助手工作目录, 对话) → 这条对话之后自主构建改了主线什么；没有时返回空串。

    和阶段提示一起按摘要去重（引擎实例第一条必带，内容不变不重复）。"""
    global _handover_provider
    _handover_provider = provider


def handover_hint(project_root: Path, conversation_id: str | None) -> str:
    provider = _handover_provider
    if provider is None:
        return ""
    try:
        return provider(Path(project_root), conversation_id) or ""
    except Exception:  # noqa: BLE001 - 注入是增强信息
        _log.warning("项目 %s 的交接说明算不出来，本条不带", Path(project_root).name, exc_info=True)
        return ""


def autobuild_hint(project_root: Path, conversation_id: str | None) -> str:
    provider = _autobuild_hint_provider
    if provider is None:
        return ""
    try:
        return provider(Path(project_root), conversation_id) or ""
    except Exception:  # noqa: BLE001 - 注入是增强信息
        _log.warning("项目 %s 的自主构建注入算不出来，本条不带", Path(project_root).name, exc_info=True)
        return ""


# ---- 资料文本版（数据 schema 自动处理）----


def material_hint(project_root: Path, user_text: str) -> str:
    from . import material_wait

    try:
        return material_wait.note(Path(project_root), user_text)
    except Exception:  # noqa: BLE001 - 注入是增强信息
        _log.warning("项目 %s 的资料文本版说明算不出来，本条不带", Path(project_root).name, exc_info=True)
        return ""
