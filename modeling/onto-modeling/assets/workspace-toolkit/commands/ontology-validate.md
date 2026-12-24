Validate the ontology documents in two sequential phases: rule check first, then semantic check. Files to check (if any): $ARGUMENTS

## Step 0: 前置检查

若平台上下文说明本轮是“历史检查报告复核候选”，只读核对原报告的已选问题与当前条目。必须保留原小节标题与问题正文，并逐项更新原报告：确认已失效时把 `[ ]` 改为 `⏭️`，在原正文后追加 `（复核：已失效；原因：具体依据）`；无法判定时保留 `[ ]`，追加 `（复核：仍待处理；原因：缺少的依据）`。有效问题可另写复核报告。只生成新报告不算完成，也不能声称待处理已清零。不得修改、恢复或重建本体条目，不进入下面的全量校验与自动修复步骤。报告候选等待用户查看并应用。

若平台上下文说明本轮是“检查报告修复候选”，优先遵守给定的报告、问题编号和文件范围：直接读取原报告与选定条目，按依据修复并核对结果，更新原报告的已选条目状态；不得进入全量业务问答或调用 blueprint.py 修改蓝图。需要范围外联动或新的业务判断时保留该项待处理并说明。候选需用户查看并应用后才在主线生效。

遵循 `.claude/STEP0_TEMPLATE.md`，COMMAND_NAME = `validate`。简述：

1. 若 `$ARGUMENTS` 非空，先按 Step 0.5 预解析目标文件与 `SCOPE`。
2. `python3 .claude/scripts/state_helper.py begin validate --knowledge all`（业务知识全量，validate 需要看到所有规则）
   - `prereq` 为 `missing:...`（这时开场没有取锁）：
     - 上一步识别为**对象增量校验**（`SCOPE = objects` 且 `TARGET_FILES` 非空）→ 不提示，`acquire validate start` 后继续；对象提取完成后允许先检验对象，不要求逻辑已提取。
     - 其他情况 → **跳步守卫** 说一句："还没有逻辑，校验范围不完整。"然后 stop；用户在参数或消息里已经明确要求先校验现有内容时，`acquire validate start` 后照常往下做，并在小结里写明缺了什么。

命令结束前 `release validate --stamp validate_last_run`。

## Step 0.5: Determine validation scope

If $ARGUMENTS is not empty, enter **incremental mode**:

1. Parse $ARGUMENTS as space-separated bare names (e.g. `订单 创建订单 支付`). If $ARGUMENTS contains `--since <rev>`, take `<rev>` out as `CHANGE_BASE` before parsing names (see 6 below).
2. For each name, recursively search the four packaged entry types — `ontology/object/**/{name}.md`, `ontology/operation/**/{name}.md`, `ontology/rule/**/{name}.md`, `ontology/metric/**/{name}.md`. If none exists, warn: "⚠️ 未找到文件：{name}，已跳过。"
3. The resolved list is TARGET_FILES. If all names were invalid, fall back to full mode.
4. Compute RELATED_FILES: for each target file, read it and collect all `[[link]]` stems. Also scan all other ontology files and include any whose `[[link]]` targets include a TARGET_FILE stem. Remove TARGET_FILES from this set.
5. Display:
   ```
   增量校验模式：检查 {TARGET_FILES joined by 、}
   相关文件未包含在本次校验中：{RELATED_FILES joined by 、}
   ```
6. **只查改动（change-only）**：若取到了 `CHANGE_BASE`（/ontology-update 传入改动前的版本；校验过期后点「刷新校验」时，平台传入上次确认校验时的版本和之后改过的条目名），计算本次改动。`git diff` 报错（版本不存在）时不进入只查改动模式，按普通增量模式校验：

   ```bash
   git diff {CHANGE_BASE} -- {TARGET_FILES 的路径，空格分隔}
   ```

   - 结果记为 `CHANGE_DIFF`（含已暂存与未暂存的改动）。没有任何改动的目标文件从 TARGET_FILES 中去掉；全部为空则跳过 Phase B 的语义检查（规则检查照常）。
   - `RELATED_FILES` 改为只取 `CHANGE_DIFF` 新增、删除行里出现的 `[[链接]]`，不再收集全部引用方；引用方由语义检查子任务在改动涉及输入、输出时按需读取。
   - `CHANGE_DIFF` 超过 800 行时不进入只查改动模式，按普通增量模式校验。
   - 第 5 步的提示改为：`本次只检查改动部分：{TARGET_FILES joined by 、}`。

If $ARGUMENTS is empty, proceed in **full mode** (no message needed).

**Determine SCOPE**（用于报告文件命名）：
- 全量模式：`SCOPE = all`。
- 增量模式：按 `TARGET_FILES` 所属目录计算：
  - 若全部目标都属于 `ontology/object/` → `SCOPE = objects`
  - 若全部目标都属于 `ontology/operation/` → `SCOPE = operation`
  - 若全部目标都属于 `ontology/rule/` → `SCOPE = rule`
  - 若全部目标都属于 `ontology/metric/` → `SCOPE = metric`
  - 跨多个分类 → `SCOPE = all`
- 后续报告文件名统一使用 `reports/{YYYYMMDD}-{HHMMSS}-{SCOPE}-rule.md` 与 `reports/{YYYYMMDD}-{HHMMSS}-{SCOPE}-semantic.md`，其中 `{YYYYMMDD}-{HHMMSS}` 是开场的 `ts`；报告正文里的 `{YYYY-MM-DD HH:MM}` 取开场的 `time`。

---

## 业务知识识别（贯穿整个命令）

整个 validate 命令期间始终遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md`。
rule-check-agent 与 semantic-check-agent 的 prompt 都需 transclude 该文件全文。

---

## Step 1: Check ontology exists

List markdown files recursively in `ontology/object/` and `ontology/operation/`. If both directories have no markdown files, tell user: "未找到本体文档，请先运行 `/ontology-extract-object`。" 然后：

```bash
python3 .claude/scripts/state_helper.py release validate
```

Stop.

---

## Phase A: 规则检查

### A1: Dispatch rule-check agent

Read `.claude/agents/rule-check-agent.md`. Dispatch it as a subagent.

在 dispatch prompt 顶部（在任何输入变量之前）插入：

```
{开场输出的 `knowledge` 不为「无」时：原样粘贴在此处，紧跟一行分隔符 ---}
```

If incremental mode: include in the dispatch prompt: "TARGET_FILES: {space-separated stems from TARGET_FILES}"

在 dispatch prompt 底部（在已有的收尾指令之后）追加：

```

---

请阅读并遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md` 的「业务知识识别守则」。
```

Wait for it to return a JSON array of issues.

### A2: Generate rule check report

Generate filename: `reports/{YYYYMMDD}-{HHMMSS}-{SCOPE}-rule.md`（`SCOPE` 已在 Step 0.5 计算；`{YYYYMMDD}-{HHMMSS}` 是开场的 `ts`）

Parse the JSON array. Group issues by `file`. Within each file, sort by severity: 错误 → 警告 → 建议. Remove exact duplicates (same `file` + same `message`).

Count totals: E = error count, W = warning count, S = suggestion count.

Write the report:

```markdown
## 规则检查结果 {YYYY-MM-DD HH:MM} Asia/Shanghai
（共 {N} 个问题：{S_COUNT} 自动修复 / {C_COUNT} 需业务判断）

### {filename1}
- 🔧 ⚠️ [术语不一致] {message} → 已自动修复
- [ ] ❌ [逻辑缺陷] {message}

### {filename2}
- 🔧 ⚠️ [链接失效] {message} → 已自动修复
- [ ] ⚠️ [参数未使用] {message}
```

Simple issues (auto-fixable) use `🔧` prefix. Complex issues (need judgment) use `[ ]` prefix.

If no issues (N=0): write "（无问题，本体文档通过全部规则检查。）" — skip to Phase B.

### A3: Auto-classify issues

Classify each issue from the A1 JSON array automatically — no user interaction in this step.

**Simple** (auto-fix, no judgment needed):
- `链接失效` — `[[Link]]` has no matching file
- `结构缺失` — required section heading missing
- `表格格式` — required table column missing
- `术语不一致` — only when message contains a clear correction target (contains "该字段定义在" or "应通过" or similar phrasing that identifies the correct location)
- `列名对账` — only severity `错误` (message contains "英文名称改为"): the real column name is already known
- `字段名称冲突` — when the issue includes the conflicting fields and enough semantic context exists; rename the conflicting alias to an accurate unique alias, never delete it

**Complex** (requires expert judgment):
- All other categories: 逻辑缺陷 / 参数未使用 / 输出不可达 / 子流程不匹配 / 业务不合理 / 描述歧义 / 关联不合理
- `术语不一致` where the message does NOT contain a clear correction target
- `列名对账` with severity `警告` (declared table missing, or attributes without a same-name column — needs to decide rename / derived / 非库字段)

### A4: Auto-fix simple issues + show summary

If no simple issues, skip to A5.

#### A4a: Bulk-apply via rule-fix-agent

Read `.claude/agents/rule-fix-agent.md`. Dispatch it as a subagent with:

```
{开场输出的 `knowledge` 不为「无」时：原样粘贴在此处，紧跟一行分隔符 ---}

RULE_ISSUES = {A3 分类后 simple 列表的 JSON 数组，按列表顺序为每条赋 issue_id = 1..N（仅本 A4 内部使用，不进规则报告）}
ONTOLOGY_ROOT = ontology/
```

Wait for it to return a JSON array `APPLY_RESULTS`，按 `issue_id` 索引。

> ⚠️ agent 已经把 Edit 落盘了——主命令不要再重复 Read+Edit。后续走 `APPLY_RESULTS` 摘要、`git diff`、`git checkout` 三条路径。
>
> **Scope guardrail（保留）**：自动修复**只能**修改 `ontology/` 路径下的文件——rule-fix-agent prompt 已经内置了这条栅栏。若 `APPLY_RESULTS` 中出现 `reason: scope_out_of_ontology` 的条目，把它在 A5 当成复杂问题展示。曾出过 fix 步骤误清空 `.claude/settings.json` env 块的事故。

**完整性兜底**（防 agent 漏报致 issue 静默丢失——HARD CONTRACT 失效时的最后一道防线）：

读到 `APPLY_RESULTS` 后，对每个出现在 `RULE_ISSUES` 但未出现在 `APPLY_RESULTS` 的 `issue_id`，补一条 `{issue_id, applied: false, reason: "agent_truncated_output", proposed_change: "（agent 未返回该条结果，请人工接续）"}`。这些条目走原有 `applied:false` → A5 的人工接续路径，summary 表显示为 `⚠ agent 漏报`。

> 不在这里 normalize `status:"fixed"` → `applied:true`：HARD CONTRACT 已明确禁字段名漂移，悄悄兜底等于把违规当合规，下次会复发。schema 违规 → 当作 missing 补 false 即可。

#### A4b: 告诉用户修了几处

不展示带文件位置和检查项名称的表格。只用一句业务话说结果，如「规则检查自动修了 {APPLIED_COUNT} 处（链接、表格格式、列名），还有 {SKIPPED_COUNT} 处要再看」。

字段名称冲突的已应用修复直接保留并进入回归检查；修复代理只能改写冲突别名，不能删除别名、修改字段 key 或修改无冲突字段。
其他已应用的机械修复也直接保留；未应用条目自动并入 A5 的复杂问题列表。

#### A4c: 处理结果（不等回复）

- `applied: true` 条目直接保留，报告里保留 🔧 标记，进入 A5.5 回归检查。不问「确认 / 逐条复审 / 全部撤销」：每轮结束自动存成版本，
  用户要撤销可以「撤回这一轮」或在对话里说要撤哪条。
- `applied: false` 条目：合并到 A5 的复杂问题列表（带 `proposed_change` 作为起点）。

### A5: 逐条处理复杂问题

If no complex issues, skip to A5.5.

不给用户列带文件位置和检查项名称的编号清单，也不问「要处理哪些」。逐条判断：

1. **规则能修的直接修**：资料、数据或其他文档里有依据，能确定改法的（如参数在逻辑里确实没用到、资料写明了该用哪个）——照 `proposed_change` 或依据修改，报告里记 `✅`。
2. **需要业务判断的登记后问**：资料答不了、改法会改变业务结论的，改写成业务问题（不出现检查项名称、文件位置），按 `INTERACTION_CONVENTIONS.md`「提问规程」登记（落点是这个问题所在的对象、操作、规则或指标），登记通过后先 `acquire validate confirm` 再弹卡（同一轮的几题合成一张卡），回复后 `acquire validate start`，照答案改，改完 `blueprint.py applied`，报告里记 `✅`。登记返回 `decided` 的直接照答案改。
   - 例：❌「[参数未使用] 创建补货单 的输入参数 在途数量 未在逻辑中使用」→ ✅「计算补货量时，要不要扣掉已经在路上的货？资料里没写。」选项「扣掉在途数量」/「不扣」。
3. **两样都不是的记 `⏭️`**：比如检查本身误报、问题不影响知识包内容。报告里把这一行记成 `⏭️` 并在行尾写原因（一句业务话）。

类型问题先区分原值与脱敏样本：`TABLE_PROFILE.masked=true` 的区间、哈希或星号不能证明类型冲突，
须核对 `source_type` 与业务定义；缺类型证据记「未验证」，不能为消除提示把金额改成字符串。
检查报告的错误、警告与实际提交/发布门禁分开说明；是否阻断以对应程序回执为准，不把报告提示说成已发生的提交失败。
报告只记录检查结论和修改内容，不写本轮「已提交 / 未提交」或项目版本号；平台在回复后保存修改，报告页面与对话以宿主最终回执显示保存状态。

自主构建时同样处理：登记的问题由平台按登记的把握代答，挂起的留 `[ ]`，在报告行尾写「等你回答」。

用户主动在对话里说「跳过」「只处理 1,3」时照用户说的做：说跳过的记 `⏭️`，没处理的留 `[ ]`。

### A5.4: 落实已经答了的决定

```bash
python3 .claude/scripts/blueprint.py decisions --unapplied
```

没有输出时跳过本步（命令报错、项目还没有这项功能时也跳过）。每行是一个用户已经答了、还没落到文档里的决定（`决定N｜落点｜答案`），逐条：

- 照答案改落点对应的文档，改完运行 `python3 .claude/scripts/blueprint.py applied 决定N`；
- 落实不了的（落点已经删了、答案和资料矛盾等），写进规则检查报告末尾，记 `- [ ]`，用业务话写哪个决定、为什么没落实，不写登记号：

```markdown
### 已经答了、还没落实的决定
- [ ] 「门店 · 月销售额」已定「建成指标」，还没有这个指标：资料里找不到计算口径
```

这些行算待处理，挡住校验完成。

### A5.5: 回归规则检查

Re-dispatch the rule-check-agent (same as A1, with the same TARGET_FILES if in incremental mode). Wait for it to return results.

Filter the new results: remove any issue whose `file` + `message` combination was already present in the A1 results. Only issues not previously seen count as regressions introduced by the fixes.

回归检查只做这一轮：查出的新问题写进报告留待处理，这一轮不再修、不再复查。

**If regressions found:**

Append them to `reports/{rule-filename}` under a new section:

```markdown
### 回归检查发现的新问题（{YYYY-MM-DD HH:MM} Asia/Shanghai）
- [ ] ❌ [{category}] {message}
- [ ] ⚠️ [{category}] {message}
```

Tell the user:
"修复后发现 {N} 个新问题（可能由本次修改引入），已追加至报告，留待处理。"

不问用户、不进 A3→A5，直接进入 A6（这些行保持 `[ ]`，算待处理）。

**If no regressions:** Tell user "回归检查通过，未发现新问题。" and proceed to A6.

---

### A6: Update rule report and commit

Update `reports/{rule-filename}`:
- `🔧` items (auto-fixed simple): keep as-is (already marked as auto-fixed)
- items that were fixed → `✅`
- items A5 判为不用处理的、用户在对话里说跳过的 → `⏭️`，行尾写原因
- 登记了、还在等用户回答的，用户只让处理部分编号时没处理的 → keep as `[ ]`

写法是把行首的 `[ ]` 换掉，如 `- [ ] ❌ [逻辑缺陷] …` → `- ⏭️ ❌ [逻辑缺陷] … （原因：…）`。只有 `[ ]` 算待处理（挡住校验完成和发布）；`⏭️` 是写明原因不处理的，不挡。

```bash
git add ontology/ reports/
git commit -m "fix: address rule check issues"
```

不问用户，直接进入 Phase B（工作过程里说一句「规则检查做完了，接着做语义检查」）。

---

## Phase B: 语义检查

### B1: Dispatch semantic-check agents

语义检查的子任务边查边记：问题逐项记进问题目录，回复只有一句话小结，不再返回 JSON。

1. 建问题目录（`MODE` 取 `full` / `incremental` / `change`，对应全量、增量、只查改动）：

   ```bash
   python3 .claude/scripts/semantic_issues.py init --mode {MODE}
   ```

   输出的路径记为 `ISSUES_DIR`。接着跑脚本检查：语义检查里按写法就能判定的部分（同名属性口径、对象生命周期、写作风格四条等，见 `.claude/VALIDATION_BOUNDARIES.md`「语义检查里由脚本查的部分」）由它查，问题记进同一个目录；它还给四个检查项筛出候选，子任务只判候选。

   ```bash
   python3 .claude/scripts/semantic_rules.py scan --dir {ISSUES_DIR}
   ```

   增量模式加 `--files {TARGET_FILES 的名称，空格分隔}`；只查改动模式再加 `--base {CHANGE_BASE}`（改动前就有的问题不记）。退出码不是 0 也不停下，照常派子任务（子任务拿不到候选会自己全量判断）。

2. 定要派的部分 `PARTS`：
   - 全量模式：`operation`、`object`、`cross` 三个；
   - 增量模式（有 TARGET_FILES、没有 CHANGE_DIFF）：TARGET_FILES 里有操作（`ontology/operation/`）才派 `operation`，有对象（`ontology/object/`）才派 `object`，`cross` 总是派；
   - 只查改动模式（有 CHANGE_DIFF）：不拆，只派一个 `all`。

3. Read `.claude/agents/semantic-check-agent.md`. 在**同一条消息里**一起派出 `PARTS` 的每个子任务（每部分一个），不要等前一个回来再派下一个。每个派发提示依次是：
   - 第一行按工作区规则「子任务派发」写阅读 agent 文件那句；
   - 紧接两行 `PART: {部分}`、`ISSUES_DIR: {ISSUES_DIR}`（写在知识区块前面：子任务卡片按派发提示前段取名）；
   - {开场输出的 `knowledge` 不为「无」时：原样粘贴在此处，紧跟一行分隔符 ---}
   - If incremental mode: "TARGET_FILES: {space-separated stems from TARGET_FILES}" 与 "RELATED_FILES: {space-separated stems from RELATED_FILES}"
   - If change-only mode (Step 0.5 第 6 条): additionally include `CHANGE_DIFF_CMD: git diff {CHANGE_BASE} -- {TARGET_FILES 的路径，空格分隔}`（子任务自己运行它取 CHANGE_DIFF；不要把 diff 原文抄进派发提示）
   - 底部（在已有的收尾指令之后）追加：

     ```

     ---

     请阅读并遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md` 的「业务知识识别守则」。
     ```

4. 子任务都回来后（出错、超时的也算回来）查进度：

   ```bash
   python3 .claude/scripts/semantic_issues.py status --dir {ISSUES_DIR} --parts {PARTS，逗号分隔},script
   ```

   - `script`（脚本检查）未标完成：把第 1 步的脚本检查命令原样再跑一次，不派子任务；还没标完成就把「脚本检查」记进 `UNFINISHED_CHECKS`。
   - 有缺项的部分（子任务出错、超时或漏标）**补派一次**：派发提示同第 3 步，另在 `ISSUES_DIR` 那行后加一行 `ONLY_CHECKS: {status 列出的缺项，顿号分隔}`；`all` 没标完成的原样补派一次。已记的问题保留，不要清空目录；几个部分都要补派时同样在同一条消息里一起派。
   - 补派的都回来后再 `status` 一次；还缺的检查项记为 `UNFINISHED_CHECKS`（按部分列，如「对象类：关联合理性、业务合理性」），不再补派。

5. **全量模式在修复前独立补查一次**。B1 开始到 B2 清单写好前，保持本体内容不变。用 `python3 .claude/scripts/semantic_issues.py init --mode full` 创建独立的 `SUPPLEMENT_DIR`，按第 3 步再派一次 operation、object、cross，分别标明「修复前补查」，把 ISSUES_DIR 换成 SUPPLEMENT_DIR。不要传初查结果。按文档反查各项，候选清单不存在时按原文查。用 `status --dir {SUPPLEMENT_DIR} --parts operation,object,cross` 核对完成情况，漏项在报告中标明「补查未完成」和范围，不再加轮。脚本初查结果沿用。增量、只查改动、回归都跳过补查。

6. 合并：

   ```bash
   python3 .claude/scripts/semantic_issues.py merge --dir {ISSUES_DIR}
   ```

   全量时在这条命令后追加 `--supplement {SUPPLEMENT_DIR}`，合并两个目录的发现。提示语义输入已变或版本无法核对时，不按旧清单修复，说明本次检查的版本已经失效，释放锁并结束。补查未完成但版本一致时保留已有结果，说明缺项。合并成功后进入 B2。

### B2: Generate semantic check report

Generate filename: `reports/{YYYYMMDD}-{HHMMSS}-{SCOPE}-semantic.md`（`SCOPE` 沿用 Step 0.5 的取值；`{YYYYMMDD}-{HHMMSS}` 是开场的 `ts`）

Parse the JSON array merged in B1 第 6 步. Group issues by `file`. Within each file, sort by **`confidence` first (high → medium → low)**, then severity (错误 → 警告 → 建议). 核对同一位置、同一业务条件、同一缺陷的不同表述，合并为一条并保留证据。同一文件的不同字段、分支和条件仍分别列出。结论冲突时标明需确认，不能按其中一个结论自动修改。

Count totals: E = error count, W = warning count, S = suggestion count.
Also count by confidence: H = high, M = medium, L = low.

Maintain a session-local counter `NEXT_SEMANTIC_ISSUE_ID`, initialized to `1` for the first B2 report in this validation run. Assign every semantic issue a globally unique numeric ID as you write the report. If B5 later appends regression issues, continue numbering from the current counter value; do not reset.

**Confidence icon map**: `high` → 🔴、`medium` → 🟡、`low` → 🔵（附在 severity icon 之前）。

Write the report:

```markdown
## 语义检查结果 {YYYY-MM-DD HH:MM} Asia/Shanghai
（共 {N} 个问题：{E} 错误 / {W} 警告 / {S} 建议；置信度 {H} 高 / {M} 中 / {L} 低）


### {filename1}
1. 🔴 ❌ [{category}] {message}
   依据：{evidence}
2. 🟡 ⚠️ [{category}] {message}
   依据：{evidence}

### {filename2}
3. 🔵 💡 [{category}] {message}
   依据：{evidence}
```

If the agent didn't provide `confidence`, default to `medium` and render 🟡. If no `evidence`, omit the 依据 line.

`UNFINISHED_CHECKS`（B1 第 4 步）非空时，在标题行下面加一行 `未完成的检查项：{UNFINISHED_CHECKS，部分之间用「；」分隔}`。

**只查改动模式**：先写 `origin = change` 的问题（按上面的文件、置信度规则排列），再写一节原有问题，编号接着往下排：

```markdown
### 原有问题（与本次改动无关，不影响本次结论）
{id}. 🟡 ⚠️ [{category}] {file} → {message}
```

没有 `origin` 的问题按 `change` 处理。标题行的计数只算 `change` 问题，另起一行写「另有 {K} 个原有问题，见文末」。

If no issues (N=0): write "（无问题，本体文档通过全部语义检查。）"；`UNFINISHED_CHECKS` 非空时改写「（已做的检查项没有发现问题。）」，并告诉用户哪些检查项没做完 — skip to B5.

### B3: 定下这一轮要修的问题

先写完整清单，向用户一次汇总所有发现和报告位置，按业务对象或操作列出问题、影响和需确认事项，再开始修复。默认 `B4_SELECTED` 为本轮有依据的错误与警告（只查改动模式下仅含 `change`）。纯表述偏好、建议和低置信推断保留在清单，除非用户明确选择，否则不改动业务定义。影响业务结论或证据冲突的交给 B4d 确认。
`UNFINISHED_CHECKS` 非空时加一句「{UNFINISHED_CHECKS}这几项这次没查」。

用户主动在对话里说时照用户说的做：
- **输入编号如 1,3**：`B4_SELECTED` 只取这些编号（编号与报告一致）；不存在的编号提示「编号 X 不存在，已忽略」；
- **跳过**：`B4_SELECTED` 置空，本轮列出的问题进 `B4_SKIPPED`，进入 B6；
- **只修高置信**：`B4_SELECTED` 只取 `confidence == "high"` 的；
- **原有问题也修**：把原有问题的编号并进 `B4_SELECTED`。

Initialize session-local state for Phase B:
- `B4_MODIFIED`: stems of files actually modified during semantic fixes; start empty when Phase B begins and append on each actual file change
- `B4_FIXED`: issue IDs successfully fixed in this report; start empty when Phase B begins
- `B4_SKIPPED`: issue IDs not handled, each with a one-line reason; start empty when Phase B begins

Per selection round before entering B4:
- `B4_SELECTED`: the selected issue IDs for this round

### B4: Apply fixes

If `B4_SELECTED` is empty, do not enter the fix loop; proceed directly to B6.

每轮修复开始前先 `git add ontology/` 暂存当前内容（不提交），让 B5 能单独取出本轮修复的改动。

#### B4a: Bulk-apply via semantic-fix-agent（默认路径）

Read `.claude/agents/semantic-fix-agent.md`. Dispatch it as a subagent with:

```
{开场输出的 `knowledge` 不为「无」时：原样粘贴在此处，紧跟一行分隔符 ---}

SEMANTIC_ISSUES = {把 B1 合并出的 issue 列表过滤为 B4_SELECTED 子集后的 JSON 数组，每条带上 B2 分配的 issue_id}
ONTOLOGY_ROOT = ontology/
```

Wait for it to return a JSON array of apply results。把返回结果按 `issue_id` 索引为 `APPLY_RESULTS`。

若子任务因执行轮数上限失败，没有完整结果：先检查本轮 `git diff` 和原报告，已保存的改动逐项核对，不能直接重放。把尚未完成的编号按同一目标文件分批（每批最多 3 条），带上已完成编号派发接续；每个未完成编号最多追加一次接续。逐批核对回执和实际差异，再进行 B5 回归。仍失败的编号保持待处理，说明原因；未核对前不得说全部修好或将编号记为已修复。

> ⚠️ agent 已经把 Edit 落盘了——主命令不要再重复 Read+Edit 同一文件。后续操作只走 `APPLY_RESULTS` 摘要、`git diff`、`git checkout` 三条路径。

**完整性兜底**（防 agent 漏报致 issue 静默丢失——HARD CONTRACT 失效时的最后一道防线）：

读到 `APPLY_RESULTS` 后，对每个出现在 `B4_SELECTED` 但未出现在 `APPLY_RESULTS` 的 `issue_id`，补一条 `{issue_id, applied: false, reason: "agent_truncated_output", proposed_change: "（agent 未返回该条结果，请人工接续）"}`。这些条目走原有 B4c 的 `applied:false` → B4d 人工接续路径（"确认"回复也会把它们转入 B4d，不会直接进 B5），summary 表显示为 `⚠ agent 漏报`。

> 不在这里 normalize `status:"fixed"` → `applied:true`：HARD CONTRACT 已明确禁字段名漂移，悄悄兜底等于把违规当合规，下次会复发。schema 违规 → 当作 missing 补 false 即可。

#### B4b: 告诉用户修了几处

不展示带文件位置和检查项名称的表格。只用一句业务话说结果，如「语义检查自动修了 {APPLIED_COUNT} 处，还有 {SKIPPED_COUNT} 处要再看」，然后按 B4c 往下走（每轮结束自动存成版本，要撤销可以「撤回这一轮」，或在对话里说要撤哪条）。

#### B4c: 处理结果

- 默认（不等回复）:
  - 对 `APPLY_RESULTS` 中 `applied: true` 的每条，把 `issue_id` 加入 `B4_FIXED`，把 `files_changed` 的 stems 加入 `B4_MODIFIED`。
  - 对 `applied: false` 的条目（agent 主动放弃的）→ 进入 B4d 逐条处理。
- 用户之后在对话里主动要求 **逐条复审**:
  - 对每条 `applied: true` 走子流程：
    ```
    [复审 {n}/{APPLIED_COUNT}]
    编号：{issue_id}  文件：{file}
    问题：{message}
    实际改动：{change_summary}
    ```
    展示 `git diff -- {file}` 的关键片段，让用户回 **保留** / **撤销** / **我来重写**（等回复前 `acquire validate confirm`，回复后切回 `start`）。
    - 保留: `issue_id` 进 `B4_FIXED`，files 进 `B4_MODIFIED`。
    - 撤销: 用 `git checkout -- {files_changed}` 还原；`issue_id` 进 `B4_SKIPPED`。
    - 我来重写: 撤销 agent 的改动，进入 B4d 让用户为该条提供方案。
  - 复审结束后，未 applied 的条目同样进入 B4d。
- 用户主动要求 **全部撤销**:
  - 收集所有 `applied: true` 条目的 `files_changed`，`git checkout -- {files...}` 还原。
  - 把 `APPLY_RESULTS` 标记为全部未处理，这些编号行保持原样，等用户在对话里说怎么处理（不再逐条问）。

#### B4d: 逐条处理没修的问题

对 `applied: false` 的 issue，按 A5 的三种做法逐条处理，不问「确认修改 / 我来提供方案 / 跳过」：

1. 资料、数据或其他文档里有依据、能确定改法的：主命令直接 Read+Edit（`proposed_change` 可做起点），`issue_id` 进 `B4_FIXED`，files 进 `B4_MODIFIED`；
2. 需要业务判断的：改写成业务问题，按 `INTERACTION_CONVENTIONS.md`「提问规程」登记（落点是问题所在的条目）后问（等回复前 `acquire validate confirm`，回复后切回 `start`），照答案改，改完 `blueprint.py applied`；`issue_id` 进 `B4_FIXED`。自主构建挂起、还在等回答的，编号行保持原样；
3. 两样都不是的（误报、不影响知识包内容）：`issue_id` 进 `B4_SKIPPED`，记一句原因。

用户主动说「我来重写」或给了自己的改法时，按用户说的 Edit，`issue_id` 进 `B4_FIXED`；用户说「全部撤销」后，没修的编号行保持原样，等用户在对话里说怎么处理。

B4d 处理完毕后进入 B5。

### B5: 回归语义检查

If B4_MODIFIED is empty (no files were modified), skip this step and proceed to B6.

Re-dispatch the semantic-check-agent in **regression mode**（全量、增量、只查改动三种模式通用；不拆部分）。先另建一个问题目录：

```bash
python3 .claude/scripts/semantic_issues.py init --mode regression
```

输出的路径记为本轮的 `ISSUES_DIR`。派发提示按工作区规则「子任务派发」第一行要求完整阅读 agent 文件，之后附：

```
PART: all
ISSUES_DIR: {本轮 ISSUES_DIR}
TARGET_FILES: {B4_MODIFIED 的 stem，空格分隔}
REGRESSION_ISSUES: |
{本轮修复的问题，每条一行：issue_id、file、message 原文}
CHANGE_DIFF_CMD: git diff -U3 -- {B4_MODIFIED 的路径，空格分隔}
```

`CHANGE_DIFF_CMD` 由子任务自己运行，拿到的是未暂存部分（B4 开始前已暂存，即本轮修复的改动）的原文；不要自己运行后把输出抄进派发提示。不传 RELATED_FILES，也不要在派发提示里另加检查范围。子任务回来后 `python3 .claude/scripts/semantic_issues.py merge --dir {本轮 ISSUES_DIR}`，输出的 JSON 数组就是回归结果。

逐项核对原问题和改动。原问题仍然存在时，撤销其已修复标记，在原编号下写明原因并标记待处理。只换了表述的不要重复列出。只有能定位到本轮改动引入的冲突才记为回归。证据不足时标明需要核对。同步更新报告总数和各状态数量。

回归检查只做这一轮：查出的新问题写进报告留待处理，这一轮不再修、不再复查，也不问用户。

**If regressions found:**

Append them to `reports/{semantic-filename}` under a new section:

```markdown
### 回归检查发现的新问题（{YYYY-MM-DD HH:MM} Asia/Shanghai）
- [ ] {next_id}. ❌ [{category}] {message}
- [ ] {next_id+1}. ⚠️ [{category}] {message}
```

按原编号汇总未修复项，另列有差异依据的新增问题和位置。待处理项写为 `- [ ] {编号}. {问题}`，再进入 B6。

若没有新增问题，仍须按原编号说明未修复项和未完成的检查范围。仅在核查完成且原问题均已解决时告知用户回归检查通过。随后进入 B6。

---

### B6: Update semantic report and commit

Update `reports/{semantic-filename}`:
- 经回归确认未修复的编号从 `B4_FIXED` 中移除，保留原编号并标为 `- [ ]`。其余 `B4_FIXED` → replace the numbered prefix with `✅`
- Issue IDs in `B4_SKIPPED` → replace the numbered prefix with `⏭️`，行尾写原因
- Issue IDs never selected for processing → keep their original numbered lines unchanged

Example:

```markdown
✅ ❌ [逻辑缺陷] {message}
⏭️ ⚠️ [描述歧义] {message}
3. 💡 [关联不合理] {message}
```

```bash
git add ontology/ reports/
git commit -m "fix: address semantic check issues"
```

**BFO 参考提醒（可选）**：按 `.claude/reference/BFO_MODELING_GUIDE.md` §10 评估：
- 扫描本次 semantic 报告中所有 issue 的 `category`，与 §10.2「校验报告 issue category 关键词」做子串匹配，得到 `matched_categories`（去重，最多取 5 个）。
- 命中 → 在收尾小结前**单独一行**按 §10.3「校验报告触发形式」输出提示。本命令本次执行只触发一次。
- 未命中 → 不输出。

提交后先 `python3 .claude/scripts/state_helper.py release validate --stamp validate_last_run`，再写收尾小结。

**Operation 范式 / 断言驱动测试参考提醒（可选）**：按 `.claude/reference/OPERATION_PARADIGM_GUIDE.md` §七「校验完成或 trace 场景确认前」与 `.claude/reference/ASSERTION_DRIVEN_TESTING_GUIDE.md` §十一「校验完成后」输出提示；若用户本会话已表达"不需要 / 知道了 / 已判别 / 已按断言型补充"，本次不再提示。本命令本次执行只触发一次。

Tell user:
"💡 可选参考：现有校验/追踪默认更适合 SOP 流程型；若本次 Operation 包含规则引擎、红线拦截、连续阈值、多判定器组合或审计链，可先对照 Operation 范式。
可参阅 `.claude/reference/OPERATION_PARADIGM_GUIDE.md` §三 / §四核对范式；若判定为断言驱动型或混合型，再参阅 `.claude/reference/ASSERTION_DRIVEN_TESTING_GUIDE.md` §六 / §七，人工核对审计链贯通、规则不冲突、写入器前置审计与边界值口径。无需中断当前流程。

{汇总本轮检查范围、发现数、修复数、建议和待处理数，以及报告位置。还有漏查或未通过项时写明具体原因，不宣称全部通过。发布检查由平台另行执行。}"

不列下一步菜单（界面的建议条会给出）。用户之后在对话里说「生成示例数据」「场景模拟」「交互模拟」「整体视图」「扫描脚本候选」「生成脚本」「提取对象」「提取操作」「追加资料分析」「校验」（和界面按钮同名），按下面的分支做；「校验」从本命令 Step 0 重新开始。

> 锁已在小结前释放；下面分支里的 release 再调一次无害。

**If user replies 生成示例数据:** release validate，然后 read `.claude/commands/ontology-mock.md`（场景模拟能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow its instructions.

**If user replies 场景模拟:** ask "要追踪哪个逻辑（如「创建订单」）？或回复 **全部** 追踪所有逻辑：". Then release validate 并 read `.claude/commands/ontology-trace.md`（场景模拟能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow its instructions with `ontology/operation/{用户说的逻辑}.md`（用户回复 **全部** 时传 `全部`）.

**If user replies 交互模拟:** ask "要交互模拟哪个逻辑（如「创建订单」）？或回复 **选择** 让我列出所有逻辑：". Then release validate 并 read `.claude/commands/ontology-trace.md`（场景模拟能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow it with `交互 ontology/operation/{用户说的逻辑}.md`（如果用户回复 **选择**，传 `交互`）。

**If user replies 整体视图:** release validate，然后 read `.claude/commands/ontology-overview.md` and follow its instructions.

**If user replies 扫描脚本候选:** release validate，然后 read `.claude/commands/ontology-codegen-scan.md`（代码生成与求解能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow its instructions.

**If user replies 生成脚本:** release validate，然后 read `.claude/commands/ontology-codegen.md`（代码生成与求解能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow its instructions.

**If user replies 提取对象:** release validate，然后 Read `.claude/commands/ontology-extract-object.md` and follow its instructions with these overrides: MODE = incremental; collect EXISTING_FILES from current `ontology/object/` contents before dispatching the agent. After the agent returns its summary, say "对象已增量提取，要重新校验可以说「校验」。" — 用户说校验时 restart from Step 1 of this command.

**If user replies 提取操作:** release validate，然后 Read `.claude/commands/ontology-extract-operation.md` and follow its instructions with these overrides: MODE = incremental; collect EXISTING_FILES from current `ontology/operation/` contents before dispatching the agent. After the agent returns its summary, say "操作已增量提取，要重新校验可以说「校验」。" — 用户说校验时 restart from Step 1 of this command.

**If user replies 追加资料分析:** Ask: "请描述要补充的分析方向（例如：「XX子流程的逻辑细节」「YY对象的状态转换」「某个引用断裂的缺失实体」）：". Then release validate 并 read `.claude/commands/ontology-research.md` and follow it using **追加资料分析（append）mode** with the user's direction as FOCUS_DIRECTIONS; **skip research's Step 5 next-step prompt** (do not ask about running flowchart). After research completes, stop，不问「要增量提取哪一类」（资料分析变了，提取对象、提取操作会显示过期，界面的建议条会给出）；用户之后说「提取对象」「提取操作」时按增量模式做，说「校验」时 restart from Step 1.

**If user replies 完成:** `python3 .claude/scripts/state_helper.py release validate`，Stop.
