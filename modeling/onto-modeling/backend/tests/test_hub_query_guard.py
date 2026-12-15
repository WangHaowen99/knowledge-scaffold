"""Tests for external Hub package query rate limiting and concurrency isolation."""
from __future__ import annotations

import threading
import time

import pytest

from app.services import hub_query_guard
from app.services.workspace import WorkspaceError


@pytest.fixture(autouse=True)
def _reset_guard():
    hub_query_guard.reset_state()
    yield
    hub_query_guard.reset_state()


def test_query_credential_rate_limit_enforced_per_credential(monkeypatch):
    monkeypatch.setenv('ONTO_HUB_QUERY_RATE_LIMIT_PER_MINUTE', '3')
    now = 1000.0
    for offset in range(3):
        hub_query_guard.check_rate_limit('hubq_cred_a.secret', now=now + offset)
    with pytest.raises(WorkspaceError) as exc_info:
        hub_query_guard.check_rate_limit('hubq_cred_a.secret', now=now + 3)
    assert exc_info.value.status == 429
    assert exc_info.value.code == 'query_rate_limited'

    # 另一枚查询凭证不受影响
    hub_query_guard.check_rate_limit('hubq_cred_b.secret', now=now + 3)

    # 超过 60 秒滑动窗口后自动恢复
    hub_query_guard.check_rate_limit('hubq_cred_a.secret', now=now + 61.0)


def test_query_concurrency_guard_rejects_excess_with_503(monkeypatch):
    monkeypatch.setenv('ONTO_HUB_QUERY_MAX_CONCURRENCY', '1')
    monkeypatch.setattr(hub_query_guard, 'DEFAULT_ACQUIRE_TIMEOUT_SECONDS', 0.05)

    entered = threading.Event()
    release = threading.Event()

    def holder():
        with hub_query_guard.guard('hubq_cred_a.secret'):
            entered.set()
            release.wait(timeout=2.0)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    try:
        assert entered.wait(timeout=1.0)
        with pytest.raises(WorkspaceError) as exc_info:
            with hub_query_guard.guard('hubq_cred_b.secret'):
                pass
        assert exc_info.value.status == 503
        assert exc_info.value.code == 'hub_query_busy'
    finally:
        release.set()
        thread.join(timeout=2.0)
