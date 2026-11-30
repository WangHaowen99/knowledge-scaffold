"""Synthetic three-way merge cases; no real package or business data."""

import json

import pytest

from app.services.dependencies.merge import merge_files
from app.services.packs import contracts

DOC = (
    "# 对象描述\n\n合成对象\n\n# 对象属性清单\n\n"
    "| 中文名称 | 英文名称 | 类型 | 描述 |\n| --- | --- | --- | --- |\n"
    "| 编号 | item_id | string | 合成编号 |\n\n# 关联对象\n\n无\n"
)
FIELD = "| 名称 | item_name | string | 合成名称 |\n"
PATH = "object/item_a.md"


def merge(old=DOC, new=DOC, local=DOC, **kwargs):
    return merge_files({PATH: old.encode()}, {PATH: new.encode()}, {PATH: local.encode()},
                       contracts.default().onto_metamodel, **kwargs)


def test_disjoint_upstream_and_local_members_are_preserved():
    local = DOC.replace("\n\n# 关联对象", "\n" + FIELD + "\n# 关联对象")
    result = merge(new=DOC.replace("合成编号", "new definition"), local=local)
    assert not result["conflicts"]
    assert FIELD.strip().encode() in result["files"][PATH]
    assert b"new definition" in result["files"][PATH]
    assert "item_name" in contracts.default().onto_metamodel.parse_member_view(result["files"][PATH].decode())["attributes"]


def test_conflicting_customization_requires_explicit_choice():
    result = merge(new=DOC.replace("合成编号", "upstream"), local=DOC.replace("合成编号", "local"), level="retain")
    conflict = result["conflicts"][0]
    assert conflict["kind"] == "modified_member"
    assert conflict["choices"] == ["upstream", "local", "manual"]
    resolved = merge(new=DOC.replace("合成编号", "upstream"), local=DOC.replace("合成编号", "local"),
                     level="retain", choices={conflict["id"]: "local"})
    assert not resolved["conflicts"]
    assert b"local" in resolved["files"][PATH]


def test_same_key_additions_never_silently_change_ownership():
    result = merge_files({}, {PATH: DOC.encode()}, {PATH: DOC.encode()}, contracts.default().onto_metamodel)
    assert result["conflicts"][0]["kind"] == "added_key"


def test_explicit_equal_override_is_not_lost_on_next_upstream_change():
    member = json.dumps(["attributes", "item_id"], ensure_ascii=False)
    records = {"record": {"path": "ontology/" + PATH, "member": member}}
    result = merge(new=DOC.replace("合成编号", "upstream"), level="retain", overrides=records)
    assert result["conflicts"][0]["kind"] == "modified_member"


def test_upstream_delete_of_referenced_entry_requires_choice():
    result = merge_files({PATH: DOC.encode()}, {}, {PATH: DOC.encode(), "rule/local.md": b"[[item_a]]"},
                         contracts.default().onto_metamodel)
    assert result["conflicts"][0]["kind"] == "deleted_modified_or_referenced"
    resolved = merge_files({PATH: DOC.encode()}, {}, {PATH: DOC.encode(), "rule/local.md": b"[[item_a]]"},
                          contracts.default().onto_metamodel, choices={PATH: "local"})
    assert not resolved["conflicts"]
    assert PATH in resolved["files"]


def test_extension_cannot_resolve_new_inherited_key_with_local_override():
    result = merge_files({}, {PATH: DOC.encode()}, {PATH: DOC.replace("合成编号", "local").encode()},
                         contracts.default().onto_metamodel, choices={PATH: "local"}, level="readonly")
    assert result["conflicts"][0]["choices"] == ["upstream", "rename"]


def test_rename_local_collision_preserves_both_and_rejects_occupied_key():
    model = contracts.default().onto_metamodel
    result = merge_files({}, {PATH: DOC.encode()}, {PATH: DOC.replace("合成编号", "local").encode()}, model,
        choices={PATH: {"action": "rename", "key": "item_local"}})
    assert not result["conflicts"]
    assert result["files"][PATH] == DOC.encode()
    assert b"local" in result["files"]["object/item_local.md"]
    with pytest.raises(Exception, match="已存在"):
        merge_files({}, {PATH: DOC.encode()}, {PATH: DOC.encode()}, model,
                    choices={PATH: {"action": "rename", "key": "item_a"}})


def test_manual_candidate_keeps_conflict_review_and_full_file():
    upstream, local = DOC.replace("合成编号", "upstream"), DOC.replace("合成编号", "local")
    conflict = merge(new=upstream, local=local, level="retain")["conflicts"][0]
    content = DOC.replace("合成编号", "resolved manually")
    result = merge(new=upstream, local=local, level="retain", choices={conflict["id"]: "manual"}, edits={PATH: content})
    assert not result["conflicts"]
    assert result["files"][PATH] == content.encode()
    assert result["review"][0]["candidate"] == content


def test_merge_renders_reordered_columns_without_changing_meaning():
    upstream = DOC.replace("中文名称 | 英文名称 | 类型 | 描述", "英文名称 | 类型 | 描述 | 中文名称")
    upstream = upstream.replace("编号 | item_id | string | 合成编号", "item_id | string | upstream | 编号")
    local = DOC.replace("\n\n# 关联对象", "\n" + FIELD + "\n# 关联对象")
    result = merge(new=upstream, local=local)
    view = contracts.default().onto_metamodel.parse_member_view(result["files"][PATH].decode(), "item_a")
    assert view["valid"]
    assert view["attributes"]["item_name"]["cn"] == "名称"
    assert view["attributes"]["item_name"]["desc"] == "合成名称"


def test_renaming_local_item_migrates_only_local_explicit_links():
    model = contracts.default().onto_metamodel
    result = merge_files({}, {PATH: DOC.encode(), "rule/upstream.md": b"[[item_a]]"},
        {PATH: DOC.encode(), "rule/local.md": b"[[ontology/object/item_a.md#section|alias]]"}, model,
        choices={PATH: {"action": "rename", "key": "item_local"}})
    assert result["files"]["rule/local.md"] == b"[[ontology/object/item_local.md#section|alias]]"
    assert result["files"]["rule/upstream.md"] == b"[[item_a]]"
    assert result["resolutions"][0]["reference_changes"] == ["rule/local.md"]
