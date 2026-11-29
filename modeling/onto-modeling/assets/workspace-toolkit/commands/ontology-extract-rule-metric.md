# /ontology-extract-rule-metric — 抽取规则与指标实体

从已有的 `ontology/operation/*.md`（含旧目录 `ontology/logic/`）与 `ontology/object/*.md`
的属性规则列中，把**规则（rule）**与**指标（metric）**抽取为一等实体文档，写入
`ontology/rule/*.md` 与 `ontology/metric/*.md`。知识包模型为
object / operation / rule / metric / script 五元组（ADR-0004）。

本命令是可选增强阶段：不修改既有 object/operation 文档正文（只允许在其中补
`[[规则名]]` / `[[指标名]]` 回链），产物可独立评审与回退。

## Step 0: 前置检查

1. `python3 .claude/scripts/state_helper.py check-lock extract-rule-metric`
2. 前置产物：`ontology/operation/`（或旧 `ontology/logic/`）至少有一个非 index 文档；
   否则提示先运行 `/ontology-extract-operation`，stop。
3. `python3 .claude/scripts/state_helper.py acquire extract-rule-metric rule-metric`

## 业务知识识别（贯穿整个命令）

请阅读并遵循 `.claude/BUSINESS_KNOWLEDGE_SNIPPET.md` 的「业务知识识别守则」。

## Step 1: 派发 rule-metric-extraction-agent

Read `.claude/agents/rule-metric-extraction-agent.md`. Dispatch it as a subagent。

变量（按行写入 prompt 主体）:

```
OBJECT_DIR=ontology/object/
OPERATION_DIR=ontology/operation/（若不存在则用 ontology/logic/）
RULE_DIR=ontology/rule/
METRIC_DIR=ontology/metric/
RULE_TEMPLATE=.claude/templates/rule-template.md
METRIC_TEMPLATE=.claude/templates/metric-template.md
```

Wait for the agent to return a JSON summary:
`{"rules": [名称列表], "metrics": [名称列表], "backlinks_added": 数量, "skipped": [说明]}`

`skipped` 里因为资料答不了而没抽的（口径、阈值资料没写或几份资料说法不一致，答案会决定规则或指标怎么写），按
`.claude/INTERACTION_CONVENTIONS.md`「提问规程」登记（落点是对应的规则、指标，还没建的用 `item`）；登记通过后先
`python3 .claude/scripts/state_helper.py acquire extract-rule-metric confirm` 再弹卡（几题合成一张），回复后
`acquire extract-rule-metric rule-metric`，照答案补抽，改完 `blueprint.py applied`。其余跳过的只写进小结。

## Step 2: 直接提交

不请用户回复「确认」，陪伴建模和自主构建一样直接进 Step 3：每轮结束自动存成版本，用户要撤回在界面上撤回这一轮。
抽到的名称写进最后的小结。用户之后在对话里说要删掉哪几条（如「删除 名称1,名称2」）时，`acquire extract-rule-metric rule-metric`，
删除指定实体文档及其回链后重新汇总、提交；说「取消」时 `git checkout -- ontology/` 后 release。

## Step 3: 校验并提交

```bash
# --files 只认文件名（不带 .md），不认目录；没有规则/指标文档时跳过
STEMS=$(find ontology/rule ontology/metric -maxdepth 1 -name '*.md' ! -iname 'index.md' -exec basename {} .md \; 2>/dev/null)
[ -n "$STEMS" ] && { python3 .claude/scripts/ontology_checker.py ontology --json --files $STEMS || true; }
git add ontology/rule/ ontology/metric/ ontology/object/ ontology/operation/
git commit -m "rule-metric: 抽取规则与指标实体"
python3 .claude/scripts/state_helper.py release extract-rule-metric
```

校验存在「错误」级问题时，先按检查结果修掉能确定改法的，重跑检查后照常提交，不问用户要不要提交（这一轮结束时改动反正会存成版本）；修不了的在小结里用业务话列出（最多 5 项），校验时会再处理。

释放锁后用两三句话小结：抽了多少规则和指标（名称）、回链补了几处、跳过了什么、还有什么要用户定；不列下一步菜单（界面的建议条会给出）。

## Note

- 同名冲突：拟抽取的规则/指标名与既有 object/operation 同名时，加后缀「规则」/「指标」消歧。
- 存量项目（ontology/logic/ 目录）同样支持；来源回链指向实际所在目录的文档。
