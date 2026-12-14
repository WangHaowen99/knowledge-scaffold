"""Read fields and patch their existing columns without changing table dialects."""
from ..object_fields import HEADER_ALIASES, field_key, field_value
from .errors import McpError


def public_fields(rows):
    fields, seen = [], set()
    for row in rows:
        try:
            key = field_key(row)
            values = {name: field_value(row, name) for name in HEADER_ALIASES}
        except ValueError as exc:
            raise McpError("INVALID_INPUT", str(exc), 422) from exc
        if not key:
            raise McpError("INVALID_INPUT", "字段 key 不能为空", 422)
        if key.casefold() in seen:
            raise McpError("FIELD_DUPLICATE", "字段 key 重复", 422)
        seen.add(key.casefold())
        values.update(key=key, type=values["type"] or "字符串",
                      primaryKey=values["primaryKey"] in ("是", "true"),
                      required=values["required"] in ("是", "true"),
                      note=values["description"], sourceColumn=values["sourceColumn"] or key)
        fields.append(values)
    return fields


def patched_rows(headers, old_rows, fields, operations, defaults):
    headers = list(headers) or list(dict.fromkeys(defaults.values()))
    originals = {field_key(row): row for row in old_rows}
    changes = {}
    for update in operations.get("update", []):
        previous = update["key"]
        changed = update["changes"]
        identity = changed.get("key", previous)
        if identity != previous:
            originals[identity] = originals.pop(previous, {})
        changes[identity] = set(changed)
    added = {item["key"]: set(item) for item in operations.get("add", [])}
    seen, rows = set(), []
    for item in fields:
        key = item["key"]
        if not key or key.casefold() in seen:
            raise McpError("FIELD_DUPLICATE", "字段 key 为空或重复", 422)
        seen.add(key.casefold())
        row = dict(originals.get(key, {}))
        changed = changes.get(key, added.get(key, set()))
        for name in changed:
            logical = "description" if name == "note" else name
            if logical not in HEADER_ALIASES:
                raise McpError("INVALID_INPUT", "字段包含不支持的属性")
            columns = [column for column in HEADER_ALIASES[logical] if column in headers]
            if not columns:
                package_style = any(column in headers for column in ("字段 key", "中文名", "业务说明"))
                preferred = {"key": "字段 key", "cnName": "中文名", "description": "业务说明", "alias": "别名"}
                column = preferred.get(logical, defaults[logical]) if package_style else defaults[logical]
                headers.append(column)
                columns = [column]
            value = item.get(name, "")
            if logical in ("primaryKey", "required"):
                if not isinstance(value, bool):
                    raise McpError("INVALID_INPUT", f"{logical} 必须是布尔值")
                value = "是" if value else "否"
            elif not isinstance(value, str):
                raise McpError("INVALID_INPUT", f"{logical} 必须是字符串")
            for column in columns:
                row[column] = value
        rows.append(row)
    return headers, rows
