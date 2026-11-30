"""Synthetic scheduling checks: prepare authorized sources only before real sends."""

import asyncio

import pytest

from app.services.dependencies import integration
from app.services.workspace import WorkspaceError
from test_session_pool import _settle, pool_env  # noqa: F401


def test_sources_are_prepared_once_per_turn_and_not_for_queued_or_steered_messages(pool_env, tmp_path, monkeypatch):
    manager, _, _ = pool_env
    prepared = []
    monkeypatch.setattr(integration, "turn_needs_check", lambda *_: True)
    monkeypatch.setattr(integration, "require_unpaused", lambda *_: None)
    monkeypatch.setattr(integration, "prepare_agent_turn", lambda _manager, pid, cwd: prepared.append((pid, cwd)))

    async def scenario():
        root = tmp_path / "workspace"
        session = await manager.send("project_alpha", root, "synthetic first turn")
        await _settle(manager, "project_alpha")
        assert prepared == [("project_alpha", root)]
        await manager.send("project_alpha", root, "synthetic steer")
        await manager.send("project_alpha", root, "/ontology-validate")
        assert prepared == [("project_alpha", root)]
        await manager.send("project_beta", tmp_path / "queued", "synthetic queued turn")
        assert manager.get("project_beta").state == "queued"
        assert prepared == [("project_alpha", root)]
        manager.cancel_next("project_alpha", session.conversation_id)
        await manager.interrupt("project_beta")
        session.set_state("idle")
        await manager.send("project_alpha", root, "synthetic second turn")
        assert prepared == [("project_alpha", root), ("project_alpha", root)]
        await manager.shutdown()

    asyncio.run(scenario())


def test_update_pause_is_checked_before_accepting_message(pool_env, tmp_path, monkeypatch):
    manager, _, _ = pool_env
    monkeypatch.setattr(integration, "turn_needs_check", lambda *_: True)

    def paused(*_):
        raise WorkspaceError("synthetic update pause", 423, "write_paused")

    monkeypatch.setattr(integration, "require_unpaused", paused)

    async def scenario():
        with pytest.raises(WorkspaceError) as caught:
            await manager.send("project_alpha", tmp_path, "synthetic turn")
        assert caught.value.code == "write_paused"
        assert manager.get("project_alpha") is None
        await manager.shutdown()

    asyncio.run(scenario())


def test_queued_turn_rechecks_before_sending_after_slot_is_released(pool_env, tmp_path, monkeypatch):
    manager, clients, _ = pool_env
    checked = []
    denied = set()
    monkeypatch.setattr(integration, "turn_needs_check", lambda *_: True)
    monkeypatch.setattr(integration, "require_unpaused", lambda *_: None)

    def prepare(_manager, pid, cwd):
        checked.append(pid)
        if pid in denied:
            raise WorkspaceError("synthetic update pause", 423, "write_paused")

    monkeypatch.setattr(integration, "prepare_agent_turn", prepare)

    async def scenario():
        await manager.send("project_alpha", tmp_path / "first", "synthetic first turn")
        await _settle(manager, "project_alpha")
        await manager.send("project_beta", tmp_path / "second", "synthetic queued turn")
        assert manager.get("project_beta").state == "queued"
        assert checked == ["project_alpha"]
        denied.add("project_beta")
        await manager.discard("project_alpha")
        await asyncio.gather(*manager._tasks)
        session = await _settle(manager, "project_beta")
        assert checked == ["project_alpha", "project_beta"]
        assert session.state == "error"
        assert all("synthetic queued turn" not in client.queries for client in clients)
        assert clients[0].terminated
        assert not clients[-1].connected
        assert manager.active_count() == 0
        assert session.turns_in_flight == 0
        await manager.shutdown()

    asyncio.run(scenario())
