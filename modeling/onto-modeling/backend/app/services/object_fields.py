"""Column aliases shared by workspace, package and MCP object documents."""

HEADER_ALIASES = {
    "key": ("英文名称", "字段 key", "字段key", "属性名", "field key", "key"),
    "cnName": ("中文名称", "中文名", "字段名称"),
    "description": ("描述", "说明", "业务说明"),
    "primaryKey": ("主键",),
    "type": ("类型",),
    "alias": ("属性别名", "别名"),
    "constraints": ("属性规则",),
    "required": ("必填",),
    "sourceColumn": ("来源字段",),
    "valueBindingRef": ("值绑定",),
}


def field_value(row: dict, name: str) -> str:
    values = {str(row[column]).strip() for column in HEADER_ALIASES[name] if row.get(column)}
    if len(values) > 1:
        raise ValueError(f"字段表的 {name} 同义列内容冲突")
    return next(iter(values), "")


def field_key(row: dict) -> str:
    return field_value(row, "key") or field_value(row, "cnName")
