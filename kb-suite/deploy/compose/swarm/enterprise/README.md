# Enterprise integration build

This build applies enterprise-specific patches to the native enterprise image.
It does not modify the upstream Swarm or Python agent-core checkout. The existing
personal-edition patch chain remains independent.

Build contexts `da-harness` and `lf-harness` point to their corresponding
directories under `kb-suite/harness`. The native image must contain the exact
source revisions recorded by the patch baselines. A failed patch application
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
with `python -m unittest discover -s tests`. Frontend bridge tests live in the
frontend patch; harness tenant and selection tests live with `da-harness`.

## 从干净的原生版本构建

在 knowledge-scaffold 仓根目录运行下列 Bash 命令。需要 Git、Python 3、Node.js 22、npm 和支持命名构建上下文的 Docker Buildx。设置 `SWARM_SRC` 指向原生 jiuwenswarm 本地仓库，`WEB_CHECKOUT` 指向一个待创建的临时目录。三个原生源码基线分别记录在 `patches/{swarm,agent-core,agent-gateway}/BASE`。提供的企业 execution 基础镜像需要包含这三个版本的源码及其运行依赖，用户 Web 基础镜像需要包含对应的企业 nginx 配置。

```bash
set -eu
: "${SWARM_SRC:?set native source path}" "${WEB_CHECKOUT:?set new checkout path}"
integration=kb-suite/deploy/compose/swarm/enterprise
python "$integration/build_frontend.py" --source "$SWARM_SRC" --checkout "$WEB_CHECKOUT"
web_dist="$WEB_CHECKOUT/jiuwenswarm/channels/web/frontend/dist"
docker buildx build --load -f "$integration/Dockerfile.user-web" \
  --build-context "frontend-dist=$web_dist" -t workswarm-enterprise/user-web:local "$integration"
```

构建脚本从指定提交创建独立 checkout，依次应用 Swarm 后端补丁和所有前端补丁。后端补丁还提供构建前端资源所需的扩展文件。脚本用 `npm ci` 安装锁定的依赖，再执行生产构建。`--prepare-only` 可只执行基线检出和补丁检查。Dockerfile 使用作为命名上下文传入的 `dist`，因此改动前端补丁后应重新执行前端构建。

打包执行镜像前构建知识库管理页面。插件命名上下文包含 `kb-manager/`。

```bash
(
  cd kb-suite/swarm-kb-plugin/frontend
  npm ci
  npm run build
)
docker buildx build --load -f "$integration/Dockerfile.execution" \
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
