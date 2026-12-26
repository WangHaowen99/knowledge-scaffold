# WeKnora 适配器

适配器把 WeKnora 接成 `knowledge-provider/v1` 后端，库和文档 ID 保持 `wk_` 前缀。通道密钥只限定平台可访问的上游范围；用户权限仍由调用方（如 kb-gateway）判定。

| 环境变量 | 用途 |
| --- | --- |
| `WEKNORA_MAX_CONNECTIONS` | 业务连接池上限，默认 `64`。上传、列表和检索共用。 |
| `WEKNORA_BG_MAX_CONNECTIONS` | 后台分块统计连接池上限，默认 `8`。 |
| `WEKNORA_PROBE_MAX_CONNECTIONS` | 探活连接池上限，默认 `8`。 |
| `WEKNORA_API_BASE` | WeKnora API 基地址，例如 `https://service.example.net/api/v1`。 |
| `WEKNORA_API_KEY` | 旧的单通道密钥；启用多通道后仍是默认通道。 |
| `WEKNORA_TENANT_KEYS` | 逗号分隔的 `工作空间ID=环境变量名`；右边不填密钥值。每个工作空间使用自己的 `full_access` 密钥。例如 `tenant_a=WEKNORA_API_KEY,tenant_b=WEKNORA_CHANNEL_B`；部署时替换左侧占位 ID，并单独注入对应密钥环境变量。 |
| `WEKNORA_DEFAULT_TENANT` | 建库目标，须在多通道映射中；未设置时使用 `WEKNORA_API_KEY` 所属空间。两者都未设置时，多通道读操作可用，但建库不会猜测目标空间。 |
| `WEKNORA_CATALOG_TTL_S` | 库归属目录的缓存秒数，默认 `30`，设为 `0` 禁用复用。 |
| `WEKNORA_AUTHZ_ADMIN_KEY` | 权限控制面接口 `/v1/authz-admin/*` 的独立 Bearer 密钥；未设置时这些接口返回 404，不能与 `WEKNORA_ADAPTER_KEY` 共用。 |
| `WEKNORA_ADMIN_TENANT_KEYS` | 逗号分隔的 `工作空间ID=环境变量名`；右边写环境变量名。用于向 WeKnora 发起成员和库共享写操作，每个工作空间使用自己的 `full_access` 密钥（不同工作空间不能共用同一密钥）。 |

三个连接池按适配器进程和上游通道分别创建。请设置正整数，小于 1 的值按 1 处理。Compose 从宿主环境或 `--env-file` 读取上述变量，修改后需重新创建 `weknora-adapter` 容器。多进程、多副本或多通道部署时，按实际通道总数核算上游连接预算。连接池只限制上游连接数，不能限制同时进入适配器的上传任务数。

单副本重建时，网关可能暂时把适配器标为不可用。网关默认每 60 秒刷新一次后端能力。调参后请检查工作台的后端状态和知识库列表，确认恢复后再放开批量上传。

只配 `WEKNORA_API_KEY` 时，适配器沿用单通道行为。多通道模式合并库列表并按 ID 去重，共享库使用其所有者空间的通道；没有配置所有者通道的共享库不会改用接收方通道替代。建议将默认密钥也写进空间映射（复用同一个环境变量），这样健康检查可报告它的工作空间 ID，否则使用 `default` 标识。

跨空间检索按库归属分组，合并命中后用原有的分数、精确匹配及 Wiki 融合规则取 `top_k`。Grep 保持原契约的匹配顺序和命中限制，底层库和文档读取按所属工作空间转发到对应通道。文档归属从列表、检索或详情填充至进程内缓存；冷缓存时最多逐个探测 **N** 个通道（N 为不同密钥数），再发起一次实际操作。文档详情可直接复用探测成功的响应。

`/healthz` 在部分通道不可用时返回 HTTP 200、`status: degraded` 和 `unavailable_tenants`，其余通道继续工作；所有通道不可用时返回 HTTP 503。MinerU 的部署级设置仍作用于默认通道；授权同步继续使用独立的只读数据库连接。

配置 `WEKNORA_AUTHZ_ADMIN_KEY` 后，适配器开放 `/v1/authz-admin/*` 供平台管理服务查询和修改 WeKnora 权限状态（每次请求必须携带 `Authorization: Bearer <WEKNORA_AUTHZ_ADMIN_KEY>` 和 `X-Operator`）：

- `GET /v1/authz-admin/state`：在只读数据库事务内读取工作空间、成员、用户、知识库、共享空间、库共享和智能体共享快照。
- `GET /v1/authz-admin/sync`：查询权限同步启用状态和最近一轮同步、自检结果（与 `GET /v1/authz-sync/status` 返回一致）。
- `POST /v1/authz-admin/workspaces/{workspace_id}/members`、`PUT /v1/authz-admin/workspaces/{workspace_id}/members/{user_id}`、`DELETE /v1/authz-admin/workspaces/{workspace_id}/members/{user_id}`：按工作空间选用 `WEKNORA_ADMIN_TENANT_KEYS` 调 WeKnora 增改删成员（不允许授予 `owner`），完成后立即触发一轮同步。
- `POST /v1/authz-admin/kbs/{kb_id}/shares`、`PUT /v1/authz-admin/kbs/{kb_id}/shares/{share_id}`、`DELETE /v1/authz-admin/kbs/{kb_id}/shares/{share_id}`：按库所属工作空间调 WeKnora 增改删库共享，完成后立即触发一轮同步。
- `POST /v1/authz-admin/sync`：立即执行一轮同步和自检，不跳过内容未变化的写入；如果后台正在同步，则等待当前轮结束后合并执行一轮，超时返回 504。

把已有 WeKnora 接入知识平台并启用按用户权限管理的完整运维步骤见 [WeKnora 接入权限管理说明](docs/authz-integration.md)。
