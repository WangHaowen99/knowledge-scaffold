"""Synthetic regressions: script batches, repair scope, review, and stale candidates."""
import pytest

from app.kernel.changesets import service, store, worktree
from app.services.workspace import WorkspaceError
from tests.test_changesets import project, agent_write, obj, git, main_write  # noqa: F401


def candidate(project, *, extra=False, invalid_script=False):
    manager, pid, root = project
    base = worktree.rev(root)
    copy = service.copy_for_turn(manager, pid, root)
    agent_write(copy, "ontology/object/订单.md", obj("订单", "Synthetic repaired object"))
    if extra:
        agent_write(copy, "ontology/rule/synthetic_other.md", "# Synthetic unrelated rule\n")
    if invalid_script:
        agent_write(copy, "ontology/scripts/synthetic_bad.py", "def invalid(:\n")
    git(copy, "add", "-A")
    git(copy, "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Synthetic candidate")
    record = service.observe(manager, pid, running=False, checks=False)
    return manager, pid, root, base, record


def restrict(root, record, base):
    return store.update(root, record["id"], repair_scope={
        "base": base, "paths": ["ontology/object/订单.md"],
        "report": "reports/synthetic_check.md", "item_ids": ["1"]})


def test_invalid_script_batch_never_writes_any_member(project):
    manager, pid, root, base, record = candidate(project, invalid_script=True)
    original = (root / "ontology/object/订单.md").read_bytes()
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, record["id"], actor="operator_a")
    assert err.value.code == "check_rejected"
    assert worktree.rev(root) == base
    assert (root / "ontology/object/订单.md").read_bytes() == original
    assert not (root / "ontology/scripts/synthetic_bad.py").exists()
    assert service.settle(manager, pid)["state"] == "pending_confirm"
    assert worktree.rev(root) == base


def test_repair_waits_for_confirmation_then_merges_once(project, monkeypatch):
    monkeypatch.setattr(service.repair, "full_checks", lambda *args: {"errors": 0, "warnings": 0, "findings": []})
    manager, pid, root, base, record = candidate(project)
    restrict(root, record, base)
    pending = service.settle(manager, pid)
    assert pending["state"] == "pending_confirm" and worktree.rev(root) == base
    card = service.round_card(manager, pid, pending["record"], "synthetic-card")
    assert card["requires_review"] and card["can_apply"]
    merged = service.merge(manager, pid, record["id"], actor="operator_a", expected_head=base, expected_tree=record["tree"])
    assert merged["state"] == "merged" and worktree.rev(root) != base
    with pytest.raises(WorkspaceError):
        service.merge(manager, pid, record["id"], actor="operator_a", expected_tree=record["tree"])


def test_out_of_scope_repair_and_stale_repair_never_apply(project):
    manager, pid, root, base, record = candidate(project, extra=True)
    restrict(root, record, base)
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, record["id"], actor="operator_a", expected_tree=record["tree"])
    assert err.value.code == "repair_scope_exceeded" and worktree.rev(root) == base
    assert service.settle(manager, pid)["record"]["checks"]["errors"]
    main_write(root, "reports/synthetic_other.md", "# Synthetic newer report\n")
    new = worktree.rev(root)
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, record["id"], actor="operator_a", expected_tree=record["tree"])
    assert err.value.code == "head_moved" and worktree.rev(root) == new


def test_discard_repair_keeps_mainline_unchanged(project):
    manager, pid, root, base, record = candidate(project)
    restrict(root, record, base)
    service.settle(manager, pid)
    assert service.discard(manager, pid, record["id"], actor="operator_a")["state"] == "discarded"
    assert worktree.rev(root) == base


def test_failed_run_repair_cannot_apply_even_with_valid_diff(project):
    manager, pid, root, base, record = candidate(project)
    restrict(root, record, base)
    store.update(root, record["id"], repair_failed=True)
    pending = service.settle(manager, pid)
    assert pending["record"]["checks"]["errors"]
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, record["id"], actor="operator_a", expected_tree=record["tree"])
    assert err.value.code == "repair_failed" and worktree.rev(root) == base


def test_preexisting_errors_prevent_repair_application(project, monkeypatch):
    manager, pid, root, base, record = candidate(project)
    restrict(root, record, base)
    monkeypatch.setattr(service.repair, "full_checks", lambda *args: {
        "errors": 1, "warnings": 0, "findings": [{"code": "existing_error", "level": "error"}]})
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, record["id"], actor="operator_a", expected_tree=record["tree"])
    assert err.value.code == "check_rejected" and worktree.rev(root) == base


def test_complete_check_unavailable_does_not_allow_application(project, monkeypatch):
    manager, pid, root, base, record = candidate(project)
    restrict(root, record, base)

    def unavailable(*args):
        raise RuntimeError("Synthetic check unavailable")

    monkeypatch.setattr(service.repair, "full_checks", unavailable)
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, record["id"], actor="operator_a", expected_tree=record["tree"])
    assert err.value.code == "check_unavailable" and worktree.rev(root) == base


def test_confirmation_is_bound_to_reviewed_candidate_tree(project):
    manager, pid, root, base, record = candidate(project)
    restrict(root, record, base)
    service.settle(manager, pid)
    copy = service.existing_copy(root)
    agent_write(copy, "ontology/object/订单.md", obj("订单", "Synthetic newer candidate"))
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, record["id"], actor="operator_a", expected_tree=record["tree"])
    assert err.value.code == "repair_candidate_changed" and worktree.rev(root) == base


def test_next_turn_and_startup_cannot_auto_apply_review_candidate(project):
    manager, pid, root, base, record = candidate(project)
    restrict(root, record, base)
    service.settle(manager, pid)
    service.startup_repair(manager)
    assert worktree.rev(root) == base and store.current(root)["state"] == "pending_confirm"
    with pytest.raises(WorkspaceError) as err:
        service.copy_for_turn(manager, pid, root)
    assert err.value.code == "repair_review_pending" and worktree.rev(root) == base
