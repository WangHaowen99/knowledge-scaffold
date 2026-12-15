"""Exercise the enterprise browser handoff without contacting a real Hub."""

import json
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from jiuwenswarm.channels.web import enterprise_hub_oauth, hub_oauth
from jiuwenswarm.channels.web.enterprise_catalog import User


START = "/marketplace-oauth/hub/start"
RESULT = "/marketplace-oauth/hub/result"
CALLBACK = "/oauth/hub/callback"


@pytest.fixture
def browser(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "gitcode")
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://hub.example.com")
    monkeypatch.delenv("SKILLHUB_OAUTH_BASE_URL", raising=False)
    monkeypatch.setattr(hub_oauth, "_attempts", {})
    app = FastAPI()
    users = [User("example-user", {})]

    async def current_user(request):
        if not users:
            raise HTTPException(401)
        return users[0]

    enterprise_hub_oauth.register(app, current_user)
    with TestClient(app, headers={"X-Forwarded-Host": "localhost:8100"}) as client:
        yield client, users


@pytest.mark.parametrize("provider", ["gitcode", "github"])
def test_authorization_handoff(browser, monkeypatch, provider):
    client, users = browser
    started = client.post(START, json={"provider": provider})
    assert started.status_code == 200
    assert started.headers["cache-control"] == "no-store"
    attempt = started.json()
    authorize = urlsplit(attempt["authorize_url"])
    assert authorize.hostname == "hub.example.com"
    assert authorize.path == f"/api/v1/auth/oauth/{provider}/start"
    callback = urlsplit(parse_qs(authorize.query)["redirect_to"][0])
    assert callback.port == 8100 and callback.path == CALLBACK
    assert parse_qs(callback.query)["flow"] == [attempt["flow"]]
    fields = {key: attempt[key] for key in ("flow", "claim")}
    assert client.post(RESULT, json=fields).json() == {"status": "pending"}

    def exchange(request, timeout):
        assert urlsplit(request.full_url).path == f"/api/v1/auth/oauth/{provider}/session"
        return BytesIO(json.dumps({"data": {"access_token": "synthetic"}}).encode())

    monkeypatch.setattr(hub_oauth, "urlopen", exchange)
    response = client.get(CALLBACK, params={"flow": fields["flow"], "oauth_session": "mock-session"},
                          follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["location"] == "/oauth/hub/done"
    assert "window.close()" in client.get(response.headers["location"]).text
    users.insert(0, User("another-example", {}))
    assert client.post(RESULT, json=fields).status_code == 404
    users.pop(0)
    result = client.post(RESULT, json=fields)
    assert result.json()["status"] == "complete"
    assert result.json()["provider"] == provider
    assert result.headers["cache-control"] == "no-store"
    assert client.post(RESULT, json=fields).status_code == 404


def test_cancel_and_require_enterprise_user(browser):
    client, users = browser
    attempt = client.post(START, json={"provider": "github"}).json()
    fields = {key: attempt[key] for key in ("flow", "claim")}
    user = users.pop()
    assert client.post(START, json={"provider": "github"}).status_code == 401
    assert client.post(RESULT, json=fields).status_code == 401
    client.get(CALLBACK, params={"flow": fields["flow"], "oauth_error": "cancelled"})
    users.append(user)
    assert client.post(RESULT, json=fields).json()["status"] == "failed"


def test_mode_and_request_contract(browser, monkeypatch):
    client, _ = browser
    assert client.post(START, json={"provider": []}).status_code == 400
    assert client.post(START, json={"provider": "unsupported"}).status_code == 400
    assert client.post(START, data={"provider": "github"}).status_code == 415
    assert client.post(RESULT, json={}).status_code == 400
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
    assert client.post(START, json={"provider": "github"}).status_code == 403
