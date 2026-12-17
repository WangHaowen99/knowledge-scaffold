# WorkSwarm 企业版 RC2 测试报告

**候选版本：** `joint-20261215-rc2`。**结论：** 本轮选定的 486 项自动化用例通过，部署后基础检查通过。六用户业务验收仍待执行。

## 测试对象与统计口径

- 以集成仓 `0d39931b1` 为起点，采用本次提交的 [源码与镜像约束](README.md#从干净的原生版本构建)。执行镜像内 28 份补丁与构建输入逐份核对 SHA-256，一致。
- 用户端及知识库插件使用 Node.js 24.14.0 构建。启动、迁移和后端回归使用 Linux 容器及合成数据。Windows 初跑有一项创建符号链接时权限不足，完整套件在 Linux 中通过，按一次计数。
- 统计各组最后一次完整成功运行。RC1 的结果、同一用例重跑、构建检查、配置回放和部署检查均不计入 486 项。

| 测试组 | 通过 | 验证内容 |
|---|---:|---|
| 基线、启动与插件迁移 | 32 | 归档版本、管理镜像不匹配时停止启动、插件缺件保留原页面 |
| 知识库管理插件 | 123 | 管理页交互与知识库选择 |
| Skill 市场 | 7 | 上传和发布入口的展示条件 |
| 资源发布面板 | 43 | 发布准备、提交状态和错误处理 |
| 企业用户入口 | 16 | 当前助手开关双向变化、最后一项授权撤回、上下文切换 |
| DeepAnalyze、LoopForest 适配器 | 165 | 两个适配器的离线任务行为 |
| Gateway | 45 | 发布方式、模型目录和模型资源 |
| 知识与消息 | 55 | 选库、知识修订、团队配额、目录路由和待办事件 |
| **合计** | **486** | **上述八组最终运行无失败** |

## 重点回归与部署检查

| 场景 | 结果 |
|---|---|
| 用不完整插件升级已有工作区 | 缺入口、脚本或样式时拒绝迁移，原页面保留。完整包经隔离迁移后，网关资源处理函数对 HTML、JS、CSS 均返回 200。 |
| 对同一助手开启再关闭模板权限 | 刷新后当前助手的本地上传和发布标志与列表同步；撤销最后一项授权时不再显示工作区。 |
| 用户 Web 生产包 | 286 个文件与镜像逐项匹配，不再包含 RC1 残留的 128 个底座文件。部署后主脚本摘要与构建结果一致。 |
| 运行依赖与管理配置 | E2A 模块和安装版本均为 0.3.1。替代脱敏模块通过版本、文件摘要和跨分片校验；合成配置的写入、删除回放通过。 |
| 企业版部署 | 七个应用服务镜像符合预期，十个容器运行中。用户端和管理台首页均为 200，AgentServer 和 Gateway 已监听；两处持久化插件及其备份摘要核验通过。 |

## 复测入口

在 [集成构建说明](README.md) 指定的环境中使用相同基线。下面列出各组的工作目录及命令；前端先安装锁定依赖，用户端使用已应用全部前端补丁的源码。

- 集成仓 `kb-suite/deploy/compose`：`python -m pytest -q tests/test_enterprise_baseline.py tests/test_enterprise_start.py tests/test_enterprise_plugins.py`。
- 知识库插件 `kb-suite/swarm-kb-plugin/frontend`：`npm test`。
- 用户端 `jiuwenswarm/channels/web/frontend`：依次运行 `npm run test:skill-marketplace`、`npm run test:asset-publish-ui`、`node --test tests/enterpriseUserEntry.test.mjs`。前两组只在测试构建中使用空插件集合，真实插件另做生产构建和资源检查。

在候选执行镜像的临时目录中设置企业模式、启用两个适配器，将本目录下的 `tests` 只读挂载到 `/checks`，分别执行：

```bash
python -m pytest -q /opt/src/da-harness/tests /opt/src/lf-harness/tests
python -m pytest -q -o addopts= /src/agent-gateway/tests/unit_tests/channel/test_asset_publish_auth.py /src/agent-gateway/tests/unit_tests/gateway/test_model_catalog.py /src/agent-gateway/tests/unit_tests/gateway/test_model_resource_helpers.py
python -m pytest -q -o addopts= /checks /src/jiuwenswarm/tests/unit_tests/agentserver/test_enterprise_knowledge_turn.py /src/jiuwenswarm/tests/unit_tests/agentserver/test_todo_updated_projection.py
```

## 待验收场景

1. 六个用户分别登录，检查授权、助手可见性、运行时匹配和实际任务执行。管理员切换模板开关后，让用户切回页面或打开助手选择器，核对按钮与操作结果。
2. 在已登录的用户端打开知识库管理页并加载列表。匿名请求该插件资源返回 403，与升级前一致；隔离测试的 200 不能替代已登录页面验收。
3. 分开验证本地导入、Hub 发布及明确提交的上传审批申请。普通导入不自动建单；本轮未新增送审入口，未向真实 Hub 发布或建立审批单。
4. 分别使用两个引擎完成真实模型问答，核对知识引用和修订的生效情况。
