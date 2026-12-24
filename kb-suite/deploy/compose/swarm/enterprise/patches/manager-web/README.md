# Manager Web 知识权限管理集成

登录 Manager 后，打开 **身份中心 → 知识权限管理**。Manager 路由为 `/manager/knowledge-authz`，iframe 固定加载 `/admin/authz/`。中文文案来自本地语言包，页面字体使用系统字体。保留原有语言切换。

## 准备管理端源码

Identity、Manager Server、Manager Web 共用 !746 的 [管理面基线](../../dependencies/control-plane/BASE)。在集成仓库根目录用 `prepare_sources.sh` 已导出的归档目录作为 `ARCHIVES`，其中须有原始 Git 归档 `control-plane.tar`。以下命令只准备构建上下文。

```sh
set -eu
integration=kb-suite/deploy/compose/swarm/enterprise
work="$(mktemp -d)"
runtime="$work/agent-runtime"
python3 -B "$integration/prepare_manager.py" --archives "$ARCHIVES" --checkout "$runtime"
```

[`prepare_manager.py`](../../prepare_manager.py) 调用 `pinned_sources.extract_source` 校验并解包，再按下表应用补丁、装配同源代理。传给 `--checkout` 的路径必须尚不存在。成功后直接使用 `$runtime` 作三个镜像的构建上下文，Dockerfile 均在 `$runtime/docker/jiuwenswarm-ee/`。Identity 和 Manager Server 需要传入对应的 `BASE_IMAGE`，基础镜像定义在同目录的 `base/` 下。

## 补丁与上游跟踪

两种构建均包含桌面、OAuth 2.0、私有技能广场和 MCP 员工令牌支持；相应功能需显式配置后启用。`--desktop-only` 仅跳过知识权限补丁和同源代理，保留其余能力。装配顺序如下。

| 顺序与文件 | 作用 | 适用模式 |
| --- | --- | --- |
| 1. `manager/0001..0003` | 桌面密钥、管理台入口和静态 Runtime | 两种模式 |
| 2. [Identity 0002](../identity-center/0002-userinfo-federation.patch) | 注册 OAuth 2.0 UserInfo 提供方 | 两种模式 |
| 3. [Identity 0003](../identity-center/0003-federated-user-id-strategy.patch) | 外部主体 ID 与仅联合登录模式 | 两种模式 |
| 4. [Identity 0004](../identity-center/0004-employee-entry.patch) | 员工直接登录与退出跳转 | 两种模式 |
| 5. [OAuth 连接器](../../federation/oauth_userinfo.py) | 复制到 Identity 的 federation 模块 | 两种模式 |
| 6. [Identity 0001](../identity-center/0001-knowledge-members.patch) | 核验组织成员并返回可选显示标签 | 默认模式 |
| 7. [Web 0001](0001-manager-web-knowledge-authz.patch) | 知识管理页面、角色编辑与导航 | 默认模式 |
| 8. [Server 0002](0002-manager-server-knowledge-entry.patch) | 注册用户范围的入口权限 | 默认模式 |
| 9. [同源代理](authz-admin.nginx.conf.template) | 在 SPA 回退前挂接管理页面及 API | 默认模式 |
| 10. [Web 0003](0003-manager-web-private-skillhub.patch) | [可选私有技能广场](../../private-hub/README.md) | 两种模式 |
| 11. [Web 0004](0004-manager-mcp-user-token.patch) | MCP 员工令牌校验；界面由 0005 隐藏 | 两种模式 |
| 12. [Web 0005](0005-manager-mcp-delegated-identity.patch) | MCP 身份委托开关、接收方校验，保留隐藏的旧员工转发值 | 两种模式 |
| 13. [Web 0006](0006-manager-preset-catalog.patch) | 企业广场独立菜单与预置目录同步；托管广场启用同步卷 | 两种模式 |

升级时以执行端选定的同一份归档复测。只有在上游能力和回归测试均覆盖对应行为后，才能移除相应补丁并同步更新脚本中的补丁清单和装配测试。

Identity 的 `POST /v1/internal/knowledge/members` 只接收一个组织和 1 到 128 个候选 ID。`POST /v1/internal/knowledge/directory` 每次扫描最多 256 条组织关系，只返回有效组织和成员 ID。运行时注入 `IDENTITY_KNOWLEDGE_MEMBERSHIP_KEY`，与授权服务和管理服务的内部查询配置一致。Manager 的 `/idp/v1/` 代理不得转发内部接口。配置 `IDENTITY_KNOWLEDGE_AUTHZ_URL` 后，用户和组织变更会触发授权服务刷新目录。

## 最小权限角色

1. 部署新构建的 Web 和更新后的 Manager Server，确认服务加载新代码后重启 Manager Server。启动时 `init_all_tables` 调用 `seed_authz_defaults`，登记 `scope=user` 的 `knowledge:read`。无需手写 SQL。补丁不自动创建角色或指派账号。
2. 在「身份中心 → 角色 → 新建角色」中，将角色类型从默认值改为 **user**，例如角色 ID 填 `knowledge_entry`。在「权限点 → 知识管理」中仅勾选「进入知识权限管理」，保存并指派。对应的角色创建请求体如下。

```json
{"role_id":"knowledge_entry","name":"知识权限管理入口","scope":"user","permission_ids":["knowledge:read"]}
```

3. 仅持有该角色的用户重新登录时，`/api/v1/authz/me` 应返回 `manager_access=true`、`is_platform_admin=false`，默认进入 `/manager/knowledge-authz`。角色停用后，重新检查入口资格。非平台管理员已有角色查看或审批查看权限时，默认依次优先转到角色页或审批页。

上游会将任何启用的 `admin` 范围角色视为平台管理员。新权限仅能绑定到 `user` 角色，预置平台管理员播种也会跳过此权限。验收账号若另有 `admin` 角色，原有管理员权限仍有效。请勿把 `knowledge:read` 或入口角色加入 authz-admin 的平台知识管理员映射，知识库阅读、管理权限由服务端另行判定。

## 会话与权限

Manager Web 与企业版 authz-admin 必须使用相同的协议、主机和端口。生产环境使用 HTTPS。两个页面共享浏览器的同源存储，只能将可信企业版页面挂载到此位置。

Manager Web 通过 `src/services/api.ts` 维护会话。authz-admin 企业前端每次请求都从 `localStorage` 读取 `openjiuwen_access_token`，通过同源 API 的 `Authorization` 请求头发送。iframe 地址、查询参数和片段都不携带凭证。Manager 继续负责续期，子页面只读访问令牌。子页面收到 401 时回到 Manager 恢复会话，403 表示服务端拒绝访问。

菜单和页面路由复用 `canAccessManager`，包括具有管理入口资格的非平台管理员。authz-admin 的 `require_actor` 校验身份服务账号有效、用户 ID 一致且 Manager `/api/v1/authz/me` 返回管理入口资格。知识管理范围及写操作继续由 authz-admin 与权限服务校验。

## 同源代理

1. 准备脚本已把两个 `location` 插入 `docker/jiuwenswarm-ee/manager-web.nginx.conf.template` 的 `server` 块内，保留 `/api/`、`/idp/` 和深链回退。使用镜像内合并后的模板，避免用原版模板覆盖。保留原有 `MANAGER_WEB_PORT`、`MANAGER_WEB_PROXY_TARGET` 和 `WORKSPACE_QUOTA_ENABLED` 配置。
2. 在 Manager Web 部署中设置 `MANAGER_WEB_AUTHZ_ADMIN_TARGET`，值为内网服务地址，例如 `http://authz-admin:8080`，不带路径或末尾斜杠。使用上游启动脚本渲染合并后的模板。如果单独渲染片段，使用 `envsubst '${MANAGER_WEB_AUTHZ_ADMIN_TARGET}'` 保留 Nginx 自身变量。
3. authz-admin 使用 `AUTHZ_ADMIN_ENTERPRISE=true` 和包含 `enterprise.html` 的前端产物。`AUTHZ_ADMIN_ALLOWED_HOSTS` 要包含代理目标的主机名，例如 `authz-admin`。身份和 Manager 服务应与当前 Manager Web 对应。保留企业版 CSP 的 `frame-ancestors 'self'`。

代理用 `proxy_pass` 末尾的斜杠去掉 `/admin/authz/` 前缀，转发 `Authorization` 和 `X-Admin-Request`，清空 Cookie 和外部身份断言，保留 API 的 401 和 403。页面的相对路径应按下表解析。

| 浏览器请求 | authz-admin 收到的路径 |
| --- | --- |
| `/admin/authz/` | `/` |
| `/admin/authz/assets/…` | `/assets/…` |
| `/admin/authz/api/enterprise/overview` | `/api/enterprise/overview` |

## 构建与验证

在已装好运行依赖的 Python 环境中，从本次准备的目录导入应用、foundation 和 service。以下测试使用合成身份与内存记录。

```sh
(
  cd "$runtime"
  export PYTHONPATH=foundation:service:applications/manager/identity_center/src:applications/manager/manager_server/src
  python3 -B -m unittest discover -s applications/manager/identity_center/tests/unit_tests -p test_knowledge_members.py -v
  python3 -B -m unittest discover -s applications/manager/manager_server/tests/unit_tests -p test_knowledge_entry.py -v
)
```

在独立测试副本的 `applications/manager/manager_web` 下执行下列命令，交付静态目录为 `dist/`。镜像构建使用未安装测试依赖的干净上下文。

```sh
npm ci
NODE_OPTIONS=--max-old-space-size=850 npm run build
NODE_OPTIONS=--max-old-space-size=850 node tests/knowledgeAuthz.test.mjs
```

测试以合成身份渲染真实 Manager 应用和导航，使用内存路由和模拟接口。上线前在部署环境校验 Nginx 配置，用合成账号验证深链刷新、资源加载、已授权范围和拒绝响应。如果 iframe 再次出现 Manager 页面，检查 `/admin/authz/` 是否被 SPA 回退接管。
