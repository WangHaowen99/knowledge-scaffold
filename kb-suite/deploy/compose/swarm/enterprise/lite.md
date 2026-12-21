# 在单机上用官方 Lite 验证企业知识权限

## 内置部署的认证与知识权限

在 `kb-suite/deploy/compose/` 执行 `./kbsuite.sh` 或 `./kbsuite.sh up`，全新内置安装默认使用 Swarm 企业版自带认证（`local`），创建 `user1`，启动 DA 知识管线、OpenFGA、authz 和 authz-admin，网关使用 `KBGW_AUTHZ_MODE=enforce`，不启动 WeKnora 和 OJW。本地默认组织为 `workswarm`，空间为 `dap_default`，保留桌面端支持。

两个开关互相独立，可放在子命令前后：

| 设置 | 命令行 | 环境变量或 `deploy.env` | 默认值 |
| --- | --- | --- | --- |
| 认证 | `--auth local\|oauth2\|oauth2-demo`，也支持 `--auth=oauth2` | `KBS_AUTH_MODE` | `local` |
| 知识权限 | `--authz` / `--no-authz` | `KBS_KNOWLEDGE_AUTHZ=on\|off` | `on` |
| 权限栈知识后端 | `--backends dap\|weknora\|dap,weknora` | `KBS_KNOWLEDGE_BACKENDS` | `dap` |

命令行优先于环境变量，环境变量优先于 `$KBS_SECRETS_DIR/deploy.env`。旧变量 `KBS_LOGIN_MODE` 会报错，请改用 `KBS_AUTH_MODE`。

| 组合 | 登录方式 | 知识服务 |
| --- | --- | --- |
| `./kbsuite.sh --no-authz` | 本地账号，初始化 `user1` | WeKnora + DA + OJW |
| `./kbsuite.sh`（或加 `--authz`） | 本地账号，初始化 `user1` | DA + OpenFGA + authz + authz-admin |
| `./kbsuite.sh --auth oauth2 --no-authz` | 外部 OAuth 2.0，使用 `oauth2_userinfo` | WeKnora + DA + OJW |
| `./kbsuite.sh --auth oauth2`（或加 `--authz`） | 外部 OAuth 2.0，使用 `oauth2_userinfo` | DA + OpenFGA + authz + authz-admin |

`--backends` 只在知识权限开启时生效，选择权限栈里启用的知识库后端：`dap` 为 DA 知识管线（默认），`weknora` 为 WeKnora，`dap,weknora` 两者同时启用。WeKnora 后端会额外启动 WeKnora 实例与适配器，并生成 `weknora.env` 凭据；首次 `up` 将选择保存在 `enterprise/backends-mode`，此后未指定时沿用，切换后端请使用独立配置目录、项目名、端口和数据卷新装。交互式首次 `up` 会依次提示认证方式、权限栈和后端。

`oauth2-demo` 是 OAuth 2.0 的本机回环模拟 IdP 变体，只暴露 OAuth 2.0 连接（不显示 OIDC），默认开启知识权限栈，并与 Swarm 原生登录共存（`IDENTITY_FEDERATION_ONLY=false`，保留 `user1`，统一使用组织 `workswarm`）。工作台 `/auth` 同时提供本地账号表单和「使用 企业登录 · OAuth 2.0 登录」按钮，模拟 IdP 登录页也提供「使用 Swarm 原生账号登录」按钮可随时切回 `/auth`。同一配置目录支持在 `local` 与 `oauth2-demo` 之间原地切换，无需清空重建；无模型配置时可使用登录演示占位配置（此时聊天和文档向量化不可用）。模拟 IdP、工作台和管理台端口分别由 `KBS_DEMO_IDP_PORT`、`KBS_USER_PORT`、`KBS_MANAGER_PORT` 设置，需互不冲突。

外部 OAuth 2.0（`oauth2`）首次配置可执行 `./kbsuite.sh configure-login`，交互终端中填写连接信息；非交互运行须提前提供 `$KBS_SECRETS_DIR/federation/connections.json`。未指定认证方式时，这个命令按 `oauth2` 检查；已选择 `oauth2-demo` 的目录沿用模拟认证。它不写模式锁。普通无参数启动不会询问登录方式。外部 `oauth2` 模式不生成 `USER_PASSWORD`，默认使用 `IDENTITY_FEDERATION_ONLY=true`；`local` 和 `oauth2-demo` 均保留本地 `user1` 账号密码。OAuth 的组织 ID 来自连接配置（`oauth2-demo` 默认 `workswarm`），Manager 和知识权限服务使用相同组织。

首次 `up` 将认证和知识栈分别保存在 `enterprise/login-mode`、`enterprise/knowledge-mode`。以后未指定开关时沿用记录，同一目录允许在 `local` 与 `oauth2-demo` 之间原地切换，与外部 `oauth2` 或知识权限栈冲突的显式设置会报错。旧版安装没有锁文件时视为 `local`；若有 `authz.ready`，知识栈沿用 `on`，否则检测到 `prepared`、`projects.json`、`releases/history.json` 或 `weknora.ready` 时沿用 `off`，不会因新默认值而切换。只有没有安装痕迹和知识模式锁的全新安装才默认 `on`；原有本地安装可原地升级。切换到外部 `oauth2` 或更换知识权限栈请使用独立配置目录、项目名、端口和数据卷。`plan` 只预览，不写锁文件、凭据或演示配置。

知识权限栈默认开启，使用 `KBGW_AUTHZ_MODE=enforce`，默认只启用 DA 后端（`--backends weknora` 或 `dap,weknora` 可启用 WeKnora；OJW 不启用），初始化当前组织和 `dap_default`；权限关闭时管理页的 `/admin/authz/` 返回 404，Manager Web 无需解析未启动的权限服务。控制面镜像同时包含桌面、OAuth 和知识权限能力，按运行配置启用；保留 `desktop-https` 与桌面网关配置。

以下外部部署包的 `enterprise-start.json` 和手动组件说明仍适用；外部包可单独挂载 OAuth 连接，不要求启用知识权限。内置部署无需为了开启权限手动设置 `knowledge_backends`，使用 `--backends` 选择后端。


开发机可用这条路径联调 Swarm 工作台、Manager、知识网关、OpenFGA 和 DA。已验证组织切换、建库、上传、分块、检索、授权、下载和撤权。验收使用 Linux 回环端口和独立的合成数据。完整企业部署仍按 [#732 的 Compose 说明](knowledge-authz.md) 验收。

| 组件 | 版本与用途 |
| --- | --- |
| 七个执行端源码包和管理面归档 | 统一读取 `patches/*/BASE` 和 `dependencies/*/BASE`。Runtime 为 `70548ece`，Identity 与 Manager 由 `control-plane.tar`（`e723ef740`）提供 |
| [官方 Lite 工具](https://atomgit.com/openJiuwen/agent-runtime/tree/702efc3f1b6ce141fc00359d8a111ea411bf23ca/deploy/jiuwenswarm-ee-lite) | 只取 `702efc3f` 的 `config/env.sh`、`lib/process.sh`、`lib/services.sh` |
| [补丁台账](PATCHES.md) | 与启用知识权限的 Compose 共用 43 份。Lite 另有启动函数适配、知识插件清单两份补丁 |

## 1. 在仓库外准备运行目录

使用 Linux、Bash、Git、curl、Python 3.12 和 Node 22。先准备一份能读取上述工具提交的官方 agent-runtime 本地仓库，设置 `LITE_TOOL_REPO` 为其绝对路径。以下命令从本目录执行。新目录和 Python 路径使用无空格的绝对路径。不要把已有服务的数据目录指定给 Lite。

```bash
set -eu
umask 077
export LITE_ROOT="$(mktemp -d)"
export LITE_WORK="$LITE_ROOT/work"
export LITE_TAR="$LITE_ROOT/official-lite.tar"
export LITE_PYTHON="$LITE_ROOT/venv/bin/python"
python3.12 -m venv "$LITE_ROOT/venv"
bash prepare_sources.sh "$LITE_ROOT/archives"
git -C "$LITE_TOOL_REPO" archive --format=tar -o "$LITE_TAR" \
  702efc3f1b6ce141fc00359d8a111ea411bf23ca deploy/jiuwenswarm-ee-lite
npm --prefix ../../../../swarm-kb-plugin/frontend ci
npm --prefix ../../../../swarm-kb-plugin/frontend run build
python3 -B prepare_lite.py --archives "$LITE_ROOT/archives" \
  --launcher "$LITE_TAR" --checkout "$LITE_WORK"
repos="$LITE_WORK/run/repos"
manager="$repos/control-plane/applications/manager/manager_web"
web="$repos/jiuwenswarm/jiuwenswarm/channels/web/frontend"
npm --prefix "$manager" ci
npm --prefix "$manager" run build
npm --prefix "$web" ci
GOMAXPROCS=2 NODE_OPTIONS=--max-old-space-size=3200 npm --prefix "$web" run build
python3 -B migrate_plugins.py --source "$repos/plugins" \
  --profile "$LITE_WORK/run/data/gateway_workspace/profile/application_plugins"
```

已有同版七个 Git 归档时，可直接传它们所在的目录给 `--archives`。脚本核对归档提交号、Swarm 依赖和补丁，只接受新的 `--checkout`。升级时重新准备目录并核对插件与前端产物。保留原目录用于回退。不要执行官方全局 `init`、`sync` 或 `stop`，这些操作可能更新源码或影响同机的其他服务。

## 2. 准备依赖与知识服务

这条路径需要手工准备 Python 依赖。上面的空虚拟环境仅用于开始安装。也可将 `LITE_PYTHON` 指到已准备好依赖的独立解释器。以固定源码中的 Identity、Manager、Runtime、Gateway 和 Swarm 项目清单为准。不要用上游最新分支覆盖七个包。脚本通过 `PYTHONPATH` 优先加载固定源码。

- 本次复用了已有的 Python 3.12 运行依赖。补充的 Runtime 依赖放在 `$LITE_WORK/run/runtime-deps`，包括 fakeredis 2.31.3、sortedcontainers 2.4.0、lupa 2.6。缺少 Lua 支持时 Redis 的 EVAL 会报错。
- Gateway 的补充依赖放在 `$LITE_WORK/run/gateway-deps`，包括 jsonschema 4.26.0、a2a-sdk 1.0.0 和对应依赖。按固定 Gateway 的 `uv.lock` 核对 wheel。尚未在空机器上验证完整依赖安装。
- 按[分组件部署及配置对应关系](knowledge-authz.md#手动分组件部署)准备独立 PostgreSQL、OpenFGA、authz、authz-admin、kb-gateway、DA 适配器、DA 引擎与模型。为每个服务单独注入配置。示例中 DA 使用本机向量模型和摘要模型。工作台聊天模型模板与 DA 模型分别配置。

| 服务 | 本机端口 | 连接要点 |
| --- | --- | --- |
| Identity、Manager | 28770、28765 | 企业成员核验密钥由 Identity、authz、authz-admin 共用 |
| Runtime、Agent Gateway | 28091、29000，另保留 29001 | 实例的 gateway_host 设为 http://127.0.0.1:29000 |
| 工作台前端、用户后端 | 29012、29013 | 委托公钥地址为 http://127.0.0.1:29013/.well-known/jwks.json |
| Manager 入口、内部 Web | 29003、29004 | 在 29003 代理 Manager Web 和知识管理页 |
| authz、OpenFGA、authz-admin | 28391、28392、28393 | 企业模式，管理服务使用独立的 admin 密钥 |
| kb-gateway | 28320 | 企业模式、`KBGW_TRUST_MODE=required`、`KBGW_AUTHZ_MODE=enforce`，仅登记 `dap`，前缀 `dap_`，`authz: true` |
| DA 适配器、引擎、模型服务 | 28322、28325、28328 | 独立 DA 数据库，开启自动处理 |

### 可选接入 WeKnora

1. 按[接入 WeKnora](knowledge-authz.md#接入-weknora)准备独立实例、单个全权限 API 密钥和两个模型 ID，关闭自助注册。单机运行的 `weknora-adapter` 只监听回环地址。设置 `WEKNORA_ID_PREFIX=wk_` 和 `WEKNORA_AUTHZ_SYNC_ENABLED=false`，不加载 `weknora-authz.env`。清空 `WEKNORA_TENANT_KEYS`、`WEKNORA_ADMIN_TENANT_KEYS` 和 `WEKNORA_AUTHZ_ADMIN_KEY`。
2. 在 `authz` 设置 `AUTHZ_ENABLED_BACKENDS=dap,weknora`。只用 WeKnora 时填 `weknora`，只用上表的 DA 时填 `dap`。网关的 `KBGW_BACKENDS_FILE` 指向 `enterprise-backends.json`，后端列表与授权服务保持一致。
3. 在该文件的 `backends` 数组中登记 `id` 为 `weknora` 的条目。`id_prefix` 填 `wk_`，`base_url` 填适配器的本机地址，`credential_env` 填 `KBGW_WEKNORA_ADAPTER_KEY`，`authz` 设为 `true`。只保留一个 `default: true`，有 DA 时默认用 DA，否则优先用 WeKnora。
4. 在 `authz-admin` 将 `AUTHZ_ADMIN_WEKNORA_ADAPTER_URL` 设为上一步的地址。`AUTHZ_ADMIN_WEKNORA_ADAPTER_KEY`、网关的 `KBGW_WEKNORA_ADAPTER_KEY` 和适配器的 `WEKNORA_ADAPTER_KEY` 共用普通适配器密钥。平台知识管理员在 Manager 的「知识权限管理 → WeKnora 模型」测试 Chat 和 Embedding 连通性。

## 3. 启动与绑定

下列每条命令单独启动一个组件或执行一次初始化。由服务管理器或独立终端运行，保留相同的 `LITE_WORK` 与 `LITE_PYTHON`。在对应进程的私有环境里提供配置，不把口令写进仓库或启动参数。

1. 为 Identity 设置 `IDENTITY_ADMIN_PASSWORD`、`IDENTITY_KNOWLEDGE_MEMBERSHIP_KEY`。脚本关闭默认 user1。Manager 启动后先执行一次 `views`，让用户后端可以读取实例与资源授权。
2. 按上表配置知识服务，为 Gateway 提供 `KB_SERVICE_URL=http://127.0.0.1:28320` 和与知识网关一致的 `KBS_PLUGIN_KEY`。本次用户后端也使用相同的插件配置。委托服务和插件共享本实例的 `run/data/trust`。
3. 按顺序执行以下命令。Gateway 启动后脚本还会检查插件已启用且有页面入口。

```bash
bash lite-service.sh identity
bash lite-service.sh manager
bash lite-service.sh views
bash lite-service.sh manager_web
bash lite-service.sh runtime
bash lite-service.sh gateway
bash lite-service.sh user_backend
bash lite-service.sh user_web
bash lite-service.sh status
```

本机 Nginx 在下列位置引用[已有代理片段](patches/manager-web/authz-admin.nginx.conf.template)。先将片段中的 `${MANAGER_WEB_AUTHZ_ADMIN_TARGET}` 替换为 `http://127.0.0.1:28393`，保存为 include 指定的文件，保留其他 Nginx 变量。

```nginx
server {
    listen 127.0.0.1:29003;
    server_name localhost;
    include /etc/nginx/knowledge-authz.inc;
    location / {
        proxy_pass http://127.0.0.1:29004;
        proxy_set_header Host $http_host;
    }
}
```

在 Manager 创建一个本机实例，填入上表的 Gateway、Runtime、工作台和用户后端地址。添加合成用户、组织成员、实例使用权限、模型模板、Agent 模板及对测试用户生效的 Agent 资源。确认实例和 Gateway 数据库已生成，再执行以下命令。

```bash
python3 -B bind_lite.py --checkout "$LITE_WORK"
```

只有一个实例且地址匹配时才会绑定。相同绑定可重复执行，已有其他绑定时停止。该步骤只登记本机实例身份，聊天调度还需要 Runtime 的路由配置。

## 4. 验收及限制

通过 SSH 只转发所选实例的工作台和管理台端口，上表以 29012 和 29003 为例。用不同浏览器会话分别登录所有者、阅览员和管理员。在北区 DA 库准备两份含同一检索词的资料和一条例外。管理页按库设置权限，文档例外沿用旧数据或独立测试夹具。在 Manager 给阅览员整库阅读，核对列表、检索和引用只出现继承授权的资料。授予下载后核对原件，撤销后在原会话重试。所有者切到南区应看不到北区的库。分级管理、共享策略及升级回退见[知识角色与共享](knowledge-authz.md#知识角色与共享)。

`status` 只检查七个进程的 HTTP 端点和插件清单。知识服务和管理代理需另外验收。运行日志在 `$LITE_WORK/run/logs`，PID 记录在 `run/pids`，持久数据在 `run/data`。停止时只操作本次启动的服务组，保留数据目录。

- 验收期间知识插件出现过两次 503，后续四次独立登录共 48 个插件请求成功。再次发生时对照 Agent Gateway、知识网关及 authz 的时间、请求标识和上游耗时。
- 用户端项目列表在缺少 Runtime 路由时返回 503。未验收 AgentServer 聊天与团队功能。SQLite 下团队配额回收受限，当前 Agent Core 检索环境缺 tiktoken。
- DA 接口可获取分块和摘要，工作台列表的分块数仍显示横线。本轮只启用 DA。
