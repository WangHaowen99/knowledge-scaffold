# Docker Compose 部署（kb-suite）

本机入口为 `http://localhost:5199`。JiuwenSwarm 默认使用 PyPI 发布版 0.2.8。左侧导航里有两个插件页面，「知识库」是 kb-manager，「知识求索」是 da-analyst。DA 还以「三方 Agent」的身份接进了集群模式，可以当团队成员用。

准备 Docker、模型与密钥配置和基础镜像后，直接运行 `./kbsuite.sh` 启动 WorkSwarm、WeKnora 和 OJW-Knora，等同于 `./kbsuite.sh up`。OJW 服务或适配器镜像缺失时自动从配置的远程仓库构建；已有镜像时复用。首次构建基础镜像用 `./kbsuite.sh build`，其中也会构建 OJW。开发版先运行 `./kbsuite.sh build-swarm-dev`，再以 `SWARM_TAG=dev SWARM_HOME_SUFFIX=-dev ./kbsuite.sh` 启动。发布版与开发版分别使用 `kb-suite_swarm-home` 和 `kb-suite_swarm-home-dev` 工作区卷。

开发版的外部引擎可靠性补丁随 `build-swarm-dev` 自动应用，无需修改 Swarm 或 agent-core 的远程仓库。`KBS_TRUST_MODE=on` 时，DA/LF 默认要求有效用户委托；委托缺失或失效会在引擎执行前拒绝。可在 `deploy.env` 显式设置 `DA_REQUIRE_DELEGATION`／`LF_REQUIRE_DELEGATION` 覆盖。知识库必选策略 `DA_REQUIRE_KB_SCOPE`／`LF_REQUIRE_KB_SCOPE` 默认 `false`，可对依赖知识库的部署开启；普通任务可不选库。文件上限 `DA_MAX_FILE_BYTES`／`LF_MAX_FILE_BYTES` 默认 `104857600`（100 MiB）。这些变量进入 Swarm 容器，修改后需重建包含新 Harness 的镜像并重新创建 Swarm 服务；仅修改文件不会改变已有运行进程。

## 组成

| 服务 | 镜像 | 端口 | 说明 |
|---|---|---|---|
| edge | `nginx:alpine` | 5199 → 8080 | 对外入口，反代到 swarm:5173；加 gzip，插件页带哈希的资源改长缓存（见下文「切换插件页」） |
| swarm | `kb-suite/swarm:0.2.8`（开发版为 `:dev`） | 只在 compose 网络内（5173） | Swarm 的 Web、Gateway、AgentServer；镜像里带 `deepanalyze-harness`、`loopforest-harness` |
| kb-gateway | `kb-suite/kb-gateway:dev` | 127.0.0.1:5195 → 8080 | 对外的知识接口：管理 API、DA 工具接口 `/v1/tools/*`、MCP `/mcp/`，按知识库路由到各知识后端，见下文「知识网关」 |
| kbs-api | `kb-suite/kb-service:dev` | 127.0.0.1:5198 → 8080 | 默认知识后端（knowledge-provider/v1），另有原生的 DA 工具接口和 MCP |
| kbs-worker | 同上 | — | 解析、切分、向量化，以及摘要、问题生成、Wiki、知识库描述等增强任务 |
| kbs-docreader | `wechatopenai/weknora-docreader` | — | WeKnora 发布的解析服务镜像（与 weknora-docreader 同一个），带原文定位，见下文「kb-service 的解析服务」 |
| kbs-postgres | `paradedb/paradedb:v0.25.11-pg17` | — | pgvector + 中文 BM25 |
| da-engine | `kb-suite/deepanalyze-java:current` | 127.0.0.1:5197 → 8192 | DA-java，从三个开发分支的远端仓库取源码构建，知识库工具接 kb-gateway |
| kbs-redis | `redis:7` | — | DA 的任务状态和 Todolist |
| lf-engine | `kb-suite/loop-forest:current` | 127.0.0.1:5196 → 8193 | Loop Forest 服务（第二个分析引擎），见下文 |
| weknora-app 等 | `wechatopenai/weknora-*` | — | 默认知识后端：独立的 WeKnora 实例和 `weknora-adapter`（profile `weknora`，`up` 会一并启动），见下文 |
| ojw-knora、ojw-adapter | `kb-suite/ojw-knora:dev`、`kb-suite/ojw-knora-adapter:dev` | — | 默认随平台启动的 OJW 知识后端，缺少镜像时自动从远程 `dev` 构建，见下文 |
| dap-knowledge 等 | `kb-suite/da-platform-knowledge:current` | — | profile `da-platform`：平台知识服务（取自 agent-solution）、它的数据库和 `dap-adapter`，`up-dap` 启动，见下文 |
| kb-auth | `kb-suite/kb-auth:dev` | 只在 compose 网络内（8080） | profile `trust`：登录页和身份断言，`KBS_TRUST_MODE=on` 时启动，见下文「登录与可信层」 |
| onto-hub 等 | `kb-suite/onto-hub:dev` 等 | 127.0.0.1:5191、5193 | profile `onto`：本体包智能体（建模、消费）和它们驱动的上游栈，`up-onto` 启动，见下文「本体包智能体」 |

**模型**：都走阿里云 MaaS 的 OpenAI 兼容接口。向量模型用 `text-embedding-v4`（1024 维），重排用 `qwen3-rerank`；摘要、Swarm 主 agent 和 DA 都用 `qwen-plus`。知识库设置里可以给摘要、问题生成、Wiki、描述分别换模型，可选列表来自 `KBS_CHAT_MODELS`（compose 默认 `qwen-plus,qwen-max,qwen-turbo`）。

**并发**：`KBS_WORKER_CONCURRENCY`（默认 3）是 worker 同时跑的任务数，`KBS_LLM_CONCURRENCY`（默认 4）是同时发出的对话模型请求数。

## 密钥（不进仓库）

密钥放在 `~/.config/kb-suite/` 下，权限 600。

- **`secrets.env`**：`KBS_PG_PASSWORD`、`KBS_LLM_BASE_URL`、`KBS_LLM_API_KEY`、`KBS_RERANK_URL`、`SWARM_API_BASE`、`SWARM_API_KEY`、`DA_ENGINE_SECRET`。
- **`keys.env`**：第一次执行 `up` 时由 `bootstrap` 生成，包含三把服务密钥：
  - `KBS_PLUGIN_KEY`：能力 manage、ingest、retrieve；
  - `KBS_MCP_KEY`：能力 retrieve；
  - `KBS_DA_KEY`：能力 retrieve、reprocess，可以通过 `X-Tenant-Id` 指定租户。

  这三把密钥同时是调用 kb-gateway 的密钥（`KBGW_KEYS` 按变量名引用，能力相同）；gateway 调 kb-service 时用 `KBS_PLUGIN_KEY`，原样转发 DA 工具时用 `KBS_DA_KEY`。

  密钥绑定的租户取 `DA_TENANT_ID`（默认 `default`），gateway、DA 和 Loop Forest 也用同一个值。第一次 `up` 之后再改它，要先删掉 `keys.env` 重新生成，否则 kb-service 会拒绝 gateway 的请求。
- **`gateway.env`**：`up` 时生成，`KBGW_WEKNORA_ADAPTER_KEY`、`KBGW_DAP_ADAPTER_KEY`（`up-dap` 时生成）是 gateway 访问两个适配服务的密钥。可选的 `KBS_GATEWAY_BACKENDS` 指向本部署自己的后端清单（绝对路径），不设时用仓库里的 `gateway/backends.yaml`；要换默认后端又不想影响同一工作树的其他部署时用它。
- **`weknora.env`**：`up`（或单独的 `up-weknora`）生成 WeKnora 实例的数据库、Redis、加密密钥和管理员密码，初始化后再写入 `WEKNORA_API_KEY` 和两个模型 id。
- **`da-platform.env`**：`up-dap` 生成平台知识管线的数据库密码；自己的 MinerU 也写在这里，见下文。模型地址和密钥由 `up-dap` 写进它的数据库（`dap/providers.py`）。
- **`onto.env`**、**`onto-federation.json`**：`up-onto`（或 `bootstrap-onto`）生成，见下文「本体包智能体」。`KBS_TRUST_MODE=on` 时 `up` 先写入其中 ks-auth 用的部分（`KSAUTH_*`），登录要用 ks-auth。
- **`deploy.env`**（可选，不含密钥）：是否打开登录与可信层（`KBS_TRUST_MODE`），是否开放自助注册（`KBS_ENABLE_REGISTRATION`，默认 `true`），这套环境用哪个 Swarm 镜像（`SWARM_TAG`），插件从哪个目录挂载（`KB_PLUGINS_SRC`）。`./kbsuite.sh build-plugin` 把插件后端和构建好的页面放进 `KB_PLUGINS_SRC`。线上指向发布快照目录，测试栈指向自己的目录，开发时重建页面不会改到线上正在用的那份。不设置时用仓库里的插件目录。另外，源码从哪个远端仓库、哪个分支取，也可以写在这里，见下文「源码」。

## 操作

在 WSL 里，如果 `PATH` 里的 `docker` 是 Windows 的 `docker.exe`（走 npipe），WSL 路径的 bind mount 会挂成空目录：插件页面、构建脚本都会静默出错。脚本要用 WSL 集成的 Linux CLI 跑。

### 源码

构建按组件使用本仓库、agent-solution 和 OJW-Knora 的源码；`SWARM_TAG=dev` 构建开发版 Swarm 时再加 jiuwenswarm。不需要事先克隆：脚本（`sources.sh`）按配置的远端地址取分支的最新提交来构建，只下载需要的那部分历史，缓存在 `build/sources/`（`KBS_SOURCE_CACHE` 可改），下次复用。

| 源码 | 地址（默认） | 分支（默认） | 锁定提交 | 用到的命令 |
|---|---|---|---|---|
| agent-solution | `DA_SOLUTION_URL`（`https://gitcode.com/openJiuwen/agent-solution.git`） | `DA_SOLUTION_BRANCH`（`common`） | `DA_SOLUTION_REF` | `build-da`、`build-lf`、`build-dap` |
| agent-core-java | `DA_CORE_URL`（`https://gitcode.com/openJiuwen/agent-core-java.git`） | `DA_CORE_BRANCH`（`develop`） | `DA_CORE_REF` | `build-da` |
| agent-runtime-java | `DA_RUNTIME_URL`（`https://gitcode.com/openJiuwen/agent-runtime-java.git`） | `DA_RUNTIME_BRANCH`（`develop`） | `DA_RUNTIME_REF` | `build-da` |
| OJW-Knora | `OJW_KNORA_URL`（`https://gitcode.com/gcw_zLI99QHm/ojw-knora.git`） | `OJW_KNORA_BRANCH`（`dev`） | `OJW_KNORA_REF` | `build`、`build-ojw`、首次缺镜像的启动 |
| jiuwenswarm | `SWARM_URL`（`https://gitcode.com/openJiuwen/jiuwenswarm.git`） | `SWARM_BRANCH`（`develop`） | `SWARM_REF`（不设时用 `swarm/patches/BASE` 记的补丁基线：开发版镜像要打 `swarm/patches/` 的补丁，只对这个基线保证能打上） | `build-swarm-dev` |
| agent-core（openjiuwen） | `AGENT_CORE_URL`（`https://gitcode.com/openJiuwen/agent-core.git`） | `AGENT_CORE_BRANCH`（`develop`） | `AGENT_CORE_REF`（不设时用 `swarm/patches/agent-core/BASE`：Swarm 基线锁定的提交，`swarm/patches/agent-core/` 的补丁打在它上面） | `build-swarm-dev` |
| knowledge-scaffold（建模 PR 555：onto-modeling、连接器网关、knowledge-hub） | `KS_URL`（不设时取本仓库检出的 `origin` 地址） | `KS_MODELING_BRANCH`（`feat/develop-onto-modeling-plugin-architecture`） | `KS_MODELING_REF` | `build-onto-upstream` |
| knowledge-scaffold（auth-server，带令牌交换） | `KS_URL` | `KS_AUTH_BRANCH`（`feat/auth-server-token-exchange`） | `KS_AUTH_REF` | `build-onto-upstream` |
| knowledge-scaffold（eval-service） | `KS_URL` | `KS_EVAL_BRANCH`（`develop`） | `KS_EVAL_REF` | `build-onto-upstream` |
| agent-solution（消费端、jiuwenbox） | `DA_SOLUTION_URL` | `KS_CONSUMER_BRANCH`（`main`） | `KS_CONSUMER_REF` | `build-onto-upstream` |

- 这些变量可以在环境里设，也可以写进 `deploy.env`；环境里的优先。锁定提交只接受提交号，不设时取分支的最新提交。
- profile `onto` 的四个来源可以改用本地仓库：`ONTO_MODELING_SRC`、`KS_AUTH_SRC`、`KS_EVAL_SRC`、`KS_CONSUMER_SRC` 指向一个克隆或 worktree，`*_SRC_REF` 选提交（默认 `HEAD`），这时不访问远端。两种方式都用 `git archive` 取已提交的文件，工作区里没提交的改动不会进镜像。分支还没推到远端时用这种方式。
- agent-core-java、agent-runtime-java 只有 DA-java 要用：agent-solution 依赖的版本还没有发布到 Maven 仓库，只能从源码装进本地 Maven 仓库。发布之后可以去掉。
- 需要登录的仓库用 git 的凭据管理，不要把用户名、口令或令牌写进地址。
- 以发布版的形式直接使用、不读源码的：WeKnora 的两个镜像 `wechatopenai/weknora-app`、`wechatopenai/weknora-docreader`（`WEKNORA_VERSION`，默认 `latest`），Swarm 发布版（PyPI 的 `workswarm`，版本取 `SWARM_TAG`，默认 0.2.8）。

| 变量 | 仓库 | 用到的命令 |
|---|---|---|
| `AGENT_CORE_REPO` | agent-core 的本地克隆 | 只用于 `harness/da-harness/e2e/run_contract.sh`（契约测试），部署不需要 |

```bash
cd deploy/compose
export PATH=/usr/bin:$PATH      # 让 docker 指向 /usr/bin/docker（Docker Desktop 的 WSL 集成）
./kbsuite.sh build            # 构建整套镜像，Swarm 默认使用发布版 0.2.8
./kbsuite.sh build-kbs        # 只重建 kb-service 镜像
./kbsuite.sh build-plugin     # 只重建插件页面（frontend/dist），swarm 重启后生效
./kbsuite.sh build-swarm-dev  # 插件页面 + develop 版 Swarm 镜像（SWARM_URL / SWARM_BRANCH / SWARM_REF）
./kbsuite.sh build-swarm      # 插件页面 + 0.2.8 版 Swarm 镜像
./kbsuite.sh build-da         # 只构建 DA-java（见下）
./kbsuite.sh build-lf         # 只构建 Loop Forest 服务（要先 build-da，见下）
./kbsuite.sh build-dap        # 平台知识服务和它的数据库镜像（见下）
./kbsuite.sh                  # 启动 WorkSwarm、WeKnora 和 OJW；缺少 OJW 镜像时自动构建
./kbsuite.sh up               # 与无参数启动相同；第一次生成 keys.env；有 DA 镜像时一并启动 da-engine
./kbsuite.sh status | logs <服务> | restart <服务> | down
```

只更新 kb-service 或插件时不用整套重建：

```bash
./kbsuite.sh build-kbs && docker compose -p kb-suite --env-file ~/.config/kb-suite/secrets.env -f compose.yaml \
  up -d --no-deps --force-recreate kbs-api kbs-worker      # 迁移在 kbs-api 启动时自动执行
./kbsuite.sh build-plugin && docker restart kb-suite-swarm-1
```

## 知识网关（kb-gateway）与多个知识后端

设计和取舍见 `docs/decisions/knowledge-gateway.md`，后端要实现的接口见 `contracts/knowledge-provider/v1/README.md`。

- **谁连 gateway**：Swarm 的两个插件（`KB_SERVICE_URL`）、主 agent 的 MCP 连接器（`KBS_MCP_URL`）、DA-java 的知识服务插槽（`da/kbs-tools.yml`）、Loop Forest（`LF_KB_MCP_URL`），以及 DA、Loop Forest 作为团队成员时取知识库清单的地址，都指向 `kb-gateway:8080`。
- **后端清单**：`gateway/backends.yaml`（或 `KBS_GATEWAY_BACKENDS` 指定的文件），静态配置。WeKnora 是默认后端：新建知识库不选后端时建在 WeKnora，页面上也默认选它。kb-service 的 ID 不带前缀，换默认后端不影响它已有的知识库；WeKnora 的 ID 以 `wk_` 开头，DA 知识管线（平台）以 `dap_` 开头，OJW-Knora 以 `ojw_` 开头。OJW 随平台启动，不可用时在知识库页提示。DA 知识管线（平台）标了 `optional: true`：没部署时不出现在页面上；部署后只要连上过一次，之后再断开就会在知识库页提示「暂不可用」。
- **跨后端**：知识库页新建知识库时可以选后端；「知识求索」页和 MCP 可以同时选不同后端的知识库，检索时 gateway 并行查询、按排名融合，某个后端失败时其余结果照常返回。
- **gateway 不读正文**：逐行查找、按标题取章节和锚点、分块上传都由各后端实现（统一接口集的 `grep`、`content.structure`、`uploads`），gateway 只转发、换算数据格式、合并多个后端的结果。
- **前端按能力显示**：每个知识库带 `backend` 和 `features`。不支持的页签（如 Wiki）、按钮（如取消、问题生成、导入网页）不显示；上传提示和可选文件类型取自后端声明；非 kb-service 后端的设置页按它的 `config_schema` 生成。

### WeKnora 后端（默认，profile `weknora`）

起一个独立的 WeKnora 实例，不接已在使用的 WeKnora 实例。`./kbsuite.sh up` 会一并启动并初始化它。如果要接入自己已有的 WeKnora（v0.9.x）并启用按终端用户的权限管理，见 [WeKnora 接入权限管理说明](../../service/weknora-adapter/docs/authz-integration.md)。镜像直接用 WeKnora 发布的 `wechatopenai/weknora-*`（`WEKNORA_VERSION` 指定标签，默认 `latest`），配置用镜像自带的那份，不读 WeKnora 源码。适配服务用到了较新的接口（按知识库授权的 API key、`/wiki-search`、取消解析），验证过的是 2026-09-24 构建的镜像（revision `3e8b0bf`）；换版本后先在测试环境跑一遍再上线。

```bash
./kbsuite.sh build-gateway    # gateway 和两个适配服务
./kbsuite.sh up-weknora       # 只启动或重新初始化 WeKnora（up 已包含）
```

初始化只通过 HTTP 完成（`weknora/bootstrap.py`）：注册一个管理员（`kbgw-owner@example.com`），建一把 full-access 的 API key，注册对话模型 `qwen-plus` 和向量模型 `text-embedding-v4`（1024 维），然后关闭自助注册。可以重复执行，已有的值会保留。重置了 WeKnora 的数据卷时，先删掉 `weknora.env` 再执行：里面的密码、API key、模型 id 和关闭注册的开关都属于旧实例。

初始化模型可以在 `weknora.env` 中独立配置（变量会显式传入 bootstrap 容器）：

| 用途 | 模型名 | 地址 | 密钥 | 提供方 | 维度 |
| --- | --- | --- | --- | --- | --- |
| 对话 | `WEKNORA_CHAT_MODEL`（默认 `qwen-plus`） | `WEKNORA_CHAT_BASE_URL` | `WEKNORA_CHAT_API_KEY` | `WEKNORA_CHAT_PROVIDER`（默认 `generic`） | — |
| 向量 | `WEKNORA_EMBED_MODEL`（默认 `text-embedding-v4`） | `WEKNORA_EMBED_BASE_URL` | `WEKNORA_EMBED_API_KEY` | `WEKNORA_EMBED_PROVIDER`（默认 `generic`） | `WEKNORA_EMBED_DIM`（默认 `1024`） |

地址、密钥分别独立判断：未设置或只含空白时，回退到 `secrets.env` 的 `KBS_LLM_BASE_URL`、`KBS_LLM_API_KEY`；地址去除前后空白和末尾 `/`。因此只配独立地址时，密钥仍可沿用公共配置。日志只记录模型类型、名称和来源变量名，不记录密钥。已有模型 ID 不会被初始化脚本覆盖；管理员可通过后端设置接口更换模型，保存前必须通过最小连通性校验。修改向量模型或维度后需另行重建已有索引。


适配方式（`service/weknora-adapter`）：
- 文档状态 `finalizing`（已可检索、摘要等还在生成）算作已完成；摘要取 WeKnora 文档的 `description`。
- L1 正文由文本分块按 `start_at`/`end_at` 拼回，去掉相邻分块的重叠部分；偏移对不上时用空行拼接。
- 粘贴文本以 `publish` 状态入库（WeKnora 默认是草稿，不会建索引）。
- 检索用 `/knowledge-search`；开了 Wiki 的知识库另外查 `/wiki-search`，结果追加在后面。
- 设置项只有分块大小、分块重叠和 Wiki 开关。WeKnora 的 PUT 接口改不了模型，所以模型固定为初始化时注册的那两个。

### DA 知识管线：平台知识服务（profile `da-platform`）

DeepAnalyze 平台的知识服务（`packages/service-knowledge`）对外提供 DA 的 `/api/knowledge/*`，经 `da-kb-adapter` 接成后端「DA 知识管线（平台）」，ID 前缀 `dap_`。平台代码原样同步在 agent-solution 的 `common/agents/deepanalyze-java/DeepAnalyze/` 下，所以只从 agent-solution 取源码。

```bash
./kbsuite.sh build-dap   # 平台知识服务镜像 + 它的数据库镜像，两者取自 agent-solution 的同一个提交
./kbsuite.sh up-dap
```

`build-dap` 导出平台源码后，按文件名顺序应用 `dap/patches/*.patch`，再构建知识服务。解析取消补丁的验证基线记录在 `dap/patches/BASE`；换用其他 `DA_SOLUTION_REF` 时仍会检查补丁，无法应用即终止构建，不会悄悄遗漏取消处理。补丁包含解析取消信号传递和确定性格式错误不重试，不修改原有图片、音频解析路线。

补丁工具的合成回归测试：`python -m pytest -q kb-suite/deploy/compose/dap/tests`（从仓库根运行，需要 Python、pytest 和 Git）。Swarm 补丁按 `swarm/patches/BASE` 导出并顺序应用后，在其 `jiuwenswarm/channels/web/frontend` 运行 `npm ci && npm run test:application-plugin-pages`，可验证 iframe 首次访问前预加载和切换菜单后保留同一文档；命令会自行生成测试用模块，生产插件发现只在测试构建中替换为空清单。

- **镜像**：`kb-suite/da-platform-knowledge` 用平台代码自带的 `deploy/knowledge-service.Dockerfile` 构建；`kb-suite/dap-postgres`（`dap/Dockerfile.postgres`）以 `pgvector/pgvector:0.8.7-pg17` 为底，加中文分词（scws + zhparser）和 agent-solution 的建表包（`common/agents/deepanalyze-java/deploy/postgres`）。拉不到 Docker Hub 时，用 `DAP_PG_BASE_IMAGE` 换成镜像站的同一镜像。两个镜像的标签里记着用的是 agent-solution 的哪个提交。
- **建表**：平台知识服务不建表。`up-dap` 在新库上执行数据库镜像里的建表包（`bootstrap-deepanalyze.sh`，42 张表，要求 pgvector 0.8.7）；库里已经有表时不动它。然后写入模型配置（`dap/providers.py`，对话 `qwen-plus`、向量 `text-embedding-v4`，可用 `DA_KB_CHAT_MODEL`、`DA_KB_EMBED_MODEL` 改），打开上传后自动解析（建表包初始写的是 `auto_process=false`，上传的文档会一直停在待处理），把中文分词切到 zhparser（`dap/zhparser.sql`），再起知识服务和适配服务、重建 gateway。
- **旧数据卷**：以前用 paradedb 数据库镜像（pgvector 0.8.4）、经 DA 原版镜像迁移建出来的 `dap-pg` 卷，和新的数据库镜像不配套；换用新镜像前先备份并删掉这个卷（`docker volume rm <项目>_dap-pg <项目>_dap-data`），知识库要重新导入。
- **MinerU**：pdf、docx、pptx 和 OCR 交给 MinerU（3.x、4.x 都可以）。MinerU 单独部署，`kbsuite.sh` 不构建也不启动它，地址在知识库页的「MinerU」设置里填（见下文「MinerU 设置」）。平台在没有配置时缺省用 MinerU 官方公共服务，文档会发往外网，所以这里缺省 `MINERU_ENABLED=false`。部署时也可以在 `$KBS_SECRETS_DIR/da-platform.env` 里写 `DAP_MINERU_ENABLED=true`、`DAP_MINERU_API_URL=<地址>`，并用 `DAP_EXTRA_FILE_TYPES=pdf,docx,pptx,doc,ppt` 告诉适配服务；页面上保存过设置后，以页面为准。`settings.mineru_config` 优先于这些变量：页面的设置就写在这里（带 `"source": "kb-suite"`），`up-dap` 只删别人写的那一行。
- **实体抽取**：缺省开（与平台部署缺省一致），每份文档要多调几次模型，耗时可能超过文档本身的解析；不需要时设 `DAP_ENTITY_EXTRACTION=off`。
- **中文全文检索**：建表包按默认分词建 `chinese` 配置，中文文本切不开，中文关键词查不到东西；`zhparser.sql` 把它切到 zhparser 并重算全文向量，可以重复执行，数据库镜像里没有 zhparser 时什么都不做。
- **比 DA 原版知识管线少的能力**：平台知识服务对下面这些接口回 501（本期未迁移），也没有 `/api/settings`。适配服务按探测结果声明能力，知识库页对这个后端不显示对应的按钮和设置。

  | 能力 | DA 原版接口 | 平台 |
  |---|---|---|
  | 重新生成摘要（单篇、全库补缺） | `POST /kbs/{kb}/documents/{doc}/regenerate-abstract`、`POST /kbs/{kb}/regenerate-abstracts` | 501 |
  | 文档导出（Markdown、JSON 等） | `GET /kbs/{kb}/documents/{doc}/export/{format}` | 501 |
  | 质量审计与报告 | `POST …/documents/{doc}/quality-audit`、`GET /kbs/{kb}/quality-report` | 501 |
  | 深度预处理（全局概览、跨页表格、图片核查） | `/kbs/{kb}/preprocess`、`/status`、`/cancel`、`/report` | 501 |
  | 后端设置（模型、解析策略、docling / MinerU / VLM、自动处理、解析优先级） | `/api/settings/*` | 没有；模型由 `up-dap` 写库，MinerU、语音转写、视频理解用知识库页的设置（MinerU 也可用 `DAP_MINERU_*`） |

  其余接口（检索、展开、Wiki、原文、媒体信息、锚点与结构视图、重新处理、重建向量、时间线、图谱、报告）两边都有。
- **能力**：9 项；导入网页、取消处理、Wiki、L2 不支持。

适配方式（`service/da-kb-adapter`）：
- L1 取 DA 的结构化正文页（`structure_md`）；没有时取 L2 全文，保证读取和逐行查找看到的是完整正文。L0 是 DA 的摘要页。
- 文档详情按 DA 的叫法显示：「摘要 L0」「结构 L1」「原始 L2」「预览」。「结构 L1」默认 Markdown，文档有 DocTags 页时可切到 DT；「原始 L2」优先显示解析器的原始 JSON，没有时显示全文并改名为「原始 L2 (Fulltext)」，超过 200 万字符截断；图片在预览下方显示「图像内容描述」和「OCR 提取文字」。预览支持 PDF、Word（docx）、PowerPoint（pptx，逐页）、Excel（xlsx、xls，每次 100 行 × 20 列）、CSV（每页 100 行，最多 5 万行）、HTML（隔离显示）、Markdown 和纯文本（每次 256 KB），CSV 和 HTML 超过 10 MB 时提示下载。
- DA 没有分块和单文档接口：分块由适配服务按段落切分 L1；查单个文档时按知识库列出文档后查找，并缓存文档所属的知识库；列表里的摘要按文档版本缓存。
- 粘贴文本转成 `.md` 文件上传；不支持导入网页和取消处理，这两项不声明。
- 检索用 `/api/knowledge/search`，DA 的锚点（`{docId}:{type}:{index}`）会加上 `dap_` 前缀。

### OJW-Knora 后端（profile `ojw`）

OJW-Knora 经 `ojw-knora-adapter` 接成后端「OJW-Knora」，ID 前缀 `ojw_`，随无参数启动或 `up` 自动启动。镜像从远程仓库 `https://gitcode.com/gcw_zLI99QHm/ojw-knora.git` 的 `dev` 分支构建，数据（SQLite 和文件）放在 `ojw-data` 卷里。

```bash
./kbsuite.sh                                                # 随平台启动 OJW，镜像缺失时自动拉取远程 dev 构建
./kbsuite.sh build-ojw                                       # 主动拉取远程 dev 并重建 OJW 和适配服务
./kbsuite.sh up-ojw                                          # 单独启动 OJW、适配服务并重建 gateway
```

启动会等待 OJW 服务和适配器健康后再重建知识网关，并在平台启动流程中重建 Swarm 容器以重新连接 MCP。单独执行 `up-ojw` 后，已运行的 Swarm 仍需执行 `docker restart kb-suite-swarm-1` 重新连接。已有镜像的普通启动复用本机版本，更新远程代码时先运行 `build-ojw`。

- **令牌**：OJW 的访问令牌 24 小时内过期。`ojw/entrypoint.sh` 第一次启动时执行 OJW 自己的 `init`（建组织、管理员和工作空间），之后每次启动和每隔 `OJW_TOKEN_ROTATE_S` 秒（缺省 6 小时）把新的管理员令牌写到 `ojw-token` 卷；适配服务只读挂载这个卷，令牌文件变了或被 OJW 拒绝（401）时重新读取。令牌不进环境变量、密钥文件和日志。
- **源码版本**：`sources.sh` 统一维护 `OJW_KNORA_URL`、`OJW_KNORA_BRANCH` 和可选的 `OJW_KNORA_REF`，环境变量优先于 `deploy.env`。缺省每次构建拉取远程 `dev` 最新提交，也可设置 `OJW_KNORA_REF` 固定提交。源码以提交快照导出到构建缓存，镜像的 `kb-suite.ojw-commit` 和 `org.opencontainers.image.revision` 标签记录完整提交号。
- **检索引擎**：缺省 `OJW_ENGINE=local`、`OJW_MODEL=off`（OJW 自带的本地哈希向量，不调用模型），可在 `deploy.env` 里换成 OJW 支持的其他取值。
- **身份**：本期整个后端用一个管理员身份访问 OJW；谁能看哪个知识库由 gateway 的可信层和知识库授权决定，不映射到 OJW 自己的用户和 ACL。

适配方式（`service/ojw-knora-adapter`）：
- 只列 `kind=document`、`state=active` 的知识库；新建知识库放进 `OJW_WORKSPACE_ID`，没设时放进管理员能管理的第一个工作空间。删除知识库走 OJW 的确认删除（确认名称 + `If-Match`），在 OJW 里后台完成。
- 文档状态取 OJW 处理任务的状态（`queued`、`received` 算待处理，`running` 算处理中）；没有任务但已有生效版本时算已完成。
- L1 是 OJW 当前生效版本的正文。OJW 不提供分块列表，分块由适配服务按该版本的分块配置（`chunk_size`、`chunk_overlap`）用 OJW 本地引擎的固定窗口规则还原，PDF 的页码取自 OJW 的版面数据。换用不按固定窗口切分的 OJW 引擎时，分块序号和 OJW 实际分块可能不一致，检索和出处不受影响。
- 检索用 OJW 的 `/v1/search`（每次最多 30 个知识库，超过时分批）。锚点是 `{docId}:ev:{OJW 证据 ID}`，证据定位（`evidence`）取 OJW 的 `/v1/evidence/{id}/source`，带出处所在的页码、文档版本（`version_id`）和是否已是历史版本（`historical`）。
- 上传走 OJW 的上传会话（建会话、传内容、完成，都带 `Idempotency-Key`），单个文件最大 20MB；原件按上传时 OJW 返回的 artifact 读取，没有记录时从该文档一个分块的证据里找。粘贴文本以 `.md` 入库。
- 文件夹用 OJW 自己的文件夹：上传时按 `folder_path` 逐级找同名文件夹，缺的新建（同一知识库的新建串行，并发上传不会建出重名文件夹）。OJW 的上传会话不收文件夹，文件先落在根目录，完成后用 OJW 的批量移动（`document-batches`，`operation=move`）放进去；移动失败时删掉这篇文档并报错，不会留在根目录。OJW 在处理开始时绑定文档的访问策略，移动会改变它，所以这次处理会以 `SOURCE_POLICY_CHANGED` 失败：适配服务把这类文档记在 `/data/requeue.json`，每 `OJW_REQUEUE_INTERVAL_S` 秒（缺省 2）看一次，失败后用 OJW 的任务重试（`/v1/jobs/{id}/retry`）再处理一遍，等待期间文档显示为待处理。「重新处理」对还没处理成功过的文档同样走任务重试（OJW 的重建只接受已发布的版本）。粘贴文本直接带 `folder_id` 入库。文件夹列表和计数按文档算，删除文件夹删的是其中的文档，OJW 里的空文件夹留着、不再显示。
- 不支持：导入网页、取消处理、Wiki、AI 问题生成、L2。OJW 的 Wiki 是按主题选资料、由模型起草、人工审核发布的团队 Wiki，不是入库时自动生成，本期没有接；本部署的 `OJW_MODEL=off` 也不能起草。

### 在旁边起一套测试环境

`KBS_PROJECT` 和各个端口变量可以让第二套环境与线上的 5199 并存，镜像用另外的标签以免覆盖：

```bash
export KBS_PROJECT=kbgw-test KBS_SECRETS_DIR=~/.config/kbgw-test   # secrets.env 从线上那份复制
export KBS_TAG=gwtest KBGW_TAG=gwtest
export KBS_API_PORT=5288 KBS_EDGE_PORT=5289 KBGW_PORT=5285 DA_ENGINE_PORT=5287 LF_ENGINE_PORT=5286
# 只构建带 gwtest 标签的镜像。不要跑 build：swarm 的镜像两边共用，会被覆盖
./kbsuite.sh build-kbs && ./kbsuite.sh build-gateway
./kbsuite.sh up
./kbsuite.sh down    # 结束后清掉（卷用 docker volume rm 删除）
```

## 知识库增强（问题生成、检索后处理、Wiki）

设计见 `docs/第二期-问答增强与Wiki-2026-10-27.md`。都在知识库「设置」里按库开关，默认只开摘要和检索后处理：

- **AI 问题生成**：每个分块生成几个问题，问题单独建向量和 BM25 索引，命中后返回原分块。
- **检索后处理**：重排阈值（含降级和兜底）、复合打分、MMR、相邻分块合并、短片段补上下文或父子分块、跨文档去重、查询扩展。
- **Wiki**：每篇文档一个摘要页，实体和概念各一页，多篇文档合并到同一页，页面之间用 `[[slug|名称]]` 链接；「Wiki」页签可以浏览、编辑、看图谱、重建。同一知识库的 Wiki 任务串行执行，7 篇文档约 9 分钟。
- **知识库描述**：汇总文档摘要生成，可以一键用作说明。
- **上传选项**：上传时可以覆盖分块、解析引擎、摘要、问题、Wiki 开关。

接口：Swarm 主 agent 的 MCP 新增 `search_wiki`、`read_wiki_page`，`search_knowledge` 会带上 Wiki 页面；DA 的 `kb_search` 支持 `pageTypes`（`entity`/`concept`/`overview`）、`linkedFrom` 和按 `relevance` 比较的 `minScore`，`wiki_browse` 能列出和读取 Wiki 页面（`pageId` 以 `wiki:` 开头）。

设置保存后只对新文档生效；已有文档到「设置 → 应用到已有文档」里批量重跑。

## kb-service 的解析服务

kb-service 直接用 WeKnora 发布的 docreader 镜像（`wechatopenai/weknora-docreader`，与 WeKnora 后端用的是同一个）。WeKnora v0.8.3 起发布的镜像解析时会返回原文定位：PDF 命中带页码和 bbox，Excel 命中带 sheet 和行号。Word 仍然没有定位，因为 WeKnora 只给 PDF 和 Excel 输出定位。比 v0.8.3 更早的镜像没有原文定位。

## DA-java

`da/build.sh` 按 DA 的 `deploy-dev` 手册构建：

1. 从远端仓库取三个仓（见上文「源码」）：agent-core-java 和 agent-runtime-java 取 `develop`，agent-solution 取 `common`，各取分支的最新提交，导出后构建。
2. 用 Maven 依次安装 core、runtime、agent-solution 父 POM、core-ext、runtime-ext，最后打 DA 包。
   - 所有模块的编译目标都是 Java 17，所以用 `maven:3.9-eclipse-temurin-17` 构建。
   - Maven 依赖走华为云镜像，本地仓库缓存在 docker 卷 `kbs-m2`。
3. 用 `da/Dockerfile` 打镜像。它和 DA 的 `deploy-dev/Dockerfile` 一样，只是把 JRE 基础镜像做成了参数。部署机上拉 `eclipse-temurin:21` 很慢，所以设了 `DA_JRE_IMAGE=eclipse-temurin:17-jre`。
4. 用 `da/make_kb_spec.py` 从这次构建的 agent-solution 里取出 5 个知识库工具的契约（`common/agents/deepanalyze-java/DeepAnalyze/openapi/`，引擎编译时也从这里取）（`kb_search`、`expand`、`doc_grep`、`wiki_browse`、`reprocess_document`），生成 `da/build/knowledge-service.json`。

这次构建用的三仓提交号记录在镜像标签 `kb-suite.da-baseline` 里；`DA_CORE_REF` / `DA_RUNTIME_REF` / `DA_SOLUTION_REF` 可以锁定提交号重建。`DA_IMAGE_TAG=<标签>` 把第二个标签从 `:current` 换成别的，测试栈在 `deploy.env` 里写 `DA_TAG=<标签>` 先试，不影响按 `:current` 部署的环境。DA 的源码不打本地补丁：问题修在 agent-solution 里。

**DA 怎么接 kb-service**：通过 Spring 的附加配置 `da/kbs-tools.yml`（`SPRING_CONFIG_ADDITIONAL_LOCATION`）重定义 `deepanalyze.tool-services`。其中 `base_url` 指向 kb-api，描述文件用上面生成的那份，`auth-headers` 里带 `KBS_DA_KEY`。DA 的 jar 和源码都不改。

**文件与命令工具**：kb-suite 不部署 jiuwenbox 沙箱，compose 给 da-engine 设了 `OPENJIUWEN_SERVICE_EXTERNAL_SANDBOX_ENABLED=false`，和 DA-java 自己的参考部署一样：`write_file`、`edit_file`、`bash` 等在引擎容器的会话工作区（`/app/data/sessions/<会话>`）里执行，镜像自带 bash、Python 和 pandas。不设时引擎按沙箱模式启动，把这些工具都发给 `jiuwenbox-service:8321`，每次都失败（报错 `file system operation execution error`，原因为空）。本地模式没有沙箱的隔离：路径越出会话目录由 DA 的工作区守卫拒绝，命令首词要在白名单里，`bash` 每次都要用户确认。启动日志里 `da sysOperation configured mode=LOCAL` 即生效。

**调用方式**：DA 的 `/api/agents/**` 要带三个请求头：`X-Engine-Secret`（取 `DA_ENGINE_SECRET`）、`X-Da-Tenant-Id: default`、`X-Da-Session-Id`；知识库范围放在请求体的 `scope.kbIds`。验证脚本：`python3 da/smoke.py "<问题>" [--tools kb_search]`，会打印工具调用和最终回答。

**一个坑**：Java 的 HttpClient 发出的 POST 会带 `Upgrade: h2c` 请求头，uvicorn 默认的 httptools 实现会在协议层直接回 400。所以 kb-api 改用 `--http h11` 启动。

## Swarm 侧的配置（只用 Swarm 文档里的配置项和它对外的接口）

启动前，`swarm/configure_swarm.py` 只写 Swarm 文档里列出的用户配置：

- 首次启动跑 `jiuwenswarm-init`。
- 模型配置写进 `~/.jiuwenswarm/config/.env`。Swarm 加载 `.env` 时会覆盖环境变量，所以只设容器环境变量不生效。
- 清掉旧版本写进 `config.yaml` 的条目（一个 Web 端不读的 MCP 配置）。

插件按文档的方式放进用户插件目录：compose 把 kb-manager、da-analyst 两个目录只读挂进去，前端重新构建后刷新页面就生效，不用复制。不同版本的 Swarm 用户插件目录不同（`~/.jiuwenswarm/application_plugins/` 或 `~/.jiuwenswarm/domain/application_plugins/`），所以两处都挂。

启动后，`swarm/provision_swarm.py` 在后台等服务就绪，再用 Web 界面用的同一套接口完成登记（每一步都可以重复执行，失败只记日志）：

- 关掉首次打开时的模型配置向导（`config.set setup_guide_enabled=false`，和向导自己的关闭按钮同一个调用）：模型已由部署配好。
- 知识库 MCP：`mcp.register_custom` 登记成自定义连接器 `kb-service`，`mcp.save_credentials` 把密钥存进 Swarm 的凭据库，`mcp.connect` 探活通过后才算已连接。
- 「知识库问答」专家（id `kb-qa`，绑定 `kb-service` 连接器）：`agent_templates.create`（已存在时 `.update`），再 `agent_templates.install`。
- 镜像里的 provider wheel（deepanalyze、loopforest）：走设置页的上传接口 `POST /file-api/external-cli/custom-agents` 装成自定义 agent，再用 `config.set external_cli_agent_<name>_enabled=true` 打开开关，团队 leader 就能 `spawn_teammate` 它们。

登记结果在容器日志里，以 `[provision]` 开头。

**怎么在对话里用知识库**：

- **推荐**：在输入框点「+ → 专家 → 知识库问答」，kb-service 会自动挂上，不用再开连接器。
- **普通会话**：点「+ → 扩展 → 连接器」，手动打开 kb-service。

## 知识求索页（DA 作为 harness provider）

`harness/da-harness/` 是一个 openJiuwen HarnessProtocol 1.0 的 provider 包（`deepanalyze-harness`），把远端 DA-java 包成标准 harness：

- 一次 `send` 对应 DA 的一次 `run-stream`。文字、思考、工具调用、用量都映射成协议事件。
- DA 的 `ask_user` 映射成宿主的 `UserInputRequest` 或 `ToolApprovalRequest`，回答后调 `/answer` 续跑。
- `abort` 对应 `/cancel`，steer 对应 `/inject`。
- 断流时带 `Last-Event-ID` 重连；会话靠 checkpoint 恢复，checkpoint 里不含密钥。
- 包里声明了入口点 `openjiuwen.harness_providers: deepanalyze`，留给支持第三方 provider 的新版宿主用。

DA 有两种用法。

**「知识求索」页**（0.2.7 和开发版都有）：da-analyst 插件当宿主。

- 插件后端给每个对话起一个 `DeepAnalyzeHarness`，把 harness 事件转成简化的 JSON 推给页面；
- DA 的提问在消息中作答。待审批卡片显示在输入框上方，处理结果按请求发起的位置显示在当轮分析过程中。
- DeepAnalyze 输入框下方的 `Bypass permission` 默认关闭。打开当前会话的浏览器可在二次确认后启用，后续由该操作者发起的工具审批会自动允许。已挂起的审批仍需手动处理。刷新后接回同一运行中的会话会恢复开关状态，新建对话或重启会话后默认关闭。
- 页面支持多选知识库（一个都不选等于全部）、停止、执行中补充指令、新对话。
- **对话不随页面断开而停止**：在左侧导航切到别的页面会重建 iframe、断开插件 WS，正在跑的分析照常跑完；切回来时页面按会话 id 重新接上，补齐期间的输出。没人看着、也没在跑的对话 10 分钟后才停掉 harness。
- **历史对话**：页面左栏列出最近 50 个对话，可以打开、继续追问或删除。插件后端把每个对话的转录（用户输入加上页面用到的事件，流式输出合并成整段）存在 `~/.jiuwenswarm/da-analyst/history/<会话 id>.json`（`DA_ANALYST_HISTORY_DIR` 可改），在 swarm 的工作区卷里，重启不丢。打开一个已经停掉的对话时，用同一个会话 id 起新的 harness；DA 的会话 id 由它推出，所以只要 DA 还留着上下文，追问就能接上。Swarm 重启时正在跑的那一轮会显示为「已中断」。

插件后端的单元测试（在 Swarm 镜像里跑，需要镜像里的 jiuwenswarm 和 openjiuwen）：

```bash
docker run --rm --entrypoint sh -v "$PWD/swarm-kb-plugin:/src:ro" kb-suite/swarm:0.2.8 -c \
  "pip install -q pytest pytest-asyncio && cd /tmp && python -m pytest -q -p no:cacheprovider -o asyncio_mode=auto /src/tests"
```

**切换插件页**：Swarm 每次切到插件页都会重建 iframe，并且对插件资源回 `Cache-Control: no-cache`、不认条件请求，于是每次都整份重下未压缩的 JS（两个插件页各三百多 KB）。远程访问链路只有几百 KB/s 时，切一次要白屏 1 到 2 秒。edge 给响应加 gzip（插件 JS 压到约 1/3），并让带内容哈希的插件资源长缓存；入口 html 仍每次回源，所以重新构建插件后能拿到新文件名。插件 html 里还有一小段内联脚本，在主题同步前先沿用 Swarm 页面的背景色，避免闪白。回到直连 Swarm：删掉 compose 里的 `edge` 服务，把 swarm 的端口恢复成 `5199:5173`。

**集群模式的团队成员**（开发版）：openJiuwen 团队把 `cli_agent=deepanalyze` 的成员交给这个 provider，provider 接收团队传来的通用配置，DA 相关设置从环境变量读取。

- 用法：输入框切到「集群模式」，让 leader 调 `spawn_teammate` 时填 `cli_agent` 为 `deepanalyze`。leader 不会自己把「deepanalyze」和这个参数对上，要么在需求里写明，要么它会改用专家。
- 团队工具：团队给成员的是本地 stdio 的 `openjiuwen-team-mcp`。DA 在另一个容器里用不了它，所以 provider 在 Swarm 容器里起这个进程，用 streamable HTTP 转出去（`http://swarm:<随机端口>/<随机令牌>/...`，只在 compose 网络内可达），再通过 `runtimeConfig.mcpServers` 交给 DA。DA 看到的工具名是 `mcp_openjiuwen-team_send_message` 这样的形式。
  - DA 调工具前会往参数里加 `__da_session`、`__da_tenant`，再按工具的 schema 校验，团队工具不允许多余字段，校验过不去。所以桥接把 schema 放宽，转发前再去掉这两个字段。
  - DA 的默认权限策略（`tiered_policy:defaults.*`）对每个 MCP 工具都要确认。宿主自己挂进来的工具由 provider 直接批准，代价是每次调用多一轮「中断、续跑」，大约 3 秒。
  - 桥接对 GET 回 405，不开服务端推送的长连接。
- 角色提示：DA 的接口没有 system prompt，团队给成员的角色说明会拼在新会话第一轮输入的前面，后面再附一段说明，告诉 DA 写出的文件团队看不到、结果要写进消息正文。
- 知识库范围：DA 没有知识库范围时会隐藏知识库工具。团队成员没有选库这一步，所以 provider 每轮开始前读 kb-service 的 `/v1/kbs`（用只读的 `KBS_MCP_KEY`），把租户下全部知识库作为范围。
- 提问和审批：团队宿主不提供提问和审批通道，DA 的提问按「无法询问，请继续」作答；除了上面说的宿主工具，其余审批一律拒绝（DA 只认「允许」等批准词，其他回答都按拒绝处理）。

实测（10-26）：leader 起了 DA 队友，DA 检索知识库后用 `send_message` 把结果发给 leader，leader 被唤醒后整理成表格回复用户。

需要的环境变量（compose 已配好）：`DA_BASE_URL`、`DA_TENANT_ID`、`DA_KB_CATALOG_URL`、`DA_KB_CATALOG_KEY_ENV`、`DA_MCP_BRIDGE_HOST`，以及 `secrets.env` 里的 `DA_ENGINE_SECRET`。

测试：

- `harness/da-harness/tests` 是单元测试，用 `httpx.MockTransport` 模拟 DA。团队成员相关的用例里，MCP 桥接起的是真实的 stdio MCP 进程，走 streamable HTTP 调用。
- `harness/da-harness/e2e/run_contract.sh` 拿 agent-core 自带的 harness 契约用例跑真实 DA，需要 da-engine 在运行。默认用 0.2.7 镜像和 v0.1.19 的用例；开发版用 `SWARM_IMAGE=kb-suite/swarm:dev AGENT_CORE_REF=<develop 锁定的 agent-core 提交>`。

## Loop Forest（第二个分析引擎）

agent-solution 里的 `loop-forest` 是一个 Java 库：在 agent-core 的 ReActAgent 外面加一套「循环纪律」rail，包括目标重锚、否决、分叉与收敛、预算、token 上限、完成校验、续跑。它本身不是服务，所以 kb-suite 加了两样东西：

- **`service/lf-service/`（Java 服务）**：用 JDK 自带的 HTTP server 提供 DA `/api/agents` 的兼容子集，包括 `run-stream`（SSE）、`stream/{taskId}`（按 Last-Event-ID 重放）、`status`、`cancel`、`inject`。请求头、事件名和错误码（`ENGINE_BUSY`）都和 DA 一致。
  - 每次运行照 `LoopForestAgent` 的配方装配：ReActAgent 加上 `LoopForestSuite`（分叉、token 上限、预算）。区别是在服务里自己装配，这样才能流式输出、注入系统提示、挂 MCP、取消和补充指令。
  - 知识库工具用 kb-service 的 MCP，请求里的 `scope.kbIds` 通过 `X-KB-Scope` 请求头强制限定（kb-service 的 MCP 支持这个头，交集为空时直接拒绝）。请求里的 `runtimeConfig.mcpServers`（团队工具）同样挂上。每次运行的注册在结束时注销。
  - 分叉：模型调用分叉工具时，服务用同一个模型和同一套知识库工具起一个子 agent 去完成子目标（最多 `LF_FORK_MAX_ITERATIONS` 轮），把结论返回给主循环。
  - 多轮：服务按会话保存最近 `LF_HISTORY_TURNS` 轮问答，拼进下一轮的输入。
  - 取消：标记后，任务在下一次模型调用前收尾；补充指令推进 Loop Forest 的 steering 队列。
  - Loop Forest 不会向用户提问，`/answer` 返回 404。
  - **同一时刻只跑一个任务**：Loop Forest 的工具（分叉工具）用固定 id 注册在进程全局，并发运行会冲突。其他请求收到 `ENGINE_BUSY`，provider 会自动重试，最多等 180 秒。
- **`harness/lf-harness/`（provider，入口点名 `loopforest`）**：直接复用 `deepanalyze-harness` 的实现，只换了 card（不声明提问和审批）、引擎名和变量前缀 `LF_`。wheel 里带一份同版本的 `deepanalyze_harness`。

**构建**：`./kbsuite.sh build-lf`，需要先跑过 `build-da`（core、runtime、react-rails 要已经在 `kbs-m2` 里）。脚本按 `LF_SOLUTION_REF`（默认同 `DA_SOLUTION_REF`）导出 agent-solution 的 loop-forest 模块，装进本地 Maven 仓库，再打出 `lf-service.jar`（含单测）和镜像。

**配置**（`lf-engine` 容器）：
- 密钥、模型、kb-service 密钥默认取 `DA_ENGINE_SECRET`、`KBS_LLM_BASE_URL`、`KBS_LLM_API_KEY`、`KBS_MCP_KEY`；也可以分别用 `LF_ENGINE_SECRET`、`LF_MODEL_BASE_URL`、`LF_MODEL_API_KEY`、`LF_KB_MCP_KEY` 覆盖。
- 可调项：`LF_MODEL_NAME`（qwen-plus）、`LF_TEMPERATURE`（0.7）、`LF_MAX_TOKENS`（8000）、`LF_MAX_ITERATIONS`（36）、`LF_FORK_ENABLED`（true）、`LF_FORK_MAX_ITERATIONS`（12）、`LF_CONTEXT_BUDGET`（true）、`LF_GOVERNOR_CAP_TOKENS`（200000）、`LF_HISTORY_TURNS`（6）、`LF_SYSTEM_PROMPT`。

**在 Swarm 里怎么用**：
- 「知识求索」页右上角可以切换引擎（DeepAnalyze / Loop Forest），每个引擎各自保留会话。
- 集群模式下让 leader 用 `spawn_teammate` 时把 `cli_agent` 填成 `loopforest`。Swarm 侧的变量是 `LF_BASE_URL`、`LF_ENGINE_SECRET`、`LF_TENANT_ID`、`LF_KB_CATALOG_URL`、`LF_KB_CATALOG_KEY_ENV`、`LF_MCP_BRIDGE_HOST`，compose 已经配好。

## MinerU 设置（知识库页）

知识库页左栏标题旁的设置按钮（「＋」左边）打开「解析组件」弹框，左上角切换 **MinerU**、**语音转写**、**视频理解** 三项，各自保存。语音转写和视频理解见下一节。

MinerU 单独部署（mineru-api 3.x，建议 3.4.5），`kbsuite.sh` 不构建也不启动它。部署好以后，在知识库页左栏标题旁的「MinerU」里填写访问地址、测试连通性、选解析模式（Pipeline / Hybrid / VLM），保存后对所有知识后端生效，不用重新部署：

- 设置保存在 kb-gateway 的数据卷 `kb-gateway-state` 里，gateway 交给每个后端（契约 9.9）。后端重启、或者 `up-dap` 重建平台知识服务以后，gateway 会再交一次。
- kb-service 将设置存进数据库，worker 解析图片和扫描版 PDF 时读取当前设置。
- WeKnora 适配器直接把上传的图片交给 MinerU 识字，再把正文交给 WeKnora 索引。PDF 和 Office 文件继续使用 WeKnora 租户的解析引擎配置和文档知识库的 MinerU 规则。
- DA 知识管线（平台）：适配服务把设置写进平台数据库的 `settings.mineru_config`，平台每次解析前都会读。
- 连通性测试由每个后端从自己的网络去访问 MinerU 的 `/health`，结果按后端分别列出。
- 选解析模式时页面会校验这台 MinerU 能不能跑这个模式：mineru-api 不报告自己有哪些模型、有没有 GPU，gateway 就用这个模式实际解析一页合成 PDF（最多等 90 秒）。缺少视觉大模型权重时 Hybrid、VLM 会标「不可用」并说明原因，这样的模式不能保存；能跑但一页就很久（多半没有 GPU / NPU）时标「很慢」，仍可保存。
- 启用开关、连通性测试结果和三种模式的校验结果都保存在 gateway 里（按 MinerU 地址），下次打开直接显示，不会自动重测；MinerU 的部署变了，点「测试连通性」或「重新校验」再测。还没保存过设置时，启用开关默认关闭。

地址怎么填：

- MinerU 和 WorkSwarm 在同一台机器上：填 `http://host.docker.internal:<端口>`。不要填 `127.0.0.1` 或 `localhost`，它们在容器里指的是服务自己，页面会直接拒绝。Linux 上 MinerU 的端口要绑定在 docker0 能访问到的地址上（例如所有网卡，再用防火墙挡住外部访问），只绑定 `127.0.0.1` 时容器里访问不到。
- MinerU 在别的机器上：填那台机器的地址。WeKnora 出于 SSRF 防护会拒绝内网地址，默认只放行 `host.docker.internal`；别的内网 MinerU 要在 `deploy.env` 里写 `KBS_MINERU_SSRF_ALLOW=<主机名、*.域名或网段，逗号分隔>`（写了就不再包含 `host.docker.internal`，需要时一起写上），再执行 `./kbsuite.sh up`。WeKnora 适配服务会拒绝用户导入指向这些地址的网址。

首次保存前，kb-service 和 WeKnora 适配器使用部署时的 `KBS_MINERU_*`，平台知识管线使用 `DAP_MINERU_*`。

## 语音转写与视频理解设置（知识库页）

在知识库页的「解析组件」里配置语音转写和视频理解。kb-service、WeKnora 和 DA 知识管线（平台）共用页面保存的设置，上传菜单随开关更新。

- **语音转写**：音频文件（mp3、wav、flac、aac、ogg、m4a、wma）和视频音轨转成文字。填 OpenAI 兼容的转写服务地址（如 Whisper 兼容服务的 `/v1`）和模型名；模型名含 `qwen-audio` 时按 Qwen-Audio 调用。开启后适配服务才声明音频和视频文件类型。
- **视频理解**：支持图片输入的 OpenAI 兼容视觉模型会描述视频（mp4、avi、mov、mkv、webm、flv、wmv）的关键帧。单独开启它可以解析无声视频。两项都开启时，kb-service 和 WeKnora 把画面描述和音轨转写合进同一篇正文。抽帧所需的 FFmpeg 随镜像安装。
- 地址留空时沿用各后端部署的主模型地址和密钥。kb-service 使用 `KBS_LLM_BASE_URL` 和 `KBS_LLM_API_KEY`。WeKnora 适配器优先使用 `weknora.env` 的 `WEKNORA_CHAT_BASE_URL` 和 `WEKNORA_CHAT_API_KEY`，未设置或空字符串时分别回退到 `secrets.env` 的 `KBS_LLM_BASE_URL` 和 `KBS_LLM_API_KEY`（Compose 回退不把仅含空白的值当作空，请留空或删除变量）。解析组件自身的显式配置仍优先。保存后的密钥显示为掩码。
- kb-gateway 保存设置，并在后端恢复连接时重新下发。kb-service 的 API 和 worker 通过数据库共享设置。WeKnora 适配器在挂载到 `/data` 的数据卷里保存设置和上传原件，WeKnora 索引解析后的 Markdown。DA 适配服务将设置写进平台数据库的 `settings.providers` 和 `module_states`。
- 「测试」会让每个后端从自己的网络调用所选模型。语音转写发送 1 秒静音，Whisper 使用 `/audio/transcriptions`，Qwen-Audio 使用支持音频输入的对话接口。视频理解向 `/chat/completions` 发送一张小图。打开弹框时的连通状态只检查模型列表接口。
- 每个后端在上传菜单显示自己的文件大小上限。DA 后端默认单文件 500 MB，可通过 `DAP_MAX_FILE_MB` 调整。转写服务自身的请求大小限制也适用。
- 首次保存前，kb-service 和 WeKnora 适配器沿用部署的 `KBS_ASR_*`，视频理解默认关闭。

## 登录与可信层（KBS_TRUST_MODE=on）

默认关闭。关闭时本节的一切都不生效，行为和以前一样。

**解决什么**：默认部署的入口不认人。插件、Swarm 的知识库连接器和 DA 调知识网关时，都只带一把服务密钥，网关分不出是谁在查，所有人看到同样的知识库和知识求索历史。打开以后：

- 进入口要先登录。登录服务 kb-auth 给每个请求签一张 5 分钟的身份断言，Swarm 只认验过签名的断言。
- Swarm（打了补丁的开发版）替登录用户给插件和三方 agent 签委托令牌：写明替谁办事、谁在办、能做什么，10 分钟有效。
- 知识网关验令牌，按知识库授权。新建的库只有主人能看；主人可以共享给用户或用户组（查看、编辑、管理三档），也可以设成本租户全员可看。
- 知识求索的历史和推送的文件按人分开（`history/<用户>/`、`files/<用户>/`）。
- DA 和 Loop Forest 每轮开始前把自己的会话绑到用户，网关按这个用户回答 DA 的工具调用。

各方怎么对接，见契约 `kb-suite/contracts/swarm-trust/v1/`。

**怎么开**：

1. 构建镜像：
   - kb-auth：`./kbsuite.sh build-auth`（`build` 也会构建它）。
   - 账号服务 ks-auth：`./kbsuite.sh build-onto-upstream ks-auth`。
   - Swarm 用打了补丁的开发版：`./kbsuite.sh build-swarm-dev`，并设 `SWARM_TAG=dev`。发布版没有这些补丁，脚本会拒绝启动。
2. 在 `deploy.env` 写 `KBS_TRUST_MODE=on`，然后 `./kbsuite.sh up`。脚本会生成 ks-auth 的管理令牌（`onto.env` 里的 `KSAUTH_ADMIN_TOKEN`），先启动 ks-auth，再启动 kb-auth。
   - **首次初始化管理员**：默认不再自动生成 `KSAUTH_ADMIN_PASSWORD`。首次部署还没有任何账号时，`./kbsuite.sh up` 会在终端打印初始化指引，打开浏览器访问入口（自动跳到 `/auth/setup`）即可在页面上创建首个管理员账号，完成后只能执行一次；也可以在终端运行 `./kbsuite.sh add-user <用户名> admin` 创建。如果需要无人值守部署，仍可在 `onto.env` 里手动写入 `KSAUTH_ADMIN_PASSWORD`，ks-auth 首次启动时会用它自动建好 `admin` 账号。
3. 管理用户：
   - 命令行加用户：`./kbsuite.sh add-user <用户名> [user|admin] [邮箱]`（角色默认 `user`，邮箱可选）。脚本会提示输入密码（不回显），经 ks-auth 管理接口创建或更新账号；不要把明文密码写进任何文件或命令行。
   - 网页管理用户：管理员登录后，可点击工作台左侧栏左下角账号菜单里的「权限控制面」，进入 `/admin/authz/` 的「用户管理」页面增删改账号、调整角色或重置密码。
4. **自助注册开关（`KBS_ENABLE_REGISTRATION`）**：
   - 默认值为 `true`（开放自助注册），可通过环境变量或在 `deploy.env` 中配置 `KBS_ENABLE_REGISTRATION=true|false` 控制（映射到 ks-auth 的 `AUTH_ENABLE_REGISTRATION`）。
   - 开启时，登录页（`/auth/login`）底部显示「注册新账号」入口，访问 `/auth/register` 可自行创建普通用户账号，邮箱为选填项。
   - 面向公网或需要关闭自主注册的环境，在 `deploy.env` 中设置 `KBS_ENABLE_REGISTRATION=false` 并重新执行 `./kbsuite.sh up` 后，登录页会隐藏注册入口，`/auth/register` 也会返回未开启提示。

kb-auth 不存用户表，只做三件事：显示登录页；把用户名和密码交给 ks-auth（`POST /token`）检查，角色以 ks-auth 的 `/userinfo` 为准；登录后给每个请求签身份断言。断言里的字段这样来：

| 字段 | 取值 |
|---|---|
| `sub`、`name` | ks-auth 的用户名。权限服务 authz 里的平台用户也按这个用户名登记，所以 Swarm 委托令牌里的用户和 authz 判定的用户是同一个 |
| `tenant` | 部署的 `DA_TENANT_ID`（默认 `default`），所有用户相同。ks-auth 没有租户 |
| `groups` | 空。按组授权由知识后端（如 WeKnora）的成员关系经 authz 完成 |
| `roles` | ks-auth 的 `admin` 得到 `kb-admin` 和 `swarm-admin`；普通用户没有角色 |

| 角色 | 能做什么 |
|---|---|
| `kb-admin` | 管理本租户的全部知识库，包括登录前建的库；可以给库换主人；改 MinerU 等部署级设置 |
| `swarm-admin` | 在 Swarm 里启用、停用参与者（插件、三方 agent、连接器），查看全部用量和审计 |

登录后的账号操作都在入口内完成：工作台左侧栏左下角显示当前账号和角色徽章，点开菜单可以进入修改密码页（`/auth/password`）、退出登录，管理员还能直接打开同源的权限控制面（`/admin/authz/`）。如果某个账号（例如通过 `KSAUTH_ADMIN_PASSWORD` 预置的 `admin`）被标记为首次登录需要改密，登录页会直接给出前往 `/auth/password` 的入口。

**登录前建的知识库**：它们没有共享记录，归 `DA_TENANT_ID`（默认 `default`）这个租户。本租户的人都能看，只有 `kb-admin` 能改。要让以前的库继续可见，用户的 `tenant` 写成同一个值。

**各部分怎么变**（kbsuite.sh 按 `KBS_TRUST_MODE` 设好，不用手改）：

- **edge**：换成 `edge/nginx.trust.conf`。
  - 每个请求先问 kb-auth。没登录时，浏览器打开页面会跳到 `/auth/login`（系统尚未初始化管理员时会跳到 `/auth/setup`），接口和 WebSocket 回 401。
  - `/admin/authz/` 挂载在同一入口（5199）下，复用当前登录态并将验签后的 `X-Identity-Assertion` 转发给 `authz-admin`（非管理员返回 403）；独立端口 `5200` 仍保留作为备用直连入口。
  - 客户端自己带的 `X-Identity-Assertion`、`X-User-Id`、`X-Swarm-Principal`、`X-Swarm-Ticket` 一律被覆盖。
  - Swarm 只给部署网络内部用的 `/trust/v1/token`、`/trust/v1/llm`、`/trust/v1/mcp`、`/trust/v1/audit` 对外回 404。
- **kb-auth**（profile `trust`）：签名密钥和会话密钥在卷 `kb-auth-state`，首次启动时生成。cookie 默认不带 Secure，因为默认入口是本机 http；入口前面有 https 时设 `KBS_SECURE_COOKIE=true`。cookie 里带着 ks-auth 发的刷新令牌，kb-auth 每 60 秒用它向 ks-auth 确认一次用户还在、密码没改过。
- **ks-auth**（profile `trust` 和 `onto`）：数据在卷 `ks-auth-data`。只开 trust、不开 onto 时也会启动。
- **swarm**：`JIUWENSWARM_TRUST_*`，含义写在 compose.yaml 里。
- **kb-gateway**：`KBGW_TRUST_MODE=required`，从 Swarm 的 `/.well-known/jwks.json` 取公钥。插件、MCP、DA 三把密钥的调用不带用户时一律拒绝。共享记录和判定日志在卷 `kb-gateway-state`（`access.db`、`audit.jsonl`）。

**和权限服务 authz 一起用**：后端清单里标了 `authz: true` 的后端（例如 WeKnora），在网关 `KBGW_AUTHZ_MODE=enforce` 时由 authz 判定，不再看网关自己的共享记录：

- 网关验完委托令牌，把其中的用户名交给 authz 判定；DA 按会话绑定找到的用户也一样。
- 令牌的 `scope` 仍然限制能做什么，例如只有 `kb:read` 的参与者不能写，即使用户在 authz 里有写权限。
- 这些库的共享在后端界面或权限控制面 authz-admin（`/admin/authz/` 或独立端口 `5200`）里改，`PUT /v1/kbs/{kb_id}/access` 返回 409；`GET /v1/kbs` 给这些库标 `access.managed_by=authz`。
- 新用户完成初始化、自助注册或在「用户管理」页面增删改用户后，kb-auth 和 authz-admin 会立即触发 `ks-authz` 的平台用户同步（`POST /admin/v1/sync/platform-users`），权限控制面里也提供手动刷新按钮；原有的每 30 秒定时同步继续保留，用于定期补齐。
- 网关把委托令牌里的追踪编号（`trace`）和替用户办事的参与者（`act.sub`）一起写进 authz 的访问记录，可以在 authz-admin 里按追踪编号查一次提问经过的所有判定。
- `shadow` 和 `off` 时仍按网关自己的共享记录判定；`shadow` 另外请 authz 判定一次并记录，不影响结果。
- 同时带了 `X-End-User-Token` 时，它的用户必须和委托令牌里的一致，否则返回 401。

**和 Swarm 补丁的关系**：登录、身份断言和知识侧的授权在 kb-suite 里。认人、替用户签令牌、代理入口、参与者管理、用量和审计，都要改 Swarm 内核，由 `swarm/patches/` 里的补丁在构建开发版镜像时打上。两边只靠契约对接：补丁合入上游以后，kb-suite 这边不用改。

**限制**：

- 登录 12 小时后过期；在 ks-auth 删掉用户或改了密码，最多 60 秒后要重新登录。ks-auth 暂时连不上时，已登录的人还能用 5 分钟。
- WebSocket 连接只在握手时验一次身份。连上以后登录过期或被停用，不会断开，下次重连才生效。
- 共享只能通过网关接口（`PUT /v1/kbs/{kb_id}/access`）设置，知识库页还没有共享界面。
- DA 的知识工具调用靠会话绑定认人。provider 把 DA 会话编号带租户和不带租户的两种写法都绑了；DA 实际用哪一种，以真实 DA 的联调为准。
- 登录失败次数记在 kb-auth 的内存里，重启后重新计数。ks-auth 自己也按来源地址限制登录频率。
- 本体包智能体（profile onto）经 ks-auth 换票时，换票配置把 Swarm 用户映射成 `kbs.<租户>.<用户名>` 账号，和登录用的 ks-auth 账号不是同一个；要统一需要改 ks-auth 换票分支（`feat/auth-server-token-exchange`）的映射规则。
- kb-service、WeKnora 等后端本身仍是单租户，用户之间的隔离由知识网关的授权记录完成。

## 本体包智能体（profile onto）

在 Swarm 里用建模智能体从知识库资料构建本体包，用消费智能体基于本体包和业务数据回答问题。设计见 `kb-suite/docs/本体包智能体接入方案-2026-11-30.md`，接口见 `kb-suite/contracts/` 下的 `ontology-*`、`modeling-agent`、`consumer-agent`。

### 组成

| 服务 | 镜像 | 来源 | 端口 | 作用 |
|---|---|---|---|---|
| onto-hub | `kb-suite/onto-hub` | `service/onto-hub` | 127.0.0.1:5191 → 8080 | 本体包登记表、两个智能体的运行编排、卡片、证据；评测经它调 eval-service，并给评测服务提供 Hub 兼容的取包接口 `/hub-compat` |
| onto-data | `kb-suite/onto-data` | `service/onto-data` | 127.0.0.1:5193 → 8080 | 连接器（密码加密）、映射、试查，消费端的数据网关；唯一拿业务库密码的服务 |
| modeling-adapter | `kb-suite/modeling-adapter` | `service/modeling-adapter` | — | onto-hub ⇄ onto-modeling |
| consumer-adapter | `kb-suite/consumer-adapter` | `service/consumer-adapter` | — | onto-hub ⇄ 消费端；消费端查数经它中转到 onto-data |
| swarm（开发版） | `kb-suite/swarm:dev` | `build-swarm-dev`，另用 `harness/onto-harness`、`swarm-onto-plugin` 和打过补丁的 agent-core | 不变 | 镜像里带建模、消费两个 provider，插件 kb_onto、三个专家包和系统插件包；容器多了 `ONTOHUB_URL`、`ONTOHUB_AGENT_KEY`、`ONTOHUB_PLUGIN_KEY`、`KBONTO_*` 和 `JIUWENSWARM_EXTERNAL_HARNESS_PROVIDERS=kb-modeling,kb-consumer,deepanalyze`（缺了三个专家装不上） |
| ks-auth | `kb-suite/ks-auth` | knowledge-scaffold `auth-server/` | — | 建模、Hub、消费、评测共用的账号服务（issuer `http://ks-auth:5056`），开着 RFC 8693 令牌交换 |
| knowledge-hub | `kb-suite/knowledge-hub` | 同上 PR 555 的 `knowledge-hub/` | — | 建模发布要写进 Hub；评测不再从它取包 |
| onto-modeling | `kb-suite/onto-modeling` | PR 555 的 `modeling/onto-modeling` | — | 建模智能体 `/api/v1` |
| connector-gateway | `kb-suite/connector-gateway` | 同一 Dockerfile 的 `connector-gateway` 目标 | — | PDF、Word、Excel 转文本；只在内部网络 `onto-connector` 上 |
| ks-consumer | `kb-suite/ks-consumer` | agent-solution `common/knowledge-scaffold/consumer` | — | 消费智能体 `/agentic/*`，单 worker、单副本；脚本在 jiuwenbox 里跑（`SANDBOX_EXECUTION_MODE=prefer`） |
| jiuwenbox | `kb-suite/jiuwenbox` | agent-solution 的 `deploy/build_jiuwenbox.sh` | — | 脚本沙箱，经 UNIX 套接字访问；要 `SYS_ADMIN`、`NET_ADMIN`、宿主 cgroup，seccomp 和 AppArmor 关闭 |
| eval-service | `kb-suite/eval-service` | knowledge-scaffold `eval-service/` | — | 评测；包从 onto-hub 取，不给建模发完成通知 |
| onto-demo-pg、onto-demo-neo4j | `postgres:16`、`neo4j:5-community` | `onto/demo/db/` | — | 合成的演示业务库，只在网络 `onto-biz` 上，`seed-onto` 启动 |

四个 kb-suite 服务的镜像标签是 `ONTO_TAG`（默认 `dev`），七个上游镜像是 `ONTO_UPSTREAM_TAG`（默认 `current`），另打一个源码提交号的标签，并带 `kb-suite.source` 标签。上游栈都不发布端口；在旁边并起第二套时另设 `ONTOHUB_PORT`、`ONTODATA_PORT`。

### 操作

本体包智能体要开发版 Swarm（provider 白名单、前端出口、右侧面板等补丁，插件 kb_onto 和专家包都在镜像里），`deploy.env` 里设 `SWARM_TAG=dev`：

```bash
./kbsuite.sh build-swarm-dev        # 开发版 Swarm，带两个 provider、插件 kb_onto、专家包和系统插件包
./kbsuite.sh up                     # 先起 kb-suite 本身
./kbsuite.sh build-onto             # 四个 kb-suite 服务
./kbsuite.sh build-onto-upstream    # 七个上游镜像；也可以只构建其中几个：build-onto-upstream ks-auth eval-service
./kbsuite.sh up-onto                # 生成 onto.env 和令牌交换配置，起 profile onto，重建 kb-gateway 和 swarm 带上新密钥
./kbsuite.sh seed-onto              # 演示：两个演示库、onto-hub 里的示例包、onto-data 里的两个连接器、知识库「换热站运维知识库」
```

分支还没推到远端时用本地仓库构建（只取已提交的内容）：

```bash
KS_AUTH_SRC=<auth-server 令牌交换分支的 worktree> \
ONTO_MODELING_SRC=<knowledge-scaffold 克隆> ONTO_MODELING_SRC_REF=origin/feat/develop-onto-modeling-plugin-architecture \
./kbsuite.sh build-onto-upstream ks-auth onto-modeling connector-gateway knowledge-hub
```

- `up-onto` 的顺序：ks-auth（建服务账号 `onto-svc`）→ 建模栈、jiuwenbox → 消费端、评测 →（演示开着时）演示库 → onto-data、onto-hub、两个适配服务 → kb-gateway → swarm。重复执行只改变了配置的容器会重建。
- `seed-onto` 把 `KBS_ONTO_DEMO=on` 写进 `deploy.env`：以后 `up-onto` 也起演示库，onto-hub 带 `ONTOHUB_SEED_DIR`。示例包只在 onto-hub 登记表为空时由 onto-hub 自己导入（保留 1.2.0、1.3.0 两个版本号和资料出处，这两样 API 里没有）；连接器经 onto-data 的 `POST /v1/connectors` 建，同名的不重建。演示库的建表脚本只在新卷上执行一次。
- `status`、`logs`、`restart`、`down` 已包含 profile onto。

### 密钥与配置

`onto.env`（权限 600）由 `up-onto` 第一次运行时生成，以后只补缺的项。命名规则「被调方_调用方_KEY」：调用方出示给被调方的密钥。每个容器只拿到自己用的那几项。

| 变量 | 谁出示 → 谁验 |
|---|---|
| `ONTOHUB_PLUGIN_KEY`、`ONTOHUB_AGENT_KEY` | Swarm 插件 kb-onto（`KBONTO_HUB_KEY`）、provider → onto-hub |
| `ONTOHUB_DATA_KEY`、`ONTOHUB_MODELING_KEY`、`ONTOHUB_CONSUMER_KEY` | onto-data、两个适配服务 → onto-hub |
| `ONTOHUB_EVAL_KEY` | eval-service（`EVAL_HUB_SERVICE_TOKEN`）→ onto-hub 的 `/hub-compat`（`ONTOHUB_HUBCOMPAT_SERVICE_TOKEN`） |
| `ONTODATA_PLUGIN_KEY`、`ONTODATA_HUB_KEY`、`ONTODATA_GATEWAY_KEY` | 插件（`KBONTO_DATA_KEY`）、onto-hub、消费端的数据网关 → onto-data |
| `MODELING_ADAPTER_HUB_KEY`、`CONSUMER_ADAPTER_HUB_KEY` | onto-hub → 两个适配服务 |
| `KBS_ONTOHUB_KEY`、`KBS_ONTOPLUGIN_KEY` | onto-hub、插件（`KBONTO_KBGW_KEY`）→ kb-gateway，能力都是 `retrieve`。`onto.env` 存在时 `kbsuite.sh` 才把这两项加进 `KBGW_KEYS` |
| `KSAUTH_MODELING_KEY`、`KSAUTH_CONSUMER_KEY`、`KSAUTH_ONTOHUB_KEY` | 三个令牌交换客户端 `modeling-adapter`、`consumer-adapter`、`onto-hub` → ks-auth。ks-auth 只存 SHA-256（`onto-federation.json`，用 auth-server 自己的 `hash-secret` 算，生成后跑一遍它的 `check`） |
| `KSAUTH_ADMIN_TOKEN`、`KSAUTH_ADMIN_PASSWORD`、`KSAUTH_SVC_PASSWORD` | ks-auth 的管理令牌（建模、消费的用户管理也用它）、可选的 `admin` 初始密码（默认不再自动生成，首次部署经 `/auth/setup` 创建）、服务账号 `onto-svc` 的密码 |
| `KSHUB_MODELING_KEY` | onto-modeling → knowledge-hub |
| `ONTODATA_SECRET_KEY`、`KSMODELING_SECRET_KEY`、`KSCONSUMER_SECRET_KEY`、`KSEVAL_SECRET_KEY` | onto-data 连接器密码、建模个人 Key、消费端连接密钥、评测的加密主密钥 |
| `ONTO_DEMO_*_PASSWORD` | 演示库 |
| `ONTODATA_EGRESS_DENY` | 不是密钥：`up-onto` 每次按部署网络、Docker 默认网桥和宿主地址重算，onto-data 不连这些地址；`KBS_ONTO_EGRESS_DENY_EXTRA` 追加 |

`onto-federation.json` 的内容：可信签发方 Swarm（`iss=swarm`，JWKS `http://swarm:5173/.well-known/jwks.json`），只收 `aud=ks-auth`、scope 含 `ks:act`、行为方是 `agent:kb-modeling`、`agent:kb-consumer`、`plugin:kb-onto` 的委托令牌，联邦用户名前缀 `kbs.`，固定 `user` 角色。

**模型**（写在 `secrets.env`）：

- onto-hub、onto-data、建模的内测引擎、消费端、评测的判分模型都用已有的 `KBS_LLM_BASE_URL`、`KBS_LLM_API_KEY`（OpenAI 兼容）；模型名分别是 `KBS_ONTO_LLM_MODEL`、`KBS_CONSUMER_LLM_MODEL`、`KBS_EVAL_JUDGE_MODEL`，默认都是 `qwen-plus`。判分模型要支持工具调用；它的地址解析到内网时，要把主机名写进 `KBS_EVAL_JUDGE_ALLOWED_HOSTS`。
- 建模的稳定引擎（Claude Code CLI）要 Anthropic 兼容的地址：`KBS_ANTHROPIC_BASE_URL`、`KBS_ANTHROPIC_AUTH_TOKEN`、`KBS_ANTHROPIC_MODEL`。模型窗口小于 200K 时还要在建模的配置中心设上下文窗口。
- `KBS_MODELING_MAX_SESSIONS`（默认 4）是建模同时在线的引擎会话数，稳定引擎每个约 400 MB。

### 可信层

`KBS_TRUST_MODE=on` 时，`kbsuite.sh` 把四个 kb-suite 服务设成 `*_TRUST_MODE=required`（公钥和换令牌地址都指 `http://swarm:5173`），适配服务的身份设成 `exchange`：拿 onto-hub 转来的委托令牌先到 Swarm 换成 `aud=ks-auth`，再到 ks-auth 换成这个人的令牌，建模、消费、Hub、评测里看到的都是真人（`kbs.<租户>.<用户>`）。`plugin:kb-onto`、`agent:kb-modeling`、`agent:kb-consumer` 三个参与者的 `ks:act`、`onto:*`、`data:*` 由 Swarm 补丁 0004 的默认 scope 给出，委托令牌可发给的接收方默认已含 `onto-hub`、`onto-data`、`ks-auth`（`JIUWENSWARM_TRUST_AUDIENCES` 可改）。

关闭时，服务按 `X-User-Id` 认人（缺省 `local`，视为管理员），两个适配服务的身份是 `static`：所有人共用 ks-auth 里的 `onto-svc`（管理员）。**这只适合本机演示。** 消费适配服务在两种模式下都用 `onto-svc` 读写消费端的系统模型设置。

### 资源

估算（没有整套实测过）：kb-suite 本身（含 WeKnora，不含 DA、Loop Forest）空闲约 4 GB，profile onto 加演示库空闲约 2.5–3 GB（其中 Neo4j 约 0.8 GB）；建模每个在线会话再加约 400 MB，连接器网关转大文件时最多 1.5 GB，消费端每次跑脚本在沙箱里再占几百 MB。给 Docker 至少 10 GB 内存、4 核，同时建模和问答时 12 GB 更稳。镜像约 14 GB（Swarm 3.5 GB、建模 2.2 GB、消费端 2 GB、jiuwenbox 1.4 GB）。

### 已知限制

- auth-server 的令牌交换（`feat/auth-server-token-exchange`）和评测服务的 `api_gateway` 数据源（`feat/eval-service-api-gateway-source`）还没合入 develop；评测默认按 develop 构建，要评测走数据网关时改 `KS_EVAL_BRANCH` 或 `KS_EVAL_SRC`。
- 可信层打开时 `seed-onto` 建不了连接器（onto-data 要用户的委托令牌），只打印要在连接器页填的参数；示例包的主人是 `local`，只有 `onto-admin` 看得到。
- jiuwenbox 要特权容器；在不允许的环境里（部分 Kubernetes、rootless Docker）消费端会退回本地子进程跑脚本，计算抽屉里的「网络关闭、只读」就不成立。
- 建模的代码生成脚本验证要 sandbox-gateway，这里没有部署；连接器网关只做文档转换，没有 `biz-egress` 出口，建模不直连业务库（数据都经 onto-data）。
- 每次 `seed-onto` 都把演示库的读数（`ts`、`read_at` 列）整体平移整天，让最新一天是「昨天」（按 `TZ`，默认 Asia/Shanghai；onto-data 和消费端也按它理解「今天」「昨天」）。
- 示例包的出处资料（`materials.json`）指向「换热站运维知识库」。`seed-onto` 经 kb-gateway 建这个库，按目录上传 `onto/demo/kb/files` 下的 21 份合成资料（规程、手册、检修记录），已有的不重传；解析是异步的，进度看知识库页。可信层打开时插件密钥没有用户身份，只打印要在知识库页用「上传文件夹」传的目录。资料由 `onto/demo/kb/build.py` 从 `kb_content.py` 生成（要一个含中文的字体，`KB_DEMO_FONT`），改了内容要重新生成并提交。
- ks-auth 的 issuer 是 `http://ks-auth:5056`，和 knowledge-scaffold 自带部署的 `http://auth-server:5056` 不同，两边的令牌不通用。

## 安全、识别与作答相关的配置（2026-11 测试迭代）

**入口的访问控制**（`edge`）：
- 默认只绑定本机（`KBS_EDGE_BIND`，默认 `127.0.0.1`），只接受 `localhost`、`127.0.0.1`、`[::1]` 这几个 Host。其他机器要访问时设 `KBS_EDGE_BIND=0.0.0.0`，并把访问用的主机名或 IP 写进 `KBS_EDGE_HOSTS`（空格分隔），可以防 DNS 重绑定。
- WebSocket 握手要带 Origin，而且它的“主机:端口”必须和请求的 Host 相同，否则回 403。脚本直连时也要带本站的 Origin，例如连 `ws://127.0.0.1:5199` 时带 `Origin: http://localhost:5199`。这一层只挡浏览器里的外站页面；要认人，打开下文的「登录与可信层」。
- 开发版 Swarm 自己也检查 WebSocket 的 Origin，只认白名单里的主机名。`configure_swarm.py` 每次启动按 `localhost`、`127.0.0.1` 加上 `KBS_EDGE_HOSTS` 重写这份白名单，所以改了 `KBS_EDGE_HOSTS` 要重建 `edge` 和 `swarm` 两个容器；只重建 `edge` 时页面能打开，但会提示 WebSocket 连接异常。

**图片、扫描件和录音**（kb-service，默认关闭）：
- `KBS_MINERU_ENABLED=true`，加上 `KBS_MINERU_API_URL`（例如 `http://mineru.example.com:8000`），就交给 MinerU 识别文字。这是部署时的缺省值，知识库页的「MinerU」设置保存后以页面为准。
- 可调项：
  - `KBS_MINERU_TIMEOUT_S`（600）、`KBS_MINERU_CONCURRENCY`（1）、`KBS_MINERU_BACKEND`（`pipeline`）；
  - `KBS_MINERU_FILE_TYPES`：默认 `pdf` 和常见图片；
  - `KBS_MINERU_SCANNED_CHARS_PER_PAGE`（50）：PDF 每页文字少于这个数就当作扫描件，交给 MinerU。
- 开启后上传菜单会显示允许的图片类型。kb-service 中已有的扫描件、图片可通过重新解析使用当前设置。
- 语音转写：`KBS_ASR_ENABLED=true`，加上 `KBS_ASR_API_URL`（OpenAI 兼容的 `/audio/transcriptions`）。可调项有 `KBS_ASR_MODEL`（`whisper-1`）、`KBS_ASR_TIMEOUT_S`（900）、`KBS_ASR_CONCURRENCY`（1）。服务要密钥时写进 `secrets.env` 的 `KBS_ASR_API_KEY`。
- DA 知识管线（平台）本来支持图片，但默认只收文档类型；要收图片，在 `da-platform.env` 里设 `DAP_EXTRA_FILE_TYPES=png,jpg,jpeg`。

**并发检索**（kb-service）：
- `KBS_QUERY_EMBED_CONCURRENCY`（16）：同时计算查询向量的个数，相同查询的向量会缓存；
- `KBS_DB_POOL_SIZE`（20）：API 保持的数据库连接数；
- `KBS_DB_PARALLEL_WORKERS`（0）：PostgreSQL 并行 worker，检索都是短查询，关掉更快。

**WeKnora 后端**：`WEKNORA_JSON_AS_TEXT`（默认 `true`）让 json 文件按文本入库。WeKnora 自己不认 json。

**作答的稳定性**：Swarm 主 agent 的 `SWARM_TEMPERATURE` 和 Loop Forest 的 `LF_TEMPERATURE` 默认都是 0.1；DA 的 temperature 在 `da/kbs-tools.yml` 里设。

**DA 的作答条款**（`da/prompt-overlay/`）：
- da-engine 用 PropertiesLauncher 启动，`loader.path` 把这个目录放在类路径最前面。这样在 DA 的反幻觉条款之后加上 kb-suite 的知识库作答规则（`kb-answer-rules`），并在 `kbs-tools.yml` 的 `prompt-assembly.system-prompt.clauses` 里列出。
- 子智能体用的是同一组规则，写在 `segments/output-format.zh.md` 的末尾，**改条款时两处要同步**。
- `output-format.zh.md` 的正文部分是 DA 自己的输出格式段落，**要和部署的 DA 基线一致**：升级 DA 基线时，换成新基线的正文，再在末尾追加规则。否则会盖掉 DA 对这一段的修改。
- 改完要重建（不是重启）da-engine。

**推送确认**（`da/kbs-tools.yml`）：
- `deepanalyze.permission.push-content.fast-path-types: []` 表示每种内容卡片都先让用户确认。这是 agent-solution common 2026-11-12 起的配置项。

**重启的顺序**：
- 只改插件页面时，`build-plugin` 之后要 `docker restart kb-suite-swarm-1`。
- kb-gateway 重启之后也要重启 Swarm：Swarm 0.2.7 的 MCP 会话不会自动重连。

## 已知限制

- 非 kb-service 后端上的 DA 工具由各后端的统一接口能力拼出：没有生成问题召回；`linkedFrom` 只支持 Wiki 页面；DA 原版的 `timeline_build`、`graph_build` 没有 HTTP 接口，没有接入。
- WeKnora 知识库的分块数取自 WeKnora 自己的统计，文档列表里每篇的分块数显示为「—」。
- 增强服务只预留了接口字段（契约第 8 节），gateway 还不会注册它们。

- Word 的命中没有页码，原因见上文「kb-service 的解析服务」。
- 图片要接入 OCR 或 VLM 才能入库，目前会直接拒绝图片文件；所以 WeKnora 的多模态、图片向量、ASR 相关设置都没有做。
- WeKnora 的知识图谱（Neo4j）、FAQ 知识库、标签和自动打标签、数据源同步、共享，以及智能体（对话）设置都没有做；对话侧的设置在 Swarm 里。
- Wiki 没有目录树（WeKnora 的 folders）、问题标记（issues）和 agent 写页面的工具；页面按类型分组浏览。
- 知识后端只有一个租户：`default`。打开登录与可信层后，用户之间的隔离由知识网关的授权记录完成，见「登录与可信层」。
- 开发版 Swarm 的单 Agent 模式（主 agent）还不能挂第三方 provider，DA 只能当团队成员或在「知识求索」页里用。专家模板的外部运行时也只认 codex 和 claudecode。
- DA 写的文件留在 DA 容器里，团队工作区里看不到，结果只能通过消息传回来。
- leader 不会自己把「deepanalyze」和 `cli_agent` 参数对上，没写明时会改用专家（实测第一次就是这样）。
- 每次团队工具调用都多一轮 DA 的确认续跑（约 3 秒）；每个 DA 任务开始时重连一次团队 MCP（几十毫秒）。
- 停止后，正在进行的那一次模型调用会跑完（几秒），这期间下一轮会收到 `ENGINE_BUSY`，provider 在没有输出时自动重试。
- 页面会话的 checkpoint 存在插件进程的内存里，Swarm 重启后没法走 resume。不过 DA 的会话 id 是从页面会话 id 推出来的，只要 DA 那边还留着上下文，就会接着用；对话的转录另存在工作区卷里，历史列表不受影响。
