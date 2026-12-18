"""Synthetic dependency protection and ordinary-project regression cases."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config
from app.kernel.writepath import ChangeTx, Origin
from app.services.dependencies import UpdateStore, base_writes, dump_lock
from app.services.dependencies.integration import require_unpaused, tree_findings
from app.services.dependencies.protection import OVERRIDES_REL, compare_blob, reverse_overrides
from app.services.packs import contracts, lockfile
from app.services.workspace import WorkspaceManager, WorkspaceError, _git

OBJECT = (
    "# 对象描述\n\n合成对象\n\n# 对象属性清单\n\n"
    "| 中文名称 | 英文名称 | 类型 | 描述 | 主键 | 属性别名 | 属性规则 |\n"
    "| --- | --- | --- | --- | --- | --- | --- |\n"
    "| 编号 | item_id | string | 合成编号 | 是 | 无 | 无 |\n\n# 关联对象\n\n无\n"
)
EXTRA = "| 名称 | item_name | string | 合成名称 | 否 | 无 | 无 |\n"
REL = "ontology/object/item_a.md"
REFERENCE = {"pack": "synthetic-builder", "ontology_id": "package_demo", "release_id": "release_a",
             "version": "0.1.0", "digest": "sha256:" + "a" * 64}


@pytest.fixture
def protected(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    manager = WorkspaceManager(tmp_path / "data", tmp_path / "assets")
    meta = manager.create_project("project_alpha", owner="operator_a")
    pid, root = meta["id"], manager.project_root(meta["id"])
    (root / REL).write_text(OBJECT, encoding="utf-8")
    for rel, payload in base_writes("public", {"object/item_a.md": OBJECT}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    (root / ".onto/deps.lock").write_text(dump_lock({"public": REFERENCE}), encoding="utf-8")
    lockfile.write(root, lockfile.PackLock([lockfile.LockEntry("synthetic-builder", "1.0.0", "a" * 64)]))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "test: synthetic dependency")
    declaration = {"dependency": "public", "level_from": "mode", "levels": {"extend": "readonly", "custom": "retain"}}
    manifest = SimpleNamespace(name="synthetic-builder", protection=lambda: declaration,
                               settings=lambda: [{"key": "mode", "type": "enum", "choices": ["extend", "custom"],
                                                  "default": "extend", "one_way": True}])
    monkeypatch.setattr(manager.packs.repository, "manifest", lambda *_: manifest)
    return manager, pid, root, manifest


def test_readonly_add_member_and_reject_edit_atomically(protected):
    manager, pid, root, _ = protected
    extended = OBJECT.replace("\n\n# 关联对象", "\n" + EXTRA + "\n# 关联对象")
    with ChangeTx(manager, pid, Origin("studio", "operator_a")) as tx:
        tx.write(REL, extended)
        tx.commit("test: synthetic extension")
    before = _git(root, "rev-parse", "HEAD").strip()
    with pytest.raises(WorkspaceError, match="底座保护") as caught:
        with ChangeTx(manager, pid, Origin("mcp", "operator_a")) as tx:
            tx.write("ontology/rule/local.md", "synthetic rule")
            tx.write(REL, extended.replace("合成编号", "changed"))
            tx.commit("test: rejected change")
    assert caught.value.code == "base_protected"
    assert (root / REL).read_text(encoding="utf-8") == extended
    assert not (root / "ontology/rule/local.md").exists()
    assert _git(root, "rev-parse", "HEAD").strip() == before
    assert not _git(root, "status", "--porcelain").strip()


def test_customization_records_and_keeps_equal_override(protected):
    from app.services.packs import project_settings

    manager, pid, root, manifest = protected
    project_settings.update(manager, pid, manifest, {"mode": "custom"}, actor="operator_a", request_id="customize")
    for text in (OBJECT.replace("合成编号", "local description"), OBJECT):
        with ChangeTx(manager, pid, Origin("studio", "operator_a")) as tx:
            tx.write(REL, text)
            tx.commit("test: synthetic customization")
    state = json.loads((root / OVERRIDES_REL).read_text(encoding="utf-8"))
    assert len(state["overrides"]) == 1
    assert "item_id" in next(iter(state["overrides"]))
    assert not _git(root, "status", "--porcelain").strip()
    with pytest.raises(WorkspaceError):
        with ChangeTx(manager, pid, Origin("web", "operator_a")) as tx:
            tx.remove(REL)
            tx.commit("test: rejected deletion")


def _custom_round(protected, rel, description, *, source="studio"):
    from app.kernel.changesets import store

    manager, pid, root, _ = protected
    with ChangeTx(manager, pid, Origin(source, "operator_a")) as tx:
        tx.write(rel, OBJECT.replace("合成编号", description))
        result = tx.commit("test: synthetic customization")
    return store.record_closed(root, state="merged", merged={"commit": result.commit}, purpose="synthetic round")


def _custom_mode(protected):
    from app.services.packs import project_settings

    manager, pid, _, manifest = protected
    project_settings.update(manager, pid, manifest, {"mode": "custom"}, actor="operator_a", request_id="customize")


def test_revert_keeps_later_other_object_and_its_override(protected):
    from app.kernel.changesets import service

    manager, pid, root, _ = protected
    other = "ontology/object/item_b.md"
    for rel in (other, ".onto/base/public/object/item_b.md"):
        (root / rel).write_text(OBJECT, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "test: second synthetic inherited object")
    _custom_mode(protected)
    first = _custom_round(protected, REL, "first round")
    _custom_round(protected, other, "second round")
    service.revert_merged(manager, pid, first["id"], actor="operator_a")
    assert (root / REL).read_text(encoding="utf-8") == OBJECT
    assert "second round" in (root / other).read_text(encoding="utf-8")
    records = json.loads((root / OVERRIDES_REL).read_bytes())["overrides"]
    assert [item["path"] for item in records.values()] == [other]
    assert not _git(root, "status", "--porcelain").strip()
    with pytest.raises(WorkspaceError, match="已经撤回"):
        service.revert_merged(manager, pid, first["id"], actor="operator_a")


def test_revert_same_object_remains_conflicting_and_atomic(protected):
    from app.kernel.changesets import service

    manager, pid, root, _ = protected
    _custom_mode(protected)
    first = _custom_round(protected, REL, "first round")
    _custom_round(protected, REL, "second round")
    head = _git(root, "rev-parse", "HEAD")
    records = (root / OVERRIDES_REL).read_bytes()
    with pytest.raises(WorkspaceError) as caught:
        service.revert_merged(manager, pid, first["id"], actor="operator_a")
    assert caught.value.code == "merge_conflict"
    assert caught.value.details["entities"][0]["kind"] == "object"
    assert "second round" in (root / REL).read_text(encoding="utf-8")
    assert (root / OVERRIDES_REL).read_bytes() == records
    assert _git(root, "rev-parse", "HEAD") == head
    assert not _git(root, "status", "--porcelain").strip()


def test_revert_restores_previous_override_even_with_nondefault_origin(protected):
    from app.kernel.changesets import service

    manager, pid, root, _ = protected
    _custom_mode(protected)
    _custom_round(protected, REL, "first round")
    previous = (root / OVERRIDES_REL).read_bytes()
    second = _custom_round(protected, REL, "second round", source="mcp")
    service.revert_merged(manager, pid, second["id"], actor="operator_a", source="web")
    assert (root / OVERRIDES_REL).read_bytes() == previous
    assert "first round" in (root / REL).read_text(encoding="utf-8")


def _override_blob(items):
    return json.dumps({"format": 1, "overrides": {
        key: {"dependency": "public", "path": f"ontology/object/{key}.md", "member": "body", "source": value}
        for key, value in items.items()
    }}).encode()


@pytest.mark.parametrize("before,after,current,expected", [
    (None, {"item_a": "studio"}, {"item_a": "studio", "item_b": "mcp"}, {"item_b": "mcp"}),
    ({"item_a": "studio"}, None, {"item_b": "mcp"}, {"item_a": "studio", "item_b": "mcp"}),
    ({"item_a": "web"}, {"item_a": "mcp"}, {"item_a": "mcp", "item_b": "web"},
     {"item_a": "web", "item_b": "web"}),
    (None, {"item_a": "studio"}, {"item_a": "studio"}, None),
])
def test_reverse_member_record_three_way(before, after, current, expected):
    blobs = [None if item is None else _override_blob(item) for item in (before, after, current)]
    restored, conflicts = reverse_overrides(*blobs)
    assert not conflicts
    if expected is None:
        assert restored is None
    else:
        assert json.loads(restored) == json.loads(_override_blob(expected))


@pytest.mark.parametrize("current", [{"item_a": "agent"}, {}])
def test_reverse_member_record_rejects_later_changes(current):
    _, conflicts = reverse_overrides(None, _override_blob({"item_a": "studio"}), _override_blob(current))
    assert conflicts[0]["path"] == REL


@pytest.mark.parametrize("invalid", [b"not json", b'{"format":2,"overrides":{}}',
                                      b'{"format":1,"overrides":{"item_a":{}}}'])
def test_revert_invalid_member_records_is_atomic(protected, invalid):
    from app.kernel.changesets import service

    manager, pid, root, _ = protected
    _custom_mode(protected)
    first = _custom_round(protected, REL, "first round")
    (root / OVERRIDES_REL).write_bytes(invalid)
    _git(root, "add", OVERRIDES_REL)
    _git(root, "commit", "-q", "-m", "test: invalid synthetic records")
    head = _git(root, "rev-parse", "HEAD")
    with pytest.raises(WorkspaceError) as caught:
        service.revert_merged(manager, pid, first["id"], actor="operator_a")
    assert caught.value.code == "base_protection_unavailable"
    assert "first round" in (root / REL).read_text(encoding="utf-8")
    assert (root / OVERRIDES_REL).read_bytes() == invalid
    assert _git(root, "rev-parse", "HEAD") == head
    assert not _git(root, "status", "--porcelain").strip()


def test_new_base_member_omission_rejected_even_without_ontology_changes(protected):
    manager, pid, root, _ = protected
    rel = ".onto/base/public/object/item_b.md"
    with pytest.raises(WorkspaceError) as caught:
        with ChangeTx(manager, pid, Origin("plugin", "operator_a")) as tx:
            tx.write(rel, OBJECT)
            tx.commit("test: incomplete base switch")
    assert caught.value.code == "base_protected"
    assert not (root / rel).exists()


def test_selected_tree_uses_historical_base_not_current_worktree(protected):
    manager, pid, root, _ = protected
    original = _git(root, "rev-parse", "HEAD").strip()
    (root / REL).write_text(OBJECT.replace("合成编号", "unsafe direct edit"), encoding="utf-8")
    assert tree_findings(manager, pid, root, original) == []
    _git(root, "add", REL)
    _git(root, "commit", "-q", "-m", "test: synthetic invalid snapshot")
    assert tree_findings(manager, pid, root, "HEAD")[0]["code"] == "base_protected"


def test_pause_rejects_all_normal_ontology_writes(protected):
    manager, pid, root, _ = protected
    source = {key: value for key, value in REFERENCE.items() if key != "pack"}
    target = {**source, "release_id": "release_b", "version": "0.2.0", "digest": "sha256:" + "b" * 64}
    batch = UpdateStore(manager).begin(pid, dependency="public", plugin=REFERENCE["pack"], source=source,
        target=target, expected_head=_git(root, "rev-parse", "HEAD").strip(), request_id="update_a",
        mode="extend", plugin_version="1.0.0", parser_version="1")
    for origin in ("web", "studio", "mcp", "agent", "plugin", "revert"):
        with pytest.raises(WorkspaceError) as caught:
            with ChangeTx(manager, pid, Origin(origin, "operator_a")) as tx:
                tx.write("ontology/rule/local.md", "synthetic rule")
        assert caught.value.code == "write_paused"
    UpdateStore(manager).cancel(pid, batch["update_id"], request_id="cancel_a", actor="operator_a")
    require_unpaused(manager, pid)


def test_ordinary_project_keeps_existing_transaction_behavior(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    manager = WorkspaceManager(tmp_path / "data", tmp_path / "assets")
    pid = manager.create_project("workspace_demo", owner="operator_a")["id"]
    with ChangeTx(manager, pid, Origin("web", "operator_a")) as tx:
        tx.write(REL, "ordinary non-object text")
        result = tx.commit("test: ordinary project")
    assert result.commit
    assert not (manager.project_root(pid) / OVERRIDES_REL).exists()
    assert not (manager.data_dir / "dependencies").exists()


def test_assistant_copy_receives_current_protection_mode(protected, tmp_path):
    from app.services.dependencies.integration import prepare_agent_turn, turn_needs_check
    from app.services.packs import project_settings

    manager, pid, root, manifest = protected
    copy = tmp_path / "assistant-copy"
    copy.mkdir()
    assert turn_needs_check(manager, pid, root)
    prepare_agent_turn(manager, pid, copy)
    cache = copy / ".onto/run/dependency-protection.json"
    assert json.loads(cache.read_text())["levels"]["public"] == "readonly"
    project_settings.update(manager, pid, manifest, {"mode": "custom"}, actor="operator_a", request_id="customize")
    prepare_agent_turn(manager, pid, copy)
    assert json.loads(cache.read_text())["levels"]["public"] == "retain"


def test_ambiguous_member_fails_closed_and_local_members_remain_editable():
    model = contracts.default().onto_metamodel
    base = OBJECT.encode()
    duplicate = OBJECT.replace("\n\n# 关联对象", "\n| 重复 | item_id | string | 无 | 否 | 无 | 无 |\n\n# 关联对象").encode()
    assert compare_blob(model, REL, base, duplicate, "retain")
    assert compare_blob(model, REL, base, OBJECT.replace("item_id", "other_id").encode(), "retain")
    extended = OBJECT.replace("\n\n# 关联对象", "\n" + EXTRA + "\n# 关联对象").encode()
    assert compare_blob(model, REL, base, extended, "readonly") == []


def test_explicit_restore_clears_override_without_losing_local_members(protected):
    from app.services.packs import project_settings
    from app.services.dependencies.lifecycle import restore_member

    manager, pid, root, manifest = protected
    project_settings.update(manager, pid, manifest, {"mode": "custom"}, actor="operator_a", request_id="customize")
    text = OBJECT.replace("合成编号", "local description").replace("\n\n# 关联对象", "\n" + EXTRA + "\n# 关联对象")
    with ChangeTx(manager, pid, Origin("studio", "operator_a")) as tx:
        tx.write(REL, text)
        tx.commit("test: synthetic local members")
    member = json.dumps(["attributes", "item_id"], ensure_ascii=False)
    restore_member(manager, pid, "public", REL, member, actor="operator_a",
                   expected_head=_git(root, "rev-parse", "HEAD").strip())
    assert "local description" not in (root / REL).read_text(encoding="utf-8")
    assert EXTRA.strip() in (root / REL).read_text(encoding="utf-8")
    assert json.loads((root / OVERRIDES_REL).read_text())["overrides"] == {}


def test_restore_body_preserves_customized_and_added_members(protected):
    from app.services.packs import project_settings
    from app.services.dependencies.lifecycle import restore_member

    manager, pid, root, manifest = protected
    project_settings.update(manager, pid, manifest, {"mode": "custom"}, actor="operator_a", request_id="customize")
    text = OBJECT.replace("合成对象", "local object").replace("合成编号", "local description")
    text = text.replace("\n\n# 关联对象", "\n" + EXTRA + "\n# 关联对象")
    with ChangeTx(manager, pid, Origin("studio", "operator_a")) as tx:
        tx.write(REL, text)
        tx.commit("test: synthetic custom body")
    restore_member(manager, pid, "public", REL, "body", actor="operator_a",
                   expected_head=_git(root, "rev-parse", "HEAD").strip())
    result = (root / REL).read_text(encoding="utf-8")
    assert "local object" not in result
    assert "local description" in result
    assert EXTRA.strip() in result


def test_assistant_candidate_filters_only_protected_entries(protected):
    from app.kernel.changesets import service as changesets, worktree

    manager, pid, root, _ = protected
    # Construct a candidate tree without moving the mainline HEAD.
    copy = root.parent / "synthetic-candidate"
    copy.mkdir()
    _git(copy, "init")
    _git(copy, "config", "user.name", "operator_a")
    _git(copy, "config", "user.email", "user@example.com")
    (copy / "ontology/object").mkdir(parents=True)
    (copy / REL).write_text(OBJECT.replace("合成编号", "forbidden change"), encoding="utf-8")
    (copy / "ontology/rule").mkdir(parents=True)
    (copy / "ontology/rule/local.md").write_text("synthetic local rule", encoding="utf-8")
    _git(copy, "add", "-A")
    _git(copy, "commit", "-qm", "test: synthetic candidate")
    # Import objects only; this does not expose a source project or network URL.
    _git(root, "fetch", str(copy), "HEAD")
    candidate = _git(root, "rev-parse", "FETCH_HEAD").strip()
    from app.services.dependencies.integration import protect_merge

    problems = protect_merge(manager, pid, root, candidate, [REL, "ontology/rule/local.md"])
    assert [problem["path"] for problem in problems] == [REL]
    merged = changesets._tree_with(root, candidate, {REL: "HEAD"})
    assert worktree.read_blob(root, merged, REL) == OBJECT.encode()
    assert worktree.read_blob(root, merged, "ontology/rule/local.md") == b"synthetic local rule"


def test_pack_disable_and_semantic_upgrade_are_rejected(protected):
    from app.services.dependencies.integration import check_pack_switch

    manager, pid, root, _ = protected
    before = lockfile.read(root)
    disabled = before.copy()
    disabled.get("synthetic-builder").enabled = False
    with pytest.raises(WorkspaceError) as caught:
        check_pack_switch(manager, pid, before, disabled)
    assert caught.value.code == "dependency_pinned"


def test_update_completion_and_cancelled_late_result(protected, monkeypatch):
    from app.services.dependencies import operations
    from app.services.dependencies.storage import state_path

    manager, pid, root, _ = protected
    source = {**REFERENCE, "source_project_id": "project_upstream"}
    # Add the source locator as part of this synthetic project's baseline.
    with ChangeTx(manager, pid, Origin("plugin", "operator_a")) as tx:
        tx.write(".onto/deps.lock", dump_lock({"public": source}))
        tx.commit("test: synthetic source locator")
    target = {**source, "release_id": "release_b", "version": "0.2.0", "digest": "sha256:" + "b" * 64}
    store = UpdateStore(manager)
    batch = store.begin(pid, dependency="public", plugin=source["pack"], source=source, target=target,
        expected_head=_git(root, "rev-parse", "HEAD").strip(), request_id="begin_a",
        mode="extend", plugin_version="1.0.0",
        parser_version=operations.parser_version(contracts.module_for(root, "onto_metamodel")))
    monkeypatch.setattr(operations.hub, "reference", lambda *_args, **_kwargs: target)
    from app.services.dependencies.bindings import capture
    monkeypatch.setattr(operations, "_download", lambda *_args, **_kwargs: (
        {"object/item_a.md": OBJECT.replace("合成编号", "upstream definition").encode()}, capture(root, target)))
    from app.kernel.changesets import gates

    monkeypatch.setattr(gates, "run", lambda *_: [])
    candidate = operations.preview(manager, pid, batch["update_id"], token="synthetic-token", actor="operator_a")
    assert not candidate["conflicts"] and not candidate["problems"]
    assert (root / REL).read_text(encoding="utf-8") == OBJECT
    finished = operations.finish(manager, pid, batch["update_id"], token="synthetic-token",
                                 actor="operator_a", request_id="finish_a")
    assert finished["status"] == "completed"
    assert "upstream definition" in (root / REL).read_text(encoding="utf-8")
    assert load_reference(root)["release_id"] == "release_b"
    assert operations.finish(manager, pid, batch["update_id"], token="synthetic-token",
                             actor="operator_a", request_id="finish_a")["commit"] == finished["commit"]
    assert not _git(root, "status", "--porcelain").strip()


def load_reference(root):
    from app.services.dependencies import load_lock

    return load_lock(root)["deps"]["public"]


def test_update_recovery_only_completes_matching_git_marker(protected):
    from app.services.dependencies import operations

    manager, pid, root, _ = protected
    store = UpdateStore(manager)
    source = {key: value for key, value in REFERENCE.items() if key != "pack"}
    batch = store.begin(pid, dependency="public", plugin=REFERENCE["pack"], source=source,
        target={**source, "release_id": "release_b"}, expected_head=_git(root, "rev-parse", "HEAD").strip(),
        request_id="begin_a", mode="extend", plugin_version="1.0.0", parser_version="1")
    store.prepare_commit(pid, batch["update_id"], request_id="finish_a", candidate_digest="b" * 64)
    operations.recover(manager)
    assert store.current(pid)["status"] == "active"
    store.prepare_commit(pid, batch["update_id"], request_id="finish_a", candidate_digest="b" * 64)
    marker = root / operations.MARKER_REL
    marker.write_text(json.dumps({"update_id": batch["update_id"], "candidate_digest": "b" * 64}))
    _git(root, "add", operations.MARKER_REL)
    _git(root, "commit", "-qm", "test: synthetic committed update marker")
    operations.recover(manager)
    assert store.current(pid) is None
    assert store.get(pid, batch["update_id"])["status"] == "completed"
    operations.recover(manager)
    assert store.get(pid, batch["update_id"])["commit"] == _git(root, "rev-parse", "HEAD").strip()


def test_equal_manual_override_and_deleted_member_conversion_are_retained(protected):
    from app.services.dependencies.operations import merged_records, local_conversions

    _, _, root, _ = protected
    member = json.dumps(["attributes", "item_id"], ensure_ascii=False)
    record = {"dependency": "public", "path": REL, "member": member, "release_id": "release_a"}
    previous = {"format": 1, "overrides": {"synthetic": record}}
    resolution = {"id": REL.removeprefix("ontology/") + "#" + member, "choice": "local", "kind": "deleted_member"}
    empty_member = OBJECT.replace("| 编号 | item_id | string | 合成编号 | 是 | 无 | 无 |\n", "")
    records = merged_records(root, "public", REFERENCE, {"object/item_a.md": empty_member.encode()},
        {"object/item_a.md": OBJECT.encode()}, previous, [resolution])
    assert records["overrides"] == {}
    audit = local_conversions({"source": REFERENCE, "target": REFERENCE, "dependency": "public"}, [resolution], previous)
    assert audit[0]["overrides"] == [record]
    equal = {**resolution, "choice": "manual", "kind": "modified_member"}
    records = merged_records(root, "public", REFERENCE, {"object/item_a.md": OBJECT.encode()},
        {"object/item_a.md": OBJECT.encode()}, {"format": 1, "overrides": {}}, [equal])
    assert len(records["overrides"]) == 1


def test_studio_restore_actions_are_only_shown_for_explicit_overrides(protected):
    from app.services.dependencies.protection import entry_protection
    from app.services.packs import project_settings

    manager, pid, root, manifest = protected
    assert entry_protection(manager, pid, root, REL)["restore_members"] == []
    project_settings.update(manager, pid, manifest, {"mode": "custom"}, actor="operator_a", request_id="customize")
    with ChangeTx(manager, pid, Origin("studio", "operator_a")) as tx:
        tx.write(REL, OBJECT.replace("合成编号", "synthetic local description"))
        tx.commit("test: synthetic local override")
    actions = entry_protection(manager, pid, root, REL)["restore_members"]
    assert len(actions) == 1
    assert json.loads(actions[0]["id"]) == ["attributes", "item_id"]
    # A legacy duplicate in the local file must also expose a recovery diagnosis.
    duplicate = "| 重复 | item_id | string | 合成重复 | 否 | 无 | 无 |\n"
    (root / REL).write_text(OBJECT.replace("\n\n# 关联对象", "\n" + duplicate + "\n# 关联对象"),
                            encoding="utf-8")
    information = entry_protection(manager, pid, root, REL)
    assert information["base_parse_valid"] is True
    assert information["parse_valid"] is False
    assert information["parse_errors"][0]["source"] == "local"
    assert information["parse_errors"][0]["code"] == "duplicate_member"
    assert information["parse_error_count"] == len(information["parse_errors"])


@pytest.mark.parametrize("payload", ["{", "[]", '{"format":2,"overrides":{}}',
    '{"format":1,"overrides":[]}', '{"format":1,"overrides":{"invalid":null}}',
    '{"format":1,"overrides":{"invalid":{}}}'])
def test_corrupt_override_state_fails_consistently_before_restore(protected, payload):
    from app.services.dependencies.protection import entry_protection, read_overrides
    from app.services.dependencies.lifecycle import restore_member

    manager, pid, root, _ = protected
    target = root / OVERRIDES_REL
    target.write_text(payload, encoding="utf-8")
    head = _git(root, "rev-parse", "HEAD").strip()
    original = (root / REL).read_bytes()
    for action in (lambda: read_overrides(root), lambda: entry_protection(manager, pid, root, REL),
                   lambda: restore_member(manager, pid, "public", REL, "body", actor="operator_a", expected_head=head)):
        with pytest.raises(WorkspaceError) as caught:
            action()
        assert caught.value.code == "base_protection_unavailable"
    assert (root / REL).read_bytes() == original
    assert target.read_text(encoding="utf-8") == payload
    assert _git(root, "rev-parse", "HEAD").strip() == head


def test_owner_can_cancel_while_download_is_delayed_and_late_preview_cannot_save(protected, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.services.dependencies import operations
    from app.services.dependencies.storage import state_path

    manager, pid, root, _ = protected
    source = {**REFERENCE, "source_project_id": "project_upstream"}
    with ChangeTx(manager, pid, Origin("plugin", "operator_a")) as tx:
        tx.write(".onto/deps.lock", dump_lock({"public": source}))
        tx.commit("test: synthetic source locator")
    target = {**source, "release_id": "release_b", "version": "0.2.0"}
    store = UpdateStore(manager)
    batch = store.begin(pid, dependency="public", plugin=source["pack"], source=source, target=target,
        expected_head=_git(root, "rev-parse", "HEAD").strip(), request_id="begin_a",
        mode="extend", plugin_version="1.0.0", parser_version=operations.parser_version(contracts.module_for(root, "onto_metamodel")))
    started, finish = threading.Event(), threading.Event()
    monkeypatch.setattr(operations.hub, "reference", lambda *_args, **_kwargs: target)
    def download(*_args, **_kwargs):
        started.set()
        assert finish.wait(10)
        from app.services.dependencies.bindings import capture
        return {"object/item_a.md": OBJECT.encode()}, capture(root, target)
    monkeypatch.setattr(operations, "_download", download)
    with ThreadPoolExecutor(max_workers=2) as pool:
        worker = pool.submit(operations.preview, manager, pid, batch["update_id"], token="synthetic-token", actor="operator_a")
        assert started.wait(5)
        cancel = pool.submit(store.cancel, pid, batch["update_id"], request_id="cancel_a", actor="operator_a")
        try:
            assert cancel.result(timeout=3)["status"] == "cancelled"
        finally:
            finish.set()
        with pytest.raises(WorkspaceError) as caught:
            worker.result(timeout=5)
    assert caught.value.code == "update_inactive"
    assert not state_path(manager, f"candidates/{pid}/{batch['update_id']}/selection.json").exists()
    assert (root / REL).read_text() == OBJECT


def test_assistant_commit_guard_checks_staged_blob_instead_of_unstaged_content(protected, monkeypatch):
    import sys
    from app.kernel_guards.dependency_check import check
    from app.services.dependencies.protection import contexts

    manager, pid, root, _ = protected
    contexts(manager, pid, root)
    monkeypatch.setitem(sys.modules, "onto_metamodel", contracts.module_for(root, "onto_metamodel"))
    (root / REL).write_text(OBJECT.replace("合成编号", "synthetic forbidden edit"))
    _git(root, "add", REL)
    (root / REL).write_text(OBJECT)
    assert check(root)
    extended = OBJECT.replace("\n\n# 关联对象", "\n" + EXTRA + "\n# 关联对象")
    (root / REL).write_text(extended)
    _git(root, "add", REL)
    (root / REL).write_text(OBJECT.replace("合成编号", "synthetic unstaged edit"))
    assert check(root) == []
