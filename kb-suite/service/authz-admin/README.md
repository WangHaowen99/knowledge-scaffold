# 权限控制面（authz-admin）

`authz-admin` 是面向平台管理员的 Web 控制面，用来查看同步状态、管理平台用户、排查用户权限来源、管理 WeKnora 工作空间成员与知识库共享、维护平台与 WeKnora 的账号关联，以及查看访问记录和操作审计。

服务只允许 `auth-server` 中 `role=admin` 的平台管理员访问，支持两种接入方式：

- **同源网关挂载（`/admin/authz/`）**：由 edge 网关在验过 `kb-auth` 登录态后转发 `X-Identity-Assertion`，`authz-admin` 用 `AUTHZ_ADMIN_KB_AUTH_JWKS_URL` 验签，管理员免二次登录进入，普通用户返回 403。
- **独立端口直连（如 `5200`）**：使用自带登录页，每次登录向 `auth-server` 的 `GET /userinfo` 校验角色，写操作前会重新校验，读操作也会按周期复查，不信任 JWT 里的角色声明。

在「用户管理」页面增删改用户，或点击「账号关联」页的刷新按钮时，会立即调用权限服务的 `POST /admin/v1/sync/platform-users` 同步平台用户列表，不需要等待 30 秒定时同步。

## 环境变量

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

## 审计说明

所有写操作（成员增改删、知识库共享增改删、账号关联增删、立即同步）只有在下游调用成功后，才会向权限服务的 `POST /admin/v1/audit-events` 写入一条审计记录，包含操作人、操作类型、对象、变更前后值与同步摘要。如果下游失败，不写成功审计；如果写审计失败，页面会给出警告提示，不回滚已生效的修改。
