# swarm-trust/v1

Swarm 和它之外的参与者（插件后端、三方 agent、MCP 连接器、知识网关）之间，关于「替谁办事、能做什么、谁来管」的约定。

kb-suite 用给 JiuwenSwarm 打补丁的方式实现 Swarm 一侧（旧版协议，仅供存量环境参考；企业版参见 `deploy/compose/swarm/enterprise/`），用 kb-auth 实现登录（密码交给平台账号服务 auth-server 校验，`sub` 是 auth-server 用户名），用 kb-gateway 实现知识侧的验证和授权。补丁是上游实现前的过渡；上游实现时只要守住本契约，参与者不用改。

## 1. 名词

| 名词 | 意思 |
|---|---|
| 身份断言 | 登录服务签发的短期 JWT，证明「浏览器里的人是谁」。只在入口（edge → Swarm）这一跳使用 |
| 主体令牌 | Swarm 入口验过身份断言后签发的 JWT，跟着连接进入 Swarm 容器内的进程（插件后端）。只在容器内使用 |
| 委托令牌 | Swarm 签发的短期 JWT，写明替谁办事、谁在办、交给谁用、能做什么。参与者拿它调用知识网关、Swarm 的代理入口 |
| 票据 | Swarm 发给自己容器里的连接和三方 agent 的不透明字符串，绑定一个用户和一个参与者。只有 Swarm 认得，凭它在代理入口换取委托令牌 |
| 参与者 | 替用户办事的程序，编号形如 `plugin:kb-manager`、`agent:deepanalyze`、`mcp:kb-service`、`team:<团队>` |
| 代理入口 | Swarm 提供的地址。参与者经它调用模型和连接器，密钥不离开 Swarm |

## 2. 令牌格式

三种令牌都是 JWS 紧凑格式，算法只允许 `EdDSA`（Ed25519）。验证方拒绝其他 `alg`，按 `kid` 选公钥，允许 30 秒时钟偏差。

| | 身份断言 | 主体令牌 | 委托令牌 |
|---|---|---|---|
| `typ` | `JWT` | `principal+jwt` | `deleg+jwt` |
| `iss` | 登录服务（kb-auth 为 `kb-auth`） | `swarm`（可配置） | `swarm`（可配置） |
| `aud` | `swarm` | `swarm` | 接收方：`kb-gateway`、`swarm-llm`、`swarm-mcp`、`onto-hub`、`onto-data`、`ks-auth` |
| 有效期 | 5 分钟 | 12 小时 | 10 分钟 |
| 公钥 | 登录服务的 `/.well-known/jwks.json` | Swarm 的 `/.well-known/jwks.json` | 同左 |

共有字段：`sub`（用户编号）、`name`、`tenant`（租户）、`groups`、`roles`、`iat`、`exp`、`jti`。

委托令牌另有：

| 字段 | 例 | 意思 |
|---|---|---|
| `act` | `{"sub": "agent:deepanalyze"}` | 正在办事的参与者（RFC 8693 的 actor） |
| `scope` | `"kb:read"` | 空格分隔的权限，见第 3 节 |
| `sid` | `"sess-1"` | Swarm 会话或插件会话编号，可空 |
| `trace` | 32 位十六进制 | 追踪编号，同一次提问经过的每一层都记它 |
| `gnt` | 时间戳 | 最晚续期到这个时间（长任务用），不超过签发后 8 小时 |

角色：`kb-admin` 管理本租户全部知识库；`swarm-admin` 管理 Swarm 的参与者、查看全部用量和审计。

## 3. 权限（scope）

| scope | 知识网关上的能力 |
|---|---|
| `kb:read` | 列库、看文档、检索（retrieve） |
| `kb:write` | 上传、重新处理、删文档（ingest、reprocess） |
| `kb:manage` | 改库、共享、删库、Wiki 编辑（manage） |
| `llm:invoke` | 经代理入口调模型 |
| `mcp:invoke` | 经代理入口调连接器 |

本体包服务（onto-hub）、数据服务（onto-data）和 knowledge-scaffold 上游的权限：

| scope | 能力 |
|---|---|
| `onto:read` | 看本体包、用本体包提问 |
| `onto:write` | 构建、发布、改映射草稿 |
| `onto:manage` | 本体包权限、当前版本、删除、发布映射修订；智能体启停 |
| `data:read` | 读数据源结构、按映射查询数据 |
| `data:manage` | 建、改、删连接器，填凭据 |
| `ks:act` | 以用户身份在 knowledge-scaffold 上游（建模、消费、评测）办事；只用来换 `aud=ks-auth` 的令牌，auth-server 交换时要求带它 |

实际能力 = 服务密钥的能力 ∩ 令牌的 scope ∩ 用户在这个知识库上的角色（见 kb-gateway `access.py`）。
接入权限服务 authz 的后端（后端清单 `authz: true`，网关 `KBGW_AUTHZ_MODE=enforce`）用 authz 对 `sub` 的判定代替 `access.py` 的角色；
网关把 `trace` 和 `act.sub` 写进 authz 的访问记录（见 kb-gateway README「经 Swarm 调用：委托令牌」）。
本体包、数据源上的角色由 onto-hub、onto-data 自己判定（见 `ontology-package/v1` §2、`ontology-data/v1`）。

参与者第一次出现时的默认 scope：

| 参与者 | 默认 scope |
|---|---|
| `agent:kb-modeling`、`agent:kb-consumer` | `onto:read onto:write data:read kb:read ks:act` |
| `plugin:kb-onto` | `onto:read onto:write onto:manage data:read data:manage kb:read ks:act` |
| 其他 `plugin:*` | `kb:read kb:write kb:manage` |
| 其他 `agent:*` | `kb:read llm:invoke mcp:invoke` |
| `mcp:*` | `kb:read mcp:invoke` |
| `team:*` | `llm:invoke mcp:invoke kb:read` |

委托令牌只发给列出的接收方：`kb-gateway`、`swarm-llm`、`swarm-mcp`、`onto-hub`、`onto-data`、`ks-auth`，
以及委托连接器登记的接收方（Swarm 的 `JIUWENSWARM_TRUST_AUDIENCES` 可改）。持委托令牌换另一个接收方的令牌时，
scope 只能缩小，用户、参与者、会话、追踪编号和 `gnt` 不变。

## 4. 请求头

| 头 | 谁发 | 给谁 | 意思 |
|---|---|---|---|
| `X-Identity-Assertion` | edge（从登录服务取得） | Swarm 入口 | 身份断言。edge 总是覆盖客户端发来的同名头 |
| `X-User-Id` | Swarm 入口 | Swarm 内部网关 | 验过的用户编号。入口删掉客户端发来的同名头和 `user_id` 查询参数 |
| `X-Swarm-Principal` | Swarm 入口 | Swarm 内部网关（插件后端从连接的请求头读） | 主体令牌 |
| `X-Swarm-Ticket` | Swarm 自己的 MCP 连接、三方 agent | Swarm 代理入口 | 票据 |
| `Authorization: Bearer <服务密钥>` | 参与者 | 知识网关 | 哪个程序在调用（不变） |
| `X-Delegation-Token` | 参与者 | 知识网关 | 替谁调用 |

## 5. Swarm 的接口

都在 Swarm 的 Web 端口（容器内 5173）上。edge 只对外放行 `/trust/v1/me` 和 `/trust/v1/admin/*`，其余只在部署网络内可达。

| 接口 | 鉴权 | 用途 |
|---|---|---|
| `GET /.well-known/jwks.json` | 无 | Swarm 的公钥 |
| `POST /trust/v1/token` | 主体令牌（仅容器内）、票据或委托令牌 | 签发委托令牌。请求 `{"audience", "scope", "actor", "session"?, "trace"?}`；用委托令牌调用时只能续期或缩小，不能放大 |
| `POST /trust/v1/llm/chat/completions`、`GET /trust/v1/llm/models` | 票据或 `aud=swarm-llm` 的委托令牌，放在 `Authorization: Bearer` | 模型代理入口，OpenAI 兼容格式，支持流式。Swarm 按自己的模型配置加上真实密钥转发，并按人记用量 |
| `* /trust/v1/mcp/{连接器}/...` | 票据或 `aud=swarm-mcp` 的委托令牌 | 连接器代理入口。Swarm 带上这个连接器登记的凭据和新签的委托令牌（`aud` 为连接器的接收方）转发 |
| `POST /trust/v1/audit` | 委托令牌 | 参与者写审计事件 `{"action", "target", "outcome", "detail"?}`；用户、参与者、追踪编号取自令牌 |
| `GET /trust/v1/me` | 身份断言 | 当前用户和自己的用量 |
| `GET /trust/v1/admin/participants`、`PUT /trust/v1/admin/participants/{id}` | 身份断言，`swarm-admin` | 参与者清单；`{"enabled": false}` 立即停用：不再签发、代理入口拒绝 |
| `GET /trust/v1/admin/usage?group=user\|actor\|model&since=` | 同上 | 用量汇总 |
| `GET /trust/v1/admin/audit?trace=&user=&limit=` | 同上 | 审计记录 |

## 6. 知识网关的接口（本契约新增部分）

| 接口 | 用途 |
|---|---|
| `GET /v1/kbs/{kb_id}/access` | 这个库的租户、主人、成员、是否全员可看，以及调用者的角色 |
| `PUT /v1/kbs/{kb_id}/access` | 主人改共享：`{"members": [{"type": "user"\|"group", "id", "role": "viewer"\|"editor"\|"owner"}], "tenant_read": bool}`；换主人只有 `kb-admin` 能做 |
| `PUT /v1/trust/sessions/{DA 会话}` | DA 不会在工具调用上转发令牌。DA 的 provider 每轮用委托令牌把 DA 会话绑到用户，之后这个会话带 DA 密钥的工具调用按绑定的用户判权限 |
| `GET /v1/audit?trace=&user=` | 网关的判定记录：本人看自己的，`kb-admin` 看本租户的 |

`GET /v1/kbs` 对带用户的调用只列能看的库，每项多一个 `access: {role, shared, owner}`。

## 7. 部署开关

| 开关 | 取值 | 作用 |
|---|---|---|
| `KBS_TRUST_MODE`（kb-suite） | `off`（默认）\| `on` | `on`：edge 要求登录，Swarm 入口验身份断言，网关按 `required` 校验 |
| `JIUWENSWARM_TRUST_MODE`（Swarm 补丁） | `off` \| `on` | `off` 时补丁不改变 Swarm 的任何行为 |
| `KBGW_TRUST_MODE`（网关） | `off` \| `optional` \| `required` | `optional` 有令牌就校验；`required` 时 `plugin`、`mcp`、`da` 密钥的调用不带用户就看不到任何知识库、也改不了设置（调用本身照常应答，MCP 握手和列工具不受影响） |

## 8. 兼容

- 本契约的字段只增不改。删除或改变含义要出 `swarm-trust/v2`，两版并行至少一个发布周期。
- 验证方忽略不认识的字段；签发方不依赖验证方认识新字段。
- `tests/vectors.json` 是固定的签名样例，签发方和验证方的实现都要能通过它（见 kb-gateway、kb-auth 和 Swarm 补丁的测试）。
