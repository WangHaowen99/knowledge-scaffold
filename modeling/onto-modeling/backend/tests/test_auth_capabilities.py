"""Synthetic Auth capability/account probes preserve the existing role boundary."""

import io
import json

import pytest

from app import config
from app.governance import auth_capabilities as capabilities
from app.services import auth


@pytest.mark.parametrize("roles,users,expected", [
    (None, [], "无法确认"), (["admin", "user"], [], "不支持"),
    (["ops"], [], "没有可用"), (["ops"], [{"role": "admin"}], "没有可用"),
    (["ops"], [{"role": "ops", "disabled": True}], "没有可用"),
    (["ops"], [{"role": "ops"}], None),
])
def test_role_readiness(monkeypatch, roles, users, expected):
    monkeypatch.setattr(auth, "ENABLED", True)
    monkeypatch.setattr(auth, "AUTH_URL", "https://auth.example.com")
    monkeypatch.setattr(config, "AUTH_ADMIN_TOKEN", "synthetic-admin-token")
    responses = iter([{"roles_supported": roles}, {"users": users}])
    monkeypatch.setattr(capabilities, "_open", lambda *a, **kw: io.BytesIO(json.dumps(next(responses)).encode()))
    status, detail = capabilities.probe_ops()
    assert status == ("warn" if expected else "ok")
    assert expected in detail if expected else detail is None


def test_unavailable_and_local(monkeypatch):
    monkeypatch.setattr(auth, "ENABLED", True)
    def fail(*args, **kwargs):
        raise OSError("synthetic-secret")
    monkeypatch.setattr(capabilities, "_open", fail)
    status, detail = capabilities.probe_ops()
    assert status == "warn" and "synthetic-secret" not in detail
    monkeypatch.setattr(auth, "ENABLED", False)
    assert capabilities.probe_ops()[0] == "ok"


def test_missing_admin_credential_does_not_list_accounts(monkeypatch):
    monkeypatch.setattr(auth, "ENABLED", True)
    monkeypatch.setattr(config, "AUTH_ADMIN_TOKEN", "")
    calls = []
    def respond(request):
        calls.append(request)
        return io.BytesIO(b'{"roles_supported":["ops"]}')
    monkeypatch.setattr(capabilities, "_open", respond)
    status, detail = capabilities.probe_ops()
    assert status == "warn" and "管理接口凭据" in detail
    assert len(calls) == 1


def test_admin_credential_is_not_forwarded_on_redirect():
    handler = capabilities._NoRedirect()
    assert handler.redirect_request(None, None, 302, "", {}, "https://other.example.com") is None
