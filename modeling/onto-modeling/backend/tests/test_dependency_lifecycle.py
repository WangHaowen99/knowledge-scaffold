"""Synthetic dependency detachment and rollback boundary integration."""

from app.services.dependencies import dump_lock
from app.services.dependencies.lifecycle import detach, check_rollback_boundary
from app.services.workspace import WorkspaceError, _git
from tests.test_dependency_protection import protected, REL, OBJECT, REFERENCE
import pytest


def test_detach_only_when_source_is_unavailable_and_preserves_ontology(protected):
    manager, pid, root, _ = protected
    before = _git(root, "rev-parse", "HEAD").strip()
    result = detach(manager, pid, "public", token="synthetic-token", actor="operator_a", request_id="detach_a")
    assert (root / REL).read_text(encoding="utf-8") == OBJECT
    assert result["reason"] == "source_project_deleted"
    assert detach(manager, pid, "public", token="synthetic-token", actor="operator_a", request_id="detach_a") == result
    with pytest.raises(WorkspaceError) as caught:
        check_rollback_boundary(manager, pid, before)
    assert caught.value.code == "rollback_before_detach"
    check_rollback_boundary(manager, pid, result["commit"])
    assert not _git(root, "status", "--porcelain").strip()


def test_hub_temporary_failure_does_not_allow_detach(protected, monkeypatch):
    from app.services import hub_packages
    from app.kernel.writepath import ChangeTx, Origin

    manager, pid, root, _ = protected
    source = manager.create_project("source_demo", owner="operator_a")["id"]
    with ChangeTx(manager, pid, Origin("plugin", "operator_a")) as tx:
        tx.write(".onto/deps.lock", dump_lock({"public": {**REFERENCE, "source_project_id": source}}))
        tx.commit("test: synthetic source")
    def unavailable(*_args):
        raise WorkspaceError("synthetic temporary outage", 503, "hub_unavailable")
    monkeypatch.setattr(hub_packages, "call", unavailable)
    with pytest.raises(WorkspaceError) as caught:
        detach(manager, pid, "public", token="synthetic-token", actor="operator_a", request_id="detach_a")
    assert caught.value.code == "hub_unavailable"
    assert (root / ".onto/base/public/object/item_a.md").exists()


def test_detach_retry_recovers_committed_boundary_after_state_save_failure(protected, monkeypatch):
    from app.services.dependencies import storage

    manager, pid, root, _ = protected
    original = storage.write_state
    def interrupted(path, value):
        if path.parent.name == "detached":
            raise OSError("synthetic interrupted state save")
        original(path, value)
    monkeypatch.setattr(storage, "write_state", interrupted)
    with pytest.raises(OSError):
        detach(manager, pid, "public", token="synthetic-token", actor="operator_a", request_id="detach_a")
    head = _git(root, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(storage, "write_state", original)
    saved = detach(manager, pid, "public", token="synthetic-token", actor="operator_a", request_id="detach_a")
    assert saved["commit"] == head
    assert _git(root, "rev-parse", "HEAD").strip() == head


@pytest.mark.parametrize("include_history", [False, True])
def test_clone_retains_nonversioned_mode_and_base(creation, include_history):
    from app.services.dependencies.creation import create
    from app.services.dependencies import load_lock
    from app.services.packs import project_settings

    manager, body, _ = creation
    meta = create(manager, body, token="synthetic-token", subject="synthetic-subject", actor="operator_a")
    clone = manager.clone_project(meta["id"], name="workspace_demo", owner="operator_a", include_history=include_history)
    manifest = manager.packs.repository.manifest("synthetic-builder", "1.0.0")
    assert project_settings.get(manager, clone["id"], manifest)["values"]["mode"] == "custom"
    assert load_lock(manager.project_root(clone["id"]))["deps"]["public"]["release_id"] == "release_a"


from tests.test_dependency_creation import creation
