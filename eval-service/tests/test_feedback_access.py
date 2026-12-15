from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

from evaluation.feedback import access


def test_concurrent_checks_share_one_package_request(monkeypatch):
    waiting = Event()

    class ObservedFuture(Future):
        def result(self):
            waiting.set()
            return super().result(timeout=5)

    def summary(*args):
        assert waiting.wait(5)
        return {}

    monkeypatch.setattr(access, 'Future', ObservedFuture)
    packages = Mock()
    packages.call.side_effect = summary
    visible = access.PackageAccess(packages).visible
    with ThreadPoolExecutor(max_workers=2) as pool:
        checks = [pool.submit(visible, 'user_a', 'synthetic-token', 'package_a') for _ in range(2)]
        assert all(check.result(timeout=5) for check in checks)
    packages.call.assert_called_once()
