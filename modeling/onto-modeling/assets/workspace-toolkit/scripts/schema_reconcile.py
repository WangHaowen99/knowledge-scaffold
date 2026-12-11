#!/usr/bin/env python3
"""数据表与本体的对应：项目的对象来源、表清单、对象绑定，以及 schema 模式下的对象生成与一一对应检查。

表 = schema 资料 Sheet 范围内的一张表：数据表资料（Excel、CSV）里的一个 Sheet，或数据源里的一张表（ADR-0104）。
同名表两边都有时以数据源为准（它带类型、主键、外键），两边列不同记一条冲突。读法与 table_profile 同一份。
绑定 = 对象「# 数据来源」首行写了这张表（与后端 package_mapping 同口径：大小写不敏感，「无」表示不绑）。

项目模式（设计 schema-modes 第 1、8 节）：先看环境变量 ONTO_SCHEMA_MODE（schema / free / legacy，后端跑检查时用它
覆盖），再看主线目录的项目元数据 `.onto-web.json` 的 schema_mode（有这个文件就以它为准），再读后端写给助手副本的
`.onto/run/flow-state.json` 里的 context.schema_mode；都没有就是旧项目
（{"mode": "free", "explicit": false}）。只用标准库，后端按路径加载同一份。

用法（工作区根目录执行）：
  python3 .claude/scripts/schema_reconcile.py mode
      # 打印 {"mode": "schema"|"free", "explicit": true|false}
  python3 .claude/scripts/schema_reconcile.py generate
      # schema 模式：给每张还没有对象的表生成对象文档骨架（ontology/object/），已有对象不动；
      # stdout 是摘要 JSON（created、skipped、conflicts 等）
  python3 .claude/scripts/schema_reconcile.py scan [--category C] [--reason R]
      # 打印对照结果 JSON（不写文件）；--category / --reason 只筛 items，counts 照旧是全部
  python3 .claude/scripts/schema_reconcile.py report
      # 对照并写 reports/schema-reconcile.json 与 .md；stdout {"status", "fingerprint", "counts", "files"}
  python3 .claude/scripts/schema_reconcile.py decide --id <id> --value technical|ignored|suggest_add|none [...]
  python3 .claude/scripts/schema_reconcile.py decide --json '[{"id": "...", "value": "technical"}]' [--by user]
      # 给「表里多出」的项下决定（none 撤销），默认记为助手定的；写完重新 report
  python3 .claude/scripts/schema_reconcile.py mention --json '[{"kind": "object", "name": "...", "evidence": "..."}]'
      # 记下资料里提到、表里没有的对象或属性（属性带 "object"；带 "remove": true 删掉）；写完重新 report
  python3 .claude/scripts/schema_reconcile.py bind --object <对象> --table <表>               # 对象 → 表
  python3 .claude/scripts/schema_reconcile.py bind --object <对象> --attribute <属性> --column <列>  # 属性 → 列（改英文名称）
  python3 .claude/scripts/schema_reconcile.py bind --table <表> --create [--name <对象名>]   # 从表新建对象
  python3 .claude/scripts/schema_reconcile.py bind --object <对象> --column <列> --create    # 新建属性
  python3 .claude/scripts/schema_reconcile.py bind --json '[{"action": "bind_object", ...}]'  # 多项一起（见 apply_binding）
      # stdout {"status", "applied", "unmatched", "counts", ...}：unmatched 是改名后没改的引用（脚本等），要逐条看；写完重新 report

退出码：0 成功；2 不是 schema 模式、表超过上限、Sheet 范围要在资料区重新确认，或参数、决定、绑定不合法
（stdout {"status": "error", "item", "message"}，写明哪一项、错在哪）；3 还没有任何数据表（generate）。
"""

from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

# 后端按路径加载时同目录的脚本也要能 import（同 ontology_checker）
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.append(str(Path(__file__).resolve().parent))
import field_semantics  # noqa: E402
import onto_metamodel as mm  # noqa: E402
import table_profile  # noqa: E402

MODE_ENV = "ONTO_SCHEMA_MODE"
FLOW_STATE_FILE = Path(".onto") / "run" / "flow-state.json"
META_FILE = Path(".onto-web.json")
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
    # 主线目录有项目元数据（助手副本里没有）：以它为准，缺字段就是旧项目
    try:
        meta = json.loads((Path(root) / META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = None
    if isinstance(meta, dict):
        value = meta.get("schema_mode")
        return {"mode": value, "explicit": True} if value in ("schema", "free") else {"mode": "free", "explicit": False}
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
    return _sample_evidence(column) or "字符串"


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


def _sample_evidence(column: dict | None) -> str:
    """样本给出的类型证据：类型说明行或取值推断；没有取值、混合时为空（不当证据）。"""
    column = column or {}
    declared, problem = field_semantics.parse_declared_type(column.get("source_type") or "")
    if declared in _TYPE_SET and not problem:
        return declared
    inferred = column.get("inferred") or ""
    return inferred if inferred in _TYPE_SET else ""


def _candidate_keys(name: str, columns: list[str], meta: dict, facts: dict, unique: list[str]) -> list[list[str]]:
    by_lower = {column.lower(): column for column in columns}
    keys = []

    def add(cols):
        found = [by_lower[str(c).lower()] for c in cols or [] if str(c).lower() in by_lower]
        if found and len(found) == len(cols) and found not in keys:
            keys.append(found)

    for item in facts.get("primary_keys") or []:
        if isinstance(item, dict) and _same(item.get("table"), name):
            add(item.get("columns"))
    add([column for column in columns if (meta.get(column) or {}).get("key") == "pk"])
    for item in facts.get("unique") or []:
        if isinstance(item, dict) and _same(item.get("table"), name):
            add(item.get("columns"))
    for column in unique:
        add([column])
    return keys


_MASKED_VALUE = "«已遮蔽»"
VALUE_LIMIT = 50


def _sample_values(columns: list[str], header: list[str], data: list, meta: dict) -> dict:
    """{列: 样本里出现过的取值（去重排序，最多 VALUE_LIMIT + 1 个）}：遮蔽的列、遮蔽占位不取。"""
    found = {}
    for column in columns:
        if column not in header or (meta.get(column) or {}).get("masked"):
            continue
        index = header.index(column)
        values = {_clean(row[index]) for row in data if index < len(row)} - {"", _MASKED_VALUE}
        if values:
            found[column] = sorted(values)[:VALUE_LIMIT + 1]
    return found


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
    types, rules, comments, evidence, codes = {}, {}, {}, {}, {}
    for column in columns:
        kind, values = sql_type((meta.get(column) or {}).get("type") or "")
        # 遮蔽过的样本（分桶、哈希、***）不是取值证据
        sample = "" if (meta.get(column) or {}).get("masked") else _sample_evidence(stats.get(column))
        evidence[column] = [item for item in (kind, sample) if item]
        kind = kind or _sample_type(stats.get(column))
        types[column] = kind
        if values:
            codes[column] = list(values)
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
    primary_key = _primary_key(name, columns, meta, facts, unique, bool(data))
    for item in facts.get("values") or []:
        column = item.get("column") if isinstance(item, dict) and _same(item.get("table"), name) else None
        if column in meta and item.get("values"):
            codes.setdefault(column, [str(value) for value in item["values"]])
    return {
        "name": name, "columns": list(columns), "source": rel, "kind": "datasource" if is_source else "sheet",
        "types": types, "primary_key": primary_key,
        "foreign_keys": foreign_keys, "comment": _clean(meta_table.get("comment")).split("\n")[0],
        "column_comments": comments, "rules": rules,
        # 对照用：候选键（声明的主键、唯一约束、样本里唯一的列；只凭列名猜的主键不算）、类型证据（数据源类型、
        # 样本推断）、码值（数据源枚举与码值事实）、样本取值（遮蔽的列不取）
        "keys": _candidate_keys(name, columns, meta, facts, unique),
        "type_evidence": evidence, "codes": codes,
        "values": _sample_values(columns, header, data, meta),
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
        dictionaries = table_profile.table_sources.read_dictionary_fields(path)
        facts = _source_facts(path) if rel.lower().endswith(table_profile.DATASOURCE_SUFFIX) else {}
        for name, columns in headers.items():
            dictionary = dictionaries.get(name)
            table = _table_info(name, columns, rel, [] if dictionary is not None else sheets.get(name) or [], facts)
            if dictionary is not None:
                table["column_names"] = {item["key"]: item["name"] for item in dictionary}
                table["primary_key"] = [item["key"] for item in dictionary
                                        if item.get("primary", "").lower() in {"是", "true", "yes", "y", "1"}]
                table["keys"] = [table["primary_key"]] if table["primary_key"] else []
                for item in dictionary:
                    column = item["key"]
                    kind, problem = field_semantics.parse_declared_type(item["type"])
                    table["types"][column] = kind if kind and not problem else "字符串"
                    table["type_evidence"][column] = [kind] if kind and not problem else []
                    if item.get("description"):
                        table["column_comments"][column] = item["description"]
                    if item.get("required", "").lower() in {"是", "true", "yes", "y", "1"}:
                        table["rules"][column] = "必填"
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


# 属性表的列名写法（同 package_mapping._HEADER_ALIASES：发布包的 `# 字段` 段和工作区模板两种都认）
_HEADER_ALIASES = {
    "key": ("英文名称", "字段 key", "字段key", "field key", "key"),
    "cn": ("中文名称", "中文名", "字段名称"),
    "desc": ("描述", "说明", "业务说明"),
    "primary": ("主键",),
    "type": ("类型",),
    "alias": ("属性别名", "别名"),
    "rule": ("属性规则",),
}
_PRIMARY_MARKERS = ("是", "true", "yes", "Y")


def _header_kind(header: str) -> str:
    normalized = header.replace(" ", "").lower()
    for kind, names in _HEADER_ALIASES.items():
        if normalized in (name.replace(" ", "").lower() for name in names):
            return kind
    return ""


def _empty_cell(value: str) -> bool:
    text = (value or "").strip()
    return text.lower() in _EMPTY_MARKERS or text.startswith("{")


def _fields_body(text: str) -> str:
    sections = dict(mm.split_sections(text))
    return sections.get("对象属性清单") or sections.get("字段") or ""


def _attributes(text: str) -> list[dict]:
    """属性表 → [{name, cn, english, type, rule, tagged, primary}]。英文名称是空、「无」或占位时 english 为空。"""
    found = []
    for row in mm.table_rows(_fields_body(text)):
        cells = {}
        for header, value in row.items():
            kind = _header_kind(header)
            if kind and kind not in cells:
                cells[kind] = (value or "").strip()
        english = "" if _empty_cell(cells.get("key", "")) else cells.get("key", "")
        cn = "" if _empty_cell(cells.get("cn", "")) else cells.get("cn", "")
        rule = cells.get("rule", "")
        found.append({"name": cn or english, "cn": cn, "english": english, "type": cells.get("type", ""),
                      "rule": "" if _empty_cell(rule) else rule,
                      "tagged": any(marker in rule for marker in TAG_MARKERS),
                      "primary": cells.get("primary", "") in _PRIMARY_MARKERS})
    return found


def bound_objects(root: Path, table_names=None, *, object_texts: dict[str, str] | None = None) -> dict[str, dict]:
    """ontology/object/*.md → {文件名: {file, declared, none, table, attributes}}。

    table 是绑定到的表名（大小写不敏感对上 table_names；首行写成说明句时取句中反引号标出的第一个现有表名）；
    没写、写了「无」或对不上时为空。不传 table_names 时 table 就是声明的原文。
    object_texts 按对象文件名（不含扩展名）覆盖待检查的正文，用于不写工作区的草稿校验。"""
    folder = Path(root) / OBJECT_DIR
    by_lower = None if table_names is None else {str(name).lower(): str(name) for name in table_names}
    object_texts = object_texts or {}
    found = {}
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        if path.name.lower() == "index.md" or path.is_symlink() or not path.is_file():
            continue
        try:
            text = object_texts[path.stem] if path.stem in object_texts else path.read_text(encoding="utf-8")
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


def schema_correspondence(root: Path, tables: dict | None = None, missing_text: list | None = None, *,
                          object_texts: dict[str, str] | None = None) -> list[dict]:
    """schema 模式的硬检查：表 ↔ 对象、列 ↔ 属性一一对应。返回问题 [{kind, file, table, object, items, message}]。

    kind：table_unbound 表没有对象 / object_unbound 对象没有表 / column_missing 列没有属性 /
    attribute_untagged 属性没有列也没带标签 / table_shared 一张表被多个对象绑定 / unread 表没读全。
    tables 是 {表名: [列]}（检查器已读好的那份）；不传时按 scan_tables 读。带标签的属性不算列的属性。
    object_texts 同 bound_objects：在内存里覆盖草稿，使用与全量检查相同的一一对应规则。"""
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
    objects = bound_objects(root, list(tables), object_texts=object_texts)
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


def check_object_draft(root: Path, stem: str, content: str) -> list[str]:
    """和规则检查器用同一口径读表，只报告待保存对象及其绑定的问题。"""
    problems = schema_correspondence(
        root, table_profile.table_headers(root), table_profile.missing_text_versions(root),
        object_texts={stem: content},
    )
    messages = []
    for problem in problems:
        direct = problem['object'] == stem or problem['kind'] == 'unread'
        shared = problem['kind'] == 'table_shared' and stem in problem['items']
        if direct or shared:
            messages.append(problem['message'])
    return messages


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
        label = _cell((table.get("column_names") or {}).get(column)) or PLACEHOLDER
        lines.append(f"| {label} | {column} | {description} | {'是' if column.lower() in keys else '否'} "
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


# ---------------------------------------------------------------------------
# 对照（设计 schema-modes 第 3～5 节，附录「第二批共用契约」）
# ---------------------------------------------------------------------------

RESULT_FILE = Path("reports") / "schema-reconcile.json"
REPORT_FILE = Path("reports") / "schema-reconcile.md"
DECISIONS_FILE = Path("reports") / "schema-decisions.json"
RESULT_VERSION = 1
# 判定规则改了就升：旧结果的指纹跟着作废，对照这一步要重做
ENGINE_VERSION = 1
CATEGORIES = ("bound", "table_extra", "ontology_extra", "mismatch")
CATEGORY_TITLES = {"bound": "已绑定", "table_extra": "表里多出", "ontology_extra": "本体多出", "mismatch": "对不上"}
REASON_LABELS = {
    "pending": "待判断", "suggest_add": "建议补进本体", "technical": "技术字段", "ignored": "不需要",
    "missing_data": "缺数据", "elsewhere": "可能在别处", "extension": "扩展",
    "type": "类型不符", "value": "取值不符", "multi_table": "跨表", "shared_table": "一表多对象", "primary_key": "主键不一致",
    "": "已绑定",
}
USER_VALUES = ("technical", "ignored")
# 助手拿不准、想留给用户看的，可以写成「建议补进本体」
ASSISTANT_VALUES = USER_VALUES + ("suggest_add",)
MIN_INFERRED_COLUMNS = 2  # 同 package_mapping：没写数据来源时至少 2 列同名才推断绑定
CANDIDATE_MIN = 0.5
NAME_SIMILAR = 0.75
HIGH_CONFIDENCE = 0.8
MAX_CANDIDATES = 3
ISSUE_LIMIT = 50

# 技术字段、技术表的名字规则（小写整名匹配）：只用来先提示 technical，用户和助手可以改判。要认更多写法往这里加
TECHNICAL_COLUMNS = tuple(map(re.compile, (
    '(?:create[d]?|update[d]?|modif(?:y|ied)|delete[d]?|insert(?:ed)?|last_modified)_(?:at|time|date|by|user|ts)',
    'gmt_(?:create|modified)',
    'is_deleted|deleted|del_flag|delete_flag',
    '(?:row_|record_)?version|revision',
    '(?:etl|sync)_\\w+',
)))
TECHNICAL_TABLES = tuple(map(re.compile, (
    '(?:etl|sync|tmp|temp|bak|backup)_\\w+',
    '\\w+_(?:bak|backup|tmp|temp|copy|\\d{6,8})',
    'flyway_schema_history|schema_migrations|alembic_version|django_migrations|databasechangelog(?:lock)?',
)))

# 属性类型 → 能接受的列类型（列的数据源类型或样本推断有一个在里面就算兼容）；字符串、对象引用不核对
_COMPATIBLE = {
    "整数": {"整数", "布尔"}, "小数": {"整数", "小数"}, "数字": {"数字", "整数", "小数"},
    "布尔": {"布尔", "整数", "字符串", "枚举"}, "日期": {"日期", "字符串", "整数"},
    "枚举": {"枚举", "字符串", "整数", "布尔"},
}
_ENUM_RULE = re.compile(r"取值\s*[：:]\s*([^；;。\n]+)")
_WORD_BEFORE = r"(?<![A-Za-z0-9_一-鿿])"
_WORD_AFTER = r"(?![A-Za-z0-9_一-鿿])"
_ACCESSOR = r"\s*(?:\.|(?:中|里)?的)\s*`?"


class ReconcileError(ValueError):
    """输入不合法：消息写明哪一项、错在哪；item 是出错项的 id 或序号（从 1 起）。"""

    def __init__(self, message: str, item=None):
        super().__init__(message)
        self.item = item


def _digest(*parts) -> str:
    text = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _technical(name: str, patterns) -> bool:
    lower = str(name or "").lower()
    return any(pattern.fullmatch(lower) for pattern in patterns)


def _similar(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio()


def _top(candidates: list[dict]) -> list[dict]:
    kept = [item for item in candidates if item["score"] >= CANDIDATE_MIN]
    kept.sort(key=lambda item: (-item["score"], str(item.get("table") or item.get("object") or ""),
                                str(item.get("column") or item.get("attribute") or "")))
    return kept[:MAX_CANDIDATES]


def _first_line(body: str) -> str:
    for line in (body or "").split("\n"):
        text = line.strip().lstrip("-*").strip().strip("`")
        if text and not text.startswith(("|", ">", "{")):
            return text
    return ""


def _object_docs(root: Path) -> dict[str, dict]:
    """ontology/object/*.md → {文件名: {file, english, declared, mentions, none, attributes}}。"""
    folder = Path(root) / OBJECT_DIR
    found = {}
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        if path.name.lower() == "index.md" or path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        declared, mentions, none = declared_source(text)
        english = _first_line(dict(mm.split_sections(text)).get("英文名称", ""))
        found[path.stem] = {"file": (OBJECT_DIR / path.name).as_posix(), "english": english, "declared": declared,
                            "mentions": mentions, "none": none, "attributes": _attributes(text)}
    return found


def _match_table(keys: list[str], columns_of: dict[str, set], primary: list[str]) -> str:
    """属性英文名与各表列名的重合度 → 唯一最佳表名（同 package_mapping._match_table）：至少 2 列、并列第一不猜、
    声明了主键的对象只在含全部主键列的表里找。"""
    lowered = {key.lower() for key in keys}
    required = {key.lower() for key in primary}
    scores = sorted(((len(lowered & columns), name) for name, columns in columns_of.items() if required <= columns),
                    reverse=True)
    if not scores or scores[0][0] < MIN_INFERRED_COLUMNS:
        return ""
    if len(scores) > 1 and scores[1][0] == scores[0][0]:
        return ""
    return scores[0][1]


def resolve_bindings(objects: dict, tables: list[dict]) -> dict[str, dict]:
    """对象绑定到哪张表，与发布（package_mapping.resolve_object_tables）同口径：
    首行表名（不分大小写）→ 首行说明句里反引号标出的现有表名 → 没写数据来源时按列重合推断（写了「无」不推断）；
    绑上了但没有一个不带标签的属性对得上列时不算绑定。返回 {文件名: {table, how, note}}，how 为
    declared / mentioned / inferred，没绑上时 table 为空、note 写原因。"""
    columns_of = {table["name"]: {column.lower() for column in table["columns"]} for table in tables}
    by_lower = {name.lower(): name for name in columns_of}
    resolved = {}
    for stem, info in objects.items():
        attributes = info["attributes"]
        keys = [attr["english"] for attr in attributes if attr["english"]]
        table, how, note = "", "", "没写数据来源"
        if info["declared"]:
            table, how = by_lower.get(info["declared"].lower(), ""), "declared"
            if not table:
                table, how = next((by_lower[m.lower()] for m in info["mentions"] if m.lower() in by_lower), ""), "mentioned"
            note = "" if table else f"数据来源写的「{info['declared'][:40]}」对不上任何表"
        elif info["none"]:
            note = "数据来源写的是「无」"
        elif columns_of and attributes:
            primary = [attr["english"] for attr in attributes if attr["primary"] and attr["english"]]
            table, how = _match_table(keys, columns_of, primary), "inferred"
        if table and not any(attr["english"].lower() in columns_of[table]
                             for attr in attributes if attr["english"] and not attr["tagged"]):
            table, note = "", f"绑定的表「{table}」一列都对不上"
        resolved[stem] = {"table": table, "how": how if table else "", "note": "" if table else note}
    return resolved


def _operation_outputs(root: Path, stems) -> set[str]:
    """出现在操作「输出」（或「与object的关联」里「输出数据的对象」一行）里的对象（同检查器的中间态对象判定）。"""
    produced = set()
    for folder in ("operation", "logic"):
        base = Path(root) / "ontology" / folder
        for path in sorted(base.rglob("*.md")) if base.is_dir() else []:
            if path.name.lower() == "index.md" or not path.is_file():
                continue
            try:
                sections = dict(mm.split_sections(path.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError):
                continue
            associated = "\n".join(line for line in sections.get("与object的关联", "").splitlines()
                                   if line.strip().lstrip("-* ").startswith("输出数据的对象"))
            for link in mm.parse_links(sections.get("输出", "") + "\n" + associated):
                target = mm.resolve(link, stems)
                if target:
                    produced.add(target)
    return produced


def _item(kind: str, category: str, reason: str = "", *, table=None, column=None, obj=None, attribute=None,
          label: str = "", evidence: str = "", candidates=None, fp: str = "", item_id: str | None = None) -> dict:
    if item_id is None:
        item_id = {"table": f"table:{table}", "column": f"column:{table}.{column}", "object": f"object:{obj}",
                   "attribute": f"attribute:{obj}.{attribute}"}[kind]
    item = {"id": item_id, "kind": kind, "category": category, "reason": reason, "table": table, "column": column,
            "object": obj, "attribute": attribute, "label": label, "evidence": evidence,
            "candidates": list(candidates or []), "decision": None, "_fp": fp}
    if kind == "attribute" and obj:  # 属性所属对象的名字，前端按它分组
        item["object_label"] = obj
    return item


def _pair_score(attr: dict, table: dict, column: str) -> float:
    """属性 ↔ 列的候选分：英文名相近（≥ NAME_SIMILAR）取相似度，列注释等于中文名 0.9。"""
    score = 0.0
    if attr["english"]:
        similar = _similar(attr["english"], column)
        score = similar if similar >= NAME_SIMILAR else 0.0
    if attr["cn"] and _clean(table["column_comments"].get(column)) == attr["cn"]:
        score = max(score, 0.9)
    return round(score, 2)


def _object_score(stem: str, info: dict, table: dict) -> float:
    """对象 ↔ 表的候选分：至少 2 列同名时取同名列占属性的比例，名字相近（对象名、英文名称对表名、表注释）取相似度。"""
    columns = {column.lower() for column in table["columns"]}
    keys = {attr["english"].lower() for attr in info["attributes"] if attr["english"]}
    overlap = len(keys & columns)
    ratio = overlap / len(keys) if keys and overlap >= MIN_INFERRED_COLUMNS else 0.0
    similar = max(_similar(info["english"], table["name"]), _similar(stem, table["name"]),
                  _similar(stem, _object_name(table["comment"])))
    return round(max(ratio, similar if similar >= NAME_SIMILAR else 0.0), 2)


def _type_problem(attr: dict, table: dict, column: str) -> str:
    declared, problem = field_semantics.parse_declared_type(attr["type"])
    allowed = _COMPATIBLE.get(declared) if declared and not problem else None
    evidence = list(dict.fromkeys(table["type_evidence"].get(column) or []))
    if allowed is None or not evidence or any(kind in allowed for kind in evidence):
        return ""
    return f"属性是「{declared}」，列是「{'/'.join(evidence)}」"


def _enum_values(rule: str) -> set[str]:
    """属性规则里「取值：A / B / C」的取值（小写）；「1=是」两边都算。不到两个取值时不算枚举。"""
    match = _ENUM_RULE.search(rule or "")
    if not match:
        return set()
    tokens = [token for token in re.split(r"\s*[/／、,，|]\s*", match.group(1)) if token.strip()]
    values = set()
    for token in tokens:
        token = re.sub(r"[（(][^）)]*[)）]", "", token)
        for part in re.split(r"\s*[=＝:：]\s*", token, maxsplit=1):
            part = part.strip(" `'\"“”‘’「」")
            if part:
                values.add(part.lower())
    return values if len(tokens) >= 2 else set()


def _value_problem(attr: dict, table: dict, column: str) -> str:
    allowed = _enum_values(attr["rule"])
    if not allowed:
        return ""
    seen = list(dict.fromkeys([*table["codes"].get(column, []), *table["values"].get(column, [])]))
    outside = [value for value in seen if value.strip().lower() not in allowed]
    return f"列里有取值以外的值：{_listed(outside, 3)}" if outside else ""


def _bound_object(stem: str, info: dict, table: dict, binding: dict, tables: list[dict], state: dict) -> list[dict]:
    """已绑定对象的对象项与属性项；state 收集表这一侧要用的：covered 对上了的列、tagged 带标签的同名列、
    missing 没对上列的属性（给多出的列找候选）。"""
    name = table["name"]
    columns = {column.lower(): column for column in table["columns"]}
    items = []
    primary = [attr["english"] for attr in info["attributes"] if attr["primary"] and attr["english"]]
    problem = ""
    if primary and table["keys"]:
        wanted = {key.lower() for key in primary}
        if not any(wanted == {column.lower() for column in key} for key in table["keys"]):
            problem = f"对象主键是 {'、'.join(primary)}，表的主键或唯一键是 {'、'.join(table['keys'][0])}"
    how = {"declared": "数据来源写的是这张表", "mentioned": "数据来源的说明里提到这张表",
           "inferred": "没写数据来源，按同名列对上"}[binding["how"]]
    items.append(_item("object", "mismatch" if problem else "bound", "primary_key" if problem else "",
                       table=name, obj=stem, label=stem, evidence=problem or how))
    unmatched = []
    for attr in info["attributes"]:
        english = attr["english"]
        column = columns.get(english.lower()) if english else None
        common = {"obj": stem, "attribute": english or attr["name"], "label": attr["name"] or english}
        if attr["tagged"]:
            if column:
                state["tagged"].setdefault(name, {})[column.lower()] = attr["name"] or english
            marker = next((marker for marker in TAG_MARKERS if marker in attr["rule"]), "派生").rstrip("：:")
            items.append(_item("attribute", "ontology_extra", "extension", evidence=f"带「{marker}」标签", **common))
        elif not column:
            unmatched.append(attr)
        else:
            state["covered"].setdefault(name, set()).add(column.lower())
            problem = _type_problem(attr, table, column)
            reason = "type" if problem else ""
            if not problem:
                problem = _value_problem(attr, table, column)
                reason = "value" if problem else ""
            items.append(_item("attribute", "mismatch" if problem else "bound", reason, table=name, column=column,
                               evidence=problem, **common))
    # 没对上列的属性在另一张表里有 2 列以上同名：一个对象要多张表（知识包格式不变，只能报出来）
    keyed = {attr["english"].lower(): attr for attr in unmatched
             if attr["english"] and not _technical(attr["english"], TECHNICAL_COLUMNS)}
    best = None
    for other in sorted(tables, key=lambda item: item["name"].lower()):
        hit = [column for column in other["columns"] if column.lower() in keyed and other["name"] != name]
        if len(hit) >= MIN_INFERRED_COLUMNS and (best is None or len(hit) > len(best[1])):
            best = (other, hit)
    crossing = set()
    if best:
        other, hit = best
        for column in hit:
            attr = keyed[column.lower()]
            crossing.add(id(attr))
            items.append(_item("attribute", "mismatch", "multi_table", table=other["name"], column=column, obj=stem,
                               attribute=attr["english"], label=attr["name"] or attr["english"],
                               evidence=f"不在表「{name}」里，表「{other['name']}」有 {len(hit)} 列对得上：{_listed(hit, 5)}",
                               candidates=[{"table": other["name"], "column": column, "score": 1.0}]))
    own = {attr["english"].lower() for attr in info["attributes"] if attr["english"] and not attr["tagged"]}
    for attr in unmatched:
        if id(attr) in crossing:
            continue
        found = [{"table": name, "column": column, "score": _pair_score(attr, table, column)}
                 for column in table["columns"] if column.lower() not in own]
        if attr["english"]:
            for other in tables:
                if other['name'] == name:
                    continue
                for column in other['columns']:
                    if column.lower() == attr['english'].lower():
                        found.append({'table': other['name'], 'column': column, 'score': 0.6})
        found = _top(found)
        evidence = f"表「{name}」里没有列 {attr['english']}" if attr["english"] else "属性没写英文名称"
        items.append(_item("attribute", "ontology_extra", "elsewhere" if found else "missing_data",
                           obj=stem, attribute=attr["english"] or attr["name"], label=attr["name"] or attr["english"],
                           evidence=evidence, candidates=found))
        state["missing"].setdefault(name, []).append((stem, attr))
    return items


def _table_items(table: dict, stems: list[str], objects: dict, unbound: list[str], state: dict) -> list[dict]:
    name = table["name"]
    if not stems:
        found = [{"object": stem, "attribute": None, "score": _object_score(stem, objects[stem], table)}
                 for stem in unbound]
        technical = _technical(name, TECHNICAL_TABLES)
        return [_item("table", "table_extra", "technical" if technical else "pending", table=name,
                      label=table["comment"] or name,
                      evidence="表名像技术表" if technical else "没有对象绑定这张表", candidates=_top(found),
                      fp=_digest("table", name.lower(), sorted(column.lower() for column in table["columns"])))]
    items = []
    if len(stems) > 1:
        items.append(_item("table", "mismatch", "shared_table", table=name, label=table["comment"] or name,
                           evidence=f"被 {len(stems)} 个对象绑定：{_listed(stems)}"))
    covered = state["covered"].get(name, set())
    tagged = state["tagged"].get(name, {})
    for column in table["columns"]:
        if column.lower() in covered:
            continue
        found = [{"object": stem, "attribute": attr["english"] or attr["name"], "score": _pair_score(attr, table, column)}
                 for stem, attr in state["missing"].get(name, [])]
        if column.lower() in tagged:
            reason, evidence = "ignored", f"同名属性「{tagged[column.lower()]}」带标签，不从表里读"
        elif _technical(column, TECHNICAL_COLUMNS):
            reason, evidence = "technical", "列名像技术字段"
        else:
            reason, evidence = "pending", f"「{_listed(stems, 3)}」没有对应的属性"
        items.append(_item("column", "table_extra", reason, table=name, column=column,
                           label=table["column_comments"].get(column) or column, evidence=evidence,
                           candidates=_top(found),
                           fp=_digest("column", name.lower(), column.lower(), table["types"].get(column, ""))))
    return items


def _mention_id(kind: str, name: str, obj: str) -> str:
    return f"mention:{obj}.{name}" if kind == "attribute" and obj else f"mention:{name}"


def _mention_items(mentions: list[dict], objects: dict, tables: list[dict]) -> list[dict]:
    """助手记下的「资料里提到、表里没有」：本体或表里已经有了的不再列。"""
    known = {stem.lower() for stem in objects} | {info["english"].lower() for info in objects.values() if info["english"]}
    known |= {table["name"].lower() for table in tables}
    known |= {_object_name(table["comment"]).lower() for table in tables if table["comment"]}
    items = []
    for mention in mentions:
        name, owner = mention["name"], mention.get("object") or ""
        if mention["kind"] == "object":
            if name.lower() in known:
                continue
            items.append(_item("object", "ontology_extra", "missing_data", obj=name, label=name,
                               evidence=mention.get("evidence", ""), item_id=mention["id"]))
            continue
        attrs = objects.get(owner, {}).get("attributes") or []
        if any(name == attr["cn"] or name.lower() == attr["english"].lower() for attr in attrs):
            continue
        items.append(_item("attribute", "ontology_extra", "missing_data", obj=owner or None, attribute=name, label=name,
                           evidence=mention.get("evidence", ""), item_id=mention["id"]))
    return items


def _classify(root: Path) -> tuple[dict, list[dict]]:
    """→ ({unread}, 带内部指纹 `_fp` 的全部项，已套用决定、排好序)。"""
    root = Path(root)
    found = scan_tables(root)
    tables = found["tables"]
    objects = _object_docs(root)
    store = _read_store(root)
    items: list[dict] = []
    if tables:  # 一张表都没有时无从对照，只列助手记下的
        resolved = resolve_bindings(objects, tables)
        produced = _operation_outputs(root, set(objects))
        by_name = {table["name"]: table for table in tables}
        state = {"covered": {}, "tagged": {}, "missing": {}}
        owners: dict[str, list[str]] = {}
        for stem, info in objects.items():
            table = resolved[stem]["table"]
            if table:
                owners.setdefault(table, []).append(stem)
                items += _bound_object(stem, info, by_name[table], resolved[stem], tables, state)
        # 出现在操作「输出」里的无表对象是中间态对象，由检查器报，不在这里
        unbound = [stem for stem in objects if not resolved[stem]["table"] and stem not in produced]
        for table in tables:
            items += _table_items(table, owners.get(table["name"], []), objects, unbound, state)
        for stem in unbound:
            candidates = _top([{"table": table["name"], "column": None, "score": _object_score(stem, objects[stem], table)}
                               for table in tables])
            items.append(_item("object", "ontology_extra", "elsewhere" if candidates else "missing_data", obj=stem,
                               label=stem, evidence=resolved[stem]["note"], candidates=candidates))
    items += _mention_items(store["mentions"], objects, tables)
    seen: dict[str, int] = {}
    for item in items:
        count = seen[item["id"]] = seen.get(item["id"], 0) + 1
        if count > 1:
            item["id"] = f"{item['id']}#{count}"
        decision = store["decisions"].get(item["id"])
        extra_decision = item['category'] == 'table_extra' and decision
        if (extra_decision and decision.get('fingerprint') == item['_fp'] and decision.get('value') in ASSISTANT_VALUES):
            item["reason"] = decision["value"]
            item["decision"] = {"value": decision["value"], "by": decision.get("by") or "user"}
    items.sort(key=lambda item: (CATEGORIES.index(item["category"]), item["id"]))
    unread = sorted({Path(entry["file"]).name for entry in found["unread"]} | {Path(rel).name for rel in found["missing_text"]})
    return {"unread": unread}, items


def _counts(items: list[dict]) -> dict:
    counts = {category: 0 for category in CATEGORIES}
    counts.update(missing_data=0, pending=0)
    for item in items:
        counts[item["category"]] += 1
        if item["reason"] in ("missing_data", "pending"):
            counts[item["reason"]] += 1
    return counts


def scan(root: Path, mode: dict | None = None) -> dict:
    """对照结果（契约「对照结果」）：四类、原因、候选、证据，套用指纹仍对得上的决定。不写文件，同输入同输出。
    mode 是对象来源 {"mode", "explicit"}（同 project_mode）；不传时按工作区读。
    契约之外多一个 `unread`：没读到的数据表资料（还没转成文本、Sheet 范围要重新确认），这些表不在对照里。"""
    mode = mode or project_mode(root)
    meta, items = _classify(root)
    public = [{key: value for key, value in item.items() if not key.startswith("_")} for item in items]
    return {"version": RESULT_VERSION, "mode": mode["mode"], "fingerprint": fingerprint(root, mode),
            "counts": _counts(public), "items": public, "unread": meta["unread"]}


def _source_digest(path: Path) -> bytes:
    """一份数据表资料里对照会读到的内容：CSV 取前 SAMPLE_LIMIT + 3 行，Excel 与数据源取文本版。"""
    digest = hashlib.sha256()
    try:
        if path.suffix.lower() == ".csv":
            with open(path, "rb") as handle:
                for index, line in enumerate(handle):
                    if index > SAMPLE_LIMIT + 3:
                        break
                    digest.update(line)
        else:
            text = table_profile.resource_text(path)
            digest.update(text.read_bytes() if text is not None else b"\0no-text")
    except OSError:
        digest.update(b"\0unreadable")
    return digest.digest()


def fingerprint(root: Path, mode: dict | None = None) -> str:
    """表与对象的指纹：对象来源、数据表资料（Sheet 范围与读到的内容）、对象文档的英文名称、数据来源与属性表
    （标签写在属性规则里，一并算上）。操作、决定、助手记下的不算：它们变了结果要重写，但对照不用重做。"""
    root = Path(root)
    digest = hashlib.sha256()

    def feed(*parts) -> None:
        digest.update(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8") + b"\n")

    mode = mode or project_mode(root)
    feed("engine", ENGINE_VERSION, {"mode": mode.get("mode"), "explicit": bool(mode.get("explicit"))})
    directives = table_profile.load_directives(root)
    directives = directives if isinstance(directives, dict) else {}
    for rel in sorted(table_profile.registered_table_files(root)):
        path = root / rel
        if not path.is_file() or not table_profile.within_workspace(root, path):
            continue
        feed("table", rel, directives.get(rel))
        digest.update(_source_digest(path))
    folder = root / OBJECT_DIR
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        if path.name.lower() == "index.md" or path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            feed("object", path.name, None)
            continue
        sections = dict(mm.split_sections(text))
        feed("object", path.name, sections.get("英文名称", ""), sections.get("数据来源", ""), _fields_body(text))
    return digest.hexdigest()[:16]


def is_current(root: Path, mode: dict | None = None) -> bool:
    """对照结果存在，且指纹等于当前指纹（结果没过时）。"""
    try:
        data = json.loads((Path(root) / RESULT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (isinstance(data, dict) and data.get("version") == RESULT_VERSION
            and data.get("fingerprint") == fingerprint(root, mode))


# ---- 写结果 ----


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _report_line(item: dict) -> str:
    left = f"{item['table']}.{item['column']}" if item["column"] else (item["table"] or "")
    right = item["object"] or ""
    if item["kind"] == "attribute":
        right = f"{right}.{item['label']}" if right else item["label"]
    text = f"- {REASON_LABELS[item['reason']]} `{item['id']}`：{' → '.join(part for part in (left, right) if part)}"
    if item["evidence"]:
        text += f"；{item['evidence']}"
    if item["candidates"]:
        text += "；候选 " + "、".join(
            f"{'.'.join(str(c[key]) for key in pair if c.get(key))}（{c['score']}）"
            for c in item["candidates"] for pair in [("table", "column") if "table" in c else ("object", "attribute")])
    if item["decision"]:
        text += "（用户定）" if item["decision"]["by"] == "user" else "（助手定）"
    return text


def render_report(result: dict) -> str:
    """给人和助手看的对照结果：按四类分节，每项一行；已绑定的只按对象列一行。"""
    counts = result["counts"]
    lines = ["# 数据表对照", "",
             f"已绑定 {counts['bound']} · 表里多出 {counts['table_extra']}（待判断 {counts['pending']}） · "
             f"本体多出 {counts['ontology_extra']}（缺数据 {counts['missing_data']}） · 对不上 {counts['mismatch']}"]
    if result.get("unread"):
        lines += ["", f"> 没读到的数据表资料：{_listed(result['unread'], 5)}"]
    order = list(REASON_LABELS)
    items = result["items"]
    for category in ("mismatch", "table_extra", "ontology_extra"):
        group = sorted((item for item in items if item["category"] == category),
                       key=lambda item: (order.index(item["reason"]), item["id"]))
        if group:
            lines += ["", f"## {CATEGORY_TITLES[category]}", *map(_report_line, group)]
    objects = [item for item in items if item["kind"] == "object" and item["table"] and item["category"] != "ontology_extra"]
    if objects:
        lines += ["", "## 已绑定"]
        for item in objects:
            bound = 0
            for other in items:
                if other['kind'] == 'attribute' and other['category'] == 'bound' and other['object'] == item['object']:
                    bound += 1
            lines.append(f"- {item['object']} ← {item['table']}（{bound} 个属性）")
    return "\n".join(lines) + "\n"


def write_report(root: Path, result: dict) -> list[str]:
    """写 reports/schema-reconcile.json 与 .md，返回两个相对路径。"""
    root = Path(root)
    _write_json(root / RESULT_FILE, result)
    (root / REPORT_FILE).write_text(render_report(result), encoding="utf-8")
    _record_execution(root, result)
    return [RESULT_FILE.as_posix(), REPORT_FILE.as_posix()]


def _record_execution(root: Path, result: dict) -> None:
    """A current report written during this execution can confirm a no-change refresh."""
    try:
        marker = json.loads((root / ".onto/run/exec.json").read_text(encoding="utf-8"))
        lock = json.loads((root / ".ontology-state/lock-reconcile-schema.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(marker, dict) or marker.get("node") != "core.reconcile":
        return
    if not isinstance(marker.get("exec_id"), str) or not marker["exec_id"]:
        return
    if not isinstance(lock, dict):
        return
    if lock.get("command") != "reconcile-schema" or lock.get("phase") != "reconcile":
        return
    _write_json(root / ".ontology-state/schema-reconcile-execution.json", {
        "version": 1, "exec_id": marker["exec_id"], "node": "core.reconcile",
        "checked_at": time.time(), "fingerprint": result.get("fingerprint"),
        "report_sha256": hashlib.sha256((root / RESULT_FILE).read_bytes()).hexdigest(),
    })


# ---- 决定与助手记下的 ----


def _read_store(root: Path) -> dict:
    """reports/schema-decisions.json → {version, decisions, mentions}；读不到或格式不对按空的。"""
    try:
        data = json.loads((Path(root) / DECISIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    decisions = data.get("decisions") if isinstance(data.get("decisions"), dict) else {}
    mentions = []
    for mention in data.get('mentions') or []:
        if not isinstance(mention, dict) or not mention.get('id'):
            continue
        if mention.get('kind') not in ('object', 'attribute'):
            continue
        if isinstance(mention.get('name'), str) and mention['name'].strip():
            mentions.append(mention)
    return {"version": 1, "decisions": {key: value for key, value in decisions.items() if isinstance(value, dict)},
            "mentions": mentions}


def _write_store(root: Path, store: dict) -> None:
    _write_json(Path(root) / DECISIONS_FILE, {
        "version": 1, "decisions": dict(sorted(store["decisions"].items())),
        "mentions": sorted(store["mentions"], key=lambda mention: mention["id"])})


def set_decisions(root: Path, items: list, by: str = "user") -> dict:
    """写用户决定（契约「用户决定」）：items 为 [{"id", "value": "technical"|"ignored"|None}]，None 撤销。
    只有「表里多出」的项能定；决定带这一项当前的指纹，表或列变了自动作废。by=assistant 时 value 还可以是
    suggest_add。全部校验通过才写，不合法抛 ReconcileError（ValueError），消息写明哪一项。返回 {decisions: 条数}。"""
    if by not in ("user", "assistant"):
        raise ReconcileError(f"by 只能是 user 或 assistant，收到 {by!r}")
    if not isinstance(items, list) or not items:
        raise ReconcileError("items 要是非空列表")
    allowed = USER_VALUES if by == "user" else ASSISTANT_VALUES
    _, current = _classify(root)
    by_id = {item["id"]: item for item in current}
    store = _read_store(root)
    decisions = dict(store["decisions"])
    for index, entry in enumerate(items, 1):
        item_id = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(item_id, str) or not item_id.strip():
            raise ReconcileError(f"第 {index} 项缺 id", item=index)
        value = entry.get("value")
        if value is None:
            if item_id not in decisions and item_id not in by_id:
                raise ReconcileError(f"对照结果里没有「{item_id}」", item=item_id)
            decisions.pop(item_id, None)
            continue
        if value not in allowed:
            raise ReconcileError(f"「{item_id}」的 value 只能是 {'、'.join(allowed)} 或 null，收到 {value!r}", item=item_id)
        target = by_id.get(item_id)
        if target is None:
            raise ReconcileError(f"对照结果里没有「{item_id}」", item=item_id)
        if target["category"] != "table_extra":
            raise ReconcileError(f"「{item_id}」是「{CATEGORY_TITLES[target['category']]}」，只有表里多出的项能标为"
                                 f"「{REASON_LABELS[value]}」", item=item_id)
        decisions[item_id] = {"value": value, "fingerprint": target["_fp"], "by": by}
    store["decisions"] = decisions
    _write_store(root, store)
    return {"decisions": len(decisions)}


def record_mentions(root: Path, mentions: list) -> dict:
    """记下提取对象时「资料里提到、表里没有」的对象或属性：[{"kind": "object"|"attribute", "name", "object", "evidence"}]，
    同一个（kind、object、name）再记就更新证据；带 "remove": true 删掉。存在 reports/schema-decisions.json 的 mentions，
    对照结果里是 `mention:` 项（本体多出 · 缺数据）。不合法抛 ReconcileError。返回 {mentions: 条数}。"""
    if not isinstance(mentions, list) or not mentions:
        raise ReconcileError("mentions 要是非空列表")
    store = _read_store(root)
    kept = {mention["id"]: mention for mention in store["mentions"]}
    for index, entry in enumerate(mentions, 1):
        if not isinstance(entry, dict):
            raise ReconcileError(f"第 {index} 项不是对象", item=index)
        kind, name = entry.get("kind"), entry.get("name")
        owner = entry.get("object") or ""
        evidence = entry.get("evidence") or ""
        if kind not in ("object", "attribute"):
            raise ReconcileError(f"第 {index} 项的 kind 只能是 object 或 attribute，收到 {kind!r}", item=index)
        if not isinstance(name, str) or not name.strip():
            raise ReconcileError(f"第 {index} 项缺 name", item=index)
        if not isinstance(owner, str) or (kind == "object" and owner):
            raise ReconcileError(f"第 {index} 项：object 只给属性写所属对象", item=index)
        if not isinstance(evidence, str) or (not evidence.strip() and not entry.get("remove")):
            raise ReconcileError(f"第 {index} 项缺 evidence（资料里哪里提到）", item=index)
        mention_id = _mention_id(kind, name.strip(), owner.strip())
        if entry.get("remove"):
            kept.pop(mention_id, None)
            continue
        kept[mention_id] = {"id": mention_id, "kind": kind, "name": name.strip(), "object": owner.strip(),
                            "evidence": evidence.strip()}
    store["mentions"] = list(kept.values())
    _write_store(root, store)
    return {"mentions": len(kept)}


# ---- 执行绑定 ----

_CELL_SPLIT = re.compile(r"(?<!\\)\|")


def _split_row(line: str) -> list[str]:
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [cell.strip() for cell in _CELL_SPLIT.split(body)]


def _join_row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def _fields_layout(lines: list[str]) -> tuple[int, list[str], list[int]] | None:
    """属性表：(表头行号, 各列种类, 数据行号)。「对象属性清单」优先，其次「字段」；没有表格时 None。"""
    for title in ("对象属性清单", "字段"):
        start = next((i for i, line in enumerate(lines) if re.fullmatch(rf"#+\s*{title}\s*[：:]?", line.strip())), -1)
        if start < 0:
            continue
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^#+\s", lines[i])), len(lines))
        rows = [i for i in range(start + 1, end) if lines[i].strip().startswith("|")]
        if len(rows) >= 2:
            return rows[0], [_header_kind(cell) for cell in _split_row(lines[rows[0]])], rows[2:]
    return None


def set_declared_source(text: str, table: str) -> str:
    """对象文档「# 数据来源」的声明行改成 table（同 package_mapping.set_declared_source）：原声明行是说明句时改成
    `>` 引用说明留在段内；没有该段时插在「# 英文名称」段之后，再没有则在「# 对象属性清单」之前或末尾。"""
    value = table.strip() or "无"
    lines = text.replace("\r\n", "\n").split("\n")
    heading = "# 数据来源"
    start = next((i for i, line in enumerate(lines) if line.strip() == heading), -1)
    if start < 0:
        after = next((i for i, line in enumerate(lines) if line.strip() == "# 英文名称"), -1)
        if after >= 0:
            at = next((i for i in range(after + 1, len(lines)) if re.match(r"^#\s+", lines[i])), len(lines))
        else:
            at = next((i for i, line in enumerate(lines) if line.strip() == "# 对象属性清单"), len(lines))
        head = lines[:at]
        while head and not head[-1].strip():
            head.pop()
        return "\n".join(head + ([""] if head else []) + [heading, value, ""] + lines[at:]).rstrip("\n") + "\n"
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^#\s+", lines[i])), len(lines))
    body = re.sub(r"\{[^{}]*\}", "", "\n".join(lines[start + 1:end]), flags=re.S).split("\n")
    for index, line in enumerate(body):
        candidate = line.strip().lstrip("-*").strip()
        if not candidate or candidate.startswith(("|", ">", "{")):
            continue
        keep = [] if re.fullmatch(r"`?[^\s`]+`?", candidate) else [f"> {candidate}"]
        body[index:index + 1] = [value, *keep]
        break
    else:
        body.insert(0, value)
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    tail = [""] if end < len(lines) else []
    return "\n".join(lines[:start + 1] + body + tail + lines[end:]).rstrip("\n") + "\n"


class _Edits:
    """一次 apply_binding 的全部写入：出错时还原成开始前的样子。"""

    def __init__(self, root: Path):
        self.root = root
        self.original: dict[Path, str | None] = {}

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        if path not in self.original:
            self.original[path] = path.read_text(encoding="utf-8") if path.exists() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def rollback(self) -> None:
        for path, text in self.original.items():
            if text is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(text, encoding="utf-8")


def _find_object(objects: dict, name, index: int) -> str:
    if isinstance(name, str) and name.strip():
        name = name.strip()
        if name in objects:
            return name
        folded = [stem for stem in objects if stem.lower() == name.lower()]
        if len(folded) == 1:
            return folded[0]
    raise ReconcileError(f"第 {index} 项：没有对象「{name}」", item=index)


def _find_table(tables: dict, name, index: int) -> dict:
    table = tables.get(str(name or "").strip().lower())
    if table is None:
        raise ReconcileError(f"第 {index} 项：没有数据表「{name}」", item=index)
    return table


def _find_column(table: dict, name, index: int) -> str:
    column = next((c for c in table["columns"] if c.lower() == str(name or "").strip().lower()), None)
    if column is None:
        raise ReconcileError(f"第 {index} 项：表「{table['name']}」没有列「{name}」", item=index)
    return column


def _qualifier_re(stem: str, names: list[str]) -> str:
    link = rf"\[\[\s*{re.escape(stem)}\s*(?:#[^\]|]*)?(?:\\?\|[^\]]*)?\]\]"
    words = "|".join(re.escape(name) for name in sorted({n for n in names if n}, key=len, reverse=True))
    return rf"(?:{link}|(?<![A-Za-z0-9_])(?:{words}))"


def _rename_refs(text: str, stem: str, qualifiers: str, old: str, new: str, own: bool) -> str:
    """改条目文档里对 stem 的属性 old 的引用：带限定的（[[对象]]的 old、对象名.old、表名.old），以及关系括注里
    指向这个对象的一侧（本对象文档里是左边 `（old → …）`，别的文档里指向 [[对象]] 的行是右边 `（… → old）`）。"""
    old_re = re.escape(old)
    text = re.sub(rf"({qualifiers}{_ACCESSOR}){old_re}{_WORD_AFTER}", lambda m: m.group(1) + new, text, flags=re.I)
    if own:
        return re.sub(rf"([（(]\s*`?){old_re}(?=`?\s*(?:→|->))", lambda m: m.group(1) + new, text)
    link = re.compile(rf"\[\[\s*{re.escape(stem)}\s*(?:#[^\]|]*)?(?:\\?\|[^\]]*)?\]\]")
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if link.search(line):
            lines[index] = re.sub(rf"((?:→|->)\s*`?){old_re}{_WORD_AFTER}(?=`?\s*[)）])",
                                  lambda m: m.group(1) + new, line)
    return "\n".join(lines)


def _leftover_refs(root: Path, stem: str, old: str, new: str) -> list[dict]:
    """改名后没改的引用（返回给调用方当「对不上」）：脚本、JSON 里带引号的 old，CSV 表头里的 old，链接到这个对象的
    文档里没带对象名的 old。"""
    bare = re.compile(rf"{_WORD_BEFORE}{re.escape(old)}{_WORD_AFTER}")
    quoted = re.compile(rf"""(['"]){re.escape(old)}\1""")
    link = re.compile(rf"\[\[\s*{re.escape(stem)}\s*(?:[#|\\][^\]]*)?\]\]")
    found = []
    base = Path(root) / "ontology"
    for path in sorted(base.rglob("*")) if base.is_dir() else []:
        suffix = path.suffix.lower()
        if not path.is_file() or path.is_symlink() or suffix not in (".py", ".json", ".csv", ".md"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if suffix == ".md" and path.stem != stem and not link.search(text):
            continue
        pattern = quoted if suffix in (".py", ".json") else bare
        lines = text.split("\n")[:1] if suffix == ".csv" else text.split("\n")
        for number, line in enumerate(lines, 1):
            if suffix == ".md" and (line.lstrip().startswith("|") and path.stem == stem):
                continue  # 本对象的属性表已经改过
            if pattern.search(line):
                found.append({"file": path.relative_to(root).as_posix(), "line": number, "text": line.strip()[:160],
                              "reason": "脚本" if suffix == ".py" else ("数据" if suffix in (".json", ".csv")
                                                                         else "没带对象名的引用")})
    return found[:ISSUE_LIMIT]


def _object_table(stem: str, info: dict, tables: dict, index: int) -> dict:
    """给属性绑列、加属性时对象的表：「数据来源」写的表（刚绑上、还没有列对得上也算），没写时按同名列推断。"""
    name = ""
    if info["declared"]:
        name = next((item.lower() for item in (info["declared"], *info["mentions"]) if item.lower() in tables), "")
    elif not info["none"]:
        name = resolve_bindings({stem: info}, list(tables.values()))[stem]["table"].lower()
    if not name:
        raise ReconcileError(f"第 {index} 项：对象「{stem}」还没绑定数据表，先绑定对象", item=index)
    return tables[name]


def _bind_attribute(root: Path, edits: _Edits, objects: dict, tables: dict, action: dict, index: int) -> tuple[dict, list]:
    stem = _find_object(objects, action.get("object"), index)
    info = objects[stem]
    table = _object_table(stem, info, tables, index)
    column = _find_column(table, action.get("column"), index)
    wanted = str(action.get("attribute") or "").strip()
    attr = next((a for a in info["attributes"] if a["english"] and a["english"] == wanted), None) or next(
        (a for a in info["attributes"] if wanted and (wanted.lower() == a["english"].lower() or wanted == a["cn"])), None)
    if attr is None:
        raise ReconcileError(f"第 {index} 项：对象「{stem}」没有属性「{wanted}」", item=index)
    if attr["tagged"]:
        raise ReconcileError(f"第 {index} 项：属性「{attr['name']}」带「派生」或「非库字段」标签，要从表里读先去掉标签",
                             item=index)
    if any(a is not attr and a["english"].lower() == column.lower() for a in info["attributes"]):
        raise ReconcileError(f"第 {index} 项：对象「{stem}」已有英文名称为「{column}」的属性", item=index)
    old = attr["english"]
    result = {"action": "bind_attribute", "object": stem, "attribute": attr["name"], "from": old, "column": column,
              "file": info["file"]}
    if old == column:
        return result, []
    lines = edits.read(info["file"]).split("\n")
    layout = _fields_layout(lines)
    kinds, rows = layout[1:] if layout else ([], [])
    key = kinds.index("key") if "key" in kinds else -1
    cn = kinds.index("cn") if "cn" in kinds else -1
    row = next((i for i in rows if key >= 0 and old and _split_row(lines[i])[key:key + 1] == [old]), None)
    if row is None:
        row = next((i for i in rows if key >= 0 and cn >= 0 and _split_row(lines[i])[cn:cn + 1] == [attr["cn"]]), None)
    if row is None:
        raise ReconcileError(f"第 {index} 项：对象「{stem}」的属性表里找不到「{attr['name']}」这一行", item=index)
    cells = _split_row(lines[row])
    cells += [""] * (len(kinds) - len(cells))
    cells[key] = column
    lines[row] = _join_row(cells)
    text = "\n".join(lines)
    if not old:
        edits.write(info["file"], text)
        return result, []
    qualifiers = _qualifier_re(stem, [stem, info["english"], table["name"]])
    edits.write(info["file"], _rename_refs(text, stem, qualifiers, old, column, own=True))
    base = Path(root) / "ontology"
    for path in sorted(base.rglob("*.md")) if base.is_dir() else []:
        rel = path.relative_to(root).as_posix()
        is_index = rel == info['file'] or path.name.lower() == 'index.md'
        if is_index or path.is_symlink() or not path.is_file():
            continue
        try:
            current = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        changed = _rename_refs(current, stem, qualifiers, old, column, own=False)
        if changed != current:
            edits.write(rel, changed)
            result.setdefault("updated", []).append(rel)
    return result, _leftover_refs(root, stem, old, column)


def _create_object(root: Path, edits: _Edits, objects: dict, tables: dict, action: dict, index: int) -> dict:
    table = _find_table(tables, action.get("table"), index)
    resolved = resolve_bindings(objects, list(tables.values()))
    owner = next((stem for stem, item in resolved.items() if item["table"] == table["name"]), "")
    if owner:
        raise ReconcileError(f"第 {index} 项：表「{table['name']}」已经绑定到对象「{owner}」", item=index)
    taken = _taken_names(root)
    name = str(action.get("name") or "").strip()
    if name:
        if not _usable_name(name) or name.lower() in taken:
            raise ReconcileError(f"第 {index} 项：对象名「{name}」不能用（和已有条目重名或含不能做文件名的字符）", item=index)
    else:
        names, conflicts = _assign_names([table], taken)
        if conflicts:
            raise ReconcileError(f"第 {index} 项：{conflicts[0]['message']}", item=index)
        name = names[table["name"]]
    object_names = {item["table"].lower(): stem for stem, item in resolved.items() if item["table"]}
    object_names[table["name"].lower()] = name
    text, skipped = render_object(table, object_names)
    rel = (OBJECT_DIR / f"{mm.encode_filename(name)}.md").as_posix()
    edits.write(rel, text)
    result = {"action": "create_object", "table": table["name"], "object": name, "file": rel}
    if skipped:
        result["skipped_relations"] = skipped
    return result


def _create_attribute(edits: _Edits, objects: dict, tables: dict, action: dict, index: int) -> dict:
    stem = _find_object(objects, action.get("object"), index)
    info = objects[stem]
    table = _object_table(stem, info, tables, index)
    column = _find_column(table, action.get("column"), index)
    if any(attr["english"].lower() == column.lower() for attr in info["attributes"]):
        raise ReconcileError(f"第 {index} 项：对象「{stem}」已有英文名称为「{column}」的属性", item=index)
    lines = edits.read(info["file"]).split("\n")
    layout = _fields_layout(lines)
    if layout is None or "key" not in layout[1]:
        raise ReconcileError(f"第 {index} 项：对象「{stem}」的文档里没有属性表", item=index)
    header, kinds, rows = layout
    note = _cell(table["column_comments"].get(column, ""))
    values = {"key": column, "cn": PLACEHOLDER, "desc": f"{{待填写：列注释「{note}」}}" if note else PLACEHOLDER,
              "primary": "否", "type": table["types"].get(column) or "字符串", "alias": PLACEHOLDER,
              "rule": (table["rules"].get(column) or "无").replace("|", "/")}
    at = (rows[-1] if rows else header + 1) + 1
    lines.insert(at, _join_row([values.get(kind, "") for kind in kinds]))
    edits.write(info["file"], "\n".join(lines))
    return {"action": "create_attribute", "object": stem, "column": column, "file": info["file"]}


BIND_ACTIONS = ("bind_object", "bind_attribute", "create_object", "create_attribute")


def apply_binding(root: Path, actions: list) -> dict:
    """执行绑定决定，改对象文档。actions 逐项执行，任何一项不合法就全部还原并抛 ReconcileError：

    - {"action": "bind_object", "object", "table"}：对象 → 表，改「# 数据来源」首行；
    - {"action": "bind_attribute", "object", "attribute"（英文名称或中文名称）, "column"}：属性 → 对象所绑表的列，
      英文名称改成列名，其他条目文档里带限定的引用和关系括注一起改；
    - {"action": "create_object", "table", "name"（可省，按表注释或表名）}：从表生成对象骨架（同 generate）；
    - {"action": "create_attribute", "object", "column"}：对象属性表里加一行（对象所绑表的列）。

    返回 {applied: [...], unmatched: [{file, line, text, reason}]}：unmatched 是改名后没改的引用（脚本、数据文件、
    没带对象名的写法），要调用方自己看。"""
    root = Path(root)
    if not isinstance(actions, list) or not actions:
        raise ReconcileError("actions 要是非空列表")
    tables = {table["name"].lower(): table for table in load_tables(root)}
    edits = _Edits(root)
    applied, unmatched = [], []
    try:
        for index, action in enumerate(actions, 1):
            kind = action.get("action") if isinstance(action, dict) else None
            if kind not in BIND_ACTIONS:
                raise ReconcileError(f"第 {index} 项的 action 只能是 {'、'.join(BIND_ACTIONS)}，收到 {kind!r}", item=index)
            objects = _object_docs(root)
            if kind == "bind_object":
                stem = _find_object(objects, action.get("object"), index)
                table = _find_table(tables, action.get("table"), index)
                file = objects[stem]["file"]
                edits.write(file, set_declared_source(edits.read(file), table["name"]))
                applied.append({"action": kind, "object": stem, "table": table["name"], "file": file})
            elif kind == "bind_attribute":
                result, leftover = _bind_attribute(root, edits, objects, tables, action, index)
                applied.append(result)
                unmatched += leftover
            elif kind == "create_object":
                applied.append(_create_object(root, edits, objects, tables, action, index))
            else:
                applied.append(_create_attribute(edits, objects, tables, action, index))
    except Exception:
        edits.rollback()
        raise
    return {"applied": applied, "unmatched": unmatched}


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------


class _ArgumentError(ValueError):
    """Invalid CLI arguments; converted into JSON by the entry point."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # 参数错误也按 JSON 报，退出码 2
        raise _ArgumentError(message)


def _json_arg(text: str, what: str):
    try:
        return json.loads(text)
    except ValueError as error:
        raise ReconcileError(f"{what} 不是合法 JSON：{error}") from error


def _report(root: Path) -> dict:
    result = scan(root)
    return {"fingerprint": result["fingerprint"], "counts": result["counts"], "files": write_report(root, result)}


def _bind_actions(args) -> list:
    if args.json:
        return _json_arg(args.json, "--json")
    if args.create and args.table and not args.object:
        return [{"action": "create_object", "table": args.table, "name": args.name}]
    if args.create and args.object and args.column:
        return [{"action": "create_attribute", "object": args.object, "column": args.column}]
    object_binding = args.object and args.table
    if object_binding and not (args.attribute or args.column):
        return [{"action": "bind_object", "object": args.object, "table": args.table}]
    if args.object and args.attribute and args.column:
        return [{"action": "bind_attribute", "object": args.object, "attribute": args.attribute, "column": args.column}]
    raise ReconcileError("参数组合不对：--object --table 绑定对象；--object --attribute --column 绑定属性；"
                         "--table --create [--name] 新建对象；--object --column --create 新建属性；或 --json")


def main(argv: list[str]) -> int:
    parser = _Parser(prog="schema_reconcile.py", add_help=False)
    commands = parser.add_subparsers(dest="command", parser_class=_Parser)
    commands.add_parser("mode")
    commands.add_parser("generate")
    scan_parser = commands.add_parser("scan")
    scan_parser.add_argument("--category", choices=CATEGORIES)
    scan_parser.add_argument("--reason", choices=[reason for reason in REASON_LABELS if reason])
    commands.add_parser("report")
    decide = commands.add_parser("decide")
    decide.add_argument("--id", action="append", default=[])
    decide.add_argument("--value", action="append", default=[])
    decide.add_argument("--json")
    decide.add_argument("--by", choices=("user", "assistant"), default="assistant")
    commands.add_parser("mention").add_argument("--json", required=True)
    bind = commands.add_parser("bind")
    for option in ("--json", "--object", "--table", "--attribute", "--column", "--name"):
        bind.add_argument(option)
    bind.add_argument("--create", action="store_true")
    if not argv or argv[0] not in ("mode", "generate", "scan", "report", "decide", "mention", "bind"):
        _say(__doc__ or "", sys.stderr)
        return 2
    try:
        args = parser.parse_args(argv)
    except _ArgumentError as error:
        _say(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False))
        return 2
    root = Path.cwd()
    if args.command == "mode":
        _say(json.dumps(project_mode(root), ensure_ascii=False))
        return 0
    if args.command == "generate":
        summary, code = generate(root)
        _say(json.dumps(summary, ensure_ascii=False))
        return code
    try:
        if args.command == "scan":
            result = scan(root)
            selected = []
            for item in result['items']:
                if args.category and item['category'] != args.category:
                    continue
                if args.reason and item['reason'] != args.reason:
                    continue
                selected.append(item)
            result['items'] = selected
            output = result
        elif args.command == "report":
            output = {"status": "ok", **_report(root)}
        elif args.command == "decide":
            if args.json:
                items = _json_arg(args.json, "--json")
            elif args.id and len(args.id) == len(args.value):
                items = [{"id": item_id, "value": None if value.lower() in ("none", "null") else value}
                         for item_id, value in zip(args.id, args.value)]
            else:
                raise ReconcileError("--id 和 --value 要成对给出，或用 --json")
            output = {"status": "ok", **set_decisions(root, items, args.by), **_report(root)}
        elif args.command == "mention":
            output = {"status": "ok", **record_mentions(root, _json_arg(args.json, "--json")), **_report(root)}
        else:
            output = {"status": "ok", **apply_binding(root, _bind_actions(args)), **_report(root)}
    except ReconcileError as error:
        _say(json.dumps({"status": "error", "item": error.item, "message": str(error)}, ensure_ascii=False))
        return 2
    _say(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
