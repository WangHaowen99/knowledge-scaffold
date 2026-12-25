# 建项目时选对象来源：schema 模式与 schema free 模式（设计方案 v3 精简版）

状态：v3。基于 PR555 源分支 903bfbeeb。界面改动待确认。

## 背景

建项目时要多一个选择：对象从哪来。

- **schema 模式**：一张表一个对象，一列一个属性。
- **schema free 模式**：对象从业务资料来。有表时，把表和本体逐项对照。

现在的做法介于两者之间：既不保证一一对应，也不出对照结果。

## 先定义几个词

- **表**：数据表资料里的一个 Sheet，或者数据源里的一张表。
- **绑定**：对象的「数据来源」写了某张表，属性的英文名称等于这张表的某一列。
- **对照**：把表和列，跟对象和属性逐项比对，给每一项归类。
- **中间态对象**：仅在流程内部传递的临时计算结果。
- **派生属性**：由操作算出来的属性，例如订单“是否逾期”。
- **标签**：属性上的标记，表示它不从表里读。有「派生」和「非库字段」两种。
- **缺数据**：业务上本该记录、表里却没有的对象或属性。

## 目标

- schema 模式：对象数等于表数，每一列都有属性；对象由程序生成，助手不能增删。
- schema free 模式：每一项都落进一类对照结果，并写明原因；用户能拿到一张缺数据清单。
- 两种模式都要满足：知识包格式不变，消费端不改，旧项目照常可用。

## 方案

### 1. 项目设置

- 建项目时选「对象来源」：「数据表」或「业务资料」。默认是「业务资料」。
- 从示例或导入建的项目，一律是「业务资料」。
- 只能从「数据表」改成「业务资料」。依据：这个方向只是放宽规则，反方向要删对象。
- 它和构建方式互不影响。

### 2. schema 模式

- 程序给每张表生成一个对象：数据来源、属性、类型、主键、外键关系都由程序填。
- 助手只补中文名称、描述、别名和关系名。依据：一表一对象是确定的变换，交给助手会漏列、会编名字。
- 每一列都是属性，不能排除。
- 可以加带标签的派生属性，不能加没有表的对象。
- 校验里有一条硬检查：表和对象、列和属性必须一一对应。被改坏了，由程序重新生成补齐。
- 表变了：新表生成对象，新列加属性；删掉的表和列报错，由用户决定怎么处理。

### 3. schema free 模式

- 提取对象时，表只当证据。对不上任何业务对象的表，不建对象。
- 新加一步「对照数据表」，放在提取对象和提取操作之间。依据：对照可能补建对象，必须赶在提取操作之前。
- 对照结果分四类：
  1. **已绑定**：两边对上了。
  2. **表里多出**：表或列没有对应的对象或属性。原因分四种：技术字段、建议补进本体、待判断、不需要。
  3. **本体多出**：对象或属性没有对应的表或列。原因分三种：
     - 扩展：带标签的属性；
     - 缺数据；
     - 可能在别处：别的表里有候选列。
  4. **对不上**：两边都有，但类型、取值、主键对不齐，或者一个对象需要多张表。
- 陪伴建模：拿不准的项合成一张决策卡，一次问一批。
- 自主构建：
  - 高置信度的直接绑定；
  - 资料里有证据的表，补建为对象，标“需复核”；
  - 其余的挂起，留给用户。
- 两种模式共用一个对照引擎。schema 模式就等于“在空本体上对照，表里多出的全部新建”。

### 4. 中间态对象与派生属性

两种模式都适用。

- **按调用关系区分最终输出和内部临时结果。**
  - 从「被operation调用」「调用operation」及逻辑描述的调用点确定父子关系。没有上级且调用子操作或明确声明无上级的操作是业务入口。标明「可单独调用 > 是」的子操作也能独立交付结果。
  - 任一入口在「输出数据的对象」或「输出」中链接的对象都是最终输出，即使子操作也输出它。业务资料模式允许这类对象没有来源表，数据表模式仍要求一表一对象。
  - 仅在内部传递的临时结果写在产生它的操作的「输出」里。无表对象只出现在未确认是入口的操作输出中时，检查器提示核对调用关系和最终输出声明。
- **派生属性可以进本体，但必须带「派生」标签。**
  - 标签里写明由哪个操作写入，而且这个操作必须存在。
  - 存法沿用属性规则里现有的写法，所以知识包格式不变。
- **带标签的属性不做数据映射。**
  - 表里有同名列也不映射。想映射，就去掉标签。
- 操作产出的无表对象不计入缺失的输入数据。最终输出无需再由其他操作读取。

### 5. 缺数据提醒

- **只在建模完成时提醒一次**：所有必需步骤做完后，工作台出一张缺数据卡片。之后有改动、再次做完时，卡片更新。
- **不挡发布**。
- 每一项都有三个去处：补数据、改为派生、删掉。不处理也可以直接去发布。
- 发布页的数据绑定一项能看到同一份清单。不弹窗，不拦。
- schema 模式也会提醒：资料里提到、表里没有的东西会进清单，但它们不进本体。

### 6. 界面

**原则**

- 只用标题、按钮和状态标签，不写解释性的句子。
- 每张卡片都给出下一步该点什么。
- 原因用短标签表示，例如「技术字段」「待判断」。

**各处的样子**

- **新建向导「起点与资料」**：「对象来源」两个选项。
  - 「数据表」：一张表一个对象。
  - 「业务资料」：按业务建对象，再和表对照。
- **提取对象**：schema 模式下还没有表时，直接给两个按钮「上传数据表」「接入数据源」。
- **项目设置**：显示对象来源。schema 模式下有一个按钮「改为业务资料」，确认框里只写一句「改后不能改回」。
- **对照卡片**：
  - 标题「数据表对照」，四个数字，每个都能点开。
  - 有待判断的项时，主按钮是「处理 N 项待判断」。
  - 弹窗按四类分页。每一行显示：表或列 → 对象或属性、一个原因标签、一个主操作。
- **缺数据卡片**：
  - 标题「缺 N 项数据」，按对象分组。
  - 每一行有三个按钮：「补数据」「改为派生」「删掉」。
    - 「补数据」跳到资料页。
    - 另外两个交给助手去做。
  - 卡片底部两个按钮：「导出清单」「去发布」。
- **Studio**：属性旁边显示「派生」「非库字段」标签。
- **发布页**：数据绑定一项显示「缺 N 项数据」，点开就是同一份清单。

### 7. 内核要改的地方

- 项目上加「对象来源」字段。
- 加两个条件：“是 schema 模式”，以及“是 schema free 模式并且有表”。
- 节点加一种写法：条件成立时按必需节点处理。依据：现有的条件节点会被自主构建跳过，而对照不能跳过。
- 加一个过期类别“数据表”：表有变化时，相关步骤过期。
- 数据映射：带标签的属性一律不映射。现在的代码在表里有同名列时会映射，要改。
- 建模完成时，出缺数据卡片。

### 8. 旧项目

- 没有对象来源的项目，按「业务资料」处理。
- 对照这一步按可选步骤出现。依据：做完的旧项目，进度不能从 100% 掉下来。
- 已有的中间态对象只报警告，不挡发布。

### 9. 映射文件

- 映射文件就是知识包里的 `mappings/object-data-mappings.json`。消费端查数时，靠它找到表和列。
- 照旧在发布时由平台从对象文档自动生成。建模过程中不另存一份。依据：绑定只写在对象文档里，存两份迟早不一致。
- 哪些内容进映射：
  - 已绑定的对象和属性进。schema 模式下，就是全部表和列。
  - 带标签的属性不进。
  - 缺数据的对象和属性没有列，不进，所以发布后查不到它们。
  - 中间态对象不在本体里，也就不进。
- 没有任何已绑定的对象时，不生成映射文件。这时知识包只能回答业务问题，不能查数。这是现有规则。

## 反对理由与代价

**反对意见**：只要 schema free 模式加对照就够了，不需要两种模式。

**回应**：
- 实现上确实只有一个对照引擎。
- 但 schema 模式给了一个保证：对象由程序生成，并且一直和表一一对应。只想查表的用户要的就是这个保证。

**代价**：
- 提取对象的命令要维护两条分支。
- 旧项目和新项目在对照这一步上表现不同。
- 一个对象跨多张表只能报出来，做不了，因为知识包格式没变。

## 分批

1. **第一批**：对象来源设置、新建向导、项目设置；schema 模式；派生标签；中间态对象检查。这一批单独就能用。
2. **第二批**：对照引擎、「对照数据表」这一步、对照卡片、缺数据卡片、导出清单、发布页清单。
3. **第三批**：用数据源的类型和取值查“对不上”；改名时同步引用。

## 待确认

- 界面：上面第 6 节列出的几处，都是设计稿里没有的。
- 其余按建议定：
  - 界面叫法用「对象来源：数据表 / 业务资料」；
  - schema 模式不能排除列；
  - 带标签的属性即使有同名列也不映射；
  - 自主构建可以补建有证据的表；
  - 旧项目的对照步骤是可选的。

## 实现要点（开发用）

路径都在 `modeling/onto-modeling/` 下。

- **项目字段**：`.onto-web.json` 加 `schema_mode`（`schema` 或 `free`）。改这些地方：
  - 建项目接口 `backend/app/routers/projects.py`；
  - 返回值 `backend/app/api/views.py`；
  - 克隆 `backend/app/services/workspace/core.py`；
  - 新接口 `GET/PUT /api/v1/projects/{id}/schema-mode`。
- **流程**：
  - 条件加在 `backend/app/services/flow/conditions.py`；
  - `need` 加 `{required_when: <条件>}`，改 `need.py`、助手副本的 `flow_state.need_of`、包检查、自主构建计划；
  - 过期类别 `schema` 加在 `flow/state.py`；
  - 主流程 `assets/workspace-toolkit/flow.yaml` 加 `core.reconcile`。
- **对照引擎**：
  - `assets/workspace-toolkit/scripts/schema_reconcile.py`，只用标准库，后端按路径加载同一份；
  - 结果写到 `reports/schema-reconcile.*`；
  - 用户决定写到 `reports/schema-decisions.yaml`。
- **检查器**：`ontology_checker.py` 加四项：schema 对应、中间态对象、派生标签、缺数据清单。
- **命令**：提取对象按模式分两支。提取对象和提取操作都区分最终输出与内部临时结果，算出来的属性加「派生」标签。
- **映射**：`backend/app/services/package_mapping.py` 里，带标签的属性不进映射。
- **方案确认后**：写 ADR，新词补进 `GLOSSARY.md`，接口编号按 `docs/api-v1.md` 顺延。

## 附录：第二批共用契约

第二批分三路并行：工作区脚本、内核、前端。三路都按下面的格式来，改格式要先改这里。

### 对照结果 `reports/schema-reconcile.json`

由 `schema_reconcile.py report` 写出，内核和前端只读。

```json
{
  "version": 1,
  "mode": "free",
  "fingerprint": "表与对象的指纹",
  "counts": {"bound": 0, "table_extra": 0, "ontology_extra": 0, "mismatch": 0, "missing_data": 0, "pending": 0},
  "items": [
    {
      "id": "column:orders.amount",
      "kind": "column",
      "category": "table_extra",
      "reason": "pending",
      "table": "orders", "column": "amount", "object": null, "attribute": null,
      "label": "amount",
      "evidence": "一句话证据",
      "candidates": [{"object": "订单", "attribute": "金额", "score": 0.8}],
      "decision": null
    }
  ]
}
```

- `kind`：`table`、`column`、`object`、`attribute`。
- `label`：人能读的名字。属性项用属性的中文名称（没有时用英文名称），对象项用对象名，列项有数据源列注释用注释、否则用列名，表项有表注释用注释、否则用表名，`mention:` 项用助手记下的名字。属性项另带可选的 `object_label`：所属对象的名字，前端按它分组。
- `attribute`：属性项里是 id 里那个名字（英文名称，没有时用中文名称）；`candidates` 里同样。表、列一侧的项，候选写 `{"object", "attribute", "score"}`；对象、属性一侧的项，候选写 `{"table", "column", "score"}`。
- 契约之外多一个顶层字段 `unread`：没读到的数据表资料的文件名（还没转成文本、Sheet 范围要重新确认），这些表不在对照里。
- `id`：`table:<表>`、`column:<表>.<列>`、`object:<对象>`、`attribute:<对象>.<英文名称>`，资料里提到、本体和表里都没有的写 `mention:<名字>`。
- `category` 和 `reason`：
  - `bound`：`reason` 为空。
  - `table_extra`：`technical` 技术字段、`suggest_add` 建议补进本体、`pending` 待判断、`ignored` 不需要。
  - `ontology_extra`：`extension` 扩展、`missing_data` 缺数据、`elsewhere` 可能在别处。
  - `mismatch`：`type` 类型不符、`value` 取值不符、`multi_table` 跨表、`shared_table` 一表多对象、`primary_key` 主键不一致。
- `counts.missing_data` 是 `reason = missing_data` 的项数，`counts.pending` 是 `reason = pending` 的项数。
- schema 模式下没有对照这一步，但提取对象时助手记下的“资料里提到、表里没有”的东西，也写进这份结果，`kind` 为 `object` 或 `attribute`、`id` 用 `mention:`、`category = ontology_extra`、`reason = missing_data`。

### 用户决定 `reports/schema-decisions.json`

```json
{"version": 1, "decisions": {"column:orders.created_at": {"value": "technical", "fingerprint": "这一项当时的指纹", "by": "user"}}}
```

- `value`：`technical` 或 `ignored`。
- `by`：`user` 或 `assistant`。
- 指纹对不上时决定作废。
- 只用标准库，所以用 JSON，不用 YAML。

### 接口

- `GET /api/v1/projects/{id}/schema-reconcile` → `{"available": bool, "stale": bool, "result": <对照结果或 null>}`。
- `POST /api/v1/projects/{id}/schema-reconcile/decisions`，body `{"items": [{"id": "...", "value": "technical" | "ignored" | null}]}`，`null` 表示撤销。内核写决定、重写对照结果，在主线提交一次，返回同 GET。

### 流程

- `need` 加一种写法：`{required_when: <条件>, optional_when: <条件>}`。第一个条件成立按必需节点处理；否则第二个成立按可选节点处理；都不成立节点不出现。
- 内核条件：
  - `schema_reconcile`：显式选了 schema free 模式，并且有表。
  - `tables_present`：不是 schema 模式，并且有表（旧项目的对照按可选出现）。
- `core.reconcile`「对照数据表」：`need: {required_when: schema_reconcile, optional_when: tables_present}`，`after: core.object`，`stale_on: [object_set, schema]`，产出 `reports/schema-reconcile.*`。
- `stale_on` 新类别 `schema`：数据表资料的用途与 Sheet 范围、数据表文本版、数据源文本版的指纹。

### 提示

- 新 notice `missing_data`：所有必需节点都完成、`counts.missing_data > 0` 时出现。

```json
{"kind": "missing_data", "count": 3, "text": "缺 3 项数据",
 "actions": [{"label": "查看", "type": "dialog", "dialog": "missing_data"},
             {"label": "导出清单", "type": "export", "export": "missing_data"},
             {"label": "去发布", "type": "navigate", "page": "publish"}]}
```

- 新 notice `reconcile_pending`：对照结果里有待判断的项时出现。

```json
{"kind": "reconcile_pending", "count": 2, "text": "2 项待判断",
 "actions": [{"label": "处理", "type": "dialog", "dialog": "schema_reconcile"}]}
```

- 发布检查（PB-01）的数据绑定一项加 `missing_data: {"count": n, "items": [<对照结果里 reason = missing_data 的项>]}`。
