from __future__ import annotations

import json
import secrets

import pytest
from fastapi.testclient import TestClient

from kb_auth.app import Settings, create_app
from kb_auth.jws import JwsError, b64url, b64url_decode, parse_jwks, verify
from kb_auth.users import UserFileError, check_password, hash_password, parse_users

# generated per run: no credential-looking literal in the repository
PASSWORD = secrets.token_urlsafe(12)
WRONG = secrets.token_urlsafe(12)


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def env(tmp_path):
    hashed = hash_password(PASSWORD)
    users = tmp_path / "users.yaml"
    users.write_text(
        "users:\n"
        f"  - {{id: alice, name: 张三, tenant: tenant-a, groups: [finance], password: '{hashed}'}}\n"
        f"  - {{id: bob, name: 李四, tenant: tenant-a, groups: [rnd], password: '{hashed}', disabled: true}}\n",
        encoding="utf-8",
    )
    clock = Clock()
    settings = Settings(users_file=str(users), state_dir=str(tmp_path / "state"), secure_cookie=False)
    client = TestClient(create_app(settings, clock=clock), follow_redirects=False)
    return client, clock, users


def login(client, username="alice", secret=None, next_path="/chat"):
    return client.post("/auth/login", data={"username": username, "password": secret or PASSWORD, "next": next_path})


def test_password_hash_round_trip():
    stored = hash_password(PASSWORD)
    assert stored.startswith("scrypt$")
    assert check_password(PASSWORD, stored)
    assert not check_password(WRONG, stored)
    assert not check_password(PASSWORD, "plain")


def test_plain_passwords_are_rejected():
    with pytest.raises(UserFileError):
        parse_users({"users": [{"id": "alice", "tenant": "t", "password": PASSWORD}]})


def test_verify_without_session_is_401(env):
    client, _, _ = env
    assert client.get("/auth/verify").status_code == 401


def test_login_then_verify_issues_signed_assertion(env):
    client, clock, _ = env
    resp = login(client)
    assert resp.status_code == 303 and resp.headers["location"] == "/chat"
    resp = client.get("/auth/verify")
    assert resp.status_code == 204
    token = resp.headers["x-identity-assertion"]
    keys = parse_jwks(client.get("/.well-known/jwks.json").json())
    claims = verify(token, keys, issuer="kb-auth", audience="swarm", now=clock.now)
    assert claims["sub"] == "alice" and claims["tenant"] == "tenant-a" and claims["groups"] == ["finance"]
    assert claims["exp"] - claims["iat"] == 300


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


def test_wrong_password_and_disabled_user(env):
    client, _, _ = env
    assert login(client, secret=WRONG).status_code == 401
    assert login(client, username="bob").status_code == 401
    assert client.get("/auth/verify").status_code == 401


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


def test_disabling_a_user_ends_the_session(env):
    client, clock, users = env
    login(client)
    assert client.get("/auth/verify").status_code == 204
    disabled = users.read_text(encoding="utf-8").replace("finance], password", "finance], disabled: true, password")
    users.write_text(disabled, encoding="utf-8")
    import os

    os.utime(users, (clock.now + 10, clock.now + 10))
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


def test_cli_prints_hash_to_stdout_and_errors_to_stderr(monkeypatch, capsys):
    from kb_auth import cli

    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PASSWORD)
    assert cli.main(["cli", "hash-password"]) == 0
    out, err = capsys.readouterr()
    assert check_password(PASSWORD, out.strip()) and err == ""

    assert cli.main(["cli"]) == 2
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("usage:")
