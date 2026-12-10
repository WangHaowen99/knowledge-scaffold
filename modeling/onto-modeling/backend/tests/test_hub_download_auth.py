"""Hub file downloads keep the same authentication and authorization checks."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import v1


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(v1.auth, "ENABLED", True)
    claims = {"sub": "operator_a", "role": "user"}
    monkeypatch.setattr(v1.auth, "verify_access_token", lambda token: claims if token == "synthetic-access" else None)
    monkeypatch.setattr(v1.auth, "check_access_token", lambda token: (None, "invalid"))
    monkeypatch.setattr(v1.auth, "current_user", lambda token, value: {"role": "user", "password_change_required": False})
    monkeypatch.setattr(v1.auth, "touch", lambda subject: None)
    app = FastAPI()
    app.middleware("http")(v1.auth_middleware)

    @app.get("/{path:path}")
    def route(path: str):
        return {"authenticated": True}

    return TestClient(app)


@pytest.mark.parametrize("path", [
    "/api/v1/projects/project_alpha/hub/releases/release_alpha/download",
    "/api/v1/hub/packages/package_alpha/releases/release_alpha/download",
])
def test_hub_download_accepts_valid_query_token_only(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, params={"token": "synthetic-invalid"}).status_code == 401
    assert client.get(path, params={"token": "synthetic-access"}).json() == {"authenticated": True}


@pytest.mark.parametrize("path", [
    "/api/v1/projects/project_alpha/hub/releases",
    "/api/v1/hub/packages/package_alpha/releases",
    "/api/v1/projects/project_alpha/hub/releases/release_alpha/download/extra",
    "/api/v1/me",
])
def test_other_routes_still_require_authorization_header(client, path):
    assert client.get(path, params={"token": "synthetic-access"}).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer synthetic-access"}).status_code == 200
