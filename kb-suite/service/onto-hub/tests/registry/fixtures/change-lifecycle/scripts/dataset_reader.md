---
resource: script
key: dataset_reader
title: 按截止读取离线合成记录
description: 依据标准对象映射，对随包9张合成CSV执行时点读取或受控只读SQL。
canonical_key: synthetic_dataset_reader
bound_operation: 业务数据查询
runtime: python
entrypoint: dataset_reader.py
timeout_seconds: 30
---

# 用途

本脚本是未配置Provider时的本地演示入口，使示例知识包导入后无需外部数据库即可执行。字段契约只来自`mappings/object-data-mappings.json`，完全合成的CSV位于`offline-fixtures/`；脚本不访问网络或生产数据源，不重放流程，也不直接计算业务答案。

# 输入参数

| 参数 key | CLI 参数 | 类型 | 必填 | 是否多值 | 说明 |
| --- | --- | --- | --- | --- | --- |
| cutoff | --cutoff | string | 是 | 否 | ISO日期时间；无时区按UTC。 |
| table | --table | string | 否 | 否 | 单表模式必填；对象key或资源名。 |
| filter | --filter | string | 否 | 是 | 单表等值过滤；每项格式FIELD=VALUE。 |
| sql | --sql | string | 否 | 否 | SQL模式必填；单条只读SELECT。 |
| tables | --tables | string | 否 | 否 | SQL模式必填；明确允许加载的资源，逗号分隔。 |
| limit | --limit | number | 否 | 否 | 每页1至200行。 |
| offset | --offset | number | 否 | 否 | 分页偏移。 |

单表模式必须提供`table`，SQL模式必须同时提供`sql`与`tables`，两种模式不得同时使用；模式组合约束由脚本再次校验。

# 本地调用示例

```bash
python3 scripts/dataset_reader.py \
  --cutoff '2026-09-22 12:00' \
  --table purchase_order \
  --filter 'purchase_id=PO04'
```

# 输出

| 输出 key | 类型 | 说明 |
| --- | --- | --- |
| success | boolean | 查询是否成功。 |
| query_error | string | 失败时返回`QUERY_INPUT_OR_EVIDENCE_ERROR`。 |
| message | string | 失败时说明需要修正的输入或证据问题。 |
| retryable_after_correction | boolean | 输入或证据错误修正后是否可重试；仅失败响应返回。 |
| source_tables | array | 本次实际加载的映射资源。 |
| cutoff | datetime | 规范化为UTC的知识截止。 |
| synthetic | boolean | 固定为true，声明结果来自合成夹具。 |
| temporal_filter_applied | boolean | 是否已按知识截止执行时点可见性过滤；成功查询固定为true。 |
| unavailable_subfacts | string | 提醒空值不能证明未发生、为零或未来不会发生。 |
| null_semantics | object | 各资源被时点遮蔽的字段及其他空值解释。 |
| visible_source_row_counts | object | 各来源完成时点过滤后的可见记录数。 |
| visibility_dependencies | object | 为判断可见性而读取、但未开放给SQL的父级依赖。 |
| query | string | 实际执行的只读查询。 |
| rows | array\|null | 当前页可见证据；失败时为null。 |
| row_count | number | 当前页记录数量。 |
| offset | number | 当前页偏移。 |
| limit | number | 当前页行数上限。 |
| has_more | boolean | 是否仍有后续记录。 |
| next_offset | number\|null | 有后续记录时的下一页偏移，否则为null。 |
| mapping_schema_version | string | 本次读取的Mapping协议版本。 |
| data_mode | string | 固定为`offline_synthetic_fixture`。 |
| business_conclusions_computed | boolean | 固定为false，声明脚本没有直接形成业务结论。 |

# 执行边界

输出包含`success`、`source_tables`、`cutoff`、可见行数、查询、`rows`、分页信息、映射版本和`synthetic=true`。查询错误返回`success=false`与`rows=null`。

- CSV表头必须与映射字段顺序完全一致，主键不得重复，必填字段不得为空。
- 行级记录按`recorded_at`和`event_at`过滤；授权、批准、取消、开完工和交付按发生/登记双时间遮蔽。
- 任务`execution_note`随实际完工一并遮蔽，防止在计划发布时泄露后来的执行原因；质检测量值随整条质量记录过滤。物料安装流水已登记不代表任务完工签认已经登记，两类证据须分别查询。
- 变更条目继承所属工程变更的登记可见性；返回的`visibility_dependencies`明确这项内部过滤依赖，父表不因此成为SQL可查询表。任务还须满足`plan_published_at <= cutoff`，登记不能替代发布。
- 已登记计划可包含未来计划时刻；后来的事实不能带回更早知识截止。
- SQL只在截止过滤后的只读内存表上运行，并只允许读取显式声明的表。
- `null`表示截至该次查询不能确认或字段不适用，不能解释为零、未发生或未来不会发生。
- 本地夹具只是“导入即可运行”的合成演示兼容路径；标准业务接入仍通过Object Mapping和工作空间Provider查询，连接与凭据不得写入知识包。
