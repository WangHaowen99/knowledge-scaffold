# WeKnora 适配器

适配器把 WeKnora 接成 `knowledge-provider/v1` 后端，库和文档 ID 保持 `wk_` 前缀。通道密钥只限定平台可访问的上游范围；用户权限仍由调用方（如 kb-gateway）判定。

| 环境变量 | 用途 |
| --- | --- |
| `WEKNORA_API_BASE` | WeKnora API 基地址，例如 `https://service.example.net/api/v1`。 |
| `WEKNORA_API_KEY` | 旧的单通道密钥；启用多通道后仍是默认通道。 |
| `WEKNORA_TENANT_KEYS` | 逗号分隔的 `工作空间ID=环境变量名`；右边不填密钥值。每个工作空间使用自己的 `full_access` 密钥。例如 `tenant_a=WEKNORA_API_KEY,tenant_b=WEKNORA_CHANNEL_B`；部署时替换左侧占位 ID，并单独注入对应密钥环境变量。 |
| `WEKNORA_DEFAULT_TENANT` | 建库目标，须在多通道映射中；未设置时使用 `WEKNORA_API_KEY` 所属空间。两者都未设置时，多通道读操作可用，但建库不会猜测目标空间。 |
| `WEKNORA_CATALOG_TTL_S` | 库归属目录的缓存秒数，默认 `30`，设为 `0` 禁用复用。 |

只配 `WEKNORA_API_KEY` 时，适配器沿用单通道行为。多通道模式合并库列表并按 ID 去重，共享库使用其所有者空间的通道；没有配置所有者通道的共享库不会用接收方通道兜底。建议将默认密钥也写进空间映射（复用同一个环境变量），这样健康检查可报告它的工作空间 ID，否则使用 `default` 标识。

跨空间检索按库归属分组，合并命中后用原有的分数、精确匹配及 Wiki 融合规则取 `top_k`。Grep 保持原契约的匹配顺序和命中限制，底层库和文档读取按归属路由。文档归属从列表、检索或详情填充至进程内缓存；冷缓存时最多逐个探测 **N** 个通道（N 为不同密钥数），再发起一次实际操作。文档详情可直接复用探测成功的响应。

`/healthz` 在部分通道不可用时返回 HTTP 200、`status: degraded` 和 `unavailable_tenants`，其余通道继续工作；所有通道不可用时返回 HTTP 503。MinerU 的部署级设置仍作用于默认通道；授权同步继续使用独立的只读数据库连接。

把已有 WeKnora 接入知识平台并启用按用户权限管理的完整运维步骤见 [WeKnora 接入权限管理说明](docs/authz-integration.md)。
