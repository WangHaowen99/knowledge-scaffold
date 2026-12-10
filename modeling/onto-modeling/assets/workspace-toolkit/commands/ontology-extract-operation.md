Extract business operation from available source material and confirmed object documents. Optional mode/input: $ARGUMENTS

This command is the non-object half of extraction. It requires existing `ontology/object/*.md`, reads flowchart summaries, same-name Excel supplements, and/or research reports, and writes each candidate to the directory its 分类 declares: `操作` → `ontology/operation/*.md`, `规则` → `ontology/rule/*.md`, `指标` → `ontology/metric/*.md`. It then checks coverage and commits the phase.

## Step 0: 前置检查

遵循 `.claude/STEP0_TEMPLATE.md`，COMMAND_NAME = `extract-operation`。简述：

```bash
python3 .claude/scripts/state_helper.py begin extract-operation source --knowledge all
```

- `lock: resume:{phase}` → 跳到对应阶段接着做（phase 可能是 `source` / `operation`）；`restart` 从头做；工作过程里说一句业务话。
- `prereq: missing:对象已提取` → 按 **跳步守卫** 说一句："还没有对象，操作里引用的对象无从对齐。"然后 stop。
- 输出的 `knowledge` 记为 `KNOWLEDGE_BLOCK`（为「无」时置空，跳过注入）。

进入逻辑提取阶段时再调用：
```bash
python3 .claude/scripts/state_helper.py acquire extract-operation operation
```

命令结束前 `release extract-operation`。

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

退出码 0 = 已验收，按下面的模式继续。非 0（待核验或未通过）时，这份报告的计数、ID、
字段与分类还没对过账——Step 1.6 的分流正是按它的分类列做的：

- `SUMMARIES` 非空 → 置 `REPORTS = empty`，按模式 B 只用流程图继续，并告诉用户：
  "资料分析报告「{报告名}」还没通过内容核验，这次只按流程图提取逻辑；核验通过后再补充报告里的内容。"
- `SUMMARIES` 为空（报告是唯一来源）→ 用户在参数或消息里已经明确要求不管核验直接提取时，保留 `REPORTS`，
  并在本轮摘要里标注"来源报告未通过内容验收"；否则按 `.claude/STEP0_TEMPLATE.md` 的 **跳步守卫** 说一句：
  "资料分析报告还没通过核验，直接提取会把错误内容带进逻辑、规则与指标，并可能分到错误的类别。"
  `python3 .claude/scripts/state_helper.py release extract-operation` 后 stop（不列选项）。

根据存在情况分四种模式：

**模式 A — 两者都为空：**
Tell user:
"还没有流程图，也没有资料分析报告，逻辑提取没有来源。"（不列下一步选项，界面的建议条会给出。）
```bash
python3 .claude/scripts/state_helper.py release extract-operation
```
然后 stop。

**模式 B — 仅有流程图摘要（`SUMMARIES` 非空，`REPORTS` 空）：**
Set `SUMMARY_PATHS = SUMMARIES`, `REPORT_PATHS = empty`。Proceed to Step 2。

**模式 C — 仅有资料分析报告（`SUMMARIES` 空，`REPORTS` 非空）：**
不问用户（流程图是可选步骤）：set `SUMMARY_PATHS = empty`, `REPORT_PATHS = REPORTS`，工作过程里说一句
"没有流程图，这次按资料分析报告「{报告名}」提取逻辑。"，进入 Step 2。

**模式 D — 两者都有：**
不问用户，按两者结合：`SUMMARY_PATHS = SUMMARIES`, `REPORT_PATHS = REPORTS`（报告里的操作、规则、指标全部生成，流程图提供步骤与数据流；
报告没收录的流程图作为补充单独成文，提取后对账标明来源）。
用户在 `$ARGUMENTS` 或这条消息里明确说了只用流程图（`REPORT_PATHS = empty`）或只用资料分析报告（`SUMMARY_PATHS = empty`）时照他说的。

## Step 1.5: Bind Excel supplements to selected flowcharts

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
- **校验流程图**: `python3 .claude/scripts/state_helper.py release extract-operation`；read `.claude/commands/ontology-validate-diagrams.md`（图示能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow it；Stop this command。
- **刷新**: `python3 .claude/scripts/state_helper.py release extract-operation`；read `.claude/commands/ontology-flowchart.md`（图示能力；文件不在说明本项目没启用，告诉用户去项目设置启用） and follow refresh branch；Stop this command。

若 `SUMMARY_PATHS` 为空：`PAIRED_EXCEL_PATHS = empty`，`ORPHAN_EXCEL_PATHS = empty`，`EXCEL_CONTEXT = （无流程图摘要，Excel 不参与本次提取）`。

> 传给 agent 时：若 `SUMMARY_PATHS` 为空，在 prompt 中写 `SUMMARY_PATHS: (无，仅基于资料分析报告)`；若 `REPORT_PATHS` 为空，省略该行；若 `PAIRED_EXCEL_PATHS` 为空，写 `PAIRED_EXCEL_PATHS: (无同名 Excel 补充表)`。

## Step 1.6: 按分类拆分候选，比对流程图

实体类型由所在目录决定：规则留在 `ontology/operation/` 会被发布包当成 operations
打包、studio 图谱也按操作建节点，知识包五元组整条链路跟着错。所以分流只认报告里的
确定性分类，不按名字猜。

仅当 `REPORT_PATHS` 非空时执行。拆分与比对交给脚本，不要自己读表：

```bash
python3 .claude/scripts/report_reconcile.py plan --json --reports {REPORT_PATHS，空格分隔} --summaries {SUMMARY_PATHS，空格分隔；为空时只写 --summaries}
```

- 退出码 2：报告清单没有「分类」列或分类取值非法，说明报告还是旧契约或没过验收。用业务话把
  原因告诉用户，提示先核验资料分析报告、补齐分类后再回到本命令，**不要自行推断分类**；先 `python3 .claude/scripts/state_helper.py release extract-operation`
  再 stop。
- 其余情况按 JSON 取值：
  - `OPERATION_CANDIDATES` = `candidates.operation`；`RULE_CANDIDATES` = `candidates.rule`；
    `METRIC_CANDIDATES` = `candidates.metric`（`candidates.object` 归对象提取，本命令不处理）
  - `DOCUMENT_NAMES` = `document_names`：每项提供原名 `name`、实际路径 `path`、`exists` 和需要写入的 `frontmatter`；`operation` 同时包含流程图补充项（`source=flowchart`），统一检查跨目录实体文件名冲突。原名与路径分开传递，禁止自行替换标点或解码路径。
  - `flowchart_matches`：与报告里的操作同名的流程图，两边合成一份文档
  - `FLOWCHART_SUPPLEMENTS` = `flowchart_supplements`：报告没收录的流程图，允许作为流程图补充
    生成操作，提取后在对账里标明来源
  - `FLOWCHART_SKIPPED` 初始为空，`ALIASES` 初始为空

- 退出码 1：有需要用户决定的冲突，提取前逐条处理：
  - `naming_conflicts`：安全文件名被其他名称占用、原名映射无效或重复。展示冲突，先 release 再 stop；禁止覆盖文件或凭标点相似度猜测归属。
  - `category_conflicts`：多份报告给同一名称不同的分类。告诉用户统一报告里的分类并重新核验后
    再提取；先 release 再 stop。
  - `flowchart_conflicts`：流程图名称在报告里是规则、指标或对象，流程图把它当操作、报告不是。
    资料分析和流程图说法冲突，按 `INTERACTION_CONVENTIONS.md`「提问规程」逐条登记（落点 `item`：`{name}`；
    类型「冲突」，`sources` 写报告和流程图摘要两处），登记通过后先 `acquire extract-operation confirm` 再弹卡，问完切回 `source`。
    问题写成："流程图里把「{name}」当作一个操作，资料分析里它是{对应类型}。要按流程图另建一个操作吗？"
    选项：「另建一个操作」（effect：按流程图生成操作，名为「{name}流程」）/「不单独建」（effect：这份流程图不生成操作文档）；
    资料里没有更多依据时推荐「不单独建」。

    - **另建一个操作**：在 `FLOWCHART_SUPPLEMENTS` 里加 `{新名字}={name}`，在 `ALIASES` 里记一条 `{新名字}={name}`（用户写了名字就用用户的）。
    - **不单独建**：把 `{name}` 加进 `FLOWCHART_SKIPPED`。
    - 用户说要改资料分析报告里的分类：release 后 stop。

`REPORT_PATHS` 为空（纯流程图来源）时不跑脚本、三组候选均为空：本命令只做操作提取，行为与
之前一致；规则与指标仍可事后用 `/ontology-extract-rule-metric` 从已落盘文档补抽。

## Step 2: Determine operation mode

List `ontology/operation/*.md`、`ontology/rule/*.md` 与 `ontology/metric/*.md`（目录索引 `index.md` 不算文档）。
本命令同时产出这三类文档。增量对三个目录一视同仁，已存在的一律不重新生成——否则会把
校验阶段修过的规则再生成一遍。重做只清空本轮生成得回来的目录：`ontology/operation/` 总是
清空；`ontology/rule/` 与 `ontology/metric/` 只在本轮用了资料分析报告（`REPORT_PATHS` 非空，
Step 1.6 已按分类拆出候选）时才清空，这时规则与指标以报告为准，清掉才不会留下报告里已经
没有的旧规则。本轮没用报告时，这两个目录里的文档本轮生成不回来（可能是从知识包导入的，
也可能是 /ontology-extract-rule-metric 补抽的），一律保留。

If any of the three directories already has documents and MODE is not pre-set，不问用户：默认 **增量**（只补充缺失的逻辑、规则与指标，不覆盖已有文档）；
`$ARGUMENTS` 或用户这次的消息里明确说了「重做」「重新提取」「清空重来」时才 **重做**。本轮没有使用资料分析报告时，重做只清空逻辑，
现有的规则与指标保留不动，小结里说一句。

- **增量**: set `MODE = incremental`。报告模式使用目录处理后重新生成的 `DOCUMENT_NAMES` 判断已有项；仅无报告模式收集 `EXISTING_FILES`（当前 `ontology/operation/*.md` stems）。
- **重做**: clear `ontology/operation/*.md`；`REPORT_PATHS` 非空时同时清空 `ontology/rule/*.md` 与 `ontology/metric/*.md`，为空时这两个目录不动; set `MODE = full`.

If none of the three directories has documents, set `MODE = full`.

When called from another command with `MODE = incremental` pre-set：报告模式仍须重新生成 `DOCUMENT_NAMES`，仅无报告模式收集 `EXISTING_FILES`（当前 `ontology/operation/*.md` stems）。

选择增量或重做、完成目录处理后，报告模式必须重跑 plan，刷新 `DOCUMENT_NAMES`（尤其是重做删除文件后的 `exists` 和历史路径）：沿用 Step 1.6 的报告参数，`--summaries` 排除 `FLOWCHART_SKIPPED`，并为 `ALIASES` 每项传入 `--alias 文档名=流程图名`。
流程图补充项的原名、用户指定的新名与报告候选共同参与路径规划和跨目录 stem 检查。用户修改补充项名称后也要重新规划，存在 `naming_conflicts` 时不得派发或覆盖文件。
报告模式中，是否已存在仅以最新 `DOCUMENT_NAMES` 内对应分类、业务原名 `name` 的 `exists` 为准；不得用 `EXISTING_FILES` 或其他文件 stem 列表匹配业务原名。每次重做、补提或修改文件后重新规划，丢弃旧计划。
既有文件被人工改名但没有原名记录时，不自动合并：核实报告来源后可在该文档头部补充
`report_name: "原始业务名称"`（JSON 字符串，放在文件开头的一对 `---` 内；已有文档头时合并字段），再重跑 plan/check，不批量重命名。

## Step 3: Execute operation extraction

**先生成，再按回执校验：** 候选分类、来源、对象字段与模板已齐备时，立即按下面的派遣流程生成产物。
模板和本命令是格式契约，不以阅读 `ontology_checker.py`、`onto_metamodel.py`、`field_semantics.py`
等校验器实现作为生成前置条件。`field_semantics.py joins` 等已列明的只读命令照常运行；不要将
“运行校验命令”替换成搜索其函数、正则或实现。初稿生成后运行本命令规定的核验和对账，按返回的
具体文件、类别与消息修正本批产物。没有生成产物前不得连续开展校验器源码探索；遇到工具拒绝
不得改写同类命令绕过保护，记录阻塞并说明未完成项。此约束不跳过任何核验、覆盖或人工确认步骤。

```bash
python3 .claude/scripts/state_helper.py acquire extract-operation operation
```

Tell user: "**逻辑提取**\n正在从{source_label}中识别和提取业务逻辑{有规则或指标候选时追加：，同时按报告分类生成规则 {R} 条、指标 {M} 个}..."

> `{source_label}` 取值：`SUMMARY_PATHS` 非空且 `PAIRED_EXCEL_PATHS` 非空且 `REPORT_PATHS` 非空 → "流程图、Excel 补充表和资料分析报告"；`SUMMARY_PATHS` 非空且 `PAIRED_EXCEL_PATHS` 非空 → "流程图和 Excel 补充表"；`SUMMARY_PATHS` 非空且 `REPORT_PATHS` 非空 → "流程图和资料分析报告"；仅 `SUMMARY_PATHS` → "流程图摘要"；仅 `REPORT_PATHS` → "资料分析报告"。

操作与规则指标两个子任务**在同一条消息里一起派出**，不要等第一个回来再派第二个（`RULE_CANDIDATES` 与
`METRIC_CANDIDATES` 都为空时只派第一个）。两个子任务各写各的目录、都用 Step 2 最后那次 plan，互不读对方的产物：
操作子任务只写 `OPERATION_DIR`，规则指标子任务只写 `RULE_DIR` / `METRIC_DIR`、不改操作和对象文档；
操作到规则的链接由操作子任务按 `RULE_NAMES` 在写步骤时加上。

派发前读 `.claude/agents/extract-operation-agent.md` 与 `.claude/agents/rule-metric-extraction-agent.md`，
运行 `python3 .claude/scripts/field_semantics.py joins`，stdout 记为 `JOIN_KEYS`（已声明的关联字段对与各对象的标识字段）；
输出里 `truncated` 为 true 时，改用 `--objects {本轮来源涉及的对象名}` 收窄后重跑。

**操作子任务**的派发提示：

```
{若 KNOWLEDGE_BLOCK 非空：原样粘贴 KNOWLEDGE_BLOCK 在此处，紧跟一行分隔符 ---}

SUMMARY_PATHS: {摘要文件路径}
PAIRED_EXCEL_PATHS: {逗号分隔的同名 Excel 路径；无则写 (无同名 Excel 补充表)}
EXCEL_CONTEXT:
{EXCEL_CONTEXT}
JOIN_KEYS:
{JOIN_KEYS}

REPORT_PATHS: {资料分析报告路径，无则省略}
DOCUMENT_NAMES: {最新 plan 的 document_names.operation，包含报告操作及流程图补充项，保留 JSON 结构；无报告时省略}
OPERATION_CANDIDATES: {Step 1.6 的操作组，逗号分隔；无报告时写 (无报告分类，按来源材料识别)}
FLOWCHART_SUPPLEMENTS: {Step 1.6 的流程图补充，逗号分隔；无则写 无}
FLOWCHART_SKIPPED: {用户决定不单独成文的流程图，逗号分隔；无则写 无}
OBJECTS_DIR: ontology/object/
OPERATION_DIR: ontology/operation/
TEMPLATES_DIR: .claude/templates/
{仅无报告模式且 MODE=incremental: EXISTING_FILES: {现有文件名}}
RULE_NAMES: {最新 plan 的 document_names.rule，保留 JSON 结构；没有规则候选或无报告时写 无}

请按照你的指令完整提取所有业务逻辑，写入 OPERATION_DIR。规则与指标不归你处理。

---

请阅读并遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md` 的「业务知识识别守则」。
```

**规则指标子任务**的派发提示（仅当 `RULE_CANDIDATES` 或 `METRIC_CANDIDATES` 非空时派）：

```
{若 KNOWLEDGE_BLOCK 非空：原样粘贴 KNOWLEDGE_BLOCK 在此处，紧跟一行分隔符 ---}

SOURCE_MODE=report
REPORT_PATHS={资料分析报告路径}
DOCUMENT_NAMES={最新 plan 的 document_names.rule 与 document_names.metric，保留分类与 JSON 结构}
RULE_CANDIDATES={Step 1.6 的规则组，逗号分隔；无则写 无}
METRIC_CANDIDATES={Step 1.6 的指标组，逗号分隔；无则写 无}
OBJECT_DIR=ontology/object/
OPERATION_DIR=ontology/operation/
RULE_DIR=ontology/rule/
METRIC_DIR=ontology/metric/
RULE_TEMPLATE=.claude/templates/rule-template.md
METRIC_TEMPLATE=.claude/templates/metric-template.md
```

两个都回来后再往下走，并展示操作子任务的摘要。规则指标子任务返回 JSON `{"rules": [...], "metrics": [...], "backlinks_added": 0, "skipped": [...]}`：
派发失败或返回项少于候选数时，把缺的名称逐条告诉用户，不要把缺口留在静默里
（因最新 `DOCUMENT_NAMES` 中对应项 `exists=true` 跳过的不算缺口；`exists=false` 的候选不可因原名碰巧等于其他文件 stem 而跳过）。
一个子任务失败只补派失败的那个，不重派已经完成的。

**Coverage check:**
Dispatch `coverage-check-agent` with:
```
{若 KNOWLEDGE_BLOCK 非空：原样粘贴 KNOWLEDGE_BLOCK 在此处，紧跟一行分隔符 ---}

SOURCE_PATHS: {SUMMARY_PATHS、PAIRED_EXCEL_PATHS 与 REPORT_PATHS 的并集，逗号分隔；至少有一个}
EXCEL_CONTEXT:
{EXCEL_CONTEXT}

OPERATION_DIR: ontology/operation/
RULE_DIR: ontology/rule/
METRIC_DIR: ontology/metric/
CHECK_TYPE: {本轮有规则或指标候选时写 operation,rule,metric；否则写 operation}
```

覆盖结果不整张展示，也不问怎么补：缺的全部补充（只补一轮），小结里点名补了哪些；补不了的写原因。

**对账（资料分析报告 ↔ 本轮产物）：** 仅当 `REPORT_PATHS` 非空时执行。覆盖率检查是模型判断，
报告条目有没有落地以这里的确定性对账为准：

```bash
python3 .claude/scripts/report_reconcile.py check --reports {REPORT_PATHS，空格分隔} --summaries {SUMMARY_PATHS，空格分隔；为空时只写 --summaries} {ALIASES 里每一条写一个 --alias 文档名=流程图名}
```

脚本输出不原样展示给用户（里面有文件位置和检查项名称）；小结里用一句业务话写对账结论（报告条目是不是都落地了、补了几条、还剩什么）。退出码 0 = 报告条目都已落在正确目录，
多出来的都有来源（流程图补充，或本轮没动的已有文档）。退出码 1 时逐类处理，处理完重跑本步骤：

- **名称映射冲突**：先修正重复或无效的 `report_name` 记录并重跑；禁止以覆盖文档消除冲突。
- **报告里有、没生成**：默认回到 Step 3 以增量模式补提这些名称（`补充提取目标` = 缺的名称）；
  用户明确说不生成的，逐条记下原因。
- **生成在错误目录**（报告里是规则或指标，却写成了操作）：按报告分类和对应模板重写到
  `ontology/rule/` 或 `ontology/metric/`，删掉 operation 目录里的那份。
- **[需说明] 报告与流程图都没有、本轮新增或改动的文档**：按「提问规程」登记（落点是这份文档对应的操作、规则或指标；类型「范围」），选项「删掉」（推荐，资料里没有依据）/「保留」（effect：保留，并写明来源）；登记通过后先 `acquire extract-operation confirm` 再弹卡，回复后切回 `operation`。
- **没有同名操作文档的流程图**：应能在逻辑提取 agent 返回的「合并」一栏里找到（并进了报告里
  的某个操作），或在 `FLOWCHART_SKIPPED` 里。两处都没有的，补提；补不了又要业务判断的按「提问规程」登记。

每一处差异要么处理掉，要么已经登记成问题；**没处理、也没登记的差异，不进入提交**。
用户给的原因、还在等用户回答的登记号记为 `RECONCILE_NOTES`，提交时写进提交说明。

**BFO 参考提醒（可选）**〔自主构建跳过〕：按 `.claude/reference/BFO_MODELING_GUIDE.md` §10 评估：
- 用 §10.2 的逻辑关键词列表（含"状态机型 / 计划规范"等）对本批次逻辑文件名做子串匹配。
- 命中 → 按 §10.3「带匹配项的形式」输出提示；本次执行只触发一次。
- 未命中 → 不输出。

收尾前确认所有提取及覆盖子任务均已实际结束；中断、仍在运行或返回不完整时不得宣布完成。
运行 `python3 .claude/scripts/verify_artifacts.py operations --files {本轮应生成的文件路径，逐项加引号}`，
清单取提取计划和已有对账/覆盖结果，不仅罗列已落盘文件；退出码 0 才能提交，
1 为确定性错误，2 为产物缺失、执行失败或核验期间文件变化。修改后重验，提交复用同修订回执。
只做本批产物和引用的确定性检查，不重复发起语义 Agent；上方对账/覆盖检查仍保留。
核验结果的 `by_category` 里「字段关联」类分开展示：错误是把不同名、非别名、未声明关联的两个字段当作同一个值
核对或关联（如「无法交叉核对则报资料冲突」），资料没有依据时删掉这句或改为注意事项里的「待确认」，
不得为了通过核验改写对象的关联声明；警告是已标「待确认」的等价关系：资料或数据能定的自己定（改成对象里声明的关联，或删掉这句），定不了的按「提问规程」登记（落点是这条操作，类型「含义」），不逐条列给用户，校验时也就不会再报。
覆盖检查只按名称比对来源，不代表逻辑条件与字段关联正确；没有运行的检查不得在小结里写成通过，
脚本退出码 2 时写「无法核验：{原因}」。

验收通过（`verify_artifacts.py` 退出码 0，对账差异都已处理或登记）就直接提交，陪伴建模和自主构建一样，不请用户回复「确认」：每轮结束自动存成版本，用户要改直接说，要撤回在界面上撤回这一轮。

**修改已生成或已确认的逻辑文档（候选修订，不直接覆盖）：**
用户要求修改 operation / rule / metric 文档时，不直接编辑 `ontology/` 下的文件：
1. `python3 .claude/scripts/candidate_revision.py start --plan {要改的文档路径，逐项加引号} --note "{修正说明}"`，只修改输出里的 `candidate` 路径。
2. `python3 .claude/scripts/candidate_revision.py diff`，把每个文件的增删行数与关键改动展示给用户。
3. `python3 .claude/scripts/candidate_revision.py check`：叠加候选后跑整计划规则检查（含字段关联）。退出码 0 通过；1 候选引入新错误（展示 `new_errors`，继续改候选后重新 check）或确认版本已被改动（`stale`，reject 后重新 start）；2 无法核验（展示 reason，不得接受）。
4. 用户已经在确认卡里选了修订方向、或在对话里说清了要怎么改时，check 通过就直接 `python3 .claude/scripts/candidate_revision.py accept` 写回，正文说明改了哪些（不再问「是否接受这份候选修订」；每轮结束自动存成版本，用户可以撤回这一轮）。只有用户说要先看差异再定时，问之前 `acquire extract-operation confirm`，回复后切回 `operation`，同意后 accept；不同意时 `python3 .claude/scripts/candidate_revision.py reject --reason "{原因}"`，工作区文件不动。
5. accept 后重新运行上面的 `verify_artifacts.py`，不复用旧回执。

**无改动收尾：** 对照本轮实际来源完成覆盖检查、上述对账与核验后，如果本轮不需要新增或修改条目，仍要在 `operation` 阶段、释放锁之前执行一次 `python3 .claude/scripts/verify_artifacts.py operations`（不带 `--files` 或 `--status`）。上轮的结论、已有操作或只读回执不能代替这一步；该命令通过后不生成空提交，直接释放锁并总结本轮结果。未完成覆盖检查、没有可用来源或核验未通过时，不得用这一步确认完成。不要推断界面已切换到哪个建议，界面由平台根据回执更新。

**有改动时提交：** `python3 .claude/scripts/state_helper.py acquire extract-operation operation`，then

Determine TOPIC from flowchart summary filenames or research report filenames（取不到时用「逻辑」，不问用户）.

```bash
git add ontology/operation/ ontology/rule/ ontology/metric/
git commit -m "extract: {TOPIC} operation{本轮产出规则或指标时追加 /rule/metric}" {REPORT_PATHS 非空时追加 -m "对账：{对账结果的逐类计数，一行}"；有 RECONCILE_NOTES 时再追加 -m "差异说明：{逐条原因}"}
```

收尾时先 `python3 .claude/scripts/state_helper.py release extract-operation`，再写下面的小结；不列下一步菜单（界面的建议条会给出）。用户之后在对话里说「校验」「整体视图」，按下面的分支做。

**Operation 范式参考提醒（可选）**：按 `.claude/reference/OPERATION_PARADIGM_GUIDE.md` §七「逻辑提取完成后」输出提示；若用户本会话已表达"不需要 / 知道了 / 已判别"，本次不再提示。该提醒与 `.claude/reference/ASSERTION_DRIVEN_TESTING_GUIDE.md` §十一的逻辑提取完成后提醒合并输出。

"**提取完成。** 对象：{M} 个，操作：{K} 个，规则：{R} 条，指标：{P} 个。
{若 K 为 0 且 R+P 大于 0，追加一行："本轮没有识别出操作，阶段仍停在「对象已提取」——校验、追踪与代码生成都依赖逻辑文档。"}
{有登记了、还在等用户回答的问题时，追加一行："还有 {Q} 个问题等你回答，在待处理里。"}

💡 可选参考：逻辑提取已完成，进入校验/追踪前可先判别 Operation 范式。
可参阅 `.claude/reference/OPERATION_PARADIGM_GUIDE.md` §三 / §四，判断当前业务更适合 SOP 流程型、断言驱动型或混合型验证策略。若判定为断言驱动型或混合型，再参阅 `.claude/reference/ASSERTION_DRIVEN_TESTING_GUIDE.md` §三补充测试场景。无需中断当前流程。"

If user replies **校验**: `python3 .claude/scripts/state_helper.py release extract-operation`，read `.claude/commands/ontology-validate.md` and follow it. Stop this command.
If user replies **整体视图**: `python3 .claude/scripts/state_helper.py release extract-operation`，read `.claude/commands/ontology-overview.md` and follow it. Stop this command.
If user replies **完成**: `python3 .claude/scripts/state_helper.py release extract-operation`，Stop.

## Note on mid-process edits

If the user asks to modify a document at any point before committing, use the candidate revision flow above (start → 改候选 → diff → check → accept / reject) instead of editing the file in place. Accepted changes are included in the final phase-end commit; the base version of each revision stays under `.ontology-state/revisions/`.
