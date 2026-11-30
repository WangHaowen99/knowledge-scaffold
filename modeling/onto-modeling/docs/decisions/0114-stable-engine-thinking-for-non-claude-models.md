# 0114 思考开关对稳定引擎接的非 Claude 模型生效

## Context

**目标**：系统设置里的「思考」开关（SY-19，默认关）在两个引擎上都按设定生效。关的时候真关，开的时候给思考封顶，
避免一次调用一直想到输出上限。

**现状**：
- 内测引擎关思考时每次请求带 `enable_thinking: false`，开时带 `thinking_budget: 16000`；走 OpenAI 兼容接口，这两个字段都生效。
- 稳定引擎关思考只设 `MAX_THINKING_TOKENS=0`。CLI 只给它认识的 Claude 模型发思考参数；接 GLM、千问等模型时，它报
  `unrecognized_model`，什么都不发。模型按网关默认照常思考，而且不封顶。
- 一次真实模型实测（稳定引擎、GLM-5.2、思考开关关着）：资料分析子任务思考了 11.7 万字，是它写出的报告的 9 倍，用了 7 分钟；
  同样资料在内测引擎上关了思考，子任务只要 1～1.5 分钟。

**约束**：
- 百炼 Anthropic 兼容接口实测：只认 `thinking: {type: "disabled"}`（关）和 `thinking: {type: "enabled", budget_tokens: N}`（封顶）；
  `enable_thinking`、`thinking_budget` 被忽略。对话中途从开切到关，历史里带着思考块，再发关闭照常返回。
- CLI 支持 `CLAUDE_CODE_EXTRA_BODY`（JSON 对象，合进每次请求）；同一个 CLI 进程里主会话和子代理共用。
- 接真正的 Claude 模型时，CLI 自己按 `MAX_THINKING_TOKENS` 发思考参数，不能被覆盖。
- 部署可能已经设了 `CLAUDE_CODE_EXTRA_BODY` 带别的字段。

## Decision

1. 稳定引擎会话环境里，模型名不含 `claude`（且配了模型）时，按开关经 `CLAUDE_CODE_EXTRA_BODY` 带上：
   关 = `ONTO_WEB_CLAUDE_QUIET_EXTRA_BODY`（默认 `{"thinking": {"type": "disabled"}}`），
   开 = `ONTO_WEB_CLAUDE_EXTRA_BODY`（默认 `{"thinking": {"type": "enabled", "budget_tokens": 16000}}`，和内测引擎同一个上限）。
2. 部署里原有的 `CLAUDE_CODE_EXTRA_BODY` 字段保留，同名字段以平台为准；配置留空或不是 JSON 对象时不附带。
3. 模型取会话环境里的 `ANTHROPIC_MODEL`（管理员配置、个人 Key 都算），没有时取部署环境变量。
4. 这份参数进会话环境，开关一改会话指纹就变，在线会话下一条消息前重连。

## Alternatives considered

- **关的时候也留少量思考（封顶在 4000 之类）**：不取，用户定按 A：和内测引擎一致，关就真关。
- **在平台和模型网关之间加一层代理改写请求**：能按子任务分别开关，但要多一个常驻组件、改所有模型流量的路径，只为两个
  「不思考」标记不划算。
- **只设 `MAX_THINKING_TOKENS` 为正数来封顶**：CLI 不认识模型时同样不发思考参数，无效。

## Consequences

- 稳定引擎接非 Claude 模型时，思考开关和内测引擎行为一致：关 = 不思考，开 = 每次最多思考 16000 token。
- 关思考会降低多步推理的准确率：实测一道三步算术题，关思考 1～3 秒答错（两次答案都不对），开思考约 5 秒答对。
  这是选「关」的代价；需要准确推理的部署可以打开开关。
- 稳定引擎一个会话共用一份参数：agent 文件第一行的「不思考」标记（规则检查、覆盖检查）只对内测引擎生效。
- 网关不认这两种写法时，管理员把两项配置改成它认的写法，或留空回到原来的行为。
