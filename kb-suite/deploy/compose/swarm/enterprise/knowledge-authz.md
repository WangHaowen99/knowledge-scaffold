# 企业知识权限部署与验收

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


适用阶段 1A、1B、2 和 2.1。企业组织 `group_id` 对应知识租户。用户可以属于多个组织，每次请求只使用当前组织。Identity 维护企业账号和组织，Manager 提供后台入口，知识平台管理资源归属、知识管理员范围、建库范围和内容授权。

## 阶段 2.1 统一部署

!749 增加了内置企业版的首装、增量升级和回退。全新内置首装默认使用 DA 知识权限栈和原生管理镜像；`--no-authz` 关闭权限并选择旧版三后端。已有安装沿用原模式。外部包可按下文使用 `enterprise-start.json` 选择部署包及后端，或按 [Lite 单机联调说明](lite.md) 部署。两种部署的镜像校验和回退方式不同，配置目录应分开。

- [官方集群工具](https://atomgit.com/openJiuwen/agent-runtime/tree/70548ece15a0080da705237ae5900883678f1940/deploy/jiuwenswarm-ee)使用 Kubernetes 或 OpenShift 模板，按服务引用镜像。[快速上手](https://atomgit.com/openJiuwen/agent-runtime/blob/70548ece15a0080da705237ae5900883678f1940/docs/jiuwenswarm-ee/zh/快速开始/快速上手.md) 的示例包是 0.0.12g。
- [官方单机 Lite 工具](https://atomgit.com/openJiuwen/agent-runtime/tree/702efc3f1b6ce141fc00359d8a111ea411bf23ca/deploy/jiuwenswarm-ee-lite) 提供服务启动函数。[单机联调说明](lite.md)记录了如何与 !746 联合基线、知识插件、Manager 和 DA 配合使用。已验证单机知识权限链路，原生 Compose 部署需要单独验收。

在 `kb-suite/deploy/compose` 下操作。准备 [企业版外部部署包、企业账号和模型配置](README.md)，使用支持 `configs.content`、`!reset` 和 `up --wait` 的 Docker Compose。外部部署包需提供已初始化的企业数据库、管理端及用户端发布端口。执行端和用户端从固定源码构建。模型地址和凭据由仓库外的 `secrets.env` 提供。初次启用请用独立项目、空授权卷及合成数据。在已有部署启用前先备份数据库、记录原镜像和配置。不要同时启动占用相同项目或端口的两套环境。

1. 在 `$KBS_SECRETS_DIR/enterprise-start.json` 中保留原有部署包路径，增加后端选择。以下示例同时启用 DA 和 WeKnora。

```json
{"bundle":"enterprise","knowledge_backends":["dap","weknora"]}
```

2. 从 `dap`、`weknora`、`ojw` 中任选一个或多个，不能重复。只用 WeKnora 时填 `["weknora"]`。网关按 DA、WeKnora、OJW 的顺序选择第一个已启用的后端作为默认后端。DA 和 WeKnora 由平台管理，OJW 始终只读。空数组、未知后端或已有 `enterprise-authz.env` 却未指定后端都会阻止启动。旧部署两项都没有时保留原有行为。
3. 运行以下命令。初始化只补齐缺项，服务密钥保存在仓库外，禁止提交。已有数据库沿用其原密码。按 [RC2 镜像核验说明](README.md) 先验收带权限补丁的三个管理镜像并更新部署副本的 `dependencies/control-plane/images.json`。原生镜像的 ID 不能用于已打补丁的镜像。启动脚本会在启动前和启动后分别核验本机镜像与实际容器，发现不一致就停止。

```bash
./kbsuite.sh bootstrap-enterprise-authz
./kbsuite.sh up
./kbsuite.sh status
```

4. `up` 自动计划缺失的标准镜像。修改源码或补丁后主动运行 `./kbsuite.sh build-enterprise-authz` 重建 Identity、Manager、权限服务和网关，运行 `./kbsuite.sh build-enterprise-plugins` 重建执行端、知识插件和用户端，然后再执行 `up`。两项构建都沿用 !746 的固定版本。管理面使用 [control-plane](dependencies/control-plane/BASE)，执行端使用 [agent-runtime](dependencies/agent-runtime/BASE)。管理镜像使用上游 Dockerfile 和 [管理补丁装配脚本](prepare_manager.py)。镜像默认使用独立的 `knowledge` 标签。自定义标签请提前构建。原生包若挂载自己的 Manager Nginx 模板，请确保已合入[同源配置](patches/manager-web/README.md)。
5. 启动过程先检查两个项目的网络、挂载和密钥，再启动身份服务、权限数据库、迁移、OpenFGA、授权服务和管理页。首次启动 DA 会初始化表、模型、自动处理和中文检索。已有模型的数据库保留原配置。WeKnora 的初始化见[接入 WeKnora](#接入-weknora)。网关使用 `enforce` 模式和独立状态卷。切换后端前先按旧配置运行 `./kbsuite.sh stop`，再修改后端列表、重跑 `bootstrap-enterprise-authz` 并启动，避免遗留运行中的后端。停止不会删除卷。
6. 在 Manager 检查「知识权限管理」和角色分配，在 Swarm 核对组织切换、授权、检索和下载，按下文的步骤复验。回退时先停止本次部署，恢复升级前匹配的镜像、配置与卷。升级前没有归属登记的库仍需人工确认。请勿把旧数据库直接当作新的授权数据源。

维护补丁时更新 [PATCHES.md](PATCHES.md)。在 Compose 目录运行 `python3 -m pytest -q tests` 对照台账、基线和部署行为。确认上游版本原生覆盖后，按台账逐份移除补丁并保留回归用例。

## 手动分组件部署

1. 从 Compose 目录导出同一份管理源码。按下列命令创建新的临时构建上下文，脚本校验 SHA 后按序应用三份管理补丁并装配同源代理。

```bash
set -eu
work="$(mktemp -d)"
bash swarm/enterprise/prepare_sources.sh "$work/archives" --manager-only
python3 swarm/enterprise/prepare_manager.py --archives "$work/archives" --checkout "$work/agent-runtime"
```

2. 重新构建或安装三个组件。按 [Manager 集成说明](patches/manager-web/README.md) 配置同源代理与角色。Identity 新增内部只读接口 `POST /v1/internal/knowledge/members`，只供授权服务和管理服务访问。在外部入口禁止转发该路径。只提交一个组织及 1 到 128 个候选用户 ID，返回有效在组用户的 ID 和状态。未配置服务密钥时接口拒绝请求。不要把服务密钥交给浏览器或写入日志。
3. 用独立卷启动 [企业授权服务](../../../../../authz/deploy/compose.yaml) 和 PostgreSQL、OpenFGA。不要共用个人版的授权数据库。授权服务启动时执行数据库迁移并检查模式。配置独立的 access、admin 两类密钥，使用受保护的网络连接。
4. 按 [企业构建说明](README.md) 构建执行镜像和用户 Web。执行镜像应用插件补丁，用户 Web 应用知识库发现补丁。网关启用可信委托和企业授权。在 `enterprise-backends.json` 中只登记已启用的后端，DA、WeKnora、OJW 的前缀分别为 `dap_`、`wk_`、`ojw_`。持久化企业专用状态目录，避免复用旧网关数据库。
5. 部署 [管理服务](../../../../service/authz-admin/README.md) 和 Manager Web。将 `/admin/authz/` 转发到管理服务，使用 HTTPS 同源页面和受信代理。使用 `platform_admin` 或显式指定的知识管理角色识别平台管理员。给只管理部分资源的用户分配 `scope=user` 的 `knowledge:read` 入口，再由平台知识管理员指派组织范围、由组织知识管理员指派 DA 空间范围。请勿使用 admin 范围角色代替入口权限。

## 配置对应关系

| 服务 | 配置 | 取值和用途 |
| --- | --- | --- |
| Identity | `IDENTITY_KNOWLEDGE_MEMBERSHIP_KEY` | 只读成员核验密钥。与下面两个 membership 配置使用同一份服务凭据 |
| authz | `AUTHZ_ENTERPRISE=true`、`AUTHZ_IDENTITY_URL`、`AUTHZ_MEMBERSHIP_KEY` | Identity 根地址不含 /v1。企业模式缺少有效配置会阻止启动 |
| authz | `AUTHZ_ENABLED_BACKENDS` | 启动器把 `knowledge_backends` 用逗号连接后注入，例如 `dap,weknora`。只为启用的后端创建默认空间并显示空间和知识库 |
| authz | `AUTHZ_KEYS` | `gateway=AUTHZ_ACCESS_KEY:access;admin=AUTHZ_ADMIN_KEY:admin`。两个环境变量分别注入不同凭据 |
| kb-gateway | `KBGW_ENTERPRISE=true`、`KBGW_AUTHZ_MODE=enforce`、`KBGW_AUTHZ_URL`、`KBGW_AUTHZ_KEY` | 指向企业 authz，使用 access 密钥 |
| kb-gateway | `KBGW_TRUST_MODE=required`、`KBGW_TRUST_JWKS_URL` | 指向企业 web-server 的公钥集。签发者和受众与企业委托一致 |
| kb-gateway | `KBGW_BACKENDS_FILE`、`KBGW_KEYS`、`KBGW_STATE_DIR` | 后端前缀、插件密钥和任务绑定见 [网关说明](../../../../service/kb-gateway/README.md) |
| authz-admin | `AUTHZ_ADMIN_ENTERPRISE=true`、`AUTHZ_ADMIN_MANAGER_URL`、`AUTHZ_ADMIN_IDENTITY_URL`、`AUTHZ_ADMIN_MEMBERSHIP_KEY` | 以管理面会话核验身份及入口权限。受限账号通过内部接口核验授权候选人 |
| authz-admin | `AUTHZ_ADMIN_AUTHZ_URL`、`AUTHZ_ADMIN_AUTHZ_ADMIN_KEY`、`AUTHZ_ADMIN_PLATFORM_ROLE_IDS` | 指向企业 authz，使用 admin 密钥。上游预置平台角色可填 `platform_admin` |
| authz-admin | `AUTHZ_ADMIN_WEKNORA_ADAPTER_URL`、`AUTHZ_ADMIN_WEKNORA_ADAPTER_KEY` | 仅启用 WeKnora 时注入。通过默认网络访问 `weknora-adapter:8080`，使用与 `KBGW_WEKNORA_ADAPTER_KEY` 相同的普通适配器密钥 |

`off` 和 `shadow` 仍要求有效企业委托及组织成员资格。它们只使用本地已登记的私有库所有权决定是否可读。切换模式前核对资源归属。停机回退时恢复对应镜像和独立数据卷，不能把企业请求转给个人版服务。

## 接入 WeKnora

1. 先选中 `weknora`，再运行 `bootstrap-enterprise-authz`。脚本在 `gateway.env` 中补齐普通适配器密钥，在 `weknora.env` 中生成数据库、Redis、应用和服务账号所需的凭据。未选中时不需要 `weknora.env`，管理页也不显示「WeKnora 模型」。
2. 首次 `up` 使用独立的 WeKnora 实例。脚本创建服务账号，生成一个全权限 `WEKNORA_API_KEY`，注册 Chat 和 Embedding 模型，将密钥、`WEKNORA_CHAT_MODEL_ID` 和 `WEKNORA_EMBEDDING_MODEL_ID` 写入 `weknora.env`。模型地址和密钥默认取自 `secrets.env` 的 `KBS_LLM_BASE_URL` 和 `KBS_LLM_API_KEY`。脚本写入 `WEKNORA_DISABLE_REGISTRATION=true` 关闭自助注册，重新加载应用配置，再启动适配器。重试会复用已有密钥和模型 ID。不要把全权限密钥交给管理页或网关。
3. 网关登记 `weknora`，设置 `id_prefix` 为 `wk_`、`authz` 为 `true`。平台 `authz` 统一管理空间、建库和内容权限。企业编排忽略 `weknora-authz.env`，强制关闭旧版只读权限同步和多租户密钥通道。适配器只在内部网络提供服务。
4. 平台知识管理员在 Manager 的「知识权限管理 → WeKnora 模型」配置 Chat 和 Embedding 模型，分别测试连通性。分块和 Wiki 仍按知识库配置。在工作台建库并上传合成资料，核对授权前后检索、下载和撤权结果。

## 接入 DA 知识管线

1. 先备份企业授权数据库。更新授权服务，确认 `008_enterprise_da.sql` 执行成功，保留原有库和阅读成员。知识授权组和文档元数据只属于当前租户。OpenFGA 判定库级入口，授权服务在 PostgreSQL 中核验成员和文档特例，单篇授权只能访问相应文档。
2. 在 Compose 目录按 `kbsuite.sh build-dap` 和 `up-dap` 的步骤准备 DA 独立数据库、知识服务和适配器。和现有企业网关分开部署时，只启动 `dap-postgres`、`dap-knowledge`、`dap-adapter`。检查中文分词、自动处理、1024 维向量服务及摘要服务。仅允许网关调用适配器。DA 数据库和内部知识接口不得对终端用户开放。
3. 在企业网关登记 `dap`，使用前缀 `dap_` 和 `authz: true`。企业网关与适配器的凭据须匹配。确认网关使用 `enforce`。更新插件时按顺序应用包括 `0005-enterprise-da-space.patch` 在内的插件补丁，重新构建知识库前端和管理页。
4. 在 Manager 的「知识权限管理」选定组织。初始默认空间允许全员建库。进入「知识空间」可改成指定成员或授权组。指定名单为空时无人可建。单个可选空间直接显示目标，多个空间需要用户选择。网关提交时、授权服务登记时均复核。旧客户端只有在可选空间唯一时才能省略目标。
5. 用同一组织两个成员验证实际授权。准备两份含同一检索词的资料，其中一篇预先断开继承。在「知识库授权」给另一位成员分配阅览者。核对列表、检索、引用、原件和撤销后的结果。管理页只提供整库设置，历史文档例外可通过既有受信接口和集成测试核对。

受限列表和统计需要按页读取并过滤。检索候选有上限，过滤后返回数量可能少于请求值。DA 已建库而授权登记失败时，先人工核对归属再补登记。上传后登记失败时，可通过可信列表同步补齐。删除发生在 DA 和授权服务两个系统，失败时应核对管理页是否仍有旧记录。

## 知识角色与共享

菜单、管理范围、建库权和内容权限分别核验。启用的账号加入有效组织后，刷新管理页即可选人，无需登录知识插件或建库。未绑定组织的账号不会进入名单。登记成员不会单独授予权限，已有的组织全员策略随登记生效。管理服务加载候选和保存授权时仍向 Identity 复核组织成员资格。

Identity 在用户或组织写入成功后，向 `IDENTITY_KNOWLEDGE_AUTHZ_URL` 指定的企业授权服务发送刷新通知。通知不携带成员名单。Authz 启动时补齐历史成员，接收通知后重新读取目录，默认每 300 秒校对一次（`AUTHZ_DIRECTORY_SYNC_SECONDS`）。目录读取失败时保留已有名单，最多 30 秒后重试。首次访问知识服务仍可补登记。

目录同步只读取有效的组织和用户 ID。离组或停用时暂停相应权限，重新入组或启用时恢复仍存在的授权。Authz 管理员显式移除或禁用的成员不会被同步恢复。仅允许受信服务访问 Identity 的 `POST /v1/internal/knowledge/directory` 和 Authz 的 `POST /enterprise/v1/directory/refresh`，两者沿用成员核验的服务凭据，禁止外部代理转发。

| 管理入口 | 可操作范围 |
| --- | --- |
| 知识库授权 | 选择组织、空间和库。按成员或授权组分配、变更和移除管理员授权。三级知识管理员均可在管理范围内逐条收回所有者共享。「查个人权限」列出整库动作、组路径和可建库空间。单篇例外单独判定 |
| 知识空间 | 平台或组织管理员维护 DA 和 WeKnora 空间，空间管理员仅设置受管空间的建库范围 |
| WeKnora 模型 | 仅启用 WeKnora 时向平台知识管理员开放 |
| 知识角色 | 平台维护通用模板，组织可复制模板或自建角色。分配时保存角色 ID 与版本。编辑不改变旧授权，停用收回该角色各版本授权，重新启用须重新分配 |
| 授权组 | 平台或组织管理员维护本组织成员和子组。移出组后失去该路径的授权，其他授权仍有效 |
| 共享策略 | 初始关闭所有者共享。组织设置接收对象、权限点和可用角色。空间可继承或收窄。先预览影响，再确认保存。共享变化后需重新预览 |
| 管理范围 | 只有平台可任免组织管理员，平台和组织管理员可任免范围内的空间管理员。切换组织后重新核验 |
| 操作审计 | 权限变更、访问记录各显示当前管理范围内最近 100 条。按范围筛选后再截取。上级收紧共享或停用角色时，受影响的库可查撤权明细 |

新库默认私有，创建者取自企业委托。所有者在工作台进入自己的 DA 库，点击「共享」。可以向策略开放的成员、授权组或动态组织全员共享。完整角色超过上限时拒绝提交。策略收紧只收回超限的所有者共享权限，之后放宽不会恢复旧授权。管理员分配、所有权和文档例外分别保留。

管理员在「访问名单」找到来源为「所有者共享」的记录，点击「收回共享」，核对接收对象、共享人和权限后确认。只收回选中的一条共享。向组或全员共享时，收回该条会影响该组的全部成员（含子组）或组织全员。其他途径获得的权限仍然有效。操作审计保留执行管理员、原共享人、接收对象、角色版本和收回的权限。所有者之后仍可按现行策略重新共享。

六项权限及网关动作见[知识网关说明](../../../../service/kb-gateway/README.md)。仅上传可新增资料，同名文件另存。下载、更新和删除均依赖阅读。DA 更新支持单篇重新解析，配置限库名和说明。DA 暂不提供原位覆盖、网址上传、按库修改检索和模型参数。删除资料与删除整库分开判定。

## 升级与回退

1. 暂停写入，备份授权 PostgreSQL、对应的 OpenFGA 数据和模型、网关状态与 DA 数据。记录程序和配置版本。先用备份副本验证迁移。
2. 授权服务启动时按顺序执行 SQL。009 新增知识角色版本、库级授权和共享策略，保留旧整库阅览者、下载者及文档例外。首次用新版修改某条旧整库授权时，仅替换该库对应主体的管理授权。固定权限点随 OpenFGA 模型部署，后续配置业务角色不改模型。
3. 同步更新授权服务、管理服务、网关、DA 适配器和知识插件。确认授权服务就绪、旧例外、检索和下载判定正确后再开放写入。对旧库升级与重启的实测用例见 `authz/tests/test_enterprise_da_integration.py`。
4. 回退时先停止写入，保留升级后的数据副本，逐项核对升级后的授权与文件变更。使用同一时间点的备份一起恢复数据库、OpenFGA、网关、DA、应用和配置。仅切换旧模型无法解释新授权。开放前复核撤权、组织隔离与历史例外。

## 验证与限制

- 使用两个合成账号加入同一组织，其中一个同时加入第二个组织。保持新账号未登录，刷新 Manager，在知识空间、授权组和知识库授权中选择并保存成员。验证第二个组织只能选择其在组成员。离组或停用后重试并确认后续访问被拒绝。
- 在已核对隔离的测试实例上准备三个不同的库，使用受信服务登记核实的所有者。只在受控测试中为 OJW 预置专属只读样本。适配器使用服务凭据，当前实现无法替代 OJW 原生用户 ACL 校验。生产数据在完成原生权限同步与验证前不应登记开放。历史无归属库保持不可见。
- 使用三个上下文分别检索和打开原文。核对无组织、跨组织和同组织未授权的拒绝结果。查看「操作审计」，必要时在服务日志中按请求标识对应授权和业务结果。
- 通过 Manager 验证平台、组织、空间管理员和仅有入口资格的账号。尝试跨组织授权、查看原文、授予与撤销 DA viewer。管理角色本身不授予内容权限。
- 在独立空库及独立 OpenFGA store 上运行 `authz/tests/test_enterprise_integration.py`。为测试进程配置 `AUTHZ_TEST_ENTERPRISE_URL`、两类服务密钥、`AUTHZ_TEST_TENANT`、`AUTHZ_TEST_OTHER_TENANT`、`AUTHZ_TEST_OWNER` 和 `AUTHZ_TEST_READER`。两名用户均须在两个组织内有效。测试会写入合成授权记录。
- 任务状态、报告读取、取消和分片上传由网关核验。已在后端执行的任务不会因撤权自动停止。跨服务建删库若登记失败需对账，勿自动认领同名历史库。
