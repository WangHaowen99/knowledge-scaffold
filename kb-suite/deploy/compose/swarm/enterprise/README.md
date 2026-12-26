# Enterprise integration build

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


对话并发、首帧转发、旧版兼容镜像和回退步骤见[流式回归报告](CHAT_STREAM_TEST_REPORT.md)。

在单机上开发企业知识权限，请按[官方 Lite 联调说明](lite.md)使用 !746 的七份执行端源码和独立管理面归档。工作台和管理台分别使用回环端口 29012 和 29003。

全新内置部署默认启用企业知识权限，关闭使用 `--no-authz`；外部部署包请按[知识权限部署和验收](knowledge-authz.md)设置 `knowledge_backends`。Compose 和 Lite 使用同一组 !746 固定版本。每次改补丁请同步更新[企业版补丁台账](PATCHES.md)。下文旧 SQLite 私有库迁移只适用于原网关部署，不能用于企业授权库登记。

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

在 `kb-suite/deploy/compose` 中执行 `./kbsuite.sh`，等同于 `./kbsuite.sh up`。Windows 可使用 Git Bash。新装需要 Docker Engine、支持 `up --wait` 和 `run --env-from-file` 的新版 Compose、支持命名上下文的 Buildx、Bash、Git、Python 3.11.4+、Node.js 22 和 npm。首次构建需访问源码仓、镜像仓和 Maven、npm、Python 依赖源。内置模式构建知识或引擎服务前要求 Docker 数据盘至少有 30 GiB 可用空间；只需构建企业镜像时至少 18 GiB，分步构建复查 12 GiB，镜像齐全的新装至少 8 GiB。这是预检门槛，实际占用与缓存、架构有关。若 Docker 数据目录无法自动识别，用 `KBS_DOCKER_DATA_DIR` 指向实际宿主机数据盘。预装镜像和本地 Git 缓存可复用；本流程不负责安装 Docker 或准备离线介质。

[首次部署验收报告](TEST_REPORT_FIRST_INSTALL_20261215.md) 记录了构建、空数据初始化、账号授权与重复启动的验证结果。对象存储默认使用已核验的 SeaweedFS 4.57 多架构镜像摘要；如使用自己的镜像仓，在首次运行前设置 `KBS_S3_IMAGE` 指向相同版本。

### Knowledge Swarm使用手册

内置企业版启用 DA 知识管线、强制知识授权并配置可用模型后，执行 `./kbsuite.sh up` 会为每个组织准备独立的系统手册。首装、升级及同版重启均会核验手册。离线安装使用镜像内的同一份内容。仅登录演示、未启用 DA 或未启用强制授权时保留原部署模式，提示手册未启用。

在「知识库」中打开「Knowledge Swarm使用手册」，从 01《快速上手》开始阅读。问答时，在「任务」输入区的「知识库」中勾选手册并点击「确定」。同一组织的有效成员可以阅读、检索、引用和下载原文件，不能编辑或重新授权。普通库的权限保持不变。

[手册目录](../../../../service/kb-gateway/kb_gateway/manual/)只放 6 篇 Markdown 文档。01 至 03 介绍快速上手、问答引用和文档检索，04、05 说明 DA 解析组件配置和文件格式，06 为常见问题。部署手册无需启用 MinerU、语音转写或视频理解。

1. 直接修改目录中的 Markdown，统一使用 UTF-8。调整章节顺序时同步核对文内引用，保留 06《常见问题》作为末篇。
2. 普通内容修订无需手工填写摘要或增加版本号。若改动了文件名或用于检索的短语，同步修订同级的 `manual_manifest.json` 和对应测试。可在 `kb-suite/service/kb-gateway/` 执行 `python -B -m kb_gateway.manual_bundle` 核对清单并查看内容摘要。
3. 保留配置目录和数据卷，在 `kb-suite/deploy/compose/` 执行 `./kbsuite.sh plan` 和 `./kbsuite.sh up`。仅内容变化时重建知识网关。首装也会核对预加载的标准网关镜像。自定义镜像由维护者同步更新。
4. 网关按组织和发布内容摘要查找回执。相同版本重新核验，已有同名库不会阻止新版本导入。新版由所有组织完成解析、检索和原件核验后统一切换，核验失败保留上版。历史版本保留供回退，切换后需重新选择手册，旧引用不会自动指向新版。

离线交付请参阅[使用手册更新](../../../ks-offline/README.md#使用手册更新)。

部署时最多同时核验 4 个组织。后台同步只为尚未获得当前版本的组织补建手册。已有组织的新增成员沿用现有手册。当前版本已发布时，新组织可以分别完成核验和授权，个别组织失败不会阻止其他新组织使用手册。

#### 手册导入失败后如何恢复

保留网关状态卷、授权存储及 DA 存储。网关无法连接适配器、适配器确认未向 DA 发送请求（`request_not_sent`），或请求被明确拒绝（例如 HTTP 422）时，排除故障后重跑原部署命令即可。已确认的库和文档会继续使用。

读写超时、响应丢失或普通 502 无法证明是否已写入。为避免重复创建，网关会保留待确认记录。

1. 从本次部署输出的 `Unconfirmed DA creation` 警告中取得随机库名。若目标版本仍在运行，也可在其 `kb-gateway` 容器中执行 `python -B -m kb_gateway.manuals --pending` 查看。旧版没有该命令时，重跑目标版本的升级命令即可再次显示待确认记录。
2. 核查 DA 创建结果，确认没有写入仍在进行。若无法确认，保留记录。禁止按同名库认领、覆盖或删除文档。
3. 只有确认放弃指定的未发布导入后，才执行下列对应操作。把 `<随机库名>` 替换为第 1 步的完整名称，每次处理一条，勿将恢复参数写入持久配置。
   - **升级已回退至旧版**。在原部署目录执行 `KBS_MANUAL_ABANDON_PENDING='<随机库名>' ./kbsuite.sh up`。离线升级保留原安装目录和项目前缀，执行 `KBS_MANUAL_ABANDON_PENDING='<随机库名>' bash install.sh --upgrade`。新版服务就绪后，由新版网关核对并归档该条记录，再继续导入。旧版无需提供手册管理接口。
   - **首装中断或当前版本补建失败**。在目标版本的 `kb-gateway` 容器中执行 `python -B -m kb_gateway.manuals --abandon-pending <随机库名>`，随后重新部署或等待后台补建。

归档只处理当前手册版本中未登记的待确认记录，不删除 DA 资源。新尝试使用新的随机库名。原未发布资源可能继续占用存储空间。

### 首次部署默认包含企业私有技能广场

内置企业版首次部署时，在 `kb-suite/deploy/compose` 下只需运行一次：

```bash
./kbsuite.sh
```

脚本会自动部署独立的 SkillHub 项目，接入管理台和执行端，并把插件站点地址注入用户端。默认广场站点为 `http://127.0.0.1:9002`；端口冲突时设置 `KBS_SKILLHUB_PORT`。需要其他机器访问时设置 `KBS_SKILLHUB_ORIGIN` 和 `KBS_SKILLHUB_BIND`，参见[私有 SkillHub](private-hub/README.md)。已有安装和中断续装沿用原来的启用状态和端口。使用手工部署的广场时，请在新装前在 `$KBS_SECRETS_DIR/deploy.env` 中设置 `KBS_PRIVATE_SKILLHUB=off`，继续使用原接入方式。

部署只为默认助手模板补一次企业技能源和连接器源引用，并让执行端的技能、插件、连接器、专家、专家团目录和管理台的专家包清单改读企业广场，离线时无需访问公网 Hub。专家和专家团还需管理员建专家包并在助手模板中引用后才对用户可见。不改其他模板或现有授权。技能源、发布与下线见[私有广场接入说明](private-hub/README.md)，再用已授权的用户验证。关闭托管用 `KBS_PRIVATE_SKILLHUB=off ./kbsuite.sh up`，保留广场数据卷。

### 全新服务器

1. 确保当前用户能使用 Docker，进入本目录运行 `./kbsuite.sh`。首次按提示填入容器可访问的 OpenAI 兼容接口地址 `KBS_LLM_BASE_URL` 和密钥 `KBS_LLM_API_KEY`。无人值守可预先设置这两个环境变量，或写入配置目录下的 `secrets.env`（每行一个 `变量名=值`）。不要把密钥写入仓库或命令行参数。
2. 默认聊天模型为 `qwen-plus`，向量模型为 `text-embedding-v4`。若接口提供不同模型，在首次启动前设置 `DA_KB_CHAT_MODEL`（同时用于企业助手初始模板）、`DA_MODEL_NAME`、`LF_MODEL_NAME`、`WEKNORA_CHAT_MODEL`；向量模型用 `DA_KB_EMBED_MODEL`、`WEKNORA_EMBED_MODEL`。DA 知识管线要求 1024 维；WeKnora 可另设 `WEKNORA_EMBED_DIM`。启动就绪不代表模型推理或向量化已经验证。
3. 脚本从 `native/compose.yaml` 启动，自动生成服务密钥，配置数据库和 S3 兼容存储，默认初始化 DA 知识管线及知识权限组织 `workswarm`、空间 `dap_default`。仅在 `--no-authz` 或已识别的旧模式下初始化 WeKnora（注册服务账号后关闭注册）和 OJW。身份中心创建 `admin` 和 `user1`，管理服务创建组织、模型模板、通用助手、直连实例及用户授权。初次生成的两份随机密码分别保存在 `$KBS_SECRETS_DIR/enterprise/enterprise.env` 的 `ADMIN_PASSWORD`、`USER_PASSWORD`；登录后按需修改。用户端与管理台默认只监听本机，端口分别为 15199、15200。
4. 配置目录默认是 `~/.config/kb-suite`。请将整个目录和数据卷一起备份。启动失败排障后重新运行原命令，已完成的初始化不会重复执行。若发现同名旧卷、已有配置缺失或数据库卷丢失，先恢复与之对应的配置和卷；另起一套平台需同时换用新的 `KBS_SECRETS_DIR`、`KBS_ENTERPRISE_PROJECT`、`KBS_PROJECT` 和端口（`KBS_USER_PORT`、`KBS_MANAGER_PORT`、`KBS_SKILLHUB_PORT`、`KBGW_PORT`、`DA_ENGINE_PORT`、`LF_ENGINE_PORT`），并在后续操作中保持一致。

如果平台部署在远程服务器，可在自己的电脑上执行 `ssh -N -L 15199:127.0.0.1:15199 -L 15200:127.0.0.1:15200 用户名@服务器地址`，保持该终端连接。用浏览器访问 `http://127.0.0.1:15200`，以 `admin` 登录管理台，检查 WorkSwarm 实例；访问 `http://127.0.0.1:15199`，以 `user1` 登录用户端，进入「任务 → 新建任务」检查 Jiuwen、DeepAnalyze 和知识库入口。新建环境的知识库列表为空是正常的。

### 增量升级与回退

内置企业版使用同一份配置目录和两个固定项目名。在部署目录执行 `git pull --ff-only` 后，直接执行 `./kbsuite.sh`。可先运行 `./kbsuite.sh plan`，查看 `Build`（构建镜像）、`Replace`（替换已有容器）和 `Start`（补启动）。预览不写配置、不拉镜像、不切换服务。空机器只显示首装概要；未缓存的 Solution 新提交会保守列出可能受影响的模块，实际执行时取到源码再按目录判断。

| 变更示例 | 自动处理 |
| --- | --- |
| 没有变化，或只停了一个服务 | 复用容器和数据卷，补启动，检查就绪状态 |
| 仅修改 OJW 工作线程数 | 只替换 `ojw-knora`，不重建镜像 |
| 修改知识网关代码 | 只构建并替换 `kb-gateway`；共享 provider-kit 改动则检查三种适配器 |
| 修改用户端前端补丁 | 构建并替换 `user-web`；执行端插件或后端补丁改动通常影响共用 execution 镜像的三个服务 |
| 修改 Solution | 分别检查 DA、LF、平台知识服务和数据库初始化包的目录；Java 共享依赖变化会影响 DA 和 LF |

企业补丁按仓内 BASE 取源码，Solution 每轮解析当前分支提交，Java Core、Runtime 和 OJW 按配置查版本。上游暂不可达且来源未改变时会提示沿用上一成功提交，重新构建仍需相应缓存或网络。外部镜像沿用已记录的 ID；升级第三方镜像应明确更换标签或摘要。首装中断后重跑可复用已完成的镜像组；已初始化的旧内置安装首次建档要使用原有源码、配置和容器，建档后再更新。没有历史记录就不能恢复更早的版本。

`./kbsuite.sh rollback` 切回上一成功版本。构建失败不会切换服务；替换后未就绪会自动尝试恢复，恢复成功后升级命令仍返回非零。中断后再次运行优先恢复，确认成功再执行升级。回退不修改 Git 工作区和当前环境文件；若再次执行无参数命令，仍会按当前源码和设置计算升级。单实例替换时该服务短暂不可用。数据库、对象存储、会话和知识库使用原数据卷；不执行数据库降级、重放首装或还原业务数据。涉及非兼容 schema 变化时要另行备份和迁移。

版本索引在 `$KBS_SECRETS_DIR/enterprise/releases/history.json`，保留当前及上一成功版本。旁边的版本目录含私有运行配置（包括展开后的环境变量）、DA 工具说明和只读挂载副本，按密钥目录保护，不能上传或放入 Git。不要删除仍在使用的版本目录、`kb-suite/installed` 镜像或数据卷。详见[增量部署验收报告](TEST_REPORT_INCREMENTAL_20261215.md)。

### 已有原生部署包

如果配置目录中已有 `enterprise-start.json` 或 `enterprise/deploy/`，则沿用原生部署包与已初始化环境。此模式不会生成或更换身份、租户、模型配置或知识库凭据；原包缺文件时明确报错。所需文件：

- `enterprise/deploy/compose.yaml`、`enterprise/deploy/enterprise.env` 及该原生 Compose 引用的数据库初始化文件、对象存储配置、管理台模板和管理/身份镜像。
- `secrets.env`、`keys.env`、`gateway.env`、`weknora.env`、`da-platform.env`；如存在也读取 `deploy.env` 和 `onto.env`。均保留在仓库外。
- 默认使用本目录两份覆盖模板。已有发行包的 `enterprise/migration/compose.integration.yaml` 和 `enterprise/migration/compose.knowledge.yaml` 会分别优先，便于保留已验收的版本和挂载。

原生包放在其他位置时，在配置目录中创建 `enterprise-start.json`。路径可为绝对路径或相对配置目录的路径。仅当使用独立发布快照时才需要指定 `knowledge_compose`；默认使用当前仓库的知识服务 Compose。

```json
{"bundle": "enterprise", "knowledge_compose": "release/compose.yaml"}
```

启动前先检查两份 Compose、挂载和网络对应关系。Python 预检只输出缺少的标准构建项，`kbsuite.sh` 按固定清单执行已有构建命令（包括 OJW、平台知识管线、DA、LF、知识网关、企业执行和前端），这要求下方的构建工具及源码访问条件。构建失败或复查仍缺少标准镜像或必需的 DA 挂载文件时，停止启动。定制发行标签由部署包或镜像仓提供。启动时分别建立两个项目的默认网络，按所选知识模式启动管理基础服务、知识后端及适配器、知识网关和引擎、执行和用户入口；权限开启时先使 authz-admin 就绪，再启动 Manager Web。不会启动历史单容器 Swarm 或 edge。

单实例直连部署的企业版清单共 10 项：`postgres`、`redis`、`minio`（S3 兼容存储）、`identity`、`manager`、`manager-web`、`agentserver`、`gateway`、`web-server`、`user-web`。对应原生 `AGENT_RUNTIME_DEPLOY_MODE=off`，网关直连预启动的单个 AgentServer，不启动独立的 Runtime；当前部署包另设 `SANDBOX_TYPE=off`，未启用沙箱。集成层另启 14 项知识和引擎服务。切换原生多实例或沙箱模式需要额外部署对应服务并配置路由或隔离环境。

### 单机双 AgentServer（内置 Compose，可选）

默认仍为单实例。仅在 20 路等并发场景已观察到初始化排队、机器有剩余内存和 CPU 时试用。待当前对话、工具和定时任务结束，在部署目录执行：

~~~sh
export KBS_AGENTSERVER_INSTANCES=2
./kbsuite.sh plan
./kbsuite.sh up
~~~

后续升级保留同一环境变量。回退时先排空请求，设置 `KBS_AGENTSERVER_INSTANCES=1` 再执行 `./kbsuite.sh up`。首次升级会构建新版执行镜像；在相同版本上只切换数量时，替换 agentserver 和 gateway 两个服务。配置只能为 1 或 2，两端必须一致。仅重启旧容器不会更新配置。

同一容器内运行两个独立的 AgentServer 及各自的 Worker，使用不同的进程标识、WebSocket 与 HTTP 端口，共享原工作区和持久化存储。直连网关按 Web 用户固定分流，追问和中断需携带相同用户身份；同一用户的多个会话不会分散。无用户身份及非 Web 通道走主进程，不跨进程重试。任一前端进程意外退出时整组重启，未完成的请求可能中断。该模式不提供高可用，不改变模型限额，也不适用于独立 Runtime、Lite 或外部包。上线前验证本环境的工具回调、文件和定时任务。

脚本等待 Compose 健康检查、执行服务和网关监听、用户端与管理端首页以及用户上下文接口的匿名拒绝响应。内置模式还会确认两个入口都能访问身份服务的公钥接口；本地认证首次安装时以 `user1` 登录，验证能获取 WorkSwarm 助手后注销；OAuth 2.0 模式检查认证跳转入口。验证成功后不再使用初始密码做登录检查。完成后显示两个访问地址；可用 `KBS_START_TIMEOUT` 设置每阶段超时秒数，内置模式默认 600，外部包默认 240。重复启动复用容器及卷，适于恢复已停止服务；外部包的镜像升级需按下文单独执行重建。`status` 列出两组服务，`logs <服务>` 查看末尾日志，`restart <服务>` 重启指定服务，`stop` 或 `down` 停止服务并保留容器及卷。

任务栏配置仅查询用户有权访问的“我的专家”目录，同时检查 DA 健康，不等待在线市场。仅在已安装、提供方匹配且健康时显示 DeepAnalyze；每次按当前用户重新授权，不共享安装状态。

DeepAnalyze 等三方引擎通过宿主 MCP 服务 `swarm_skills` 获得与 Jiuwen 原生引擎相同的会话信息：技能库包括租户技能、任务项目内的技能（企业版仅限租户目录内的项目）、已启用插件和所选连接器自带的技能，用 `list_host_skills` 分页查看；`get_host_session_context` 返回当前专家与执行引擎、已启用插件、连接器、本助手可用模型及当前模型，只含名称、说明和版本，不含连接地址、请求头或密钥。会话开始时引擎会收到这些信息的概要；对话中切换插件或连接器后，引擎调用该工具即可读到最新状态。原生引擎同样只看到当前专家，不提供全部已安装专家的列表。

用户端“扩展”提供插件广场，只列出企业广场发布的 Agent 插件；安装后在“我的扩展 → Agent 插件”中管理，并可在对话输入框“+”的扩展面板中启用。系统插件会扩展所有用户共用的执行服务，企业版不显示；插件可以携带在执行服务上运行的连接器命令，因此企业版用户不能新建或上传本地插件。

## Windows 桌面端接入

内置企业版默认使用 `ENTERPRISE_TLS_MODE=auto`，可以省略 `IDENTITY_DESKTOP_SERVER_ORIGIN`。一键启动时，部署脚本在本机生成 CA 和服务端证书，无需查询公网 IP。HTTPS 默认复用工作台发布端口（`KBS_USER_PORT`，默认 15199），设置了 `ENT_WEB_PORT` 时优先使用该端口。需要 OpenSSL 和支持 `!reset` 的 Docker Compose。

在 Manager 的「身份中心 → 用户」中点击「桌面密钥」，选择有效期并点击「申请密钥」。填写目标用户能访问的用户端服务器 IP 或域名，支持 IPv4、IPv6 和域名。系统自动补齐 HTTPS 和桌面服务端口。管理端和用户端可以共用一个 IP 或域名，请核对用户端端口后点击「确认生成」。

已有密钥时，弹窗显示当前密钥绑定的完整地址。点击「生成新密钥」后需重新填写地址，确认生成成功后原密钥失效。地址格式错误或取消操作时原密钥仍可使用。

内置部署默认只监听本机。跨机器连接前，按访问范围配置 `ENT_WEB_BIND`，并确认防火墙和端口映射允许成员访问签发端口。身份中心只校验地址格式，域名由成员的桌面端在登录时解析。

升级时先更新部署脚本、身份中心、Manager Web 和桌面客户端，再签发新密钥。按成员签发的 v3 密钥需要支持该格式的客户端。客户端连接签发的地址，以密钥内的部署 CA 和固定证书名称校验服务端。现有固定地址的密钥仍按原地址和证书校验。切换端口或移除旧地址后请重新签发。身份中心启动时自动创建 `desktop_login_target` 表。

Windows 桌面端 1.0.30 的安装包、主程序、快捷方式、已安装应用列表、窗口和托盘统一使用企业版图标。升级时选择原安装目录。安装程序分批解压，点击「取消」后会在当前批次结束时清理临时文件并保留原版本。最后替换程序目录和登记卸载信息时，取消按钮会短暂禁用。

桌面端 1.0.28 首次启动或退出登录后，只加载本地登录页，不自动访问外部地址，也不启动本地代理。提交登录信息时，客户端连接指定的企业服务器，验证成功后再启动本地代理。如果本机保留了登录状态，启动时会自动重连上次的企业服务器。

桌面端 1.0.25 支持本机任务选用企业知识库。升级时先重建并更新 `execution` 镜像，再更新客户端。本机任务选库使用 `POST /desktop/v1/knowledge-context`，由服务端按已授权的实例、组织、助手、用户和会话隔离存储。云端专家任务仍调用原有的用户工作台接口。

使用外部 HTTPS 网关或已有 HTTP 入口时，可在仓库外的 `enterprise/enterprise.env` 或外部包的 `enterprise/deploy/enterprise.env` 指定固定地址 `IDENTITY_DESKTOP_SERVER_ORIGIN`。外部网关使用 `ENTERPRISE_TLS_MODE=gateway`，沿用网关证书和固定地址。HTTP 会明文传输凭据，公网请使用 HTTPS。参见[桌面企业版架构](../../../../desktop-enterprise/web-to-desktop.md)。

## 从干净的原生版本构建

参见 [RC2 测试报告](TEST_REPORT_RC2_20261215.md)，了解自动化回归范围、复测命令与待验收场景。

在 knowledge-scaffold 仓根目录运行。需要 Bash、Git、支持 `tarfile` 数据过滤的 Python（3.11.4+）、Node.js 22、npm 和支持命名构建上下文的 Docker Buildx。`native/Dockerfile` 用公开基础镜像、固定源码和 Swarm 锁文件生成运行依赖及企业 nginx 配置。

企业版候选组合以 JiuwenSwarm 0.2.10 的完整提交号为准。执行镜像和用户 Web 共享同一个 Swarm 归档。七仓之外另锁独立管理面的源码和镜像。

| 仓库 | 提交（短号） | 构建范围 |
| --- | --- | --- |
| jiuwenswarm | a3d90cc41 | 后端 22 份、前端 16 份补丁。支持桌面登录、项目目录与专家分流，按助手加载技能源并默认选中企业技能源。刷新模板开关，支持本地 SkillHub 登录并区分发布参数错误和登录错误；连接器广场只显示已部署插件的页签；“扩展”提供企业插件广场，三方引擎可读取会话装备 |
| agent-core | 906bf9ec5 | Python Core，2 份补丁 |
| agent-gateway | 579242552 | 企业网关，9 份补丁；原生模型目录、内容脱敏及资源发布身份传递 |
| agent-runtime | 70548ece1 | 执行镜像中的 foundation 和 management |
| agent-protocol | 908fe95ee | e2a-python-sdk，安装到基础镜像原有的可编辑导入目录 |
| agent-memory | 2e7309eed | 记忆库 |
| computer-use | c0e29a0fa | 电脑操作库 |
| agent-runtime（管理面） | e723ef740 | manager-web、manager、identity，独立镜像 |

前三仓完整提交号见 `patches/{swarm,agent-core,agent-gateway}/BASE`，其余见 `dependencies/<角色>/BASE`。知识库插件用集成仓源代码，共用 5 份补丁，Lite 额外使用 1 份。

验证资源发布时，用已登录企业账号打开本地 Skill 的发布面板。未登录 Hub 时应能预填名称和简介，正式发布仍需认证。网关从请求头获取路由身份，不将其写入发布参数；请求正文显式携带 `user_id` 时仍应拒绝请求。

Swarm 声明的网关 `2fe2096d0` 缺少管理端下发内容脱敏所需的接口。`patches/agent-gateway/SWARM_BASE` 锁定原始声明，`BASE` 锁定实际使用的企业网关。构建仍检查 Swarm 的全部六项声明、企业网关的协议和执行运行时，以及基础镜像的脱敏函数。企业网关的 Core 开发依赖不替换 Swarm 的运行依赖，升级时须联合回归。

内置首装把 `control-plane.tar` 用于身份中心、管理服务和管理前端；执行端只从 `agent-runtime.tar` 取 foundation 和 management。首装前缺少企业镜像或本地构建标记不匹配时，脚本自动构建。四个服务镜像带有源码、补丁、插件和构建输入摘要及组件名。新建容器后逐项核对七个应用服务的实际镜像 ID。内置安装按上面的增量流程切换镜像。

外部部署包沿用 `dependencies/control-plane/images.json` 的管理镜像 ID 锁。切换前可独立核验，重新发布外部管理面后需重新验收并更新镜像锁：

```bash
python kb-suite/deploy/compose/swarm/enterprise/verify_control_plane.py --manager "$MANAGER_IMAGE" --identity "$IDENTITY_IMAGE" --manager-web "$MANAGER_WEB_IMAGE"
```

**日常开发**：在 `kb-suite/deploy/compose` 下运行 `./kbsuite.sh build-enterprise`，生成 `workswarm-enterprise/` 下的 `management`、`manager-web`、`execution` 和 `user-web` 四个服务镜像及两个基础镜像（默认 `:local`）。可通过 `ENTERPRISE_TAG` 指定其他标签。该命令只构建，按下方步骤在企业 Compose 中更换镜像。内置安装日常更新直接运行无参数命令；外部包按部署配置选择镜像和重建服务。

`prepare_sources.sh` 从远程或 Git 缓存按完整提交号导出；镜像仓可用 `SWARM_URL`、`AGENT_CORE_URL`、`AGENT_GATEWAY_URL`、`AGENT_RUNTIME_URL`、`AGENT_PROTOCOL_URL`、`AGENT_MEMORY_URL`、`COMPUTER_USE_URL` 指定，`KBS_SOURCE_CACHE` 指定缓存。分支只用于寻找提交。提交缺失、归档提交号错误、Swarm 依赖声明不一致或补丁失败都会停止构建。

仅接受 `git archive --format=tar` 输出的未压缩源码包。每包及其展开内容分别不超过 512 MiB，单个文件不超过 64 MiB，最多 50,000 个条目。解包前校验提交号、相对路径和条目类型，仅允许目录与普通文件。

以下是用于排查构建问题的分步命令；日常首装直接运行 `./kbsuite.sh`。

```bash
set -eu
integration=kb-suite/deploy/compose/swarm/enterprise
build_root="$(mktemp -d)"
archives="$build_root/sources"
WEB_CHECKOUT="$build_root/web"
bash "$integration/prepare_sources.sh" "$archives"
python -B "$integration/prepare_manager.py" --archives "$archives" --desktop-only --checkout "$build_root/manager"
for stage in management manager-web execution-base user-web-base; do
  input_label="$(python -B "$integration/enterprise_images.py" "${stage%-base}")"
  docker buildx build --load -f "$integration/native/Dockerfile" --target "$stage" \
    --label "$input_label" --label "org.workswarm.enterprise.role=$stage" \
    --build-context "manager-sources=$build_root/manager" --build-context "enterprise-sources=$archives" -t "workswarm-enterprise/$stage:local" "$integration"
done
python "$integration/build_frontend.py" --archives "$archives" --checkout "$WEB_CHECKOUT"
web_dist="$WEB_CHECKOUT/jiuwenswarm/channels/web/frontend/dist"
input_label="$(python -B "$integration/enterprise_images.py" user-web)"
docker buildx build --load -f "$integration/Dockerfile.user-web" \
  --label "$input_label" --label org.workswarm.enterprise.role=user-web \
  --build-context "frontend-dist=$web_dist" \
  --build-context "user-web-config=$WEB_CHECKOUT/docker/jiuwenswarm-ee" \
  -t workswarm-enterprise/user-web:local "$integration"
```

前端脚本在新目录解压 Swarm 源码包，依次应用后端补丁中的扩展资源、User Web nginx 配置和所有前端补丁。单独验证前端时也可用 `--source "$SWARM_SRC"` 替代 `--archives "$archives"`，从本地原生 Git 仓库取得同一个固定提交。后端补丁还提供构建前端资源所需的扩展文件。脚本用 `npm ci` 安装锁定的依赖，再执行生产构建。`--prepare-only` 可只执行基线检出和补丁检查。Dockerfile 使用作为命名上下文传入的 `dist`，因此改动前端补丁后应重新执行前端构建。

打包执行镜像前构建知识库管理页面。插件命名上下文包含 `kb-manager/`。构建和迁移都验证页面入口及其脚本、样式引用。在停止旧服务前，先使用候选镜像执行 `python /opt/enterprise-migrate-plugins.py --check-only`，缺件时重新构建插件。迁移会在各自 profile 下保留旧插件备份；回退时同时恢复镜像及对应插件目录。

执行镜像从固定源码离线重装 E2A，核对模块与安装版本。底座的脱敏实现按版本、模块摘要和跨分片样例验证，变更底座时需复验。启动前按内置或外部模式检查镜像，启动后再次核对实际容器；任何不匹配均停止后续启动。

```bash
(
  cd kb-suite/swarm-kb-plugin/frontend
  npm ci
  npm run build
)
input_label="$(python -B "$integration/enterprise_images.py" execution)"
docker buildx build --load -f "$integration/Dockerfile.execution" \
  --build-context "enterprise-sources=$archives" \
  --build-context desktop-adapter=kb-suite/desktop-enterprise/server \
  --build-context da-harness=kb-suite/harness/da-harness \
  --build-context lf-harness=kb-suite/harness/lf-harness \
  --build-context application-plugins=kb-suite/swarm-kb-plugin/plugin \
  --build-context swarm-onto-experts=kb-suite/swarm-onto-plugin/experts \
  --label "$input_label" --label org.workswarm.enterprise.role=execution \
  -t workswarm-enterprise/execution:local "$integration"
docker buildx build --load -f "$integration/Dockerfile.knowledge" \
  --build-context knowledge-gateway=kb-suite/service/kb-gateway \
  -t kb-suite/kb-gateway:enterprise-local "$integration"
```

执行镜像依次安装两个 harness，应用 agent-core、Swarm、agent-gateway 补丁，再拷贝并修补知识插件。使用其他同基线的原生镜像标签时，构建执行服务或用户端时传入 `--build-arg NATIVE_IMAGE=...`。知识网关用 `--build-arg BASE_IMAGE=...` 指定相容的 kb-gateway 基础镜像。Loop Forest 的 Java 服务从 `kb-suite/service/lf-service` 随 [现有构建脚本](../../lf/build.sh) 打包，需复用与 DeepAnalyze 相同的 agent-solution 依赖版本。

部署时让企业版 `web-server`、`agentserver` 和 `gateway` 使用同一个新执行镜像，`user-web` 使用新用户端镜像，知识网关和 Loop Forest 使用对应的新镜像。沿用企业版 Identity、Manager、已授权的 Agent、数据库和对象存储。运行时注入委托密钥、模型和连接配置。若宿主从持久化 profile 加载插件，升级时需同步 `/opt/enterprise-plugins` 中的 kb-manager 到实际加载目录，并移除该目录中旧的 da-analyst 插件程序。必须分别检查执行服务与网关的持久化 profile；它们可能挂载不同的数据卷。仅更新镜像无法清理这些目录。更新后重启插件宿主，核验 `/api/application-plugins` 的菜单声明中不再包含旧插件，再用企业用户授权上下文验证知识库列表和任务入口。

### 企业版 Skill 发布与内部技能源

用户端“技能 → 我的技能 → 本地 → 技能详情 → 发布”先读取本地字段。使用外部授权模式时，企业账号须先登录，再通过 Hub 授权后检查和提交。用户端镜像与执行镜像须一起更新；代理转发登录、结果查询、回调及完成页。当前沿用上游本机浏览器回调契约，要求带端口的 localhost 或 IPv4 回环入口；登录状态保存在单个 Web 后端进程内。远程域名、多进程或多副本部署须另行验证回调地址与授权状态共享，不应将本机验收等同于远程单点登录。

管理台有四类不同操作：

1. **配置广场目录**：内置企业版首装会自动创建并引用 `corp-skills` 源，见[接入企业私有技能广场](private-hub/README.md)。接入其他广场或独立部署时，Agent资源 → 技能 → 技能源 → 新建技能源。先选 provider_type 为 `swarmskillhub`，再设置独立的 source_id（如 `corp-skills`）、模板名称、display_name、endpoint_ref（如 `https://skills.example.com`）及 allowed_hosts（实际下载域名，如 `files.example.com`）。保留 search、check_updates、get_artifact 三项能力。保存启用后，在 Agent模板 → 编辑 → 可选能力配置 → 技能源中引用并授权对应 Agent。用户切换到该 Agent，在“技能 → 技能广场”按 display_name 验收。另设 source_id 会保留默认源。源必须兼容 Hub 的目录和制品接口，普通文件目录不能直接作为技能源。
2. **自动安装给用户**：在“预置技能 → 新建预置 Skill”中选“技能包”，填写 Skill ID、可直接下载的 ZIP 地址及可选的 SHA256；或选“技能源”，填写实际 source_id、Skill ID 与版本 ID。在 Agent模板的“预置技能”中引用，切换到已获授权的 Agent 后在“我的技能 → 预置”核验。ZIP 直链须在运行端下载白名单内；表单不接收本地 ZIP。
3. **迁移模板**：预置技能列表的“导出”生成模板工作簿，目标环境通过“导入”选择原始 XLSX，预检后确认。相同配置复用，冲突须先处理。工作簿不包含技能包本体，不会自动创建技能源或给用户授权。
4. **向私有广场发布**：按[私有广场接入说明](private-hub/README.md)启用后，平台管理员打开“Agent资源 → 企业广场 → 官方快捷发布”，选择技能、插件、连接器、专家、专家团或应用的 ZIP，预检并确认发布。给用户配置入口还需完成第 1 步；专家和专家团另需加入专家包。当前 Swarm 企业版用户端不提供应用市场，网关也不转发应用市场请求，已发布的应用只在广场站点展示，企业用户暂不能安装。

技能源只控制目录与取包。发布目标由 `TEAM_SKILLS_HUB_BASE_URL` 控制；内置托管广场的执行端地址只读。用户可点“投稿到企业广场”，在浏览器中用 WorkSwarm 账号登录并投稿，由平台管理员在广场审核。登录服务默认跟随它，另设 `SKILLHUB_OAUTH_BASE_URL` 会覆盖登录地址。内部发布前须单独核实发布目标、认证模式、目录和对象存储的可达性。Hub 上架审核与管理台审批中心是不同流程。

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

网关为不带任务号的目录查询、连接器安装和插件广场请求复用每用户的 `shared_user_` 路由。该编号只负责服务调度，不是任务。执行端补丁 0009 对列出的只读目录查询，以及用户在 Web 端安装、连接、保存凭证、发起或等待授权、取消连接的操作，不用内部路由编号查询任务状态；补丁 0019 把插件广场的目录读取和用户级安装、卸载也列入例外。这些流程只匹配已认证用户本人的共享路由；显式指定任务或项目时仍检查其状态。身份、租户和所有权检查照常执行。工具调用、连接器卸载和其他写操作不在例外范围。

活动及归档任务列表过滤内部编号；网关补丁 0006 和执行端同时拒绝以内部编号为目标的删除、归档与恢复。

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

## 预置 MCP 用户身份委托

Manager 的远程预置 MCP 模板可开启「向 MCP 传递用户身份」，默认关闭。接收方标识留空时使用 MCP 名称，下游从 `X-Delegation-Token` 验签并读取平台 `sub`。静态请求头与服务端 TLS 设置保留，企业访问令牌不转发。旧员工令牌开关和列表标记已隐藏，已有配置值保持。

从 Compose 目录运行 `./kbsuite.sh trust-jwks [输出文件]` 可导出运行中企业栈的公钥；不给文件时打印到标准输出，文件已存在时拒绝覆盖，栈未启动时明确报错。下游也可读取 `https://work.example.org/.well-known/jwks.json`，执行代理 `/trust/v1/*` 仍不对外开放。接入步骤、验签代码和密钥更换处理见 [MCP 用户身份委托接入](mcp-delegated-identity.md)。本功能不依赖 OAuth handoff。

`handoff_access_token` 默认改为 `false`，省略该字段的已有配置也会关闭企业 access token 交接；显式配置 `true` 仍生效。需要员工令牌转发或让动态令牌网关收到企业令牌时，请在 `connections.json` 的对应连接中显式写入 `"handoff_access_token": true`。
