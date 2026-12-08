"""对照数据表（设计 schema-modes 第 3～5 节，附录「第二批共用契约」）· schema_reconcile 的 scan / fingerprint / 决定 /
助手记下的 / 写结果 / 执行绑定 / 命令行，以及和发布绑定（package_mapping）同口径。

合成工作区的写法同 test_schema_reconcile：数据源资料（订单库.datasource，经网关同一份渲染写出文本版），
项目模式写在 `.onto/run/flow-state.json`。
"""

from __future__ import annotations

import json

from tests.artifact_process_policy import child_environment, validated_script
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.services import package_mapping
from test_schema_reconcile import OPERATION, SCRIPTS, add_csv, add_datasource, set_mode, toolkit  # noqa: F401

ORDERS = {"name": "orders", "comment": "订单", "columns": [
    {"name": "id", "type": "bigint", "key": "pk"},
    {"name": "customer_id", "type": "bigint", "key": "fk"},
    {"name": "amount", "type": "decimal(10,2)"},
    {"name": "status", "type": "enum('new','paid')"},
    {"name": "paid", "type": "tinyint(1)", "comment": "已支付"},
    {"name": "created_at", "type": "datetime"}],
    "rows": [[1, 7, "10.50", "new", 0, "2026-01-02 10:00:00"], [2, 8, "3.00", "paid", 1, "2026-01-03 11:00:00"]]}
CUSTOMER = {"name": "customer", "comment": "客户", "columns": [
    {"name": "id", "type": "bigint", "key": "pk"}, {"name": "grade", "type": "varchar(4)"}],
    "rows": [[7, "A"], [8, "A"]]}
COUPON = {"name": "coupon", "comment": "", "columns": [
    {"name": "id", "type": "bigint", "key": "pk"}, {"name": "code", "type": "varchar(16)"},
    {"name": "discount", "type": "decimal(5,2)"}], "rows": [[1, "C1", "0.10"]]}
REFUND = {"name": "refund", "comment": "退款", "columns": [
    {"name": "id", "type": "bigint", "key": "pk"}, {"name": "order_id", "type": "bigint"},
    {"name": "reason", "type": "varchar(64)"}], "rows": [[1, 1, "破损"]]}
ETL = {"name": "etl_log", "comment": "", "columns": [
    {"name": "id", "type": "bigint", "key": "pk"}, {"name": "batch", "type": "varchar(16)"}], "rows": []}
TABLES = [ORDERS, CUSTOMER, COUPON, REFUND, ETL]

DOC = """# 对象描述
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
{relations}
"""


def row(cn: str, en: str, primary: str = "否", kind: str = "字符串", rule: str = "无") -> str:
    return f"| {cn} | {en} | 合成 | {primary} | {kind} | 无 | {rule} |"


def put_object(root: Path, name: str, source: str, rows: list[str], english: str = "X", relations: str = "无") -> None:
    (root / "ontology" / "object").mkdir(parents=True, exist_ok=True)
    (root / "ontology" / "object" / f"{name}.md").write_text(
        DOC.format(english=english, source=source, rows="\n".join(rows), relations=relations), encoding="utf-8")


def read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def workspace(tmp_path: Path, mode: str = "free") -> Path:
    root = tmp_path / "ws"
    add_datasource(root, TABLES, [])
    set_mode(root, mode)
    put_object(root, "订单", "orders", [
        row("编号", "id", "是", "整数"), row("客户", "customer_id", kind="整数"), row("金额", "amount", kind="整数"),
        row("状态", "status", kind="枚举", rule="取值：new / cancel"), row("优惠码", "code"),
        row("折扣", "discount", kind="小数"), row("已支付", "is_paid", kind="布尔"),
        row("逾期", "overdue", kind="布尔", rule="派生：由 [[逾期判定]] 写入"), row("备注", "remark")],
        relations="- 当前对象 → 属于（customer_id → id） → [[客户]]")
    put_object(root, "客户", "customer", [row("编号", "id", kind="整数"), row("等级", "grade", "是")])
    put_object(root, "会员", "", [row("编号", "id", "是", "整数"), row("等级", "grade"), row("级别", "level")])
    put_object(root, "积分", "无", [row("积分", "points", "是", "整数")])
    put_object(root, "退款单", "无", [row("编号", "id", "是", "整数")], english="refund")
    put_object(root, "逾期预警", "无", [row("级别", "level", "是")])
    (root / "ontology" / "operation").mkdir(parents=True)
    (root / "ontology" / "operation" / "逾期判定.md").write_text(OPERATION.format(target="逾期预警"), encoding="utf-8")
    return root


@pytest.fixture
def reconcile(toolkit):  # noqa: F811
    return toolkit[0]


def by_id(result: dict) -> dict:
    return {item["id"]: item for item in result["items"]}


def brief(result: dict) -> dict:
    return {item["id"]: (item["category"], item["reason"]) for item in result["items"]}


# ---- 四类与各原因 ----


def test_scan_classifies_every_item(reconcile, tmp_path):
    root = workspace(tmp_path)
    reconcile.record_mentions(root, [{"kind": "object", "name": "发票", "evidence": "资料第 3 页"},
                                     {"kind": "attribute", "object": "订单", "name": "物流单号", "evidence": "资料第 4 页"}])
    result = reconcile.scan(root)
    assert result["version"] == 1 and result["mode"] == "free" and result["unread"] == []
    assert brief(result) == {
        "object:订单": ("bound", ""), "attribute:订单.id": ("bound", ""), "attribute:订单.customer_id": ("bound", ""),
        "object:会员": ("bound", ""), "attribute:会员.id": ("bound", ""), "attribute:会员.grade": ("bound", ""),
        "attribute:客户.id": ("bound", ""), "attribute:客户.grade": ("bound", ""),
        "column:orders.paid": ("table_extra", "pending"), "column:orders.created_at": ("table_extra", "technical"),
        "table:coupon": ("table_extra", "pending"), "table:refund": ("table_extra", "pending"),
        "table:etl_log": ("table_extra", "technical"),
        "attribute:订单.overdue": ("ontology_extra", "extension"), "attribute:订单.is_paid": ("ontology_extra", "elsewhere"),
        "attribute:订单.remark": ("ontology_extra", "missing_data"),
        "attribute:会员.level": ("ontology_extra", "missing_data"), "object:积分": ("ontology_extra", "missing_data"),
        "object:退款单": ("ontology_extra", "elsewhere"),
        "mention:发票": ("ontology_extra", "missing_data"), "mention:订单.物流单号": ("ontology_extra", "missing_data"),
        "attribute:订单.amount": ("mismatch", "type"), "attribute:订单.status": ("mismatch", "value"),
        "attribute:订单.code": ("mismatch", "multi_table"), "attribute:订单.discount": ("mismatch", "multi_table"),
        "object:客户": ("mismatch", "primary_key"), "table:customer": ("mismatch", "shared_table"),
    }
    assert result["counts"] == {"bound": 8, "table_extra": 5, "ontology_extra": 8, "mismatch": 6,
                                "missing_data": 5, "pending": 3}
    items = by_id(result)
    # 中间态对象（操作的输出、没有表）不在对照里
    assert not any("逾期预警" in item_id for item_id in items)
    # 候选与证据
    assert items["column:orders.paid"]["candidates"] == [{"object": "订单", "attribute": "is_paid", "score": 0.9}]
    assert items["attribute:订单.is_paid"]["candidates"] == [{"table": "orders", "column": "paid", "score": 0.9}]
    assert items["object:退款单"]["candidates"][0] == {"table": "refund", "column": None, "score": 1.0}
    assert items["table:refund"]["candidates"][0] == {"object": "退款单", "attribute": None, "score": 1.0}
    assert items["attribute:订单.amount"]["evidence"] == "属性是「整数」，列是「小数」"
    assert "paid" in items["attribute:订单.status"]["evidence"]
    code = items["attribute:订单.code"]
    assert (code["table"], code["column"]) == ("coupon", "code") and "表「coupon」有 2 列" in code["evidence"]
    assert "grade" in items["object:客户"]["evidence"] and "id" in items["object:客户"]["evidence"]
    assert items["table:customer"]["evidence"] == "被 2 个对象绑定：会员、客户"
    assert items["object:会员"]["evidence"] == "没写数据来源，按同名列对上"
    assert items["object:积分"]["evidence"] == "数据来源写的是「无」"
    assert items["attribute:订单.overdue"]["evidence"] == "带「派生」标签"
    mention = items["mention:订单.物流单号"]
    assert (mention["kind"], mention["object"], mention["attribute"], mention["evidence"]) == (
        "attribute", "订单", "物流单号", "资料第 4 页")
    # 绑定项两边都填；本体多出的项不填表
    bound = items["attribute:订单.customer_id"]
    assert (bound["table"], bound["column"], bound["object"], bound["attribute"], bound["label"]) == (
        "orders", "customer_id", "订单", "customer_id", "客户")
    assert items["attribute:订单.remark"]["table"] is None
    assert set(bound) == {"id", "kind", "category", "reason", "table", "column", "object", "attribute", "label",
                          "evidence", "candidates", "decision", "object_label"}
    # label 用人能读的名字：列注释、表注释，没有时用列名、表名
    assert bound["object_label"] == "订单" and "object_label" not in items["object:订单"]
    assert items["column:orders.paid"]["label"] == "已支付" and items["column:orders.created_at"]["label"] == "created_at"
    assert items["table:refund"]["label"] == "退款" and items["table:coupon"]["label"] == "coupon"
    assert items["mention:发票"]["label"] == "发票"
    # 排序固定：先按类别（契约顺序）再按 id
    order = ["bound", "table_extra", "ontology_extra", "mismatch"]
    keys = [(order.index(item["category"]), item["id"]) for item in result["items"]]
    assert keys == sorted(keys)
    assert reconcile.scan(root) == result


def test_tag_on_same_name_column_is_ignored_and_not_mapped(reconcile, tmp_path):
    root = workspace(tmp_path)
    put_object(root, "客户", "customer", [row("编号", "id", "是", "整数"), row("等级", "grade", rule="非库字段")])
    put_object(root, "会员", "无", [row("编号", "id", "是", "整数")])
    items = by_id(reconcile.scan(root))
    assert (items["column:customer.grade"]["category"], items["column:customer.grade"]["reason"]) == ("table_extra", "ignored")
    assert "带标签" in items["column:customer.grade"]["evidence"]
    assert items["attribute:客户.grade"]["reason"] == "extension"
    assert items["object:客户"]["category"] == "bound"


def test_no_tables_lists_only_mentions(reconcile, tmp_path):
    root = tmp_path / "ws"
    set_mode(root, "free")
    put_object(root, "积分", "无", [row("积分", "points", "是", "整数")])
    assert reconcile.scan(root)["items"] == []
    reconcile.record_mentions(root, [{"kind": "object", "name": "发票", "evidence": "资料"}])
    assert brief(reconcile.scan(root)) == {"mention:发票": ("ontology_extra", "missing_data")}


def test_schema_mode_runs_same_engine(reconcile, tmp_path):
    root = tmp_path / "ws"
    add_datasource(root, [ORDERS, CUSTOMER], [])
    set_mode(root, "schema")
    assert reconcile.generate(root)[1] == 0
    reconcile.record_mentions(root, [{"kind": "object", "name": "发票", "evidence": "资料"}])
    result = reconcile.scan(root)
    assert result["mode"] == "schema"
    assert {item["category"] for item in result["items"]} == {"bound", "ontology_extra"}
    assert result["counts"]["missing_data"] == 1 and result["counts"]["table_extra"] == 0
    # 生成的对象一列一个属性
    assert result["counts"]["bound"] == 2 + len(ORDERS["columns"]) + len(CUSTOMER["columns"])


def test_csv_table_types_and_values(reconcile, tmp_path):
    root = tmp_path / "ws"
    set_mode(root, "free")
    add_csv(root, "tickets", [["ticket_no", "level", "opened"], ["T1", "high", "2026-01-02"], ["T2", "urgent", "2026-01-03"]])
    put_object(root, "工单", "tickets", [row("编号", "ticket_no", "是"), row("级别", "level", kind="枚举", rule="取值：high / low"),
                                       row("开单", "opened", kind="整数")])
    items = by_id(reconcile.scan(root))
    assert items["attribute:工单.level"]["reason"] == "value" and "urgent" in items["attribute:工单.level"]["evidence"]
    assert items["attribute:工单.opened"]["reason"] == "type"
    assert items["object:工单"]["category"] == "bound"


# ---- 决定 ----


def test_decisions_apply_validate_and_expire(reconcile, tmp_path):
    root = workspace(tmp_path)
    before = reconcile.fingerprint(root)
    assert reconcile.set_decisions(root, [{"id": "column:orders.paid", "value": "ignored"},
                                          {"id": "table:coupon", "value": "technical"}], "user") == {"decisions": 2}
    store = json.loads(read(root, "reports/schema-decisions.json"))
    assert store["version"] == 1 and store["decisions"]["column:orders.paid"]["by"] == "user"
    assert store["decisions"]["column:orders.paid"]["value"] == "ignored" and store["decisions"]["column:orders.paid"]["fingerprint"]
    result = reconcile.scan(root)
    items = by_id(result)
    assert items["column:orders.paid"]["reason"] == "ignored"
    assert items["column:orders.paid"]["decision"] == {"value": "ignored", "by": "user"}
    assert items["table:coupon"]["reason"] == "technical" and result["counts"]["pending"] == 1
    assert reconcile.fingerprint(root) == before  # 决定不算进指纹

    snapshot = read(root, "reports/schema-decisions.json")
    bad = [([{"id": "column:orders.nope", "value": "ignored"}], "user", "column:orders.nope"),
           ([{"id": "column:orders.paid", "value": "bogus"}], "user", "column:orders.paid"),
           ([{"id": "object:订单", "value": "technical"}], "user", "object:订单"),
           ([{"id": "column:orders.paid", "value": "suggest_add"}], "user", "column:orders.paid"),
           ([{"value": "ignored"}], "user", 1)]
    for items_in, by, where in bad:
        with pytest.raises(reconcile.ReconcileError) as error:
            reconcile.set_decisions(root, [{"id": "table:refund", "value": "ignored"}, *items_in], by)
        assert error.value.item == (where if where != 1 else 2)
        assert isinstance(error.value, ValueError)
        if isinstance(where, str):
            assert where in str(error.value)
    with pytest.raises(ValueError):
        reconcile.set_decisions(root, [], "user")
    assert read(root, "reports/schema-decisions.json") == snapshot  # 出错不写

    reconcile.set_decisions(root, [{"id": "table:refund", "value": "suggest_add"}], "assistant")
    assert by_id(reconcile.scan(root))["table:refund"]["decision"] == {"value": "suggest_add", "by": "assistant"}
    reconcile.set_decisions(root, [{"id": "table:refund", "value": None}], "user")
    assert by_id(reconcile.scan(root))["table:refund"]["reason"] == "pending"

    # 表变了（coupon 加一列、paid 改类型），对应的决定作废
    coupon = {**COUPON, "columns": [*COUPON["columns"], {"name": "valid_to", "type": "date"}], "rows": [[1, "C1", "0.10", None]]}
    orders = {**ORDERS, "columns": [c if c["name"] != "paid" else {**c, "type": "varchar(1)"} for c in ORDERS["columns"]]}
    add_datasource(root, [orders, CUSTOMER, coupon, REFUND, ETL], [])
    items = by_id(reconcile.scan(root))
    assert items["table:coupon"]["reason"] == "pending" and items["table:coupon"]["decision"] is None
    assert items["column:orders.paid"]["reason"] == "pending"
    assert reconcile.fingerprint(root) != before


# ---- 助手记下的 ----


def test_mentions_validate_merge_remove_and_resolve(reconcile, tmp_path):
    root = workspace(tmp_path)
    for bad, index in (([{"kind": "table", "name": "x", "evidence": "e"}], 1),
                       ([{"kind": "object", "name": " ", "evidence": "e"}], 1),
                       ([{"kind": "object", "name": "x", "object": "订单", "evidence": "e"}], 1),
                       ([{"kind": "object", "name": "x", "evidence": "e"}, {"kind": "attribute", "name": "y"}], 2)):
        with pytest.raises(reconcile.ReconcileError) as error:
            reconcile.record_mentions(root, bad)
        assert error.value.item == index and f"第 {index} 项" in str(error.value)
    assert not (root / "reports" / "schema-decisions.json").exists()
    reconcile.record_mentions(root, [{"kind": "object", "name": "发票", "evidence": "旧"},
                                     {"kind": "object", "name": "工单", "evidence": "资料"}])
    assert reconcile.record_mentions(root, [{"kind": "object", "name": "发票", "evidence": "新"}]) == {"mentions": 2}
    assert by_id(reconcile.scan(root))["mention:发票"]["evidence"] == "新"
    reconcile.record_mentions(root, [{"kind": "object", "name": "工单", "remove": True}])
    assert "mention:工单" not in by_id(reconcile.scan(root))
    # 本体里有了就不再列
    put_object(root, "发票", "无", [row("编号", "id", "是")])
    items = by_id(reconcile.scan(root))
    assert "mention:发票" not in items and "object:发票" in items


# ---- 指纹与写结果 ----


def test_fingerprint_covers_tables_objects_and_mode(reconcile, tmp_path):
    root = workspace(tmp_path)
    first = reconcile.fingerprint(root)
    assert reconcile.fingerprint(root) == first and len(first) == 16
    (root / "ontology" / "operation" / "新操作.md").write_text(OPERATION.format(target="积分"), encoding="utf-8")
    assert reconcile.fingerprint(root) == first  # 操作不算
    put_object(root, "积分", "coupon", [row("积分", "points", "是", "整数")])
    second = reconcile.fingerprint(root)
    assert second != first
    set_mode(root, "schema")
    assert reconcile.fingerprint(root) != second


def test_mode_from_project_meta_and_argument(reconcile, tmp_path, monkeypatch):
    """主线目录有项目元数据时以它为准（flow-state 可能没有或是旧的）；内核调用时直接传对象来源。"""
    root = workspace(tmp_path, "schema")
    meta = root / ".onto-web.json"
    meta.write_text(json.dumps({"name": "合成", "schema_mode": "free"}), encoding="utf-8")
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": True}
    meta.write_text(json.dumps({"name": "合成"}), encoding="utf-8")
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": False}  # 缺字段是旧项目
    meta.write_text(json.dumps({"schema_mode": "schema"}), encoding="utf-8")
    assert reconcile.project_mode(root)["mode"] == "schema"
    monkeypatch.setenv("ONTO_SCHEMA_MODE", "free")  # 环境变量仍然优先
    assert reconcile.project_mode(root) == {"mode": "free", "explicit": True}
    monkeypatch.delenv("ONTO_SCHEMA_MODE")
    meta.unlink()
    assert reconcile.project_mode(root) == {"mode": "schema", "explicit": True}  # 再看 flow-state

    free = {"mode": "free", "explicit": True}
    result = reconcile.scan(root, mode=free)
    assert result["mode"] == "free" and result["fingerprint"] == reconcile.fingerprint(root, free)
    assert reconcile.fingerprint(root, free) != reconcile.fingerprint(root)
    assert reconcile.fingerprint(root, {"mode": "schema", "explicit": True}) == reconcile.fingerprint(root)
    reconcile.write_report(root, result)
    assert reconcile.is_current(root, free) and not reconcile.is_current(root)


def test_write_report_and_is_current(reconcile, tmp_path):
    root = workspace(tmp_path)
    assert reconcile.is_current(root) is False
    result = reconcile.scan(root)
    files = reconcile.write_report(root, result)
    assert files == ["reports/schema-reconcile.json", "reports/schema-reconcile.md"]
    assert json.loads(read(root, files[0])) == result
    markdown = read(root, files[1])
    assert markdown.startswith("# 数据表对照\n")
    assert "已绑定 8 · 表里多出 5（待判断 3） · 本体多出 6（缺数据 3） · 对不上 6" in markdown
    sections = [line for line in markdown.splitlines() if line.startswith("## ")]
    assert sections == ["## 对不上", "## 表里多出", "## 本体多出", "## 已绑定"]
    assert "- 待判断 `column:orders.paid`：orders.paid；「订单」没有对应的属性；候选 订单.is_paid（0.9）" in markdown
    assert "- 订单 ← orders（2 个属性）" in markdown
    assert "[ ]" not in markdown  # 不能被当成未处理的报告条目
    assert reconcile.is_current(root) is True
    put_object(root, "积分", "coupon", [row("积分", "points", "是", "整数")])
    assert reconcile.is_current(root) is False


# ---- 执行绑定 ----


def test_bind_attribute_renames_and_syncs_references(reconcile, tmp_path):
    root = workspace(tmp_path)
    put_object(root, "客户", "customer", [row("编号", "id", "是", "整数"), row("等级", "grade")],
               relations="- 当前对象 → 下单（id → is_paid） → [[订单]]")
    put_object(root, "订单", "orders", [row("编号", "id", "是", "整数"), row("已支付", "is_paid", kind="布尔")],
               relations="- 当前对象 → 标记（is_paid → id） → [[客户]]")
    (root / "ontology" / "operation" / "支付.md").write_text(
        "# 业务描述\n看 [[订单]].is_paid 和 订单的 is_paid，orders.is_paid 也算；客户.is_paid 不动。\n\n"
        "# 逻辑描述\n1. 按 is_paid 过滤。\n", encoding="utf-8")
    (root / "ontology" / "scripts").mkdir(parents=True)
    (root / "ontology" / "scripts" / "pay.py").write_text("def run(row):\n    return row['is_paid']\n", encoding="utf-8")
    outcome = reconcile.apply_binding(root, [{"action": "bind_attribute", "object": "订单", "attribute": "已支付",
                                              "column": "paid"}])
    assert outcome["applied"][0]["from"] == "is_paid" and outcome["applied"][0]["column"] == "paid"
    order = read(root, "ontology/object/订单.md")
    assert "| 已支付 | paid |" in order and "（paid → id）" in order
    assert "（id → paid）" in read(root, "ontology/object/客户.md")
    operation = read(root, "ontology/operation/支付.md")
    assert "[[订单]].paid" in operation and "订单的 paid" in operation and "orders.paid" in operation
    assert "客户.is_paid" in operation and "按 is_paid 过滤" in operation
    leftovers = {(item["file"], item["reason"]) for item in outcome["unmatched"]}
    assert ("ontology/scripts/pay.py", "脚本") in leftovers
    assert ("ontology/operation/支付.md", "没带对象名的引用") in leftovers
    items = by_id(reconcile.scan(root))
    assert items["attribute:订单.paid"]["category"] == "bound" and "column:orders.paid" not in items


def test_bind_object_create_attribute_and_object(reconcile, tmp_path):
    root = workspace(tmp_path)
    outcome = reconcile.apply_binding(root, [
        {"action": "bind_object", "object": "退款单", "table": "REFUND"},
        {"action": "create_attribute", "object": "退款单", "column": "reason"},
        {"action": "create_object", "table": "coupon"},
    ])
    assert [item["action"] for item in outcome["applied"]] == ["bind_object", "create_attribute", "create_object"]
    refund = read(root, "ontology/object/退款单.md")
    assert "# 数据来源\nrefund\n" in refund
    assert "| {待填写} | reason | {待填写} | 否 | 字符串 | {待填写} | 无 |" in refund
    assert outcome["applied"][2]["file"] == "ontology/object/coupon.md"
    items = by_id(reconcile.scan(root))
    assert items["object:退款单"]["category"] == "bound" and items["attribute:退款单.reason"]["category"] == "bound"
    assert items["object:coupon"]["category"] == "bound" and "table:coupon" not in items


def test_bind_object_then_attributes_when_no_column_matches_yet(reconcile, tmp_path):
    """对象刚绑到表、还没有一列对得上（按发布口径还不算绑定）时，照样能给属性绑列、加属性。"""
    root = workspace(tmp_path)
    reconcile.apply_binding(root, [
        {"action": "bind_object", "object": "积分", "table": "coupon"},
        {"action": "bind_attribute", "object": "积分", "attribute": "points", "column": "discount"},
        {"action": "create_attribute", "object": "积分", "column": "code"},
    ])
    items = by_id(reconcile.scan(root))
    assert items["object:积分"]["category"] == "bound"
    assert items["attribute:积分.discount"]["category"] == "mismatch"  # 属性是整数，列是小数
    assert items["attribute:积分.code"]["category"] == "bound" and items["column:coupon.id"]["reason"] == "pending"


def test_bind_errors_roll_back(reconcile, tmp_path):
    root = workspace(tmp_path)
    before = read(root, "ontology/object/退款单.md")
    cases = [
        ({"action": "bind_object", "object": "不存在", "table": "refund"}, "没有对象「不存在」"),
        ({"action": "bind_object", "object": "积分", "table": "nope"}, "没有数据表「nope」"),
        ({"action": "bind_attribute", "object": "订单", "attribute": "逾期", "column": "paid"}, "标签"),
        ({"action": "bind_attribute", "object": "订单", "attribute": "已支付", "column": "amount"}, "已有英文名称"),
        ({"action": "bind_attribute", "object": "积分", "attribute": "积分", "column": "id"}, "还没绑定数据表"),
        ({"action": "create_object", "table": "orders"}, "已经绑定到对象「订单」"),
        ({"action": "create_attribute", "object": "订单", "column": "amount"}, "已有英文名称"),
        ({"action": "rename"}, "action 只能是"),
    ]
    for action, message in cases:
        with pytest.raises(reconcile.ReconcileError) as error:
            reconcile.apply_binding(root, [{"action": "bind_object", "object": "退款单", "table": "refund"}, action])
        assert error.value.item == 2 and message in str(error.value), (action, str(error.value))
        assert read(root, "ontology/object/退款单.md") == before
    assert not (root / "ontology" / "object" / "coupon.md").exists()


# ---- 命令行 ----


def run_cli(root: Path, *args: str) -> tuple[int, dict]:
    env = child_environment(root)
    script = validated_script(SCRIPTS / "schema_reconcile.py", SCRIPTS, {"schema_reconcile.py"})
    result = subprocess.run([sys.executable, "-s", script, *args], cwd=root,
                            capture_output=True, text=True, timeout=60, env=env, shell=False)
    return result.returncode, json.loads(result.stdout) if result.stdout.strip() else {}


def test_cli_commands_and_exit_codes(tmp_path):
    root = workspace(tmp_path)
    code, output = run_cli(root, "report")
    assert code == 0 and output["status"] == "ok" and output["counts"]["pending"] == 3
    assert (root / "reports" / "schema-reconcile.md").is_file()
    code, output = run_cli(root, "scan", "--reason", "pending")
    assert code == 0 and {item["id"] for item in output["items"]} == {"column:orders.paid", "table:coupon", "table:refund"}
    assert output["counts"]["bound"] == 8

    code, output = run_cli(root, "decide", "--id", "object:订单", "--value", "technical")
    assert code == 2 and output["status"] == "error" and output["item"] == "object:订单"
    code, output = run_cli(root, "decide", "--id", "table:coupon")
    assert code == 2 and "成对" in output["message"]
    code, output = run_cli(root, "decide", "--id", "table:coupon", "--value", "technical", "--id", "table:refund",
                           "--value", "suggest_add")
    assert code == 0 and output["decisions"] == 2 and output["counts"]["pending"] == 1
    assert json.loads(read(root, "reports/schema-reconcile.json"))["counts"]["pending"] == 1
    code, output = run_cli(root, "decide", "--json", '[{"id": "table:coupon", "value": null}]', "--by", "user")
    assert code == 0 and output["counts"]["pending"] == 2

    code, output = run_cli(root, "mention", "--json", "{oops")
    assert code == 2 and "不是合法 JSON" in output["message"]
    code, output = run_cli(root, "mention", "--json", '[{"kind": "object", "name": "发票", "evidence": "资料"}]')
    assert code == 0 and output["counts"]["missing_data"] == 4

    code, output = run_cli(root, "bind", "--object", "订单")
    assert code == 2 and "参数组合不对" in output["message"]
    code, output = run_cli(root, "bind", "--object", "订单", "--attribute", "已支付", "--column", "paid")
    assert code == 0 and output["applied"][0]["column"] == "paid" and output["counts"]["pending"] == 1
    code, output = run_cli(root, "bind", "--table", "coupon", "--create", "--name", "优惠券")
    assert code == 0 and output["applied"][0]["file"] == "ontology/object/优惠券.md"
    code, output = run_cli(root, "decide", "--bogus")
    assert code == 2 and output["status"] == "error"


# ---- 和发布绑定同口径 ----


def test_bindings_match_package_mapping(reconcile, tmp_path):
    root = tmp_path / "ws"
    add_datasource(root, TABLES, [])
    set_mode(root, "free")
    put_object(root, "订单", "ORDERS", [row("编号", "id", "是")])                          # 不分大小写
    put_object(root, "客户", "客户资料来自 `customer` 表", [row("编号", "id", "是")])     # 说明句里的表名
    put_object(root, "会员", "", [row("编号", "id", "是"), row("等级", "grade")])        # 2 列同名推断
    put_object(root, "优惠", "", [row("编号", "id"), row("码", "code"), row("折扣", "discount")])
    put_object(root, "两可", "", [row("编号", "id"), row("原因", "reason"), row("码", "code")])  # 并列第一不猜
    put_object(root, "主键外", "", [row("号", "no", "是"), row("码", "code"), row("折扣", "discount")])  # 主键列不在表里
    put_object(root, "无表", "无", [row("编号", "id"), row("等级", "grade")])            # 写了「无」不推断
    put_object(root, "错名", "nope", [row("编号", "id")])
    put_object(root, "只有标签", "customer", [row("等级", "grade", rule="派生：由 [[x]] 写入")])  # 一列都对不上
    put_object(root, "一列", "", [row("编号", "id")])                                     # 不到 2 列不推断
    tables = {table["name"]: [column["name"] for column in table["columns"]] for table in TABLES}
    expected = {key: item["table"] for key, item in package_mapping.resolve_object_tables(root, tables)["objects"].items()}
    objects = reconcile._object_docs(root)
    found = {stem: item["table"] for stem, item in reconcile.resolve_bindings(objects, reconcile.load_tables(root)).items()}
    assert found == expected
    assert expected == {"订单": "orders", "客户": "customer", "会员": "customer", "优惠": "coupon", "两可": "",
                        "主键外": "", "无表": "", "错名": "", "只有标签": "", "一列": ""}
