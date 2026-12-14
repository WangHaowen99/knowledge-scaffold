"""Synthetic report regressions for standard severity prefixes and summary metadata."""

from app.services import report_items, reports


def test_batch_trace_statistics_are_not_errors_and_missing_coverage_is_warning():
    text = """# 批量追踪汇总（synthetic）
## 总体统计
- 逻辑文件数：1
- 平均推演通过率：—%（无场景可推演）
## 按逻辑文件
### synthetic_flow
- 待补场景：未提供具体业务规则
- 推演通过率：0/0（—%）
- 问题概览：无
- 详细报告：无（未生成详细报告）
## 问题热点（按类型聚合）
- 无
"""
    items = report_items.parse(text)["items"]
    assert len(items) == 1 and items[0]["severity"] == "warning"


def test_core_flow_selection_explanations_are_not_repair_findings():
    text = """# 核心业务流程选择（访谈准备）
## 本次确认
- **核心业务流程：合成校验**
- 确认方式：界面选择
## 依据资料
- 唯一资料：synthetic_manual.md
## 本轮边界
- 只保存流程选择
## 真正问题
- ❌ 缺少必需规则
"""
    items = report_items.parse(text)["items"]
    assert len(items) == 1 and items[0]["text"] == "❌ 缺少必需规则"


def test_standard_markers_take_priority_over_body_keywords(tmp_path):
    text = """## 语义检查结果
- 生成日期：2026-11-26
- #1 复核摘要：原错误不成立，待查看问题明细。
### operation/operation_a.md
1. 🔴 ❌ [逻辑缺陷] 建议结果缺少计算依据
2. 🟡 ⚠️ [描述不充分] 缺少输入来源
3. 🔵 💡 [生命周期] 终端报表无需其他操作读取
4. ✅ 🔴 ❌ [结构缺失] 已修好输入声明
5. ⏭️ 🟡 ⚠️ [说明缺失] 已跳过
"""
    parsed = report_items.parse(text)["items"]
    assert len(parsed) == 5
    assert [item["severity"] for item in parsed] == ["error", "warning", "warning", "error", "warning"]
    views = reports.items_of(tmp_path, text)
    assert [item["status"] for item in views] == ["pending", "pending", "pending", "fixed", "skipped"]
    assert reports._summary(views) == "错误 1 · 警告 2"


def test_explicit_code_and_markers_override_section_and_body_hints(tmp_path):
    text = """## 警告
- E-DEMO-01 建议数量缺少输入
- ❌ [逻辑缺陷] 提示分支无输出
## 错误
- W-DEMO-02 结构说明不充分
- 🔵 💡 [说明] 缺少可选说明
"""
    assert [item["level"] for item in reports.items_of(tmp_path, text)] == [
        "error", "error", "warning", "warning",
    ]


def test_legacy_unmarked_findings_and_mixed_file_findings_are_preserved():
    legacy = "## 规则检查结果\n### object/object_a.md\n- 缺少主键\n- 警告：别名未填写\n"
    assert [item["severity"] for item in report_items.parse(legacy)["items"]] == ["error", "warning"]
    mixed = legacy + "- 🔵 💡 [说明] 可补充定义\n"
    assert len(report_items.parse(mixed)["items"]) == 3


def test_metadata_does_not_hide_real_findings_in_issue_groups():
    text = """## 语义检查结果
- 复核后有效问题：0 错误 / 1 警告
### operation/operation_a.md
- 🟡 ⚠️ [描述] 缺少来源
## 回归发现
- 输入类型不一致
"""
    items = report_items.parse(text)["items"]
    assert [item["text"] for item in items] == ["🟡 ⚠️ [描述] 缺少来源", "输入类型不一致"]


def test_successful_trace_details_are_not_errors_and_explicit_errors_survive():
    text = "## 推演检查\n- reached_end：是\n- 是/否均已覆盖\n- 输入一致：true\n- ❌ 校验错误：0\n"
    assert [item["text"] for item in report_items.parse(text)["items"]] == ["❌ 校验错误：0"]


def test_report_group_file_path_provides_a_valid_location(tmp_path):
    path = tmp_path / "ontology/operation/operation_demo.md"
    path.parent.mkdir(parents=True)
    path.write_text("# 业务描述\nSynthetic operation\n", encoding="utf-8")
    items = reports.items_of(tmp_path, "### operation/operation_demo.md\n- ❌ 输入缺少声明\n")
    assert items[0]["location"]["target"]["key"] == "operation_demo"


def test_actual_successful_trace_keeps_coverage_warning_without_success_errors(tmp_path):
    text = """# 追踪报告（synthetic）
## 场景缺项检查
- 未覆盖分支：
  - 判断 value 非数值的返回输入错误分支——本次范围不覆盖。
## 推演通过率
- 场景总数：2
- 推演通过数：2
- 推演通过率：100.0%
## 问题分类汇总
- 状态矛盾：0
## 各场景详细步骤
### 场景 1：正常输入
- 问题：无
- 结论：正常走完，预期 result=2 与推演一致。
### 场景 2：零值输入
- 问题：无
- 结论：正常走完，预期 result=1 与推演一致。
## 场景正文一致性
- 场景文件哈希（重推前后）：`synthetic`，前后一致，正文未重写。
"""
    items = reports.items_of(tmp_path, text)
    assert len(items) == 1
    assert items[0]["level"] == "warning"
    assert "本次范围不覆盖" in items[0]["text"]
    assert reports._summary(items) == "警告 1"


def test_trace_success_metadata_cannot_hide_explicit_or_real_failures():
    text = """# 追踪报告（synthetic）
## 场景缺项检查
- ❌ 缺少必需输入：0
## 各场景详细步骤
### 场景 1
- 结论：正常走完，预期 result=2 与推演不一致。
- ❌ 结论：正常走完，预期 result=2 与推演一致。
- 问题：状态矛盾
## 场景正文一致性
- 场景文件哈希前后不一致，正文被修改。
"""
    items = report_items.parse(text)["items"]
    assert len(items) == 5
    assert all(item["severity"] == "error" for item in items)


def test_diagram_deep_mode_table_issues_are_parsed_and_clean_section_ignored(tmp_path):
    text = """# 流程图结构检查报告

日期：2026-12-14 10:00:00 Asia/Shanghai
检查目录：`ontology/diagrams`

## 结构检查概览

| 状态 | 数量 |
|------|------|
| 有问题 | 1 |
| 无问题 | 1 |

## 结构问题详情

### synthetic_invalid_flow

节点：0　边：0　开始节点：0　结束节点：0

**发现的问题及修复建议：**

| 问题 | 修复建议 |
|------|----------|
| 流程图无法解析：节点或连线 id 重复：n_dup | 人工确认 |
| 悬空连线 终点缺失（起点节点已知） | 在画布上找到该连线，拖拽终点连接到正确的目标节点 |

## 无问题的流程图

- **synthetic_clean_flow**　节点：4　边：3
"""
    parsed = report_items.parse(text)["items"]
    assert len(parsed) == 2
    assert [item["group"] for item in parsed] == ["synthetic_invalid_flow", "synthetic_invalid_flow"]
    assert [item["severity"] for item in parsed] == ["error", "error"]
    assert "节点或连线 id 重复：n_dup" in parsed[0]["text"]
    assert "修复建议：人工确认" in parsed[0]["text"]
    views = reports.items_of(tmp_path, text)
    assert len(views) == 2
    assert reports._summary(views) == "错误 2"


def test_diagram_basic_mode_and_clean_report_parsing(tmp_path):
    basic = """# 流程图结构检查报告

## 结构检查概览

| 状态 | 数量 |
|------|------|
| 有问题 | 1 |
| 无问题 | 1 |

## 结构问题详情

### synthetic_basic_flow

**发现的问题：**

- 缺少开始节点

## 无问题的流程图

- **synthetic_clean_flow**　节点：3　边：2
"""
    basic_views = reports.items_of(tmp_path, basic)
    assert len(basic_views) == 1
    assert basic_views[0]["text"] == "缺少开始节点"
    assert reports._summary(basic_views) == "错误 1"

    clean = """# 流程图结构检查报告

## 结构检查概览

| 状态 | 数量 |
|------|------|
| 有问题 | 0 |
| 无问题 | 1 |

## 结构问题详情

## 无问题的流程图

- **synthetic_clean_flow**　节点：3　边：2
"""
    clean_views = reports.items_of(tmp_path, clean)
    assert clean_views == []
    assert reports._summary(clean_views) == "没有问题"

