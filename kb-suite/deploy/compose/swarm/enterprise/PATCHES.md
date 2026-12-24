# 企业版补丁台账

企业部署采用 !746 联合基线。原有 23 份，#732 新增 2 份，知识权限新增 6 份，!735 新增 2 份，Lite 单机新增 2 份，!746 新增 1 份，!748 新增 2 份，!749 新增 1 份，私有技能广场新增 4 份，并发与流式治理新增 7 份，另有 1 份独立兼容补丁，桌面企业版新增 7 份，OAuth 2.0 与员工 MCP 新增 5 份，HTML 产物预览的外部链接处理新增 1 份，MCP 委托新增 2 份，三方引擎与企业插件广场新增 4 份，企业广场登录投稿与更新提醒新增 2 份，企业登录界面新增 1 份，专家依赖连接器安装与错误提示新增 2 份，预置目录与上传等后续变更新增 14 份，本次目录与导入修复新增 4 份，专家来源与下线展示新增 2 份，本地删除和三入口校验新增 5 份，专家包目录刷新新增 1 份，DeepAnalyze 专家团新增 1 份，知识出处新增 1 份，当前目录共 105 份。!746 中 Agent Gateway 原生提供模型目录，已移除对应的 0005。插件自维护的 6 份分属之前集成 3 份、权限 2 份和 Lite 1 份。#732 还更新了已有的 Swarm 0005，仍按一份计。

- 各组以所列源码和 `BASE` 为准，完整提交号由 [pinned_sources.py](pinned_sources.py) 读取。另三项依赖 `dependencies/agent-protocol/BASE`、`dependencies/agent-memory/BASE` 和 `dependencies/computer-use/BASE` 随同升级，当前无补丁。
- 表中“保留”表示当前集成仍需该补丁。向相应上游反馈时，在该行补充已核实的 issue 或 PR 链接和进展。#732 标识本仓集成来源。回归测试列给出待验证的用例或场景。
- 更新基线时，先确认移除条件，再跳过对应补丁验证后续补丁能顺序应用、构建成功且回归通过，最后同步删除补丁和表行，保留测试。

知识角色和所有者共享沿用现有补丁。实现位于本仓的 authz、authz-admin、kb-gateway、DA 适配器和 kb-manager 插件。企业插件依次应用 0001 至 0005，单机 Lite 再应用 lite-plugins 的 0001。改动插件后请验证两种构建顺序和 HTTP RPC。纳管库仍按 !735 的限制处理修订。

### 上游跟踪

将需要上游配合的改动按组件反馈。先记录复现基线、当前行为与期望、最小验证步骤，取得上游 issue 或 PR 链接后回填对应行。上游合入后记录首次包含变更的版本和本仓撤补丁验证结果。下列事项尚未向外部提交。

- 知识权限优先跟进 Identity 组织成员核验、Manager 权限点与菜单扩展、用户端插件独立加载。插件的组织检查和建库空间参数由本仓维护。
- 部署支持建议单列需求。请上游发布与版本绑定的单机部署清单、镜像构建来源和版本对照表，列出直连 AgentServer 与 Runtime 两种模式的适用范围。现有公开工具与 #732 的差异见[部署材料核对](knowledge-authz.md)。
- 2026-12-15 在 `70548ece` 上复现 Manager Web 测试 `tests/agentTemplateCatalog.test.mjs` 第 5 项失败。原版和装配版均触发未模拟的 `SourceConfigTemplateApi.list` 调用。可在 Manager Web 目录运行 `node tests/agentTemplateCatalog.test.mjs`。建议上游补全测试模拟，当前未为此增加补丁。

### 知识权限相关的上游反馈要点

| 建议顺序 | 上游组件 | 可复现的需求 | 建议上游提供的能力和验收条件 |
| --- | --- | --- | --- |
| 1 | Identity Center | 给一名用户分配知识访问权，随后将用户移出组织或停用。知识服务需要在下次访问时核对成员状态 | 提供受服务身份保护的批量成员核验。无组织、停用及非本组用户不出现在结果中，调用方无需读取全员目录 |
| 2 | Manager Server | 给普通成员开放某个管理扩展，保留其原有平台角色 | 支持注册用户范围的入口权限点。授权后仅能进入管理面，撤销后失去入口，不增加资源管理权 |
| 3 | Manager Web | 让有入口资格的成员从侧栏访问独立服务，刷新深链后仍位于该页面 | 支持按权限配置菜单、国际化文案和同源扩展页，覆盖会话续期、无权限和深链刷新 |
| 4 | JiuwenSwarm 用户前端 | 用户已有有效的 Agent 上下文，聊天尚未连接，此时打开知识库 | 按知识插件自身的 HTTP 通道就绪状态发现插件。聊天服务暂不可用时仍能打开知识页，回到聊天页后保留连接状态提示 |

## agent-core

上游 Python `agent-core`，基线 `patches/agent-core/BASE`。

| 补丁 | 来源与状态 | 问题 | 上游建议 | 回归测试 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `patches/agent-core/0001-kb-suite-capabilities.patch` | 之前集成 · 保留 | 团队和 RSI 缺外部引擎支持，引用和用量事件丢失 | 统一 Harness 提供方接口及事件转换 | 混合团队、`test_io_adapter.py`、`test_harness_provider_backend.py` | 原生支持外部专家、事件和评测 |
| `patches/agent-core/0002-team-mcp-stdio.patch` | 之前集成 · 保留 | 诊断输出干扰团队 MCP 的 JSON-RPC | 隔离协议输出与进程日志 | 带日志启动并读取工具列表 | 标准输出只含协议消息 |

## Swarm 执行端和用户端

上游 `jiuwenswarm`，两端共用 `patches/swarm/BASE`。执行端按文件名应用 `patches/swarm/`。用户端先从该组取扩展资源，再依次应用 `patches/` 下的前端补丁。

### 执行端

| 补丁 | 来源与状态 | 问题 | 上游建议 | 回归测试 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `patches/swarm/0001-enterprise-backend.patch` | 之前集成 · 保留 | 外部引擎缺团队、评测和知识扩展入口 | 提供统一的引擎注册与扩展资源加载机制 | 混合团队调用、RSI 评测、知识工具栏构建 | 原生接口覆盖引擎和扩展资源，两端可独立构建 |
| `patches/swarm/0002-enterprise-team-relay.patch` | 之前集成 · 保留 | 团队成员回传缺当前组织、Agent 和用户 | 从当前租户上下文生成网关回传地址 | 切换组织，缺少上下文时拒绝回传 | 原生回传按租户隔离 |
| `patches/swarm/0003-enterprise-team-mcp-command.patch` | 之前集成 · 保留 | 企业环境按模块启动团队 MCP 失败 | 支持已安装的 `openjiuwen-team-mcp` 入口 | 启动团队并调用 MCP 工具 | 默认启动方式能找到并运行服务 |
| `patches/swarm/0004-enterprise-team-quota.patch` | 之前集成 · 保留 | 配额查询未转给已注册的处理器 | 按请求身份分发团队配额查询 | `test_team_quota_route.py` | 原生分发保留请求身份并返回配额 |
| `patches/swarm/0005-enterprise-composer-api.patch` | 之前集成，#732 更新 · 保留 | 任务栏需鉴权选库，查询市场拖慢引擎显示 | 提供会话归属校验，按用户并行查已安装专家和 DA 健康 | `test_composer_backend.py` | 原生接口限制请求范围，仅显示已安装且健康的匹配引擎 |
| `patches/swarm/0006-enterprise-connector-catalog.patch` | 之前集成 · 保留 | 连接器目录请求未使用当前运行环境的源 | 统一分发到 MCP 目录处理器 | 列表、详情和安装使用同一配置源 | 原生支持三类操作 |
| `patches/swarm/0007-enterprise-knowledge-selection.patch` | 之前集成 · 保留 | 原生对话未使用会话选库 | 在每轮对话前按会话读取选库并检索 | `test_native_knowledge_turn.py`、空选择不检索 | 原生仅注入所选库证据并保留用户原文 |
| `patches/swarm/0008-enterprise-seed-deepanalyze.patch` | 之前集成 · 保留 | 启用 DA 后租户工作区缺专家包 | 支持按租户幂等预装本地专家 | 新旧工作区重复初始化，关闭 DA 不安装 | 原生预装支持开关且不覆盖已有包 |
| `patches/swarm/0009-enterprise-catalog-routing.patch` | #732 新增 · 保留 | 共享路由的历史删除或归档记录阻断目录查询和连接器安装 | 区分内部路由与任务，仅对本人 Web 共享路由上的无任务、无项目连接器安装和连接流程免查任务状态 | `test_catalog_routing.py` | 目录可读、连接器可安装和连接；内部编号不可列为任务或修改，真实任务、项目与所有权检查仍有效 |
| `patches/swarm/0010-enterprise-knowledge-revisions.patch` | !735 · 保留 | 任务中需要转发修订和读取当前版本 | 提供受委托保护的修订接口 | `test_composer_backend.py`，纳管库保持禁用修订 | 上游支持同等会话校验及版本上下文 |
| `patches/swarm/0011-enterprise-hub-oauth.patch` | !749 · 保留 | 本机企业版缺少 Hub 授权和回调 | 支持带当前企业身份的授权、回调和结果查询 | `test_enterprise_hub_oauth.py` | 企业版原生支持本机授权流程 |
| `patches/swarm/0012-enterprise-agent-preparation.patch` | 保留 | 冷启动准备争用共享注册表 | 限制并行构造，单独保护注册表，合并执行中的内存配置刷新 | `test_deep_adapter_rail_build_timing.py` | 上游支持有界并行组装 |
| `patches/swarm/0012-enterprise-skill-source-requests.patch` | 私有广场 · 保留 | 首次对话前广场缺少绑定源 | 每次请求读取助手配置并独立注册 | `test_enterprise_skill_sources.py` | 上游按请求隔离技能源 |
| `patches/swarm/0012-selected-documents.patch` | 桌面 · 保留 | 选库后需区分命中文段数和文件数 | 按会话范围统计文件和分页列举 | 文件夹交叠、空库与未知数量 | 原生查询支持授权范围内的统计和列表 |
| `patches/swarm/0013-desktop-api.patch` | 桌面 · 保留 | 桌面端需要同源登录、选库和工具接口 | 用户后端提供密钥兑换、独立的本机任务选库记录及按授权调用模型和工具 | 密钥兑换、撤销、匿名拒绝、选库隔离与权限拒绝 | 上游提供对应桌面接口 |
| `patches/swarm/0013-enterprise-workspace-startup.patch` | 保留 | 工作区初始化阻塞事件循环、重复扫描 | 后台准备技能、按工作区认领、批量更新索引 | `test_enterprise_startup_io.py` | 上游异步准备且保持用户隔离 |
| `patches/swarm/0014-streaming-web-proxy.patch` | 保留 | Python 代理缓存完整聊天响应 | 按响应类型转发 SSE，扩大监听等待队列 | `test_web_stream_proxy.py` | 原生代理首帧可提前到达且无重复头 |
| `patches/swarm/0015-chat-phase-timing.patch` | 保留 | 客户端无法定位服务内等待 | Worker 和默认流处理入口记录首个模型、工具与正文事件，另记冷启动排队与组装 | `test_chat_observation.py` | 原生按请求提供阶段时延 |
| `patches/swarm/0016-desktop-extension-skill.patch` | 桌面 · 保留 | 本机主 Agent 需要读取扩展包内的技能说明 | 按已安装扩展和技能标识查找文档，扩展不可用时拒绝读取 | `test_desktop_api.py` 验证同名技能隔离和卸载后的行为 | 原生支持从指定扩展读取技能文件 |
| `patches/swarm/0017-mcp-user-token.patch` | OAuth 2.0 · 保留，界面已隐藏 | MCP 需要显式选择员工令牌且避免身份混用 | 按员工标记转发请求令牌，隔离团队调用并支持配置更新 | `test_federation_mcp.py`、`test_mcp_dynamic_token_patch.py` | 上游具备等价的令牌隔离与转发 |
| `patches/swarm/0018-mcp-delegated-identity.patch` | MCP 委托 · 保留 | 外部 MCP 需要平台用户身份 | Manager 模板委托、受限接收方、代理请求头、公钥入口、MCP 模板直查库与会话重连 | `test_mcp_delegated_identity.py` | 上游具备同等委托与隔离能力 |
| `patches/swarm/0018-external-engine-session-context.patch` | 三方引擎 · 保留 | DeepAnalyze 等三方引擎只能读到租户技能目录，看不到当前专家、插件、连接器和模型 | 宿主 MCP `swarm_skills` 按原生引擎的范围扫描技能并分页列出，新增 `get_host_session_context` 返回会话装备和助手模型（不含地址与凭据），会话开始时写入概要提示 | `test_external_engine_context.py` | 上游为三方引擎提供与原生一致的会话上下文 |
| `patches/swarm/0019-enterprise-plugin-market-guard.patch` | 企业插件广场 · 保留 | 插件广场在用户级路由上调用 `plugin_packages.list/show/install/uninstall`，会话被删除或归档后会被生命周期守卫拒绝 | 目录读取和用户级安装、卸载与连接器安装同样免查会话；显式指定任务或项目、以及其他写操作仍受守卫 | `test_plugin_market_routing.py` | 上游企业版插件广场走同等用户级路由例外 |
| `patches/swarm/0020-enterprise-asset-status.patch` | 企业广场 · 保留 | 企业版“我的”列表不提示 Hub 资源的新版本，资源下线后无标记；专家包不再分配的专家和专家团被直接隐藏 | “我的”插件、连接器、专家、专家团列表标出最新版本和已下线状态；列表另带 `stopped` 字段返回停止分配但保留安装的专家和专家团，查询失败时不标记 | `test_enterprise_asset_status.py` | 上游提供 Hub 资源的统一更新与分配状态 |
| `patches/swarm/0021-enterprise-preset-access.patch` | 企业广场 · 保留 | 预置资源依赖助手分配 | 读取启用且上架的预置目录，按工作区安装连接器与 Skill，使用管理台展示名 | `test_enterprise_preset_access.py` | 上游支持预置目录自助安装 |
| `patches/swarm/0022-enterprise-asset-staging.patch` | 专家导入 · 保留 | 网关与执行器不共享文件目录 | 按工作区暂存 ZIP，完成后才交给原生导入 | 分片、隔离、原生专家导入 | 上游提供企业暂存接口 |
| `patches/swarm/0023-enterprise-flat-expert-archive.patch` | 导入 · 保留 | 市场下载原件直接包含清单 | 安全解包后校验专家类型与标识 | 两种专家 ZIP 回归 | 原生支持根清单 |
| `patches/swarm/0024-enterprise-connector-workspace.patch` | 连接器 · 保留 | 同名连接器串用配置 | 使用当前工作区及租户连接缓存 | 两位用户分别调用 | 原生隔离 |
| `patches/swarm/0025-enterprise-market-expert-import.patch` | 专家导入 · 保留 | 市场包装多一层目录 | 校验包装和内层清单后复用原生导入 | `test_enterprise_asset_upload.py` | 原生支持标准市场包 |
| `patches/swarm/0026-enterprise-live-market.patch` | 广场 · 保留 | 目录陈旧、本地副本回流 | 广场只展示实时在架条目，安装复用前检查状态 | `TEST_REPORT_MARKET_LIFECYCLE.md` | 上游按上架状态合并目录 |
| `patches/swarm/0027-enterprise-upload-validation.patch` | 导入 · 保留 | 目录名覆盖清单、依赖无效 | 按个人暂存包识别连接器与专家，删除前检查本地归属 | 三入口与双账号实测 | 上游统一导入校验 |
| `patches/swarm/0028-enterprise-deepanalyze-group.patch` | 专家团 · 保留 | DeepAnalyze 被当作未启用的 CLI | 按当前账号的安装和授权校验，给混合团绑定会话级引擎 | `test_deepanalyze_group.py` | 上游支持企业版非 CLI 成员 |

### 用户端

| 补丁 | 来源与状态 | 问题 | 上游建议 | 回归测试 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `patches/0002-enterprise-frontend.patch` | 之前集成 · 保留 | 任务页缺插件入口，专家与执行引擎选择耦合 | 提供插件挂载点，分开保存专家和引擎 | `enginePersonaSelection.test.mjs`、混合团队编辑 | 宿主支持独立选择及历史恢复 |
| `patches/0003-enterprise-frontend-new-files.patch` | 之前集成 · 保留 | 任务插件缺加载、错误隔离和引用展示支持 | 提供插件加载器、任务钩子与引用组件 | `applicationPluginTaskOutlets.test.mjs`、`externalReferences.test.mjs` | 宿主提供等效组件，相关测试已迁移 |
| `patches/0004-enterprise-frontend-composer-http.patch` | 之前集成 · 保留 | 任务栏知识请求缺企业身份上下文 | 按版本提供带身份的 HTTP 调用接口 | `enterpriseBridge.test.ts` | 原生支持鉴权、拒绝响应和个人版兼容 |
| `patches/0005-enterprise-frontend-scope.patch` | 之前集成 · 保留 | 旧链接可能覆盖已确认的 Agent 上下文 | 优先使用企业入口确认的身份 | `enterpriseRuntimeScope.test.mjs` | 旧链接无法改变已确认的上下文 |
| `patches/0006-enterprise-frontend-knowledge-before-turn.patch` | 之前集成 · 保留 | 连续选库后立即发送会读到旧选择 | 每轮发送前等待当前会话的选库写入完成 | `draftContext.test.ts` | 首轮和后续轮次都使用最新选择 |
| `patches/0007-enterprise-frontend-kb-http.patch` | 之前集成 · 保留 | 同源知识页面缺带当前身份的 RPC 通道 | 宿主提供鉴权请求，在接口就绪或切换 Agent 后通知页面复核引用 | 延迟初始化时不连接单机通道，切换 Agent 后忽略旧响应 | 原生提供同源调用和身份同步 |
| `patches/0008-enterprise-frontend-knowledge-discovery.patch` | 权限 · 保留 | 聊天未连接时知识库菜单无法加载 | 允许 HTTP 通道就绪后独立发现插件 | 聊天断开时进入知识页，检查连接提示 | 知识页可独立加载且聊天提示正常 |
| `patches/0008-enterprise-frontend-knowledge-revisions.patch` | !735 · 保留 | 用户需要在任务中查看和确认修订 | 提供修订面板与意图识别 | 构建用户前端，验证知识库入口和修订面板并存 | 上游支持任务中查看与确认修订 |
| `patches/0009-enterprise-frontend-context-refresh.patch` | !746 · 保留 | 用户端切回后仍显示旧助手资格 | 重新读取当前模板和开关 | 切换窗口与打开助手选择器时复查可用性 | 上游按当前上下文主动更新 |
| `patches/0010-enterprise-frontend-publish-errors.patch` | !748 · 保留 | 发布参数错误会触发错误的登录提示 | 区分参数校验失败与登录过期 | 打开发布面板并检查预填内容和错误提示 | 前端按错误类型提示发布失败原因 |
| `patches/0011-enterprise-frontend-desktop.patch` | 桌面 · 保留 | 企业版前端隐藏本机目录，创建会话时无法区分专家和普通任务 | 仅在本地主 Agent 模式使用 WebSocket，显示目录并标记专家和专家组会话 | `npm run test:engine-persona`，验证新建任务和专家切换 | 上游支持按桌面执行模式选择目录和路由 |
| `patches/0011-enterprise-frontend-private-skillhub.patch` | 私有广场 · 保留 | 技能广场默认页签可能落到其他技能源 | 按当前助手绑定的企业源优先选中企业技能源页签，切换助手时重新读取 | 切换绑定与未绑定助手，检查默认选中的页签 | 上游按源配置默认页签 |
| `patches/0011-enterprise-frontend-stream-integrity.patch` | 保留 | 重复增量误当成快照 | 按显式快照标记合并并分流刷新 | `streamDeltaBatcher.test.mjs` | 原生区分增量和快照 |
| `patches/0012-enterprise-frontend-html-preview-external-links.patch` | HTML 预览 · 保留 | 在 HTML 产物预览里点开外部链接时，新标签页沿用预览框架的沙箱，没有自己的源，无法带上内网 Cookie 或提交企业 SSO 登录表单 | 预览框架的沙箱和文档安全策略保持不变，由宿主页面校验后在新标签页打开跨源 http(s) 链接；浏览器拦截弹窗时显示手动打开的链接 | `npm run test:artifact-html-preview-external-links`、`npm run test:artifact-html-preview-sandbox`，在预览中点击链接和调用 `window.open` 的按钮 | 上游预览能在沙箱外打开外部链接，且不放宽预览框架的沙箱 |
| `patches/0012-enterprise-frontend-knowledge-citations.patch` | 知识出处 · 保留 | 轨迹渲染会移除库内出处链接 | 仅允许经验证的文档、证据片段路由 | 点击引用重新校验权限、定位原文，非法链接保持禁用 | 上游支持受限插件片段路由 |
| `patches/0012-enterprise-frontend-served-connector-tabs.patch` | 保留 | 未部署本体包插件时，连接器广场仍显示其“数据源”页签并报插件不存在 | 只显示网关已加载插件提供的页签 | `applicationPluginTaskOutlets.test.mjs` | 宿主按已加载插件过滤内置插件页签 |
| `patches/0013-enterprise-frontend-plugin-marketplace.patch` | 企业插件广场 · 保留 | 企业版“扩展”没有插件广场，“我的扩展”和对话“+”也没有插件页签，企业 Hub 的插件无法浏览、安装和启用；`plugin_packages` 四类方法缺 Web HTTP 路由，安装后详情不刷新 | 企业版显示插件广场（只有 Agent 插件），“我的扩展”和对话“+”增加插件页签；系统插件和本地新建、上传插件仍不开放；安装成功后重新读取详情，避免详情区显示加载失败；连接器广场只有一个目录源时不显示来源页签 | `enterpriseExtensionTabs.test.mjs` | 上游企业版提供 Hub 插件入口，并保留系统插件和本地插件的管控 |
| `patches/0014-enterprise-frontend-asset-status.patch` | 企业广场 · 保留 | 用户不知道已安装的技能、插件、连接器、专家和专家团有新版本，也看不出哪些已下架或已停止分配；用户端没有向企业广场投稿的入口 | “我的”页五类资源显示“有新版本”或“已下架”（广场已删除该版本，已安装内容可继续使用）；专家和专家团撤销分配后显示“已停止分配”，只在“我的”页出现，不能使用，只能卸载；技能、扩展和专家页头增加“投稿到企业广场”，打开广场发布页 | 本地部署验收 | 上游提供企业广场投稿入口和统一的更新、分配状态 |
| `patches/0015-enterprise-frontend-connector-dependencies.patch` | 专家安装 · 保留 | 未访问连接器广场时，安装专家会跳过依赖查询，直接连接尚未安装的包 | 按当前助手可用来源解析依赖，按版本安装并保留授权流程，缺包时提示连接器名称 | `pendingConnectorFlow.test.mjs`、`agentManagementClient.test.mjs` | 上游安装流程能独立解析连接器源和待连接清单 |
| `patches/0015-enterprise-frontend-login.patch` | 企业登录 · 保留 | 用户工作台和企业认证入口缺少统一的登录界面 | 支持本地与企业登录、强制单点登录的独立展示和共享主题 | 中英文切换、密码显隐、认证回调错误和多连接选择 | 上游支持等效布局与登录策略展示 |
| `patches/0016-enterprise-frontend-preset-access.patch` | 企业广场 · 保留 | 工作台缺少预置安装入口 | 支持工作台定位预置条目和个人安装状态 | 前端构建、技能与连接器安装 | 上游提供企业预置安装入口 |
| `patches/0017-enterprise-frontend-login-recovery.patch` | 登录 · 保留 | 自动填充与状态不同步，多页同时续期 | 按当前表单提交，协调同源页面续期并恢复会话 | 认证及并发续期回归 | 上游提供同等登录恢复逻辑 |
| `patches/0018-enterprise-frontend-asset-scope.patch` | 上传 · 保留 | 缺少当前助手 | 复用运行身份头 | 浏览器分片上传 | 原生携带身份 |
| `patches/0019-enterprise-frontend-market-refresh.patch` | 广场 · 保留 | 切回页面不重查 | 加载实时目录，专家页签返回、窗口激活和定时刷新 | `TEST_REPORT_MARKET_LIFECYCLE.md` | 上游及时刷新目录 |
| `patches/0020-enterprise-frontend-expert-origin.patch` | 专家 · 保留 | 同名副本难区分 | 卡片和详情标明本地创建或导入、广场安装 | 同名双来源渲染 | 上游区分专家来源 |
| `patches/0021-enterprise-frontend-expert-delete.patch` | 专家 · 保留 | 本地删除无 HTTP 映射 | 使用独立删除动作路径 | 本地删除实测 | 上游支持删除 |
| `patches/0022-enterprise-frontend-connector-upload.patch` | 连接器 · 保留 | 浏览器无法提供桌面路径 | 企业用户经个人暂存上传 ZIP | 连接器导入测试 | 上游支持浏览器上传 |
| `patches/0023-enterprise-frontend-live-tabs.patch` | 工作台 · 保留 | HTTP 多标签常驻订阅耗尽连接 | 前台接管直播，切回补拉，限制任务并发与启动请求等待 | 多标签 HTTP 回归 | 上游支持跨标签订阅治理 |

## agent-gateway

上游 `agent-gateway`，基线 `patches/agent-gateway/BASE`。

| 补丁 | 来源与状态 | 问题 | 上游建议 | 回归测试 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `patches/agent-gateway/0001-enterprise-plugin-identity.patch` | 之前集成 · 保留 | 插件请求缺已核验身份，长连接授权可能失效 | 统一传递可信身份，收到消息时复核授权 | HTTP 和 WebSocket 身份一致，撤权后拒绝消息 | 原生覆盖两种通道并复核授权 |
| `patches/agent-gateway/0002-user-expert-crud.patch` | 之前集成 · 保留 | 用户自有专家包缺创建和更新路由 | 补齐两种写操作的路由和参数映射 | 创建、更新自有包，拒绝修改他人包 | 上游提供同等写接口及归属校验 |
| `patches/agent-gateway/0003-enterprise-task-knowledge.patch` | 之前集成 · 保留 | 任务页无法列库和读写会话选库 | 提供知识库与会话上下文的路由映射 | 列库、保存、回读，跨会话拒绝 | 三条路由可由原生插件注册 |
| `patches/agent-gateway/0004-enterprise-kb-http.patch` | 之前集成 · 保留 | 知识插件缺企业 HTTP RPC 入口 | 按版本和插件启用状态挂载 RPC | 启用可访问，禁用返回 404 | 原生宿主可按条件挂载插件接口 |
| `patches/agent-gateway/0006-reserve-shared-route-ids.patch` | #732 新增 · 保留 | 生命周期操作可误选内部路由 | 单个及批量操作统一拒绝 `shared_user_` 目标 | 删除、归档、恢复拒绝内部编号，真实任务照常处理 | 网关原生保留内部编号，且与执行端规则一致 |
| `patches/agent-gateway/0007-asset-publish-routing.patch` | !748 · 保留 | 发布面板初始化时请求正文混入用户标识 | 从可信请求头传递身份，严格校验发布参数 | `test_asset_publish_routing.py` | 网关原生区分身份和发布参数 |
| `patches/agent-gateway/0008-web-stream-backpressure.patch` | 保留 | 慢连接丢失关键帧 | 按流合并相邻增量，队列无法压缩时关闭该连接 | `test_base_ws_channel_outbound_queue.py` | 原生提供保序背压 |
| `patches/agent-gateway/0009-local-agent-pair.patch` | 保留 | 单进程初始化等待 | 企业版直连可按用户稳定分配到两个本地执行进程 | `test_local_agent_pair.py` | 原生直连支持多进程分配 |
| `patches/agent-gateway/0010-enterprise-plugin-http.patch` | 企业插件广场 · 保留 | 企业用户端插件广场走 HTTP 北向，但 `plugin_packages.list/show/install/uninstall` 没有专用网址，浏览器端请求在到达执行端前就失败 | 与专家包共用 `expert_http_routes()`，补四条企业版北向映射和南向路径，个人版不挂 | `test_enterprise_plugin_http_routes.py` | 上游为企业版插件广场提供 HTTP 专用网址 |
| `patches/agent-gateway/0011-expert-connector-errors.patch` | 专家安装 · 保留 | 待连接依赖及缺失的连接器被映射为内部错误 | 保留待连接清单，分别返回依赖未就绪、连接器不存在和参数错误 | `test_expert_connector_errors.py` | 上游 HTTP 端区分依赖状态和内部错误 |
| `patches/agent-gateway/0012-enterprise-asset-upload-locale.patch` | 工作台 · 保留 | 上传专家返回 404，新用户缺省语言为英文 | 通过文件接口分片上传，语言无设置时回退中文 | 文件上传及新老用户语言验证 | 上游支持企业上传和可配置默认语言 |
| `patches/agent-gateway/0013-enterprise-import-errors.patch` | 网关 · 保留 | 未分配及未授权误报 500 | 区分输入、依赖与授权状态 | 权限回归 | 上游提供对应状态 |
| `patches/agent-gateway/0014-enterprise-hub-not-found.patch` | 网关 · 保留 | 下线安装返回 500 | 将目录缺失转为 404 | `test_expert_connector_errors.py` | 上游透传资源不存在错误 |
| `patches/agent-gateway/0015-enterprise-expert-delete.patch` | 专家 · 保留 | 缺少本地删除通路 | 绑定个人专家删除动作，避开管理配置路由 | 双账号删除测试 | 上游提供独立路径 |
| `patches/agent-gateway/0016-enterprise-local-errors.patch` | 导入 · 保留 | 导入和权限错误未分类 | 正确传递本地删除与连接器上传错误 | 权限与包校验测试 | 上游提供错误映射 |

## Identity Center 和 Manager

十一份补丁都应用于上游 `agent-runtime` 根目录，统一读取 `dependencies/control-plane/BASE`。源码位于 `applications/manager/` 下的 `identity_center`、`manager_web` 和 `manager_server`。Compose 与 Lite 使用同一管理面版本。两种模式依次应用桌面 0001–0003、Identity 0002–0004 并复制 `federation/oauth_userinfo.py`；默认模式再应用知识权限三份补丁和同源代理，最后均应用 Web 0003、0004。`--desktop-only` 只跳过知识权限部分。

| 补丁 | 来源与状态 | 问题 | 上游建议 | 回归测试 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `patches/manager/0001-desktop-identity.patch` | 桌面 · 保留 | 无法给用户发放可撤销的桌面密钥 | 按账号签发、校验目标站点与证书 | 签发、兑换、过期、撤销 | 身份中心原生支持桌面密钥 |
| `patches/manager/0002-desktop-keys-web.patch` | 桌面 · 保留 | 管理员需要选择有效期及导出 PEM | 用户管理页提供桌面密钥入口 | 导出、重新申请及取消 | 管理台原生具备同等操作 |
| `patches/manager/0003-static-runtime.patch` | 桌面 · 保留 | 单机静态部署缺少独立 Runtime | 静态模式跳过探测与推送并保留配置校验 | 静态和多实例配置同步 | 上游按部署模式处理探测和推送 |
| `patches/identity-center/0001-knowledge-members.patch` | 权限 · 保留 | 授权服务需发现并核验有效成员 | 提供内部目录分页、成员核验和变更通知 | `test_knowledge_members.py` 覆盖停用、组织隔离、分页与通知失败 | 上游支持成员发现、变更通知和批量核验 |
| `patches/identity-center/0002-userinfo-federation.patch` | OAuth 2.0 · 保留 | 联合登录缺通用 UserInfo 连接器 | 注册可选 OAuth 2.0 UserInfo 提供方 | `test_federation.py`、`test_federation_config.py` | 上游原生支持此连接器 |
| `patches/identity-center/0003-federated-user-id-strategy.patch` | OAuth 2.0 · 保留 | 外部账号需要稳定映射并限制员工密码登录 | 可选外部主体 ID 策略和仅联合登录模式 | `test_federation.py` | 上游支持相同 ID 冲突检查和入口限制 |
| `patches/identity-center/0004-employee-entry.patch` | OAuth 2.0 · 保留 | 单连接员工入口及退出缺少跳转 | 可选直接登录与退出跳转 | `test_federation.py` | 上游具备相同入口行为 |
| `patches/manager-web/0001-manager-web-knowledge-authz.patch` | 权限 · 保留 | 管理台缺知识权限菜单和页面 | 提供受入口权限约束的同源扩展页 | `knowledgeAuthz.test.mjs`、深链刷新 | 原生菜单和路由可挂载授权页并保留访问控制 |
| `patches/manager-web/0002-manager-server-knowledge-entry.patch` | 权限 · 保留 | 受限管理员需要最小入口权限 | 支持用户范围的 `knowledge:read` 权限点 | `test_knowledge_entry.py`，仅授入口不提升为平台管理员 | 原生支持独立入口资格，内容权限仍由知识服务判定 |
| `patches/manager-web/0003-manager-web-private-skillhub.patch` | 私有广场 · 保留 | 管理员无法向私有广场发布，也看不到用户投稿和待审核数量 | 企业广场按版本分页筛选，另列已上架资源数和专家包关联；审批中心与待办显示用户投稿，广场入口统一在企业广场页顶部。支持官方快捷发布和下线 | `private-hub/test_enterprise_market.py`、`private-hub/test_enterprise_sso.py` | 管理台提供原生私有发布入口 |
| `patches/manager-web/0004-manager-mcp-user-token.patch` | OAuth 2.0 · 保留，界面已隐藏 | 预置 MCP 无法声明员工令牌转发 | 模板表单、校验与持久化支持可选员工令牌 | `mcpTemplateForm.test.mjs`、`mcpTemplateCustomConfig.test.mjs` | 上游原生支持相同模板能力 |
| `patches/manager-web/0005-manager-mcp-delegated-identity.patch` | MCP 委托 · 保留 | 管理员需要显式控制身份委托 | 新开关、接收方校验、隐藏旧员工令牌界面并保留已有值 | `mcpTemplateForm.test.mjs`、`test_mcp_template_custom_config.py` | 上游具备同等模板能力 |
| `patches/manager-web/0006-manager-preset-catalog.patch` | 企业广场 · 保留 | 预置模板和资源目录分离 | 独立管理菜单，自动导出预置 Skill 和连接器的展示信息 | 双模式构建、管理模板保存和存量补录 | 上游提供预置目录和独立入口 |
| `patches/manager-web/0007-manager-self-service-presets.patch` | 企业广场 · 保留 | 未分配模板未到达执行端，资源列表无法逐列检索 | 同步模板至网关，支持七列组合筛选 | `test_preset_catalog.py`、管理端构建 | 上游支持全员预置与列筛选 |
| `patches/manager-web/0008-manager-market-filters.patch` | 企业广场 · 保留 | 常驻筛选栏挤占表格空间，私有审批缺少标识 | 单行表头、筛选浮层、条件标签、私有标记 | 管理台构建及审批回归 | 上游提供同等筛选和审批能力 |
| `patches/manager-web/0009-manager-unify-publish-status.patch` | 企业广场 · 保留 | 同一发布状态有两个名称 | 预置与普通资源共用已发布筛选项 | `test_preset_catalog.py`、管理台构建 | 上游统一状态 |
| `patches/manager-web/0010-manager-preset-artifact.patch` | 广场 · 保留 | 只有卡片没有归档 | 提供打包所需信息 | 下载并解压 | 上游提供归档 |
| `patches/manager-web/0011-manager-expert-availability.patch` | 专家包 · 保留 | 下线后只显示内部标识 | 保存专家名称、列出下线数量并区分目录异常 | 专家包下线与目录异常 | 上游保留名称和状态 |
| `patches/manager-web/0012-manager-expert-list-refresh.patch` | 专家包 · 保留 | 下线后列表仍显示内部编号，刷新不更新状态 | 隐藏编号，展示已保存的名称，刷新时重查目录 | 合成数据浏览器回归、管理台构建 | 上游同步刷新目录并提供名称回退 |
| `private-hub/gallery-presets.patch` | 企业广场 · 保留 | 广场缺少配置型预置 | 预置与普通资源共用网格和列表，配置型条目在广场内展示详情 | 广场构建、检索、下架、重启和重复同步 | 上游支持企业预置资源 |

**配套配置** `patches/manager-web/authz-admin.nginx.conf.template` 是同源代理片段，不计入补丁，也不交给 `git apply`。按 [Manager 集成说明](patches/manager-web/README.md) 放入 Manager Web 的 `server` 块，验证 `/admin/authz/` 下的页面、静态资源和 API，保留 401、403 响应。原生代理覆盖这些行为后可移除。

## 知识插件（本仓自维护）

源码为本仓 `kb-suite/swarm-kb-plugin/plugin/kb-manager/`，构建时拷贝后按编号应用。随本仓版本管理，无独立 `BASE`。下表建议由本仓插件吸收，通用宿主需求按上面的上游归属跟踪。

| 补丁 | 来源与状态 | 问题 | 本仓改进建议 | 回归测试 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `patches/plugins/0001-enterprise-plugins.patch` | 之前集成 · 自维护 | 插件调用需绑定已授权的企业身份 | 在插件内统一核验 Agent 并签发委托 | 唯一匹配才放行，拒绝冲突身份 | 插件原生支持企业委托 |
| `patches/plugins/0002-enterprise-session-knowledge.patch` | 之前集成 · 自维护 | 会话选库需校验所有者和租户范围 | 将会话校验和选库读写纳入插件 | 本人会话可读写，跨用户拒绝 | 插件原生支持隔离的会话选库 |
| `patches/plugins/0003-enterprise-kb-http.patch` | 之前集成 · 自维护 | 管理页需逐请求鉴权并区分下游错误 | 在插件内提供受限 RPC 和明确的错误映射 | 无权限拒绝，下游 401 不触发写入重试 | 插件内置等效 HTTP 接口 |
| `patches/plugins/0004-enterprise-knowledge-membership.patch` | 权限 · 自维护 | 无组织占位值可能被当成有效组织 | 签发委托前拒绝 `__none__` | 无组织拒绝，有效组织可用 | 插件原生拒绝无组织上下文 |
| `patches/plugins/0005-enterprise-da-space.patch` | 权限 · 自维护 | DA 建库丢失所选空间 | 建库透传 `space_id`，由网关复核 | 多空间指定目标，未授权空间拒绝 | 插件原生保留目标空间 |

## 官方 Lite 单机部署

工具源为 [agent-runtime 的 Lite 目录](https://atomgit.com/openJiuwen/agent-runtime/tree/702efc3f1b6ce141fc00359d8a111ea411bf23ca/deploy/jiuwenswarm-ee-lite)。只有 `prepare_lite.py` 应用以下两份，另有 1 份独立兼容补丁，启用知识权限的 Compose 使用其余 60 份。同编号补丁按完整文件名排序。

| 补丁 | 来源与状态 | 问题 | 上游建议 | 回归测试 | 移除条件 |
| --- | --- | --- | --- | --- | --- |
| `patches/lite/0001-knowledge-entry.patch` | 2.1 Lite · 保留 | 用户端模块路径与 #732 不同，原脚本把初始密码放入命令行 | 支持配置应用模块和从环境读取初始化参数，允许关闭示例账号 | Identity 正常登录，用户端就绪，默认示例账号未创建 | 官方启动函数可加载固定基线并按部署配置初始化用户 |
| `patches/lite-plugins/0001-knowledge-without-chat-sdk.patch` | 2.1 Lite · 自维护 | 缺聊天 SDK 时 Gateway 健康但插件未注册，知识请求返回 404 | 知识插件通过官方清单声明无需聊天回调，建议上游让插件加载错误可查询 | 检查启用清单、用户端建库和检索 | 插件清单已有等效声明，或加载器按需初始化 SDK |

`bind_lite.py` 沿用官方初始化中的实例关联，遇到已有其他实例时停止。Manager 能原生下发实例身份后可移除这一步。Lite 的 Manager 入口复用现有 Nginx 模板。

## 独立兼容镜像（不参与企业执行端和 Lite 装配）

| 补丁 | 来源与状态 | 问题 | 改进 | 回归测试 | 移除条件 |
|---|---|---|---|---|---|
| `patches/compat/0001-streaming-web-proxy.patch` | 保留 | 旧版代理读完整个响应 | 仅在兼容镜像按类型流式转发 | `test_web_stream_proxy.py` | 迁移至企业版或原生流式代理 |

## 核对清单

首列用反引号标明相对本目录的补丁路径，每份一行。在 `kb-suite/deploy/compose` 执行 `python3 -B -m unittest discover -s tests -p test_enterprise_patch_ledger.py`，核对遗漏、多余、重复及配套模板。功能回归见 [企业构建说明](README.md) 和 [知识权限验收](knowledge-authz.md)。
