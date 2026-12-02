# 本体包智能体

在设置「智能体」里管理 kb-suite 的三方智能体，并把会话里选中的知识库、本体包交给原生 Jiuwen。

## 功能

- 「三方智能体」：列出 onto-hub 登记的智能体（建模、消费等），显示简介和版本，开关启用或停用。
- 「共用设置」：三方智能体共用的模型、知识、数据源、沙箱，数据来自 onto-hub。
- 原生 Jiuwen 的会话也能用输入框底栏选中的知识库（本体包选择器只给建模、消费两个智能体）。

## 生效机制

- 设置页挂载两项时触发 `ui.ready`，插件向 onto-hub 读 `GET /v1/agents`、`GET /v1/shared-settings`，用 `ops.ui.render` 画出列表；开关触发 `ui.change`，插件调 `PUT /v1/agents/{id}` 后重画。
- 每条用户消息发出前触发 `prompt.context`，插件按会话 ID 读 `GET /v1/sessions/{id}/context`，有选中的知识库或本体包时加一段名为 `kbOntoContext` 的上下文；读不到时不加，消息照常发送。
- 调 onto-hub 时带 `ONTOHUB_PLUGIN_KEY`；Swarm 可信层打开时另带 `plugin:kb-onto` 身份的委托令牌。

## 优势

不改 Swarm 的设置页和消息发送：设置项走系统插件的设置槽位，上下文走 `prompt.context`，两类智能体用的是同一份会话选择。
