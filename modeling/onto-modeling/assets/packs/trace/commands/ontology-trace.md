Trace operation with concrete scenarios and mock data to find operation gaps. The operation file path, "全部"/"all", or "交互 [逻辑文件]" is: $ARGUMENTS

本命令只生成场景、推演与记录结果。上一次校验的修复任务不在本轮继续；不要在推演前另开语义修复或修改对象、操作、规则、指标、脚本。
发现本体缺陷时保留失败场景和原因，待用户明确发起修复后由对应命令处理；修复完成后只重跑受影响场景。
“执行完成”与“全部通过”分别报告，不能因产物已保存就宣称业务通过。

## Step 0: 前置检查

遵循 `.claude/STEP0_TEMPLATE.md`，COMMAND_NAME = `trace`。简述：

1. `python3 .claude/scripts/state_helper.py begin trace`
   - `prereq` 为 `missing:逻辑已提取` → **跳步守卫**："继续会导致没有逻辑可供追踪"。选项 **继续** / **先做 逻辑提取**（/ontology-extract-operation）。
2. 本入口只做路由，不加载 scoped knowledge。各模式文件在确定 operation/object scope 后自行加载业务知识；报告文件名、时间用这里开场输出的 `ts`、`time`。

命令结束前 `release trace`。

## 业务知识识别（贯穿整个命令）

整个 trace 命令期间始终遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md`。
trace 主代理 prompt 与可能的 mock 子代理 prompt 都需 transclude 该文件全文。

## Step 0.5: Determine mode

- If $ARGUMENTS first token is `全部` / `all` / `batch`:
  - Set `TRACE_MODE=batch`.
  - Read `.claude/commands/ontology-trace-batch.md` and follow it.
- If $ARGUMENTS first token is `交互` / `交互模拟` / `对话模拟` / `模拟` / `交互走查` / `走查`:
  - Set `TRACE_MODE=interactive`.
  - Set `INTERACTIVE_TARGET=<remaining text after 去掉触发词>`（may be empty, a operation path, or a scenario description）。
  - Read `.claude/commands/ontology-trace-interactive.md` and follow it.
- If $ARGUMENTS is empty, `python3 .claude/scripts/state_helper.py acquire trace confirm` 后 ask:
  "要追踪哪个逻辑（如「创建订单」）？或选择：
  - 回复 **全部** → 批量追踪所有逻辑
  - 回复 **交互** → 描述想验证的业务情况，我来整理模拟条件和测试数据，你确认后再推演
  - 回复 **交互 创建订单** → 对指定逻辑做交互模拟"
  Then `acquire trace start` and parse the user reply the same way:
  - first token `全部` / `all` / `batch` → set `TRACE_MODE=batch`; read `.claude/commands/ontology-trace-batch.md` and follow it.
  - first token `交互` / `交互模拟` / `对话模拟` / `模拟` / `交互走查` / `走查` → set `TRACE_MODE=interactive`; set `INTERACTIVE_TARGET=<remaining text after 去掉触发词>`; read `.claude/commands/ontology-trace-interactive.md` and follow it.
  - otherwise → set `TRACE_MODE=single`; set `OPERATION_PATH` to the reply（回复是逻辑名时取 `ontology/operation/{逻辑名}.md`）; read `.claude/commands/ontology-trace-single.md` and follow it.
- Otherwise:
  - Set `TRACE_MODE=single`.
  - Set `OPERATION_PATH=$ARGUMENTS`.
  - Read `.claude/commands/ontology-trace-single.md` and follow it.
