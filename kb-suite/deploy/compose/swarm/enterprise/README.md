# Enterprise integration build

This build applies enterprise-specific patches to the native enterprise image.
It does not modify the upstream Swarm or Python agent-core checkout. All new WorkSwarm development targets this enterprise build.

Build contexts `da-harness` and `lf-harness` point to their corresponding
directories under `kb-suite/harness`. The native image provides compatible runtime dependencies. The enterprise build
validates and installs the seven source archives recorded by the patch baselines. A failed patch application
stops the build instead of deploying a partial migration.

Enterprise hosts must provide a verified tenant in HarnessContext metadata and
set `DA_CONTEXT_TENANT_REQUIRED=true`, `LF_CONTEXT_TENANT_REQUIRED=true`, and
the corresponding `REQUIRE_DELEGATION=true` flags. Do not configure a shared
fallback tenant. Model and MCP overrides remain scoped to a request.

Local environment files, credentials, runtime data and acceptance artifacts stay
outside this repository. Modeling and consumer services are not enabled by this
integration build.

The enterprise task composer uses authenticated user-console HTTP endpoints at
`/api/v1/user-console/kb-suite/{settings,request,knowledge-context}`. The backend
checks the platform session, granted Agent context and session ownership before
issuing knowledge-service delegation. Knowledge selection keys include the
organization, Agent and user namespace; native prompts and the DeepAnalyze
harness read the same selection. Deployment status derives from the installed
expert package and engine health rather than assuming optional services exist.

The execution patches also reconnect team quota and connector catalog requests
to the native enterprise handlers. An empty expert marketplace is valid when no
expert package template has been published and assigned in Manager; installed
local experts are listed under the user's own experts.

Synthetic regressions for the authenticated composer, native knowledge context
and quota dispatch are in `tests/` and run against the patched execution image
with `JIUWENSWARM_EDITION=enterprise python -m unittest discover -s tests`. Frontend bridge tests live in the
frontend patch; harness tenant and selection tests live with `da-harness`.

## 任务中的知识纠错

在「任务」输入栏点击「知识库」，选中整个知识库，在对话中直接发送指令（不带附件）。

- 追问修改：在 Jiuwen 或 DeepAnalyze 任务中选中整个知识库，刚查过文档后，可直接说「帮我将联动系数修改为0.6」（合成示例）。平台从最近两条回答中找字段和引用标题，回查原文。单库且引用唯一匹配时自动定位；多库或多个候选时请手工选定。核对修改前后内容再确认，输入指令本身不会发布修订。
- 修改知识：发送「知识纠错：把每周二改为每周三，2026年1月1日起生效」。也可只发送「知识纠错」，自行选择文档和片段。核对修订前后内容、生效日期和范围，再确认提交。找不到唯一旧值时需手工编辑。支持更新、纠错、补充、废止，保留原始文档。
- 选择范围：默认「仅当前对话」。要让其他用户也能查到修订，选择「当前知识库」并填写修订依据。知识库负责人可以直接发布，其他成员提交后需要负责人审核。
- 原任务继续问：整库修订发布并生效后，原会话下一轮直接使用新版本，无需新建任务。相同文档片段按查阅日期选取已生效的版本，生效日相同则取较晚发布的版本。仅当前对话的试改不会永久遮住后续共享修订。保留旧消息供追溯。
- 查看记录：发送「查看知识修订记录」，直接进入「修订记录与审核」。可按权限批准、驳回或撤销修订，也可指定本任务查阅日期。

自动模式采用问题中的单个日期或单个年份的年末，其他情况按北京时间今天处理。多日期及跨期审计请指定查阅日期。

企业版 Web 验证已登录用户和会话归属。知识网关再次核验用户、租户、整库选择、文档归属、原文摘要和版本；仅选择文件夹时不开放整库修订。外接独立授权策略的库暂未接入审批。提交不赋予引擎任意写入权限。网关通过持久化数据卷中的 `revisions.db` 保存历史与全文索引（SQLite FTS5 trigram），审核发布与索引更新使用同一事务。请和访问权限数据一起备份。Jiuwen 选库检索、MCP 及 DA 的标准检索路径共用修订；阅读原始材料时附加版本提示。网关不改动后端文件、向量或外部直连 API。升级时一并重建 kb-gateway、含 da-harness 的企业版执行镜像（agentserver、web-server）和 user-web，并保留原有数据卷。

## 一键启动企业版（Docker Compose）

在 `kb-suite/deploy/compose` 中执行 `./kbsuite.sh`，等同于 `./kbsuite.sh up`。Windows 可在 Git Bash 中使用 `bash ./kbsuite.sh`。需要 Docker Engine、支持 `up --wait` 的 Compose v2 或更新版本、Bash 和 Python 3.11。脚本同时支持 Docker CLI 插件和独立的 `docker-compose` 命令。

首次使用前准备原生企业部署包及已初始化的环境。脚本不会生成企业身份、租户、管理员、模型配置或知识库凭据。默认从 `$KBS_SECRETS_DIR`（通常为 `~/.config/kb-suite`）读取：

- `enterprise/deploy/compose.yaml`、`enterprise/deploy/enterprise.env` 及该原生 Compose 引用的数据库初始化文件、对象存储配置、管理台模板和管理/身份镜像。
- `secrets.env`、`keys.env`、`gateway.env`、`weknora.env`、`da-platform.env`；如存在也读取 `deploy.env` 和 `onto.env`。均保留在仓库外。
- 默认使用本目录两份覆盖模板。已有发行包的 `enterprise/migration/compose.integration.yaml` 和 `enterprise/migration/compose.knowledge.yaml` 会分别优先，便于保留已验收的版本和挂载。

原生包放在其他位置时，在配置目录中创建 `enterprise-start.json`。路径可为绝对路径或相对配置目录的路径。仅当使用独立发布快照时才需要指定 `knowledge_compose`；默认使用当前仓库的知识服务 Compose。

```json
{"bundle": "enterprise", "knowledge_compose": "release/compose.yaml"}
```

启动前先检查两份 Compose、挂载和网络对应关系。Python 预检只输出缺少的标准构建项，`kbsuite.sh` 按固定清单执行已有构建命令（包括 OJW、平台知识管线、DA、LF、知识网关、企业执行和前端），这要求下方的构建工具及源码访问条件。构建失败或复查仍缺少标准镜像或必需的 DA 挂载文件时，停止启动。定制发行标签由部署包或镜像仓提供。启动时分别建立两个项目的默认网络，依次启动管理基础服务、三类知识后端及适配器、知识网关和引擎、执行和用户入口。不会启动历史单容器 Swarm 或 edge。

单实例直连部署的企业版清单共 10 项：`postgres`、`redis`、`minio`（S3 兼容存储）、`identity`、`manager`、`manager-web`、`agentserver`、`gateway`、`web-server`、`user-web`。对应原生 `AGENT_RUNTIME_DEPLOY_MODE=off`，网关直连预启动的单个 AgentServer，不启动独立的 Runtime；当前部署包另设 `SANDBOX_TYPE=off`，未启用沙箱。集成层另启 14 项知识和引擎服务。切换原生多实例或沙箱模式需要额外部署对应服务并配置路由或隔离环境。

脚本等待 Compose 健康检查、执行服务和网关监听、用户端与管理端首页以及用户上下文接口的匿名拒绝响应。完成后显示两个访问地址；可用 `KBS_START_TIMEOUT` 设置每阶段超时秒数，默认 240。重复启动复用容器及卷，适于恢复已停止服务；镜像升级需按下文单独执行重建。`status` 列出两组服务，`logs <服务>` 查看末尾日志，`restart <服务>` 重启指定服务，`stop` 或 `down` 停止服务并保留容器及卷。

任务栏配置仅查询用户有权访问的“我的专家”目录，同时检查 DA 健康，不等待在线市场。仅在已安装、提供方匹配且健康时显示 DeepAnalyze；每次按当前用户重新授权，不共享安装状态。

## 从干净的原生版本构建

参见 [RC2 测试报告](TEST_REPORT_RC2_20261215.md)，了解自动化回归范围、复测命令与待验收场景。

在 knowledge-scaffold 仓根目录运行。需要 Bash、Git、支持 `tarfile` 数据过滤的 Python（3.11.4+）、Node.js 22、npm 和支持命名构建上下文的 Docker Buildx。原生基础镜像提供相容的运行依赖和企业 nginx 配置。

企业版候选组合以 JiuwenSwarm 0.2.10 的完整提交号为准。执行镜像和用户 Web 共享同一个 Swarm 归档。七仓之外另锁独立管理面的源码和镜像。

| 仓库 | 提交（短号） | 构建范围 |
| --- | --- | --- |
| jiuwenswarm | a3d90cc41 | 后端 11 份、前端 9 份补丁；刷新模板开关，区分发布参数错误和登录错误 |
| agent-core | 906bf9ec5 | Python Core，2 份补丁 |
| agent-gateway | 579242552 | 企业网关，6 份补丁；原生模型目录、内容脱敏及资源发布身份传递 |
| agent-runtime | 70548ece1 | 执行镜像中的 foundation 和 management |
| agent-protocol | 908fe95ee | e2a-python-sdk，安装到基础镜像原有的可编辑导入目录 |
| agent-memory | 2e7309eed | 记忆库 |
| computer-use | c0e29a0fa | 电脑操作库 |
| agent-runtime（管理面） | e723ef740 | manager-web、manager、identity，独立镜像 |

前三仓完整提交号见 `patches/{swarm,agent-core,agent-gateway}/BASE`，其余见 `dependencies/<角色>/BASE`。知识库插件用集成仓源代码，另有 3 份补丁。

验证资源发布时，用已登录企业账号打开本地 Skill 的发布面板。未登录 Hub 时应能预填名称和简介，正式发布仍需认证。网关从请求头获取路由身份，不将其写入发布参数；请求正文显式携带 `user_id` 时仍应拒绝请求。

Swarm 声明的网关 `2fe2096d0` 缺少管理端下发内容脱敏所需的接口。`patches/agent-gateway/SWARM_BASE` 锁定原始声明，`BASE` 锁定实际使用的企业网关。构建仍检查 Swarm 的全部六项声明、企业网关的协议和执行运行时，以及基础镜像的脱敏函数。企业网关的 Core 开发依赖不替换 Swarm 的运行依赖，升级时须联合回归。

`control-plane.tar` 来自另一份 agent-runtime 提交，构建时校验归档，不安装到执行镜像。管理面仍由外部部署。切换前用实际待部署的三个镜像引用做只读核验，镜像标签相同也必须检查镜像 ID。重新构建管理面后需重新验收并更新 `dependencies/control-plane/images.json`：

```bash
python kb-suite/deploy/compose/swarm/enterprise/verify_control_plane.py --manager "$MANAGER_IMAGE" --identity "$IDENTITY_IMAGE" --manager-web "$MANAGER_WEB_IMAGE"
```

**日常开发**：在 `kb-suite/deploy/compose` 下运行 `./kbsuite.sh build-enterprise`，生成 `workswarm-enterprise/execution:local` 和 `workswarm-enterprise/user-web:local`。可通过 `ENTERPRISE_TAG` 指定其他标签。该命令只构建，按下方步骤在企业 Compose 中更换镜像。无参数启动会复用已有容器；新构建镜像需要在部署配置中选择对应标签并重建相关服务。

`prepare_sources.sh` 从远程或 Git 缓存按完整提交号导出；镜像仓可用 `SWARM_URL`、`AGENT_CORE_URL`、`AGENT_GATEWAY_URL`、`AGENT_RUNTIME_URL`、`AGENT_PROTOCOL_URL`、`AGENT_MEMORY_URL`、`COMPUTER_USE_URL` 指定，`KBS_SOURCE_CACHE` 指定缓存。分支只用于寻找提交。提交缺失、归档提交号错误、Swarm 依赖声明不一致或补丁失败都会停止构建。

仅接受 `git archive --format=tar` 输出的未压缩源码包。每包及其展开内容分别不超过 512 MiB，单个文件不超过 64 MiB，最多 50,000 个条目。解包前校验提交号、相对路径和条目类型，仅允许目录与普通文件。

以下是分步构建方式：

```bash
set -eu
integration=kb-suite/deploy/compose/swarm/enterprise
build_root="$(mktemp -d)"
archives="$build_root/sources"
WEB_CHECKOUT="$build_root/web"
bash "$integration/prepare_sources.sh" "$archives"
python "$integration/build_frontend.py" --archives "$archives" --checkout "$WEB_CHECKOUT"
web_dist="$WEB_CHECKOUT/jiuwenswarm/channels/web/frontend/dist"
docker buildx build --load -f "$integration/Dockerfile.user-web" \
  --build-context "frontend-dist=$web_dist" -t workswarm-enterprise/user-web:local "$integration"
```

前端脚本在新目录解压 Swarm 源码包，依次应用后端补丁中的扩展资源和所有前端补丁。单独验证前端时也可用 `--source "$SWARM_SRC"` 替代 `--archives "$archives"`，从本地原生 Git 仓库取得同一个固定提交。后端补丁还提供构建前端资源所需的扩展文件。脚本用 `npm ci` 安装锁定的依赖，再执行生产构建。`--prepare-only` 可只执行基线检出和补丁检查。Dockerfile 使用作为命名上下文传入的 `dist`，因此改动前端补丁后应重新执行前端构建。

打包执行镜像前构建知识库管理页面。插件命名上下文包含 `kb-manager/`。构建和迁移都验证页面入口及其脚本、样式引用。在停止旧服务前，先使用候选镜像执行 `python /opt/enterprise-migrate-plugins.py --check-only`，缺件时重新构建插件。迁移会在各自 profile 下保留旧插件备份；回退时同时恢复镜像及对应插件目录。

执行镜像从固定源码离线重装 E2A，核对模块与安装版本。底座的脱敏实现按版本、模块摘要和跨分片样例验证，变更底座时需复验。启动前自动检查三个管理镜像 ID，启动后再次核对实际容器；任何不匹配均停止后续启动。

```bash
(
  cd kb-suite/swarm-kb-plugin/frontend
  npm ci
  npm run build
)
docker buildx build --load -f "$integration/Dockerfile.execution" \
  --build-context "enterprise-sources=$archives" \
  --build-context da-harness=kb-suite/harness/da-harness \
  --build-context lf-harness=kb-suite/harness/lf-harness \
  --build-context application-plugins=kb-suite/swarm-kb-plugin/plugin \
  --build-context swarm-onto-experts=kb-suite/swarm-onto-plugin/experts \
  -t workswarm-enterprise/execution:local "$integration"
docker buildx build --load -f "$integration/Dockerfile.knowledge" \
  --build-context knowledge-gateway=kb-suite/service/kb-gateway \
  -t kb-suite/kb-gateway:enterprise-local "$integration"
```

执行镜像依次安装两个 harness，应用 agent-core、Swarm、agent-gateway 补丁，再拷贝并修补知识插件。使用其他同基线的原生镜像标签时，构建执行服务或用户端时传入 `--build-arg NATIVE_IMAGE=...`。知识网关用 `--build-arg BASE_IMAGE=...` 指定相容的 kb-gateway 基础镜像。Loop Forest 的 Java 服务从 `kb-suite/service/lf-service` 随 [现有构建脚本](../../lf/build.sh) 打包，需复用与 DeepAnalyze 相同的 agent-solution 依赖版本。

部署时让企业版 `web-server`、`agentserver` 和 `gateway` 使用同一个新执行镜像，`user-web` 使用新用户端镜像，知识网关和 Loop Forest 使用对应的新镜像。沿用企业版 Identity、Manager、已授权的 Agent、数据库和对象存储。运行时注入委托密钥、模型和连接配置。若宿主从持久化 profile 加载插件，升级时需同步 `/opt/enterprise-plugins` 中的 kb-manager 到实际加载目录，并移除该目录中旧的 da-analyst 插件程序。必须分别检查执行服务与网关的持久化 profile；它们可能挂载不同的数据卷。仅更新镜像无法清理这些目录。更新后重启插件宿主，核验 `/api/application-plugins` 的菜单声明中不再包含旧插件，再用企业用户授权上下文验证知识库列表和任务入口。

### 企业版 Skill 发布与内部技能源

用户端“技能 → 我的技能 → 本地 → 技能详情 → 发布”先读取本地字段。使用外部授权模式时，企业账号须先登录，再通过 Hub 授权后检查和提交。用户端镜像与执行镜像须一起更新；代理转发登录、结果查询、回调及完成页。当前沿用上游本机浏览器回调契约，要求带端口的 localhost 或 IPv4 回环入口；登录状态保存在单个 Web 后端进程内。远程域名、多进程或多副本部署须另行验证回调地址与授权状态共享，不应将本机验收等同于远程单点登录。

管理台有三类不同操作：

1. **配置广场目录**：Agent资源 → 技能 → 技能源 → 新建技能源。先选 provider_type 为 `swarmskillhub`，再设置独立的 source_id（如 `corp-skills`）、模板名称、display_name、endpoint_ref（如 `https://skills.example.com`）及 allowed_hosts（实际下载域名，如 `files.example.com`）。保留 search、check_updates、get_artifact 三项能力。保存启用后，在 Agent模板 → 编辑 → 可选能力配置 → 技能源中引用并授权对应 Agent。用户切换到该 Agent，在“技能 → 技能广场”按 display_name 验收。另设 source_id 会保留默认源。源必须兼容 Hub 的目录和制品接口，普通文件目录不能直接作为技能源。
2. **自动安装给用户**：在“预置技能 → 新建预置 Skill”中选“技能包”，填写 Skill ID、可直接下载的 ZIP 地址及可选的 SHA256；或选“技能源”，填写实际 source_id、Skill ID 与版本 ID。在 Agent模板的“预置技能”中引用，切换到已获授权的 Agent 后在“我的技能 → 预置”核验。ZIP 直链须在运行端下载白名单内；表单不接收本地 ZIP。
3. **迁移模板**：预置技能列表的“导出”生成模板工作簿，目标环境通过“导入”选择原始 XLSX，预检后确认。相同配置复用，冲突须先处理。工作簿不包含技能包本体，不会自动创建技能源或给用户授权。

技能源只控制目录与取包。发布目标由 `TEAM_SKILLS_HUB_BASE_URL` 控制；登录服务默认跟随它，另设 `SKILLHUB_OAUTH_BASE_URL` 会覆盖登录地址。内部发布前须单独核实发布目标、认证模式、目录和对象存储的可达性。Hub 上架审核与管理台审批中心是不同流程。

本次对接沿用固定版本的 Hub 返回格式，依赖授权结果中存在调用方可用的访问凭据。仅设置浏览器会话 Cookie 的 Hub 版本不能直接替代它；私有化选型时须验证授权响应、发布接口及审核后可见性。

## 定期升级补丁基线

建议每月集中评估一次上游变化；有紧急修复时提前评估。普通部署沿用 `BASE`，不自动更新补丁。企业管理镜像、Java 引擎和 OJW 等可独立升级，仍需验证它们与固定源码的接口兼容性。

1. 在独立分支选择候选提交，核对 Swarm 依赖声明、企业网关例外及管理面后成套更新 `BASE` 和镜像锁，重新生成源码包。`kbsuite.sh build-dap` 另行拉取 agent-solution 所选分支最新提交，直接使用包含解析取消功能的平台源码，不参与这里的版本锁定。不要直接改已部署的源码目录。
2. 重新执行上述前端和执行镜像构建。冲突只在集成仓补丁中解决；若上游已提供同等行为，删除重复补丁并保留相应验证。本版网关自带企业模型目录逻辑，已移除对应的 0005 补丁。
3. 按以下命令验证执行镜像（需要设置企业版标识，否则团队配额请求会被拒绝）。在测试环境验收实际登录、模型列表、两种引擎问答及知识库选择。将 `BASE` 和配套补丁一起评审。只在验证通过后更换镜像，保留上一版配置和镜像以便回退。

```bash
docker run --rm --network none --entrypoint python \
  -e JIUWENSWARM_EDITION=enterprise -v "$PWD/$integration/tests:/test-suite:ro" \
  workswarm-enterprise/execution:local -B -m pytest -p no:cacheprovider -q /test-suite
```

## 企业目录查询与任务隔离

网关为不带任务号的目录请求复用每用户的 `shared_user_` 路由。该编号只负责服务调度，不是任务。执行端补丁 0009 仅对列出的只读目录查询、且没有显式任务或项目的共享路由免查任务状态。原有身份、租户和所有权检查仍然执行。真实会话、项目和写操作沿用原先的状态检查。活动及归档任务列表过滤内部编号；网关补丁 0006 和执行端同时拒绝以内部编号为目标的删除、归档与恢复。

升级时无需清除已存在的内部路由删除标记。回归验收应保留标记，分别检查专家、团队与配额、连接器源、技能、插件以及新建任务的引擎配置，并确认删除的真实任务仍不可继续对话。

## 迁移既有知识库归属

下线旧插件时，先构建上述新版执行镜像并更新企业 Compose 的镜像标签，再执行仓库提供的升级脚本。传入日常部署使用的全部环境文件和 Compose 文件：

```bash
bash "$integration/upgrade_plugins.sh" \
  --env-file "$ENTERPRISE_ENV" --env-file "$KNOWLEDGE_ENV" \
  -f "$ENTERPRISE_COMPOSE" -f "$INTEGRATION_COMPOSE"
```

脚本暂停插件宿主，分别对 `web-server` 和 `gateway` 的持久化目录执行镜像内的迁移工具，再重新启动三个执行服务。旧插件代码备份在各 profile 的同级 `.retired-plugin-code-*` 目录，加载目录中仅替换 `kb-manager` 并移除 `da-analyst`；会话、文档及其他插件保持原状。失败时尝试恢复启动原有容器；迁移工具自身会在安装失败时回滚该目录的旧代码。部署后应检查插件清单和知识库接口；单纯 `restart` 不会替换旧镜像和挂载。

复用个人版知识后端时，代码部署不会自动变更已有知识库的权限归属。企业用户的租户和用户 ID 与原账号不同时，列表可能为空，但后端仍会因原库存在而拒绝同名创建。应从已认证的知识插件 `status` 响应中的 `me.user` 核对目标身份，再逐一核对原库的 ID、所有者及共享状态。

知识网关提供显式迁移工具 `kb_gateway.migrate_private_acl`，默认只预览。它只接受具有明确权限记录的私有库，拒绝源租户、所有者不匹配或已有共享授权的库；缺少权限记录的历史库需要另行审查。工具以同一事务迁移选中记录，保留后端库 ID、文档、分块和 Wiki。参数和运行结果应保存在仓库外的受控部署目录。

在安装了当前知识网关代码、能访问权限数据库的维护环境运行：

```bash
python -m kb_gateway.migrate_private_acl --db "$ACCESS_DB" \
  --from-tenant "$SOURCE_TENANT" --from-owner "$SOURCE_OWNER" \
  --to-tenant "$TARGET_TENANT" --to-owner "$TARGET_OWNER" \
  --kb-id "$KB_ID"
```

用多个 `--kb-id` 明确指定每个待迁移的库。核对预览后，在同一命令后加 `--apply --backup "$ACL_BACKUP"`，工具先创建新的 SQLite 权限备份，再原子更新归属。备份路径不能已存在。维护期间暂停其他权限管理操作，迁移后核对企业用户的知识库列表、详情、文档数量及任务选库，并验证其他用户和租户仍无权访问。不要通过关闭委托校验、修改后端公共租户或放开所有库来绕过归属问题。
