"""Synthetic release selection: bounded catalog reads and current authorization."""

from copy import deepcopy

import pytest

from app.services import hub_packages
from app.services.dependencies import DependencyCatalog, hub
from app.services.dependencies import catalog as catalog_module
from app.services.workspace.errors import WorkspaceError
from tests.test_dependency_runtime import manager, reference


@pytest.fixture
def release_source(manager, monkeypatch):
    meta = {"id": "project-alpha", "owner": "operator_a"}
    monkeypatch.setattr(manager, "get_project", lambda _project_id: dict(meta), raising=False)
    monkeypatch.setattr(hub_packages, "association", lambda _project_id: {"ontology_id": "package-demo"})
    return manager, meta


def _row(release_id, **extra):
    ref = reference(release_id)
    return {"release_id": release_id, "version": ref["version"],
            "package_digest": ref["digest"].removeprefix("sha256:"), **extra}


def test_version_page_reads_catalog_once_and_preserves_status_and_pagination(release_source, monkeypatch):
    manager, _ = release_source
    catalog = DependencyCatalog(manager)
    for release_id in ("release-0", "release-1"):
        catalog.transition("project-alpha", reference(release_id), action="notify", request_id=release_id)
    catalog.transition("project-alpha", reference("release-1"), action="stop",
                       request_id="stop-1", reason="Synthetic correction")
    response = {"items": [_row(f"release-{index}") for index in range(100)],
                "offset": 100, "limit": 100, "total": 250, "next_offset": 200}
    original_response = deepcopy(response)
    calls = []

    def call(method, path, token):
        calls.append((method, path, token))
        return response

    monkeypatch.setattr(hub_packages, "call", call)
    reads = []
    read_state = catalog_module.read_state

    def counted_read(*args):
        reads.append(args[0])
        return read_state(*args)

    monkeypatch.setattr(catalog_module, "read_state", counted_read)
    result = hub.versions(manager, "project-alpha", actor="operator_a", token="synthetic-token",
                          offset=100, limit=100)
    assert len(reads) == 1
    assert calls == [("GET", "/api/packages/package-demo/releases?offset=100&limit=100", "synthetic-token")]
    assert {key: result[key] for key in ("offset", "limit", "total", "next_offset")} == {
        "offset": 100, "limit": 100, "total": 250, "next_offset": 200}
    assert [row["release_id"] for row in result["items"]] == [row["release_id"] for row in response["items"]]
    assert [(row["recommendation"], row["selectable"], row["reason"]) for row in result["items"][:3]] == [
        ("notified", True, ""), ("stopped", False, "Synthetic correction"), ("unnotified", False, "")]
    assert result["items"][0]["package_digest"] == response["items"][0]["package_digest"]
    assert response == original_response


def test_version_page_rechecks_catalog_and_hub_authorization_on_each_request(release_source, monkeypatch):
    manager, _ = release_source
    catalog = DependencyCatalog(manager)
    ref = reference("release-1")
    catalog.transition("project-alpha", ref, action="notify", request_id="notify-1")
    calls = []

    def call(method, path, token):
        calls.append(token)
        if token == "synthetic-revoked":
            raise WorkspaceError("Synthetic access denied", 404, "not_found")
        return {"items": [_row("release-1")], "total": 1, "next_offset": None}

    monkeypatch.setattr(hub_packages, "call", call)
    assert hub.versions(manager, "project-alpha", actor="operator_a", token="synthetic-token")["items"][0]["selectable"]
    catalog.transition("project-alpha", ref, action="stop", request_id="stop-1", reason="Synthetic correction")
    stopped = hub.versions(manager, "project-alpha", actor="operator_a", token="synthetic-token")["items"][0]
    assert stopped["recommendation"] == "stopped" and stopped["selectable"] is False
    with pytest.raises(WorkspaceError) as error:
        hub.versions(manager, "project-alpha", actor="operator_a", token="synthetic-revoked")
    assert error.value.code == "not_found"
    assert calls == ["synthetic-token", "synthetic-token", "synthetic-revoked"]


def test_version_page_rechecks_source_owner_before_calling_hub(release_source, monkeypatch):
    manager, meta = release_source
    calls = []
    monkeypatch.setattr(hub_packages, "call", lambda *args: calls.append(args) or {"items": []})
    assert hub.versions(manager, "project-alpha", actor="operator_a", token="synthetic-token")["items"] == []
    meta["owner"] = "operator_b"
    with pytest.raises(WorkspaceError) as error:
        hub.versions(manager, "project-alpha", actor="operator_a", token="synthetic-token")
    assert error.value.code == "not_found"
    assert len(calls) == 1


@pytest.mark.parametrize("offset, limit", [(-1, 100), (0, 0), (0, 101), (True, 10), (0, True)])
def test_version_page_rejects_invalid_pagination_before_hub(release_source, monkeypatch, offset, limit):
    manager, _ = release_source
    calls = []
    monkeypatch.setattr(hub_packages, "call", lambda *args: calls.append(args) or {"items": []})
    with pytest.raises(WorkspaceError) as error:
        hub.versions(manager, "project-alpha", actor="operator_a", token="synthetic-token", offset=offset, limit=limit)
    assert error.value.code == "invalid_argument"
    assert calls == []
