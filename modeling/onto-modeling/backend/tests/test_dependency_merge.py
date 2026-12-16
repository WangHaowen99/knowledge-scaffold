"""Synthetic three-way merge cases; no real package or business data."""

import json

import pytest

from app.services.dependencies.merge import merge_files
from app.services.packs import contracts
from app.services.workspace.errors import WorkspaceError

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


@pytest.mark.parametrize("choice, expected", [("upstream", b"upstream rule"), ("local", b"local rule")])
def test_changing_manual_choice_ignores_the_old_draft(choice, expected):
    path = "rule/rule_a.md"
    result = merge_files(
        {path: b"baseline rule"}, {path: b"upstream rule"}, {path: b"local rule"},
        contracts.default().onto_metamodel, level="retain",
        choices={path: choice}, edits={path: "old synthetic draft"},
    )
    assert not result["conflicts"]
    assert result["resolutions"][0]["choice"] == choice
    assert result["files"][path] == expected


def test_manual_file_draft_respects_an_explicit_member_choice():
    old = DOC.replace("\n\n# 关联对象", "\n" + FIELD + "\n# 关联对象")
    upstream = old.replace("合成编号", "upstream id").replace("合成名称", "upstream name")
    local = old.replace("合成编号", "local id").replace("合成名称", "local name")
    conflicts = merge(old=old, new=upstream, local=local, level="retain")["conflicts"]
    id_conflict, name_conflict = [item["id"] for item in conflicts]
    choices = {id_conflict: "upstream", name_conflict: "manual"}
    draft = local.replace("local name", "reviewed name")
    result = merge(old=old, new=upstream, local=local, level="retain", choices=choices, edits={PATH: draft})
    assert not result["conflicts"]
    assert result["files"][PATH].decode() == draft.replace("local id", "upstream id")


def test_unselected_draft_does_not_change_conflict_free_file():
    assert merge(edits={PATH: "unselected draft"})["files"][PATH] == DOC.encode()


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


def test_override_records_retain_unchanged_ambiguous_legacy_object(tmp_path):
    from app.services.dependencies.operations import merged_records

    ambiguous = DOC.replace("item_id", "无").encode()
    previous = {"format": 1, "overrides": {}}
    result = merged_records(tmp_path, "public", {"release_id": "release_b"},
                            {PATH: ambiguous}, {PATH: ambiguous}, previous, [])
    assert result == previous


def test_override_records_still_reject_changed_ambiguous_object(tmp_path):
    from app.services.dependencies.operations import merged_records
    from app.services.workspace.errors import WorkspaceError

    ambiguous = DOC.replace("item_id", "无").encode()
    with pytest.raises(WorkspaceError, match="无法解析本地覆盖成员"):
        merged_records(tmp_path, "public", {"release_id": "release_b"},
                       {PATH: ambiguous}, {PATH: ambiguous + b"changed"},
                       {"format": 1, "overrides": {}}, [])


def test_ambiguous_object_recovery_uses_valid_target_and_keeps_reviewed_local_fields():
    duplicate = DOC.replace("\n\n# 关联对象", "\n| 重复 | item_id | string | 合成重复 |\n\n# 关联对象")
    extended = duplicate.replace("\n\n# 关联对象", "\n" + FIELD + "\n# 关联对象")
    corrected = DOC.replace("\n\n# 关联对象", "\n" + FIELD + "\n# 关联对象")
    for old in (DOC, duplicate):
        unresolved = merge(old=old, new=DOC, local=extended, level="retain")
        conflict = unresolved["conflicts"][0]
        assert conflict["kind"] == "parse_failed"
        assert conflict["choices"] == ["upstream", "manual"]
        resolved = merge(old=old, new=DOC, local=extended, level="retain",
                         choices={PATH: "manual"}, edits={PATH: corrected})
        assert not resolved["conflicts"]
        assert resolved["files"][PATH] == corrected.encode()
        assert resolved["resolutions"][0]["choice"] == "manual"
    with pytest.raises(WorkspaceError, match="合并候选仍有重复"):
        merge(old=duplicate, new=DOC, local=extended, level="retain",
              choices={PATH: "manual"}, edits={PATH: extended + "\n"})
    for level, target in (("readonly", DOC), ("retain", duplicate)):
        blocked = merge(old=DOC, new=target, local=extended, level=level,
                        choices={PATH: "manual"}, edits={PATH: corrected})
        assert blocked["conflicts"][0]["choices"] == ["upstream"]
