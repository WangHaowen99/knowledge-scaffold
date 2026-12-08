# Jiuwen 与 DeepAnalyze 混合专家团

所有宿主与 Python core 改造以本目录的 patch 交付；不修改上游源码仓。
Java 引擎沿用现有运行 API。DA Harness 为同一团队的不同成员生成独立远端会话 ID，
避免多个专家共享历史或运行锁；已有主对话 ID 与 checkpoint 恢复规则保持兼容。

## 使用方式

1. 创建专家，打开“使用三方 Harness”，选择 DeepAnalyze，填写人设与能力说明。
2. 创建专家团，选择一个 Jiuwen 专家作为负责人，选择 Jiuwen 和/或 DeepAnalyze 专家作为成员。
   卡片显示模板绑定的执行引擎；保存时复制模板，因此已有专家团不会随单专家编辑而变化。
3. 从 Jiuwen 集群模式使用专家团。DeepAnalyze 页签仍用于单 Agent，切换到集群模式会清除单 Agent 引擎选择。
4. 包含 DeepAnalyze 的团按需调度：Jiuwen Leader 分解任务，选择团内专家，指定任务归属和依赖并汇总结果。
   长程分析、多步调查优先选择 DeepAnalyze 专家；检索和短任务按专家能力选择 Jiuwen 成员。

成员引擎来自模板，不由 Leader 临时替换。DeepAnalyze 不可用时明确失败，不自动改用 Jiuwen。
按任务复杂度选择专家属于 Leader 的模型决策；固定专家范围与模板引擎由代码校验。
混合团的外部专家经 Team 成员通道运行，暂不支持作为 Swarmflow 一次性 worker。
只含 Jiuwen 的已有专家团沿用原有调度方式。

## 验证

在打完全部补丁、安装依赖的 Swarm checkout 中：

```bash
cd jiuwenswarm/channels/web/frontend
npm run test:agent-management
npm run test:agent-group-management
npm run test:engine-persona
npm run build
```

后端相关回归：

```bash
python -m pytest -q tests/agents/swarm/test_agent_group_assembly.py
python -m pytest -q tests/unit_tests/server/extensions/test_extension_package_manager.py
```

在打完全部 agent-core 补丁的 checkout 中运行：

```bash
python -m pytest -q tests/unit_tests/agent_teams/external/test_manifest.py tests/unit_tests/agent_teams/tools/test_tool_expert.py
```

DA Harness 的团队提示、MCP、模型默认值和会话隔离回归位于
`kb-suite/harness/da-harness/tests/test_team_member.py`。

手动验收可创建合成专家团：Jiuwen 负责人、Jiuwen 摘要专家、DeepAnalyze 分析专家。
简单摘要任务应只使用需要的成员；多阶段方案分析应由 Leader 指派分析专家，
轨迹中该成员的 backend 应为 `deepanalyze`，并收到其专属人设和任务。
两个 DeepAnalyze 成员并行时远端会话应不同；关闭引擎后选择专家团应提示不可用。
