# kb-suite

## 内置部署的认证与知识权限

在 `kb-suite/deploy/compose/` 执行 `./kbsuite.sh` 或 `./kbsuite.sh up`，全新内置安装默认使用 Swarm 企业版自带认证（`local`），创建 `user1`，启动 DA 知识管线、OpenFGA、authz 和 authz-admin，网关使用 `KBGW_AUTHZ_MODE=enforce`，不启动 WeKnora 和 OJW。本地默认组织为 `workswarm`，空间为 `dap_default`，保留桌面端支持。

两个开关互相独立，可放在子命令前后：

| 设置 | 命令行 | 环境变量或 `deploy.env` | 默认值 |
| --- | --- | --- | --- |
| 认证 | `--auth local\|oauth2\|oauth2-demo`，也支持 `--auth=oauth2` | `KBS_AUTH_MODE` | `local` |
| 知识权限 | `--authz` / `--no-authz` | `KBS_KNOWLEDGE_AUTHZ=on\|off` | `on` |

命令行优先于环境变量，环境变量优先于 `$KBS_SECRETS_DIR/deploy.env`。旧变量 `KBS_LOGIN_MODE` 会报错，请改用 `KBS_AUTH_MODE`。

| 组合 | 登录方式 | 知识服务 |
| --- | --- | --- |
| `./kbsuite.sh --no-authz` | 本地账号，初始化 `user1` | WeKnora + DA + OJW |
| `./kbsuite.sh`（或加 `--authz`） | 本地账号，初始化 `user1` | DA + OpenFGA + authz + authz-admin |
| `./kbsuite.sh --auth oauth2 --no-authz` | 外部 OAuth 2.0，使用 `oauth2_userinfo` | WeKnora + DA + OJW |
| `./kbsuite.sh --auth oauth2`（或加 `--authz`） | 外部 OAuth 2.0，使用 `oauth2_userinfo` | DA + OpenFGA + authz + authz-admin |

`oauth2-demo` 是 OAuth 2.0 的本机回环模拟 IdP 变体，只暴露 OAuth 2.0 连接（不显示 OIDC），默认开启知识权限栈，并与 Swarm 原生登录共存（`IDENTITY_FEDERATION_ONLY=false`，保留 `user1`，统一使用组织 `workswarm`）。工作台 `/auth` 同时提供本地账号表单和「使用 企业登录 · OAuth 2.0 登录」按钮，模拟 IdP 登录页也提供「使用 Swarm 原生账号登录」按钮可随时切回 `/auth`。同一配置目录支持在 `local` 与 `oauth2-demo` 之间原地切换，无需清空重建；无模型配置时可使用登录演示占位配置（此时聊天和文档向量化不可用）。模拟 IdP、工作台和管理台端口分别由 `KBS_DEMO_IDP_PORT`、`KBS_USER_PORT`、`KBS_MANAGER_PORT` 设置，需互不冲突。

外部 OAuth 2.0（`oauth2`）首次配置可执行 `./kbsuite.sh configure-login`，交互终端中填写连接信息；非交互运行须提前提供 `$KBS_SECRETS_DIR/federation/connections.json`。未指定认证方式时，这个命令按 `oauth2` 检查；已选择 `oauth2-demo` 的目录沿用模拟认证。它不写模式锁。普通无参数启动不会询问登录方式。外部 `oauth2` 模式不生成 `USER_PASSWORD`，默认使用 `IDENTITY_FEDERATION_ONLY=true`；`local` 和 `oauth2-demo` 均保留本地 `user1` 账号密码。OAuth 的组织 ID 来自连接配置（`oauth2-demo` 默认 `workswarm`），Manager 和知识权限服务使用相同组织。

首次 `up` 将认证和知识栈分别保存在 `enterprise/login-mode`、`enterprise/knowledge-mode`。以后未指定开关时沿用记录，同一目录允许在 `local` 与 `oauth2-demo` 之间原地切换，与外部 `oauth2` 或知识权限栈冲突的显式设置会报错。旧版安装没有锁文件时视为 `local`；若有 `authz.ready`，知识栈沿用 `on`，否则检测到 `prepared`、`projects.json`、`releases/history.json` 或 `weknora.ready` 时沿用 `off`，不会因新默认值而切换。只有没有安装痕迹和知识模式锁的全新安装才默认 `on`；原有本地安装可原地升级。切换到外部 `oauth2` 或更换知识权限栈请使用独立配置目录、项目名、端口和数据卷。`plan` 只预览，不写锁文件、凭据或演示配置。

知识权限栈默认开启，使用 `KBGW_AUTHZ_MODE=enforce`，初始化当前组织和 `dap_default`，停用 WeKnora/OJW；权限关闭时管理页的 `/admin/authz/` 返回 404，Manager Web 无需解析未启动的权限服务。控制面镜像同时包含桌面、OAuth 和知识权限能力，按运行配置启用；保留 `desktop-https` 与桌面网关配置。

以下外部部署包的 `enterprise-start.json` 和手动组件说明仍适用；外部包可单独挂载 OAuth 连接，不要求启用知识权限。内置部署无需为了开启权限手动设置 `knowledge_backends`。


知识网关（kb-gateway）、知识后端适配服务与 JiuwenSwarm 集成件。问答统一从「任务」进入；知识库页面支持 WeKnora、DA 知识管线和 OJW-Knora。

- `contracts/knowledge-provider/v1/`：知识后端统一接口集（每个基础后端实现，kb-gateway 调用）
- `contracts/swarm-trust/v1/`：多人共用时「替谁办事、能做什么」的约定（身份断言、委托令牌、代理入口、治理接口）
- `contracts/ontology-package/v1/`、`ontology-agent/v1/`、`ontology-data/v1/`、`modeling-agent/v1/`、`consumer-agent/v1/`：本体包智能体（建模、消费）的登记表、运行、数据服务和两个适配服务的接口
- `service/`：后端服务
  - `kb-gateway/`：对外的唯一知识接口——知识库页的管理接口、DA 工具接口、MCP，按知识库路由到各个知识后端；可信层打开时按委托令牌和知识库权限判定
  - `kb-auth/`：登录服务，给 edge 签发身份断言（只在可信层打开时部署）
  - `weknora-adapter/`：把 WeKnora 接成知识后端（ID 前缀 `wk_`）
  - `da-kb-adapter/`：把 DA 知识管线（平台知识服务，提供 DeepAnalyze 的 `/api/knowledge/*`）接成知识后端（部署时 ID 前缀 `dap_`）
  - `ojw-knora-adapter/`：把 OJW-Knora 接成知识后端（部署时 ID 前缀 `ojw_`）
  - `provider-kit/`：适配服务共用的鉴权、ID 前缀、错误格式、文本结构和解析客户端
  - `lf-service/`：把 agent-solution 的 Loop Forest 包成 DA 兼容的 HTTP 服务
  - `onto-hub/`：本体包服务——本体包登记表，建模、消费两个智能体的运行编排、卡片和证据
  - `onto-data/`：数据服务——连接器、映射、试查，以及消费端查数用的数据网关
  - `modeling-adapter/`、`consumer-adapter/`：把 knowledge-scaffold 的建模服务（onto-modeling）、agent-solution 的消费端接成上面两份智能体契约
  - `onto-kit/`：这几个服务共用的服务密钥、委托令牌、错误格式和事件流
- `harness/`：openJiuwen harness provider
  - `da-harness/`：把 DeepAnalyze-Java 包成 harness provider（入口点 `deepanalyze`）
  - `lf-harness/`：Loop Forest 的 harness provider（入口点 `loopforest`）
- `swarm-kb-plugin/`：JiuwenSwarm「知识库」管理插件；DeepAnalyze 问答通过任务入口使用
- `deploy/compose/`：Docker Compose 部署清单和构建脚本，说明见其中的 `README.md`；[企业版开发](deploy/compose/swarm/enterprise/README.md)统一使用 `build-enterprise` 和七仓固定基线；profile `onto`（`onto/`）部署本体包智能体和它们驱动的建模、消费、评测栈

知识库页左栏是目录树（知识库为根，选中的知识库展开成文件夹树），首页显示文档到分块、生成问题、Wiki 页的数字和各状态的文件数，文件夹页列出这一层的文件，筛选时包括子文件夹。右上角的「上传」把文件、文件夹（保留相对目录）、网页或文本放进当前文件夹，旁边的检索框做检索测试，并在目录树上标出命中所在的文件夹。页面的完整说明见 `swarm-kb-plugin/README.md`。

设计文档见 `docs/`，架构决策见 `docs/decisions/`。第三方代码来源见 `NOTICE`。

## 系统使用手册

内置企业版在 DA、模型及强制授权可用时自动部署「Knowledge Swarm使用手册」。每个组织共享同一版本的 6 篇 Markdown 指南。有效成员可以查阅、检索、引用及下载原文件。参见[企业版部署说明](deploy/compose/swarm/enterprise/README.md)、[快速上手](service/kb-gateway/kb_gateway/manual/01-快速上手.md)、[解析组件配置](service/kb-gateway/kb_gateway/manual/04-解析组件配置.md)、[文件格式速查](service/kb-gateway/kb_gateway/manual/05-文件格式速查.md)和[常见问题](service/kb-gateway/kb_gateway/manual/06-常见问题.md)。

维护手册时直接修改[六篇源文档](service/kb-gateway/kb_gateway/manual/)。部署会根据实际文件内容识别新版本。详见[内容更新与离线交付](deploy/ks-offline/README.md#使用手册更新)。

## 测试

Python 包要求 3.11 及以上，各包独立安装：

```bash
cd kb-suite/service/kb-gateway && pip install -e '.[dev]' && python -m pytest -q
cd kb-suite/service/kb-auth && pip install -e '.[dev]' && python -m pytest -q
# 通用解析、正文窗口、锚点和逐行查找由 provider-kit 提供
cd kb-suite/service && pip install -e './provider-kit[dev]' -e './weknora-adapter[dev]' -e './da-kb-adapter[dev]' \
  -e './ojw-knora-adapter[dev]' \
  && (cd weknora-adapter && python -m pytest -q) && (cd da-kb-adapter && python -m pytest -q) \
  && (cd ojw-knora-adapter && python -m pytest -q)
cd kb-suite/harness/da-harness && pip install '.[dev]' && python -m pytest -q tests
cd kb-suite/harness/lf-harness && pip install ../da-harness '.[dev]' && python -m pytest -q tests
cd kb-suite/swarm-kb-plugin/frontend && npm ci && npm test && npx tsc --noEmit && KB_APP=kb npx vite build --outDir /tmp/kb-manager
# 本体包智能体：onto-kit 先装，各服务再各自装
cd kb-suite/service/onto-kit && pip install -e '.[dev]' && python -m pytest -q
cd kb-suite/service/onto-hub && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
cd kb-suite/service/onto-data && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
cd kb-suite/service/modeling-adapter && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
cd kb-suite/service/consumer-adapter && pip install -e ../onto-kit -e '.[dev]' && python -m pytest -q
# 部署脚本里的 seed-onto 和服务账号脚本
cd kb-suite/deploy/compose/onto && pip install pytest httpx && python -m pytest -q tests
```

`service/lf-service` 依赖 openJiuwen 的 Java 构件，要先跑过 `deploy/compose/kbsuite.sh build-da`，再在 `kbs-m2` Maven 卷里执行 `mvn test`。
