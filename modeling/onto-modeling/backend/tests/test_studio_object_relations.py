"""Synthetic regression: reciprocal references must preserve a directed object relation."""

import pytest

from app.services import studio_form
from tests.test_i1_studio_form import api, entry, put_form  # noqa: F401 - shared isolated API fixture


@pytest.mark.parametrize("kind,target,expected", [
    ("object", "object:object_b", ["object:object_b"]),
    ("object", "operation:operation_a", []),
    ("operation", "object:object_b", ["object:object_b"]),
    ("operation", "operation:operation_b", []),
    ("operation", "rule:rule_b", []),
])
def test_form_preserves_object_relations_without_changing_other_projections(kind, target, expected):
    ref = {"id": target}
    current = {"kind": kind, "relations": {"declared": [{"target": ref}, {"target": ref}]},
               "backlinks": [{"source": ref}]}
    assert studio_form.form_from_entry(current)["relations"] == expected


@pytest.mark.parametrize("role", ["输入数据的对象", "输出数据的对象", "支撑数据的对象"])
def test_operation_declared_object_roles_survive_api_round_trip(api, role):
    client, pid, root = api
    text = (f"# 业务描述\nSynthetic operation.\n\n# 与object的关联\n- {role}：[[区域]]\n\n"
            "# 与operation的关联\n无\n\n# 输入\n无\n\n# 输出\n无\n\n# 逻辑描述\n1. 返回已有数据。\n")
    operation = root / "ontology/operation/operation_a.md"
    operation.write_text(text, encoding="utf-8")
    # Reciprocal links remain traceability; they must not hide the operation's declaration.
    target = root / "ontology/object/区域.md"
    target.write_text(target.read_text(encoding="utf-8") + "\n# 备注\n[[operation_a]]\n", encoding="utf-8")
    current = entry(client, pid, "operation:operation_a")
    assert "object:区域" in [item["source"]["id"] for item in current["backlinks"]]
    form = studio_form.form_from_entry(current)
    assert form["relations"] == ["object:区域"]
    saved = put_form(client, pid, current["id"], form, current["revision"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["draft"]["content"] == text
    assert operation.read_text(encoding="utf-8") == text


def test_operation_backlink_without_declaration_is_not_added_to_form(api):
    client, pid, root = api
    target = root / "ontology/object/区域.md"
    target.write_text(target.read_text(encoding="utf-8") + "\n# 备注\n[[补货下单]]\n", encoding="utf-8")
    current = entry(client, pid, "operation:补货下单")
    assert "object:区域" in [item["source"]["id"] for item in current["backlinks"]]
    assert "object:区域" not in studio_form.form_from_entry(current)["relations"]


def test_api_round_trip_keeps_reciprocal_relation_once(api):
    client, pid, root = api
    object_a, object_b = "object_a", "object_b"
    declaration = "- 当前对象 → links_to（demo_id → demo_id） → [[object_b]]"
    mirrored = "- [[object_a]] → links_to（demo_id → demo_id） → 当前对象"
    template = (
        "# 对象描述\nSynthetic object.\n\n# 对象属性清单\n"
        "| 中文名称 | 英文名称 | 描述 | 主键 | 类型 | 属性别名 | 属性规则 |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| 合成编号 | demo_id | Synthetic key | 是 | 字符串 | 无 | 无 |\n\n"
        "# 关联对象\n{relation}\n"
    )
    text_a = template.format(relation=declaration)
    text_b = template.format(relation=mirrored)
    path_a = root / "ontology/object/object_a.md"
    path_b = root / "ontology/object/object_b.md"
    path_a.write_text(text_a, encoding="utf-8")
    path_b.write_text(text_b, encoding="utf-8")

    current = entry(client, pid, f"object:{object_a}")
    assert any(item["source"]["id"] == f"object:{object_b}" for item in current["backlinks"])
    form = studio_form.form_from_entry(current)
    assert form["relations"] == [f"object:{object_b}"]
    saved = put_form(client, pid, f"object:{object_a}", form, current["revision"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["draft"]["content"] == text_a

    # Editing another field must not append a second, generic relation.
    form["description"] = "Synthetic revised description."
    changed = put_form(client, pid, f"object:{object_a}", form, current["revision"])
    assert changed.status_code == 200, changed.text
    changed_text = changed.json()["draft"]["content"]
    assert changed_text.count(declaration) == 1
    assert changed_text.split("# 关联对象")[1] == text_a.split("# 关联对象")[1]
    assert studio_form.form_from_entry(entry(client, pid, f"object:{object_b}"))["relations"] == []
    assert path_a.read_text(encoding="utf-8") == text_a
    assert path_b.read_text(encoding="utf-8") == text_b
