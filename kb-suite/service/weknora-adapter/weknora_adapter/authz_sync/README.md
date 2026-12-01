# WeKnora 权限同步

将 WeKnora v0.9.0 的用户权限同步到权限服务的 `wk` 来源，用于经 `kb-suite` 进入的请求。每轮使用同一 PostgreSQL 只读快照，先计算资源、身份、授权，再依次整批替换。非空用户邮箱仅写入身份快照，供权限服务自动关联，不写入同步日志。

API 密钥和共享智能体的调用留在 WeKnora。同步只读取智能体的库范围及共享记录，为共享空间的全部成员组授 `wk_share_viewer`。`selected` 授在来源空间仍存在的选中库上，`all` 授在来源空间上。身份快照的 `agents` 始终为空列表。

## 配置和运行

| 环境变量 | 说明 |
|---|---|
| `WEKNORA_AUTHZ_DB_DSN` | 来源 PostgreSQL 的只读连接；优先于独立参数。 |
| `WEKNORA_AUTHZ_DB_HOST`、`WEKNORA_AUTHZ_DB_PORT`、`WEKNORA_AUTHZ_DB_NAME`、`WEKNORA_AUTHZ_DB_USER`、`WEKNORA_AUTHZ_DB_PASSWORD` | 独立连接参数；端口默认 `5432`。连接多个网络时，使用能唯一定位来源数据库的主机名。 |
| `WEKNORA_AUTHZ_URL`、`WEKNORA_AUTHZ_SOURCE_KEY` | 权限服务地址及 `wk` 来源的写入密钥。 |
| `WEKNORA_AUTHZ_ACCESS_KEY`（或 `AUTHZ_ACCESS_KEY`） | 自检所用的判定密钥，不能用快照写入密钥代替。 |
| `WEKNORA_AUTHZ_SYNC_ENABLED`、`WEKNORA_AUTHZ_SYNC_SECONDS` | adapter 后台任务默认关闭；设为 `true` 启用，默认每轮结束后等 30 秒。 |
| `WEKNORA_AUTHZ_COMPARE_SECONDS` | 无写入变化时两次自检的最小间隔，默认 600 秒，须为正数。 |

在 adapter 环境中运行 `python -m weknora_adapter.authz_sync once` 同步一轮，或把 `once` 换成 `run` 持续同步。启用后台任务时只运行一个同步实例，不与 `run` 或另一个写入同一来源的任务并行。相同快照在同一进程内跳过；单独运行 `once` 会再次发送整批快照，由服务返回增删改计数。写入中断后下一轮重发全量；三次接口调用之间没有跨接口原子性。

使用 `bash tools/authz_sync/create_reader.sh` 创建 `authz_reader`；运行前配置 `WEKNORA_AUTHZ_POSTGRES_CONTAINER` 和适配器视角的 `WEKNORA_AUTHZ_DB_HOST`。脚本只为读取所需表及列授权，已有私有配置时复用密码，结果保存在仓库外的 `~/.config/ks-authz/weknora-reader.env`（0600）。升级已有同步任务时，先重新运行脚本以补齐 `users.email` 列权限。在可信环境内加载此文件，勿将它加入仓库或镜像。

升级已有部署时，读取空间和共享空间名称需要分别为 `tenants.name`、`organizations.name` 开放列级 `SELECT`。新建只读账号的脚本已包含这两列。缺少列权限或名称为空时，组显示名使用来源 ID，同步和权限判定照常运行。

升级后可运行 `bash tools/authz_sync/create_reader.sh --revoke-api-keys-only`，只收回原有 `tenant_api_keys` 表级和列级 `SELECT`。此模式只需配置 `WEKNORA_AUTHZ_POSTGRES_CONTAINER`。

## 比对与限制

启动后首轮、资源/身份/授权有实际增删改的轮次，以及距上次成功自检已达到配置间隔的轮次执行自检。任务用本轮只读快照与权限服务判定比对。日志记录总数、一致数、差异数及前 20 条去标识差异（比对序号、主体类型、期望和实际等级）。判定请求带 `operation=sync:compare`、`client=weknora-authz-sync`，可在访问记录中用 `operation=sync:compare` 查询，或用 `exclude_operation=sync:compare` 排除。

`GET /v1/authz-sync/status` 使用适配器原有的 Bearer 鉴权，返回 `enabled` 和 `latest`。尚未完成首轮或任务关闭时 `latest` 为 `null`。完成后包含 UTC 起止时间、`duration_ms`、各写入阶段的 `deltas`、`comparison`、`last_comparison_at` 和 `error`。跳过自检的成功轮次保留上次自检结果及时间。失败轮次保留已确认的写入计数和最近成功自检时间，`comparison` 为 `null`。切换到 `enforce` 前须同时确认最近一轮无错误、有效比对数大于零、差异为零，并验证平台用户真正获得了预期库权限；本比对只覆盖 WeKnora 快照主体，不验证平台邮箱关联。

同步后运行 `python -m weknora_adapter.authz_sync compare`。设置 `WEKNORA_AUTHZ_ACCESS_KEY`（或 `AUTHZ_ACCESS_KEY`），使用判定密钥。工具比较每位用户对每个库的查看、检索等级，并用场景当前阶段的已采集结果做第二项比对。私有输入默认读 `~/.config/ks-authz/weknora-fixture.json`、`~/.config/ks-authz/weknora-observed.json`，可通过 `WEKNORA_AUTHZ_FIXTURE_PATH`、`WEKNORA_AUTHZ_OBSERVED_PATH` 覆盖。有差异或无法比对时返回非零，输出仅供受控环境检查。

- 只比较库详情和检索等级。已采集结果必须与当前场景阶段一致。写入、管理操作仍按阶段 A 的边界处理。
- WeKnora 的库列表不显示临时库，权限服务的列表结果会包含有权访问的临时库。
