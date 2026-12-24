Trace interactive walkthrough mode. Loaded by `.claude/commands/ontology-trace.md` after Step 0.

页面「交互模拟」发来的消息带参数 `scenario`（场景编号，形如 `<逻辑名>--<场景序号>`）：直接对这个场景所在的逻辑、从这个场景开始模拟。推演核对通过后同样执行 `python3 .claude/scripts/trace_index.py record` 更新场景索引。

## Mode Inputs

- `TRACE_MODE=interactive`
- `INTERACTIVE_TARGET`: remaining text after the trace entrypoint removed the trigger token (`交互` / `交互模拟` / `对话模拟` / `模拟` / `交互走查` / `走查`). It may be empty, a operation path, or a scenario description.

## <a id="interactive-walkthrough-mode"></a>Interactive Walkthrough Mode

交互模拟让用户用业务语言确认**想验证的情况**。助手根据场景和数据整理条件、准备测试数据，用户确认后再按普通 trace 执行推演。分支、字段和子流程由助手分析，避免要求用户逐行选方向或填写字段。

本模式里每次停下来等用户（选入口、补充条件、确认场景或决定如何处理缺陷）前，先 `python3 .claude/scripts/state_helper.py acquire trace confirm`，用户回复后 `acquire trace start`。提问直接输出 Markdown，首行从指定标题开始，不加开场白，不用代码围栏包裹整条消息。

### 适用与触发

已指定场景或逻辑时直接进入 I1，首次提问按 I2/I3 说明目的和回复方式，不重复命令用法。尚未指定入口时，先说明：

```
你想验证哪种业务情况？请在下方输入框回复逻辑名称，或描述想测试的情况，例如「创建订单时库存不足」。
我会准备测试数据，等你确认后模拟执行，核对处理结果是否符合预期。你无需手填字段。
```

涉及规则引擎、红线拦截、连续阈值、多判定器组合或审计链时，参考 `.claude/reference/OPERATION_PARADIGM_GUIDE.md` §三、四、七和 `.claude/reference/ASSERTION_DRIVEN_TESTING_GUIDE.md` §三、八、十一。按指引提醒一次，用户已表示不需要时跳过。不要打断当前确认或把参考资料放在操作说明前。

### I1: Choose Entry

- 页面传入 `scenario` 时优先定位对应逻辑和测试场景，设置 `OPERATION_PATH`，读取该条的名称、输入、预期结论和引用的示例数据。找不到或有歧义时说明并请用户重选，不能改用别的场景。已定位的场景直接进入下方逻辑分析，跳过选入口。
- Otherwise, if the optional target is an operation file path, set `OPERATION_PATH` to it; if it is an operation name and `ontology/operation/{名称}.md` exists, set `OPERATION_PATH` to that file.
- If the optional target is a scenario description, keep it as `USER_SCENARIO_HINT` and list candidate operation files from `ontology/operation/` for the user to choose.
- If no target is provided, list operation files from `ontology/operation/` and ask the user which one to walk through.
- If no operation files exist, tell user "未找到任何逻辑文档，请先运行 `/ontology-extract-operation`。" Then `python3 .claude/scripts/state_helper.py release trace` and stop.

After `OPERATION_PATH` is selected, read it once to derive:
- `OPERATION_NAME` = basename without `.md`
- `REFERENCED_OBJECTS` = object names from `# 与object的关联`

Load business knowledge for this mode:

```bash
SCOPE_ARGS=(--scope global --scope "operation:$OPERATION_NAME")
for obj in $REFERENCED_OBJECTS; do
    SCOPE_ARGS+=(--scope "object:$obj")
done
KNOWLEDGE_BLOCK=$(python3 .claude/scripts/knowledge_helper.py load "${SCOPE_ARGS[@]}")
```

If `KNOWLEDGE_BLOCK` equals `（暂无相关业务知识）`, set it to an empty string before dispatching agents.

### I2: Expand Branch Points

读取 `OPERATION_PATH` 的逻辑描述、输入、关联对象和调用的子流程。逐步分析条件、分支后果和数据依赖，向用户只展示本次可达的业务情况。遇到终止条件就停在该处，修改上游条件后重新推导受影响的后续步骤。

- 以用户明确描述、场景输入和引用数据为依据，按逻辑推导本次条件。保留明确的异常和边界值。预期结论只用于核对，不得反推或篡改输入来保证通过。仅凭「正常」无法区分多条合理路径时须追问。
- 条件明确时直接准备 I3 预览，将已确定的条件合并展示、一次确认。用户只改一项时保留其他相容条件，重算受影响的部分。不得默选未定分支。
- 有缺失或冲突且影响路径时，先切 `confirm`，首行固定为 `### 请补充模拟条件`。先说要验证什么、哪些已确定，再只问当前缺少的业务条件。列出各选项和业务后果，并给一句符合本场景的回复示例。说明「在下方输入框回复即可，测试数据由我准备，无需填写字段」。此时不提供整体确认。收到补充后回到 I2。
- 仅回复「继续」或尚有未决条件时不能视为确认。等待期间不写入场景或数据，不宣称已执行。

### I3: Build Scenario And Data

先在内存中准备本次场景草案。边界或异常值仅进入场景的自定义输入，不能写入正常示例数据。
- Convert the user's business assumption into concrete scenario inputs.
- Use existing `ontology/data-mock/*.md` normal rows when possible.
- If required object rows are missing, draft only the necessary normal rows for `ontology/data-mock/{对象名称}.md`; follow `.claude/templates/mock-data-template.md` and `.claude/agents/mock-data-agent.md`. Write them only after confirmation.
- Keep cross-object values consistent: if a scenario references one target row, copied same-meaning attributes must reuse that row's values.
- Non-critical unknown attributes may be blank/`无` only when the object definition allows it. Primary keys, foreign keys, and branch-dependent fields must not be blank.
- Record the source for each generated value: existing mock row, user assumption, or AI-filled concrete value.

所有可达条件明确后，先切 `confirm`，按下面的 Markdown 格式发一条消息。首行和最后的「查看数据依赖」标题固定，工作台据此显示确认操作并折叠字段。将花括号替换为当前业务内容。表格合并同类条件，其他选项写明后果，不展示技术字段。没有数据依赖时省略最后一节。

```
### 请确认模拟条件

本次要验证「{场景名称}」在{业务情况}时能否{预期处理}。

请在下方输入框回复 **按推荐条件模拟**，或只说要改的地方，例如「{本场景的一种具体修改}」。无需逐行选择或填写字段。

| 需要确认的业务情况 | 本次模拟条件 | 其他可选情况 |
| --- | --- | --- |
| {业务问题} | {建议采用的情况} | {替代情况及影响} |

{概括将复用、新增或修改的场景和测试数据，同一逻辑还有其他场景时说明会一并复核}。确认后我会准备数据、执行推演并对比预期和实际结果。

#### 查看数据依赖

{按业务情况列出所需输入、对象字段、取值来源、拟新增的正常示例数据及关联子流程，供查阅，无需填写}
```

只在上述预览后接受「按推荐条件模拟」或明确的「确认」作为对当前整份方案的同意，进入 I4、I6。用户提出修改、换分支时回到 I2 重新预览，不能把修改当成确认。「停止」只汇总已有内容并释放锁，不保存未确认的草案、不发起推演。

### I4: Recurse Through Sub-Operation

- 分析条件时一并进入所调用的子流程，按 I2/I3 处理。已在整体预览中确认的条件不重复询问。若出现新的未决条件，回到 I2。
- Do not skip intermediate operation layers, even if the sub-operation looks simple.
- 到达终点后按 I6 执行已确认的场景。用户要求覆盖其他分支时再回到 I2。

### I5: Handle Semantic Defects

If a semantic defect is found, stop immediately and discuss it before continuing. Do not silently collect it for later.

Show:
- defect location (`operation + step`)
- why it blocks or weakens the walkthrough
- suggested fix
- impact on generated scenario/data

Then ask（先切 `confirm`）:

```
- 回复 **记录** → 只记录缺陷，继续或结束模拟
- 回复 **修复** → 暂停 trace，转入现有修复流程（如 /ontology-validate 或 /ontology-update）
- 回复 **跳过** → 保留缺陷并选择其他分支
```

Do not directly edit operation files without user confirmation.

### I6: Save Outputs

After the user confirms the preview:
- Set `TESTCASE_PATH = ontology/testcase/{OPERATION_NAME}.md`. Save only confirmed changes using `.claude/templates/testcase-template.md`, preserving unrelated scenarios. Reuse unchanged files without rewriting or committing them.
- Save any confirmed normal mock rows under `ontology/data-mock/`.
- Write a walkthrough report to `reports/{ts}-walkthrough-{OPERATION_NAME}.md`（`ts` 取 `/ontology-trace` 开场输出）, with:
  - branch coverage checklist
  - generated/updated mock data files
  - testcase path
  - semantic defect list
  - unresolved assumptions
- Commit testcase files separately with `git commit -m "trace: {OPERATION_NAME} interactive testcases"` after user confirms.
- If mock data files changed, commit them separately with `git commit -m "mock: {OPERATION_NAME} walkthrough data"` after user confirms.
- 对已确认的逻辑按 `.claude/commands/ontology-trace-single.md` Step 5–6 的输入核验、推演、结果核对、索引登记和报告要求执行，复用确认稿，保留同文件其他场景。优先说明本次场景的实际路径、预期与实际结果、是否通过。核验失败时明确说明停在哪一步，不把场景保存成功当作推演通过。

Final prompt（先 `python3 .claude/scripts/state_helper.py release trace`；不列下一步菜单，界面的建议条会给出）:

```
{本次场景的推演结论和与预期的差异}
- 测试场景：已保存 {N} 个，下次追踪自动复用
- 测试数据：{改动了哪些对象的测试数据，或"未改动"}
- 详细过程见模拟报告
{有没处理的语义缺陷或待定假设时补一句}
```

用户之后在对话里说「执行追踪」「继续模拟」「修复缺陷」时先 `acquire trace start`：执行追踪按单个逻辑模式用 `OPERATION_PATH` 继续（Step 2.5 会复用刚保存的场景）；继续模拟回到 I2；修复缺陷按 I5 的「修复」处理。
