# kb-gateway 终端用户授权

## 企业部署与知识角色

在网关设置 `KBGW_ENTERPRISE=true`、`KBGW_AUTHZ_MODE=enforce`，将 `KBGW_AUTHZ_URL` 指向独立的企业 authz，给 `KBGW_AUTHZ_KEY` 注入专用 access 密钥。authz 设置 `AUTHZ_ENTERPRISE=true`，authz-admin 设置 `AUTHZ_ADMIN_ENTERPRISE=true` 并另用 admin 密钥。管理员通过 authz-admin 维护管理范围、角色、授权和共享策略。管理身份本身不提供阅读权限。

在 `KBGW_BACKENDS_FILE` 指定的 YAML 中配置 `dap`（`id_prefix` 为 `dap_`，设为默认）和 `ojw`（`ojw_`）。适配器同步设置 `DA_KB_ID_PREFIX=dap_` 和 `OJW_ID_PREFIX=ojw_`。网关仅保留这两个注册名并强制授权。OJW 只读，访问需经企业授权及后端原有权限检查。网关不写 OJW 原生 ACL。

用 `KBGW_KEYS` 引用各服务密钥的环境变量。插件需要 `manage,ingest,retrieve`，MCP 需要 `retrieve`，DA 用注册名 `da` 及 `retrieve`，如需重处理再加 `reprocess`。委托的 `scope` 进一步限制能力，插件申请 `kb:read kb:write kb:manage`。

配置 `KBGW_TRUST_JWKS_URL`、`KBGW_TRUST_ISSUER`（默认 `swarm`）和 `KBGW_TRUST_AUDIENCE`（默认 `kb-gateway`）。网关强制验证 `X-Delegation-Token`（Ed25519），用签名 `sub` 标识用户，`tenant` 同时作为 `tenant_id` 和 `group_id`。拒绝缺失组织、`__none__` 占位组织及相互冲突的组织字段。后端请求的 `X-Tenant-Id` 和 `X-Group-Id` 均来自已验证的组织。禁止混用 `X-End-User-Token`。

DA 工具可用 `da` 服务密钥和 `X-Session-Id` 引用已验证的绑定。每轮由持有 `engine_binding=true` 且 `sid` 精确匹配的委托调用 `PUT /v1/trust/sessions/{session_id}`。绑定的截止时间取 `exp`、`gnt` 和绑定后 24 小时的最早值。工具还需传 `X-Kb-Scope` 和 `X-Tenant-Id`。DA 运行时路由键仅可匹配已签名会话的前缀，知识租户始终取委托中已验证的组织。

`GET /v1/backends` 的 `dap.spaces` 列出当前用户可建库的空间。向 `POST /v1/kbs` 提交 `backend=dap`、`name` 和可选的 `space_id`。网关创建前重新查询 `/enterprise/v1/spaces`。仅一个可建空间时可省略选择，多个时必须指定，没有时拒绝创建。网关只用适配器新建成功返回的 `id` 作为 `kb_id`，连同空间向 authz 登记 owner。登记时 authz 再核准建库权。删除成功后调用 `/enterprise/v1/kbs/remove`。历史库不自动登记。

每次业务请求核验 `/enterprise/v1/session`，已核实身份的操作通过 `/enterprise/v1/events` 上报。`enforce` 每次按当前授权判断，禁用跨请求授权列表、后端库列表和离线名称缓存。`off` 和 `shadow` 仅允许本地登记的 owner 访问，仍需企业会话、空间检查和资源登记，`shadow` 同时比较远端决策。

企业 DA 的列表、详情、建库和修改响应都返回 `access.actions`。`GET /v1/kbs/{kb_id}/access` 直接返回 `actions`。调用方用动作和后端 `features` 决定入口。兼容字段 `role` 仅用 `owner` 标识所有者。仅上传、仅配置的成员可以看见库名，不返回文档统计，不进入检索上下文。

| 动作 | 库权限 | 执行范围 |
| --- | --- | --- |
| `read` | `kb.view` 和 `kb.retrieve` | 文档、检索、引用和工具。单篇授权也可进入库，实际内容继续逐篇核验 |
| `download` | `kb.export` | 整库原件和导出权。下载时另查具体文档的继承和独立授权 |
| `upload` | `kb.upload` | 文件、文本、分片初始化、各分片和完成。DA 同名加后缀，同内容也新建，未启用去重 |
| `update` | `kb.update` | 文档重处理和 DA 工具 `reprocess_document`。当前 DA 无原位替换文件接口 |
| `delete` | `kb.remove_document` | 单篇删除 |
| `config` | `kb.configure` | 修改库名、简介。改名同步到 `/enterprise/v1/kbs/rename` |

只有 `kb.delete` 标识的 DA 所有者可删库和共享。企业 `enforce` 模式下，插件通过 `GET /v1/kbs/{kb_id}/shares` 查询共享选项和已发出的共享，通过同路径 POST 新增、更换或撤销。请求体仅接收 `subject_type`、`subject_id`、`role_id`、`version`、`remove`。撤销时可以省略角色和版本。授权服务按当前成员及策略校验，冲突和超限原因通过 `error.message` 返回。

DA 列表、文件或文本上传、分片完成时，网关将适配器返回的文档 ID 和名称同步到 `/enterprise/v1/documents/sync`。删除文档或目录成功后同步移除。旧文档可通过列出所在页补登记。上传返回 `pending` 代表等待处理。整库操作和目录删除仍需所有者的 `kb.write`。所有者可按适配器声明的能力调用库动作 `process_pending` 或 `reindex`，通过 `GET /v1/jobs/{job_id}` 跟踪自己发起的任务。

文档列表和详情提供 `can_update`、`can_delete`，提交操作时重新核验。非所有者须通过 `/enterprise/v1/documents/mutable` 核对目标已登记且仍继承库权限。即使单篇例外允许阅读，断开继承也阻止这两项写操作。

`enforce` 下，网关按库调用 `/enterprise/v1/documents/check`，每批至多 200 个文档 ID。viewer 可以阅读和检索，reader 还可以下载。列表和详情的 `can_download` 表示该文档的下载权限，原文、范围请求和导出各自重新校验。单篇授权不打开其他文档。受限用户的列表先过滤后分页，库和目录的计数仅统计可见文档。无法按来源拆分的整库视图、Wiki 图谱等对受限用户关闭。检索、DA 工具和 MCP 仅返回已核实归属且来源均可读的结果。

持久化企业专用 `KBGW_STATE_DIR` 并限制目录访问。`enterprise.db` 保存本地 owner、任务和短期 DA 绑定，`enterprise-contexts.db` 保存会话知识选择，`enterprise-audit.jsonl` 保存本地操作日志。上传分片和删除互斥状态保存在进程内，建议单 worker 或按库固定路由。

## 个人版（以下章节适用于 `KBGW_ENTERPRISE=false`）

调用方继续用 `Authorization: Bearer ${SERVICE_KEY}` 提交有对应能力的服务密钥。代表用户调用时，另加 `X-End-User-Token: Bearer ${USER_ACCESS_TOKEN}`。当 `KBGW_AUTHZ_MODE` 为 `shadow` 或 `enforce` 时，网关通过配置的 JWKS 验证 RS256 签名，检查签发方、受众、过期时间、`typ=access` 和非空 `sub`，并将 `sub` 作为权限服务的用户 ID，无效用户令牌返回 `401`。当 `KBGW_AUTHZ_MODE=off` 时，网关忽略 `X-End-User-Token`（不验签、不访问 JWKS、不调用权限服务，带无效令牌也不返回 `401`），调用方可以先完成改造并上线，再打开权限开关。用户入口应始终带上令牌，且不应向终端用户暴露服务密钥。

## 经 Swarm 调用：委托令牌

Swarm 的插件、MCP 连接器和 DA 经可信层（契约 `contracts/swarm-trust/v1`）调用时，不带 `X-End-User-Token`，而是带 Swarm 签发的委托令牌 `X-Delegation-Token`（DA 靠会话绑定）。`KBGW_TRUST_MODE` 打开且 `KBGW_AUTHZ_MODE` 不是 `off` 时，网关验完委托令牌，把其中的 `sub` 当作权限服务的用户 ID，和 `X-End-User-Token` 的 `sub` 走同一条判定路径。登录由 kb-auth 交给 auth-server 校验，`sub` 就是 auth-server 的用户名，和权限服务里的平台用户一致。

- `enforce` 下，`authz: true` 后端的库只由权限服务判定，网关自己的共享记录（`access.py`）不参与；其他后端的库仍按共享记录判定。`shadow` 和 `off` 下仍按共享记录判定，`shadow` 另外请权限服务判定并记录。
- 委托令牌的 `scope` 仍然限制能力：实际能力是服务密钥能力、令牌 `scope` 和权限服务判定三者都允许的部分。
- 判定请求的 `context` 另带 `trace`（委托令牌的追踪编号）和 `participant`（替用户办事的参与者，即 `act.sub`，如 `plugin:kb-manager`、`agent:deepanalyze`）。
- 同时带了 `X-End-User-Token` 和委托令牌、两者的用户不同时返回 `401`。
- `enforce` 下 `authz: true` 后端的库：`GET /v1/kbs` 每项的 `access` 为 `{"role": null, "shared": null, "owner": null, "managed_by": "authz"}`；`GET /v1/kbs/{kb_id}/access` 返回 `{"kb_id", "managed_by": "authz", "role": null}`；`PUT /v1/kbs/{kb_id}/access` 返回 `409`，共享在后端界面或权限控制面里改。

只有在网关的 `backends.yaml` 中设置 `authz: true` 的后端才做用户权限判定。阶段 A 对 WeKnora 后端启用此标记，使用现有 `wk_` 库 ID；未标记的后端保持原行为。本次改动不直接修改部署配置。

请求没有带 `X-End-User-Token` 且触及 `authz: true` 后端时，行为随 `KBGW_AUTHZ_MODE` 变化：

- `off`：只按服务密钥处理，不做缺令牌检查，也不向权限服务记录。
- `shadow`：继续按原有服务密钥放行，但会向权限服务 `POST /access/v1/unauthenticated` 记录一次（每个 HTTP 请求最多记一次，记录失败时只写告警日志，不阻断原请求）。
- `enforce`：先向权限服务记录一次，再拦截对 `authz: true` 后端的访问：
  - 针对单个库、文档、任务、证据、上传会话或建库（`POST /v1/kbs`）的请求，以及显式指定了 `kb_ids` 且包含 `authz: true` 后端的检索和逐行查找，返回 `401`（错误码 `end_user_token_required`）。该检查在查后端是否存在之前执行，目标不存在也返回 `401`。
  - 跨后端列库（`GET /v1/kbs`、MCP `list_knowledge_bases`）和未指定 `kb_ids` 的全范围检索/逐行查找（`POST /v1/search`、`POST /v1/grep`、MCP `search_knowledge`、`search_wiki`、`grep_documents`），不查询 `authz: true` 后端，仍返回其他 `authz: false` 后端的结果，并在 `unavailable_backends` / `failed_backends` / 提示信息里列出被跳过的受保护后端（`code` 为 `end_user_token_required`，不列出其知识库名称）。
  - 后端级配置接口（`/v1/settings`、`/v1/mineru*`）和只访问 `authz: false` 后端的请求不受影响。

| `KBGW_` 环境变量 | 默认 | 用途 |
| --- | --- | --- |
| `KBGW_USER_TOKEN_HEADER` | `X-End-User-Token` | 用户令牌请求头 |
| `KBGW_USER_JWKS_URL` | 未设置 | 可信签发方的 JWKS 完整地址，例如 `https://issuer.example.com/jwks.json` |
| `KBGW_USER_ISSUER` | 未设置 | JWT 预期 `iss` |
| `KBGW_USER_AUDIENCE` | `knowledge-scaffold` | JWT 预期 `aud` |
| `KBGW_AUTHZ_MODE` | `off` | `off`、`shadow` 或 `enforce` |
| `KBGW_AUTHZ_URL` | 未设置 | 权限服务根地址，例如 `https://policy.example.com` |
| `KBGW_AUTHZ_KEY` | 未设置 | 权限服务的 `access` 调用密钥，由运行环境注入 |
| `KBGW_AUTHZ_TIMEOUT` | `3` | 每次权限服务调用的超时（秒）；JWKS 请求也使用此超时 |
| `KBGW_AUTHZ_LIST_CACHE_SECONDS` | `5` | 预检库列表按用户和动作缓存的时长；`0` 禁用缓存 |

`off` 不调用权限服务；`shadow` 执行预检和复核并记录 `authz_shadow_filtered` 或 `authz_shadow_unavailable`，保持原结果；`enforce` 应用过滤，单项拒绝返回 `404`，权限服务不可用、超时或返回无效数据时返回 `503`。命中复核和单项判定不缓存。

## 知识库列表与 OJW 目录刷新

网关按后端复用知识库列表元数据，最长 5 秒。同一后端的并发读取只需一次成功请求。每个请求仍按当前身份核对访问权限，包括后端暂时离线时显示的库名。授权结果不写入元数据缓存。写入或健康状态变化使对应后端的缓存失效；读取失败不会被缓存。

OJW 适配器仅对同一服务身份下的文档列表、文件夹列表保留最多 128 个短期结果，每项有效期 2 秒。库详情只合并同时进行的请求；正文、证据和删除时的目录成员查询不复用这些结果。写操作、身份变化或权限拒绝会清除缓存。其他进程或直接在后端执行的变更需等待对应缓存过期。

## 请求编号和访问记录

每个 HTTP 请求都有 `X-Request-Id`，响应头也带回该值。网关接受单个 1–128 字符的编号，首字符为 ASCII 字母或数字，其余字符还可使用 `_`、`.`、`:` 和 `-`。缺失、重复或格式无效时，由网关生成编号。DA 转发也使用此编号。

带有效用户令牌（或委托令牌）且进入用户权限判定的请求，在 `shadow` 和 `enforce` 下都向权限服务发送 `context`，包括请求编号、入口操作名（如 `rest:search`、`rest:get_doc`、`mcp:search_knowledge`、`da:kb_search`）、模式及服务调用方名称；经委托令牌的请求另带 `trace` 和 `participant`。查询权限服务的访问记录时可用 `request_id` 串起该请求的判定。上下文只传审计元数据，排除令牌、密钥、检索词和文档内容。

`search/resource` 的预检结果默认按用户和动作缓存 5 秒。命中缓存时网关复用库列表，从而跳过权限服务调用和这一次的预检记录。返回前的批量判定每次调用权限服务并写记录。

## 判定模式

先配置 JWKS、权限服务和后端标记，再重启网关进入 `shadow`。核对 `user`、`action`、`removed_kb_count`、`removed_kb_ids`、`removed_item_count`，确认误差和服务故障已排查后切换为 `enforce`。回退到 `shadow` 保留观测，回退到 `off` 停止判定并忽略用户令牌；两种回退均需重启网关。运行日志应按授权审计日志的要求管控。

| 动作 | 读取范围 |
| --- | --- |
| `kb.retrieve` | 检索、逐行查找、证据；先按授权库限制检索，再复核命中。Wiki 检索命中还需通过全部来源文档所属库的复核。 |
| `kb.meta` | 列库和取库元信息，包括 MCP 列库。 |
| `kb.view` | 读文档、分块、正文、结构、内嵌资源、文档列表、Wiki、任务/报告和内容视图，包括 MCP/DA 对应读取。 |
| `kb.export` | 下载原文件和格式导出。 |

在 `enforce` 下，接入权限的后端的检索诊断不再透传；逐行查找的该后端计数仅覆盖可见命中。DA 对受保护后端改用网关可检查的通用读取路径。无法确认来源的受保护 Wiki 检索命中和详情按无权处理。

写操作先检查原有服务密钥能力。请求带用户令牌、目标后端设置 `authz: true` 且网关运行于 `shadow` 或 `enforce` 时，再按下表检查用户权限。`shadow` 记录本应拦截的请求并保持放行。`enforce` 下权限不足或无法确认所属库时返回 `404`，权限服务异常时返回 `503`。访问记录保存判定和请求上下文。

| 写操作 | 用户权限 |
| --- | --- |
| `POST /v1/kbs` | `enforce` 返回 `403 create_in_backend_ui`，请在 WeKnora 界面建库。经网关使用通道密钥创建的库不会把发请求的人记为创建者。 |
| 修改库、生成或应用库配置 | `kb.configure` |
| 删除库 | `kb.delete` |
| 整库重处理、文件/文本/URL 上传、分片上传、删除文件夹、库动作、Wiki 写操作 | 目标库的 `kb.write` |
| 文档重处理、取消、删除、重生成问题、分块更新问题、文档动作、任务取消、DA `reprocess_document` | 所属库的 `kb.write` |
| 后端设置 `/v1/settings`、`/v1/mineru*`、`/v1/media/*` | 已登录用户的配置按组织及账号隔离；保留受信服务的原有能力校验 |

分片上传开始时从请求读取 `kb_id`。上传分片和完成时通过网关当前进程中的会话归属再次检查。若归属已过期或在重启后丢失，受保护请求须重新开始上传。受保护后端更新分块问题时须能通过 `GET /v1/chunks/{chunk_id}` 取得 `kb_id` 或 `doc_id`，否则网关在 `enforce` 下返回 `404`。当前 MCP 工具均为读取操作。
