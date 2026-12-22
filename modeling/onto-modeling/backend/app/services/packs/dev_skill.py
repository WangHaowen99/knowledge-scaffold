"""装配工作台分类 Skill，并为插件中心下载生成当前平台的开发包。"""

from __future__ import annotations

import io
import json
import pprint
import sys
import zipfile
from pathlib import Path

from ...kernel.artifacts import registry as artifact_registry
from ..flow.state import KIND_DIRS
from ..uploads import LIMITS
from . import builtin, checks, extensions, page_bridge
from . import manifest as mf
from .service import PackError
from .uploads import PRIVATE_MAX_EXTRACTED_BYTES, PRIVATE_MAX_FILES

ASSET_DIR = "pack-dev-skill"
DOWNLOAD_SKILL = "construction-plugin-dev"
SNAPSHOT_MAX_PACKS = 500
SNAPSHOT_MAX_VERSIONS = 50
SNAPSHOT_MAX_NAMES = 100
# 原样进 zip 的后端代码：路径相对 app/，在 zip 里保持同样的层级，相对导入不用改
CHECKER_SOURCES = (
    "services/packs/manifest.py", "services/packs/repository.py", "services/packs/checks.py",
    "services/packs/project_settings.py", "services/workspace/errors.py",
    "services/packs/extensions.py", "services/flow/need.py", "kernel/artifacts/registry.py",
    # 多源连接器的 source 段校验（ADR-0104），只用标准库
    "evidence/sources.py",
)
_CHECKER_PACKAGES = ("", "services/", "services/packs/", "services/flow/", "services/onto_mcp/", "services/workspace/", "kernel/",
                     "kernel/artifacts/", "evidence/")
_SKILLS = {
    "capability": {
        "label": "能力包",
        "kinds": ("capability", "node"),
        "trigger": "要给建模助手加命令、子代理、脚本、流程节点（比如校验后面多一步检查），或给项目加一个页面"
                   "（选平台内置页，或用包自带的页面）",
        "ask": "看不出这个包要让助手多做哪件事",
        "kind_choice": "能力包写 `capability`（缺省）。只往建模流程里加节点、不带页面和 skill 的写 `node`，`init` 时加 `--kind node`。",
        "init_kind": " [--kind node]",
        "closing": "",
    },
    "industry": {
        "label": "行业包",
        "kinds": ("knowledge",),
        "trigger": "要把一个行业的术语、业务对象、规则、指标沉淀成建模时可用的知识",
        "ask": "看不出是哪个行业，开发者也没给材料",
        "kind_choice": "固定写 `knowledge`，`category: industry`，只有数据，不带命令和脚本。",
        "init_kind": "",
        "closing": "",
    },
    "system": {
        "label": "系统知识包",
        "kinds": ("knowledge",),
        "trigger": "要把一个商用系统的表、字段字典和业务含义做成建模时可查的知识",
        "ask": "看不出是哪个系统，开发者也没给表字段来源",
        "kind_choice": "固定写 `knowledge`，`category: system`，只有数据，不带命令和脚本。",
        "init_kind": "",
        "closing": "",
    },
    "provider": {
        "label": "连接器包",
        "kinds": ("provider",),
        "trigger": "要让平台能解析一种新的资料文件格式（转换器），或接入一种新的数据源（数据源连接器）",
        "ask": "看不出要转换哪种文件格式，还是要连哪种系统",
        "kind_choice": "固定写 `provider`。转换器写清单顶层的 `converter` 段，数据源连接器写 `source` 段，二选一，不放进 `contributes`。",
        "init_kind": " [--kind source]",
        "closing": "   - **上传后要管理员在插件中心「信任」才运行。** 连接器跑在连接器网关里，拿着凭据、连着业务网络；管理员信任这个版本后，"
                   "平台把它装进网关，下一个任务就用上，不用重建镜像。这一条必须原样告诉开发者。",
        # 工作台插件开发（ADR-0087）不做这一类：安装只到本人、启用到项目，连接器要管理员信任后在网关里跑
        "plugin_mode": "插件开发对话里做不了：连接器要管理员在插件中心「信任」后，在连接器网关里运行。"
                       "用户要接数据库时这样说：在「资料」页点「接入数据源」，选连接器、填连接、测试后保存{sources}；"
                       "列表里没有的库，要先有人在插件中心「多源连接器」分类下载开发 Skill 做好连接器、上传，管理员信任后才出现在列表里。",
    },
}
CATEGORIES = tuple(_SKILLS)
# 工作台插件开发能做的分类（ADR-0087）：装配目录带这几份 skill，插件助手规则里的分类说明也由它生成
PLUGIN_MODE_CATEGORIES = ("capability", "industry", "system")
# 静态检查项（references/protocol.md 的表）；id 和 checks.run、PL-22 报告里的一致
_CHECK_NOTES = (
    ("manifest", "`manifest.yaml` 能解析，必填字段合法"),
    ("declaration_not_allowed", "私装插件不能声明 `protect` 或 `create_options`，这些声明须由平台审核发布"),
    ("checksums", "`checksums.sha256` 和文件一致，`pack_tool.py` 负责写"),
    ("symlinks", "不含符号链接"),
    ("declared", "`contributes` 声明的命令、子代理、skill、脚本都存在；有文件没声明给警告"),
    ("compat", "`kernel_api`、`page_api` 满足平台接口版本，`depends` 有满足的版本"),
    ("names", "命令带 `<包名>-` 前缀，不和基础建模能力重名，不和已有的包的命令重名，脚本不占内核保留名，同名同版本没有入库"),
    ("entity_types", "产物类型带包名前缀，不用五元组实体类型的名字"),
    ("views", "视图声明格式正确"),
    ("node_pack", "只有 `kind: node` 有这一项：只带允许的组成，节点编号、锚点、四类节点各自的声明都对"),
    ("write_scope", "节点写入范围不碰受保护目录，脚本节点的输出、人工节点的记录落在写入范围里"),
    ("node_entry", "节点的主命令（`actions` 里第一个带 `command` 的动作）、节点钩子的命令是本包的"),
    ("node_need", "节点写错 `need` 或带了分段遗留字段时才有这一项：`need` 只能是 `required`、`optional`、`{when: <条件>}`、`{required_when: <条件>, optional_when: <条件>}`；`per_slice`、`steps`、`slice_steps`、`node_titles`、`blocks_in` 不再起作用，给警告"),
    ("autobuild", "包里有节点时才有这一项：列出写了 `autobuild: true`、自主构建会执行的节点（有就给警告，让审核的人看到）；没写的不进自主构建"),
    ("confine", "`flow.yaml` 声明了 `confine` 时才有这一项：只写 `scope_file`，是具体文件，不在 `ontology/` 和受保护目录下，落在本包节点的 `produces` 里"),
    ("activation", "`flow.yaml` 声明了 `activation` 或节点写了 `need: {when: activated}` 时才有这一项：`event` 是内核给的事件（现在只有 `materials_added`），`requires` 是本包声明的探针，`session` 是本包节点 produces 里的具体文件"),
    ("hooks", "不带 `settings.json`，只能追加 `PreToolUse` 守卫，守卫引用的脚本要存在"),
    ("frontend", "页面选平台内置页，或用本包自带页面（`ui:` 指向本包编辑器，只有上传的包能用）；前端代码只放 `ui/` 下"),
    ("ui", "`ui/` 只能是构建好的静态资源，编辑器入口是 `ui/<id>/index.html`"),
    ("extensions", "声明了界面入口、门禁、配置、指标、告警、MCP 工具时才有这一项：格式正确、名字不撞"),
    ("secrets", "不含疑似凭据"),
    ("syntax", "`scripts/` 下的 `.py`、`.sh` 语法正确"),
    ("prompt_budget", "命令、子代理、skill、规则片段的总体积在预算内"),
    ("private_name", "包名没被占用（只有普通用户上传才有这一项）"),
)


def _names(values) -> list[str]:
    return sorted(values)[:SNAPSHOT_MAX_NAMES]


def _declared_names(manifest, key: str) -> list[str]:
    return _names({str(item.get("name") or item.get("id") or "") for item in manifest.declared(key)})


def _pack_entry(repository, name: str) -> dict:
    versions = repository.versions(name)[:SNAPSHOT_MAX_VERSIONS]
    commands: set[str] = set()
    for version in versions:
        try:
            commands |= set(repository.manifest(name, version).items("commands"))
        except Exception:  # noqa: BLE001 - 坏掉的旧版本不影响下载，和静态检查里的处理一样
            continue
    entry = {"versions": versions, "stable": repository.latest(name, "stable"), "commands": _names(commands),
             "mcp_tools": [], "metrics": []}
    if entry["stable"]:
        try:
            manifest = repository.manifest(name, entry["stable"])
        except Exception:  # noqa: BLE001
            return entry
        entry.update(mcp_tools=_declared_names(manifest, "mcp_tools"), metrics=_declared_names(manifest, "metrics"))
    return entry


def _snapshot_names(repository) -> list[str]:
    # core 排在最前：按字母序可能落到上限之外，而节点包的依赖判断离不开它
    others = [name for name in repository.names() if name != builtin.CORE]
    return [builtin.CORE, *others][:SNAPSHOT_MAX_PACKS]


def platform_snapshot(manager, category: str | None = None) -> dict:
    """平台快照。只取公开的包：别人的私有包名不能发出去（ADR-0079 只归本人可见）。"""
    repository = manager.packs.repository
    manager.packs.core_version()  # 没有 stable core 时先从镜像导入
    stable = repository.latest(builtin.CORE, "stable")
    core_dir = repository.version_dir(builtin.CORE, stable)
    core_manifest = repository.manifest(builtin.CORE, stable)
    return {
        "category": category or "all",
        "kinds": list(_SKILLS[category]["kinds"]) if category else list(dict.fromkeys(
            kind for skill in _SKILLS.values() for kind in skill["kinds"])),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "kernel_api": mf.KERNEL_API,
        "page_api": mf.PAGE_API,
        "flow_api": mf.FLOW_API,
        "ui_api": mf.UI_API,
        "limits": {"zip_bytes": LIMITS["pack_private_upload_bytes"], "extracted_bytes": PRIVATE_MAX_EXTRACTED_BYTES,
                   "files": PRIVATE_MAX_FILES},
        "core": {
            "version": stable,
            "names": {key: sorted(values) for key, values in checks.declared_names(core_manifest, core_dir).items()},
            "probes": sorted(checks._flow_probes(core_dir, core_manifest)),
        },
        "packs": {name: _pack_entry(repository, name) for name in _snapshot_names(repository)},
    }


def _code(values) -> str:
    return "、".join(f"`{value}`" for value in values)


def _mib(size: int) -> str:
    return f"{size // (1024 * 1024)} MiB"


def protocol_markdown(snapshot: dict) -> str:
    limits = snapshot["limits"]
    rows = "\n".join(f"| `{check_id}` | {text} |" for check_id, text in _CHECK_NOTES)
    return f"""# 插件包协议

平台基础建模能力版本 `{snapshot['core']['version']}`。一个包是一个目录，根下有 `manifest.yaml`，
`contributes` 列出包带的内容，上传时按下面的检查项逐条查。

## 接口版本

| 接口 | 平台当前版本 | 清单字段 |
|---|---|---|
| 内核接口 | `{mf.KERNEL_API}` | `kernel_api`（必填），写 `">=1.0 <2.0"` 这样的范围 |
| 平台页面接口 | `{mf.PAGE_API}` | `page_api`（选页面时写） |
| 流程定义格式 | `{mf.FLOW_API}` | `flow.yaml` 的 `flow_api` |
| 包自带界面接口 | `{mf.UI_API}` | `contributes.editors[].ui_api` 或 `contributes.pages[].ui_api` |

## 清单字段

| 字段 | 说明 |
|---|---|
| `name` | 必填，2～40 位小写字母、数字、连字符，字母开头。保留名：{_code(checks.RESERVED_PACK_NAMES)} |
| `version` | 必填，语义化版本号，如 `0.1.0` |
| `kind` | 必填，{_code(mf.KINDS)}（`exporter` 没有开发 skill） |
| `category` | {_code(mf.CATEGORIES)}；缺省按 kind 取，`node` 归 `capability`，`knowledge` 缺省 `industry` |
| `label`、`description` | 插件中心显示的名字和一句话说明 |
| `kernel_api` | 必填，兼容的内核接口范围 |
| `page_api` | 兼容的平台页面接口范围 |
| `engines` | {_code(mf.ENGINES)}，缺省全部 |
| `depends` | 「包名: 版本范围」的映射 |
| `publisher` | `{{kind: tenant, label: 发布方}}`；是不是官方包看入库来源，写 `official` 也不算 |
| `changelog` | 这个版本的更新说明，显示在插件详情的版本记录里 |
| `converter` | 只有 `kind: provider` 写，清单顶层的段，不放进 `contributes`：`entry`、`types`、`license`、`default_for` |
| `contributes` | 包带的内容，见下一节 |

## contributes

- 列表字段：{_code(mf.LIST_FIELDS)}。
- 命令放 `commands/<名>.md`，子代理放 `agents/<名>.md`，skill 放 `skills/<名>/`，脚本放 `scripts/<文件名>`，声明的都要存在。
- 指向包内路径的字段：`flow`、`readme`、`knowledge_dir`，以及 `artifacts`、`views`、`docs`、`nodes` 的每一项，只能是包内相对路径。
- `pages`：可选平台内置页面 {_code(mf.BUILTIN_PAGES)}。隔离插件也可用独立页面 ID 和 `ui: <本包编辑器 id>` 引用自带编辑器，`page_api` 不低于 1.1。
  静态页面写 `{{id, entry: "ui/<id>/index.html", ui_api: ">=1.1 <2.0", capabilities: [...], read_kinds: [...]}}`，按包命名空间注册。能力只认 {_code(mf.PAGE_CAPABILITIES)}，条目类别只认 {_code(mf.CORE_ENTITY_TYPES)}。图标 `nav.icon` 只能选 {_code(mf.NAV_ICONS)}。
- `subpages`：挂在内核页面 {_code(mf.KERNEL_PAGES)} 下，`id` 只能选平台内置子页：{_code(mf.BUILTIN_SUBPAGES) or "现在没有，不要写"}。
- `hooks`：只能写 `PreToolUse`，每项有 `matcher` 和 `command`。
- `data`：插件数据 `[{{key, storage?}}]`，每个键可以独立配置存放方式。键是 1～40 位小写字母、数字或连字符，最多 {extensions.DATA_KEYS_MAX} 个。`storage: independent`（默认）在 `.ontology-state/packs/<包名>/<键>.json` 独立存放，不进版本及项目备份、克隆或迁移；`storage: versioned` 在 `.onto/data/<包名>/<键>.json` 保存，经平台写入事务产生项目版本，随版本回退及项目备份、克隆和迁移。插件页使用相同的数据接口，响应的 `storage` 表明生效配置。助手副本里的只读视图统一在 `.ontology-state/packs/`；候选方案仍写 `.ontology-state/packs-proposal/`，只有用户应用时才按所配置的方式保存。包清单仅提供默认值，项目所有者可在插件详情直接设置存放方式并迁移现有数据，不需要外部源码或重新导入。
- 知识包的数据字段 `knowledge_dir`、`concepts`、`checks`、`standards`、`reference_dir`、`library_dir`、`examples`：写法在行业包和系统包 skill 的参考文档里。
- `editors`：包自带界面，入口 `{mf.UI_DIR}/<id>/{mf.EDITOR_ENTRY_IFRAME}`，`{mf.UI_DIR}/` 只能放这些后缀的静态资源：{_code(checks.UI_STATIC_SUFFIXES)}。

## 不能碰的地方

- 写入范围不能碰：{_code(mf.PROTECTED_DIRS)}。
- 插件产物不能用五元组实体类型的名字：{_code(mf.CORE_ENTITY_TYPES)}。产物注册的 `format` 取 {_code(artifact_registry.FORMATS)}，字段 `type` 取 {_code(artifact_registry.FIELD_TYPES)}。
- 脚本名不能以 {_code(checks._KERNEL_SCRIPT_PREFIXES)} 开头，不能以 `_guard.sh` 结尾。
- `{mf.UI_DIR}/` 之外不能有前端代码：后缀 {_code(checks.FRONTEND_SUFFIXES)}，文件名 {_code(checks.FRONTEND_NAMES)}，目录 {_code(checks.FRONTEND_DIRS)}。

## 节点

- 什么时候要做 `need`：`required`（上导航栏、计入进度、没做时推荐）、`optional`（挂在前面最近的必需节点下面，可以跳过，不计入进度）、`{{when: <内核条件>}}`（条件成立时出现：`activated` 按本包的触发；`materials_added` 是上传了新资料、内核增量更新这一轮还没处理完，做完一次增量更新、发布过或用户选了「这一轮不处理」就不成立）、`{{required_when: <条件>, optional_when: <条件>}}`（按项目折算：第一个条件成立按 `required`，否则第二个成立按 `optional`，都不成立不出现；`optional_when` 可不写）。缺省 `required`。旧写法 `placement`、`section`、`optional`、`progress`、`visible_if` 还能装配，按映射折算成 `need`，新包不要再写。节点要写锚点 `after` 或 `before`。
- 主命令：`actions` 里第一个带 `command`（或 `page`）的动作，开始节点、自主构建都用它；`agent` 节点的主命令要是本包的命令。`entry` 不用再写。
- 节点名就是主命令名：主命令的叫法装配时换成节点 `title`，导航栏、全部命令、建议条、对话气泡都叫这一个名字。其余动作是变体，按钮名单独拿出来也要看得懂（写「追加资料分析」，不写「追加」），界面上不加节点名前缀。
- 范围限定 `confine`（`flow.yaml` 顶层，可选）：`{{scope_file: <路径>}}`。范围文件合入主线、`status` 是 `active` 时，基线提交里有、`editable` 里没有的本体条目助手不能写也不能删，新增条目不限；范围文件只能在它所属节点的命令运行时写。一次装配最多一个包声明。
- 触发 `activation`（`flow.yaml` 顶层，可选）：`{{event: materials_added, requires: [<本包探针>], session: <这一轮的状态文件>}}`。用户上传资料时前提成立就算触发，节点写 `need: {{when: activated}}` 只在触发后、这一轮开着时出现，出现且没做完时下一步先推它；`session` 文件的 `status` 是 active 算这一轮开着，`covers`（确认时的主线提交）包含触发时的提交算处理过，基线（`baseline.commit`）之后发布过算这一轮结束。`confine` 加 `lock_on_activation: true`：触发后、范围确认前已有条目全部只读。
- `autobuild`：上传的包的节点缺省不进自主构建，要进写 `autobuild: true`，上传检查会列出来给审核的人看；`autobuild: false` 让节点总不进自主构建（要用户给输入才能做的节点）。
- 节点类型 `kind`：`agent`（缺省）、`script`、`human`。
- `stale_on`、`requires` 里的产物类别：{_code(KIND_DIRS)}。
- `done` 能用本包的探针和基础建模能力的探针：{_code(snapshot['core']['probes'])}。
- `kind: node` 的 `contributes` 只能有：{_code(checks.NODE_PACK_ALLOWED)}。

## 生效时机

{"、".join(f"`{kind}` {mf.EFFECTIVE[level]}" for kind, level in mf.HOT_LEVELS.items())}。

## 上传限制

zip ≤ {_mib(limits['zip_bytes'])}，解压后 ≤ {_mib(limits['extracted_bytes'])}，≤ {limits['files']} 个文件。
提示词（命令、子代理、skill、规则片段）合计超过 {checks.PROMPT_SOFT_BYTES // 1024} KiB 给警告，超过 {checks.PROMPT_HARD_BYTES // (1024 * 1024)} MiB 失败。

## 静态检查项

| id | 查什么 |
|---|---|
{rows}

`pack_tool.py check` 跑同一份检查，平台已有的包、基础建模能力的命令和探针取自 `platform.json`。

## 离线查不了的

这些项 `pack_tool.py` 单独列成「上传时检查」，不算通过，结果看上传后的报告：

- 包名有没有被别的用户的私有包占用；公开包的名字离线能查。
- 这个版本是不是已经装过。
- `depends` 依赖的包不在公开包里时，它是不是开发者自己装过的私有包。
- 本机 Python 版本和平台（Python {snapshot['python']}）不同时，脚本语法以平台为准；本机没有 bash 时，`.sh` 语法没查。
"""


def source_connectors(repository) -> list[str]:
    """能在「接入数据源」里选的连接器（ADR-0104）：随网关交付的官方连接器，加管理员信任过的。只看清单，不连网关。"""
    from .. import datasources

    out = []
    for name in repository.names():
        version = repository.latest(name, "stable")
        try:
            manifest = repository.manifest(name, version) if version else None
        except Exception:  # noqa: BLE001 - 坏掉的包不影响别的
            continue
        if manifest is None or manifest.kind != "provider" or not isinstance(manifest.raw.get("source"), dict):
            continue
        if repository.is_builtin(name, version) or version in datasources.trusted(repository, name):
            out.append(manifest.label or name)
    return sorted(out)


def plugin_mode_brief(manager) -> str:
    """插件助手规则里「能做哪几类」一节（ADR-0087）：和开发 skill 的说明同一处来源，平台能力变了一起变。"""
    lines = [f"- `{category}` {_SKILLS[category]['label']}：{_SKILLS[category]['trigger']}。读 "
             f"`.claude/plugin-dev/{category}/SKILL.md`。" for category in PLUGIN_MODE_CATEGORIES]
    manager.packs.core_version()  # 官方连接器随镜像入库
    sources = source_connectors(manager.packs.repository)
    for category in CATEGORIES:
        if category in PLUGIN_MODE_CATEGORIES:
            continue
        note = _SKILLS[category]["plugin_mode"].replace("{sources}", f"（现在能选：{'、'.join(sources)}）" if sources else "")
        lines.append(f"- {_SKILLS[category]['label']}：{_SKILLS[category]['trigger']}的需求，{note}")
    return "\n".join(lines)


def _skill_markdown(template: str, category: str) -> str:
    skill = _SKILLS[category]
    text = template.replace("{{category}}", category)
    for key in ("label", "trigger", "ask", "kind_choice", "init_kind", "closing"):
        text = text.replace("{{" + key + "}}", skill[key])
    return text


def checker_files() -> dict[str, bytes]:
    from ..onto_mcp.definitions import TOOLS

    app_dir = Path(__file__).resolve().parents[2]
    out = {f"scripts/checker/{rel}": (app_dir / rel).read_bytes() for rel in CHECKER_SOURCES}
    out.update({f"scripts/checker/{package}__init__.py": b"" for package in _CHECKER_PACKAGES})
    # checks、extensions 懒加载这两个模块，原模块拖着半个后端；离线只用到这两个常量，生成离线工具时写入字面量
    out["scripts/checker/services/flow/state.py"] = (
        "# 随平台生成：平台的产物类别，节点声明的 stale_on、requires 只能用这些\n"
        f"KIND_DIRS = {pprint.pformat(KIND_DIRS, sort_dicts=False)}\n").encode("utf-8")
    out["scripts/checker/services/onto_mcp/definitions.py"] = (
        "# 随平台生成：平台内置 MCP 工具名，包声明的工具不能重名\n"
        f"TOOLS = dict.fromkeys({pprint.pformat(sorted(TOOLS))})\n").encode("utf-8")
    return out


def skill_files(manager, category: str) -> dict[str, bytes]:
    """按分类装配工作台内置开发 Skill（ADR-0087）。"""
    if category not in _SKILLS:
        raise PackError("not_found", "这个分类没有开发 skill", 404)
    static = Path(manager.assets_dir) / ASSET_DIR
    snapshot = platform_snapshot(manager, category)
    files: dict[str, bytes] = {
        "SKILL.md": _skill_markdown((static / "SKILL.md").read_text(encoding="utf-8"), category).encode("utf-8"),
        "platform.json": json.dumps(snapshot, ensure_ascii=False, indent=1).encode("utf-8"),
        "references/protocol.md": protocol_markdown(snapshot).encode("utf-8"),
        f"references/{category}.md": (static / "references" / f"{category}.md").read_bytes(),
        "scripts/pack_tool.py": (static / "scripts" / "pack_tool.py").read_bytes(),
        **checker_files(),
    }
    files.update(example_files(static, category))
    return files


def example_files(static: Path, category: str) -> dict[str, bytes]:
    examples = static / "examples" / category
    files = {}
    for path in sorted(examples.rglob("*")):
        rel = path.relative_to(examples).as_posix()
        if path.is_file() and "__pycache__" not in rel and path.name != ".DS_Store":
            files[f"references/examples/{rel}"] = path.read_bytes()
    return files


def build_download(manager) -> tuple[str, bytes]:
    assets = Path(manager.assets_dir)
    prefix = DOWNLOAD_SKILL + "/"
    with zipfile.ZipFile(assets / f"{DOWNLOAD_SKILL}-base.zip") as template:
        files = {name.removeprefix(prefix): template.read(name)
                 for name in template.namelist() if name.startswith(prefix) and not name.endswith("/")}

    snapshot = platform_snapshot(manager)
    bridge = json.loads(files["references/bridge.json"])
    bridge.update(ui_api=mf.UI_API, bridge_capabilities=page_bridge.CAPABILITIES,
                  page_capabilities=list(mf.PAGE_CAPABILITIES))
    snapshot.update(bridge)
    files["references/bridge.json"] = json.dumps(bridge, ensure_ascii=False, indent=2).encode("utf-8")
    files["platform.json"] = json.dumps(snapshot, ensure_ascii=False, indent=1).encode("utf-8")
    files["references/protocol.md"] = protocol_markdown(snapshot).encode("utf-8")
    static = assets / ASSET_DIR
    files["scripts/pack_tool.py"] = (static / "scripts/pack_tool.py").read_bytes()
    files.update(checker_files())
    for category in CATEGORIES:
        ref = f"references/{category}.md"
        files[ref] = (static / ref).read_bytes()
        files.update(example_files(static, category))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for rel, data in sorted(files.items()):
            info = zipfile.ZipInfo(prefix + rel)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return f"{DOWNLOAD_SKILL}.zip", buffer.getvalue()
