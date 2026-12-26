Extract business objects from available source material. Optional mode/input: $ARGUMENTS

This command is the object-only half of extraction. It reads flowchart summaries, same-name Excel supplements, and/or research reports, writes `ontology/object/*.md`, checks coverage, then commits the object phase.

先阅读并遵循 `.claude/OBJECT_COVERAGE_RECOVERY.md`；需要恢复证据时先走该前置，不被旧资料守卫提前阻断。

## Step 0: 前置检查

遵循 `.claude/STEP0_TEMPLATE.md`，COMMAND_NAME = `extract-object`。简述：

1. `python3 .claude/scripts/state_helper.py begin extract-object source --knowledge objects`（业务知识取 global 与已存在的对象；首次提取时只有 global）
   - `lock` 为 `resume:{phase}` 跳到对应阶段接着做，`restart` 已清理、重新开始；工作过程里说一句业务话（phase 可能是 `source` / `objects`）。
   - 参数为「恢复覆盖」，或 `object_coverage.py status` 的 `next_action` 为 `recover` / `repair_coverage` 时，先执行下面的 **覆盖证据恢复**。资料待验收是恢复的输入状态，不在此处要求重抽对象；仍遵循命令互斥与变更集写入边界。
   - `prereq` 为 `missing:资料分析完成` → 按 `stage` 行区分两种情况：
     - `未开始` → 按 **跳步守卫** 说一句："还没有资料分析报告，也没有流程图，对象提取没有来源。"然后 stop。
     - `资料分析待核验` → 报告已存在但内容未通过验收。按 **跳步守卫** 说一句："资料分析报告还没通过核验，直接提取会把错误字段和 ID 带进对象、规则与追溯。"然后 stop（界面的建议条会给出「核验资料分析报告」）。用户在参数或消息里已经明确要求不管核验直接提取时，`acquire extract-object source` 后照常放行，但在本轮摘要里标注"来源报告未通过内容验收"。
   - 若只有研究报告（已验收）或只有流程图，prereq 会通过；Step 1 会依据实际存在的素材决定提取模式。

进入对象提取阶段时再调用：
```bash
python3 .claude/scripts/state_helper.py acquire extract-object objects
```

命令结束前 `release extract-object`。

### 覆盖证据恢复（新导入及已导入旧项目共用）

完整规则在 `.claude/OBJECT_COVERAGE_RECOVERY.md`，与锁定旧 core 的项目共用。恢复完成或来源仍阻塞时
收尾退出，不继续生成对象；仅普通提取模式下确认存在待处理项时继续 Step 1。

## 业务知识识别（贯穿整个命令）

整个命令期间始终遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md`。
agent prompt 需 transclude 该文件全文。

## Step 1: Load source material

检查两个可能的提取来源：
- `ontology/diagrams-summary/` 下的 `.md` 文件（流程图摘要）→ `SUMMARIES`
- `ontology/excel/` 下与流程图摘要同名的 `.xlsx` 文件（Excel 补充表）→ 后续绑定到对应流程图
- `research/` 下的 `.md` 文件（资料分析报告）→ `REPORTS`

**资料分析报告只有通过内容验收才作为来源。** `REPORTS` 非空时先确认验收状态：

```bash
python3 .claude/scripts/research_checker.py status
```

退出码 0 = 已验收，按下面的模式继续。非 0（待核验或未通过）时，这份报告的计数、ID
与字段还没对过账——有流程图不代表报告可用，阶段前置只看得到"有流程图"：

- `SUMMARIES` 非空 → 置 `REPORTS = empty`，按模式 B 只用流程图继续，并告诉用户：
  "资料分析报告「{报告名}」还没通过内容核验，这次只按流程图提取对象；核验通过后再补充报告里的内容。"
- `SUMMARIES` 为空（报告是唯一来源）→ 用户在参数或消息里已经明确要求不管核验直接提取时，
  保留 `REPORTS` 并在本轮摘要里标注"来源报告未通过内容验收"；否则按 `.claude/STEP0_TEMPLATE.md` 的
  **跳步守卫** 说一句同样的后果，`python3 .claude/scripts/state_helper.py release extract-object` 后 stop（不列选项）。

根据存在情况分四种模式：

**模式 A — 两者都为空：**
Tell user:
"还没有流程图，也没有资料分析报告，对象提取没有来源。"（不列下一步选项，界面的建议条会给出。）
```bash
python3 .claude/scripts/state_helper.py release extract-object
```
然后 stop。

**模式 B — 仅有流程图摘要（`SUMMARIES` 非空，`REPORTS` 空）：**
Set `SUMMARY_PATHS = SUMMARIES`, `REPORT_PATHS = empty`。Proceed to Step 2。

**模式 C — 仅有资料分析报告（`SUMMARIES` 空，`REPORTS` 非空）：**
不问用户（流程图是可选步骤）：set `SUMMARY_PATHS = empty`, `REPORT_PATHS = REPORTS`，工作过程里说一句
"没有流程图，这次按资料分析报告「{报告名}」提取对象。"，进入 Step 2。

**模式 D — 两者都有：**
不问用户，按两者结合：`SUMMARY_PATHS = SUMMARIES`, `REPORT_PATHS = REPORTS`（流程图为主，资料分析报告补充细节）。
用户在 `$ARGUMENTS` 或这条消息里明确说了只用流程图（`REPORT_PATHS = empty`）或只用资料分析报告（`SUMMARY_PATHS = empty`）时照他说的。

## Step 1.5: Bind Excel supplements to selected flowcharts

**业务资料模式的完整对象范围（按资料分析业务项 ID 计，不按本轮文件数计）：**
有已验收报告且无待恢复证据时运行 `python3 .claude/scripts/object_coverage.py sync`。输出 `items` 中的
`pending` 是尚未落到对象的候选，`resolved` 是已对应对象，`excluded` 必须有用户明确范围决定。
退出码 1 表示尚有待处理候选，可以按用户本轮指定的部分继续；退出码 2 先修来源或记录问题。
超过 50 项用 `status --offset 50` 等分页查看；自主构建默认补全部待处理候选，保留已生成对象。
本轮“只提取某个对象”“其他留到下次”不缩小整个项目的候选范围，未做部分继续保留为 pending。
没有报告候选、只按流程图提取时沿用现有覆盖检查；按数据表生成时遵循 Step 1.6，不排除业务候选来伪造完成。
用户只选流程图或明确绕过未验收报告，只改变本轮使用的来源，不代表全局报告候选已验收或对象节点已完成；
摘要要分别说明本轮产物与全局覆盖阻塞，不能通过清空 `REPORTS` 让覆盖检查放行。

仅当 `SUMMARY_PATHS` 非空时执行。Excel 不是独立提取来源，必须按同名规则绑定到流程图摘要：

- `PAIRED_EXCEL_PATHS`: 对每个 `ontology/diagrams-summary/{流程名}.md`，若存在 `ontology/excel/{流程名}.xlsx`，加入列表。
- `ORPHAN_EXCEL_PATHS`: `ontology/excel/*.xlsx` 中 stem 不在 `SUMMARY_PATHS` stem 集合内的文件。
- `MISSING_EXCEL_STEMS`: `SUMMARY_PATHS` 中没有同名 Excel 的流程名。

用脚本把匹配到的 Excel 导出为 Markdown 上下文：

```bash
python3 .claude/scripts/excel_context.py --summary {逐个 SUMMARY_PATHS} --excel-dir ontology/excel
```

Set `EXCEL_CONTEXT` = 脚本 stdout。若 stdout 为空，置为 `（无同名 Excel 补充表）`。

若 `ORPHAN_EXCEL_PATHS` 非空，不问用户：这些没有对应流程图的 Excel 不作为这次提取的来源（避免把其他流程的细节串进来），忽略它们继续 Step 2，小结里说一句「{这些 Excel 的文件名} 没有对应的流程图，这次没有用」。

用户之后在对话里说「校验流程图」「刷新」时：
- **校验流程图**: `python3 .claude/scripts/state_helper.py release extract-object`；read `.claude/commands/ontology-validate-diagrams.md`（图示能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow it；Stop this command。
- **刷新**: `python3 .claude/scripts/state_helper.py release extract-object`；read `.claude/commands/ontology-flowchart.md`（图示能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow refresh branch；Stop this command。

若 `SUMMARY_PATHS` 为空：`PAIRED_EXCEL_PATHS = empty`，`ORPHAN_EXCEL_PATHS = empty`，`EXCEL_CONTEXT = （无流程图摘要，Excel 不参与本次提取）`。

> 传给 agent 时：若 `SUMMARY_PATHS` 为空，在 prompt 中写 `SUMMARY_PATHS: (无，仅基于资料分析报告)`；若 `REPORT_PATHS` 为空，省略该行；若 `PAIRED_EXCEL_PATHS` 为空，写 `PAIRED_EXCEL_PATHS: (无同名 Excel 补充表)`。

## Step 1.6: 资料用途约束（schema / term / 数据表表头）

先看项目的对象来源：`python3 .claude/scripts/schema_reconcile.py mode`，stdout 的 `mode` 记为 `SCHEMA_MODE`（`schema`：一张表一个对象；`free`：对象从业务资料来，没选过对象来源的旧项目也是 `free`）。

**`SCHEMA_MODE = schema`：对象由程序按表生成，不由你提取。** 运行 `python3 .claude/scripts/schema_reconcile.py generate`：

- 退出码 0：stdout 是摘要 JSON。`created` 是这次新生成的对象文件，记为 `GENERATED_FILES`；`skipped` 是已有对象的表；`conflicts`（同名表两边列不同、对象名重名）、`skipped_relations`（多列外键、引用的表不在范围内）写进本轮摘要的注意事项；`no_primary_key` 里的对象要在真实列上标主键。
- 退出码 2 或 3：把 stdout 里的 `message` 原样告诉用户，`release extract-object` 后停下。不要改成自己提取对象。
- 之后只补占位：生成的文档里所有 `{待填写…}`（中文名称、描述、属性别名、对象描述、关系名、布尔取值含义），对象别名可以在表名后追加。**不新增、不删除对象，不删属性行，不改「数据来源」「英文名称」。** 表里没有、要算出来的属性可以加，必须带「派生」标签（`派生：由 [[操作名]] 写入`）。
- 资料里提到、表里没有的对象和属性（覆盖检查的缺口、补占位时看到的）不建对象、不加属性，用 `mention` 记下，进缺数据清单：
  `python3 .claude/scripts/schema_reconcile.py mention --json '[{"kind": "object", "name": "发票", "evidence": "resource/资料.docx#p:3"}, {"kind": "attribute", "object": "订单", "name": "物流单号", "evidence": "…"}]'`
  （`evidence` 写出处；退出码 2 时按 `message` 改正重试）。
- 跳过 Step 2；Step 3 按其中「schema 模式」的写法派子代理。下面几条照样适用于补占位。

**`SCHEMA_MODE = free`：对象从业务资料（流程图摘要、资料分析报告）来，表只当证据。** 能对上业务对象的表，按下面的规则写属性和「数据来源」；对不上任何业务对象的表不建对象。

读取 `resource/materials.json`（不存在则跳过本步）：

- 存在 `purpose=schema` 的表格时，这些表是表名、列名的**事实来源**：
  - 属性英文名称必须逐列取自真实表头，不得虚构、改名或合并列；
  - 类型与主键候选只能标注为"推断"；样例行只用于类型判断，不得据此编造业务含义或必填性；
  - 空表头、重名列、主键歧义 → 不自行决断：按 `INTERACTION_CONVENTIONS.md`「提问规程」登记（落点 `item`：这张表对应的业务名；类型「含义」），登记通过后先 `acquire extract-object confirm` 再弹卡，回复后切回 `source`。
- 存在 `purpose=term` 的术语表时，对象命名、别名、属性中文名必须与术语表对齐；冲突时以术语表为准并在文档"来源"处标注。
- 需要全文读取的资料（`reading_mode=full`，或没有写 `reading_mode` 的文档类资料，规则见 CLAUDE.md 8.1）在提取前必须已全文读取。
- 运行 `python3 .claude/scripts/table_profile.py --headers`：全部表头写进 `.ontology-state/table-headers.json`，stdout 是摘要 JSON（`status`、`file`、`tables` 表名 → 列数、`missing_text`）。表头不在对话里转述：要看时读这个文件，派子代理时只传路径。`tables` 非空时 `TABLE_HEADERS_FILE` 记为 `file`，否则记为 `（无）`。命令退出码为 2 且提示「Sheet 范围需要在资料区重新确认」时停止提取，请用户在资料页确认该表格的 Sheet 范围，不要退回遍历全部 Sheet；范围外的 Sheet 只作参考资料，不能当物理表或字段来源。
  `TABLE_HEADERS_FILE` 非空时，文件里的表头是表名与列名的**唯一依据**：对象「# 数据来源」取其中的 Sheet 名，对不上任何 Sheet 的对象填「无」；从库里读取的属性英文名称逐字取自该 Sheet 的表头；数据字典类文档、资料分析报告里的字段名与之冲突时以表头为准，冲突清单写进返回摘要的注意事项。提取后的规则检查会按对象逐列对账：声明的表不存在、一列都对不上、或属性别名里才是真实列名，均判为错误并阻止提交（发布时同样会被阻断）。
  `missing_text` 非空（`status` 为 `text_missing`）：这些资料已经标为数据 Schema，只是还没有文本版（转换中、暂不支持或转换失败），按未读处理——不读原件、不再请用户标 Schema，在本轮摘要里点名"「{文件名}」还没有文本版，这次没有用它的表头，转好后重新提取对象可补上"。其余表照常用；一张表都读不到时，对象「# 数据来源」段留空（不填「无」，转好后发布能按列名自动匹配）。
  只有 `status` 为 `no_schema`（项目里没有 schema 表格资料）时，才看 `resource/` 下有没有像数据库表的表格资料（首行是英文列名）：有的话按 CLAUDE.md 8.1 请用户在资料页把它的用途改为「数据 Schema」，改好后重跑上面的命令；用户确认没有数据表时，所有对象的「# 数据来源」填「无」，不得臆造表名；规则检查会对声明了表名的对象给出警告。
- `TABLE_HEADERS_FILE` 非空时再运行 `python3 .claude/scripts/table_profile.py --profile`，stdout 记为 `TABLE_PROFILE`（每列取值形态的计数与推断类型，不含单元格原值，每表最多读 2000 行）。`omitted_tables` 非空时用 `--profile --tables {这些表名}` 分批补读，合并后再传给 agent。`TABLE_HEADERS_FILE` 为 `（无）` 时 `TABLE_PROFILE` 也记为 `（无）`。它是属性「类型」的取值证据：类型与取值矛盾、数值列无依据地写成字符串，提取后的规则检查会报「类型冲突」「类型待确认」。

## Step 2: Determine object mode

`SCHEMA_MODE = schema` 时跳过本步：`generate` 只给还没有对象的表生成，已有对象不动。

List `ontology/object/*.md`.

If object files already exist and MODE is not pre-set，不问用户：默认 **增量**（只补充缺失对象，不覆盖已有对象）；
`$ARGUMENTS` 或用户这次的消息里明确说了「重做」「重新提取」「清空重来」时才 **重做**。

- **增量**: set `MODE = incremental`; collect `EXISTING_FILES` from current `ontology/object/*.md` stems.
- **重做**: clear `ontology/object/*.md`; set `MODE = full`.

If object files do not exist, set `MODE = full`.

When called from another command with `MODE = incremental` pre-set, collect `EXISTING_FILES` from current `ontology/object/*.md`.

## Step 3: Execute object extraction

```bash
python3 .claude/scripts/state_helper.py acquire extract-object objects
```

Tell user: "**对象提取**\n正在从{source_label}中识别和提取业务对象..."

> `{source_label}` 取值：`SUMMARY_PATHS` 非空且 `PAIRED_EXCEL_PATHS` 非空且 `REPORT_PATHS` 非空 → "流程图、Excel 补充表和资料分析报告"；`SUMMARY_PATHS` 非空且 `PAIRED_EXCEL_PATHS` 非空 → "流程图和 Excel 补充表"；`SUMMARY_PATHS` 非空且 `REPORT_PATHS` 非空 → "流程图和资料分析报告"；仅 `SUMMARY_PATHS` → "流程图摘要"；仅 `REPORT_PATHS` → "资料分析报告"。

**schema 模式**：`GENERATED_FILES` 为空时不派子代理，跳到下面的覆盖检查。否则照下面派子代理，prompt 里带 `GENERATED_FILES`；子代理只补这些文件里的占位。

Read `.claude/agents/extract-objects-agent.md`. Dispatch it as a subagent with:

```
{开场输出的 `knowledge` 不为「无」时：原样粘贴在此处，紧跟一行分隔符 ---}

SUMMARY_PATHS: {逗号分隔的摘要文件路径}
PAIRED_EXCEL_PATHS: {逗号分隔的同名 Excel 路径；无则写 (无同名 Excel 补充表)}
EXCEL_CONTEXT:
{EXCEL_CONTEXT}
TABLE_HEADERS_FILE: {TABLE_HEADERS_FILE}
TABLE_PROFILE:
{TABLE_PROFILE}

REPORT_PATHS: {资料分析报告路径，无则省略此行}
OBJECTS_DIR: ontology/object/
TEMPLATES_DIR: .claude/templates/
SCHEMA_MODE: {SCHEMA_MODE}
{如 SCHEMA_MODE=schema: GENERATED_FILES: {逗号分隔的 GENERATED_FILES}}
{如 MODE=incremental: EXISTING_FILES: {逗号分隔的现有文件名}}

请按照你的指令完整提取所有业务对象，写入对应目录。

---

请阅读并遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md` 的「业务知识识别守则」。
```

Wait for completion. Display summary to user.

**Coverage check:**
Tell user: "正在检查对象覆盖度..."

Dispatch `coverage-check-agent` with:
```
{开场输出的 `knowledge` 不为「无」时：原样粘贴在此处，紧跟一行分隔符 ---}

SOURCE_PATHS: {SUMMARY_PATHS、PAIRED_EXCEL_PATHS 与 REPORT_PATHS 的并集，逗号分隔；至少有一个}
EXCEL_CONTEXT:
{EXCEL_CONTEXT}

OBJECTS_DIR: ontology/object/
CHECK_TYPE: object
```

覆盖结果不整张展示，也不问怎么补：缺的对象全部补充（只补一轮），小结里点名补了哪些；补不了的写原因。缺的对象是不是该建要业务判断时（资料只提了一句、像是别的业务的），按 `INTERACTION_CONVENTIONS.md`「提问规程」登记（落点 `item`，类型「范围」）。
schema 模式不补建对象：缺口是资料里提到、表里没有的东西，按 Step 1.6 用 `mention` 记下，不问用户。

**BFO 参考提醒（可选）**〔自主构建跳过〕：按 `.claude/reference/BFO_MODELING_GUIDE.md` §10 评估是否触发：
- 用 §10.2 的对象关键词列表对本批次对象文件名做子串匹配，得到 `matched_keywords`（去重，最多取 5 个）。
- 命中 → 按 §10.3「带匹配项的形式」输出提示；本次执行只触发一次。
- 未命中 → 不输出。

收尾前确认提取和覆盖检查子任务均已实际结束；中断、仍在运行或返回不完整时不得宣布完成。
运行 `python3 .claude/scripts/verify_artifacts.py objects --files {本轮应生成的文件路径，逐项加引号}`，
清单取本轮提取计划和已有覆盖结果，不仅罗列当前已落盘文件；缺失不算通过。仅退出码 0 可提交；
1 为确定性错误，2 为产物缺失、执行失败或文件变化。此步骤不调用模型、不替代原覆盖检查，提交复用同修订回执。
指向还没提取的操作、规则的 `[[链接]]`（派生标记、关联）只报警告，保留原样，不要改成纯文本——提取操作后自然对上。

**提交前验收（四项分开核对，不合并成一个「完成度」）：**
运行 `python3 .claude/scripts/field_semantics.py types --files {本轮对象文件路径，逐项加引号}`
（退出码 0 无冲突；1 有冲突或非法类型；2 无法核验），按下表核对。整张表不展示给用户：小结里只列最多 5 项需要用户看的，每项写明理由（如「门店编号按文本保留：有前导零」）。

| 验收项 | 依据 | 展示内容 |
| --- | --- | --- |
| 对象覆盖 | coverage-check-agent 的结果 | 只按对象名称比对来源，列出缺失对象；不代表字段或类型正确 |
| 字段覆盖 | types 输出的 `field_coverage` | 各表已映射列数 / 总列数与未映射列、没有对应列的属性、未绑定数据表的对象 |
| 类型验收 | types 输出的 `status`、`counts`、`items` | `passed` 通过；`pending` 待确认（列出待确认与标识混合字段）；`failed` 不通过（列出冲突与非法类型字段的声明类型、数据推断、依据）；`unverified` 未验证（列出未验证字段及原因）；`unverifiable` 无法核验（写明 reason） |
| 导入验证 | types 输出的 `import_validation` | 本命令不执行导入，显示「未执行」 |

- 没有执行的检查不得在小结里写成通过。types 退出码 2（登记的数据表缺失、无法解析或缺解析依赖）时，类型验收显示「无法核验：{reason}」，不得写成通过或省略。
- 整列为空、只有表头、未绑定数据表的字段是「未验证」，既不是「通过」，也不能据此定为字符串。
- 类型验收 `failed` 时不提交：按下方候选修订流程修正后重新核验。`pending` 逐个落实，不留给用户事后看：数据或资料能定的，自己定——要改类型的走下方候选修订流程，保留的在属性规则写明 `文本保留：原因`、`混合标识：归一化规则` 或布尔取值含义（写了这些，校验不再报「类型待确认」）；数据和资料都定不了的（如同一列既有编号又有名称、看不出该按哪种用），按 `INTERACTION_CONVENTIONS.md`「提问规程」登记（落点是这个属性，类型「含义」），用户回答后照答案写属性规则，再运行 `blueprint.py applied`。不得自行补零、去零、改大小写。
- `unverifiable` 且带 `missing_text` 时，类型验收显示「无法核验：{reason}」，同 Step 1.6 点名这些还没有文本版的资料，不请用户标 Schema。
- `items` 只列前 80 条；`omitted` 非零时注明「另有 N 条未列出」。

验收通过（`verify_artifacts.py` 退出码 0，类型验收不是 `failed`）就直接提交，陪伴建模和自主构建一样，不请用户回复「确认」：每轮结束自动存成版本，用户要改直接说，要撤回在界面上撤回这一轮。

**修改已生成或已确认的对象文档（候选修订，不直接覆盖）：**
用户要求修改时，不直接编辑 `ontology/object/` 下的文件：
1. `python3 .claude/scripts/candidate_revision.py start --plan {要改的文档路径，逐项加引号} --note "{修正说明}"`，只修改输出里的 `candidate` 路径（新文档在该路径新建）。
2. `python3 .claude/scripts/candidate_revision.py diff`，把每个文件的增删行数与关键改动展示给用户。
3. `python3 .claude/scripts/candidate_revision.py check`：在临时副本里叠加候选跑整计划规则检查。退出码 0 通过；1 候选引入新错误（展示 `new_errors`，继续改候选后重新 check）或确认版本已被改动（`stale`，reject 后重新 start）；2 无法核验（展示 reason，不得接受）。
4. 用户已经在确认卡里选了修订方向、或在对话里说清了要怎么改时，check 通过就直接 `python3 .claude/scripts/candidate_revision.py accept` 写回，正文说明改了哪些（不再问「是否接受这份候选修订」；每轮结束自动存成版本，用户可以撤回这一轮）。只有用户说要先看差异再定时，问之前 `acquire extract-object confirm`，回复后切回 `objects`，同意后 accept；不同意时 `python3 .claude/scripts/candidate_revision.py reject --reason "{原因}"`，工作区文件不动。校验后候选又改过、确认版本被改动或资料与数据表有变化时 accept 会拒绝，按提示重新 check。
5. accept 后重新运行上面的 `verify_artifacts.py` 与 `field_semantics.py types`，不复用旧回执与旧结论。
6. 存量对象里的 `字符串`、`数字` 类型不自动改写；要改时同样走本流程（按第 4 条）。

**无改动收尾：** 对照本轮实际来源确认对象覆盖、完成上述核验与类型检查后，如果本轮不需要新增或修改对象，仍要在 `objects` 阶段、释放锁之前执行一次 `python3 .claude/scripts/verify_artifacts.py objects`（不带 `--files` 或 `--status`）。上轮的结论、已有对象或只读回执不能代替这一步；该命令通过后不生成空提交，直接释放锁并总结本轮结果。未完成覆盖检查、没有可用来源或核验未通过时，不得用这一步确认完成。不要推断界面已切换到哪个建议，界面由平台根据回执更新。

**覆盖记录收尾（业务资料候选模式）：** 对本轮对象核验通过后再次运行 `object_coverage.py sync`。
候选与对象同名且唯一时自动对应；异名或多个候选合并到已有对象时运行
`python3 .claude/scripts/object_coverage.py resolve --item ITEM-01 --objects ontology/object/合成对象.md`，逐项关联实际路径。
不允许靠删候选或把延期写成“无须处理”来消除待办。明确永久排除时，按提问规程登记 `category=范围`、
`target.kind=item`、`target.name=候选名称`，永久排除选项固定为「不纳入本项目」（与「留待后续」区分）；只有用户选中该选项后，
才可运行 `object_coverage.py exclude --item ITEM-01 --decision q1 --reason "用户明确不纳入范围"`。
程序会校验决定及其版本，自动代答和自由文本不能直接充当排除凭证。
记录 `.onto/object-coverage.json` 与对象一并保存；退出码 1 可保存本轮已验证成果，但小结必须说明仍有待处理对象，
不能把本轮结束说成整个对象提取完成。无对象改动但覆盖记录新增或改变时也需提交记录。

**有改动时提交：** `python3 .claude/scripts/state_helper.py acquire extract-object objects`，then

Determine TOPIC from flowchart summary filenames or research report filenames（取不到时用「对象」，不问用户）.

`SCHEMA_MODE = schema` 时先 `python3 .claude/scripts/schema_reconcile.py report`（写对照结果，记下的缺数据从这里进清单），
提交时把 `reports/schema-reconcile.json`、`reports/schema-reconcile.md`、`reports/schema-decisions.json`（有才加）一起加上。

```bash
git add ontology/object/
# 业务资料候选模式下生成了覆盖记录时，一并 git add .onto/object-coverage.json
git commit -m "extract: {TOPIC} objects"
```

先 `python3 .claude/scripts/state_helper.py release extract-object`，再用两三句话小结：提取了多少对象、补了哪些、登记了几个问题等用户回答，加上最多 5 项需要用户看的（写明理由）；不列下一步菜单（界面的建议条会给出），也不请用户回复「确认」。
用户之后在对话里说「检验对象」「提取逻辑」，按下面的分支做。

内部执行时，`{OBJECT_STEMS}` 为当前 `ontology/object/*.md` 的文件名 stem，空格分隔。不要在用户可见提示中展开这些对象名称。

If user replies **检验对象**: `python3 .claude/scripts/state_helper.py release extract-object`，read `.claude/commands/ontology-validate.md` and follow it with `$ARGUMENTS = OBJECT_STEMS`。Stop this command.
If user replies **提取逻辑**: `python3 .claude/scripts/state_helper.py release extract-object`，read `.claude/commands/ontology-extract-operation.md` and follow it. Stop this command.
If user replies **完成**: `python3 .claude/scripts/state_helper.py release extract-object`，Stop.

## Note on mid-process edits

If the user asks to modify a document at any point before committing, use the candidate revision flow above (start → 改候选 → diff → check → accept / reject) instead of editing the file in place. Accepted changes are included in the final phase-end commit; the base version of each revision stays under `.ontology-state/revisions/`.
