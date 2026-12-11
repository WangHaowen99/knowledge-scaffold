# JiuwenSwarm 补丁

`build-swarm-dev` 构建开发版 Swarm 镜像时，按文件名顺序把这里的补丁打到源码上（`Dockerfile.dev`），前端构建和 Python 安装都在打过补丁的源码上做。0001–0002、0004 实现 `contracts/swarm-trust/v1` 里 Swarm 一侧的部分；0003、0005、0006 让本体包智能体（建模、消费）在主对话里跑、和演示的界面一致。上游实现以后删掉对应补丁，参与者不用改。

| 补丁 | 内容 |
|---|---|
| `0001-trust-core.patch` | 新模块 `jiuwenswarm/trust/`：配置、Ed25519 签名、用户与参与者、用量和审计（SQLite）、入口检查、`/trust/v1/*` 路由、进程内挂钩；单测 `tests/unit_tests/trust/` |
| `0002-trust-hooks.patch` | 在 Swarm 原有代码里接入：Web 入口（`app_web.py` 的请求解析）、主 agent 的连接器配置（`interface_deep.py`）、团队模型池（`team_manager.py`）、外部成员的环境变量（`config_loader.py`）、会话归属检查（`execution_requests.py`） |
| `0003-external-harness-providers.patch` | 三方专家可用的 provider：内置 `claudecode`、`codex` 加 `JIUWENSWARM_EXTERNAL_HARNESS_PROVIDERS` 列出的名字（`extension_package_manager.py`）；单测在 `tests/unit_tests/server/extensions/test_extension_package_manager.py` |
| `0004-trust-onto-scopes.patch` | 可信层补充：权限词 `onto:*`、`data:*` 和 `agent:kb-modeling`、`agent:kb-consumer`、`plugin:kb-onto` 的默认 scope；委托令牌只发给列出的接收方（`JIUWENSWARM_TRUST_AUDIENCES`）；主对话三方专家启动时在 `HarnessContext.env` 拿到票据 |
| `0005-web-plugin-outlets.patch` | 前端出口：bundled 插件可导出 `applicationPluginTaskInputAbove`、`…TaskInputToolbar`、`…TaskInputHide`、`…TaskWelcome`、`…CodeBlocks`、`…ConnectorTabs`、`…SessionIcon`（挂在 `ChatPanel`、`InputArea`、Markdown 代码块注册表、连接器广场、任务列表）；没有插件时什么都不渲染；对话建立前插件拿不到占位会话 id（需要会话时可经 ensureSession 建会话），这样建的会话用第一条消息命名。单测 `npm run test:application-plugin-outlets` |
| `0006-external-harness-panel.patch` | 三方专家的右侧面板：交付的文件转成带下载链接的 `chat.file`（产物），参考信息转成浏览器事件 `harness.references` 进「参考信息」；单测在 `tests/unit_tests/agentserver/test_external_harness_helpers.py`、`npm run test:external-references` |
| `0007-rsi-target-agent.patch` | RSI 优化三方智能体：实验可选目标智能体（provider），评测题经 agent-core 的 harness provider 执行后端拉起 provider；单测 `tests/unit_tests/rsi/test_target_agent.py`、前端 `tests/rsiTargetAgent.test.mjs` |
| `0008-external-harness-interrupt.patch` | 停止三方专家的一轮时调到它的取消（执行驱动原来在自己身上找三方专家绑定，绑定其实在适配器上，取消一直走 DeepAgent 分支）；单测 `tests/unit_tests/agentserver/test_external_harness_steer.py` |
| `0009-web-plugin-first-message.patch` | 前端出口 `applicationPluginBeforeFirstMessage`：从输入框新建的会话建好以后、第一条消息发出之前调用（带新会话 id 和专家），插件在这里把输入框里的选择存下，选择时就不用先建会话；最多等 5 秒，抛错或超时照常发送。单测 `npm run test:application-plugin-outlets` |
| `0011-engine-expert-selection.patch` | 执行引擎与专家配置独立选择：普通专家可搭配已选外部引擎，首轮后同时锁定并持久恢复，原有单模板请求保持兼容；前端 `npm run test:engine-persona`，后端 `python -m pytest -q --noconftest tests/unit_tests/agentserver/test_external_harness_helpers.py tests/unit_tests/agentserver/test_external_harness_fork.py` |
| `0012-universal-external-extensions.patch` | 第三方引擎通用模型、MCP、可移植插件与 Skill MCP：新增宿主侧 `/trust/v1/skills/mcp`（`list_host_skills` / `read_host_skill`，避开 DA 原生技能工具名冲突）、HTTP MCP 与 LLM 代理按远端容器可达地址 `JIUWENSWARM_TRUST_PUBLIC_URL` 透传、插件按 `portable` / `native_only` 分级放行与前端提示、`external_harness_helpers.py` 接入首轮及轮次级 MCP/模型热同步与 Skill 引导；单测 `tests/unit_tests/trust/test_skills_mcp_and_external_ext.py` |
| `0013-chat-scroll-to-bottom.patch` | 任务会话新增“一键到达会话底部”悬浮按钮（向上翻看历史消息时出现在输入框正上方，点击平滑滚到底部并恢复自动追底） |
| `0014-mixed-expert-engines.patch` | 创建/编辑专家支持 DeepAnalyze；专家团负责人固定 Jiuwen，成员可选 Jiuwen 或 DeepAnalyze 并显示引擎。含 DeepAnalyze 的团使用 Leader 按需调度和固定模板范围，长程分析优先分配给 DeepAnalyze 专家；禁用不支持外部模板的 Swarmflow worker 路径。前端 `test:agent-management`、`test:agent-group-management`、`test:engine-persona`；后端专家团创建与装配测试 |
| `0015-agent-group-roster-identity.patch` | 修复数字/中文专家包 ID 无法作为专家团成员的问题：生成安全的团内成员名，保留原模板 ID 与引擎绑定；后续新建包 ID 保证字母开头，成员名校验错误显示具体原因。覆盖已有专家、共享技能、别名冲突和前端 ID 回归 |
| `0016-workbench-user-bar.patch` | 侧栏左下角登录态账号菜单（`TrustUserMenu`）：读取 `GET /auth/me`，显示当前账号与角色徽章，提供修改密码（`/auth/password`）、管理员可见的权限控制面入口（`/admin/authz/`）和退出登录（`POST /auth/logout`）；未开启登录层时静默不渲染。前端单测 `tests/trustUserMenu.test.mjs` |
| `0017-external-harness-reliability.patch` | 外部引擎每轮用量转为已有 `chat.usage_summary` 展示；计划快照按安全 Session 目录原子保存，恢复时不混入原生计划；长计划有数量与截断提示。SYSTEM 输出通过独立 `chat.notice` 显示及历史恢复，避免被最终回答覆盖。文件卡继续沿用已有 `chat.file` 历史路径 |

`agent-core/` 下是 agent-core（openjiuwen）的补丁，基线是 Swarm 的 pyproject 锁定的提交，记在 `agent-core/BASE`：

| 补丁 | 内容 |
|---|---|
| `0001-item-projection.patch`、`0002-item-projection-tests.patch` | `HarnessIOAdapter` 把三方 harness 的 `todo`、`subagent`、`file` 条目转成宿主认得的输出（`todo.updated` 等） |
| `0003-reference-items.patch` | 同上，`reference` 条目转成 `references.updated` |
| `0004-rsi-harness-provider-backend.patch` | RSI 的 harness provider 执行后端：用候选插件的提示词段作为系统提示拉起 provider 跑评测题 |
| `0005-dynamic-mcp-and-model-selection.patch` | `HarnessCapability.DYNAMIC_MCP`、`HarnessMcpControl.sync_mcp_servers`、`ModelSelection.endpoint`、`build_harness_context(extra_mcp_servers=...)` 及 `HarnessIOAdapter` 的 `sync_mcp_servers`/`set_model` 透传 |
| `0006-deepanalyze-expert-members.patch` | DeepAnalyze 模板转换为第三方 Team 成员，保留宿主启动配置、专家人设与技能。宿主明确限定专家团范围时，`spawn_expert` 和调度任务的 inline expert 只能选择该团内模板；原有团队默认不启用此限制 |
| `0007-external-usage-visibility.patch` | 外部用量事件投影为每轮累计快照，支持增量/累计更新与重放去重；SYSTEM 输出投影为独立通知；计划超过 200 条时附总数与截断标记。用量不冒充上下文占用率，也不新增计费账本 |

`Dockerfile.dev` 在构建上下文 `agent-core-src`（`git archive` 导出的 `agent-core/BASE`）上按顺序打这些补丁，装好 Swarm 后 `pip install --no-deps --force-reinstall` 覆盖 Swarm 依赖装的 openjiuwen；打不上就构建失败。

改动尽量放在新模块里，原有文件每处只加几行调用，所以跟上游同步时冲突少。`JIUWENSWARM_TRUST_MODE` 不是 `on` 时每个挂钩都原样返回。

## 基线

`BASE` 是补丁所基于的 jiuwenswarm 提交。`kbsuite.sh build-swarm-dev` 在没设 `SWARM_REF` 时用它；设了别的提交而补丁打不上，构建直接失败并提示基线。

## 改补丁

```bash
# 在 jiuwenswarm 的一个工作区里，从基线拉分支，按顺序打上现有补丁
git switch -c kb-suite/trust-patches "$(cat BASE)"
git am --keep-cr <kb-suite>/deploy/compose/swarm/patches/*.patch
# 修改、提交后重新导出（提交人改成占位，不留个人信息）
git format-patch --no-signature --zero-commit "$(cat BASE)"..HEAD -o <新目录>
```

导出后把文件改名为 `000N-<主题>.patch`，把 `From:` 一行换成 `kb-suite <kb-suite@example.com>`，再替换这里的文件。升级基线时先在新提交上 `git am`，解决冲突后同样导出，并更新 `BASE`。

补丁带的单测不进镜像。在打过补丁的 jiuwenswarm 源码根目录运行 `python -m pytest -q -p no:cacheprovider --noconftest tests/unit_tests/trust`：装好 jiuwenswarm 全部依赖时全跑；只装了 `httpx`、`cryptography`、`pyyaml` 也能跑，依赖完整 Swarm 的会话归属用例会跳过。0003、0006 的单测要完整依赖（例如在开发版镜像里把源码挂进去，`pythonpath=.` 会用挂进去的源码）；前端单测在 `jiuwenswarm/channels/web/frontend` 下 `npm ci` 后运行。

agent-core 补丁的改法相同：在 agent-core 的工作区里从 `agent-core/BASE` 拉分支，`git am` 现有补丁，改完导出到 `agent-core/`。单测在 agent-core 源码根目录 `python -m pytest -q tests/unit_tests/harness_providers`。

## 没有覆盖的

- 单 agent 模式下外部 harness 仍继承 Swarm 进程的环境变量（openjiuwen 合并 `os.environ`），模型密钥要在 openjiuwen 侧收紧。
- 团队成员的连接器走 openjiuwen 的团队装配，不经过主 agent 的连接器配置，还没有改走代理入口。
- 设置、连接器、自定义 agent 等全局配置仍然谁都能改；按角色限制要在网关的请求分发处做。
- 企业版（dev-stable）没有这些补丁，内核分叉的问题补丁解决不了。
