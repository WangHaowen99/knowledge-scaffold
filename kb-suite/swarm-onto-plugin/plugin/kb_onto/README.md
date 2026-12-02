# kb-onto：Swarm 里的本体包插件

一个 Swarm 应用插件，三部分：

| 部分 | 文件 | 做什么 |
|---|---|---|
| 插件后端 | `extension.py`、`forward.py`、`rsi.py`、`swarm_trust.py` | 只转发。页面经它调 onto-hub、onto-data、kb-gateway（带服务密钥和 `plugin:kb-onto` 的委托令牌），订阅事件流，创建、查询、采纳 RSI 任务 |
| 任务页（bundled 前端） | `frontend/index.tsx` 及同目录 | 智能体切换条、欢迎页文案、知识库/本体包选择（知识库四个智能体都有，本体包只给建模、消费）、对话卡片、证据抽屉、连接器广场的「数据源」页签、替插件 iframe 切页 |
| 左侧「本体包」页 | `frontend/dist/manager/`（manager 应用的构建产物，另一个目录产出） | iframe 页 |

`swarm_trust.py` 与 `swarm-kb-plugin` 里的两份逐字相同（`tests/test_kb_onto.py` 检查）。

## 对外接口

- 宿主 `/ws` 上的方法：
  - `plugin.kb_onto.request {service: hub|data|kb, method, path, query?, body?, if_match?}` → `{status, body, headers}`。`path` 只放行各服务契约里的前缀（`kb` 只读，前缀 `/v1/kbs`），其余回 403；上游的错误按原样放在 `status`、`body` 里；`text/*` 的 `body` 是字符串，二进制是 `{base64, content_type}`（8 MB 以内）；`headers` 只带 `etag`、`x-package-digest`、`x-entry-id`（百分号编码解开后的原文）、`content-type`。
  - `plugin.kb_onto.whoami` → `{user, name, roles}`（没有可信层时是 `local`）。
  - `plugin.kb_onto.rsi_start {name, target_agent, package: {id, version}, optimization_id, dataset: {cases}}` → `{task_id, name}`：题集写到 RSI 题集根目录的 `kb-onto/` 下；经 AgentServer 调 `rsi.task.create`（HARNESS、`llm_as_judge`、3 轮、优化模型用 Swarm 默认模型、`target_agent_template`、`target_agent_metadata.session_context.package` 锁定这个版本）；记到 onto-hub `POST /v1/packages/{pid}/optimizations/{oid}/rsi-task`；再 `rsi.training.start`。
  - `plugin.kb_onto.rsi_status {task_id}` → `{task_id, state, name?, iteration?, max_iterations?, best_score?, baseline?, failure_reason?}`（`rsi.task.get` + `rsi.report.get`）。
  - `plugin.kb_onto.rsi_adopt {task_id, package_id}` → `{task_id, instructions, answer_guide}`：`rsi.harness.install` 取最优提示词（三方专家任务不装插件），再 `POST /v1/packages/{pid}/answer-guide {instructions, mode: prepend, rsi_task_id}`。
- 插件自己的 WebSocket `/ws/plugins/kb-onto`：发 `{type: subscribe, id, service, path, query?, after?}`、`{type: unsubscribe, id}`；收 `{type: event, id, seq, event, data}`、`{type: end, id}`、`{type: error, id, code, message}`。只放行契约里的事件流路径。
- 插件 iframe 切页：iframe 向父页面 `postMessage({type: 'kb-onto:navigate', id, target})`（只认同源、来自本插件 iframe 的消息），这边切好后回 `{type: 'kb-onto:navigate:ack', id}`。`target` 见 `frontend/navigate.ts`：任务页（选好智能体，带包、`kbs` 时等于在底栏选了这个包和这些知识库，一次写进会话设置；带 `prompt` 时建出会话后把它填进输入框，用宿主自己的草稿通道 `setInputValue` + `chat-input-sync`，不替用户发送）、本体包页的 hash 路由、连接器广场「数据源」页签的 hash 路由、知识库页（`kbHash` 出路由：有 id 时 `#/kbs/<kb>/docs/<doc>?page=&text=`；出处没有 id、只有知识库名和标题时 `#/kbs?kb_name=&title=&folder=&page=&text=`，由知识库页按名字查，见 `swarm-kb-plugin/frontend/src/route.ts`）。
- 本体包页由这边打开时设它的 hash：`#/packages/<pid>?ver=&tab=&sel=`，已发布的发布卡「查看变更」另带 `diff=1`（manager 据此打开「逐项对比」抽屉）；还没发布时版本不存在，变更在卡里展开（读卡片 `state.changes`）。连接器广场的页签用宿主事件 `jiuwenswarm:connector-market:open-tab {key}` 选中，宿主没有这个事件时点页签按钮。
- 任务页导出名见 `frontend/index.tsx`，和 Swarm 前端补丁的出口一一对应。已选标签挂在 `applicationPluginTaskInputChips`（输入框里、文本框上方）；宿主没有这个出口时标签显示在工具栏按钮后面。

## 部署要点

- 构建 Swarm 镜像时，把整个 `plugin/kb_onto/` 复制成源码树里的 `jiuwenswarm/extensions/kb_onto/`，**在前端构建之前**（Swarm 用 `import.meta.glob('…/extensions/*/frontend/index.tsx')` 把任务页编进主包）。不要复制 `frontend/node_modules`、`frontend/dev`、`frontend/tests`、`frontend/package*.json`、`frontend/vitest.config.ts`，它们只用于开发。
- manager 的构建产物放到 `jiuwenswarm/extensions/kb_onto/frontend/dist/manager/`：插件静态资源的根是 `frontend/dist`（SDK 默认），导航页 `entrypoint` 是 `manager/index.html`，地址 `/api/application-plugins/kb-onto/assets/manager/index.html`；「数据源」页签加载同一页的 `#/connectors/new`。manager 用相对资源路径（`base: './'`）。
- 运行时插件目录要被 Gateway 发现：Swarm 默认搜索 `jiuwenswarm/extensions`（`extensions.extension_dirs`）。不要再把它挂进 `~/.jiuwenswarm/application_plugins/`，同一个插件 ID 只能登记一次。
- 环境变量（Swarm 容器）：

| 变量 | 说明 |
|---|---|
| `KBONTO_HUB_URL`、`KBONTO_HUB_KEY` | onto-hub 地址和服务密钥（read、write、manage） |
| `KBONTO_DATA_URL`、`KBONTO_DATA_KEY` | onto-data 地址和服务密钥（read、manage） |
| `KBONTO_KBGW_URL`、`KBONTO_KBGW_KEY` | kb-gateway 地址和服务密钥（retrieve），只用于底栏的知识库列表 |
| `RSI_DATASET_ROOT` | 可选，RSI 题集根目录；不设时用 Swarm 的 RSI 工作区 |
| `SWARM_TRUST_URL` | 可选，可信层发令牌的地址，默认 `http://127.0.0.1:${FRONTEND_PORT:-5173}` |

- 可信层：插件以 `plugin:kb-onto` 换令牌，`aud`/`scope` 分别是 `onto-hub`/`onto:read onto:write onto:manage`、`onto-data`/`data:read data:manage`、`kb-gateway`/`kb:read`。Swarm 补丁里插件类参与者的默认 scope 要含 `onto:*`、`data:*`。可信层没开时只带服务密钥。
- 插件后端跑在 Swarm 的 Gateway 进程里，只做转发、不存状态；`rsi_start` 写的题集文件在 RSI 题集目录里，由 RSI 任务复制走。

## 开发与测试

```bash
# 插件后端（不需要 Swarm；有 Swarm 时用真的 SDK）
cd kb-suite/swarm-onto-plugin && python -m pytest -q tests

# 任务页：类型检查、单测、独立预览（假宿主 + 假服务，http://127.0.0.1:5381/?agent=consume&cur=1.3.0）
cd kb-suite/swarm-onto-plugin/plugin/kb_onto/frontend && npm install
npx tsc --noEmit && npx vitest run
npm run dev

# 和设计原型并排截图（原型目录另起 python3 -m http.server 8765；输出 proto | 预览 | 差异）
OUT=/tmp/kbo-shots npm run shots
```
