"""Synthetic package references and temporary workspaces only."""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from app.services.dependencies import (
    DependencyCatalog, UpdateStore, base_files, base_writes, dump_lock, load_lock,
    validate_reference, verify_package_digest,
)
from app.services.workspace.errors import WorkspaceError


class SyntheticManager:
    def __init__(self, path):
        self.data_dir = path
        self.locks = {}
        self.guard = threading.Lock()

    @contextmanager
    def _project_lock(self, project_id):
        with self.guard:
            lock = self.locks.setdefault(project_id, threading.RLock())
        with lock:
            yield

    def project_root(self, project_id):
        path = self.data_dir / "workspaces" / project_id
        path.mkdir(parents=True, exist_ok=True)
        return path


@pytest.fixture
def manager(tmp_path):
    return SyntheticManager(tmp_path)


def reference(release="release-1", **extra):
    return {"ontology_id": "package-demo", "release_id": release, "version": "0.1.0",
            "digest": "sha256:" + hashlib.sha256(release.encode()).hexdigest(), **extra}


def begin(store, *, request_id="request-1", **extra):
    values = dict(dependency="public", plugin="dependency-demo", source=reference(),
                  target=reference("release-2"), expected_head="a" * 40, request_id=request_id,
                  mode="extend_only", plugin_version="1.0.0", parser_version="1.0.0")
    return store.begin("project-alpha", **{**values, **extra})


def test_ordinary_project_does_not_create_dependency_state(manager):
    store = UpdateStore(manager)
    catalog = DependencyCatalog(manager)
    root = manager.project_root("project-alpha")
    assert load_lock(root) == {"format": 1, "deps": {}}
    assert store.current("project-alpha") is None
    assert catalog.release_state("package-demo", "release-1") == {"status": "unnotified"}
    assert not (manager.data_dir / "dependencies").exists()


def test_fixed_reference_normalization_and_lock_roundtrip(manager):
    root = manager.project_root("project-alpha")
    ref = reference(pack="dependency-demo", source_project_id="project-upstream")
    ref["package_digest"] = ref.pop("digest").removeprefix("sha256:")
    normalized = validate_reference(ref, require_pack=True)
    path = root / ".onto/deps.lock"
    path.parent.mkdir()
    path.write_text(dump_lock({"public": normalized}), encoding="utf-8")
    assert load_lock(root)["deps"]["public"] == normalized
    path.write_text('{"format": 1, "deps": []}', encoding="utf-8")
    with pytest.raises(WorkspaceError, match="依赖锁格式"):
        load_lock(root)


def test_only_one_direct_upstream_is_allowed():
    first = reference(pack="dependency-demo", source_project_id="project_first")
    second = reference("release-2", pack="dependency-demo", source_project_id="project_second")
    with pytest.raises(WorkspaceError, match="只允许一个直接上游"):
        dump_lock({"public": first, "another": second})


@pytest.mark.parametrize("relative", ["../escape.md", "/absolute.md", "a/../b.md", "a\\b.md", "a:b.md", ".hidden.md"])
def test_base_rejects_unsafe_paths(relative):
    with pytest.raises(WorkspaceError):
        base_writes("public", {relative: "synthetic"})


def test_base_is_materialized_without_indexes_and_digest_is_verified(manager, tmp_path):
    root = manager.project_root("project-alpha")
    writes = base_writes("public", {"object/demo.md": "synthetic object", "object/index.md": "derived"})
    for relative, content in writes.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    assert base_files(root, "public") == {"object/demo.md": b"synthetic object"}
    archive = tmp_path / "synthetic-package"
    archive.write_bytes(b"synthetic package bytes")
    ref = reference(digest=hashlib.sha256(archive.read_bytes()).hexdigest())
    verify_package_digest(archive, ref)
    archive.write_bytes(b"different synthetic content")
    with pytest.raises(WorkspaceError) as error:
        verify_package_digest(archive, ref)
    assert error.value.code == "dependency_digest_mismatch"


def test_cancel_reopen_rejects_late_results_and_preserves_new_pause(manager):
    store = UpdateStore(manager)
    first = begin(store)
    store.cancel("project-alpha", first["update_id"], request_id="cancel-1")
    second = begin(store, request_id="request-2")
    assert first["update_id"] != second["update_id"]
    with pytest.raises(WorkspaceError) as error:
        store.assert_active("project-alpha", first["update_id"])
    assert error.value.code == "update_inactive"
    assert store.cancel("project-alpha", first["update_id"], request_id="cancel-1")["status"] == "cancelled"
    assert store.current("project-alpha")["update_id"] == second["update_id"]
    assert UpdateStore(manager).get("project-alpha", first["update_id"])["status"] == "cancelled"


def test_begin_is_idempotent_before_busy_or_recommendation_check(manager):
    store = UpdateStore(manager)
    first = begin(store)
    assert begin(store, selectable=False, busy=True) == first
    with pytest.raises(WorkspaceError) as error:
        begin(store, target=reference("release-3"))
    assert error.value.code == "request_conflict"
    store.cancel("project-alpha", first["update_id"], request_id="cancel-1")
    assert begin(store)["status"] == "cancelled"
    with pytest.raises(WorkspaceError) as error:
        begin(store, request_id="request-2", selectable=False)
    assert error.value.code == "version_not_selectable"


def test_concurrent_begin_has_one_owner(manager):
    store = UpdateStore(manager)

    def attempt(index):
        try:
            return begin(store, request_id=f"request-{index}")["status"]
        except WorkspaceError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["active", "project_busy"]


def test_prepare_keeps_pause_until_verified_commit_is_recorded(manager):
    store = UpdateStore(manager)
    first = begin(store)
    uid = first["update_id"]
    store.prepare_commit("project-alpha", uid, request_id="finish-1", candidate_digest="b" * 64,
                         expected_head="a" * 40)
    assert UpdateStore(manager).current("project-alpha")["status"] == "committing"
    with pytest.raises(WorkspaceError) as error:
        store.cancel("project-alpha", uid, request_id="cancel-1")
    assert error.value.code == "project_busy"
    completed = store.record_commit("project-alpha", uid, request_id="finish-1", commit="c" * 40)
    assert store.current("project-alpha") is None
    assert store.record_commit("project-alpha", uid, request_id="finish-1", commit="c" * 40) == completed
    with pytest.raises(WorkspaceError):
        store.cancel("project-alpha", uid, request_id="cancel-2")


def test_commit_failure_can_be_reconciled_without_reviving_cancelled_batch(manager):
    store = UpdateStore(manager)
    first = begin(store)
    uid = first["update_id"]
    with pytest.raises(WorkspaceError) as error:
        store.prepare_commit("project-alpha", uid, request_id="finish-1", candidate_digest="b" * 64,
                             expected_head="c" * 40)
    assert error.value.code == "update_input_changed"
    store.prepare_commit("project-alpha", uid, request_id="finish-1", candidate_digest="b" * 64)
    assert store.abort_commit("project-alpha", uid, request_id="finish-1")["status"] == "active"
    store.cancel("project-alpha", uid, request_id="cancel-1")
    with pytest.raises(WorkspaceError):
        store.abort_commit("project-alpha", uid, request_id="finish-1")


def test_corrupt_runtime_does_not_silently_release_pause(manager):
    store = UpdateStore(manager)
    begin(store)
    path = manager.data_dir / "dependencies/updates/project-alpha.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(WorkspaceError) as error:
        store.current("project-alpha")
    assert error.value.code == "dependency_state_invalid"


def test_missing_pause_pointer_cannot_unblock_an_unfinished_batch(manager):
    store = UpdateStore(manager)
    begin(store)
    path = manager.data_dir / "dependencies/updates/project-alpha.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["active"] = None
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(WorkspaceError) as error:
        store.current("project-alpha")
    assert error.value.code == "dependency_state_invalid"


def test_notification_without_downstream_and_stop_do_not_cancel_active_batch(manager):
    catalog = DependencyCatalog(manager)
    target = reference("release-2")
    catalog.transition("project-upstream", target, action="notify", request_id="notify-1")
    assert catalog.is_selectable(target)
    batch = begin(UpdateStore(manager), selectable=catalog.is_selectable(target))
    stopped = catalog.transition("project-upstream", target, action="stop", request_id="stop-1",
                                 reason="Synthetic revision needed", targets=["project-alpha"])
    assert not catalog.is_selectable(target)
    assert UpdateStore(manager).assert_active("project-alpha", batch["update_id"])["status"] == "active"
    assert catalog.transition("project-upstream", target, action="stop", request_id="stop-1",
                              reason="Synthetic revision needed") == stopped
    assert catalog.notices("project-alpha")["total"] == 1


def test_notice_deduplication_and_graph_filter_before_counts(manager):
    catalog = DependencyCatalog(manager)
    target = reference("release-2")
    for index in range(2):
        catalog.transition("project-upstream", target, action="notify", request_id=f"notify-{index}",
                           targets=["project-alpha"])
    notices = catalog.notices("project-alpha")
    assert notices["total"] == 1
    catalog.mark_read("project-alpha", notices["items"][0]["id"])
    assert catalog.notices("project-alpha")["items"][0]["read"] is True
    lock = {"format": 1, "deps": {"public": {**target, "pack": "dependency-demo",
                                             "source_project_id": "project-upstream"}}}
    catalog.sync_project("project-alpha", lock, "a" * 40)
    catalog.sync_project("project-hidden", lock, "b" * 40)
    visible = catalog.graph(["project-upstream", "project-alpha"])
    assert visible["total"] == 1
    assert visible["edges"][0]["target"] == "project-alpha"
    assert catalog.graph(["project-alpha"])["total"] == 0


def test_release_identity_cannot_be_rebound(manager):
    catalog = DependencyCatalog(manager)
    catalog.transition("project-upstream", reference(), action="notify", request_id="notify-1")
    with pytest.raises(WorkspaceError) as error:
        catalog.transition("project-upstream", reference(digest="f" * 64), action="notify", request_id="notify-2")
    assert error.value.code == "dependency_digest_mismatch"


def test_graph_offers_only_newer_notified_versions_without_revoking_older_selection(manager):
    catalog = DependencyCatalog(manager)
    old = reference("release_old", version="0.1.1")
    current = reference("release_current", version="0.1.2")
    newer = reference("release_newer", version="0.1.10")
    for index, ref in enumerate((old, current, newer)):
        catalog.transition("project-upstream", ref, action="notify", request_id=f"notify-{index}")
    catalog.sync_project("project-alpha", {"format": 1, "deps": {"public": {
        **current, "pack": "dependency-demo", "source_project_id": "project-upstream"}}}, "a" * 40)
    visible = ["project-upstream", "project-alpha"]
    assert catalog.graph(visible)["edges"][0]["notified_versions"] == [newer]
    assert catalog.is_selectable(old)
    catalog.transition("project-upstream", newer, action="stop", request_id="stop-newer", reason="Synthetic test")
    assert catalog.graph(visible)["edges"][0]["notified_versions"] == []
    catalog.sync_project("project-alpha", {"format": 1, "deps": {"public": {
        **newer, "pack": "dependency-demo", "source_project_id": "project-upstream"}}}, "b" * 40)
    edge = catalog.graph(visible)["edges"][0]
    assert edge["recommendation"] == "stopped"
    assert edge["reference"]["release_id"] == newer["release_id"]
    assert edge["notified_versions"] == []


def test_graph_can_resolve_source_from_immutable_release_record(manager):
    catalog = DependencyCatalog(manager)
    catalog.transition("project-upstream", reference(), action="notify", request_id="notify-1")
    catalog.sync_project("project-alpha", {"format": 1, "deps": {
        "public": reference(pack="dependency-demo")}}, "a" * 40)
    assert catalog.graph(["project-upstream", "project-alpha"])["edges"][0]["source"] == "project-upstream"
