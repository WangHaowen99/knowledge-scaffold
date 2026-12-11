把数据表、列和对象、属性逐项对照，处理脚本判断不了的项。补充说明：$ARGUMENTS

对照由脚本算：`python3 .claude/scripts/schema_reconcile.py`（用法见脚本开头）。结果写在 `reports/schema-reconcile.json`
与 `.md`，界面的「数据表对照」「缺数据」卡片读同一份。每一项归进四类之一并带原因：已绑定；表里多出（技术字段 /
建议补进本体 / 待判断 / 不需要）；本体多出（扩展 / 缺数据 / 可能在别处）；对不上（类型 / 取值 / 跨表 / 一表多对象 /
主键）。批量自动对照只处理两种：**待判断**的项，和带**中等置信度候选**（0.5 ≤ score < 0.8）的项；score ≥ 0.8 是高置信度。
批量对照时，对不上、缺数据、扩展留给用户在卡片里处理。用户在补充说明中点名某项时，按该项的证据定向核对，不适用批量跳过规则。

定向处理只核对点名项：本轮不自动执行 `/ontology-validate`，不转入规则检查、语义检查或其他建模步骤。
即使流程建议下一步是校验，也先完成本项并结束本轮。需要核验修改时只核对涉及的定义与来源，重算对照后明确说明该项已解决、仍有差异或缺少哪些依据。

## Step 0: 前置检查

遵循 `.claude/STEP0_TEMPLATE.md`，COMMAND_NAME = `reconcile-schema`。简述：

```bash
python3 .claude/scripts/state_helper.py begin reconcile-schema reconcile
```

- `lock: resume:{phase}` → 接着做；`restart` 从头做。
- `prereq: missing:对象已提取` → 按 **跳步守卫** 提示："还没有对象，没有东西可以和数据表对照。" 选项 **先做 提取对象**（/ontology-extract-object），然后停下。

然后 `python3 .claude/scripts/schema_reconcile.py mode`：`mode` 为 `schema` 时告诉用户"对象来源是数据表，对象由程序按表生成，不用对照。"，`release reconcile-schema` 后停下。

命令结束前 `release reconcile-schema`。

## Step 1: 对照

```bash
python3 .claude/scripts/schema_reconcile.py report
```

stdout 是 `{"status", "fingerprint", "counts", "files"}`。`counts.bound + table_extra + ontology_extra + mismatch` 为 0（项目里还没有
数据表）时告诉用户"项目里还没有数据表，先上传数据表或接入数据源。"，`release` 后停下。结果不在对话里转述：要看时读
`reports/schema-reconcile.md`（每项一行，带 id），派子任务时只传路径。

`counts.pending` 为 0、也没有中等置信度候选，且用户没有点名待处理项时跳到 Step 4。点名“对不上”项时仍进入 Step 2，把对应项与用户要求带给子任务。

## Step 2: 判断

工作过程里说一句"正在把数据表和对象逐项对照"。Read `.claude/agents/reconcile-schema-agent.md`，派子任务：

```
RESULT_FILE: reports/schema-reconcile.json
REPORT_PATHS: {research/ 下已验收的资料分析报告，逗号分隔；没有写 (无)}
SUMMARY_PATHS: {ontology/diagrams-summary/*.md，逗号分隔；没有写 (无)}
BUILD_MODE: {陪伴建模 | 自主构建}
{$ARGUMENTS 非空时：USER_NOTE: $ARGUMENTS}
```

子任务按代理文档用 `bind` / `decide` 落地能判断的项，返回 JSON：`applied`（落地了几项）、`created`（补建的对象文件）、
`questions`（拿不准、要用户定的）、`unmatched`（属性改名后脚本里没改的引用）、`notes`。

## Step 3: 拿不准的合成一次决策〔自主构建跳过：拿不准的留着「待判断」，不问〕

`questions` 为空时跳过。否则先 `python3 .claude/scripts/state_helper.py acquire reconcile-schema confirm`，用**一张**确认卡
（AskUserQuestion）问完，写法照 `.claude/INTERACTION_CONVENTIONS.md`「请专家确认卡类」：

- 每个 question 一题，最多 4 题；同类的项（例如几张表要不要建成对象）已在 `questions` 里合成一题，多选。
- 题目和选项用业务说法：对象、属性用中文名，表和列用对照结果里的 `label`（表注释、列注释）；只有英文列名时，写它
  记的是什么（依据写在 question 的 `basis` 里），不写 id、文件名。推荐项放第一个，标「（推荐）」。

用户答完：把选中项的 `actions` 合起来执行，`bind` 里的一次 `bind --json '[…]'`，`decide` 里的一次
`decide --json '[…]' --by user`（用户定的）；用户在文字框里另有说法的照他说的改。然后 `acquire reconcile-schema reconcile`。

用户之后在普通对话里明确说某个待判断项“不要”“不需要”或给出绑定方向时，也要先把答复写回 `schema_reconcile.py decide` / `bind`，并重跑 `report` 确认状态已更新后，才回复已处理。文字回复本身不会清除待处理提示；无法唯一匹配具体项时先询问，不要自行猜选项。

## Step 4: 收尾

1. 补建的对象（`created`）文档里还有 `{待填写…}` 时，子任务已按资料补过；再看一眼有没有漏的，补齐中文名称、描述、
   属性别名、关系名。
2. 再对照一次（`report`），本轮的数字以这次为准。
3. 提交：

   ```bash
   git add ontology/ reports/schema-reconcile.json reports/schema-reconcile.md
   [ -f reports/schema-decisions.json ] && git add reports/schema-decisions.json
   git commit -m "reconcile: 数据表对照"
   ```

4. `python3 .claude/scripts/state_helper.py release reconcile-schema`，再用两三句话小结：绑定了几项、补建了哪些对象、
   还有几项待判断、缺几项数据。`unmatched` 非空时点名"这些脚本还在用改名前的属性名：{文件名}，改脚本或重新生成脚本时
   一起改"。不列下一步菜单（界面的建议条会给出）。

自主构建时补建的对象由平台标「需复核」（自主构建合入的改动都会标），不另写标记；小结里点名补建了哪些。
