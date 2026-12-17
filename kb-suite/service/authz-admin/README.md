# 权限控制面（authz-admin）

## 企业版知识权限管理

设置 `AUTHZ_ADMIN_ENTERPRISE=true`，配合独立部署的 `AUTHZ_ENTERPRISE=true` 和 `KBGW_ENTERPRISE=true` 使用。镜像内同时构建两种入口，企业模式只提供知识权限页及其管理接口，禁用个人版登录、账号管理、关联与同步路由。未设置企业开关时保持个人版行为。

| 企业版服务端变量 | 配置说明 |
| --- | --- |
| `AUTHZ_ADMIN_IDENTITY_URL` | Identity 基地址，服务端请求 `GET /v1/auth/me`，固定 `X-Jiuwen-Web-Surface` 为 `manager`，由 Identity 校验管理面令牌和账号状态。 |
| `AUTHZ_ADMIN_MEMBERSHIP_KEY` | 可选的只读组织成员核验密钥。配置后仅调用 Identity 的只读成员核验接口，无需为普通管理员开通完整目录。以服务密钥方式注入，不传入浏览器。 |
| `AUTHZ_ADMIN_MANAGER_URL` | Manager Server 基地址，不含 `/api`。请求 `GET /api/v1/authz/me`，要求业务码 200、用户 ID 与 Identity 一致且 `manager_access=true`。 |
| `AUTHZ_ADMIN_PLATFORM_ROLE_IDS` / `AUTHZ_ADMIN_PLATFORM_PERMISSIONS` | 逗号分隔的 Manager 稳定角色 ID 或显式管理权限码，任一精确匹配才授予平台知识管理资格。两项默认均为空。若使用上游预置角色，可将角色列表设为 `platform_admin`。请勿配置菜单角色或显示名称。映射会忽略 `knowledge:read`、示例入口角色 `knowledge_entry`、`manager_access` 和 `is_platform_admin`。 |
| `AUTHZ_ADMIN_AUTHZ_URL` / `AUTHZ_ADMIN_AUTHZ_ADMIN_KEY` | 企业 authz 基地址及通过密钥管理注入的 admin 密钥。仅服务端调用 `POST /enterprise/v1/management/{action}`。 |
| `AUTHZ_ADMIN_ALLOWED_HOSTS` / `AUTHZ_ADMIN_STATIC_DIR` | 允许代理转发的 Host。镜像已包含静态目录，自行部署时将目录指向含 `enterprise.html` 和 `assets/` 的前端构建产物。 |

Manager Web 在登录后用同源 iframe 打开 `/admin/authz/`。反向代理将无尾斜杠路径重定向至此，转发时剥离 `/admin/authz/` 前缀并保留 `Authorization`、`X-Admin-Request` 和 JSON 请求体。允许同源嵌入，使用受保护的传输通道。页面每次请求读取 Manager 已有的 `localStorage` 项 `openjiuwen_access_token`，续期和退出由 Manager 处理。勿在 URL 或日志中传递凭据。

页面通过 `POST /api/enterprise/{action}` 调用本服务。每次请求核验会话，由代理填写 `actor_id` 和 `platform_admin`。首次 `overview` 仅枚举可管理组织。后续请求指定 `tenant_id`，按该组织的管理范围返回资源、知识角色、有效授权、共享策略和审计。仅有菜单入口且无管理范围时返回 403。管理身份自身不授予阅读权。OJW 只读。

平台可通过 `scope` 任免组织与 DA 空间管理员，组织只能任免本组织的 DA 空间管理员。平台和组织管理员可用 `space` 和 `group` 维护组织内的空间、建库对象与嵌套授权组。空间管理员可调整受管空间的建库对象，不能改名或新建空间。

「知识库授权」默认汇总当前组织的 DA 整库权限。平台和组织知识管理员可选全部空间或一个空间。空间管理员必须选中至少一个受管空间，仅有一个时自动锁定。可按成员、库名、空间名搜索，点击库名进入单库名单进行分配或撤销。

汇总只使用本次 `overview` 核实过的成员和资源。同一成员在同一库的直接授权、嵌套组、组织全员及所有者共享合并为一行，按授权记录保留的动作计算，所有权单独标识。点「详情」通过 `lookup` 核对组路径和可建库范围。文档访问例外仍然生效。成员核验失败时暂停按人汇总，仍可选择单库查看及撤销授权。

| 动作 | 适用范围与行为 |
| --- | --- |
| `role` | 平台维护平台模板，平台与组织管理员可新建及复制组织角色。修改需同时提交角色 ID 与版本。停用前按 `usage_count` 确认影响。上传可单独授予，下载、更新和删除资料均需阅读权限。 |
| `assignment` | 仅变更受管 DA 库的管理员授权。新增或替换时使用当前角色 ID 和版本。撤销可核对授权时的版本，保留所有者共享和所有权。组织全员用 `subject_type=all` 和 `subject_id=all` 动态表示。 |
| `revoke-share` | 平台、组织和空间知识管理员可在各自管理范围内收回一条 DA 所有者共享。提交组织、库、接收对象、原共享人 `shared_by`、角色 ID、版本和当前动作。两层服务均核对共享记录，记录变化时返回 409。管理员不能代所有者新增或修改共享。 |
| `policy-preview`、`policy` | 平台与组织管理员设置组织上限，空间只能收窄。先预览受影响的所有者共享，再用相同参数和返回的 `revision` 保存。空间可用 `inherit=true` 恢复继承。`role_ids` 为 `null` 表示允许所有符合条件的角色，为 `[]` 表示不允许任何角色。 |
| `lookup` | 查询当前组织有效成员在受管 DA 库的整库权限、来源路径及可建库空间。单篇文档还需按继承和例外单独判定。 |

写入成功返回 204。业务拒绝保留 HTTP 状态，`detail` 与 `error.message` 提供中文提示，`error.code` 由代理生成。只有已核对的固定业务文案会透传。保留旧版 `grant` 和 `document` 接口，兼容已有授权、文档直接授权及断开继承。新页面的整库操作统一使用 `assignment`。

非平台管理员每次请求均使用当前管理会话查询 Identity `GET /v1/auth/me/orgs`，管理范围取真实在组租户与 authz 返回范围的交集，排除无组织占位符 `__none__`。离组后下一次访问原组织即拒绝。无法核实操作者的组织归属时也拒绝撤销。明确配置的平台管理员可选择本人所属组织之外、authz 允许的租户。

仅在 authz 确认目标范围后核验已登记成员。配置 `AUTHZ_ADMIN_MEMBERSHIP_KEY` 时，以 `Authorization: Bearer <只读服务密钥>` 请求 `POST /v1/internal/knowledge/members`，请求包含 `group_id` 和最多 128 个 `user_ids`，响应只接收状态为 `active` 的返回对象。概览分批核验 authz 已登记成员，写入前单独复核目标成员。任一批失败即拒绝新增并清空整组候选，不使用管理员令牌重试。未配置密钥时沿用同一管理会话查询 `GET /v1/orgs/{group_id}/members`。查询 403、超时或响应异常时，保留范围内的查看和撤销，暂停新增。撤销始终跳过成员查询，并继续核对操作者、授权范围及资源归属。Identity 当前管理会话核验失败仍需重新登录。

## 个人版

`authz-admin` 是面向平台管理员的 Web 控制面，用来查看同步状态、管理平台用户、排查用户权限来源、管理 WeKnora 工作空间成员与知识库共享、维护平台与 WeKnora 的账号关联，以及查看访问记录和操作审计。

服务只允许 `auth-server` 中 `role=admin` 的平台管理员访问，支持两种接入方式：

- **同源网关挂载（`/admin/authz/`）**：由 edge 网关在验过 `kb-auth` 登录态后转发 `X-Identity-Assertion`，`authz-admin` 用 `AUTHZ_ADMIN_KB_AUTH_JWKS_URL` 验签，管理员免二次登录进入，普通用户返回 403。
- **独立端口直连（如 `5200`）**：使用自带登录页，每次登录向 `auth-server` 的 `GET /userinfo` 校验角色，写操作前会重新校验，读操作也会按周期复查，不信任 JWT 里的角色声明。

在「用户管理」页面增删改用户，或点击「账号关联」页的刷新按钮时，会立即调用权限服务的 `POST /admin/v1/sync/platform-users` 同步平台用户列表，不需要等待 30 秒定时同步。

### 个人版环境变量

所有变量均使用 `AUTHZ_ADMIN_` 前缀，通过服务端环境变量注入，不会暴露给浏览器。

| 变量名 | 必填 | 说明 |
| --- | --- | --- |
| `AUTHZ_ADMIN_AUTH_SERVER_URL` | 是 | 平台 `auth-server` 基地址，例如 `http://auth-server:5056`。 |
| `AUTHZ_ADMIN_AUTH_SERVER_ADMIN_TOKEN` | 否 | `auth-server` 管理令牌（`X-Admin-Token`），用于拉取全量平台用户；未配置时可手动输入用户名或从已有账号关联中选择。 |
| `AUTHZ_ADMIN_AUTHZ_URL` | 是 | 权限服务 `authz` 基地址，例如 `http://authz:8080`。 |
| `AUTHZ_ADMIN_AUTHZ_ADMIN_KEY` | 是 | 权限服务 admin 密钥，用于查询推导路径、访问者、账号关联、访问记录与审计日志，并写入操作审计。 |
| `AUTHZ_ADMIN_AUTHZ_ACCESS_KEY` | 否 | 权限服务 access 密钥，用于生成用户的知识库权限矩阵。 |
| `AUTHZ_ADMIN_WEKNORA_ADAPTER_URL` | 是 | `weknora-adapter` 基地址，例如 `http://weknora-adapter:8080`。 |
| `AUTHZ_ADMIN_WEKNORA_ADAPTER_ADMIN_KEY` | 是 | 与适配器的 `WEKNORA_AUTHZ_ADMIN_KEY` 一致，用于读写 WeKnora 权限状态和触发同步。 |
| `AUTHZ_ADMIN_ALLOWED_HOSTS` | 否 | 允许访问的 Host 列表，逗号分隔，默认 `localhost,127.0.0.1`。 |
| `AUTHZ_ADMIN_SESSION_TTL_SECONDS` | 否 | 服务端会话最长有效期（秒），默认 `1800`，同时受令牌自身过期时间限制。 |
| `AUTHZ_ADMIN_ADMIN_RECHECK_SECONDS` | 否 | 读接口复查管理员身份的间隔秒数，默认 `60`。 |
| `AUTHZ_ADMIN_KB_AUTH_JWKS_URL` | 否 | `kb-auth` 的 JWKS 地址（例如 `http://kb-auth:8080/.well-known/jwks.json`），配置后支持通过网关转发的 `X-Identity-Assertion` 实现同源免登录。 |
| `AUTHZ_ADMIN_KB_AUTH_ISSUER` | 否 | 身份断言的期望签发方（`iss`），默认 `kb-auth`。 |
| `AUTHZ_ADMIN_KB_AUTH_AUDIENCE` | 否 | 身份断言的期望受众（`aud`），默认 `swarm`。 |
| `AUTHZ_ADMIN_KB_AUTH_ADMIN_ROLES` | 否 | 允许免登录进入控制面的断言角色列表，逗号分隔，默认 `kb-admin,swarm-admin`。 |
| `AUTHZ_ADMIN_STATIC_DIR` | 否 | 前端静态文件目录，镜像内默认为 `/opt/authz-admin/static`。 |

## 本地开发与测试

```bash
# 后端测试
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q

# 前端测试与构建
cd frontend
npm install --registry=https://registry.npmmirror.com
npm test
npm run build
```

## 个人版审计说明

所有写操作（成员增改删、知识库共享增改删、账号关联增删、立即同步）只有在下游调用成功后，才会向权限服务的 `POST /admin/v1/audit-events` 写入一条审计记录，包含操作人、操作类型、对象、变更前后值与同步摘要。如果下游失败，不写成功审计；如果写审计失败，页面会给出警告提示，不回滚已生效的修改。
