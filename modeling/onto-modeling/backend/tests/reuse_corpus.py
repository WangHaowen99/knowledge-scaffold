"""Artificial ontology corpus for reuse regression; no real business data."""

from __future__ import annotations


def object_doc(number: int, *, revision: int = 1) -> str:
    key = f"object_{number:02}"
    fields = [
        ("编号", "item_id", "合成唯一编号", "是", "字符串", "唯一"),
        ("名称", "label", "合成名称", "否", "字符串", "无"),
        ("状态", "status", "合成状态" if revision == 1 else "合成状态新版", "否", "枚举", "取值：draft / ready / closed"),
        ("数量", "quantity", "合成计数", "否", "整数", "非负整数"),
        ("金额", "amount", "合成金额", "否", "小数", "单位：元；非负"),
        ("得分", "score", "合成得分", "否", "小数", "取值 0-100"),
        ("启用标志", "active", "合成布尔标志", "否", "布尔", "无"),
        ("记录日期", "event_date", "合成日期", "否", "日期", "无"),
        ("备注", "note", "合成备注", "否", "字符串", "无"),
        ("关联编号", "parent_id", "关联对象的合成编号", "否", "字符串", "无"),
    ]
    if number == 12:
        fields.append(("修订号", "revision", "合成联合主键组成部分", "是", "字符串", "无"))
    if revision == 2:
        fields.append(("公共标签", "public_tag", "第二版新增的合成属性", "否", "字符串", "无"))
    rows = "\n".join(f"| {cn} | {en} | {desc} | {pk} | {kind} | 无 | {rule} |"
                     for cn, en, desc, pk, kind, rule in fields)
    relations = []
    if number < 12:
        relations.append(f"- 当前对象 → links_to（parent_id → item_id）→ [[object_{number + 1:02}]]")
    if number <= 7:
        relations.append(f"- 当前对象 → groups_with（parent_id → item_id）→ [[object_{number + 2:02}]]")
    return (f"# 对象描述\n\n人工合成对象 {number:02}，用于本体复用回归。\n\n# 对象别名\n\n无\n\n"
            f"# 英文名称\n\n{key}\n\n# 数据来源\n\n无\n\n# 查询边界\n\n按 item_id 精确定位，"
            "最多返回一条；未匹配则返回未找到，不推测缺失属性。\n\n# 对象属性清单\n\n"
            "| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n" + rows + "\n\n# 关联对象\n\n"
            + ("\n".join(relations) if relations else "无") + "\n")


def operation_doc(number: int) -> str:
    key = f"object_{(number - 1) % 12 + 1:02}"
    return (f"# 业务描述\n\n读取 [[{key}]] 的合成条目，供本地复用回归。\n\n"
        "# 与operation的关联\n\n- 被operation调用 > 无\n- 调用operation > 无\n\n"
        f"# 与object的关联\n\n- 输入数据的对象：[[{key}]]\n- 输出数据的对象：[[{key}]]\n"
        "- 支撑数据的对象：无\n\n# 触发条件\n\n收到明确的合成条目查询请求。\n\n"
        "# 输入\n\n| 参数名称 | 描述 | 输入源 |\n| --- | --- | --- |\n"
        f"| item_id | 合成条目编号 | [[{key}]] 的 item_id |\n\n"
        "# 输出\n\n| 参数名称 | 描述 |\n| --- | --- |\n"
        f"| item | [[{key}]] 的匹配记录，未匹配则为空 |\n\n# 逻辑描述\n\n"
        f"1. 按输入 item_id 精确查找 [[{key}]]，最多返回一条。\n"
        "2. 找到时返回已有记录；未找到时返回未找到，不生成编号，不修改任何记录。\n")


def corpus(revision: int = 1) -> dict[str, str]:
    files = {f"object/object_{n:02}.md": object_doc(n, revision=revision) for n in range(1, 13)}
    files.update({f"operation/read_object_{n:02}.md": operation_doc(n) for n in range(1, 19)})
    for n in range(1, 13):
        files[f"rule/quantity_rule_{n:02}.md"] = (
            f"# 规则描述\n\n人工合成数量约束 {n:02}。\n\n# 规则类型\n\n校验约束\n\n"
            f"# 适用对象\n\n- [[object_{n:02}]]：quantity\n\n# 触发条件\n\n始终\n\n"
            "# 约束表达\n\nquantity >= 0。\n\n# 违反处置\n\n拒绝执行，报告合成数量不能为负。\n\n"
            f"# 来源\n\n[[object_{n:02}]] 的 quantity 属性规则。\n\n"
            "# 原始资料来源\n\n无（人工合成回归语料）\n\n# 例外情况\n\n无\n")
    for n in range(1, 7):
        files[f"metric/quantity_total_{n:02}.md"] = (
            f"# 指标描述\n\n人工合成数量汇总 {n:02}，用于核对引用保留。\n\n"
            f"# 计算公式\n\nsum([[object_{n:02}]].quantity)\n\n# 数据来源\n\n"
            f"- 输入：[[object_{n:02}]] 的 quantity。\n- 产出方：无（纯查询）。\n\n"
            "# 维度与粒度\n\n按记录日期汇总，每日一行。\n\n# 单位\n\n次\n\n# 更新频率\n\n每日\n")
    return files


def extended(files: dict[str, str]) -> dict[str, str]:
    result = dict(files)
    for n in range(1, 13):
        path = f"object/object_{n:02}.md"
        row = "| 场景备注 | scene_note | 人工合成本地备注 | 否 | 字符串 | 无 | 无 |\n"
        result[path] = result[path].replace("\n\n# 关联对象", "\n" + row + "\n# 关联对象")
    result["object/local_object.md"] = object_doc(20).replace("object_20", "local_object")
    return result


def sample_rows() -> str:
    lines = ["object_key,item_id,revision,label,status,quantity,amount,score,active,event_date,note,parent_id"]
    for n in range(1, 13):
        for row in range(1, 21):
            lines.append(f"object_{n:02},item_{n:02}_{row:04},r01,synthetic_{row:04},ready,{row},"
                         f"{row}.50,{row + 50},true,2026-01-01,synthetic_note,item_{min(n+1,12):02}_{row:04}")
    return "\n".join(lines) + "\n"
