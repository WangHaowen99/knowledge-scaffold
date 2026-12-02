# 能力包（capability）与节点包（node）

**结论先说**：给助手加命令、子代理、skill、脚本、模板或提示规则时用能力包；要在建模流程里多一个节点时用节点包。两种包的文件都按原相对路径复制到项目的 `.claude/`，下一条消息生效。节点包比能力包严：只能带命令、子代理、脚本、模板、参考、文档和流程声明。

名字规则、取值列表、受保护目录、图标集等常量都见 protocol.md，本文不重抄。

## 1. 选包类型

| 开发者要做的事 | 用哪种 | 骨架 |
|---|---|---|
| 加命令、子代理、skill、脚本、模板、参考、提示规则 | `kind: capability` | `examples/capability/sample-notes/` |
| 让内置页显示自己的数据（产物登记、视图） | `kind: capability` | 同上，再加第 8、9 节的内容 |
| 在流程里加一步：校验后复核、发布前确认、脚本统计 | `kind: node` | `examples/capability/sample-review/` |
| 既要流程节点，又要 skill、页面或产物登记 | 拆成一个节点包和一个能力包 | 上面两个都用 |

`pack_tool.py init <名字> --kind capability`（或 `--kind node`）复制骨架，把 `sample-notes`、`sample_notes` 这类字样全部换成新名字。改完名字后要改的：`label`、`description`、命令正文、脚本逻辑、节点的 `title` 和挂载位置。`checksums.sha256` 由 `pack_tool.py build` 生成，不手写。

## 2. 清单

```yaml
name: sample-notes
version: 0.1.0
kind: capability
category: capability
label: 纪要术语整理
description: 从会议纪要提取术语，按模板写成术语表。
publisher: {kind: tenant, label: ""}
kernel_api: ">=1.0 <2.0"
engines: [claude, jiuwen]
changelog: 首个版本。
contributes:
  commands: [sample-notes-run]
  agents: [sample-notes-agent]
  skills: [sample-notes-terms]
  scripts: [sample_notes_terms.py]
  templates: [sample-notes-glossary.md]
```

| 字段 | 要点 |
|---|---|
| `name` | 格式和保留名见 protocol.md；已被别的包占用时私有上传不通过 |
| `version` | semver；同一版本不能重复入库，改了内容就升版本 |
| `kernel_api` | 必填，写成范围 |
| `engines` | 缺省同时支持两个引擎 |
| `publisher` | 只用于显示，写 `official` 也不算官方包 |
| `category` | `kind: node` 时固定归为 `capability` |

## 3. 各项一览

所有落点都相对项目根目录。`.claude` 是指向装配目录的软链，每次装配重建，产物不能写在这里，写 `ext/<包名>/` 或 `reports/`。

| 项 | `contributes` 写法 | 包内文件 | 装配后落点 | 助手怎么用 | 静态检查挡什么 |
|---|---|---|---|---|---|
| 命令 | `commands: [sample-notes-run]` | `commands/<名>.md` | `.claude/commands/<名>.md` | 输入 `/<名> 参数` | 缺文件；没带 `<包名>-` 前缀；与 core 或别的包重名 |
| 子代理 | `agents: [sample-notes-agent]` | `agents/<名>.md` | `.claude/agents/<名>.md` | 命令里写明读这个文件并派出 | 缺文件；与 core 重名 |
| skill | `skills: [sample-notes-terms]` | `skills/<名>/SKILL.md` | `.claude/skills/<名>/SKILL.md` | 按 `description` 选用，或命令里写路径要求读 | 缺目录；与 core 重名 |
| 脚本 | `scripts: [sample_notes_terms.py]` | `scripts/<名>` | `.claude/scripts/<名>` | `python3 .claude/scripts/<名>` | 缺文件；语法错误；用了守卫保留名；与 core 重名 |
| 模板 | `templates: [sample-notes-glossary.md]` | `templates/<名>` | `.claude/templates/<名>` | 命令或子代理里写路径 | 只查名字格式，缺文件不报 |
| 参考 | `reference: [sample-notes-guide.md]` | `reference/<名>` | `.claude/reference/<名>` | 同模板 | 同模板 |
| 文档 | `docs: [SAMPLE-NOTES-GUIDE.md]` | 包内相对路径 | `.claude/<同一路径>` | 同模板 | 路径越界 |
| 常驻规则 | `rules: [sample-notes-rules.md]` | 包内相对路径 | 拼进工作区 `CLAUDE.md` | 每轮都在上下文里 | 计入提示词预算 |
| 提示规则 | `prompts: [...]` | 写在清单里 | 不落文件 | 用户消息命中时注入 | 写错的正则不报错，运行时跳过并记日志 |

**文件名都带包名前缀。** 静态检查只拦命令重名；模板、参考、文档撞路径时上传和安装都能过，到启用后到的那个包才返回 409 `pack_incompatible`。

**有文件没声明**只给 warn，文件照样会被复制，但清单不能反映包内容，发布前要补全。

命令、子代理、skill、规则合计有体积上限，见 protocol.md。

## 4. 命令、子代理、skill

命令是一段带 frontmatter 的 Markdown，`$ARGUMENTS` 是用户输入的占位，样板见 `sample-notes/commands/sample-notes-run.md`。`description`、`argument-hint` 显示给用户，`allowed-tools` 可选。参数为空时怎么办要写进正文，否则助手会自己猜。

子代理不用预注册。命令里这样写，两个引擎都能执行（jiuwen 引擎用 general-purpose 子代理承接）：

```markdown
读 `.claude/agents/sample-notes-agent.md`，作为子代理（Task）的 prompt 派出，把纪要路径和候选术语一起交给它。
```

子代理文件可以没有 frontmatter，也可以写 `name`、`description`、`tools`。文件末尾写清要返回什么，只返回结论和文件路径，全文留在产物里。

skill 的 `SKILL.md` 必须有 `name` 和 `description`，`description` 写清何时使用。要保证被读到时，在命令或子代理里写出路径，`sample-notes-agent.md` 就是这样做的。

## 5. 脚本

在命令里按 `python3 .claude/scripts/<名>` 调用，运行环境是助手所在的工作区，当前目录是项目根目录。

- 只用标准库；用第三方包时要确认运行环境里有。
- 输出给助手看的内容要限量，例如只输出前 20 条和总数。`sample_notes_terms.py` 是样板。
- 想写报告时把路径作为参数传入，写到 `ext/<包名>/` 或 `reports/`。
- 脚本名不能和内核守卫同名，规则见 protocol.md。

节点里的脚本运行方式不同，见第 11 节。

## 6. 提示规则（prompts）

会话宿主在两轮之间用 `match` 里的正则匹配用户消息，命中就把 `text` 注入给助手。两个引擎都拿得到。

```yaml
# manifest.yaml 的 contributes 追加（提示规则）
prompts:
  - id: sample-notes-hint
    match: ["会议纪要"]
    text: >-
      用户提到了会议纪要。需要整理术语时，用 /sample-notes-run 加纪要路径。
```

`match` 里任一条命中就注入，相同文本去重。匹配面要窄，`text` 要短：命中一次就占一次上下文。每轮都要遵守的约定才写 `rules`，只在特定说法下需要的写 `prompts`。

## 7. 页面

页面选内置页（id 和可用图标见 protocol.md），或者上传包用自带页面（见下面「自带页面」）。前端代码只能在 `ui/` 下，`ui/` 之外出现前端文件直接 fail，租户包的 html 也不能带脚本。

```yaml
# manifest.yaml 的 contributes 追加（页面）
pages:
  - id: scenarios
    page_api: ">=1.0 <2.0"
    nav: {title: 术语表, icon: book, order: 3}
    data: {artifacts: [sample-notes.term]}
    actions:
      - {id: run, label: 整理纪要, command: /sample-notes-run, hint: 带上纪要路径}
```

- `data` 决定页面读什么：`artifacts`、`reports`、`nodes`。
- `actions` 的 `command` 是点按钮时发给助手的命令，`hint` 是提示语。
- `badge: inbox` 显示待处理数。
- 同一个页面 id 先到先得：两个启用的包都选 `scenarios` 时，后到的不显示，用之前要确认项目里没有别的包占用。
- 子页写 `subpages: [{parent, id, title}]`，`parent` 和 `id` 都只能是内置值；现在没有内置子页可选，见 `protocol.md`。

### 自带页面（上传包，页面接口 1.1）

内置页不够用时，上传包可以带自己的页面：页面就是本包的一个编辑器，在不同源的 iframe 里跑，经窄接口和平台通信。

```yaml
# manifest.yaml
page_api: ">=1.1 <2.0"
contributes:
  editors:
    - {id: page, title: 术语整理, ui_api: ">=1.1 <2.0"}
  pages:
    - {id: terms, nav: {title: 术语整理, icon: book, order: 3}, ui: page}
  uploads:   # 可选：页面上传的输入，落在 ext/<包名>/uploads/<id>/，助手只读
    - {id: inputs, title: 输入知识包, kind: knowledge-package, max: 10}
```

- 入口 `ui/<编辑器 id>/index.html`，`ui/` 里只放 html、js、css、json、图片、字体；脚本写成外部文件，不能内联，不能 fetch。
- 握手：页面往父窗口发 `{onto_ui: "1.1", connect: true}`，平台转交一个 MessagePort，之后请求 `{onto_ui, id, method, params}`、
  回应 `{onto_ui, id, ok, result | error}`、推送 `{onto_ui, event, data}` 都走这个端口。
- 方法：`context.get`、`theme.get`、`artifact.list / read / save`（只限本包登记的产物）、`chat.command`（只限本包命令，参数是
  短的单行值，5 秒一条）、`upload.list / put / delete`（`put` 传 `{slot, name, data: ArrayBuffer}`，≤50 MB；知识包按平台的知识包
  校验，只留本体文本）、`file.download {path}`（`ext/<包名>/` 下已提交的文件，目录打 zip）、`studio.open {kind, key}`、
  `command.tasks`（本页发出、还在跑的命令）。推送：`artifact.changed`、`upload.changed`、`command.progress`、`readonly.changed`。
- 页面读不到 `ontology/` 的条目；要在页面上列本体条目，让命令另写一份本包的产物当清单。
- 样式自己画，配色用 `theme.get` 给的变量。

## 8. 产物登记

产物登记告诉平台某类文件的结构，内置页才能列出、编辑、校验它。文件放 `ext/<包名>/` 下。

```yaml
# artifacts/sample-notes-term.yaml
type: sample-notes.term
title: 术语
path: ext/sample-notes/terms/{key}.md
format: md-frontmatter
key: filename
schema:
  version: "1"
  fields:
    - {name: title, type: text, label: 术语, required: true}
    - name: state
      type: enum
      label: 状态
      required: true
      enum:
        - {value: confirmed, label: 已确认, tone: green}
        - {value: pending, label: 待确认, tone: gray}
    - {name: object, type: ref, label: 关联对象, required: false}
sections: [释义, 来源]
refs:
  - {field: object, kind: object}
status: {field: state, map: {confirmed: 已确认, pending: 待确认}}
index: ext/sample-notes/index/terms.jsonl
```

清单里声明：

```yaml
# manifest.yaml 的 contributes 追加（产物与视图）
artifacts: [artifacts/sample-notes-term.yaml]
views: [views/sample-notes-term.yaml]
```

| 规则 | 说明 |
|---|---|
| `type` | 写成 `<包名>.<名字>`，不能和五元组重名 |
| `path` | 只有一个 `*` 或 `{key}`，租户包必须在 `ext/<包名>/` 下 |
| `format`、字段 `type` | 取值见 protocol.md |
| `refs` | `kind` 只能是五元组之一 |
| `index`、`extras` | 只能是 `ext/<包名>/` 下的 `.jsonl` |
| `schema` | 可以内联，也可以写成包内文件路径 |

装配时这些 yaml 也会复制到 `.claude/` 对应路径。

## 9. 视图与扩展项

视图挂在产物类型上，决定列表、详情、卡片显示哪些字段。

```yaml
# views/sample-notes-term.yaml
artifact: sample-notes.term
list: {columns: [title, state, object], filters: [state]}
detail: {layout: sections, side: [state, object]}
card: {title: title, chips: [state]}
```

`artifact` 必须是本包登记的类型；`card` 的 `chips`、`fields` 各最多 4 个。

扩展项写在 `contributes` 下，声明了任意一项才会检查。

```yaml
# manifest.yaml 的 contributes 追加（扩展项）
entries:
  - {id: quick-run, kind: quick_action, label: 整理纪要, command: /sample-notes-run}
gates:
  - id: term-short
    label: 术语名不超过 20 字
    artifact: sample-notes.term
    on: [save]
    level: error
    rules:
      - {field: title, max_length: 20}
config:
  - {key: max_terms, label: 每次最多收录几条, type: int, default: 20, min: 1, max: 100}
metrics:
  - {name: terms_added, help: 收录的术语数, type: counter}
alerts:
  - {id: empty-rate, name: 空结果比例, condition: "empty_rate > 20%", window: 1h, level: warning, runbook: 检查纪要格式}
mcp_tools:
  - {name: terms, title: 列出术语, artifact: sample-notes.term, mode: list}
  - {name: term, title: 读取术语, artifact: sample-notes.term, mode: get}
```

| 项 | 作用 | 静态检查挡什么 | 私有包 |
|---|---|---|---|
| `entries` | `quick_action` 显示在输入框旁；`extra_action` 显示在插件页页头，包要有页面 | `command` 不是本包命令 | 生效 |
| `gates` | 在 `save`、`commit`、`publish` 时查本包产物；`rules` 每条有 `field` 加 `required`、`in`、`max_length`、`ref_exists` 之一 | `artifact` 不是本包类型；`min_count`、`ratio` 没配 `on: [publish]` | 生效 |
| `config` | 登记配置项，全名 `<包名>.<key>`；`type: enum` 要写 `choices` | `key` 格式、类型不认识 | 不生效 |
| `metrics` | 登记指标，全名 `onto_pack_<包名下划线化>__<name>` | 名字格式、含 `__`、类型不认识 | 不生效 |
| `alerts` | 登记告警，要有 `id`、`condition`；`auto_action` 只能是 `breaker` | 缺字段、级别不认识 | 不生效 |
| `mcp_tools` | 给外部调用方读本包产物，全名 `<包名>__<name>`；`mode` 取 `list` 或 `get` | `artifact` 不是本包类型 | 生效 |

`config`、`metrics`、`alerts` 是全局注册项，只有管理员发布成公开包后才生效。

### 插件数据

插件页需要保存数据时，在清单里逐键选择独立存储或版本化保存：

```yaml
# manifest.yaml 的 contributes 追加（插件数据）
data:
  - {key: groups, storage: independent}
  - {key: catalog, storage: versioned}
```

- 键 1～40 位小写字母、数字或连字符，一个包最多 20 个；每项可写 `key`、`storage`。未声明 `storage` 时默认 `independent`。
- `independent`：正式数据在 `.ontology-state/packs/<包名>/<键>.json`，不进 Git、不产生版本，不随项目备份、克隆、迁移及版本回退。适用于规则分组、标记和视图设置。
- `versioned`：正式数据在 `.onto/data/<包名>/<键>.json`，页面保存或确认应用通过平台事务提交，只提交当前数据键，随项目版本回退、备份、克隆和迁移恢复。
- 值的格式由包自己定，使用相同的插件数据接口；响应的 `storage` 表示当前配置。包停用后两种数据都保留，再启用后恢复访问。配置不会自动扩展知识包发布格式。
- 包脚本可以读 `.ontology-state/packs/<包名>/<键>.json`（只读，`{revision, value, …}`），只能把结果写成待确认方案
  `.ontology-state/packs-proposal/<包名>/<键>.json`：`{"base_revision": <读到的 revision>, "created_at": "…", "value": …, "summary": {…}}`，
  用户在插件页点「应用」后才按清单配置生效；候选方案本身不纳入 Git，再写一次会覆盖上一份方案。
- 两种模式都向助手副本的上述只读路径同步数据，脚本不必按正式存储位置分支。不要直接改正式数据或快照，写入由平台处理。
- 包清单提供默认值。用户可在平台插件详情的“本项目的数据存放方式”中逐键设置，点击保存时平台迁移已有数据，不需要外部插件源码或重新导入。当前有运行任务或候选方案时先完成任务再切换。

## 10. 节点包：结构与清单

节点包的 `contributes` 只能写 `commands`、`agents`、`scripts`、`templates`、`reference`、`nodes`、`flow`、`readme`、`docs`，不能带 `skills/`、`ui/`、`settings.json`，至少声明一个节点。

清单和能力包的差别是 `kind` 与 `contributes`，完整写法见 `sample-review/manifest.yaml`：

```yaml
# 节点包 manifest.yaml 的差别部分
kind: node
contributes:
  commands: [sample-review-run]
  scripts: [sample_review_stats.py]
  flow: flow.yaml
  nodes: [sample-review.check, sample-review.stats]
```

`flow.yaml` 顶层字段：

| 字段 | 写法 | 说明 |
|---|---|---|
| `requires_flow` | `core>=0.3` | 必须以 `core` 开头；仓库里要有满足它的 core 版本。挂在主线节点上时不要写得比 0.3 低，0.3 起才有 `core.validate`（`core.object`、`core.operation` 在旧版 core 里按别名认成建模节点） |
| `probes` | 见下文 | 探针名不能和已有的重复，用 `<包名下划线化>_` 开头 |
| `commands` | `sample-review-run: {node: sample-review.check, requires: []}` | 把命令关联到节点，运行时节点才显示进行中。键写命令全名；目标节点必须存在 |
| `nodes` | 见下文 | 节点列表 |
| `hooks` | `{id: <包名>.<名>, title, node, when: before, command: /本包命令}` | 节点钩子：这个节点的命令运行前后提示助手多做一步 |

探针判断节点是否完成，写法有三种：

```yaml
probes:
  sample_review_check: {files: [reports], glob: sample-review-check.md}  # 目录里有匹配的文件
  sample_review_todo: {pending: [reports], glob: sample-review-*.md}     # 文件里还有 [ ]
  sample_review_tag: {tags: "release/*"}                                 # 有匹配的 git 标签
```

`files` 探针不计隐藏文件和 `index.md`。节点的 `done` 里可以用本包或 core 的探针，`!名字` 表示取反。core 的探针名见 protocol.md。

节点字段：

| 字段 | 说明 |
|---|---|
| `id` | `<包名>.<名字>` |
| `title` | 必填，节点名，用动宾结构。节点名就是主命令名：导航栏、全部命令、建议条、对话气泡都叫它，主命令的 `label` 装配时换成它 |
| `kind` | `agent`、`script`、`human` |
| `need` | 什么时候要做：`required`（缺省，上导航栏、计入进度、没做时推荐）、`optional`（挂在前面最近的必需节点下面，可以跳过，不计入进度）、`{when: activated}`（触发后才出现，见第 12 节） |
| `actions` | 节点上的按钮 `[{label, command}]`；第一个是主命令，开始节点、自主构建都发它，`agent` 节点的主命令要是本包命令。其余是变体，按钮名单独拿出来也要看得懂（写「追加资料分析」，不写「追加」），界面上不加节点名前缀 |
| `after`、`before` | 挂载锚点，至少写一个 |
| `display_after` | 只影响显示顺序 |
| `blocks` | 被它挡住的节点，发布关卡写 `[core.publish]` |
| `done` | 完成条件，探针名列表 |
| `stale_on` | 这些类别的内容改了，节点变成过期；类别见 protocol.md |
| `produces` | `[{path, kind}]`，节点产出；不能碰受保护目录 |
| `writes` | 节点会改但不算产出的路径 |
| `autobuild` | 上传的包的节点缺省不进自主构建；要进写 `true`，上传检查会列出来给审核的人看 |

旧写法 `placement`、`section`、`optional`、`progress`、`visible_if`、`preempt`、`entry` 还能装配（折算成 `need` 和主命令），新包不要再写。

## 11. 节点包：三类节点

| `kind` | 必填 | 怎么跑 |
|---|---|---|
| `agent` | 主命令（`actions` 第一项的 `command`），且是本包命令 | 用户在面板点动作或输入命令，助手按命令干活 |
| `script` | `script.name`（本包脚本）、`script.output` | 面板启动，在沙箱里跑，标准输出写进 `script.output` |
| `human` | `decision.title`、至少 2 个带 `id` 的 `options`、`decision.record` | 面板弹决策卡，回答写进 `record` 文件 |

`script.output` 和 `decision.record` 必须落在本节点的 `produces` 或 `writes` 里。

`agent` 和 `script` 节点的完整写法见 `sample-review/flow.yaml`。样例里没有的人工关卡这样写，`sample_review_approve` 要在 `probes` 里声明：

```yaml
# flow.yaml 的 nodes 追加（human 关卡）
- id: sample-review.approve
  title: 确认命名结论
  kind: human
  after: sample-review.check
  blocks: [core.publish]
  done: [sample_review_approve]
  produces:
    - {path: reports/sample-review-approve.md, kind: report}
  decision:
    title: 命名复核的结论是否接受
    background: 复核报告在 reports/sample-review-check.md
    options:
      - {id: accept, label: 接受, consequence: 进入发布}
      - {id: rework, label: 退回, consequence: 回到建模修改}
    record: reports/sample-review-approve.md
```

脚本节点的运行环境和第 5 节不同：

- 平台按 `script.inputs` 收集文件，打包成 `inputs/<相对路径>`，在沙箱里执行 `python3 -u <脚本> inputs [script.args...]`。
- 不联网，只能用标准库或沙箱里已有的包。
- 限制：输入最多 200 个文件，打包后不超过 96KB；运行不超过 20 秒；标准输出不超过 1500 字符，超了算失败。
- `inputs` 不能读 `.git`、`.claude`、`.onto`、`.ontology-state`。
- `inputs` 是相对工作区的 glob：`*` 不跨目录，`**` 递归。对象和操作可能放在子目录里，要写全：`ontology/object/**/*.md`、`ontology/operation/**/*.md`。
- 脚本不写文件，结果全打到标准输出，平台写进 `script.output` 并提交。
- 沙箱不可用时返回 503，不会回退到本机运行。

### 检查类节点（按规则查本体，没过挡住发布）

规则确定的检查（每个对象都标了主键、英文名不为空、名字合格式）用 `script` 节点，规则只写在脚本里：

```yaml
# flow.yaml（检查类节点）
probes:
  my_check_report: {files: [reports], glob: my-check.md}   # 报告在
  my_check_open: {pending: [reports], glob: my-check.md}   # 报告里还有没过的条目
nodes:
  - id: my-check.run
    title: 检查对象主键
    kind: script
    after: core.validate
    blocks: [core.publish]
    done: [my_check_report, "!my_check_open"]
    stale_on: [object]
    produces:
      - {path: reports/my-check.md, kind: report}
    script:
      name: my_check.py
      inputs: ["ontology/object/**/*.md"]
      output: reports/my-check.md
```

- 脚本从 `sys.argv[1]` 取根目录，只读这个根下的文件。沙箱传 `inputs`，下面的相对路径和工作区一样（`inputs/ontology/object/…`）。
- 报告第一行写结论（「10 个对象，2 个没标主键」）；每个没过的条目写一行 `- [ ] 读者：没标主键`，过了的不写 `[ ]`。
  条目多时只列前 20 条和总数，标准输出不超过 1500 字符。
- 有没过的条目也照常退出码 0：报告写进 `script.output`，`my_check_open` 成立，节点不算完成，发布被挡；改好本体再跑一次，
  报告里没有 `[ ]` 了才放行。退出码非 0 表示脚本自己出错，平台不写报告，上一次的报告留着。
  `reports/` 下报告里的 `[ ]` 也算「校验」的待审阅条目（和 `sample-review` 一样），改好再跑后两处一起恢复。
- 想让用户在对话里也能说「跑一下这个检查」，加一条命令，正文只写：运行 `python3 .claude/scripts/my_check.py .`
  （当前目录是项目根，结构和沙箱的 `inputs` 一样），把标准输出原样写进 `reports/my-check.md`，告诉用户第一行的结论。
  命令正文里不另写一遍规则：两处各写一份，改了一处另一处就对不上。命令在 `flow.yaml` 的 `commands` 里关联到这个节点。
- 写完先在工作区跑 `python3 scripts/my_check.py <项目根>` 看结论。按现在的本体查不出问题时，在系统临时目录按同样的目录结构
  造一个违反规则的合成样例再跑，确认报告里出现 `- [ ]`。

要做语义判断的检查（叫法是不是业务名词、两个对象是不是同一个概念）用 `agent` 节点，命令写判断要点，见 `sample-review.check`。

## 12. 节点怎样进主流程

启用节点包时，平台把包的 `flow.yaml` 和 core 的流程组装成一份，写到 `.claude/flow.yaml`（JSON 写法），节点带 `pack` 字段。

| 字段 | 效果 |
|---|---|
| `after: core.validate` | 加一条边。上游确认或过期后，本节点变成可开始；上游是没做完的可选节点时继续往上找 |
| `after: [trace.trace, core.validate]` | 取第一个存在的锚点，用于上游包可能没启用的情况 |
| `before: core.publish` | 只加一条边。没写 `after` 时节点一开始就可开始 |
| `blocks: [core.publish]` | 本节点没确认时目标节点被挡住，并进入发布关卡 |

**范围限定 `confine`（`flow.yaml` 顶层，可选）。** 写 `confine: {scope_file: <包的状态目录>/scope.json}`：范围文件合入主线、`status` 是 `active` 时，基线提交（`baseline.commit`）里有、`editable` 里没有的本体条目助手不能写也不能删，没有命令在跑时也一样；新增条目不限，网页上人工编辑不限。只认主线上的范围文件，副本里改它扩大不了范围；范围文件只能在它所属节点的命令运行时写。停用包就解除。一次装配只能有一个包声明，范围文件要落在本包某个节点的 `produces` 里。领域包扩展（`domain-extend`）是现成的例子。

**触发 `activation`（`flow.yaml` 顶层，可选）。** 节点不该一直在流程里、要等某件事发生才出现时用：

```yaml
activation:
  event: materials_added         # 内核给的事件，现在只有这一个：用户在平台上传了资料
  requires: [my_has_entries]     # 事件发生时要满足的探针，只能写本包声明的
  session: my-pack/scope.json    # 这一轮的状态文件，要在本包节点的 produces 里
confine: {scope_file: my-pack/scope.json, lock_on_activation: true}  # 可选：触发后、范围确认前已有条目全部只读
nodes:
  - id: my-pack.scope
    need: {when: activated}      # 只在触发后、这一轮开着时出现；出现且没做完时下一步先推它
```

状态文件是 JSON：`status` 是 `active` 算这一轮开着；`covers`（确认时的主线提交）包含触发时的提交算这次触发处理过；`baseline.commit` 之后发布过算这一轮结束。
探针写 `{kernel: session_open, session: <路径>}` 判断这一轮开没开着，节点完成判定带上它，上一轮留下的文件才不会让新一轮的节点直接算完成。启用插件之前上传的资料不触发。

**`autobuild: false`** 让自主构建跳过这个节点，用于要用户先给输入才能做的节点（上传的包不写也不进）。

**动作的条件 `when`**（`actions` 里每一项可选）：探针名列表，`!名字` 取反，都成立时这个动作才出现在建议条和面板上，如 `{label: 追加资料分析, command: …, when: [research_report]}`。用到的探针要在本包或 core 的 `probes` 里声明。

**`need: required` 不挡发布。** 上面的 `sample-review.check` 挂在 `core.validate` 之后，和场景模拟并列；没做完时发布照样可以进行。要挡发布必须写 `blocks`。

锚点用主线节点 `core.research`、`core.object`、`core.operation`、`core.validate`、`core.publish`，或别的包的节点 id。`core.model`、`core.consistency` 这类旧名字不写进新包。

| `need` | 用途 | 常配 |
|---|---|---|
| `required` | 流程里必做的一步 | `after` |
| `optional` | 可以不做，挂在前面最近的必需节点下面 | `after` |
| `required` + `blocks` | 发布关卡 | `after`、`blocks: [core.publish]` |
| `{when: activated}` | 触发后才出现 | 顶层 `activation`、`after` |

这些情况上传和安装都能过，启用时才返回 422 `flow_assembly_failed`：

- 锚点不存在，或节点之间成环。
- 两个节点的 `produces` 重叠。通配互相匹配也算重叠，所以样例用精确文件名。core 占了 `reports/*-rule.md` 和 `reports/*-semantic.md`。
- 探针名、`commands` 的键和已有的重复。
- 不止一个包声明了 `confine`，或范围文件不在声明它的包的 `produces` 里。

## 13. 启用后核对

| 看什么 | 位置 | 期望 |
|---|---|---|
| 命令、子代理、脚本、模板 | `.claude/commands/`、`agents/`、`scripts/`、`templates/` | 文件都在 |
| 节点 | `.claude/flow.yaml` 的 `nodes` | 有包的节点，`pack` 是包名 |
| 节点顺序 | 流程面板 | `sample-review.check` 在 `core.validate` 之后 |
| 完成判定 | 写好 `reports/sample-review-check.md` | `sample-review.check` 变成已确认，`sample-review.stats` 变成可开始 |
| 提示规则 | 发一条含「会议纪要」的消息 | 助手收到提示文本 |

## 14. 常见失败与修法

| 现象 | 检查项 | 原因 | 修法 |
|---|---|---|---|
| 命令要带包名前缀 | `names` | 租户包命令没写 `<包名>-` | 改文件名和清单 |
| 名字与 core 重名 | `names` | 命令、子代理、skill、脚本与 core 撞名 | 全部带包名前缀 |
| 包名不可用或版本已入库 | `names`、`private_name` | 保留名、名字被占用，或改了内容没升版本 | 换名字，或升 `version` |
| 缺少文件，或未声明（warn） | `declared` | 清单和实际文件对不上 | 对齐清单和文件 |
| 校验和不一致 | `checksums` | 改完没重新生成 | 重跑 `pack_tool.py build` |
| 前端文件不允许 | `frontend` | `ui/` 外有 `.js`、`.css`、`package.json` 等 | 删掉；页面选内置页，或放进 `ui/` 做自带页面 |
| 带了 `settings.json` | `hooks` | 想改工作区设置 | 删掉；需要拦截时用清单 `hooks` |
| 疑似凭据 | `secrets` | 正文或脚本里有密钥字面量 | 删掉，改成从环境变量读 |
| 语法错误 | `syntax` | 脚本编译不过 | 本地 `python3 -m py_compile` 修好 |
| 产物路径不合法 | `entity_types` | 不在 `ext/<包名>/` 下，或路径里有两个 `*` | 按第 8 节改 |
| 节点包内容超范围 | `node_pack` | 带了 `skills/`、`ui/`、页面、产物登记 | 拆成能力包 |
| `need` 写错 | `node_need` | 写了 `required`、`optional`、`{when: <条件>}` 以外的值 | 改成这三种之一 |
| 锚点不对 | `node_pack` | 没写 `after`、`before` | 补锚点 |
| 探针未声明 | `node_pack` | `done` 里的名字拼错或没写 `probes` | 补 `probes` |
| `requires_flow` 不满足 | `node_pack` | 版本要求超过仓库里的 core | 放宽范围 |
| 写入范围不对 | `write_scope` | `produces`、`writes` 碰受保护目录，或 `script.output`、`decision.record` 没写进 `produces` | 改到 `reports/` 或 `ext/<包名>/`，补进 `produces` |
| 范围限定写错 | `confine` | 写了 `scope_file` 以外的键、路径带通配或在 `ontology/`、受保护目录下、不在本包节点的 `produces` 里 | 改成本包状态目录下的具体文件，并写进范围节点的 `produces` |
| 触发写错 | `activation` | 事件不认识、`requires` 不是本包声明的探针、`session` 不在本包节点的 `produces` 里、写了 `need: {when: activated}` 没声明 `activation` |
| 主命令不属于本包 | `node_pack`、`node_entry` | `actions` 第一项或钩子命令写了别的包的命令 | 改成本包命令 |
| 自主构建会执行（warn） | `autobuild` | 节点写了 `autobuild: true` | 确认要让自主构建无人值守地跑它；不需要就去掉 |
| 启用返回 409，提示路径同时来自两个包 | `pack_incompatible` | 两个包落到同一路径 | 文件名带包名前缀 |
| 启用返回 422，提示同时声明输出 | `flow_assembly_failed` | `produces` 通配太宽 | 改成精确路径 |
| 启用返回 422，提示锚点不存在 | `flow_assembly_failed` | `after` 写错，或上游包没启用 | 改锚点，或写成列表兜底 |
| 启用后命令没有 | 无 | 启用时助手正在跑一轮，要等它跑完 | 这一轮跑完再发一条消息 |
| 节点一直未完成 | 无 | 探针 `glob` 和实际文件名对不上 | 对齐 `glob` 和命令里写的路径 |
| 命令跑了节点不显示进行中 | 无 | `flow.yaml` 的 `commands` 没写或键少了前缀 | 写命令全名 |
| 脚本节点报 503 | 无 | 沙箱不可用 | 联系运维恢复沙箱，本机不会代跑 |
| 脚本节点失败 | 无 | 输出超 1500 字符或超时 | 只输出摘要，减少输入 |
