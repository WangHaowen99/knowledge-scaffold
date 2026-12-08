# ontology-agent/v1

Swarm 里的三方智能体（建模、消费）经 onto-hub 运行的接口，以及对话卡片的协议。调用方有三个：
- Swarm 里的两个 provider（`kb-modeling`、`kb-consumer`）；
- 任务页的 bundled 插件（卡片渲染、按钮动作、输入框底栏的选择）；
- 插件后端（转发）。

provider 只做协议翻译：把 Swarm 的 harness 输入转成这里的 run，再把 run 的事件转回 Swarm 的输出。智能体本身是谁、怎么跑，由 onto-hub 经 `modeling-agent/v1`、`consumer-agent/v1` 对接，provider 不知道。

## 1. 名词

| 名词 | 意思 |
|---|---|
| 会话 | Swarm 的主对话会话，用 Swarm 的会话 ID（`host_session_id`）标识。一个会话只属于一个智能体（Swarm 规定三方专家绑定后不能换） |
| 会话上下文 | 用户在输入框底栏选的知识库、本体包、数据源，按会话存在 onto-hub |
| run | 智能体对一条用户消息的一次处理 |
| 卡片 | run 输出里的富内容。输出文本里只放卡片的引用，卡片的内容和实时状态在 onto-hub |

## 2. 通用约定

鉴权、错误、时间同 `ontology-package/v1` §2。另有两条：
- provider 每轮用票据向 Swarm 换一张 `aud=onto-hub`、`scope="onto:read onto:write data:read kb:read ks:act"` 的委托令牌，放进 `X-Delegation-Token`。长任务由 onto-hub 在令牌的 `gnt` 之前用它向 Swarm 续期。
- 浏览器里的插件经插件后端转发，插件后端用 `plugin:kb-onto` 身份换令牌。

## 3. 会话上下文

| 接口 | 说明 |
|---|---|
| `GET /v1/sessions/{session_id}/context` | `{agent: "modeling"\|"consumer"\|null, kbs: [{kb_id, name, folder?: {path, name, documents}}], package: {id, name, version, mode: "base"\|"locked"}\|null, connectors: [{id, name}], locked: bool}` |
| `PUT /v1/sessions/{session_id}/context` | 同上字段（不含 `locked`）。会话已开始（`locked=true`）后，`package` 不能再改，回 409 `conflict` |

规则：
- 建模会话：`package.mode = "base"`，表示「基于这个版本继续构建」；不选包表示新建包。工作空间的建模目标不取聊天消息（消息只是这一轮的指令）。一条消息只是寒暄、道谢或问能做什么时不开工：回一段怎么下指令的说明，run 直接 `completed`，不建包、不起引擎；拿不准时照常开工。
- 消费会话：本体包和知识库一样可选。选了包：`package.mode = "locked"`，只能选已发布的版本，没给版本时用包的当前版本，包还没有发布的版本就报错；第一条消息之后版本锁定，不再变。不选包：只按问题和知识库检索到的段落作答，没有 `open_package`、`datasource_setup`、`reasoning_path` 卡，会话也不锁定；之后再选包，从下一条消息起换成这个包的消费会话并锁定版本。
- 原生 Jiuwen 和 DeepAnalyze 会话（`agent: null`）只选知识库，不选本体包。新选择独立保存在 kb-gateway 的 `GET/PUT /v1/sessions/{session_id}/knowledge-context`，不依赖 onto-hub；旧原生会话的本接口上下文仍兼容读取。Jiuwen：Swarm 的系统插件包在 `prompt.context` 事件里按会话 ID 读取，作为上下文交给模型。DeepAnalyze：provider 每轮读取，把检索范围限定到选中的知识库（目录粒度退回到知识库），没选时照旧。建模、消费继续使用本节的 onto-hub 接口。
- 输入框底栏不再选数据源：消费按本体包里的映射查数据。`connectors` 字段保留，旧会话里有值也不再使用。

## 4. run

| 接口 | 说明 |
|---|---|
| `POST /v1/runs` | `{session_id, agent: "modeling"\|"consumer", message: {text, message_id}, turn: <整数>, instructions?: string}`；返回 201 `{run_id, state}`。同一会话同一时刻只有一个未结束的 run，否则回 409 `conflict`。`instructions` 是宿主给智能体的系统提示（Swarm 专家的提示词段、RSI 优化中的候选提示词），≤8000 字；消费 run 交给 `consumer-agent/v1` 的 `instructions` 时，后面再拼上这个包的回答指引（`ontology-package/v1` §8）；建模 run 作为构建说明的前言 |
| `GET /v1/runs/{run_id}` | `{run_id, session_id, agent, state, created_at, finished_at?, error?}` |
| `GET /v1/runs/{run_id}/events?after=<seq>` | SSE，见 §5 |
| `POST /v1/runs/{run_id}/steer` | `{text}`：运行中用户补充的话。建模转为对话插话，消费在下一轮生效 |
| `POST /v1/runs/{run_id}/cancel` | 取消，终态 `cancelled`。先停本 run（建模 run 随即放开本体包的「构建中」），再取消下游的建模或消费 run；宿主的轮次结束而 run 没收到 `finished`（流断了、宿主停了）时，宿主应取消它 |

`state`：`queued`、`running`、`waiting_user`（有卡片等用户操作）、`completed`、`failed`、`cancelled`。

## 5. run 事件

帧格式 `id: <seq>\nevent: <type>\ndata: <json>\n\n`；`seq` 从 1 开始，同一 run 内单调递增；用 `?after=` 或 `Last-Event-ID` 续读。run 结束后保留 24 小时。

| type | data | provider 怎么转给 Swarm |
|---|---|---|
| `output.delta` | `{text}` | 回答通道的文本增量。卡片以代码块形式出现在文本里，见 §6 |
| `state` | `{state, reason?}` | — |
| `todo` | `{items: [{id, title, state: pending\|running\|done\|failed\|waiting, result?}]}` | `todo` 事项（右侧「进度」） |
| `reference` | `{items: [{kind: package\|kb\|connector\|script, id, title, meta, locked?}]}` | 右侧「参考信息」 |
| `artifact` | `{items: [{kind: package_version, title, meta, link}]}`，`link` 是 onto-hub 上的版本包地址 `/v1/packages/{pid}/versions/{ver}/package.zip`（provider 只下载 onto-hub 同源的链接） | `file` 事项（右侧「产物」） |
| `usage` | `{input_tokens, output_tokens}` | 用量 |
| `finished` | `{state, error?: {code, message}}` | 一轮结束 |

provider 不解析卡片。onto-hub 保证：同一张卡片在文本里只出现一次，卡片代码块前后各有一个空行。

## 6. 卡片

### 6.1 在文本里的写法

````
```kb-card
{"card": "crd_…", "type": "evidence_chain"}
```
````

前端的 `kb-card` 代码块渲染器按 `card` 编号取状态，订阅更新，按 `type` 选组件。刷新页面后，代码块还在消息历史里，状态从 onto-hub 重新读，所以卡片可以复原。

### 6.2 取状态与订阅

| 接口 | 说明 |
|---|---|
| `GET /v1/cards/{card_id}` | `{card_id, run_id, type, rev, state, actions: [{id, label, enabled}]}` |
| `GET /v1/runs/{run_id}/cards/events?after=<seq>` | SSE：`card` 事件 `{card_id, rev, state, actions}`，每次状态变化推一整份 |
| `POST /v1/cards/{card_id}/actions/{action_id}` | `{args?}`；返回新的卡片对象。动作要求的角色见下表 |

### 6.3 卡片类型

时间一律是 ISO 8601。状态里的 `t` 字段（卡片出现、每一步开始和结束的时刻）供前端排入场动画。

| type | 谁用 | state | 动作 |
|---|---|---|---|
| `material_analysis` | 建模 | `{summary, done: bool, groups: [{name, used, total}]}` | — |
| `question` | 建模 | `{title, background, cite?: 出处项, options: [{id, label, recommended}], selected?, answered: bool, by?: user\|policy, withdrawn?: bool}`。`withdrawn`：没人回答、问题已撤，动作都关掉 | `select {option_id}`、`answer {option_id\|custom_text}` |
| `check` | 建模 | `{passed: bool, items: [{id, label, status: ok\|warn\|fail, value, blocking}]}` | — |
| `publish` | 建模 | `{version, counts: {objects, operations, rules, metrics}, delta: {…}, published: bool, package_id, changes: [{op: add\|modify\|remove, type, key, title, summary}], changes_total, changes_open}`；`changes` 出卡时就带上（最多 500 条，`summary` 只在修改说出改了什么时有），`view_changes` 只记 `changes_open` | `view_changes`、`publish`（要 `onto:write`） |
| `published_line` | 建模 | `{package_id, version, default_for_new: bool}` | `open_package` |
| `open_package` | 消费 | `{package, version, objects, done: bool}` | — |
| `datasource_setup` | 消费 | `{objects: [..], connector?: {id, name, type}, mode: null\|"ai"\|"manual", log: [{status: ok\|warn, text, result, t}], ready: bool, confirmed: bool, summary?}` | `auto`、`manual`、`adjust`、`confirm` |
| `steps` | 消费 | `{items: [{kind: query_data\|run_script\|match_rule\|search_kb\|read_ontology, label, target, result, state: running\|done\|failed, t0, t1?}]}` | — |
| `reasoning_path` | 消费 | `{nodes: [{id, no, label, type: object\|operation\|rule\|metric, value?, t}], edges: [{from, to, label}], context_nodes: [{id, label, type}]}` | — |
| `answer` | 消费 | `{blocks: [{kind: p\|b\|li, text, cites: [引用]}], streaming: bool}`。Markdown 表格单独成一块 `p`，行与行之间保留换行；`text` 里不出现证据号（回答自己写的 `ev_…` 认得的转成 `cites`，认不得的去掉） | `open_evidence {evidence_id}` |
| `evidence_chain` | 消费 | `{package_version, data_as_of, rows: [{conclusion: {title, sub}, middle: [证据节点], leaves: [证据节点]}]}` | `open_evidence {evidence_id}` |

引用：`{kind: data\|script\|rule\|source, label, evidence_id?, file?: pdf\|doc\|xls\|ppt\|md\|web}`。`file` 只在 `source` 上有，是原文的文件类型（`label` 不带扩展名）。有 `evidence_id` 的标签可以点，点开打开抽屉。同一段检索命中被回答里几句话引用、各句落在不同段落时，每个段落一条 `source` 证据（标签各自写到条、节），点开只亮那句话依据的段落；一句话照抄了两段时两段都亮。

证据节点：`{evidence_id?, kind: calc\|query\|rule\|source, title, sub}`。结论的 `title` 写结论本身，不会是表格行。

### 6.4 证据详情（抽屉）

`GET /v1/evidence/{evidence_id}`：

| kind | 字段 |
|---|---|
| `query` | `{connector: {name, type}, generated_by: "mapping", account: "readonly", elapsed_ms, queries: [{title, statement, language: sql\|cypher, columns, rows (≤50), row_count, highlight_column?, note}]}`。数据来自 onto-data 的查询日志，见 `ontology-data/v1` §7 |
| `calc` | `{script: {path, package_version}, elapsed_ms, exit_code, input, output, sandbox: {network, files, timeout_s}, source}`。`sandbox` 按消费端实际的运行方式如实填写 |
| `source` | `{doc: 出处项里的 doc, page_text: [{kind: h3\|h4\|p, text, highlight: bool}], header: {title, section}, footer, open_link}`（`header` 是页眉：左边文档名、右边章节）。PDF、Excel 能定位到页；Word 只能到段落 |
| `rule` | `{entry_id, title, summary, path, version}` |

最坏大小：`query` 每段 50 行、每个单元格截到 200 字；`source` 一页正文截到 6000 字。

## 7. 智能体信息（设置页用）

`GET /v1/agents`：`[{id: "kb-modeling"\|"kb-consumer"\|"deepanalyze", name, description, version, enabled, backend: {contract, provider, version, healthy}}]`。DeepAnalyze 由 Swarm 用它自己的 provider 运行，onto-hub 只记开关（切换条据此隐藏），查不了它的后端，`healthy` 为 `null`
`PUT /v1/agents/{id}`：`{enabled}`，要求租户角色 `onto-admin`。

`GET /v1/shared-settings`：`{model: {name}, knowledge: {kbs, packages}, datasources: {connectors}, sandbox: {enabled}}`；`PUT` 同字段（只能改 `model.name`、`sandbox.enabled`），onto-hub 下发到两个适配服务。

## 8. 兼容

字段只增不改；卡片新增 `type` 时，前端遇到不认识的类型只显示一行「此卡片需要更新插件」。
