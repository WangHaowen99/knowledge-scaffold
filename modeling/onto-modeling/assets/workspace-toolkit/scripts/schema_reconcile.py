#!/usr/bin/env python3
"""数据表与本体的对应：项目的对象来源、表清单、对象绑定，以及 schema 模式下的对象生成与一一对应检查。

表 = schema 资料 Sheet 范围内的一张表：数据表资料（Excel、CSV）里的一个 Sheet，或数据源里的一张表（ADR-0104）。
同名表两边都有时以数据源为准（它带类型、主键、外键），两边列不同记一条冲突。读法与 table_profile 同一份。
绑定 = 对象「# 数据来源」首行写了这张表（与后端 package_mapping 同口径：大小写不敏感，「无」表示不绑）。

项目模式（设计 schema-modes 第 1、8 节）：先看环境变量 ONTO_SCHEMA_MODE（schema / free / legacy，后端跑检查时用它
覆盖），再读后端写给助手副本的 `.onto/run/flow-state.json` 里的 context.schema_mode；都没有就是旧项目
（{"mode": "free", "explicit": false}）。只用标准库，后端按路径加载同一份。

用法（工作区根目录执行）：
  python3 .claude/scripts/schema_reconcile.py mode
      # 打印 {"mode": "schema"|"free", "explicit": true|false}
  python3 .claude/scripts/schema_reconcile.py generate
      # schema 模式：给每张还没有对象的表生成对象文档骨架（ontology/object/），已有对象不动；
      # stdout 是摘要 JSON（created、skipped、conflicts 等）

退出码：0 成功；2 不是 schema 模式、表超过上限或 Sheet 范围要在资料区重新确认；3 还没有任何数据表。
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
from pathlib import Path

# 后端按路径加载时同目录的脚本也要能 import（同 ontology_checker）
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))
import field_semantics  # noqa: E402
import onto_metamodel as mm  # noqa: E402
import table_profile  # noqa: E402

MODE_ENV = "ONTO_SCHEMA_MODE"
FLOW_STATE_FILE = Path(".onto") / "run" / "flow-state.json"
OBJECT_DIR = Path("ontology") / "object"
MAX_TABLES = 300
SAMPLE_LIMIT = field_semantics.PROFILE_ROW_LIMIT

# 属性规则里带这些标签的属性不从表里读（与 ontology_checker、package_mapping 同口径）
TAG_MARKERS = ("派生：", "派生:", "非库字段")
PLACEHOLDER = "{待填写}"
QUERY_SCOPE = ("允许查询的筛选条件、必要字段、最大记录范围，以及无匹配数据/结果截断时的语义；"
               "不能从未声明字段推断业务事实。")

_EMPTY_MARKERS = {"", "无", "-", "—", "–", "n/a"}
_NONE_WITH_NOTE = re.compile(r"^无\s*[（(，,。：:；;]")
_QUOTED = re.compile(r"`([^`\n]+)`")
_ENTITY_DIRS = ("object", "operation", "logic", "rule", "metric", "action")


def _say(text: str, stream=None) -> None:
    (stream or sys.stdout).write(text + "\n")


# ---------------------------------------------------------------------------
# 项目模式
# ---------------------------------------------------------------------------


def project_mode(root: Path) -> dict:
    """{"mode": "schema"|"free", "explicit": bool}。explicit=false 是没有选过对象来源的旧项目。"""
    override = os.environ.get(MODE_ENV, "").strip().lower()
    if override in ("schema", "free"):
        return {"mode": override, "explicit": True}
    if override == "legacy":
        return {"mode": "free", "explicit": False}
    try:
        data = json.loads((Path(root) / FLOW_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    context = data.get("context") if isinstance(data, dict) else None
    value = context.get("schema_mode") if isinstance(context, dict) else None
    if isinstance(value, dict) and value.get("mode") in ("schema", "free"):
        return {"mode": value["mode"], "explicit": bool(value.get("explicit"))}
    return {"mode": "free", "explicit": False}


# ---------------------------------------------------------------------------
# 表
# ---------------------------------------------------------------------------

_SQL_ENUM = re.compile(r"^\s*(?:enum|set)\s*\((.*)\)\s*$", re.IGNORECASE | re.DOTALL)
_SQL_BOOL = re.compile(r"^\s*(bool|boolean|bit(\s*\(\s*1\s*\))?|tinyint\s*\(\s*1\s*\))\s*$", re.IGNORECASE)
_SQL_INT = re.compile(r"^\s*(?:(?:tiny|small|medium|big)?int(?:eger)?\d*|(?:big|small)?serial\d*|long)\b", re.IGNORECASE)
_SQL_DECIMAL = re.compile(r"^\s*(?:decimal|numeric|number|dec)\b\s*(?:\(\s*(\d+)\s*(?:,\s*(-?\d+)\s*)?\))?", re.IGNORECASE)
_SQL_FLOAT = re.compile(r"^\s*(?:float|double|real|money|smallmoney|binary_float|binary_double)", re.IGNORECASE)
_SQL_DATE = re.compile(r"date|time", re.IGNORECASE)
_SQL_LITERAL = re.compile(r"'((?:[^']|'')*)'")
_TYPE_SET = {"字符串", "整数", "小数", "布尔", "日期", "枚举"}


def sql_type(raw: str) -> tuple[str, list[str]]:
    """数据库列类型 → (模板类型, 枚举取值)。认不出的按字符串。"""
    text = str(raw or "").strip()
    if not text:
        return "", []
    enum = _SQL_ENUM.match(text)
    if enum:
        return "枚举", [value.replace("''", "'") for value in _SQL_LITERAL.findall(enum.group(1))]
    if _SQL_BOOL.match(text):
        return "布尔", []
    if _SQL_INT.match(text):
        return "整数", []
    decimal = _SQL_DECIMAL.match(text)
    if decimal:
        precision, scale = decimal.group(1), decimal.group(2)
        return ("整数" if precision and (scale is None or int(scale) == 0) else "小数"), []
    if _SQL_FLOAT.match(text):
        return "小数", []
    if re.fullmatch(r"year(\(\d+\))?", text, re.IGNORECASE):
        return "整数", []
    if not re.search(r"interval", text, re.IGNORECASE) and _SQL_DATE.search(text):
        return "日期", []
    return "字符串", []


def _sample_type(column: dict | None) -> str:
    """取值画像 → 模板类型：表的类型说明行优先，其次按取值推断；推断不出（没有取值、混合）按字符串。"""
    column = column or {}
    declared, problem = field_semantics.parse_declared_type(column.get("source_type") or "")
    if declared in _TYPE_SET and not problem:
        return declared
    inferred = column.get("inferred") or ""
    return inferred if inferred in _TYPE_SET else "字符串"


def _clean(value) -> str:
    return "" if value is None else str(value).strip()


def _sheet_rows(root: Path, path: Path) -> dict[str, list[list[str]]]:
    """表格文件 → {表名: 行（首行表头）}：CSV 直接读，Excel 与数据源读文本版（数据源的样本行已遮蔽）。"""
    if path.suffix.lower() == ".csv":
        try:
            with open(path, encoding="utf-8-sig", newline="") as handle:
                rows = []
                for row in csv.reader(handle):
                    rows.append(row)
                    if len(rows) > SAMPLE_LIMIT + 3:
                        break
        except (OSError, UnicodeDecodeError, csv.Error):
            return {}
        return {path.stem: rows} if rows else {}
    text = table_profile.resource_text(path)
    return (table_profile.text_sheets(text) or {}) if text is not None else {}


def _source_facts(path: Path) -> dict:
    text = table_profile.resource_text(path)
    if text is None:
        return {}
    try:
        return table_profile.source_facts(text.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError):
        return {}


def _same(a: str, b: str) -> bool:
    return str(a or "").lower() == str(b or "").lower()


def _data_rows(rows: list, profile: dict | None) -> tuple[list[str], list[list]]:
    """(表头, 数据行)：跳过空行，以及画像认出的注释行、类型说明行。"""
    if not rows:
        return [], []
    header = [_clean(cell) for cell in rows[0]]
    data = [row for row in rows[1:] if any(_clean(cell) for cell in row or ())]
    skipped = len((profile or {}).get("skipped_rows") or [])
    return header, data[skipped:SAMPLE_LIMIT + skipped]


def _unique_columns(columns: list[str], header: list[str], data: list) -> list[str]:
    """样本里每行都有值、且两两不同的列（按表头顺序）。"""
    found = []
    for column in columns:
        if column not in header:
            continue
        index = header.index(column)
        values = [_clean(row[index]) if index < len(row) else "" for row in data]
        if values and all(values) and len(set(values)) == len(values):
            found.append(column)
    return found


def _is_identity(column: str) -> bool:
    return field_semantics.is_identity_field({"英文名称": column})


def _primary_key(name: str, columns: list[str], meta: dict, facts: dict, unique: list[str], has_rows: bool) -> list[str]:
    """数据源声明的主键 → 列上标的主键 → 单列唯一约束 → 样本里唯一的列（优先编号类列名）。"""
    by_lower = {column.lower(): column for column in columns}
    for item in facts.get("primary_keys") or []:
        if isinstance(item, dict) and _same(item.get("table"), name):
            keys = [by_lower[c.lower()] for c in item.get("columns") or [] if str(c).lower() in by_lower]
            if keys:
                return keys
    keys = [column for column in columns if (meta.get(column) or {}).get("key") == "pk"]
    if keys:
        return keys
    for item in facts.get("unique") or []:
        cols = item.get("columns") if isinstance(item, dict) and _same(item.get("table"), name) else None
        if cols and len(cols) == 1 and str(cols[0]).lower() in by_lower:
            return [by_lower[str(cols[0]).lower()]]
    if has_rows:
        named = [column for column in unique if _is_identity(column)]
        return (named or unique)[:1]
    return [column for column in columns if _is_identity(column)][:1]


def _boolean_rule(column: dict | None) -> str:
    """布尔列的取值是 0/1、t/f、y/n 时导入不会自动当成布尔：留占位让助手写明取值含义。"""
    column = column or {}
    tokens = list(column.get("short_booleans") or [])
    if (column.get("kinds") or {}).get("integer"):
        tokens += ["0", "1"]
    return f"{{待填写：写明取值含义（{' / '.join(tokens)}）}}" if tokens else ""


def _table_info(name: str, columns: list[str], rel: str, rows: list, facts: dict) -> dict:
    is_source = rel.lower().endswith(table_profile.DATASOURCE_SUFFIX)
    meta_table = (facts.get("tables") or {}).get(name) or {}
    meta = {}
    for item in meta_table.get("columns") or []:
        if isinstance(item, dict) and item.get("name"):
            meta[str(item["name"])] = item
    profile = field_semantics.profile_table(rows) if rows else None
    stats = (profile or {}).get("columns") or {}
    header, data = _data_rows(rows, profile)
    types, rules, comments = {}, {}, {}
    for column in columns:
        kind, values = sql_type((meta.get(column) or {}).get("type") or "")
        kind = kind or _sample_type(stats.get(column))
        types[column] = kind
        if values:
            rules[column] = "取值：" + " / ".join(values)
        elif kind == "布尔":
            rule = _boolean_rule(stats.get(column))
            if rule:
                rules[column] = rule
        comment = _clean((meta.get(column) or {}).get("comment"))
        if comment:
            comments[column] = comment
    foreign_keys = []
    for item in facts.get("foreign_keys") or []:
        if isinstance(item, dict) and _same(item.get("table"), name) and item.get("ref_table"):
            foreign_keys.append({"columns": [str(c) for c in item.get("columns") or []],
                                 "ref_table": str(item["ref_table"]),
                                 "ref_columns": [str(c) for c in item.get("ref_columns") or []],
                                 "name": str(item.get("name") or "")})
    unique = _unique_columns(columns, header, data)
    return {
        "name": name, "columns": list(columns), "source": rel, "kind": "datasource" if is_source else "sheet",
        "types": types, "primary_key": _primary_key(name, columns, meta, facts, unique, bool(data)),
        "foreign_keys": foreign_keys, "comment": _clean(meta_table.get("comment")).split("\n")[0],
        "column_comments": comments, "rules": rules,
    }


def scan_tables(root: Path) -> dict:
    """Sheet 范围内的全部表 → {tables: [表], conflicts: [...], unread: [{file, reason}], missing_text: [...]}。

    每张表 {name, columns, source（资料路径）, kind（datasource / sheet）, types, primary_key, foreign_keys, comment,
    column_comments, rules}。同名（不分大小写）以数据源为准，同类以先登记的为准；列不同记冲突。"""
    root = Path(root)
    directives = table_profile.load_directives(root)
    tables: dict[str, dict] = {}
    conflicts, unread = [], []
    for rel in table_profile.registered_table_files(root):
        path = root / rel
        if not path.is_file() or not table_profile.within_workspace(root, path):
            continue
        try:
            headers = table_profile.read_tables(path, directives.get(rel))
        except table_profile.ExcelReaderMissing:
            continue
        except ValueError as error:  # Sheet 范围要在资料区重新确认
            unread.append({"file": rel, "reason": str(error)})
            continue
        if not headers:
            continue
        sheets = _sheet_rows(root, path)
        facts = _source_facts(path) if rel.lower().endswith(table_profile.DATASOURCE_SUFFIX) else {}
        for name, columns in headers.items():
            table = _table_info(name, columns, rel, sheets.get(name) or [], facts)
            key = name.lower()
            current = tables.get(key)
            if current is None:
                tables[key] = table
                continue
            kept, dropped = current, table
            if table["kind"] == "datasource" and current["kind"] != "datasource":
                kept, dropped = table, current
                tables[key] = table
            if [c.lower() for c in kept["columns"]] != [c.lower() for c in dropped["columns"]]:
                conflicts.append({"table": kept["name"], "kept": kept["source"], "dropped": dropped["source"],
                                  "message": f"表「{kept['name']}」在「{Path(kept['source']).name}」和"
                                             f"「{Path(dropped['source']).name}」里的列不同，按前者"})
    return {"tables": list(tables.values()), "conflicts": conflicts, "unread": unread,
            "missing_text": table_profile.missing_text_versions(root)}


def load_tables(root: Path) -> list[dict]:
    """Sheet 范围内的全部表（数据表资料 + 数据源），字段见 scan_tables。"""
    return scan_tables(root)["tables"]


# ---------------------------------------------------------------------------
# 对象绑定
# ---------------------------------------------------------------------------


def declared_source(text: str) -> tuple[str, list[str], bool]:
    """对象文档「# 数据来源」首行 → (声明的表名, 首行里反引号标出的名字, 是否写了「无」)。同 package_mapping。"""
    sections = dict(mm.split_sections(text))
    body = re.sub(r"\{[^{}]*\}", " ", sections.get("数据来源", ""), flags=re.S)
    for line in body.split("\n"):
        candidate = line.strip().lstrip("-*").strip()
        if not candidate or candidate.startswith(("|", ">", "{")):
            continue
        if candidate.lower() in _EMPTY_MARKERS or _NONE_WITH_NOTE.match(candidate):
            return "", [], True
        quoted = _QUOTED.findall(candidate)
        if quoted == [candidate.strip("`")]:
            return quoted[0].strip(), [], False
        return candidate, [name.strip() for name in quoted if name.strip()], False
    return "", [], False


def _attributes(text: str) -> list[dict]:
    sections = dict(mm.split_sections(text))
    body = sections.get("对象属性清单") or sections.get("字段") or ""
    found = []
    for row in mm.table_rows(body):
        english = (row.get("英文名称") or "").strip()
        rule = row.get("属性规则") or ""
        found.append({"name": (row.get("中文名称") or "").strip() or english,
                      "english": "" if english in ("无", "-", "—") else english,
                      "tagged": any(marker in rule for marker in TAG_MARKERS),
                      "primary": (row.get("主键") or "").strip() == "是"})
    return found


def bound_objects(root: Path, table_names=None) -> dict[str, dict]:
    """ontology/object/*.md → {文件名: {file, declared, none, table, attributes}}。

    table 是绑定到的表名（大小写不敏感对上 table_names；首行写成说明句时取句中反引号标出的第一个现有表名）；
    没写、写了「无」或对不上时为空。不传 table_names 时 table 就是声明的原文。"""
    folder = Path(root) / OBJECT_DIR
    by_lower = None if table_names is None else {str(name).lower(): str(name) for name in table_names}
    found = {}
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        if path.name.lower() == "index.md" or path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        declared, mentions, none = declared_source(text)
        if by_lower is None:
            table = declared
        else:
            table = by_lower.get(declared.lower(), "") if declared else ""
            if not table:
                table = next((by_lower[m.lower()] for m in mentions if m.lower() in by_lower), "")
        found[path.stem] = {"file": (OBJECT_DIR / path.name).as_posix(), "declared": declared, "none": none,
                            "table": table, "attributes": _attributes(text)}
    return found


# ---------------------------------------------------------------------------
# 一一对应检查（schema 模式）
# ---------------------------------------------------------------------------


def _listed(items: list[str], limit: int = 10) -> str:
    return "、".join(items[:limit]) + ("…" if len(items) > limit else "")


def schema_correspondence(root: Path, tables: dict | None = None, missing_text: list | None = None) -> list[dict]:
    """schema 模式的硬检查：表 ↔ 对象、列 ↔ 属性一一对应。返回问题 [{kind, file, table, object, items, message}]。

    kind：table_unbound 表没有对象 / object_unbound 对象没有表 / column_missing 列没有属性 /
    attribute_untagged 属性没有列也没带标签 / table_shared 一张表被多个对象绑定 / unread 表没读全。
    tables 是 {表名: [列]}（检查器已读好的那份）；不传时按 scan_tables 读。带标签的属性不算列的属性。"""
    problems = []
    if tables is None:
        scan = scan_tables(root)
        tables = {table["name"]: table["columns"] for table in scan["tables"]}
        missing_text = scan["missing_text"]
        pending = [item["file"] for item in scan["unread"]]
    else:
        pending = []
    pending += list(missing_text or [])
    if pending:
        names = [Path(rel).name for rel in pending]
        return [{"kind": "unread", "file": "object", "table": "", "object": "", "items": names,
                 "message": f"数据表没读全（{_listed(names, 5)}：还没转成文本或 Sheet 范围要在资料区重新确认），"
                            "这次核对不了表和对象是否一一对应"}]
    objects = bound_objects(root, list(tables))
    by_table: dict[str, list[str]] = {}
    for stem, info in objects.items():
        if info["table"]:
            by_table.setdefault(info["table"], []).append(stem)
    for name in tables:
        if name not in by_table:
            problems.append({"kind": "table_unbound", "file": "object", "table": name, "object": "", "items": [],
                             "message": f"表「{name}」没有对应的对象：运行 schema_reconcile.py generate 补上"})
    for name, stems in by_table.items():
        if len(stems) > 1:
            problems.append({"kind": "table_shared", "file": "object", "table": name, "object": "", "items": stems,
                             "message": f"表「{name}」被 {len(stems)} 个对象绑定：{_listed(stems)}；一张表只对应一个对象"})
    for stem, info in objects.items():
        file = info["file"].removeprefix("ontology/")
        if not info["table"]:
            stated = "写的是「无」" if info["none"] else (f"写的「{info['declared'][:40]}」对不上任何表"
                                                     if info["declared"] else "没有写表名")
            problems.append({"kind": "object_unbound", "file": file, "table": "", "object": stem, "items": [],
                             "message": f"「# 数据来源」{stated}：每个对象对应一张表；操作算出来的结果写进操作的「输出」，"
                                        "不建对象"})
            continue
        table = info["table"]
        stored = {attr["english"].lower() for attr in info["attributes"] if attr["english"] and not attr["tagged"]}
        columns = {column.lower(): column for column in tables[table]}
        missing = [column for key, column in columns.items() if key not in stored]
        if missing:
            problems.append({"kind": "column_missing", "file": file, "table": table, "object": stem, "items": missing,
                             "message": f"表「{table}」的 {len(missing)} 列没有对应的属性：{_listed(missing)}；"
                                        "每一列都要有属性，英文名称等于列名"})
        extra = [attr["english"] or attr["name"] for attr in info["attributes"]
                 if not attr["tagged"] and attr["english"].lower() not in columns]
        if extra:
            problems.append({"kind": "attribute_untagged", "file": file, "table": table, "object": stem, "items": extra,
                             "message": f"{len(extra)} 个属性在表「{table}」里没有同名列：{_listed(extra)}；"
                                        "算出来的写「派生：由 [[操作名]] 写入」，取自文档的写「非库字段」"})
    return problems


# ---------------------------------------------------------------------------
# 生成对象骨架（schema 模式）
# ---------------------------------------------------------------------------


def _cell(text: str) -> str:
    """写进表格单元格或占位里的文字：去掉换行、竖线和花括号。"""
    return re.sub(r"[\r\n|{}]+", " ", str(text or "")).strip()


def _usable_name(name: str) -> bool:
    return bool(name) and mm.key_problem(name) is None and mm.encode_filename(name) == name


def _taken_names(root: Path) -> set[str]:
    """本体里已有的条目名（各类目录的文件名，小写）：对象文件名不能和它们重名。"""
    taken = set()
    for kind in _ENTITY_DIRS:
        folder = Path(root) / "ontology" / kind
        if folder.is_dir():
            taken.update(path.stem.lower() for path in folder.rglob("*.md") if path.name.lower() != "index.md")
    return taken


def _object_name(comment: str) -> str:
    """表注释当对象名时去掉末尾的「表」：对象是业务事物（订单），不是表（订单表）。"""
    name = comment.strip()
    return name[:-1] if len(name) > 1 and name.endswith("表") else name


def _assign_names(tables: list[dict], taken: set[str]) -> tuple[dict, list]:
    """{表名: 对象名}：表注释（去掉末尾「表」；合法、各表之间不重复、不和已有条目重名）优先，否则用表名；都不行记冲突。"""
    comments: dict[str, int] = {}
    for table in tables:
        candidate = _object_name(table["comment"])
        if _usable_name(candidate):
            comments[candidate.lower()] = comments.get(candidate.lower(), 0) + 1
    names, conflicts = {}, []
    for table in tables:
        options = []
        candidate = _object_name(table["comment"])
        if _usable_name(candidate) and comments[candidate.lower()] == 1:
            options.append(candidate)
        options.append(table["name"])
        chosen = next((option for option in options if _usable_name(option) and option.lower() not in taken), "")
        if not chosen:
            conflicts.append({"table": table["name"], "message": f"表「{table['name']}」的对象名和已有条目重名，"
                                                                  "或表名不能当文件名，没有生成"})
            continue
        taken.add(chosen.lower())
        names[table["name"]] = chosen
    return names, conflicts


def render_object(table: dict, object_names: dict[str, str]) -> tuple[str, list]:
    """表 → 对象文档骨架；object_names 是 {表名（小写）: 对象名}，用来写外键的关联对象行。
    返回 (正文, 没写成关系行的外键)。"""
    comment = _cell(table["comment"])
    lines = ["# 对象描述", f"{{待填写：表注释「{comment}」}}" if comment else PLACEHOLDER, "",
             "# 对象别名", table["name"], "",
             "# 英文名称", table["name"], "",
             "# 数据来源", table["name"], "",
             "# 查询边界", QUERY_SCOPE, "",
             "# 对象属性清单",
             "| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    keys = {column.lower() for column in table["primary_key"]}
    for column in table["columns"]:
        note = _cell(table["column_comments"].get(column, ""))
        description = f"{{待填写：列注释「{note}」}}" if note else PLACEHOLDER
        rule = table["rules"].get(column) or "无"
        lines.append(f"| {PLACEHOLDER} | {column} | {description} | {'是' if column.lower() in keys else '否'} "
                     f"| {table['types'].get(column) or '字符串'} | {PLACEHOLDER} | {rule.replace('|', '/')} |")
    relations, skipped = [], []
    for key in table["foreign_keys"]:
        target = object_names.get(key["ref_table"].lower())
        if len(key["columns"]) != 1 or len(key["ref_columns"]) != 1 or not target:
            skipped.append({"table": table["name"], "columns": key["columns"], "ref_table": key["ref_table"],
                            "reason": "多列外键" if target else "引用的表不在 Sheet 范围内"})
            continue
        end = "当前对象" if key["ref_table"].lower() == table["name"].lower() else f"[[{target}]]"
        relations.append(f"- 当前对象 → {{待填写：关系名}}（{key['columns'][0]} → {key['ref_columns'][0]}） → {end}")
    lines += ["", "# 关联对象", *(relations or ["无"])]
    return "\n".join(lines) + "\n", skipped


def generate(root: Path) -> tuple[dict, int]:
    """schema 模式：给还没有对象的表生成对象文档骨架。返回 (摘要, 退出码)。"""
    root = Path(root)
    mode = project_mode(root)
    if mode["mode"] != "schema":
        return {"status": "not_schema_mode", "mode": mode,
                "message": "对象来源是「业务资料」：对象从业务资料提取，不按表生成"}, 2
    scan = scan_tables(root)
    tables = scan["tables"]
    if scan["unread"]:
        return {"status": "selection_invalid", "unread": scan["unread"],
                "message": "Sheet 范围需要在资料区重新确认：" + "；".join(
                    f"{Path(item['file']).name}：{item['reason']}" for item in scan["unread"][:5])}, 2
    if len(tables) > MAX_TABLES:
        return {"status": "too_many_tables", "tables": len(tables),
                "message": f"数据表有 {len(tables)} 张，超过 {MAX_TABLES} 张：到资料区缩小 Sheet 范围"}, 2
    if not tables:
        pending = [Path(rel).name for rel in scan["missing_text"]]
        message = (f"数据表还没转成文本：{_listed(pending, 5)}，稍后再试" if pending
                   else "还没有数据表：先上传数据表或接入数据源")
        return {"status": "no_tables", "missing_text": scan["missing_text"], "message": message}, 3
    objects = bound_objects(root, [table["name"] for table in tables])
    bound = {}
    for stem, info in objects.items():
        if info["table"]:
            bound.setdefault(info["table"].lower(), stem)
    todo = [table for table in tables if table["name"].lower() not in bound]
    names, conflicts = _assign_names(todo, _taken_names(root))
    object_names = dict(bound)
    object_names.update({table.lower(): name for table, name in names.items()})
    folder = root / OBJECT_DIR
    created, skipped_relations, no_key = [], [], []
    for table in todo:
        name = names.get(table["name"])
        if not name:
            continue
        text, skipped = render_object(table, object_names)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{mm.encode_filename(name)}.md"
        if target.exists():  # 名字已按现有文件避开，这里只防同一时刻别的写入
            conflicts.append({"table": table["name"], "message": f"「{target.name}」已存在，没有覆盖"})
            continue
        target.write_text(text, encoding="utf-8")
        created.append({"file": (OBJECT_DIR / target.name).as_posix(), "table": table["name"]})
        skipped_relations += skipped
        if not table["primary_key"]:
            no_key.append(name)
    summary = {
        "status": "ok", "tables": len(tables), "created": created,
        "skipped": [{"table": table["name"], "object": bound[table["name"].lower()]}
                    for table in tables if table["name"].lower() in bound],
        "conflicts": scan["conflicts"] + conflicts,
    }
    if no_key:
        summary["no_primary_key"] = no_key
    if skipped_relations:
        summary["skipped_relations"] = skipped_relations
    if scan["missing_text"]:
        summary["missing_text"] = scan["missing_text"]
    return summary, 0


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    root = Path.cwd()
    if command == "mode":
        _say(json.dumps(project_mode(root), ensure_ascii=False))
        return 0
    if command == "generate":
        summary, code = generate(root)
        _say(json.dumps(summary, ensure_ascii=False))
        return code
    _say(__doc__ or "", sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
