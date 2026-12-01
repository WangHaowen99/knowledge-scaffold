# 建模、消费智能体以契约接入 kb-suite

## Context

kb-suite 要在 Swarm 里提供两个三方智能体：建模（用知识库资料构建本体包）和消费（基于本体包和业务数据回答问题），外加本体包管理页、数据源连接器和设置。交互以「统一知识框架演示片 v2」为准。

建模是 knowledge-scaffold 的 onto-modeling（PR 555 插件化版，`/api/v1`）；消费是 agent-solution `common/knowledge-scaffold/consumer`。两者是独立演进的产品，有自己的鉴权（auth-server JWT）和存储。用户要求 kb-suite 与它们尽量解耦。

关键事实：
- Swarm 主对话只能经「三方专家 + harness provider」跑外部智能体，白名单只认 claudecode、codex；三方智能体只能往对话输出文本、工具调用和提问；会话绑定专家后不能再换。
- 消费端一个包只能绑一个数据源，不能直连关系库，SQL 只在实时事件里出现、事后查不回来。
- 建模、消费、Hub、评测服务都只认 auth-server 签发的用户令牌。

## Decision

1. **契约加适配服务**：kb-suite 定四份契约。
   - `ontology-package/v1`：本体包登记表。
   - `ontology-agent/v1`：智能体运行与对话卡片。
   - `modeling-agent/v1`：对建模引擎的要求。
   - `consumer-agent/v1`：对消费引擎的要求。

   建模、消费各由一个适配服务（`modeling-adapter`、`consumer-adapter`）实现对应契约。onto-hub 只认契约。换引擎只换适配服务。
2. **onto-hub（本体包服务）**：
   - 本体包以 onto-hub 的登记表为准。版本号建模发布时加次版本号，映射修订时加修订号。
   - 负责运行编排：把知识库资料导给建模、提问前检索知识库、检查数据源、生成推理路径和证据链、维护卡片状态。
3. **onto-data（数据服务）**：
   - 实现消费端的 `api_gateway` 1.0 协议。数据一律经它查：按映射确定性生成 SQL 或 Cypher，只读，并记查询日志。
   - 管连接器（密码加密，只在这里）、自动映射、试查、AI 填表。
   - 映射规则：补空不改版，改动出修订版。
   - 连接器类型按数据库分：PostgreSQL、MySQL、SQL Server、Neo4j。
   - 从 DataSwarm（Apache-2.0）拷入连接器层、只读护栏、方言表、元数据快照、类型化模型客户端；映射打分、关联键实测、试查生成自己写。
4. **Swarm 侧**：
   - 两个瘦 provider（`kb-modeling`、`kb-consumer`）pip 装进镜像，配两个专家包。
   - bundled 前端插件负责切换条、底栏、`kb-card` 渲染器和抽屉。
   - 应用插件负责本体包页和连接器页。
   - 系统插件包负责设置的两节和 `prompt.context`。
   - Swarm 补丁沿用可信层的补丁机制：放宽三方专家白名单；开 5 个前端出口；给单智能体的外部 harness 发票据；加 `onto:*`、`data:*` 两组 scope。agent-core 另补 todo、file 事项的投影。
5. **身份**：auth-server 加 RFC 8693 令牌交换。适配服务拿 Swarm 签的委托令牌换出用户的 auth-server 令牌，再去调上游服务；上游服务本身不改。
6. 基于可信层 !668 开发；范围包含评测分数和 RSI 优化，不含知识库页按 !666 改版。

## Alternatives considered

| 方案 | 不选的原因 |
|---|---|
| 适配逻辑写成 onto-hub 里的模块 | 少两个进程。但换实现时受语言限制，两个引擎的长连接、大输出会和本体包页挤在同一个进程里 |
| 消费端继续用自己的数据源类型（NL2SQL 等） | 一个包只能绑一个数据源；kb-suite 配的跨表映射管不到运行时查询；SQL 查不回来；密码要交给消费端 |
| 数据服务和 onto-hub 合成一个进程 | 业务库的密码和网络出口会和本体包内容、模型调用混在一起 |
| 身份用服务账号 | 用户选择改上游，以便审计里看到真人 |
| 建模、消费、Hub、评测服务各自认 Swarm 的委托令牌 | 要改 4 个上游服务，验证逻辑重复 4 份；改 auth-server 一处就够 |
| 卡片用 A2UI 或 MCP App | A2UI 没有抽屉和表格；MCP App 要再给三方智能体补一个后端补丁，抽屉也只能在 iframe 里 |
| 不打前端补丁 | 切换条、按智能体换底栏、带抽屉的证据链都做不出演示效果 |

## Consequences

- 新增 4 个服务：onto-hub、onto-data、modeling-adapter、consumer-adapter，外加共用库 onto-kit。部署时还要建模栈和消费栈。
- 前端补丁落在 Swarm 改得很勤的文件上，升级 Swarm 时要重导补丁。长期把前端出口提给上游。
- 依赖两个未合入的分支：建模 PR 555 和可信层 !668。适配服务在部署好的 PR 555 栈上做契约测试。
- 推理路径表示的是「智能体按什么顺序查过哪些东西」，不是推理证明。证据链里的结论拆分由模型做，节点只能引用已有证据。
- auth-server 要信任 Swarm 的签名密钥，交换端点只接受配置里列出的签发方、audience、行为方。
