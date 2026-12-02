"""Member identity and lossless locations; every document below is synthetic."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[2] / "assets" / "workspace-toolkit" / "scripts"
_SPEC = importlib.util.spec_from_file_location("synthetic_member_model", SCRIPTS / "onto_metamodel.py")
mm = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = mm
_SPEC.loader.exec_module(mm)


def object_text(*, label="合成编号", key="demo_id", relation="无", note="合成对象说明"):
    return (
        f"# 对象描述\n{note}\n\n# 对象属性清单\n"
        "| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        f"| {label} | {key} | 合成属性 | 是 | 字符串 | 无 | 无 |\n\n"
        f"# 关联对象\n{relation}\n"
    )


def test_display_name_change_preserves_identity_but_changes_content():
    before = mm.parse_member_view(object_text(), "object_a")
    after = mm.parse_member_view(object_text(label="合成标识"), "object_a")
    assert before["valid"] and after["valid"]
    assert before["attributes"].keys() == after["attributes"].keys() == {"demo_id"}
    assert before["attributes"]["demo_id"] != after["attributes"]["demo_id"]
    assert before["body"] == after["body"]


def test_english_name_change_is_removed_and_added_member():
    before = mm.parse_member_view(object_text(), "object_a")
    after = mm.parse_member_view(object_text(key="other_id"), "object_a")
    assert set(before["attributes"]) - set(after["attributes"]) == {"demo_id"}
    assert set(after["attributes"]) - set(before["attributes"]) == {"other_id"}


@pytest.mark.parametrize("header", ["英文名称", "字段 key", "字段key", "field key", "KEY"])
def test_header_aliases_and_column_reordering(header):
    text = f"# 字段\n| 类型 | {header} | 中文名 |\n| --- | --- | --- |\n| 字符串 | demo_id | 合成编号 |\n"
    view = mm.parse_member_view(text, "object_a")
    assert view["valid"]
    assert view["attributes"] == {"demo_id": {"type": "字符串", "key": "demo_id", "cn": "合成编号"}}


def test_relation_identity_normalizes_both_endpoint_documents():
    left = mm.parse_member_view(object_text(relation="- 当前对象 → 包含（demo_id → parent_id） → [[object_b]]"), "object_a")
    right = mm.parse_member_view(object_text(relation="- [[object_a]] -> 包含（demo_id → parent_id） -> 当前对象名"), "object_b")
    assert left["valid"] and right["valid"]
    identity = ("object_a", "包含", "object_b")
    assert set(left["relations"]) == set(right["relations"]) == {identity}
    assert left["relations"][identity] == right["relations"][identity]


def test_different_relations_between_same_objects_are_separate():
    view = mm.parse_member_view(object_text(relation="- 当前对象 → 包含 → [[object_b]]\n- 当前对象 → 参考 → [[object_b]]"), "object_a")
    assert view["valid"]
    assert len(view["relations"]) == 2


def test_relation_notes_are_protected_body_and_member_notes_are_values():
    view = mm.parse_member_view(object_text(relation="- 当前对象 → 包含（demo_id → parent_id） → [[object_b]]\n> 合成关系说明"), "object_a")
    assert view["valid"]
    assert view["relations"][("object_a", "包含", "object_b")]["note"] == "demo_id → parent_id"
    assert ("关联对象", "> 合成关系说明") in view["body"]


def test_duplicate_english_key_is_an_explicit_failure():
    text = object_text().replace("\n\n# 关联对象", "\n| 第二合成名 | demo_id | 其他含义 | 否 | 整数 | 无 | 无 |\n\n# 关联对象")
    view = mm.parse_member_view(text, "object_a")
    assert not view["valid"]
    assert view["errors"][0]["code"] == "duplicate_member"
    assert view["attributes"]["demo_id"]["cn"] == "合成编号"


def test_duplicate_relation_is_not_silently_overwritten():
    view = mm.parse_member_view(object_text(relation="当前对象 → 包含 → [[object_b]]\n[[object_a]] → 包含 → [[object_b]]"), "object_a")
    assert not view["valid"]
    assert any(error["code"] == "duplicate_member" for error in view["errors"])


def test_template_placeholders_and_empty_members_are_valid():
    text = object_text(label="{待填写}", key="{待填写}", relation="- 当前对象 → {待填写：关系名}（{源字段} → {目标字段}） → [[{目标对象}]]")
    view = mm.parse_member_view(text, "object_a")
    assert view["valid"]
    assert not view["attributes"] and not view["relations"]
    assert mm.parse_member_view("# 对象属性清单\n\n# 关联对象\n无\n", "object_a")["valid"]


def test_empty_member_placeholders_do_not_block_first_local_member():
    before = mm.parse_member_view("# 对象属性清单\n无\n# 关联对象\n无\n", "object_a")
    after = mm.parse_member_view("# 对象属性清单\n| 英文名称 | 类型 |\n| --- | --- |\n| demo_id | 字符串 |\n# 关联对象\n无\n", "object_a")
    assert before["valid"] and after["valid"]
    assert before["body"] == after["body"] == []


@pytest.mark.parametrize("text,code", [
    ("# 对象属性清单\n| 中文名称 | 类型 |\n| --- | --- |\n| 合成名 | 字符串 |", "invalid_member_header"),
    ("# 对象属性清单\n| 英文名称 | 类型 |\n| demo_id | 字符串 |", "invalid_table_separator"),
    ("# 对象属性清单\n| 英文名称 | 类型 |\n| --- | --- |\n| demo_id |", "invalid_member_row"),
    ("# 对象属性清单\n| 英文名称 | 类型 |\n| --- | --- |\n| | 字符串 |", "missing_member_key"),
    ("# 关联对象\n当前对象 → 包含（demo_id → [[object_b]]", "invalid_relation"),
    ("# 关联对象\n不是关系声明", "invalid_relation"),
])
def test_malformed_members_fail_closed(text, code):
    view = mm.parse_member_view(text, "object_a")
    assert not view["valid"]
    assert any(error["code"] == code for error in view["errors"])


def test_raw_locations_preserve_crlf_and_escaped_cells():
    text = object_text(label="合成\\|编号").replace("\n", "\r\n")
    view = mm.parse_member_view(text, "object_a")
    assert view["valid"]
    assert view["attributes"]["demo_id"]["cn"] == "合成|编号"
    member = view["members"][("attribute", "demo_id")]
    assert member["raw"] == text.splitlines(keepends=True)[member["line"] - 1]
    assert member["raw"].endswith("\r\n")


def test_document_title_and_unknown_sections_remain_protected_body():
    text = "# 合成标题\n\n" + object_text().replace("# ", "## ") + "\n## 合成附加说明\n保持正文\n"
    view = mm.parse_member_view(text, "object_a")
    assert view["valid"]
    assert ("", "# 合成标题") in view["body"]
    assert ("合成附加说明", "保持正文") in view["body"]
    assert "demo_id" in view["attributes"]


def test_standard_relation_table_retains_declared_fields():
    text = "# 关系\n| 关系 | 目标 | 说明 | 证据 | 源关联字段 | 目标关联字段 |\n| --- | --- | --- | --- | --- | --- |\n| 包含 | [[object_b]] | 合成说明 | 合成依据 | demo_id | parent_id |\n"
    view = mm.parse_member_view(text, "object_a")
    assert view["valid"]
    assert view["relations"][("object_a", "包含", "object_b")] == {
        "note": "合成说明", "evidence": "合成依据", "source_join": "demo_id", "target_join": "parent_id",
    }


def test_member_examples_in_code_fences_remain_body():
    text = "# 对象属性清单\n```markdown\n| 英文名称 | 类型 |\n| --- | --- |\n| sample_id | 字符串 |\n```\n# 关联对象\n```text\n当前对象 → 包含 → [[object_b]]\n```\n"
    view = mm.parse_member_view(text, "object_a")
    assert view["valid"]
    assert not view["attributes"] and not view["relations"]
    assert "sample_id" in view["body"][0][1]
    assert "[[object_b]]" in view["body"][1][1]


def test_unclosed_member_fence_is_a_parse_failure():
    view = mm.parse_member_view("# 关联对象\n```text\n当前对象 → 包含 → [[object_b]]", "object_a")
    assert not view["valid"]
    assert view["errors"][0]["code"] == "unclosed_member_fence"


def test_relation_endpoint_disagreement_remains_visible_to_comparison():
    left = mm.parse_member_view(object_text(relation="当前对象 → 包含（demo_id → parent_id） → [[object_b]]"), "object_a")
    right = mm.parse_member_view(object_text(relation="[[object_a]] → 包含（other_id → parent_id） → 当前对象"), "object_b")
    assert left["valid"] and right["valid"]
    assert left["relations"].keys() == right["relations"].keys()
    assert left["relations"] != right["relations"]


def test_legacy_document_api_still_keys_rows_by_first_column():
    before = mm.parse_document("object", object_text())
    after = mm.parse_document("object", object_text(label="合成新名称"))
    assert set(before["rows"]["对象属性清单"]) == {"合成编号"}
    assert set(after["rows"]["对象属性清单"]) == {"合成新名称"}
