"""account.py against a fake auth-server admin API on a loopback port (it uses urllib, so a real socket)."""

from __future__ import annotations

import json
import secrets
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import account  # noqa: E402


class FakeAuth:
    def __init__(self, admin_token: str) -> None:
        self.admin_token = admin_token
        self.users: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []


def _handler(state: FakeAuth) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            return

        def _reply(self, status: int, payload: object) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _body(self) -> bytes:
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def _admin(self) -> bool:
            if self.headers.get("X-Admin-Token") == state.admin_token:
                return True
            self._reply(401, {"error": "unauthorized"})
            return False

        def do_GET(self) -> None:  # noqa: N802 - http.server's naming
            state.calls.append(("GET", self.path))
            if self._admin():
                users = [{"username": u, "role": r["role"]} for u, r in state.users.items()]
                self._reply(200, {"users": users})

        def do_POST(self) -> None:  # noqa: N802
            state.calls.append(("POST", self.path))
            raw = self._body()
            if self.path == "/token":
                form = dict(urllib.parse.parse_qsl(raw.decode("utf-8")))
                user = state.users.get(form.get("username", ""))
                ok = user is not None and user["password"] == form.get("password")
                self._reply(200 if ok else 400, {"access_token": "t"} if ok else {"error": "invalid_grant"})
                return
            if self._admin():
                body = json.loads(raw)
                if body["username"] in state.users:
                    self._reply(400, {"error": "用户已存在"})
                    return
                state.users[body["username"]] = {"password": body["password"], "role": body.get("role", "user")}
                self._reply(201, {"user": {"username": body["username"]}})

        def do_PUT(self) -> None:  # noqa: N802
            state.calls.append(("PUT", self.path))
            if not self._admin():
                return
            name = urllib.parse.unquote(self.path.rsplit("/", 1)[-1])
            body = json.loads(self._body())
            state.users[name].update({k: v for k, v in body.items() if k in ("password", "role")})
            self._reply(200, {"success": True})

    return Handler


@pytest.fixture()
def auth() -> Iterator[tuple[FakeAuth, str]]:
    state = FakeAuth(secrets.token_hex(16))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_creates_the_account_once(auth: tuple[FakeAuth, str]) -> None:
    state, base = auth
    password = "Kb-" + secrets.token_hex(12)
    assert account.ensure(base, state.admin_token, "onto-svc", password, "admin") == "created"
    assert state.users["onto-svc"] == {"password": password, "role": "admin"}
    assert account.ensure(base, state.admin_token, "onto-svc", password, "admin") == "exists"
    assert [c for c in state.calls if c[0] == "PUT"] == []


def test_a_changed_password_is_reset_and_the_role_restored(auth: tuple[FakeAuth, str]) -> None:
    state, base = auth
    state.users["onto-svc"] = {"password": "Kb-" + secrets.token_hex(12), "role": "user"}
    password = "Kb-" + secrets.token_hex(12)
    assert account.ensure(base, state.admin_token, "onto-svc", password, "admin") == "password reset"
    assert state.users["onto-svc"] == {"password": password, "role": "admin"}


def test_a_wrong_admin_token_fails(auth: tuple[FakeAuth, str]) -> None:
    _, base = auth
    with pytest.raises(account.Failure):
        account.ensure(base, secrets.token_hex(16), "onto-svc", "Kb-" + secrets.token_hex(12), "admin")


def test_main_prints_no_secret(auth: tuple[FakeAuth, str], monkeypatch: pytest.MonkeyPatch,
                               capsys: pytest.CaptureFixture[str]) -> None:
    state, base = auth
    password = "Kb-" + secrets.token_hex(12)
    for name, value in {"KSAUTH_URL": base, "KSAUTH_ADMIN_TOKEN": state.admin_token,
                        "ONTO_ACCOUNT_PASSWORD": password}.items():
        monkeypatch.setenv(name, value)
    assert account.main() == 0
    printed = capsys.readouterr()
    assert "onto-svc: created" in printed.out
    assert password not in printed.out + printed.err
    assert state.admin_token not in printed.out + printed.err


def test_main_needs_the_admin_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KSAUTH_ADMIN_TOKEN", raising=False)
    monkeypatch.setenv("ONTO_ACCOUNT_PASSWORD", "Kb-" + secrets.token_hex(12))
    assert account.main() == 2
