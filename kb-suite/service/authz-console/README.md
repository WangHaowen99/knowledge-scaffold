# authz-console：知识库权限验收台

`authz-console` 是面向运维人员的本机验收工具，用来在调用方改造完成前，模拟调用方带着不同用户的令牌访问 `kb-gateway`。

页面支持切换登录身份（或切到“不带用户令牌”），查看网关接入的知识后端、各库在权限服务中的 6 项权限判定矩阵、单库读/检索/写删测试、等价 `curl` 命令以及最近 20 条访问记录。

> 安全提示：本工具只限本机回环地址使用（`127.0.0.1`），不要暴露到公网或办公网。服务密钥与用户令牌都只留在服务端内存中，页面和接口都不会返回密钥明文。

---

## 环境变量

所有变量均以 `CONSOLE_` 开头。可选配置未填时，页面对应区域显示“未配置”，其余功能照常使用。

| 变量名 | 是否必填 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `CONSOLE_GATEWAY_URL` | 必填 | 空 | `kb-gateway` 根地址，例如 `http://kb-gateway:8080` |
| `CONSOLE_GATEWAY_KEY` | 必填 | 空 | `kb-gateway` 服务密钥，需具备 `manage`、`ingest`、`retrieve` 能力，才能执行读、检索与写删测试 |
| `CONSOLE_AUTH_SERVER_URL` | 可选 | 空 | 平台 `auth-server` 根地址，例如 `http://auth-server:5056`，用于账号登录换取 `access` JWT |
| `CONSOLE_AUTHZ_URL` | 可选 | 空 | 权限服务 `authz` 根地址，例如 `http://authz:8080` |
| `CONSOLE_AUTHZ_ACCESS_KEY` | 可选 | 空 | 权限服务 `access` 密钥，用于查询判定矩阵 |
| `CONSOLE_AUTHZ_ADMIN_KEY` | 可选 | 空 | 权限服务未绑定来源的 `admin` 密钥，用于查询最近 20 条访问记录 |
| `CONSOLE_WEKNORA_ADAPTER_URL` | 可选 | 空 | `weknora-adapter` 根地址，用于读取 `/v1/authz-sync/status` 同步状态 |
| `CONSOLE_WEKNORA_ADAPTER_KEY` | 可选 | 空 | 访问 `weknora-adapter` 同步状态接口的 Bearer 密钥 |
| `CONSOLE_BACKENDS_FILE` | 可选 | 空 | 只读挂载的 `backends.yaml` 路径（与 `kb-gateway` 同一份），用来识别哪些后端设置了 `authz: true` |
| `CONSOLE_PRESET_ACCOUNTS_FILE` | 可选 | 空 | 测试环境预设账号 JSON 文件路径（权限必须为 `600`），格式为 `[{"username":"...","password":"...","label":"..."}]` |
| `CONSOLE_USER_TOKEN_HEADER` | 可选 | `X-End-User-Token` | 传给 `kb-gateway` 的用户令牌请求头名称 |
| `CONSOLE_REQUEST_TIMEOUT` | 可选 | `15` | 请求上游服务的超时秒数 |
| `CONSOLE_SESSION_TTL_SECONDS` | 可选 | `1800` | 服务端会话最大有效秒数 |
| `CONSOLE_ALLOWED_HOSTS` | 可选 | `localhost,127.0.0.1` | 允许的 `Host` 头列表，逗号分隔 |
| `CONSOLE_STATIC_DIR` | 可选 | 空 | 前端构建产物目录路径；未设置时依次查找 `authz_console/static` 和 `frontend/dist` |

---

## 构建与启动

### 1. 构建镜像

`Dockerfile` 采用两阶段构建：第一阶段用 `node:22-slim` 编译 `frontend/`，第二阶段把构建产物复制到 Python 镜像的 `/opt/authz-console/static`，由 FastAPI 直接提供静态页面与接口。

在仓库根目录执行：

```sh
docker build -t kb-suite/authz-console:dev kb-suite/service/authz-console
```

### 2. 在 `kb-suite` Compose 中按需启动

`kb-suite/deploy/compose/compose.yaml` 已将 `authz-console` 放入独立 profile `authz-console`，默认不会随 `./kbsuite.sh up` 启动。

准备可选的环境文件 `$KBS_SECRETS_DIR/authz-console.env`（默认 `~/.config/kb-suite/authz-console.env`，权限 `600`），填入需要的 `CONSOLE_*` 变量后执行：

```sh
cd kb-suite/deploy/compose
docker compose -p kb-suite \
  --env-file "$HOME/.config/kb-suite/secrets.env" \
  --env-file "$HOME/.config/kb-suite/keys.env" \
  --env-file "$HOME/.config/kb-suite/gateway.env" \
  -f compose.yaml \
  --profile authz-console up -d authz-console
```

默认监听本机 `127.0.0.1:5199`（可通过 `KBS_AUTHZ_CONSOLE_PORT` 调整）。远程访问请走 SSH 端口转发：

```sh
ssh -L 5199:127.0.0.1:5199 <用户>@<服务器>
```

---

## 本地开发与测试

### 后端

```sh
cd kb-suite/service/authz-console
python3.11 -m venv /tmp/console-venv
/tmp/console-venv/bin/pip install -e '.[dev]'
/tmp/console-venv/bin/python -m pytest -q -p no:cacheprovider
```

启动本地后端（默认监听 `127.0.0.1:8080`）：

```sh
/tmp/console-venv/bin/uvicorn authz_console.main:app --host 127.0.0.1 --port 8080
```

### 前端（React 19 + antd 5 + Vite）

```sh
cd kb-suite/service/authz-console/frontend
npm ci --registry=https://registry.npmmirror.com
npm test
npm run build
```

本地联调时启动 Vite 开发服务器（默认监听 `127.0.0.1:5198`，自动将 `/api` 和 `/healthz` 代理到 `http://127.0.0.1:8080`）：

```sh
npm run dev
```

执行 `npm run build` 后，产物输出到 `frontend/dist`。后端在未显式设置 `CONSOLE_STATIC_DIR` 时会自动读取该目录，也可以通过 `CONSOLE_STATIC_DIR` 指定其他构建目录。

