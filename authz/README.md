# 阶段 A 权限服务

独立的 HTTP 权限服务。FastAPI 提供判定、资源与身份同步及管理接口。PostgreSQL 保存身份、资源、角色、授予和审计记录，OpenFGA 判断有效权限。服务自身无需持久卷。

把已有的 WeKnora 接入并启用按终端用户的权限管理，见 [WeKnora 接入权限管理说明](../kb-suite/service/weknora-adapter/docs/authz-integration.md)。

## 接口

除 `GET /healthz` 外，所有业务接口要求 `Authorization: Bearer <key>`。完整请求和响应见 [OpenAPI](openapi/authz-v1.yaml)。

| 能力 | 接口 | 用途 |
| --- | --- | --- |
| `access` | `POST /access/v1/evaluation`、`/evaluations`、`/search/resource`、`/unauthenticated` | 检查单条、按请求顺序检查多条、列出可访问的库，以及记录缺少用户令牌的访问请求。批量条目可覆盖顶层 `subject`、`action`、`resource` 和 `actor`。 |
| `resources` | `POST /resources/v1/register`、`/unregister`，`PUT /resources/v1/sources/{source}/snapshot` | 登记、移除、整批替换来源资源。知识库必须有同源空间作为 `parent`。移除空间时需同时移除或迁移其库。移除资源也移除其授予。 |
| `identity` | `PUT /identity/v1/sources/{source}/snapshot`，`GET /identity/v1/Users/{id}`、`/Groups/{id}`，`PUT /identity/v1/platform-users/{id}` | 整批更新来源身份，查询用户与组，逐条写入平台用户。SCIM 风格字段包括 `userName`、`emails`、`active`、`displayName`、`members`。组成员使用 `{type,value}`。平台身份写入需要绑定 `platform` 的调用方。 |
| `admin` | `/admin/v1/roles`、`/grants`、`/sources/{source}/grants`、`/agents/{id}`、`/links`、`/model`、`/explain`、`/access`、`/audit-events` | 查看和修改自定义角色及授予、替换授予快照、停用 Agent、管理身份关联、查看模型信息、查询权限来源与资源可访问主体、记录控制面审计事件。内置角色定义只读。手工关联、权限来源查询、资源访问主体查询、日志查询和审计事件写入要求未绑定来源的管理员。 |

- 快照返回 `added`、`updated` 和 `deleted`。授予快照要求每条记录提供 `external_key`，同一来源下按该键保留授予 ID。整批替换会删除该来源未提交的授予，包括没有外部键的单条授予。资源和身份首次全量同步后再提交授权快照。
- 只有 `agent` 主体支持 `expires_at`，时间必须带时区。用户或组带到期时间时返回 422。快照一次列出全部不合格条目的 `detail.external_keys`，拒绝整批请求且不写入。未到期和恰好到期时均可匹配，以服务端 UTC 时钟为准。
- 自定义角色只组合已有且适用于其资源类型的权限点，不能包含授权类权限点。修改角色后会重算已有授予。绑定来源的管理员只能向本来源主体和资源授予权限。未绑定来源的管理员可以直接向已登记的平台用户授予外部资源权限。
- 平台用户判定包含自身和已关联的活跃外部用户。两者任一可访问即可允许。请求中另有 `actor` 时再与该 Agent 权限取交集。停用或未登记的用户、Agent 无权访问。Check 和 BatchCheck 使用 `HIGHER_CONSISTENCY`，ListObjects 使用默认一致性。
- 数据库或引擎错误返回 503，调用方必须视为拒绝。写入先提交 PostgreSQL 及待同步元组，再更新 OpenFGA。如果引擎同步失败，后台任务会重试，判定在待同步期间返回 503。写入收到 503 时可读回状态或重发相同快照，单条新增授予可用 `external_key` 查询确认。

逻辑 ID 和授权元组格式见 [模型说明](model/README.md)。API 的 `{type,id}` 将类型和 ID 分开，外部 ID 保留 `ext:wk/`。URL 路径参数可以对整个 ID 做百分号编码。服务仅在 OpenFGA 边界编码 ID 中的冒号。

## 访问记录与管理审计

`POST /access/v1/evaluation` 和 `/access/v1/evaluations` 为每条允许或拒绝的判定写一行。批量判定最多 1000 条，同一请求的记录通过一条 SQL 写入。`POST /access/v1/search/resource` 写一行，包含返回的库 ID 列表和数量，`decision` 和 `resource_id` 为 `null`。`POST /access/v1/unauthenticated` 为缺少用户令牌的请求写一行，返回 `{"recorded": true}`，记录中 `endpoint` 为 `unauthenticated`、`subject_type` 为 `client`、`subject_id` 为 `context.client`（缺失时使用调用方名称）、`decision` 为 `false`，`resource` 省略时 `resource_type` 为 `kb`、`resource_id` 为 `null`。记录还包含时间、调用方名称、主体、可选 actor、动作、判定接口和资源类型。默认在写入成功后返回结果。写入失败时返回 `503`，调用方须视为拒绝。

四个接口接受可选的顶层 `context`。`request_id`、`operation`、`mode`、`client`、`trace` 和 `participant` 各允许 1–128 个字符（`trace` 是 Swarm 委托令牌的追踪编号，`participant` 是替用户办事的参与者，如 `plugin:kb-manager`；kb-gateway 处理委托令牌时填写），控制字符或超长字段返回 `422`。批量判定共享顶层上下文。省略上下文时，`client` 使用已认证的调用方名称，其余上下文字段留空。记录仅用于审计元数据，禁止在上下文字段中传递令牌、密钥、检索词、文档内容或个人信息。

查询需要未绑定来源且拥有 `admin` 能力的调用方。

| 接口 | 可选精确筛选条件 |
| --- | --- |
| `GET /admin/v1/access-log` | `trace`（Swarm 追踪编号）、`subject`（主体 ID）、`resource`（资源 ID，也匹配搜索结果中的库 ID）、`action`、`decision`（`true` 或 `false`）、`endpoint`（`evaluation`、`evaluations`、`search`、`unauthenticated`）、`request_id`、`operation`、`exclude_operation`。筛选 `decision` 时不返回 `search` 记录。用 `operation=sync:compare` 查询同步自检，用 `exclude_operation=sync:compare` 排除它，仍保留未标记操作名的记录。 |
| `GET /admin/v1/audit-log` | `caller`、`actor`（控制面操作人）、`actor_only`（为 `true` 时只返回包含 `actor` 的控制面操作记录）、`operation`、`object`（管理操作对象）。结果里包含 `actor` 和 `detail`。 |
| `POST /admin/v1/audit-events` | 记录控制面操作审计事件，必填 `actor`、`operation`、`object`（长度 1–128 且不含控制字符），可选 `detail`（JSON 对象，序列化后不超过 8192 字节）。返回 `201` 和写入的记录，`caller` 取当前调用方名称。 |

## 权限解释与访问主体查询

两个接口都需要未绑定来源且拥有 `admin` 能力的调用方：

- `GET /admin/v1/explain?subject=<type>:<id>&resource=<type>:<id>[&action=<权限点>]`：说明某个主体对某个资源为什么有权限或为什么没有权限。提供了 `action` 时，`allowed` 字段直接调用与 `POST /access/v1/evaluation` 相同的 OpenFGA 判定路径得出；未提供 `action` 时 `allowed` 为 `null`。`paths` 按 PostgreSQL 数据推导，每条路径按顺序列出主体、关联的外部用户（如有）、逐层所属组、命中的授权记录以及覆盖到目标资源的方式（直接授在目标资源上为 `direct`，授在知识库所属空间上继承为 `space_inherited`），并附带角色适用权限点和主体/组的显示名。提供了 `action` 时只返回包含该权限点的路径；没有命中路径时 `paths` 为空数组。
- `GET /admin/v1/access?resource=<type>:<id>[&action=<权限点>]`：列出能访问指定资源的主体，将组展开到启用的具体用户和 Agent，并把外部用户的授权同步列出到关联的启用平台用户；每个主体附带显示名、来源以及命中的角色和授权 ID 列表。提供了 `action` 时只返回拥有该权限点的主体与对应授权。

### 推导规则与和 OpenFGA 可能不一致的情况

`explain` 与 `access` 基于 PostgreSQL 中的 `principals`、`user_links`、`groups`、`group_members`、`resources`、`grants`、`roles` 推导：

1. 已停用或未登记的主体不展开路径。平台用户会同时检查自身及 `user_links` 中关联的启用外部用户。
2. 沿 `group_members` 向上（`explain`）或向下（`access`）展开嵌套组，遍历时跳过环路。
3. 资源为 `kb` 时同时检查直接授在该库上的授权和授在父空间 `parent` 上的授权，只保留在 `roles.yaml` 中同时适用于授权资源类型和目标资源类型的权限点。
4. 存在依赖的权限点（目前为 `kb.export` 依赖 `kb.view`）按单个 OpenFGA 主体（平台用户自身或单个外部用户）聚合其全部有效授权后校验，与 OpenFGA 的 `export: export_grant and view` 一致。
5. 带 `expires_at` 的授权以当前服务端 UTC 时间判断，满足 `now <= expires_at` 视为有效，已过期的会被过滤并在返回 `notes` 中标出。

可能与 OpenFGA 判定不一致的情况（不一致时 `explain` 会在 `notes` 中标出）：

- **同步延迟窗口**：写入 PostgreSQL 后、尚未完成向 OpenFGA 同步期间，`explain`/`access` 读取 PostgreSQL 数据，而 OpenFGA 判定会返回 `503` 或旧元组结果。
- **过期时间临界点**：`explain` 先调用 OpenFGA 判定再查 PostgreSQL，两者各自取一次当前时间；如果授权恰好在两次取时间之间到期，判定结果与推导路径可能不一致。
- **组嵌套深度**：PostgreSQL 推导只按无环遍历，不限制深度；OpenFGA 对图解析深度有上限（默认 25 层），超过上限时 OpenFGA 可能判定失败而推导仍给出路径。
- **未来新增的自定义 OpenFGA 条件**：目前模型仅有 `not_expired` 条件，若后续增加其他条件，纯 SQL 推导无法评估。

### 一致性核对脚本

`tools/explain_check.py` 用于对指定主体和知识库批量比对 `/admin/v1/explain`、`/admin/v1/access` 与 `/access/v1/evaluations` 的结果：

```sh
AUTHZ_URL=http://127.0.0.1:18091 \
AUTHZ_ADMIN_KEY=<未绑定来源的 admin 密钥> \
AUTHZ_ACCESS_KEY=<access 密钥> \
AUTHZ_DATABASE_URL=postgres://<user>:<password>@127.0.0.1:15434/authz \
python tools/explain_check.py --actions kb.retrieve,kb.view,kb.export,kb.write
```

可用 `--subjects user:alice,user:ext:wk/u1` 和 `--kbs wk_k1,wk_k2` 手动指定范围（两者都指定时不需要 `AUTHZ_DATABASE_URL`）。全部一致退出码为 `0`，发现不一致会打印明细并以退出码 `1` 退出。

两个接口都支持带时区的 `start`（含）和 `end`（不含），按时间和记录 ID 倒序返回 `{items, next_cursor}`。`limit` 默认为 100，范围为 1–500。下一页沿用原筛选条件，将返回的 `next_cursor` 作为 URL 编码后的 `cursor` 参数。`next_cursor` 为 `null` 表示已到末页。访问记录在服务启动时和此后每 24 小时清理一次，管理审计沿用现有保留行为。

## 配置

| 环境变量 | 说明 |
| --- | --- |
| `AUTHZ_DATABASE_URL` | PostgreSQL 连接字符串，必填。 |
| `AUTHZ_OPENFGA_URL` | OpenFGA HTTP 基地址，默认 `http://localhost:8080`。 |
| `AUTHZ_SOURCES_FILE` | 来源 YAML，默认 `deploy/sources.yaml`。包含 `id`、`token_env`、`principal_prefix`、`resource_prefix`。 |
| `AUTHZ_KEYS` | `名字=凭据环境变量名:能力,能力`，多个条目以分号分隔。`名字@来源=...` 将调用方绑定到来源。外部来源绑定的调用方需引用该来源的 `token_env`。 |
| `AUTHZ_AUTHSERVER_URL` | 可选的平台身份服务基地址。 |
| `AUTHZ_AUTHSERVER_TOKEN_ENV` | 可选的管理令牌环境变量名，与 URL 一起配置。Compose 在提供 `AUTHZ_CONNECTOR_TOKEN` 时默认使用该变量名；两者均未设置且未提供 URL 时关闭连接器。 |
| `AUTHZ_AUTHSERVER_SYNC_SECONDS` | 轮询间隔，默认 60 秒。连接器读取 `/admin/users`，支持分页或全量响应，按 `username` 写入平台用户。 |
| `AUTHZ_ACCESS_LOG_REQUIRED` | 默认 `true`。设为 `false` 时，访问记录写入失败只告警，仍返回判定结果。 |
| `AUTHZ_ACCESS_LOG_DAYS` | 访问记录保留天数，默认 90，范围为 1–36500。 |

## Compose 和测试

在 `authz/` 下执行。将 `deploy/.env.example` 复制为 `deploy/.env`，填写本次环境独立生成的密码和密钥。示例密码使用适用于 URI 的字符。数据库初始化和引擎迁移由 Compose 处理，三个常驻服务的宿主机端口均绑定 `127.0.0.1`。OpenFGA 和 PostgreSQL 端口供本地诊断和集成测试使用。部署环境应限制对这些端口和容器网络的访问。

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml up --build -d --wait
curl --fail http://127.0.0.1:18091/healthz

python3.11 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
pytest -m 'not integration'
```

模型一致性测试使用已安装的 `fga` 或本地 `openfga/cli` 镜像，工具均未安装时跳过该项。集成测试会覆盖 `wk` 来源快照，应只对临时测试栈运行。在 shell 中加载本次测试栈的配置，然后设置以下变量。更改 Compose 端口时同步修改测试端口。

```sh
set -a
. deploy/.env
set +a
export AUTHZ_TEST_URL="http://127.0.0.1:${AUTHZ_HTTP_PORT:-18091}"
export AUTHZ_TEST_OPENFGA_URL="http://127.0.0.1:${AUTHZ_OPENFGA_PORT:-18092}"
export AUTHZ_TEST_DATABASE_URL="postgres://authz:${AUTHZ_DB_PASSWORD}@127.0.0.1:${AUTHZ_POSTGRES_PORT:-15434}/authz"
pytest -m integration
docker compose --env-file deploy/.env -f deploy/compose.yaml down
```

## 角色名称

`GET /admin/v1/roles` 返回角色显示名 `name`，`/admin/v1/grants` 同时返回角色 ID `role` 和显示名 `role_name`。通过管理接口创建的自定义角色以 ID 作为显示名，仍禁止包含授权类权限点。`roles.yaml` 的预设 `owner` 以及 `source: wk` 的内置角色可包含授权类权限点，以映射 WeKnora 的工作空间管理员和创建者。

服务启动时清理已从角色目录移除且没有授权引用的预设角色。有引用的来源角色会在来源授权快照移除最后一条引用后清理。

## 已知限制

- OpenFGA 默认每次非流式 ListObjects 最多返回 1000 条，查询时限为 3 秒。调用方不应依赖超过上限或超时场景中的列表完整性。阶段 A 库数量在此范围内，仍应按需要逐项检查。
- email 去首尾空白、转小写后，平台侧恰有一名用户且外部来源侧也恰有一名用户时建立 `email_auto`。不再唯一或地址变化会撤销自动关联，手工关联不受邮箱变化影响。平台开放注册且不验证邮箱时，使用他人的邮箱注册可能取得其权限。待上线可信邮箱验证前，只应将该能力用于受控环境。
- R-30 组嵌套决策待定。阶段 A 支持同源无环嵌套，实际深度受 OpenFGA 的解析限制约束。连接器按上游返回的账号做更新，需由上游停用同步或调用平台用户接口显式停用已删除的账号。
- 资源和授权变更使用 PostgreSQL 锁串行化。阶段 A 在写入时计算全量元组差集，只有差异元组会提交 OpenFGA。
