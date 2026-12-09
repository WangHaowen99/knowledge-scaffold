"""Synthetic regressions for terminal states in autonomous-build test waits."""

import pytest

from tests import autobuild_helpers as helpers
from app.services.autobuild import store


@pytest.mark.parametrize("state", store.ENDED)
def test_unexpected_terminal_state_fails_without_sleeping(monkeypatch, state):
    monkeypatch.setattr(helpers, "run_of", lambda *_: {"state": state, "failure": {"reason": "synthetic_failure"}})
    monkeypatch.setattr(helpers.time, "sleep", lambda *_: pytest.fail("terminal states must fail immediately"))

    with pytest.raises(AssertionError, match=f"{state}.*synthetic_failure"):
        helpers.wait_state(None, "project_alpha", "run_demo", "paused")


@pytest.mark.parametrize("state", store.ENDED)
def test_expected_terminal_state_is_returned(monkeypatch, state):
    run = {"state": state}
    monkeypatch.setattr(helpers, "run_of", lambda *_: run)
    assert helpers.wait_state(None, "project_alpha", "run_demo", state) is run


def test_pending_state_can_progress_to_requested_state(monkeypatch):
    runs = iter(({"state": "running"}, {"state": "paused"}))
    monkeypatch.setattr(helpers, "run_of", lambda *_: next(runs))
    monkeypatch.setattr(helpers.time, "sleep", lambda *_: None)
    assert helpers.wait_state(None, "project_alpha", "run_demo", "paused") == {"state": "paused"}
