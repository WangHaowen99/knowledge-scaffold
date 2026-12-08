from __future__ import annotations

import json
import secrets

import httpx
import pytest
from fastapi.testclient import TestClient

from kb_auth.app import Settings, create_app
from kb_auth.directory import AuthServer
from kb_auth.jws import JwsError, b64url, b64url_decode, parse_jwks, verify

# generated per run: no credential-looking literal in the repository
PASSWORD = secrets.token_urlsafe(12)
WRONG = secrets.token_urlsafe(12)


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class FakeAuthServer:
    """auth-server's /token (password and refresh_token grants) and /userinfo, with synthetic users."""

    def __init__(self) -> None:
        self.users = {"alice": {"role": "user", "password_change_required": False},
                      "root": {"role": "admin", "password_change_required": False},
                      "newbie": {"role": "user", "password_change_required": True}}
        self.version = {name: 1 for name in self.users}
        self.down = False
        self.calls: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path)
        if self.down:
            return httpx.Response(503)
        if request.url.path == "/token":
            form = dict(httpx.QueryParams(request.content.decode()))
            if form["grant_type"] == "password":
                name = form["username"]
                if name not in self.users or form["password"] != PASSWORD:
                    return httpx.Response(400, json={"error": "invalid_grant"})
            else:
                name, _, version = form["refresh_token"].partition(":")
                if name not in self.users or version != str(self.version[name]):
                    return httpx.Response(400, json={"error": "invalid_grant"})
            ticket = f"{name}:{self.version[name]}"
            return httpx.Response(200, json={"access_token": ticket, "refresh_token": ticket})
        name, _, version = request.headers["authorization"].removeprefix("Bearer ").partition(":")
        if name not in self.users or version != str(self.version[name]):
            return httpx.Response(401, json={"error": "invalid_token"})
        return httpx.Response(200, json={"sub": name, **self.users[name]})


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    server = FakeAuthServer()
    settings = Settings(state_dir=str(tmp_path / "state"), secure_cookie=False, tenant="tenant-a")
    directory = AuthServer("https://ks-auth.example.com", tenant="tenant-a", admin_roles=("kb-admin", "swarm-admin"),
                           transport=httpx.MockTransport(server.handle))
    client = TestClient(create_app(settings, clock=clock, directory=directory), follow_redirects=False)
    return client, clock, server


def login(client, username="alice", secret=None, next_path="/chat"):
    return client.post("/auth/login", data={"username": username, "password": secret or PASSWORD, "next": next_path})


def assertion(client, clock) -> dict:
    token = client.get("/auth/verify").headers["x-identity-assertion"]
    keys = parse_jwks(client.get("/.well-known/jwks.json").json())
    return verify(token, keys, issuer="kb-auth", audience="swarm", now=clock.now)


def test_verify_without_session_is_401(env):
    client, _, _ = env
    assert client.get("/auth/verify").status_code == 401


def test_login_then_verify_issues_signed_assertion(env):
    client, clock, _ = env
    resp = login(client)
    assert resp.status_code == 303 and resp.headers["location"] == "/chat"
    assert client.get("/auth/verify").status_code == 204
    claims = assertion(client, clock)
    assert claims["sub"] == "alice" and claims["tenant"] == "tenant-a"
    assert claims["groups"] == [] and claims["roles"] == []
    assert claims["exp"] - claims["iat"] == 300


def test_an_auth_server_admin_gets_the_admin_roles(env):
    client, clock, _ = env
    login(client, username="root")
    assert assertion(client, clock)["roles"] == ["kb-admin", "swarm-admin"]


def test_assertion_tampering_and_audience_are_caught(env):
    client, clock, _ = env
    login(client)
    token = client.get("/auth/verify").headers["x-identity-assertion"]
    keys = parse_jwks(client.get("/.well-known/jwks.json").json())
    head, body, sig = token.split(".")
    claims = json.loads(b64url_decode(body))
    claims["sub"] = "bob"
    forged = ".".join([head, b64url(json.dumps(claims).encode()), sig])
    with pytest.raises(JwsError, match="signature"):
        verify(forged, keys, issuer="kb-auth", audience="swarm", now=clock.now)
    with pytest.raises(JwsError, match="audience"):
        verify(token, keys, issuer="kb-auth", audience="kb-gateway", now=clock.now)
    with pytest.raises(JwsError, match="expired"):
        verify(token, keys, issuer="kb-auth", audience="swarm", now=clock.now + 3600)


def test_other_algorithms_are_refused(env):
    client, clock, _ = env
    keys = parse_jwks(client.get("/.well-known/jwks.json").json())
    none_token = b64url(b'{"alg":"none"}') + "." + b64url(b'{"sub":"alice"}') + "."
    with pytest.raises(JwsError):
        verify(none_token, keys, issuer="kb-auth", audience="swarm", now=clock.now)


def test_wrong_password_unknown_user_and_password_to_change(env):
    client, _, _ = env
    assert login(client, secret=WRONG).status_code == 401
    assert login(client, username="nobody").status_code == 401
    refused = login(client, username="newbie")
    assert refused.status_code == 401 and "修改初始密码" in refused.text
    assert client.get("/auth/verify").status_code == 401


def test_auth_server_down_at_login(env):
    client, _, server = env
    server.down = True
    assert login(client).status_code == 503


def test_repeated_failures_are_throttled(env):
    client, clock, _ = env
    for _ in range(5):
        assert login(client, secret=WRONG).status_code == 401
    assert login(client).status_code == 429
    clock.now += 301
    assert login(client).status_code == 303


def test_open_redirect_is_refused(env):
    client, _, _ = env
    assert login(client, next_path="//evil.example.com/").headers["location"] == "/"
    assert login(client, next_path="https://evil.example.com/").headers["location"] == "/"


def test_logout_revokes_the_cookie(env):
    client, _, _ = env
    login(client)
    cookie = client.cookies.get("kbs_session")
    client.post("/auth/logout")
    client.cookies.set("kbs_session", cookie)
    assert client.get("/auth/verify").status_code == 401


def test_sessions_are_rechecked_at_auth_server(env):
    client, clock, server = env
    login(client)
    asked = len(server.calls)
    assert client.get("/auth/verify").status_code == 204
    assert len(server.calls) == asked  # checked at login, not again within recheck_s
    clock.now += 61
    assert client.get("/auth/verify").status_code == 204
    assert len(server.calls) > asked
    # a password change or a revocation bumps the token version at auth-server
    server.version["alice"] += 1
    clock.now += 61
    assert client.get("/auth/verify").status_code == 401


def test_a_deleted_user_loses_the_session(env):
    client, clock, server = env
    login(client)
    del server.users["alice"]
    clock.now += 61
    assert client.get("/auth/verify").status_code == 401


def test_a_short_auth_server_outage_keeps_checked_sessions(env):
    client, clock, server = env
    login(client)
    server.down = True
    clock.now += 61
    assert client.get("/auth/verify").status_code == 204
    clock.now += 300
    assert client.get("/auth/verify").status_code == 401


def test_session_expires(env):
    client, clock, _ = env
    login(client)
    clock.now += 12 * 3600 + 1
    assert client.get("/auth/verify").status_code == 401


def test_login_page_escapes_next(env):
    client, _, _ = env
    page = client.get('/auth/login?next=/"><script>').text
    assert "<script>" not in page
