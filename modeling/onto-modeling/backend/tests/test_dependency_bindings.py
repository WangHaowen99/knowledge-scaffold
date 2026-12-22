"""Synthetic table contracts survive inheritance without copying source materials."""

import json
import zipfile

import pytest

from app.services import package_mapping
from app.services.dependencies import dump_lock
from app.services.dependencies import bindings
from app.services.packs import contracts
from app.services.publish.ontology_package import ADAPTER
from app.services.publish.spi import ReleaseSource
from app.services.publish.tree import release_tree
from app.services.workspace.gitops import _git
from tests.test_reuse_import_fields import DOC, published
from tests.test_dependency_scale import ACTOR, matrix, update


REFERENCE = {"ontology_id": "package_demo", "release_id": "release_a", "version": "0.1.1",
             "digest": "sha256:" + "a" * 64, "pack": "synthetic-builder"}


def inherit_contract(root, reference=None, tables=None):
    if reference is None:
        reference = REFERENCE
    module = contracts.default().load("inherited_tables")
    (root / ".onto/bindings").mkdir(parents=True, exist_ok=True)
    (root / ".onto/deps.lock").write_text(dump_lock({"public": reference}), encoding="utf-8")
    (root / bindings.relative_path("public")).write_text(
        module.snapshot(reference, tables or {"items": ["item_id", "status"]}), encoding="utf-8")


def local_table(root, name, columns):
    directory = root / "resource/csv"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / (name + ".csv")).write_text(",".join(columns) + "\n", encoding="utf-8")
    directives = {f"resource/csv/{name}.csv": {"purpose": "schema"}}
    (root / "resource/materials.json").write_text(json.dumps(directives), encoding="utf-8")


def test_only_local_increment_is_needed_for_binding_and_export(published, tmp_path):
    manager, _, source, publish = published
    local_table(source, "items", ["item_id", "status"])
    ref, _ = publish(DOC.replace("# 数据来源\n\n无", "# 数据来源\n\nitems"), legacy_replay=True)
    ref["pack"] = REFERENCE["pack"]
    inherited = tmp_path / "release_a"
    snapshot = bindings.capture(inherited, ref)
    # An unrelated scene material must not hide inherited physical tables.
    inherit_contract(inherited, ref)
    (inherited / bindings.relative_path("public")).write_text(snapshot, encoding="utf-8")
    local_table(inherited, "extra_items", ["extra_id", "item_id"])
    resolution = package_mapping.resolve_object_tables(inherited)
    assert not resolution["problems"]
    assert resolution["objects"]["item_a"]["table"] == "items"
    archive = tmp_path / "scene.zip"
    ADAPTER.render(ReleaseSource(project_id="project_beta", commit="a" * 40, tree=inherited,
        state_root=inherited, meta={"id": "package_scene", "name": "workspace_demo"}, version="0.1.0", legacy_replay=True), archive)
    with zipfile.ZipFile(archive) as package:
        mapping = json.loads(package.read("package_scene/mappings/object-data-mappings.json"))
    assert mapping["objects"]["item_a"]["sources"][0]["resource"] == "items"
    assert not (inherited / "resource/csv/items.csv").exists()
    # Changing the source workspace has no effect on the pinned contract.
    local_table(source, "items", ["unpublished_field"])
    assert package_mapping.read_source_tables(inherited)["items"] == ["item_id", "status"]
    # A second inheritance level captures the newly published mapping too.
    second = tmp_path / "second"
    ADAPTER.materialize(archive, second)
    assert json.loads(bindings.capture(second, ref))["tables"] == {"items": ["item_id", "status"]}


def test_local_replacement_does_not_resurrect_removed_columns(tmp_path):
    inherit_contract(tmp_path)
    local_table(tmp_path, "ITEMS", ["item_id", "local_note"])
    expected = {"ITEMS": ["item_id", "local_note"]}
    assert package_mapping.read_source_tables(tmp_path) == expected
    profile = contracts.default().load("table_profile")
    assert profile.table_headers(tmp_path) == expected
    headers, evidence = profile.load_registered_tables(tmp_path)
    assert headers == expected and set(evidence) == {"ITEMS"}


def test_inherited_headers_are_not_value_evidence(tmp_path):
    inherit_contract(tmp_path)
    profile = contracts.default().load("table_profile")
    assert profile.schema_status(tmp_path) == "ok"
    assert profile.load_registered_tables(tmp_path) == ({"items": ["item_id", "status"]}, {})
    assert profile.table_profiles(tmp_path) == {}


def test_mismatched_release_and_unsafe_contract_fail_closed(tmp_path):
    inherit_contract(tmp_path)
    path = tmp_path / bindings.relative_path("public")
    record = json.loads(path.read_text())
    record["reference"]["release_id"] = "release_other"
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="固定公共版本"):
        package_mapping.read_source_tables(tmp_path)


def test_release_uses_committed_contract_not_current_workspace(published):
    _, _, root, _ = published
    inherit_contract(root)
    _git(root, "add", ".onto")
    _git(root, "commit", "-qm", "test: synthetic pinned contract")
    commit = _git(root, "rev-parse", "HEAD").strip()
    inherit_contract(root, tables={"newer": ["unpublished_field"]})
    with release_tree(root, commit) as tree:
        assert package_mapping.read_source_tables(tree) == {"items": ["item_id", "status"]}


def test_no_dependency_preserves_normal_project_behavior(tmp_path):
    local_table(tmp_path, "items", ["item_id"])
    path = tmp_path / ".onto/bindings/public.json"
    path.parent.mkdir(parents=True)
    path.write_text("invalid ignored metadata", encoding="utf-8")
    assert package_mapping.read_source_tables(tmp_path) == {"items": ["item_id"]}


def test_update_switches_mapping_atomically_and_cancel_retains_old(matrix):
    from app.services.dependencies import UpdateStore, operations

    manager, source_id, _, _, publish, inherit = matrix
    source = manager.project_root(source_id)
    path = source / "ontology/object/object_01.md"
    original = path.read_text(encoding="utf-8")
    path.write_text(original.replace("# 数据来源\n\n无", "# 数据来源\n\nitems"), encoding="utf-8")
    local_table(source, "items", ["item_id", "label"])
    _git(source, "add", "resource", "ontology")
    _git(source, "commit", "-qm", "test: synthetic source mapping")
    ref = publish(source_id, "0.1.2", "release_tables", legacy_replay=True)
    pid = inherit(ref, "extend", "project_bindings")
    root = manager.project_root(pid)
    assert package_mapping.read_source_tables(root) == {"items": ["item_id", "label"]}
    old = (root / bindings.relative_path("public")).read_bytes()
    local_table(source, "items", ["item_id", "label", "status"])
    _git(source, "add", "resource")
    _git(source, "commit", "-qm", "test: synthetic revised source mapping")
    target = publish(source_id, "0.1.3", "release_new_tables", legacy_replay=True)
    batch = update(manager, pid, target["release_id"], "cancel_mapping")
    operations.preview(manager, pid, batch["update_id"], token="synthetic-token", actor=ACTOR)
    UpdateStore(manager).cancel(pid, batch["update_id"], request_id="cancel_tables", actor=ACTOR)
    assert (root / bindings.relative_path("public")).read_bytes() == old
    batch = update(manager, pid, target["release_id"], "finish_mapping")
    operations.finish(manager, pid, batch["update_id"], token="synthetic-token", actor=ACTOR,
                      request_id="finish_tables")
    assert package_mapping.read_source_tables(root) == {"items": ["item_id", "label", "status"]}
    independent = publish(source_id, '0.1.4', 'release_independent')
    batch = update(manager, pid, independent['release_id'], 'independent_mapping')
    operations.finish(manager, pid, batch['update_id'], token='synthetic-token', actor=ACTOR,
                      request_id='finish_independent')
    assert package_mapping.read_source_tables(root) == {}
