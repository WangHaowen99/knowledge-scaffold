"""对象来源（schema 模式 / schema free 模式，设计 schema-modes 第 2、4 节）· 工作区脚本 schema_reconcile 与检查器三项。

合成工作区：数据源资料（订单库.datasource，经网关同一份渲染写出文本版）与 CSV 数据表；项目模式写在
`.onto/run/flow-state.json` 的 context.schema_mode，或用环境变量 ONTO_SCHEMA_MODE 覆盖。
"""

from __future__ import annotations

import dataclasses
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import config
from app.connector_gateway.source import render
from app.evidence import convert, sources
from app.services.workspace.layout import _content_revision

SCRIPTS = Path(config.ASSETS_DIR) / "workspace-toolkit" / "scripts"


@pytest.fixture
def toolkit(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.delenv("ONTO_SCHEMA_MODE", raising=False)
    return importlib.import_module("schema_reconcile"), importlib.import_module("ontology_checker")


def _register(root: Path, rel: str) -> None:
    path = root / "resource" / "materials.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data[rel] = {"purpose": "schema"}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def set_mode(root: Path, mode: str | None, explicit: bool = True) -> None:
    path = root / ".onto" / "run" / "flow-state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    context = {"schema_mode": {"mode": mode, "explicit": explicit}} if mode else {}
    path.write_text(json.dumps({"nodes": {}, "context": context}), encoding="utf-8")


def add_csv(root: Path, name: str, rows: list[list]) -> None:
    rel = f"resource/excel/{name}.csv"
    (root / "resource" / "excel").mkdir(parents=True, exist_ok=True)
    (root / rel).write_text("\n".join(",".join(str(c) for c in row) for row in rows) + "\n", encoding="utf-8")
    _register(root, rel)


def add_datasource(root: Path, tables: list[dict], facts: list[dict]) -> None:
    rel = "resource/excel/订单库.datasource"
    data = sources.dump_document("db-mysql", {"host": "db.example.invalid"}, "ds-0123456789ab", ["password"])
    (root / "resource" / "excel").mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(data)
    markdown, _, _ = render.render(render.Collected(tables=tables, facts=facts), "s")
    text = convert.header("订单库.datasource", _content_revision(data), "db-mysql@0.1.0") + "\n\n" + markdown
    (root / "resource" / "text" / "excel").mkdir(parents=True, exist_ok=True)
    (root / "resource" / "text" / "excel" / "订单库.datasource.md").write_text(text, encoding="utf-8")
    _register(root, rel)


ORDERS = {"name": "orders", "comment": "订单", "columns": [
    {"name": "id", "type": "bigint", "key": "pk", "comment": "订单编号"},
    {"name": "customer_id", "type": "bigint", "key": "fk"},
    {"name": "amount", "type": "decimal(10,2)"},
    {"name": "status", "type": "enum('new','paid')"},
    {"name": "paid", "type": "tinyint(1)"},
    {"name": "created_at", "type": "datetime"}],
    "rows": [[1, 7, "10.50", "new", 0, "2026-01-02 10:00:00"], [2, 8, "3.00", "paid", 1, "2026-01-03 11:00:00"]]}
CUSTOMER = {"name": "customer", "comment": "", "columns": [
    {"name": "id", "type": "bigint", "key": "pk"}, {"name": "grade", "type": "varchar(4)"}],
    "rows": [[7, "A"], [8, "B"]]}
FK = {"kind": "foreign_key", "table": "orders", "columns": ["customer_id"], "ref_table": "customer",
      "ref_columns": ["id"], "name": "fk_c"}


def workspace(tmp_path: Path, mode: str | None = "schema") -> Path:
    root = tmp_path / "ws"
    add_datasource(root, [ORDERS, CUSTOMER], [FK])
    (root / "ontology" / "object").mkdir(parents=True)
    set_mode(root, mode)
    return root


def read(root: Path, name: str) -> str:
    return (root / "ontology" / "object" / f"{name}.md").read_text(encoding="utf-8")


def attribute_rows(text: str) -> dict[str, list[str]]:
    rows = [line for line in text.splitlines() if line.startswith("| ") and "---" not in line][1:]
    return {cells[1]: cells for cells in ([c.strip() for c in row.strip("|").split("|")] for row in rows)}


# ---- 项目模式 ----


def test_project_mode_sources(toolkit, tmp_path, monkeypatch):
    reconcile, _ = toolkit
    root = tmp_path
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": False}
    set_mode(root, "schema")
    assert reconcile.project_mode(root) == {"mode": "schema", "explicit": True}
    set_mode(root, "free", explicit=False)
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": False}
    set_mode(root, None)
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": False}
    monkeypatch.setenv("ONTO_SCHEMA_MODE", "schema")
    assert reconcile.project_mode(root) == {"mode": "schema", "explicit": True}
    monkeypatch.setenv("ONTO_SCHEMA_MODE", "free")
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": True}
    set_mode(root, "schema")
    monkeypatch.setenv("ONTO_SCHEMA_MODE", "legacy")
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": False}
    monkeypatch.setenv("ONTO_SCHEMA_MODE", "bogus")  # 认不出的值不覆盖
    assert reconcile.project_mode(root) == {"mode": "schema", "explicit": True}


# ---- 表与生成 ----


def test_load_tables_prefers_datasource_and_records_conflict(toolkit, tmp_path):
    reconcile, _ = toolkit
    root = workspace(tmp_path)
    add_csv(root, "customer", [["id", "grade", "region"], ["7", "A", "east"]])
    scan = reconcile.scan_tables(root)
    tables = {table["name"]: table for table in scan["tables"]}
    assert set(tables) == {"orders", "customer"}
    assert tables["customer"]["kind"] == "datasource" and tables["customer"]["columns"] == ["id", "grade"]
    assert [item["table"] for item in scan["conflicts"]] == ["customer"]
    orders = tables["orders"]
    assert orders["primary_key"] == ["id"] and orders["comment"] == "订单"
    assert orders["types"] == {"id": "整数", "customer_id": "整数", "amount": "小数", "status": "枚举",
                               "paid": "布尔", "created_at": "日期"}
    assert orders["foreign_keys"] == [{"columns": ["customer_id"], "ref_table": "customer", "ref_columns": ["id"],
                                       "name": "fk_c"}]


def test_generate_one_object_per_table(toolkit, tmp_path):
    reconcile, _ = toolkit
    root = workspace(tmp_path)
    summary, code = reconcile.generate(root)
    assert code == 0, summary
    assert sorted(item["table"] for item in summary["created"]) == ["customer", "orders"]
    assert summary["skipped"] == [] and summary["conflicts"] == []
    orders = read(root, "订单")  # 表注释当文件名
    sections = dict(reconcile.mm.split_sections(orders))
    assert sections["数据来源"] == "orders" and sections["英文名称"] == "orders" and sections["对象别名"] == "orders"
    rows = attribute_rows(orders)
    assert list(rows) == ["id", "customer_id", "amount", "status", "paid", "created_at"]
    assert rows["id"][0] == "{待填写}" and rows["id"][3] == "是" and rows["id"][4] == "整数"
    assert "订单编号" in rows["id"][2]  # 列注释写进描述占位，留给助手补
    assert rows["status"][4] == "枚举" and rows["status"][6] == "取值：new / paid"
    assert rows["paid"][4] == "布尔" and rows["paid"][6].startswith("{待填写")
    assert rows["amount"][3] == "否"
    assert "- 当前对象 → {待填写：关系名}（customer_id → id） → [[customer]]" in orders
    assert dict(reconcile.mm.split_sections(read(root, "customer")))["数据来源"] == "customer"
    assert reconcile.schema_correspondence(root) == []
    # 再跑一次：已有对象的表跳过，不覆盖
    again, code = reconcile.generate(root)
    assert code == 0 and again["created"] == []
    assert sorted(item["object"] for item in again["skipped"]) == ["customer", "订单"]


def test_generate_skips_bound_table_and_avoids_name_clash(toolkit, tmp_path):
    reconcile, _ = toolkit
    root = workspace(tmp_path)
    (root / "ontology" / "object" / "客户.md").write_text("# 数据来源\nCUSTOMER\n", encoding="utf-8")
    (root / "ontology" / "operation").mkdir(parents=True)
    (root / "ontology" / "operation" / "订单.md").write_text("# 业务描述\n合成。\n", encoding="utf-8")
    summary, code = reconcile.generate(root)
    assert code == 0
    assert summary["skipped"] == [{"table": "customer", "object": "客户"}]  # 绑定不分大小写
    assert summary["created"] == [{"file": "ontology/object/orders.md", "table": "orders"}]  # 注释和操作重名，用表名
    assert "→ [[客户]]" in read(root, "orders")


def test_generate_duplicate_comments_fall_back_to_table_names(toolkit, tmp_path):
    reconcile, _ = toolkit
    root = tmp_path / "ws"
    add_datasource(root, [{**ORDERS, "comment": "单据"}, {**CUSTOMER, "comment": "单据"}], [])
    set_mode(root, "schema")
    summary, code = reconcile.generate(root)
    assert code == 0
    assert sorted(item["file"] for item in summary["created"]) == ["ontology/object/customer.md",
                                                                  "ontology/object/orders.md"]


def test_generate_from_csv_infers_types_and_key(toolkit, tmp_path):
    reconcile, _ = toolkit
    root = tmp_path / "ws"
    add_csv(root, "t_item", [["item_code", "price", "qty", "on_sale", "region"],
                             ["A01", "1.50", "3", "true", "east"],
                             ["A02", "2.00", "4", "false", "east"]])
    set_mode(root, "schema")
    summary, code = reconcile.generate(root)
    assert code == 0 and summary["created"] == [{"file": "ontology/object/t_item.md", "table": "t_item"}]
    rows = attribute_rows(read(root, "t_item"))
    assert [rows[c][4] for c in ("item_code", "price", "qty", "on_sale", "region")] == [
        "字符串", "小数", "整数", "布尔", "字符串"]
    assert [c for c, cells in rows.items() if cells[3] == "是"] == ["item_code"]
    assert "无" in read(root, "t_item").split("# 关联对象")[1]


def test_generate_refuses_outside_schema_mode(toolkit, tmp_path):
    reconcile, _ = toolkit
    for mode in ("free", None):
        root = workspace(tmp_path / str(mode), mode)
        summary, code = reconcile.generate(root)
        assert code == 2 and summary["status"] == "not_schema_mode"
        assert not list((root / "ontology" / "object").iterdir())


def test_generate_without_tables(toolkit, tmp_path):
    reconcile, _ = toolkit
    set_mode(tmp_path, "schema")
    summary, code = reconcile.generate(tmp_path)
    assert code == 3 and "上传数据表或接入数据源" in summary["message"]


def test_generate_too_many_tables(toolkit, tmp_path, monkeypatch):
    reconcile, _ = toolkit
    root = workspace(tmp_path)
    monkeypatch.setattr(reconcile, "MAX_TABLES", 1)
    summary, code = reconcile.generate(root)
    assert code == 2 and summary["status"] == "too_many_tables" and "缩小 Sheet 范围" in summary["message"]
    assert not list((root / "ontology" / "object").iterdir())


def test_cli_mode_and_generate(tmp_path):
    root = workspace(tmp_path)
    env = {key: value for key, value in os.environ.items() if key != "ONTO_SCHEMA_MODE"}
    def run(*args, **extra):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "schema_reconcile.py"), *args], cwd=root, capture_output=True, text=True,
            timeout=60, env={**env, **extra}, shell=False)
    result = run("mode")
    assert result.returncode == 0 and json.loads(result.stdout) == {"mode": "schema", "explicit": True}
    result = run("generate", ONTO_SCHEMA_MODE="free")
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "not_schema_mode"
    result = run("generate")
    assert result.returncode == 0 and len(json.loads(result.stdout)["created"]) == 2


# ---- 一一对应 ----

OBJECT = """# 对象描述
合成。

# 对象别名
无

# 英文名称
{english}

# 数据来源
{source}

# 对象属性清单
| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |
| --- | --- | --- | --- | --- | --- | --- |
{rows}

# 关联对象
无
"""


def write_object(root: Path, name: str, source: str, rows: list[str], english: str = "X") -> None:
    (root / "ontology" / "object" / f"{name}.md").write_text(
        OBJECT.format(source=source, rows="\n".join(rows), english=english), encoding="utf-8")


ROW = "| {0} | {0} | 合成 | {1} | 整数 | 无 | {2} |"


def test_schema_correspondence_problems(toolkit, tmp_path):
    reconcile, _ = toolkit
    root = workspace(tmp_path)
    write_object(root, "订单", "orders", [ROW.format("id", "是", "无"), ROW.format("amount", "否", "无"),
                                         ROW.format("overdue", "否", "派生：由 [[逾期判定]] 写入"),
                                         ROW.format("note", "否", "无")])
    write_object(root, "订单副本", "ORDERS", [ROW.format("id", "是", "无")])
    write_object(root, "逾期预警", "无", [ROW.format("level", "是", "无")])
    problems = reconcile.schema_correspondence(root)
    kinds = {(p["kind"], p["object"] or p["table"]): p for p in problems}
    assert set(kinds) == {("table_unbound", "customer"), ("table_shared", "orders"),
                          ("column_missing", "订单"), ("column_missing", "订单副本"),
                          ("attribute_untagged", "订单"), ("object_unbound", "逾期预警")}
    assert kinds[("column_missing", "订单")]["items"] == ["customer_id", "status", "paid", "created_at"]
    assert kinds[("attribute_untagged", "订单")]["items"] == ["note"]  # 带派生标签的 overdue 不算
    assert kinds[("object_unbound", "逾期预警")]["file"] == "object/逾期预警.md"
    assert kinds[("table_shared", "orders")]["items"] == ["订单", "订单副本"]


def test_schema_correspondence_unread_tables(toolkit, tmp_path):
    reconcile, _ = toolkit
    problems = reconcile.schema_correspondence(tmp_path, {}, ["resource/excel/业务数据.xlsx"])
    assert [p["kind"] for p in problems] == ["unread"]


# ---- 检查器三项 ----

OPERATION = """# 业务描述
合成。

# 输入
无

# 输出
| 参数名称 | 描述 |
| --- | --- |
| 预警 | 写入 [[{target}]] |

# 逻辑描述
1. 合成。
"""


def checker_issues(toolkit, root: Path, **kwargs) -> list[dict]:
    _, checker = toolkit
    return [dataclasses.asdict(issue) for issue in checker.run_checks(root / "ontology", **kwargs)]


def by_category(issues: list[dict], category: str) -> list[dict]:
    return [issue for issue in issues if issue["category"] == category]


def intermediate_workspace(tmp_path: Path, mode: str | None, explicit: bool = True) -> Path:
    root = workspace(tmp_path, mode)
    set_mode(root, mode, explicit)
    write_object(root, "订单", "orders", [ROW.format(c, "是" if c == "id" else "否", "无")
                                         for c in ("id", "customer_id", "amount", "status", "paid", "created_at")]
                 + [ROW.format("overdue", "否", "派生：由 [[逾期判定]] 写入"),
                    ROW.format("late", "否", "派生：按到期日计算"),
                    ROW.format("level", "否", "派生：由 [[客户]] 写入")], english="orders")
    write_object(root, "客户", "customer", [ROW.format("id", "是", "无"), ROW.format("grade", "否", "无")])
    write_object(root, "逾期预警", "无", [ROW.format("level", "是", "无")])
    write_object(root, "催收记录", "", [ROW.format("rid", "是", "无")])
    (root / "ontology" / "operation").mkdir(parents=True)
    (root / "ontology" / "operation" / "逾期判定.md").write_text(OPERATION.format(target="逾期预警"), encoding="utf-8")
    (root / "ontology" / "operation" / "催收.md").write_text(OPERATION.format(target="催收记录"), encoding="utf-8")
    (root / "ontology" / "operation" / "下单.md").write_text(OPERATION.format(target="订单"), encoding="utf-8")
    return root


@pytest.mark.parametrize("mode,explicit,severity", [("free", True, "错误"), ("schema", True, "错误"),
                                                    (None, False, "警告")])
def test_intermediate_objects_and_derived_tags(toolkit, tmp_path, mode, explicit, severity):
    root = intermediate_workspace(tmp_path, mode, explicit)
    issues = checker_issues(toolkit, root)
    intermediate = by_category(issues, "中间态对象")
    assert sorted(issue["file"] for issue in intermediate) == ["object/催收记录.md", "object/逾期预警.md"]
    assert {issue["severity"] for issue in intermediate} == {severity}
    assert "[[逾期判定]]" in next(i for i in intermediate if i["file"] == "object/逾期预警.md")["message"]
    derived = by_category(issues, "派生标签")
    assert len(derived) == 2 and {issue["severity"] for issue in derived} == {severity}
    assert any("没写由哪个操作写入" in issue["message"] for issue in derived)
    assert any("[[客户]] 不是操作" in issue["message"] for issue in derived)
    # 现有的派生关键词警告保留
    assert by_category(issues, "派生标记格式")
    correspondence = by_category(issues, "schema 对应")
    if mode == "schema":
        assert correspondence and {issue["severity"] for issue in correspondence} == {"错误"}
        assert {issue["file"] for issue in correspondence} >= {"object/逾期预警.md", "object/催收记录.md"}
    else:
        assert correspondence == []


def test_legacy_project_gets_no_new_errors(toolkit, tmp_path):
    root = intermediate_workspace(tmp_path, None, False)
    new = {"中间态对象", "派生标签", "schema 对应"}
    assert [i for i in checker_issues(toolkit, root) if i["category"] in new and i["severity"] == "错误"] == []


def test_intermediate_needs_readable_tables_unless_declared_none(toolkit, tmp_path):
    """项目里还没有数据表时，没写数据来源的对象无从判断；写了「无」的照报。"""
    root = intermediate_workspace(tmp_path, "free")
    issues = by_category(checker_issues(toolkit, root, tables={}, profiles={}), "中间态对象")
    assert [issue["file"] for issue in issues] == ["object/逾期预警.md"]


def test_explicit_mode_argument_overrides_workspace(toolkit, tmp_path):
    """临时副本里检查（候选修订）时由调用方传入对象来源。"""
    root = intermediate_workspace(tmp_path, None, False)
    issues = checker_issues(toolkit, root, schema_mode={"mode": "schema", "explicit": True})
    assert {i["severity"] for i in by_category(issues, "中间态对象")} == {"错误"}
    assert by_category(issues, "schema 对应")


def test_incremental_check_scopes_object_problems(toolkit, tmp_path):
    root = intermediate_workspace(tmp_path, "schema")
    issues = checker_issues(toolkit, root, target_files=["客户"])
    files = {issue["file"] for issue in by_category(issues, "schema 对应")}
    assert "object/逾期预警.md" not in files
    # 中间态对象：对象或输出它的操作在检查范围里才报
    assert by_category(issues, "中间态对象") == []
    issues = checker_issues(toolkit, root, target_files=["催收"])
    assert [i["file"] for i in by_category(issues, "中间态对象")] == ["object/催收记录.md"]


def test_generate_drops_trailing_table_suffix_from_comment(toolkit, tmp_path):
    """表注释「订单表」生成的对象叫「订单」：对象是业务事物，不是表。"""
    reconcile, _ = toolkit
    root = tmp_path / "ws"
    add_datasource(root, [{**ORDERS, "comment": "订单表"}, {**CUSTOMER, "comment": "表"}], [])
    set_mode(root, "schema")
    summary, code = reconcile.generate(root)
    assert code == 0
    assert sorted(item["file"] for item in summary["created"]) == ["ontology/object/表.md", "ontology/object/订单.md"]


def test_intermediate_object_listed_as_output_data_object(toolkit, tmp_path):
    """同一份无表结果只在子操作输出时是中间态，主操作也声明输出后是最终结果。"""
    root = workspace(tmp_path, "free")
    set_mode(root, "free", True)
    write_object(root, "补货建议", "无", [ROW.format("sku", "是", "无")])
    folder = root / "ontology" / "operation"
    folder.mkdir(parents=True)
    main = ("# 与operation的关联\n- 被operation调用 > 无（用户发起）\n- 调用operation > [[补货]]\n"
            "# 逻辑描述\n调用[[补货]]逻辑文档。\n")
    (folder / "汇总.md").write_text(main, encoding="utf-8")
    (folder / "补货.md").write_text(
        "# 业务描述\n合成。\n# 与operation的关联\n- 被operation调用 > [[汇总]]\n"
        "# 与object的关联\n- 输入数据的对象：无\n- 输出数据的对象：[[补货建议]]\n\n"
        "# 输入\n无\n\n# 输出\n无\n\n# 逻辑描述\n1. 合成。\n", encoding="utf-8")
    intermediate = by_category(checker_issues(toolkit, root), "中间态对象")
    assert [issue["file"] for issue in intermediate] == ["object/补货建议.md"]
    (folder / "汇总.md").write_text(main + "# 与object的关联\n- 输出数据的对象：[[补货建议]]\n", encoding="utf-8")
    assert not by_category(checker_issues(toolkit, root, target_files=["补货"]), "中间态对象")


def test_aggregate_formula_on_derived_attribute_suggests_metric(toolkit, tmp_path):
    """派生属性的公式是聚合时提示改为指标（建议级，不挡校验）；行级公式不提示。"""
    root = workspace(tmp_path, "free")
    set_mode(root, "free", True)
    write_object(root, "门店", "无", [ROW.format("sid", "是", "无"),
                                    ROW.format("monthly_sales", "否", "派生：由 [[汇总销量]] 写入；公式 = SUM(订单.amount)"),
                                    ROW.format("overdue", "否", "派生：由 [[汇总销量]] 写入；公式 = 到期日 < 今天")])
    (root / "ontology" / "operation").mkdir(parents=True)
    (root / "ontology" / "operation" / "汇总销量.md").write_text("# 业务描述\n合成。\n", encoding="utf-8")
    hints = [i for i in by_category(checker_issues(toolkit, root), "派生标签") if "指标" in i["message"]]
    assert [i["severity"] for i in hints] == ["建议"]


def test_dictionary_generation_keeps_labels_types_and_required_without_inventing_primary_key(toolkit, tmp_path):
    reconcile, _checker = toolkit
    root = tmp_path / 'dictionary-project'
    rel = 'resource/excel/dictionary.xlsx'
    (root / 'resource/excel').mkdir(parents=True)
    (root / rel).write_bytes(b'synthetic-workbook-placeholder')
    (root / 'resource/text/excel').mkdir(parents=True)
    text = ('<!-- 工作表：合成对象 -->\n| 字段key | 中文名 | 类型 | 必填 |\n'
            '| --- | --- | --- | --- |\n| code | 重复名称 | 字符串 | 是 |\n'
            '| amount | 重复名称 | 小数 | 是 |\n')
    (root / 'resource/text/excel/dictionary.xlsx.md').write_text(text, encoding='utf-8')
    _register(root, rel)
    set_mode(root, 'schema')
    table = reconcile.load_tables(root)[0]
    assert table['columns'] == ['code', 'amount']
    assert table['primary_key'] == [] and table['keys'] == []
    assert table['types'] == {'code': '字符串', 'amount': '小数'}
    assert table['column_names'] == {'code': '重复名称', 'amount': '重复名称'}
    profile = reconcile.table_profile.read_profiles(root / rel)['合成对象']
    assert profile['rows'] == 0 and profile['columns']['amount']['source_type'] == '小数'
    summary, code = reconcile.generate(root)
    assert code == 0 and summary['no_primary_key'] == ['合成对象']
    rendered = read(root, '合成对象')
    assert '| 重复名称 | code |' in rendered and '| 重复名称 | amount |' in rendered
    assert '| 否 | 小数 |' in rendered and '必填' in rendered


def test_numeric_dictionary_type_matches_canonical_number_type(toolkit):
    reconcile, _checker = toolkit
    table = {'type_evidence': {'amount': ['数字']}}
    assert reconcile._type_problem({'type': '数值'}, table, 'amount') == ''
    assert reconcile._type_problem({'type': '数字'}, table, 'amount') == ''
    assert reconcile._type_problem({'type': '整数'}, table, 'amount')
