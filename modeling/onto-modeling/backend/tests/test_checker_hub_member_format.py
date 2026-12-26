"""ontology_checker 兼容 Hub 知识包成员格式：`# 字段`（别名列）与 `# 关系`（关系表）。

存量 Hub 知识包用 `# 字段` 表和 `# 关系` 表声明属性与关系；规则检查器与元模型、MCP 同口径读取，
不能把关系表里已声明的源/目标关联字段当成未声明，也不能丢掉 `# 字段` 表的别名。
"""
import dataclasses
import importlib
from pathlib import Path

import pytest

from app import config

SCRIPTS = Path(config.ASSETS_DIR) / "workspace-toolkit" / "scripts"


@pytest.fixture
def checker(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("ontology_checker")


@pytest.fixture
def semantics(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("field_semantics")


HUB_OBJECT = """# 对象描述
{name}。

# 对象别名
无

# 英文名称
{name}

# 数据来源
{table}

# 字段

| 字段 key | 中文名 | 类型 | 必填 | 业务说明 | 别名 | 属性规则 |
| --- | --- | --- | --- | --- | --- | --- |
{rows}

# 关系

{relations}
"""

HUB_FIELDS_HEADER = "| 关系 | 目标 | 说明 | 证据 | 源关联字段 | 目标关联字段 |\n| --- | --- | --- | --- | --- | --- |\n"

OPERATION_DOC = """# 业务描述
合成操作。

# 与operation的关联
无

# 与object的关联
[[A]]、[[B]]

# 输入
无

# 输出
无

# 逻辑描述
{logic}
"""


def write_object(ontology: Path, name: str, table: str, rows: list[str], relations: str = "") -> Path:
    ontology.joinpath("object").mkdir(parents=True, exist_ok=True)
    path = ontology / "object" / f"{name}.md"
    path.write_text(
        HUB_OBJECT.format(name=name, table=table, rows="\n".join(rows), relations=relations),
        encoding="utf-8",
    )
    return path


def write_operation(ontology: Path, logic: str) -> None:
    ontology.joinpath("operation").mkdir(parents=True, exist_ok=True)
    (ontology / "operation" / "操作.md").write_text(OPERATION_DOC.format(logic=logic), encoding="utf-8")


def issues_of(checker, ontology: Path, *categories: str) -> list[dict]:
    got = [dataclasses.asdict(i) for i in checker.run_checks(ontology)]
    return [i for i in got if i["category"] in categories]


def two_objects(ontology: Path, relation_table: str, *, alias_a: str = "无", alias_b: str = "无") -> None:
    """A 的 `# 关系` 表声明指向 B 的关系；B 只有字段表。"""
    write_object(ontology, "A", "表A", ["| a_id | 编号 | 字符串 | 是 | 主键 | " + alias_a + " |  |"],
                 HUB_FIELDS_HEADER + relation_table)
    write_object(ontology, "B", "表B", ["| b_id | 编号 | 字符串 | 是 | 主键 | " + alias_b + " |  |"])


def test_relation_table_join_clears_field_equivalence_error(checker, semantics, tmp_path: Path):
    ontology = tmp_path / "ontology"
    two_objects(ontology, "| defect_device | [[B]] | 设备 | 证据 | a_id | b_id |\n")
    write_operation(ontology, "按 a_id 与 b_id 关联核对。")

    assert issues_of(checker, ontology, "字段关联") == []
    report = semantics.joins_report(tmp_path)
    pairs = {(j["source"], j["source_field"], j["target"], j["target_field"]) for j in report["joins"]}
    assert ("A", "a_id", "B", "b_id") in pairs


def test_relation_table_invalid_join_field_is_flagged(checker, tmp_path: Path):
    ontology = tmp_path / "ontology"
    two_objects(ontology, "| defect_device | [[B]] | 设备 | 证据 | a_id | no_such_column |\n")
    write_operation(ontology, "读取对象。")

    messages = [i["message"] for i in issues_of(checker, ontology, "关联字段")]
    assert len(messages) == 1
    assert "no_such_column" in messages[0] and "英文名称" in messages[0]


def test_relation_table_cross_table_without_join_is_flagged(checker, tmp_path: Path):
    ontology = tmp_path / "ontology"
    two_objects(ontology, "| defect_device | [[B]] | 设备 | 证据 |  |  |\n")
    write_operation(ontology, "读取对象。")

    messages = [i["message"] for i in issues_of(checker, ontology, "关联字段")]
    assert any("未声明关联字段" in message for message in messages)


def test_relation_table_header_variants_and_escaped_pipe(checker, tmp_path: Path):
    ontology = tmp_path / "ontology"
    two_objects(ontology, "| defect_device | [[B]] | a \\| b | 证据 | a_id | b_id |\n")
    write_operation(ontology, "按 a_id 与 b_id 关联核对。")

    assert issues_of(checker, ontology, "字段关联", "关联字段") == []
    doc = checker.load_doc(ontology / "object" / "A.md", "object")
    relations = checker._object_relations(doc)
    assert [(source, name, target, note) for _, source, name, target, note in relations] == [
        ("A", "defect_device", "B", "a_id → b_id")]
    table = ("| 关系名 | 目标对象 | 说明 | 证据 | 源关联字段 | 目标关联字段 |\n"
             "| --- | --- | --- | --- | --- | --- |\n"
             "| defect_device | [[B]] | 设备 | 证据 | a_id | b_id |\n")
    two_objects(ontology, table)
    assert issues_of(checker, ontology, "字段关联", "关联字段") == []


def test_relation_table_and_relation_list_same_relation_not_duplicated(checker, tmp_path: Path):
    ontology = tmp_path / "ontology"
    two_objects(
        ontology,
        "| defect_device | [[B]] | 设备 | 证据 | a_id | b_id |\n\n"
        "# 关联对象\n- 当前对象 → defect_device（a_id → b_id） → [[B]]\n",
    )
    write_operation(ontology, "读取对象。")

    assert issues_of(checker, ontology, "重复关系") == []


def test_field_table_alias_column_enters_field_index(checker, tmp_path: Path):
    ontology = tmp_path / "ontology"
    path = write_object(ontology, "A", "表A", ["| a_id | 编号 | 字符串 | 是 | 主键 | 设备编码 |  |"])
    doc = checker.load_doc(path, "object")
    assert doc.attribute_rows[0]["属性别名"] == "设备编码"
    index = checker._field_index({"A": doc}, {})
    assert index.names["A"]["设备编码"] == "a_id"


def test_field_table_alias_column_supports_equivalence_check(checker, tmp_path: Path):
    ontology = tmp_path / "ontology"
    two_objects(ontology, "", alias_a="设备编号", alias_b="设备编码")
    write_operation(ontology, "按 设备编号 与 设备编码 关联核对。")

    issues = issues_of(checker, ontology, "字段关联")
    assert len(issues) == 1 and issues[0]["severity"] == "错误"
    assert "A.a_id" in issues[0]["message"] and "B.b_id" in issues[0]["message"]


def test_field_semantics_reads_alias_column_directly(semantics):
    index = semantics.build_field_index({
        "A": {"qualifiers": [], "rows": [{"英文名称": "a_id", "中文名称": "编号", "别名": "设备编码"}]},
    })
    assert index.names["A"]["设备编码"] == "a_id"
