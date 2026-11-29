# Step 0 — 通用前置检查模板

所有修改 `ontology/` 的命令（research / flowchart / extract / validate / mock / trace / codegen）在进入主流程前必须跑一遍本模板；只读命令（overview / impact / query / version）也跑开场，开场不给它们取锁。

## 约定来源（authoritative）

执行本模板任何一步之前，确认下列约定文件已在 context（CLAUDE.md 已强制要求，但命令体内重复一次以防漏读）：

- `.claude/USER_VOCABULARY.md` — 所有面向用户输出文本统一词汇
- `.claude/INTERACTION_CONVENTIONS.md` — 错误恢复 / 跳步守卫 / 等价词 / 编号列表等交互话术
- `.claude/VALIDATION_BOUNDARIES.md` — 校验归口与「权威严重性矩阵」（validate/rule-check/semantic-check 必读）
- `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md` — 业务知识识别与应用守则

下面所有提示语（错误恢复、跳步守卫等）一律是对 INTERACTION_CONVENTIONS.md 中相应话术段的引用，不是另立标准；如果两边出现冲突，**改 STEP0_TEMPLATE 让它对齐 INTERACTION_CONVENTIONS，不要反过来**。

本模板的步骤、脚本、锁和输出值都不对用户说（不写「执行 Step 0」「锁检查通过」「锁已获取」）；用户只看到需要他回答的提示。

## 输入

- `COMMAND_NAME`：命令短名（如 `extract-object`）
- `PHASE`（可选）：进入主流程时的初始阶段标签，用于写入锁文件，默认 `start`
- `KNOWLEDGE`（可选）：业务知识的加载范围，`global`（只要全局条目）/ `objects`（再加全部对象）/ `all`（再加全部操作）；
  命令要按本轮目标对象再定范围时不传，到时自己跑 `knowledge_helper.py load`

## 执行步骤

### 1) 开场：一条命令做完

查锁、查前置、取锁、取时间、建 `reports/`、加载业务知识都在这一条里，**不要再分开跑**
`check-lock`、`recover`、`check-prereq`、`acquire`、`date`、`mkdir`：

```bash
python3 .claude/scripts/state_helper.py begin {COMMAND_NAME} {PHASE，省略为 start} {有 KNOWLEDGE 时加 --knowledge KNOWLEDGE}
```

输出逐行 `键: 值`，按值处理：

- `lock`
  - `ok` → 正常开始。
  - `own:{phase}` → 这把锁是你自己在这次对话里拿的（比如上下文压缩后记不清了）：正在做这条命令就按 `phase` 接着做；
    是新开始的同名命令就从头做。
  - `resume:{phase}` → 上次的同名命令没做完，平台按锁停的阶段定了接着做（锁已归你）：跳到命令里对应阶段，
    工作过程里说一句业务话，如「上次的对象提取没做完，接着做」。
  - `restart` → 上次的同名命令没做完、看不出做到哪，残留已清理：从头做，工作过程里说一句「上次的对象提取没做完，已清理，重新开始」。
  - `conflict:{ts}:{phase}` → 另一个会话正在跑这条命令（这时没取到锁，退出码 2）：用业务话告诉用户，停下。
  - `none` → 只读命令（流程里没声明等回复的阶段），不取锁。
- `prereq`
  - `ok` → 继续。
  - `missing:{阶段1,阶段2,…}` → 这时开场没有取锁。按 `.claude/INTERACTION_CONVENTIONS.md` 的 **跳步守卫类** 话术说一句缺了什么、会怎样，
    不列「继续 / 先做」选项（下一步由界面的建议条给出），然后 stop：

    ```
    ⚠️ 还缺{阶段列表}：{后果描述}。
    ```

    后果描述参照：
    - 缺少 `资料分析完成`（且也无流程图）→ 对象提取无源，结果可能凭空编造
    - 缺少 `对象已提取` → 引用对象名无从对齐
    - 缺少 `逻辑已提取` → 无法进行逻辑校验、追踪或代码生成

    > 注：流程图阶段是可选的。`extract-object` 的前置只要求有研究报告或流程图其一；`extract-operation` 的前置要求对象已提取。

    缺少 `资料分析完成` 时看同一输出里的 `stage` 行区分两种情况，话术不同：

    - `未开始` → 确实没有任何来源，说「还没有资料分析报告，也没有流程图」。
    - `资料分析待核验` → **报告已经有了，只是内容没过验收**。不要让用户重新做资料分析；
      后果描述改为："报告的计数、ID 或引用字段尚未对账，直接提取会把错误字段和
      ID 带进对象、规则与追溯。"界面的建议条会给出「核验资料分析报告」。

    用户在参数或消息里已经明确要求跳过（如「不管核验，直接提取」）时不停下：`acquire {COMMAND_NAME} {PHASE 或 start}` 取锁后接着做，
    并在本轮摘要里写明缺了什么。
- `phase`：锁现在的阶段（只读命令、缺前置、冲突时为 `none`）。
- `time`、`ts`：现在的北京时间与报告文件名用的 `YYYYMMDD-HHMMSS`。本命令里所有报告文件名、报告正文里的生成时间都用这两个值，
  **不要再跑 `date`**；同一条命令写多份报告时共用同一个 `ts`，靠文件名后缀区分。
- `knowledge`（传了 `--knowledge` 才有）：已沉淀业务知识的正文，记为 `KNOWLEDGE_BLOCK`，派发子任务时原样贴在提示顶部
  （标题 `# 已沉淀业务知识（自动加载）`，紧跟一行分隔符 `---`）；值为 `无` 时 `KNOWLEDGE_BLOCK` 为空，跳过注入。

`reports/` 已由开场建好，写报告前**不要再 `mkdir`**；写其他新目录里的文件时，写文件工具会自己建上级目录。

### 2) 在阶段切换处更新锁

每当命令进入下一阶段（如 extract 从 OBJECTS 进入 OPERATION），再调用一次：

```bash
python3 .claude/scripts/state_helper.py acquire {COMMAND_NAME} {新阶段标签}
```

即 `acquire` 幂等——重复调用直接覆盖 phase 字段，不需要先 force-release。

**停下来等用户回复时切到 `confirm`**：需要用户确认或选择（展示清单等确认、在几个做法里选、等他补充信息）时，先

```bash
python3 .claude/scripts/state_helper.py acquire {COMMAND_NAME} confirm
```

再提问；用户回复后切回接下来的阶段。平台据此区分「命令在等你回复」和「做完了忘了释放锁」：一轮结束时锁不在 `confirm`、这次又保存过内容，平台会代为释放，记为做完。

### 3) 命令结束前释放锁（任何形式的结束都要 release）

**先 release，再写给用户的收尾小结。** 小结两三句：做了什么、还有什么要用户定。不列「下一步建议」等用户回复关键词——下一步由界面的建议条给出；这一轮的修改结束时自动存成版本，撤回在界面上的卡片里。

```bash
python3 .claude/scripts/state_helper.py release {COMMAND_NAME}
```

**强制规则**：本命令任何路径上的结束都必须先 release，包括但不限于：
- 主流程正常跑完
- 用户表达取消、完成、暂停或类似停止意图
- 前置检查失败导致 early-stop（如目录为空、文档缺失）
- 跳转到其他命令（如 extract 完成后 read `.claude/commands/ontology-validate.md`），在 read 之前必须 release 本命令；下一个命令会在它自己的开场重新取锁
- 任何写入文档前抛错或被用户中断的场景

> 工程提示：把每个 `Stop` 写法视为隐含的 `release {COMMAND_NAME}; Stop`。如果新增 Stop 路径，务必在 Stop 之前显式调用 `release`。

`release` 会自动在 `progress.json` 中记录 `last_command={COMMAND_NAME}` 与当前 `stage`。要顺带记下某个进度项的时间
（例如 validate 的 `validate_last_run`），加在同一条里，不要另跑 `update-progress`：

```bash
python3 .claude/scripts/state_helper.py release validate --stamp validate_last_run
```

### 4) 按目标对象加载业务知识（只在开场没传 `--knowledge` 时）

范围要等定了本轮目标才知道的命令（场景模拟、代码生成等），定下目标后再加载一次：

```bash
python3 .claude/scripts/knowledge_helper.py load --scope global {--scope object:订单 …}
```

输出用法同开场的 `knowledge`；输出 `（暂无相关业务知识）` 时跳过注入。

## 注意

- 只读命令（流程里没声明等回复阶段的，如 overview / impact / query / codegen-scan）也跑开场：`lock` 为 `none`，
  不取锁、不用 release，只用 `prereq`、`time`、`ts`、`knowledge`。
- 残留锁（持有者不在、超过一天）开场会自己清掉，上次没做完的由平台定续做还是重来，都不问用户。
  `check-lock`、`recover`、`force-release`、`check-prereq` 这几个子命令留给旧版命令文档，新写的命令只用开场。
- 业务知识加载只读命令也可用——通常 `query` 不加载，`overview` 加载用于统计。
