# 把已有 WeKnora 接入知识平台权限管理

这份文档面向已经部署了 `kb-suite`（见 `kb-suite/deploy/compose/README.md`）的运维人员，说明怎样把自己现有的 WeKnora（v0.9.x）接入 `kb-suite`，并启用按终端用户的权限判定。

---

## 一、接入后的结构

接入后有两条访问路径：

1. **WeKnora 原入口**：WeKnora 的 Web 界面、API 密钥、MCP 和 IM 照常使用，不经过知识平台。所有成员、角色、共享空间、库共享、智能体共享都在 WeKnora 里维护。
2. **经知识平台（`kb-suite`）的入口**：调用方带服务密钥和用户令牌 `X-End-User-Token` 请求 `kb-gateway`。`kb-gateway` 验签取出用户 ID，再向权限服务（`authz`）查询该用户对目标库的读写权限，并写访问记录。

权限数据只从 WeKnora 单向同步到权限服务，平台不能修改 WeKnora 的权限配置。

```mermaid
flowchart LR
  U["用户 / 调用方"] -->|原入口（界面 / API / MCP / IM）| WK["已有 WeKnora"]
  U -->|服务密钥 + X-End-User-Token| GW["kb-gateway"]
  GW -->|1. 验签 JWKS| AS["平台 auth-server"]
  GW -->|2. 权限判定 / 写访问记录| AZ["权限服务 authz"]
  GW -->|3. 转发知识库请求| AD["weknora-adapter"]
  AD -->|按工作空间通道密钥调用 API| WK
  AD -->|每 30 秒只读快照同步| WKDB[("WeKnora PostgreSQL")]
  AD -->|提交资源 / 身份 / 授权快照| AZ
  AZ -->|定期同步平台用户和邮箱| AS
```

---

## 二、前提条件

开始前先确认以下条件：

- **WeKnora 版本**：v0.9.x（已按 v0.9.0 验证表结构和角色）。
- **网络连通**：
  - `weknora-adapter` 能访问 WeKnora 的 HTTP API（例如 `https://weknora.example.com/api/v1`）和 WeKnora 的 PostgreSQL（默认端口 `5432`）。
  - `weknora-adapter` 和 `kb-gateway` 能访问权限服务 `authz` 的 HTTP 端口（默认 `8080`，宿主机映射默认 `18091`）。
  - `kb-gateway` 能访问平台 `auth-server` 的 JWKS 地址；`authz` 能访问 `auth-server` 的 `/admin/users` 接口。
- **操作权限**：
  - 能在 WeKnora 的 PostgreSQL 中创建只读角色并授予指定表列的 `SELECT` 权限。
  - 能在需要接入的每个 WeKnora 工作空间里创建一把 `full_access` 类型的 API 密钥。
- **平台用户邮箱**：平台 `auth-server` 中的用户需要维护邮箱字段，并与 WeKnora 用户邮箱一致。当平台侧和 WeKnora 侧各恰有一名用户使用同一邮箱（忽略首尾空白和大小写）时，权限服务会自动建立两者的关联。

> 注意：如果 WeKnora 开放自助注册且不验证邮箱，他人可以用同事的邮箱注册并取得权限。上线前请关闭 WeKnora 的开放注册，或确保两边邮箱都经过可信验证。

---

## 三、接入步骤

下面按顺序给出 7 个步骤。命令中的域名、地址、密钥和密码均使用占位符，实际操作时替换成自己环境的值。

### 步骤 1：部署权限服务（`authz`）

权限服务由 `authz/deploy/compose.yaml` 管理，包含 PostgreSQL、OpenFGA 和 `authz` 三个常驻服务，以及一次性的 OpenFGA 数据库迁移容器 `migrate`。

1. 复制环境模板，填入本次环境独立生成的密码和密钥（不要提交到仓库，文件权限设为 `600`）：

```sh
cd authz
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
```

`deploy/.env` 中的变量说明（对应 `authz/deploy/.env.example` 与 `authz/deploy/compose.yaml`）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTHZ_DB_PASSWORD` | 必填，无默认值 | 权限服务 PostgreSQL 密码（建议使用适用于 URI 的字符） |
| `AUTHZ_SOURCE_KEY` | 必填，无默认值 | 供 `weknora-adapter` 同步 `wk` 来源快照用的密钥（绑定来源 `wk`，能力为 `resources,identity,admin`） |
| `AUTHZ_ACCESS_KEY` | 必填，无默认值 | 供 `kb-gateway` 判定和 `weknora-adapter` 自检用的密钥（能力为 `access`） |
| `AUTHZ_PLATFORM_KEY` | 必填，无默认值 | 供平台身份同步接口使用的密钥（绑定 `platform`，能力为 `identity`） |
| `AUTHZ_ADMIN_KEY` | 必填，无默认值 | 管理员密钥，用来查访问记录、关联关系和模型信息（未绑定来源，能力为 `admin`） |
| `AUTHZ_HTTP_PORT` | `18091` | 权限服务映射到宿主机的回环端口 |
| `AUTHZ_OPENFGA_PORT` | `18092` | OpenFGA 映射到宿主机的回环端口 |
| `AUTHZ_POSTGRES_PORT` | `15434` | PostgreSQL 映射到宿主机的回环端口 |
| `AUTHZ_ACCESS_LOG_REQUIRED` | `true` | 访问记录写入失败时是否返回 `503`；设为 `false` 时只告警并继续返回判定结果 |
| `AUTHZ_ACCESS_LOG_DAYS` | `90` | 访问记录保留天数（范围 `1` 到 `36500`） |

`authz/deploy/compose.yaml` 还会自动设置以下变量：

- `AUTHZ_DATABASE_URL`：指向同 Compose 内的 PostgreSQL。
- `AUTHZ_OPENFGA_URL`：指向同 Compose 内的 `http://openfga:8080`。
- `AUTHZ_SOURCES_FILE`：默认读取 `authz/deploy/sources.yaml`，里面已经定义了 `wk` 来源（`principal_prefix: ext:wk/`、`resource_prefix: wk_`、`token_env: AUTHZ_SOURCE_KEY`）。
- `AUTHZ_KEYS`：按 `名字=环境变量名:能力` 映射上面四把密钥。

2. 启动服务。PostgreSQL 初始化脚本（`authz/deploy/init-openfga.sh`）、OpenFGA 建表（`migrate` 服务）以及 OpenFGA 权限模型上传都在首次启动时自动完成，不需要手工执行 `fga` 命令：

```sh
docker compose --env-file deploy/.env -f deploy/compose.yaml up --build -d --wait
```

3. **确认成功**：

```sh
curl --fail http://127.0.0.1:18091/healthz
```

返回 `{"status":"ok"}` 表示数据库和 OpenFGA 都已就绪。再查一次模型信息，确认 OpenFGA 模型已经初始化：

```sh
curl --fail -H "Authorization: Bearer <AUTHZ_ADMIN_KEY>" \
  http://127.0.0.1:18091/admin/v1/model
```

返回中包含非空的 `store_id`、`model_id` 和 `model_hash` 即表示模型已初始化完成。

---

### 步骤 2：在 WeKnora 的 PostgreSQL 里建只读账号

权限同步程序只读 WeKnora 的数据库，不写库，也不读 API 密钥表。仓库里提供了 `kb-suite/service/weknora-adapter/tools/authz_sync/create_reader.sh` 脚本，用来创建 `authz_reader` 只读账号并授予最小列权限。

1. 如果 WeKnora 的 PostgreSQL 跑在 Docker 容器里，设置容器名和适配器访问它时用的主机名后执行脚本：

```sh
WEKNORA_AUTHZ_POSTGRES_CONTAINER=<weknora-postgres容器名> \
WEKNORA_AUTHZ_DB_HOST=<适配器访问数据库用的主机名> \
WEKNORA_AUTHZ_DB_PORT=5432 \
bash kb-suite/service/weknora-adapter/tools/authz_sync/create_reader.sh
```

脚本会做三件事：

- 创建没有超级权限、没有建库权限、默认事务只读（`default_transaction_read_only = on`）的角色 `authz_reader`。
- 只授予以下 9 张表的指定列 `SELECT` 权限：
  - `public.tenants`（`id, name, deleted_at`）
  - `public.organizations`（`id, name, deleted_at`）
  - `public.users`（`id, is_active, email, username, deleted_at`）
  - `public.tenant_members`（`user_id, tenant_id, role, deleted_at, status`）
  - `public.knowledge_bases`（`id, name, tenant_id, creator_id, is_temporary, deleted_at`）
  - `public.organization_tenant_members`（`organization_id, tenant_id, role`）
  - `public.kb_shares`（`id, knowledge_base_id, organization_id, source_tenant_id, permission, deleted_at`）
  - `public.agent_shares`（`id, agent_id, organization_id, source_tenant_id, permission, deleted_at`）
  - `public.custom_agents`（`id, name, tenant_id, config, deleted_at, is_builtin`）
- 显式收回 `public.tenant_api_keys` 的 `SELECT` 权限，保证只读账号读不到任何 API 密钥。

脚本把生成的连接变量写入 `~/.config/ks-authz/weknora-reader.env`（权限 `600`），包括 `WEKNORA_AUTHZ_DB_HOST`、`WEKNORA_AUTHZ_DB_PORT`、`WEKNORA_AUTHZ_DB_NAME`、`WEKNORA_AUTHZ_DB_USER`、`WEKNORA_AUTHZ_DB_PASSWORD`。不要把这个文件提交到仓库或打进镜像。

如果 WeKnora 的 PostgreSQL 不在 Docker 容器里（例如托管云数据库），对照 `create_reader.sh` 里的 SQL 手工执行同样的建角色和列级 `GRANT SELECT` 语句即可。

如果是从旧版同步任务升级，可以重跑一次脚本补齐 `users.email`、`users.username`、`tenants.name`、`organizations.name`、`knowledge_bases.name` 和 `custom_agents.name` 列权限；也可以单独执行 `--revoke-api-keys-only` 收回旧的 `tenant_api_keys` 读权限：

```sh
WEKNORA_AUTHZ_POSTGRES_CONTAINER=<weknora-postgres容器名> \
bash kb-suite/service/weknora-adapter/tools/authz_sync/create_reader.sh --revoke-api-keys-only
```

2. **确认成功**：用刚建好的 `authz_reader` 连上 WeKnora 数据库，验证能读 `users`，且读 `tenant_api_keys` 会被拒绝：

```sh
psql "postgresql://authz_reader:<密码>@<数据库主机>:5432/<数据库名>" \
  -c "SELECT count(*) FROM public.users;" \
  -c "SELECT count(*) FROM public.tenant_api_keys;"
```

第一条返回用户数，第二条返回 `permission denied for table tenant_api_keys` 即符合要求。

---

### 步骤 3：为每个 WeKnora 工作空间建一把通道密钥

`weknora-adapter` 在多通道模式下，按知识库所属工作空间选用对应的 API 密钥转发请求。每个需要接入的工作空间都需要一把自己的 `full_access` API 密钥（不同工作空间不能共用同一把密钥）。

1. 用各工作空间的管理员或所有者账号登录 WeKnora，在工作空间设置里为每个工作空间创建一把 `full_access` API 密钥，并记下对应的工作空间 ID（可在 `public.tenants` 表的 `id` 列或 WeKnora 界面查到）。
2. 在多通道环境变量中按 `工作空间ID=环境变量名` 的格式配置（右侧写环境变量名，不写密钥明文）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `WEKNORA_TENANT_KEYS` | 未设置 | 逗号分隔的 `工作空间ID=环境变量名`，例如 `1001=WEKNORA_CHANNEL_A,1002=WEKNORA_CHANNEL_B` |
| `WEKNORA_API_KEY` | 未设置 | 单通道密钥；多通道模式下仍是默认通道。建议把它的环境变量名也写进 `WEKNORA_TENANT_KEYS`，健康检查就能显示对应的工作空间 ID |
| `WEKNORA_DEFAULT_TENANT` | 未设置 | 未启用 `enforce` 时建库的默认工作空间，必须在 `WEKNORA_TENANT_KEYS` 中；不设时沿用 `WEKNORA_API_KEY` 所属空间 |
| `WEKNORA_CATALOG_TTL_S` | `30` | 库归属目录的缓存秒数，设为 `0` 关闭缓存 |

> 说明：共享库始终使用其所有者工作空间的通道访问。如果某个共享库的所有者工作空间没有配进 `WEKNORA_TENANT_KEYS`，适配器不会用接收方空间的通道替代访问。

3. **确认成功**：用每把密钥各调一次 WeKnora 的知识库列表接口，确认返回 `200`：

```sh
curl --fail -H "X-API-Key: <某工作空间的通道密钥>" \
  https://weknora.example.com/api/v1/knowledge-bases
```

---

### 步骤 4：配置 `weknora-adapter` 并启用权限同步

`kb-suite/deploy/compose/compose.yaml` 默认把 `weknora-adapter` 连到内置的 `weknora-app`，并且写了 `depends_on: weknora-app`。接入客户自己的 WeKnora 时，不要改掉默认行为，建议准备一个独立的 Compose override 文件，再把密钥和同步配置放进 `$KBS_SECRETS_DIR/weknora-authz.env`（默认 `~/.config/kb-suite/weknora-authz.env`，权限 `600`）。

1. 创建 `$KBS_SECRETS_DIR/weknora-authz.env`，写入多通道密钥和权限同步配置：

```dotenv
# 多通道配置
WEKNORA_TENANT_KEYS=1001=WEKNORA_CHANNEL_A,1002=WEKNORA_CHANNEL_B
WEKNORA_CHANNEL_A=your-workspace-a-full-access-key
WEKNORA_CHANNEL_B=your-workspace-b-full-access-key
WEKNORA_DEFAULT_TENANT=1001
WEKNORA_CATALOG_TTL_S=30

# 权限同步配置
WEKNORA_AUTHZ_SYNC_ENABLED=true
WEKNORA_AUTHZ_SYNC_SECONDS=30
WEKNORA_AUTHZ_COMPARE_SECONDS=600
WEKNORA_AUTHZ_URL=http://authz:8080
WEKNORA_AUTHZ_SOURCE_KEY=your-authz-source-key
WEKNORA_AUTHZ_ACCESS_KEY=your-authz-access-key

# WeKnora 只读数据库连接（来自步骤 2 的 ~/.config/ks-authz/weknora-reader.env）
WEKNORA_AUTHZ_DB_HOST=weknora-db.example.com
WEKNORA_AUTHZ_DB_PORT=5432
WEKNORA_AUTHZ_DB_NAME=weknora
WEKNORA_AUTHZ_DB_USER=authz_reader
WEKNORA_AUTHZ_DB_PASSWORD=your-reader-password
```

变量核对表（出处见 `weknora_adapter/client.py` 和 `weknora_adapter/authz_sync/config.py`）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `WEKNORA_API_BASE` | `http://weknora-app:8080/api/v1` | WeKnora API 基地址，接入外部实例时设为 `https://weknora.example.com/api/v1`（在 `weknora.env` 或 override 文件中设置） |
| `WEKNORA_ADAPTER_KEY` | 取自 `gateway.env` 的 `KBGW_WEKNORA_ADAPTER_KEY` | `kb-gateway` 访问适配器的 Bearer 密钥 |
| `WEKNORA_AUTHZ_SYNC_ENABLED` | `false` | 设为 `true` 开启适配器后台同步任务；只运行一个同步实例 |
| `WEKNORA_AUTHZ_SYNC_SECONDS` | `30` | 每轮同步结束后等待的秒数 |
| `WEKNORA_AUTHZ_COMPARE_SECONDS` | `600` | 无数据变化时，两次自检之间的最小间隔秒数 |
| `WEKNORA_AUTHZ_URL` | 未设置 | 权限服务根地址，例如 `http://authz:8080` 或 `https://authz.example.com` |
| `WEKNORA_AUTHZ_SOURCE_KEY` | 未设置 | 权限服务的 `wk` 来源写入密钥（同步骤 1 的 `AUTHZ_SOURCE_KEY`） |
| `WEKNORA_AUTHZ_ACCESS_KEY` | 未设置（回退读 `AUTHZ_ACCESS_KEY`） | 自检所用的判定密钥（同步骤 1 的 `AUTHZ_ACCESS_KEY`，不能用写入密钥代替） |
| `WEKNORA_AUTHZ_DB_DSN` | 未设置 | 只读 PostgreSQL 连接串；设置后优先于下面 5 个独立参数 |
| `WEKNORA_AUTHZ_DB_HOST` | 未设置 | WeKnora 数据库主机名（跨多网络时使用唯一主机名） |
| `WEKNORA_AUTHZ_DB_PORT` | `5432` | WeKnora 数据库端口 |
| `WEKNORA_AUTHZ_DB_NAME` | 未设置 | WeKnora 数据库名 |
| `WEKNORA_AUTHZ_DB_USER` | 未设置 | 只读账号，步骤 2 创建的是 `authz_reader` |
| `WEKNORA_AUTHZ_DB_PASSWORD` | 未设置 | 只读账号密码 |
| `WEKNORA_AUTHZ_ADMIN_KEY` | 未设置 | 可选，权限控制面接口 `/v1/authz-admin/*` 的独立 Bearer 密钥；未设置时这些接口返回 `404` |
| `WEKNORA_ADMIN_TENANT_KEYS` | 未设置 | 可选，逗号分隔的 `工作空间ID=环境变量名`；用于从平台管理端向 WeKnora 增改删成员和库共享，每个工作空间对应一把 `full_access` 密钥 |

> 如果需要在平台管理端直接查看 WeKnora 权限状态、修改工作空间成员或知识库共享并触发立即同步，再配置 `WEKNORA_AUTHZ_ADMIN_KEY` 和 `WEKNORA_ADMIN_TENANT_KEYS`。未配置 `WEKNORA_AUTHZ_ADMIN_KEY` 时，适配器不暴露控制面接口；未配置某个工作空间的管理密钥时，针对该工作空间的写操作返回 `501`。控制面接口每次调用都必须带 `X-Operator` 请求头记录操作人，且不允许通过接口授予 `owner` 角色。

2. 准备 Compose override 文件（例如 `$KBS_SECRETS_DIR/compose.external-weknora.yaml`），把 `WEKNORA_API_BASE` 指向外部 WeKnora，把 `weknora-adapter` 和 `kb-gateway` 加入权限服务所在的 Docker 网络，并用 `depends_on: !reset []` 解除对内置 `weknora-app` 的启动依赖（这样不需要启动内置的 `weknora-app`、`weknora-postgres`、`weknora-redis`、`weknora-docreader`）：

```yaml
services:
  weknora-adapter:
    depends_on: !reset []
    environment:
      WEKNORA_API_BASE: https://weknora.example.com/api/v1
      WEKNORA_API_KEY: ""
    networks:
      - default
      - authz-net

  kb-gateway:
    networks:
      - default
      - authz-net

networks:
  authz-net:
    external: true
    name: authz_default
```

> 说明：如果权限服务部署在另一台主机并通过 HTTPS 访问，不需要额外连接 `authz-net` 网络。如果 WeKnora 也在同一宿主机但位于另一 Docker 网络，按同样方式把那个外部网络加到 `weknora-adapter.networks` 中即可。

3. 启动或重建 `weknora-adapter`（不要用 `./kbsuite.sh up-weknora`，那个命令会启动并初始化内置 WeKnora）：

```sh
cd kb-suite/deploy/compose
docker compose -p kb-suite \
  --env-file "$HOME/.config/kb-suite/secrets.env" \
  --env-file "$HOME/.config/kb-suite/gateway.env" \
  --env-file "$HOME/.config/kb-suite/weknora.env" \
  -f compose.yaml \
  -f "$HOME/.config/kb-suite/compose.external-weknora.yaml" \
  --profile weknora up -d --no-deps weknora-adapter
```

4. **确认成功**：

先查适配器健康状态（多通道全部正常时返回 HTTP 200 且 `status` 为 `ok`；部分通道异常返回 HTTP 200 且 `status` 为 `degraded`，列出 `unavailable_tenants`）：

```sh
docker compose -p kb-suite exec weknora-adapter \
  python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/healthz').read().decode())"
```

再查权限同步状态接口 `GET /v1/authz-sync/status`（需要带 `WEKNORA_ADAPTER_KEY`，即 `gateway.env` 中的 `KBGW_WEKNORA_ADAPTER_KEY`）：

```sh
docker compose -p kb-suite exec weknora-adapter \
  python -c "import os, urllib.request; req = urllib.request.Request('http://127.0.0.1:8080/v1/authz-sync/status', headers={'Authorization': 'Bearer ' + os.environ['WEKNORA_ADAPTER_KEY']}); print(urllib.request.urlopen(req).read().decode())"
```

确认返回 JSON 满足以下四条：

- `"enabled": true`
- `"latest.error": null`
- `"latest.comparison.total"` 大于 `0`
- `"latest.comparison.differences"` 等于 `0`

如果 `latest` 为 `null`，说明首轮同步还没结束，等几秒后再查。

---

### 步骤 5：配置权限服务同步平台用户（`auth-server` 连接器）

`weknora-adapter` 同步的是 WeKnora 侧的外部用户（`ext:wk/<id>`）及其邮箱。权限服务还需要从平台 `auth-server` 拉取平台用户和邮箱，才能按邮箱建立自动关联。

1. 在 `authz/deploy/.env` 中增加连接器变量（对应 `authz/authz_service/config.py` 和 `authz/deploy/compose.yaml`）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTHZ_AUTHSERVER_URL` | 未设置 | 平台 `auth-server` 根地址，例如 `https://auth.example.com` |
| `AUTHZ_CONNECTOR_TOKEN` | 未设置 | 调用 `auth-server` 的 `GET /admin/users` 接口用的管理令牌（放在 `X-Admin-Token` 请求头里）；Compose 在它非空时自动把 `AUTHZ_AUTHSERVER_TOKEN_ENV` 设为 `AUTHZ_CONNECTOR_TOKEN` |
| `AUTHZ_AUTHSERVER_TOKEN_ENV` | 自动推断 | 存放连接器令牌的环境变量名；使用 `AUTHZ_CONNECTOR_TOKEN` 时可以不单独填 |
| `AUTHZ_AUTHSERVER_SYNC_SECONDS` | `60` | 轮询 `auth-server` 的间隔秒数 |

> 约束：`AUTHZ_AUTHSERVER_URL` 和 `AUTHZ_AUTHSERVER_TOKEN_ENV`（或 `AUTHZ_CONNECTOR_TOKEN`）必须成对配置，只配一个会导致服务启动报错。连接器按 `username` 写入平台用户；平台删除账号后，需要上游返回停用状态或调用 `PUT /identity/v1/platform-users/{id}` 显式停用。

2. 只重建 `authz` 容器，不动 PostgreSQL 和 OpenFGA：

```sh
cd authz
docker compose --env-file deploy/.env -f deploy/compose.yaml up -d --no-deps --no-build authz
```

3. **确认成功**：查询权限服务的身份关联列表，确认已经生成 `email_auto` 记录：

```sh
curl --fail -H "Authorization: Bearer <AUTHZ_ADMIN_KEY>" \
  http://127.0.0.1:18091/admin/v1/links
```

再挑一名已关联的平台用户，验证权限服务能查出他有权限访问的 WeKnora 库（同步自检只覆盖 WeKnora 外部主体，这一步必须单独确认）：

```sh
curl --fail -X POST \
  -H "Authorization: Bearer <AUTHZ_ACCESS_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"subject":{"type":"user","id":"<平台用户名>"},"action":{"name":"kb.meta"},"resource":{"type":"kb"}}' \
  http://127.0.0.1:18091/access/v1/search/resource
```

返回的 `results` 里包含该用户在 WeKnora 中可见的 `wk_` 知识库 ID，即说明邮箱关联和授权路径都已生效。

---

### 步骤 6：配置 `kb-gateway`

1. 准备一份独立的后端清单文件（例如 `$KBS_SECRETS_DIR/backends.yaml`），从 `kb-suite/deploy/compose/gateway/backends.yaml` 复制出来，并在 `weknora` 那一项加上 `authz: true`：

```yaml
backends:
  - id: kbs
    label: kb-service
    base_url: http://kbs-api:8080
    credential_env: KBS_PLUGIN_KEY
    tools_credential_env: KBS_DA_KEY
  - id: weknora
    label: WeKnora
    base_url: http://weknora-adapter:8080
    credential_env: KBGW_WEKNORA_ADAPTER_KEY
    id_prefix: wk_
    default: true
    authz: true
  - id: dap
    label: DA 知识管线（平台）
    base_url: http://dap-adapter:8080
    credential_env: KBGW_DAP_ADAPTER_KEY
    id_prefix: dap_
    optional: true
```

只有标了 `authz: true` 的后端才会按终端用户判定权限；其余后端（如 `kbs`、`dap`）保持原行为。

2. 在 `$KBS_SECRETS_DIR/gateway.env` 中配置后端清单路径、JWT 验签参数和权限服务地址（`kb-gateway` 容器直接通过 `env_file` 加载 `gateway.env`）：

```dotenv
KBS_GATEWAY_BACKENDS=/path/to/your/kb-suite/backends.yaml
KBGW_USER_TOKEN_HEADER=X-End-User-Token
KBGW_USER_JWKS_URL=https://auth.example.com/jwks.json
KBGW_USER_ISSUER=https://auth.example.com
KBGW_USER_AUDIENCE=knowledge-scaffold
KBGW_AUTHZ_URL=http://authz:8080
KBGW_AUTHZ_KEY=your-authz-access-key
KBGW_AUTHZ_MODE=shadow
KBGW_AUTHZ_TIMEOUT=3
KBGW_AUTHZ_LIST_CACHE_SECONDS=5
```

变量核对表（出处见 `kb-suite/service/kb-gateway/kb_gateway/config.py`）：

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `KBS_GATEWAY_BACKENDS` | `./gateway/backends.yaml` | 宿主机上挂载到容器 `/etc/kb-gateway/backends.yaml` 的文件路径 |
| `KBGW_USER_TOKEN_HEADER` | `X-End-User-Token` | 携带平台用户 JWT 的请求头名称 |
| `KBGW_USER_JWKS_URL` | 未设置 | `auth-server` 的 JWKS 地址（仅接受 RS256 签名公钥） |
| `KBGW_USER_ISSUER` | 未设置 | JWT 预期签发方（`iss`） |
| `KBGW_USER_AUDIENCE` | `knowledge-scaffold` | JWT 预期受众（`aud`） |
| `KBGW_AUTHZ_URL` | 未设置 | 权限服务根地址 |
| `KBGW_AUTHZ_KEY` | 未设置 | 权限服务判定密钥（同步骤 1 的 `AUTHZ_ACCESS_KEY`） |
| `KBGW_AUTHZ_MODE` | `off` | `off`（关闭）、`shadow`（观察记录但不拦截）、`enforce`（强制拦截） |
| `KBGW_AUTHZ_TIMEOUT` | `3` | 调用权限服务和拉取 JWKS 的超时秒数 |
| `KBGW_AUTHZ_LIST_CACHE_SECONDS` | `5` | `search/resource` 预检结果的缓存秒数；`0` 表示禁用缓存。单项判定和命中二次检查不缓存 |

3. 重建 `kb-gateway`（加上步骤 4 的 override 文件，以便加入权限服务网络）：

```sh
cd kb-suite/deploy/compose
docker compose -p kb-suite \
  --env-file "$HOME/.config/kb-suite/secrets.env" \
  --env-file "$HOME/.config/kb-suite/gateway.env" \
  --env-file "$HOME/.config/kb-suite/weknora.env" \
  -f compose.yaml \
  -f "$HOME/.config/kb-suite/compose.external-weknora.yaml" \
  up -d --no-deps --force-recreate kb-gateway
```

> 提示：如果使用 Swarm 0.2.7，`kb-gateway` 重启后需要同时重启 `swarm` 容器，避免 MCP 会话断开后不自动重连。

4. **确认成功**：

```sh
curl --fail http://127.0.0.1:5195/healthz
```

确认返回的 `backends.weknora` 为 `"ok"`。

---

### 步骤 7：按 `off` 到 `shadow` 到 `enforce` 的顺序切换，以及回退方式

不要直接切到 `enforce`。按下面三步逐步切换：

1. **`off` 阶段**：保持 `KBGW_AUTHZ_MODE=off`，完成步骤 1 到步骤 5，确认同步状态正常、邮箱关联已建立。
2. **`shadow` 阶段**：按步骤 6 把 `KBGW_AUTHZ_MODE` 设为 `shadow` 并重启 `kb-gateway`。网关会正常返回所有结果，但会在后台执行权限判定、把差异记进网关日志（`authz_shadow_filtered`、`authz_shadow_unavailable`），并在权限服务里写访问记录。
   - 查还没带用户令牌的调用方：

     ```sh
     curl --fail -H "Authorization: Bearer <AUTHZ_ADMIN_KEY>" \
       "http://127.0.0.1:18091/admin/v1/access-log?endpoint=unauthenticated&limit=50"
     ```

   - 查会被拒绝的请求（排除同步自检记录）：

     ```sh
     curl --fail -H "Authorization: Bearer <AUTHZ_ADMIN_KEY>" \
       "http://127.0.0.1:18091/admin/v1/access-log?decision=false&exclude_operation=sync:compare&limit=50"
     ```

   - 核对要点：
     - 确认所有访问 WeKnora 的调用方都已经开始传 `X-End-User-Token`（不再产生新的 `unauthenticated` 记录）。
     - 确认被拒绝的记录符合预期，没有因为邮箱不一致或同步异常造成的误拒。
     - 确认网关日志里没有持续出现的 `authz_shadow_unavailable`。
     - 再次确认 `GET /v1/authz-sync/status` 最近一轮无错误、有效比对数大于 `0`、差异为 `0`。
3. **`enforce` 阶段**：把 `gateway.env` 中的 `KBGW_AUTHZ_MODE` 改为 `enforce`，重建 `kb-gateway`（同步骤 6 的命令）。
   - **确认成功**：用两个不同权限的平台用户令牌分别调用 `GET http://127.0.0.1:5195/v1/kbs`，确认各自只看到有权限的 WeKnora 知识库；再用无权用户的令牌访问受限库详情，确认返回 `404`；不带用户令牌访问单个 WeKnora 库，确认返回 `401`（错误码 `end_user_token_required`）。
4. **回退方式**：
   - 想保留观测日志但立刻停止拦截：把 `KBGW_AUTHZ_MODE` 改回 `shadow`，重建 `kb-gateway`。
   - 想完全停用权限判定：把 `KBGW_AUTHZ_MODE` 改回 `off`，重建 `kb-gateway`。
   - 说明：`off` 模式下网关会忽略 `X-End-User-Token`（不验签、不访问 JWKS、不调用权限服务，带无效令牌也不返回 `401`）。调用方可以在 `off` 阶段先完成改造并上线，再按 `shadow` 到 `enforce` 的顺序打开开关。

### 用验收页验收

在调用方尚未全部改造前，可以按需启动通用权限验收页 `authz-console`，在本机浏览器里模拟调用方带着不同用户的令牌访问 `kb-gateway`，对照 WeKnora 原界面逐项核对结果。

1. 准备环境文件 `$KBS_SECRETS_DIR/authz-console.env`（默认 `~/.config/kb-suite/authz-console.env`，权限 `600`），按需填入以下变量：

| 变量名 | 是否必填 | 说明 |
| --- | --- | --- |
| `CONSOLE_GATEWAY_URL` | 必填 | `kb-gateway` 地址，Compose 内默认为 `http://kb-gateway:8080` |
| `CONSOLE_GATEWAY_KEY` | 必填 | 具备 `manage`、`ingest`、`retrieve` 能力的网关服务密钥（Compose 默认复用 `KBS_PLUGIN_KEY`） |
| `CONSOLE_AUTH_SERVER_URL` | 建议填写 | 平台 `auth-server` 根地址，用于切换用户身份换取 `access` JWT |
| `CONSOLE_AUTHZ_URL` | 建议填写 | 权限服务 `authz` 根地址，例如 `http://authz:8080` |
| `CONSOLE_AUTHZ_ACCESS_KEY` | 建议填写 | 权限服务 `access` 密钥，用于展示 6 项权限判定矩阵 |
| `CONSOLE_AUTHZ_ADMIN_KEY` | 可选 | 未绑定来源的权限服务 `admin` 密钥，用于查看最近 20 条访问记录 |
| `CONSOLE_WEKNORA_ADAPTER_URL` | 可选 | `weknora-adapter` 地址（Compose 内默认为 `http://weknora-adapter:8080`），用于显示同步状态 |
| `CONSOLE_WEKNORA_ADAPTER_KEY` | 可选 | `weknora-adapter` 密钥（Compose 默认复用 `KBGW_WEKNORA_ADAPTER_KEY`） |
| `CONSOLE_PRESET_ACCOUNTS_FILE` | 可选 | 仅限测试环境的预设账号 JSON 文件（权限 `600`），生产验收直接手工输入账号密码 |

2. 先构建镜像，再通过 `authz-console` profile 按需启动（默认只监听 `127.0.0.1:5199`，不会随常规部署自动启动；如权限服务在外部网络，复用步骤 4 的 override 文件加入同一网络）：

```sh
docker build -t kb-suite/authz-console:dev kb-suite/service/authz-console
cd kb-suite/deploy/compose
docker compose -p kb-suite \
  --env-file "$HOME/.config/kb-suite/secrets.env" \
  --env-file "$HOME/.config/kb-suite/keys.env" \
  --env-file "$HOME/.config/kb-suite/gateway.env" \
  -f compose.yaml \
  --profile authz-console up -d authz-console
```

3. 远程运维请通过 SSH 转发后在本机浏览器打开 `http://127.0.0.1:5199/`：

```sh
ssh -L 5199:127.0.0.1:5199 <用户>@<服务器>
```

4. 在页面上按顺序检查：
   - **运行状态**：确认 `kb-gateway` 健康、`authz_mode` 与预期一致、权限服务正常、WeKnora 同步最近一轮无错误且自检差异为 `0`。
   - **切换身份**：分别登录不同权限的平台用户，再切一次“不带用户令牌”，观察网关返回的差异。
   - **知识后端与判定矩阵**：点选 `weknora` 后端，对照 WeKnora 原界面核对“经 kb-gateway 看到的库”和权限服务的 6 项判定矩阵（`shadow` 模式下网关不按用户过滤，看权限差异应以判定矩阵为准）。
   - **按库测试**：选中目标库，测试读详情、列文档、单库或全部库检索，以及带二次确认的“上传测试文档再删除”，核对 HTTP 状态和错误码。
   - **请求示例与访问记录**：参考页面生成的脱敏 `curl` 命令指导调用方改造；配置了 `CONSOLE_AUTHZ_ADMIN_KEY` 时，在页面底部筛选当前用户或 `endpoint=unauthenticated` 的最近 20 条访问记录。

### 权限控制面

验收页 `authz-console` 只用来模拟调用方验证效果；需要在浏览器里统一查看同步状态、排查某用户为何有权或无权、管理 WeKnora 工作空间成员与知识库共享、维护邮箱关联和查审计记录时，按需启动权限控制面 `authz-admin`。

1. 在 `weknora-adapter` 的环境文件（`$KBS_SECRETS_DIR/weknora-authz.env`）中开启控制面接口：
   - 设置 `WEKNORA_AUTHZ_ADMIN_KEY`（独立密钥，不能与 `WEKNORA_ADAPTER_KEY` 共用）。
   - 如需在控制面修改工作空间成员或知识库共享，配置 `WEKNORA_ADMIN_TENANT_KEYS` 和各空间的 `full_access` 密钥环境变量；未配置某空间密钥时，只读页面正常使用，写该空间会提示缺少管理密钥。
2. 准备 `$KBS_SECRETS_DIR/authz-admin.env`（权限 `600`），填入以下变量：

| 变量名 | 是否必填 | 说明 |
| --- | --- | --- |
| `AUTHZ_ADMIN_AUTH_SERVER_URL` | 必填 | 平台 `auth-server` 根地址，登录与校验管理员身份使用 |
| `AUTHZ_ADMIN_AUTH_SERVER_ADMIN_TOKEN` | 可选 | `auth-server` 管理令牌（`X-Admin-Token`），用于拉取平台用户列表 |
| `AUTHZ_ADMIN_AUTHZ_URL` | 必填 | 权限服务 `authz` 根地址 |
| `AUTHZ_ADMIN_AUTHZ_ADMIN_KEY` | 必填 | 未绑定来源的权限服务 `admin` 密钥，用于查询和写操作审计 |
| `AUTHZ_ADMIN_AUTHZ_ACCESS_KEY` | 建议填写 | 权限服务 `access` 密钥，用于展示用户的 6 项知识库权限矩阵 |
| `AUTHZ_ADMIN_WEKNORA_ADAPTER_URL` | 必填 | `weknora-adapter` 地址（Compose 内默认为 `http://weknora-adapter:8080`） |
| `AUTHZ_ADMIN_WEKNORA_ADAPTER_ADMIN_KEY` | 必填 | 与 `weknora-adapter` 的 `WEKNORA_AUTHZ_ADMIN_KEY` 保持一致 |

3. 构建镜像并按需通过 `authz-admin` profile 启动（默认只监听 `127.0.0.1:5200`，不会随常规部署启动；如权限服务或 `auth-server` 在外部网络，复用步骤 4 的 override 文件加入同一网络）：

```sh
docker build -t kb-suite/authz-admin:dev kb-suite/service/authz-admin
cd kb-suite/deploy/compose
docker compose -p kb-suite \
  --env-file "$HOME/.config/kb-suite/secrets.env" \
  --env-file "$HOME/.config/kb-suite/keys.env" \
  --env-file "$HOME/.config/kb-suite/gateway.env" \
  -f compose.yaml \
  --profile authz-admin up -d authz-admin
```

4. 远程运维通过 SSH 转发后在本机浏览器打开 `http://127.0.0.1:5200/`，使用 `auth-server` 中 `role=admin` 的平台管理员账号登录：

```sh
ssh -L 5200:127.0.0.1:5200 <用户>@<服务器>
```

5. 每次写操作都会弹窗确认变更前后内容，先改 WeKnora 再立刻同步到权限服务，成功后写入操作审计，可在“操作审计”页按操作人、操作类型和时间筛选追踪。

---

## 四、调用方需要做的改动

调用 `kb-gateway`（REST、MCP、DA 工具接口）时，除了原有的服务密钥 `Authorization: Bearer <SERVICE_KEY>`，代表终端用户发起的请求必须额外携带请求头：

```http
X-End-User-Token: Bearer <平台用户 access JWT>
```

令牌必须由配置好的 `auth-server` 用 `RS256` 签发，且满足：包含有效 `kid`、`iss` 匹配 `KBGW_USER_ISSUER`、`aud` 匹配 `KBGW_USER_AUDIENCE`、未过期、`typ` 为 `access`、`sub` 非空（网关把 `sub` 当作权限服务中的平台用户 ID）。服务密钥只能留在服务端，不要暴露给终端用户。

`KBGW_AUTHZ_MODE=off` 时，网关会忽略 `X-End-User-Token`（不验签、不访问 JWKS、不调用权限服务）。因此调用方可以在 `off` 阶段先完成改造并发布，待所有调用方就绪后再依次切到 `shadow` 和 `enforce`。

**经 Swarm 工作台调用时调用方不用改**：kb-suite 打开登录与可信层（`KBS_TRUST_MODE=on`）后，Swarm 的知识库插件、MCP 连接器和 DA 调 `kb-gateway` 时带的是 Swarm 签发的委托令牌 `X-Delegation-Token`（DA 靠会话绑定）。网关验完令牌，把其中的用户名交给权限服务判定，效果和带 `X-End-User-Token` 相同。Swarm 的登录页（kb-auth）用 `auth-server` 的账号密码登录，所以委托令牌里的用户名就是权限服务里的平台用户。配置见 `kb-suite/deploy/compose/README.md`「登录与可信层」，网关行为见 `kb-gateway/README.md`「经 Swarm 调用：委托令牌」。在权限控制面的访问记录里，这类请求多两个字段：`trace`（同一次提问的追踪编号）和 `participant`（替用户办事的插件或智能体）。

调用方如果**没有带 `X-End-User-Token`**，访问标了 `authz: true` 的 WeKnora 后端时，三种模式的行为如下：

| 模式 | 访问单个 WeKnora 库或文档 | 列库（`GET /v1/kbs`）或全范围检索 | 权限服务访问记录 |
| --- | --- | --- | --- |
| `off` | 仅按服务密钥正常处理 | 正常包含 WeKnora | 不记录 |
| `shadow` | 仅按服务密钥正常处理 | 正常包含 WeKnora | 记一条 `endpoint=unauthenticated` 记录，可用 `GET /admin/v1/access-log?endpoint=unauthenticated` 查询 |
| `enforce` | 返回 `401`，错误码 `end_user_token_required` | 去掉 WeKnora 的结果，并在不可用后端列表中注明原因（`end_user_token_required`） | 记一条 `endpoint=unauthenticated` 记录 |

在 `shadow` 和 `enforce` 模式下，只要请求带了 `X-End-User-Token` 但令牌格式不对、签名无效或已过期，都会直接返回 `401`；`off` 模式下则忽略该请求头。

此外，在 `enforce` 模式下，经 `kb-gateway` 调用 `POST /v1/kbs` 在 WeKnora 后端建库会被拒绝，返回 `403`（错误码 `create_in_backend_ui`），因为适配器用的是工作空间通道密钥，无法把请求用户记为 WeKnora 的创建者。新建 WeKnora 知识库请在 WeKnora 界面操作。

---

## 五、WeKnora 权限与平台权限的对应关系

权限配置以 WeKnora 为准，平台侧只能读取同步结果，不能通过平台接口修改 WeKnora 的角色或共享关系。对应关系如下（出处见 `authz/model/roles.yaml` 和 `authz/model/tests/weknora-roles.md`）：

| WeKnora 中的角色或共享 | 平台角色 ID（显示名） | 作用范围 | 平台授予的库权限 |
| --- | --- | --- | --- |
| 工作空间 `owner` | `owner`（所有者） | 整个工作空间 | 全部 `kb.*`（查看元信息、检索、查看正文、导出、写入、修改配置、删除、授权）及全部 `space.*` |
| 工作空间 `admin` | `wk_admin`（管理员） | 整个工作空间 | 全部 `kb.*`，加 `space.meta`、`space.asset.create` |
| 工作空间 `contributor` | `wk_editor`（编辑） | 整个工作空间 | `kb.meta`、`kb.retrieve`、`kb.view`、`kb.export`（只读和导出；对自己创建的库叠加下面的 `wk_creator`） |
| 工作空间 `viewer` | `wk_visitor`（访客） | 整个工作空间 | `kb.meta`、`kb.retrieve`、`kb.view`（只读，不可导出） |
| 编辑及以上自己创建的库 | `wk_creator`（创建者） | 单个库 | `kb.meta`、`kb.write`、`kb.configure`、`kb.delete`、`kb.grant`（读权限来自空间角色） |
| 共享空间里的库共享：`viewer` | `wk_share_viewer`（只读） | 单个库 | `kb.meta`、`kb.retrieve`、`kb.view` |
| 共享空间里的库共享：`editor` | `wk_share_editor`（编辑） | 单个库 | `kb.meta`、`kb.retrieve`、`kb.view`、`kb.export`、`kb.write` |
| 共享空间里的库共享：`admin` | `wk_share_admin`（管理员） | 单个库 | `wk_share_editor` 全部权限，加 `kb.configure` |
| 共享空间里的共享智能体可见库 | `wk_share_viewer`（只读） | `selected` 授在选中的单个库上；`all` 授在来源工作空间上 | `kb.meta`、`kb.retrieve`、`kb.view`（授在空间时含 `space.meta`），授给共享空间的全部成员组 |

网关具体操作与权限点的对应（完整清单见 `kb-suite/service/kb-gateway/README.md`）：

- 列库、查库元信息：`kb.meta`
- 检索、逐行查找、取证据：`kb.retrieve`
- 查文档列表、正文、分块、结构、Wiki、任务与报告：`kb.view`
- 下载原文件、格式导出：`kb.export`
- 上传、删除、重处理文档、分片上传、Wiki 写入：`kb.write`
- 修改库配置：`kb.configure`
- 删除库：`kb.delete`
- 建库（`POST /v1/kbs`）：`enforce` 下直接返回 `403 create_in_backend_ui`，需在 WeKnora 界面创建

---

## 六、日常运维

### 1. 查看同步状态和自检结果

调用 `weknora-adapter` 的 `GET /v1/authz-sync/status`（需要 `Authorization: Bearer <WEKNORA_ADAPTER_KEY>`）。返回字段含义：

- `enabled`：后台同步任务是否开启。
- `latest.started_at` / `finished_at` / `duration_ms`：最近一轮同步的 UTC 起止时间和耗时。
- `latest.deltas`：`resources`、`identity`、`grants` 三个阶段的 `added`、`updated`、`deleted` 计数。
- `latest.comparison`：自检摘要，含 `total`、`matched`、`differences` 和前 20 条脱敏差异 `examples`。
- `latest.last_comparison_at`：最近一次成功自检的 UTC 时间。
- `latest.error`：失败时包含 `stage`（出错阶段：`read`、`map`、`resources`、`identity`、`grants`、`compare`）和 `reason`；成功时为 `null`。

自检在三种情况下会跑：服务启动后的首轮、本轮写入有实际增删改、或者距上次成功自检已超过 `WEKNORA_AUTHZ_COMPARE_SECONDS`（默认 600 秒）。数据没变化且没到间隔时，跳过自检并沿用上次结果。

### 2. 查询访问记录和管理审计

两个接口都需要使用未绑定来源的管理员密钥（`AUTHZ_ADMIN_KEY`）：

- `GET /admin/v1/access-log`：查询权限判定和缺少用户令牌的记录。常用查询参数：
  - `subject`：主体 ID（如平台用户名）。
  - `resource`：资源 ID（如 `wk_<id>`，也会匹配检索结果里包含该库的记录）。
  - `action`：权限动作（如 `kb.retrieve`、`kb.view`、`kb.write`）。
  - `decision`：`true` 或 `false`（筛选此项时不返回 `search` 记录）。
  - `endpoint`：`evaluation`、`evaluations`、`search` 或 `unauthenticated`。
  - `request_id`：按 `kb-gateway` 的 `X-Request-Id` 串起同一次请求的全部判定。
  - `operation` / `exclude_operation`：按操作名精确筛选或排除。例如用 `operation=sync:compare` 只看同步自检，用 `exclude_operation=sync:compare` 排除同步自检。
  - `start` / `end`：带时区的 UTC 时间范围（`start` 含、`end` 不含，例如 `2026-12-01T00:00:00Z`）。
  - `limit`：每页条数，默认 `100`，范围 `1` 到 `500`；翻页时把响应里的 `next_cursor` 做 URL 编码后传给 `cursor` 参数。
- `GET /admin/v1/audit-log`：查询管理变更审计，支持 `caller`、`operation`、`object`、`start`、`end`、`limit`、`cursor`。

访问记录在权限服务启动时以及之后每 24 小时自动清理一次，保留天数由 `AUTHZ_ACCESS_LOG_DAYS` 控制（默认 90 天）。

### 3. WeKnora 修改权限后的生效时间

- 在 WeKnora 中调整成员、角色或共享后，最多等待一个同步周期（`WEKNORA_AUTHZ_SYNC_SECONDS`，默认 30 秒），加上 `kb-gateway` 列表预检缓存（`KBGW_AUTHZ_LIST_CACHE_SECONDS`，默认 5 秒），就会在平台生效。
- 在平台 `auth-server` 中新增用户或修改邮箱后，最多等待一个连接器轮询周期（`AUTHZ_AUTHSERVER_SYNC_SECONDS`，默认 60 秒）生效。
- 如需立即触发一次同步（不要与运行中的后台同步并发执行），可在停止后台同步或排查时运行 `python -m weknora_adapter.authz_sync once`。

---

## 七、常见问题排查

| 现象 | 常见原因 | 处理办法 |
| --- | --- | --- |
| 同步失败（`latest.error` 非空） | `stage=read`：数据库连通失败、密码错误或 `authz_reader` 缺少列权限；`stage=resources/identity/grants`：`WEKNORA_AUTHZ_URL` 不可达或 `WEKNORA_AUTHZ_SOURCE_KEY` 错误；`stage=compare`：`WEKNORA_AUTHZ_ACCESS_KEY` 未配或错配成了写入密钥 | 核对 `weknora-authz.env` 中的连接参数和密钥；若提示缺列权限，重跑步骤 2 的 `create_reader.sh`；确认只运行了一个同步实例 |
| 自检有差异（`differences > 0`） | 同步过程中 WeKnora 正在发生权限变更，或权限服务里有手工残留授予，或 OpenFGA 元组同步滞后 | 先等下一轮同步看差异是否自动变成 `0`；若持续存在，查 `weknora-adapter` 日志里打印的前 20 条脱敏差异和 `GET /admin/v1/grants` |
| 用户在 WeKnora 有权限，但在平台看不到库 | 两边邮箱不一致（注意多余空格会自动去除，但拼写不同不行）；或任一侧有两名以上用户共用同一个邮箱；或平台用户尚未被 `auth-server` 连接器同步过来；或用户处于停用状态 | 查 `GET /admin/v1/links` 确认该用户是否有对应记录；检查 `auth-server` 和 WeKnora 两边邮箱是否唯一且一致；必要时由未绑定来源的管理员通过 `POST /admin/v1/links` 建立手工关联 |
| `enforce` 后调用方收到 `401` | 请求没带 `X-End-User-Token`（返回码 `end_user_token_required`）；或令牌过期、签名无效、`iss`/`aud`/`typ` 不匹配、`KBGW_USER_JWKS_URL` 不可达 | 核对调用方是否原样传了用户的 `access` JWT；核对 `KBGW_USER_JWKS_URL`、`KBGW_USER_ISSUER`、`KBGW_USER_AUDIENCE` 与 `auth-server` 配置一致 |
| `enforce` 后调用方收到 `404` | 该用户确实没有目标库的对应权限（`enforce` 下无权一律返回 `404`，不暴露库是否存在）；或目标库属于某个未配通道密钥的工作空间 | 先查 `GET /admin/v1/access-log?subject=<用户>&decision=false` 确认是权限拒绝还是上游不存在；若用户应有权限，按上面“用户没关联上”排查 |
| `enforce` 后调用方收到 `503` | `kb-gateway` 连不上权限服务、请求超过 `KBGW_AUTHZ_TIMEOUT`（默认 3 秒），或权限服务的 PostgreSQL / OpenFGA 异常，或访问记录写库失败（`AUTHZ_ACCESS_LOG_REQUIRED=true` 时） | 检查 `authz` 的 `/healthz` 和容器日志，确认 OpenFGA 和 PostgreSQL 健康；排查网络延迟 |
| 经 `kb-suite` 新建 WeKnora 库返回 `403` | `enforce` 模式下故意禁止经网关在 WeKnora 建库（错误码 `create_in_backend_ui`） | 在 WeKnora 界面创建知识库，等最多一个同步周期后即可在平台使用 |

---

## 八、已知限制与风险

- **邮箱冒用风险**：自动关联依赖平台和 WeKnora 两边的邮箱一致且各自唯一。如果任一侧允许开放注册且不做邮箱验证，攻击者可以用他人邮箱注册账号并拿到对应知识库权限。上线前务必关闭开放注册或启用可信邮箱验证。
- **WeKnora 原入口不经过平台**：用户直接访问 WeKnora 界面、WeKnora API 密钥、WeKnora MCP 或 IM 时，请求不经过 `kb-gateway`，权限服务不会产生访问记录。
- **权限只管到知识库一层**：当前权限模型和同步粒度到知识库级，不支持单篇文档或分块级别的独立授权。
- **列库上限与临时库差异**：OpenFGA 的非流式 `ListObjects` 单次默认最多返回 1000 条、超时 3 秒，知识库总数接近该规模时需要评估。此外，WeKnora 原生列表隐藏临时库，而权限服务的库列表可能包含用户有权访问的临时库。
- **数据同步不是跨接口原子操作**：每轮同步依次替换资源、身份、授权三份快照，若中途中断，下一轮会整批重发；同步期间可能出现短暂的中间状态。
