# 本体包智能体

在设置「智能体」里管理 kb-suite 的三方智能体，并把会话里选中的知识库、本体包交给原生 Jiuwen。

## 功能

- 设置界面由应用插件 `kb_onto/frontend/AgentSettings.tsx` 渲染：三行智能体和模型、知识、数据源、沙箱四行共用设置。独立部署的 DeepAnalyze 不依赖 onto-hub。
- 模型和版本来自本地配置与专家包，知识库数量来自 kb-gateway；本体包与数据源在对应服务启用后查询。未部署服务显示「暂未启用」，部分读取失败不影响其余设置。
- DeepAnalyze 开关通过宿主专家包接口启停，实例状态写入持久工作目录，启动配置过程保留停用选择。重新启用时先从镜像恢复专家包。
- 模型行管理 Swarm 的默认模型；独立引擎的模型配置仍由引擎部署管理。沙箱行展示部署状态。
- 原生 Jiuwen 的会话也能用输入框底栏选中的知识库（本体包选择器只给建模、消费两个智能体）。

## 生效机制

- 0.1.1 起系统包不再注册旧设置界面，避免 onto-hub 停用时整块显示连接错误；应用插件通过 `plugin.kb_onto.settings` 和 `plugin.kb_onto.agent_toggle` 提供部署状态和开关。
- 每条用户消息发出前触发 `prompt.context`。Jiuwen 的知识库选择读 kb-gateway 的 `GET /v1/sessions/{id}/knowledge-context`，不依赖本体服务；建模、消费继续读取 onto-hub 的完整会话上下文，保留本体包及版本锁定。旧的原生会话在独立上下文不存在时兼容读取 onto-hub；保存空选择不会恢复旧值。
- 调 onto-hub 时带 `ONTOHUB_PLUGIN_KEY`；Swarm 可信层打开时另带 `plugin:kb-onto` 身份的委托令牌。

## 优势

设置页通过宿主应用插件槽位挂载；系统包保留 `prompt.context`。未配置 onto-hub 时仍可使用独立知识库上下文。网关使用 `KBONTO_KBGW_URL`（回退 `KB_SERVICE_URL`）和 `KBONTO_KBGW_KEY`（回退 `KBS_MCP_KEY`），委托令牌限定到当前会话、`kb-gateway` audience 和 `kb:read` scope。读取失败不阻断普通消息。
