"""Synthetic regression for first-level and legacy second-level form sections."""

import pytest

from app.services import studio, studio_form
from tests.test_i1_studio_form import api, entry, put_form  # noqa: F401


def rule_text(level):
    sections = [("规则描述", "合成规则说明\n\n补充说明"), ("规则类型", "校验约束"),
                ("适用对象", "无"), ("约束表达", "value > 0"), ("违反处置", "拒绝执行"),
                ("来源", "research/source_demo.md#rule_demo"),
                ("原始资料来源", "- `resource/others/source_demo.md#L2`"), ("例外情况", "无")]
    return ("# rule_demo\n\n" if level == 2 else "") + "\n\n".join(
        f"{'#' * level} {title}\n{content}" for title, content in sections) + "\n"


@pytest.mark.parametrize("level", [1, 2])
def test_rule_sections_survive_form_round_trip_and_targeted_edit(level):
    text = rule_text(level)
    sections = studio.parse_sections(text)
    current = {"kind": "rule", "key": "rule_demo", "name": "rule_demo", "description": "合成规则说明",
               "sections": [{**section, "content_md": section["content"]} for section in sections]}
    base = studio_form.form_from_entry(current)
    assert set(base["sections"]) == {section["title"] for section in sections}
    assert "原始资料来源" in base["sections"]
    assert studio_form.render(text, "rule", "rule_demo", base, base) == text
    form = studio_form.normalize({"sections": {"来源": "research/revised_demo.md#rule_demo"}}, base)
    changed = studio_form.render(text, "rule", "rule_demo", base, form)
    assert changed == text.replace("research/source_demo.md#rule_demo", "research/revised_demo.md#rule_demo")
    assert form["sections"]["原始资料来源"] == base["sections"]["原始资料来源"]


def test_old_draft_keeps_missing_sections_and_explicit_clear():
    base = studio_form.form_from_entry({"sections": [
        {"level": 1, "title": "来源", "content_md": "合成来源"},
        {"level": 1, "title": "原始资料来源", "content_md": "resource/others/source_demo.md#L2"}]})
    form = studio_form.normalize({"sections": {"来源": ""}}, base)
    assert form["sections"] == {**base["sections"], "来源": ""}


@pytest.mark.parametrize("level", [1, 2])
def test_api_returns_sections_and_preserves_source_when_saving(api, level):
    client, pid, root = api
    text = rule_text(level)
    target = root / "ontology/rule/rule_demo.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    current = entry(client, pid, "rule:rule_demo")
    form = studio_form.form_from_entry(current)
    assert form["sections"]["原始资料来源"] == "- `resource/others/source_demo.md#L2`"
    response = put_form(client, pid, "rule:rule_demo", form, current["revision"])
    assert response.status_code == 200, response.text
    assert response.json()["draft"]["content"] == text
    form["sections"]["约束表达"] = "value >= 1"
    response = put_form(client, pid, "rule:rule_demo", form, current["revision"])
    assert response.status_code == 200, response.text
    assert response.json()["draft"]["content"] == text.replace("value > 0", "value >= 1")


def test_attribute_rule_edit_preserves_other_cells_and_older_client_payload(api):
    from tests.test_i1_studio_form import STORE

    client, pid, root = api
    current = entry(client, pid, "object:门店")
    form = studio_form.form_from_entry(current)
    assert form["fields"][1]["rules"] == "必填"
    for field in form["fields"]:
        field.pop("rules")
    unchanged = put_form(client, pid, "object:门店", form, current["revision"])
    assert unchanged.status_code == 200
    assert unchanged.json()["draft"]["content"] == STORE
    form["fields"][1]["rules"] = "非库字段：合成备注，不读取业务表"
    changed = put_form(client, pid, "object:门店", form, current["revision"])
    assert changed.status_code == 200, changed.text
    expected = STORE.replace("| 门店名称 | store_name | 展示名 | 否 | 字符串 | 无 | 必填 |",
                             "| 门店名称 | store_name | 展示名 | 否 | 字符串 | 无 | 非库字段：合成备注，不读取业务表 |")
    assert changed.json()["draft"]["content"] == expected
    assert (root / "ontology/object/门店.md").read_text(encoding="utf-8") == STORE


@pytest.mark.parametrize("changed", [0, 1])
def test_legacy_table_rule_column_keeps_all_rows_aligned(changed):
    text = ("# 对象属性清单\n\n| 中文名称 | 英文名称 | 类型 |\n| --- | --- | --- |\n"
            "| 编号 | item_id | 字符串 |\n| 备注 | note | 字符串 |\n")
    fields = [{"name": "编号", "column": "item_id", "type": "字符串", "rules": ""},
              {"name": "备注", "column": "note", "type": "字符串", "rules": ""}]
    fields[changed]["rules"] = "非库字段：合成测试"
    result = studio_form._apply_fields(text, fields)
    rows = [studio_form._table_cells(line) for line in result.splitlines() if line.startswith("|")]
    assert all(len(row) == 4 for row in rows)
    assert rows[2][:3] == ["编号", "item_id", "字符串"]
    assert rows[3][:3] == ["备注", "note", "字符串"]
    assert rows[changed + 2][3] == fields[changed]["rules"]
    assert rows[3 - changed][3] == ""


def test_legacy_table_without_rule_changes_keeps_original_bytes():
    text = ("# 对象属性清单\n\n| 中文名称 | 英文名称 | 类型 |\n| :--- | ---: | --- |\n"
            "|  编号  | item_id | 字符串 |\n")
    fields = [{"name": "编号", "column": "item_id", "type": "字符串", "rules": ""}]
    assert studio_form._apply_fields(text, fields) == text
