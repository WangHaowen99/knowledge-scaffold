"""Synthetic cleanup failures must not leave a session running."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from app.api import deps
from app.kernel.changesets import store
from app.services.agent_sessions import Session
from app.services.workspace.errors import WorkspaceError
from tests.test_session_host import host, result  # noqa: F401


@pytest.mark.parametrize("repair", [False, True])
def test_failed_turn_marks_only_repair_candidates(host, repair):
    manager, project_id, root = host
    candidate = store.create(root, repair_scope={"paths": ["research/report_demo.md"]} if repair else None)
    session = Session(id="session_demo", project_id=project_id, cwd=root)

    assert manager._mark_failed_repair(session) is True
    assert bool(store.get(root, candidate["id"]).get("repair_failed")) == repair


def test_missing_project_still_completes_stopped_turn(host, monkeypatch):
    manager, project_id, root = host
    session = Session(id="session_demo", project_id=project_id, cwd=root, state="running",
                      turns_in_flight=1, interrupt_requested=True)

    def missing(_project_id):
        raise WorkspaceError("Synthetic project missing", 404, "project_not_found")

    monkeypatch.setattr(deps.workspaces, "project_root", missing)
    emit = AsyncMock()
    monkeypatch.setattr(manager, "_emit_workspace_changes", emit)
    asyncio.run(manager._finish_turn(session, result(), "fake"))
    assert session.state == "idle" and session.turns_in_flight == 0
    assert not session.interrupt_requested
    assert any(event["type"] == "result" for event in session.events)
    emit.assert_not_called()


def test_repair_storage_failure_does_not_settle_candidate_or_block_state_cleanup(host, monkeypatch):
    manager, project_id, root = host
    candidate = store.create(root, repair_scope={"paths": ["research/report_demo.md"]})
    session = Session(id="session_demo", project_id=project_id, cwd=root, state="running", turns_in_flight=1)

    def unavailable(*args, **kwargs):
        raise OSError("Synthetic storage unavailable")

    monkeypatch.setattr(store, "update", unavailable)
    spawn = AsyncMock()
    monkeypatch.setattr(manager, "_spawn", spawn)
    manager._settle_after_failure(session)
    spawn.assert_not_called()
    emit = AsyncMock()
    monkeypatch.setattr(manager, "_emit_workspace_changes", emit)
    asyncio.run(manager._finish_turn(session, result(is_error=True), "fake"))
    assert session.state == "idle" and session.turns_in_flight == 0
    assert store.current(root)["id"] == candidate["id"] and store.current(root)["state"] == "open"
    emit.assert_not_called()
