"""Owner-scoped API checks using isolated synthetic dependency projects."""

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.main import app
from app.services import auth
from app.services.dependencies import UpdateStore
from app.services.workspace import _git
from tests.test_dependency_protection import protected, REFERENCE


@pytest.fixture
def client(protected, monkeypatch):
    manager, pid, root, manifest = protected
    monkeypatch.setattr(deps, "workspaces", manager)
    monkeypatch.setattr(auth, "ENABLED", False)
    return TestClient(app), manager, pid, root, manifest


def test_status_settings_and_restore_require_declared_project_plugin(client):
    api, manager, pid, root, _ = client
    prefix = f"/api/v1/projects/{pid}"
    response = api.get(f"{prefix}/deps")
    assert response.status_code == 200
    assert response.json()["protection"]["public"] == "readonly"
    changed = api.put(f"{prefix}/packs/synthetic-builder/settings",
        json={"request_id": "customize_a", "values": {"mode": "custom"}})
    assert changed.status_code == 200
    assert api.get(f"{prefix}/deps").json()["protection"]["public"] == "retain"
    assert api.put(f"{prefix}/packs/unknown/settings",
        json={"request_id": "bad", "values": {}}).status_code == 404


def test_platform_cancel_survives_plugin_page_failure(client):
    api, manager, pid, root, _ = client
    source = {key: value for key, value in REFERENCE.items() if key != "pack"}
    batch = UpdateStore(manager).begin(pid, dependency="public", plugin=REFERENCE["pack"], source=source,
        target={**source, "release_id": "release_b"}, expected_head=_git(root, "rev-parse", "HEAD").strip(),
        request_id="begin_a", mode="extend", plugin_version="1.0.0", parser_version="1")
    response = api.request("DELETE", f"/api/v1/projects/{pid}/write-pause",
        json={"update_id": batch["update_id"], "request_id": "cancel_a"})
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert api.get(f"/api/v1/projects/{pid}/deps").json()["update"] is None


def test_platform_status_keeps_cancel_visible_when_plugin_manifest_missing(client, monkeypatch):
    from app.services.packs.repository import RepositoryError

    api, manager, pid, root, _ = client
    source = {key: value for key, value in REFERENCE.items() if key != "pack"}
    batch = UpdateStore(manager).begin(pid, dependency="public", plugin=REFERENCE["pack"], source=source,
        target={**source, "release_id": "release_b"}, expected_head=_git(root, "rev-parse", "HEAD").strip(),
        request_id="begin_a", mode="extend", plugin_version="1.0.0", parser_version="1")
    monkeypatch.setattr(manager.packs.repository, "manifest",
                        lambda *_: (_ for _ in ()).throw(RepositoryError("not_found", "synthetic unavailable")))
    response = api.get(f"/api/v1/projects/{pid}/deps")
    assert response.status_code == 200
    assert response.json()["update"]["update_id"] == batch["update_id"]
    assert response.json()["protection_error"]["code"] == "base_protection_unavailable"


def test_update_pause_blocks_setting_changes(client):
    api, manager, pid, root, _ = client
    source = {key: value for key, value in REFERENCE.items() if key != "pack"}
    UpdateStore(manager).begin(pid, dependency="public", plugin=REFERENCE["pack"], source=source,
        target={**source, "release_id": "release_b"}, expected_head=_git(root, "rev-parse", "HEAD").strip(),
        request_id="begin_a", mode="extend", plugin_version="1.0.0", parser_version="1")
    response = api.put(f"/api/v1/projects/{pid}/packs/synthetic-builder/settings",
        json={"request_id": "customize_a", "values": {"mode": "custom"}})
    assert response.status_code == 423 and response.json()["code"] == "write_paused"


def test_studio_exposes_pause_and_blocks_drafts_until_cancelled(client):
    from app.services import studio

    api, manager, pid, root, _ = client
    prefix = f"/api/v1/projects/{pid}"
    entry_url = f"{prefix}/studio/entries/object:item_a"
    before = api.get(entry_url).json()
    assert before["write_pause"] is None
    source = {key: value for key, value in REFERENCE.items() if key != "pack"}
    batch = UpdateStore(manager).begin(pid, dependency="public", plugin=REFERENCE["pack"], source=source,
        target={**source, "release_id": "release_b", "version": "0.1.1"},
        expected_head=_git(root, "rev-parse", "HEAD").strip(), request_id="begin_studio",
        mode="extend", plugin_version="1.0.0", parser_version="1")
    expected = {"update_id": batch["update_id"], "target_version": "0.1.1"}
    assert api.get(entry_url).json()["write_pause"] == expected
    assert api.get(f"{prefix}/studio/entries").json()["write_pause"] == expected
    for method, suffix, payload in (
        ("PUT", "/draft", {"content": "synthetic draft", "base_revision": before["revision"]}),
        ("DELETE", "/draft", {}),
        ("POST", "/submit", {}),
    ):
        response = api.request(method, entry_url + suffix, json=payload)
        assert response.status_code == 423 and response.json()["code"] == "write_paused"
    assert studio.get_draft(pid, before["path"]) is None
    assert api.get(entry_url).json()["revision"] == before["revision"]
    api.request("DELETE", f"{prefix}/write-pause",
        json={"update_id": batch["update_id"], "request_id": "cancel_studio"})
    assert api.get(entry_url).json()["write_pause"] is None
    saved = api.put(f"{entry_url}/draft", json={"content": "synthetic draft",
        "base_revision": before["revision"], "expected_draft_update_tag": None})
    assert saved.status_code == 200
    assert api.request("DELETE", f"{entry_url}/draft",
        json={"expected_draft_update_tag": saved.json()["draft"]["draft_update_tag"]}).status_code == 204


def test_plugin_summary_is_bounded_and_does_not_reveal_other_owner_names(client, monkeypatch):
    from app.kernel.writepath import ChangeTx, Origin
    from app.services.dependencies import dump_lock
    from app.services.dependencies.presentation import summary

    _, manager, pid, root, _ = client
    source = manager.create_project("workspace_demo", owner="operator_b")["id"]
    with ChangeTx(manager, pid, Origin("plugin", "operator_a")) as tx:
        tx.write(".onto/deps.lock", dump_lock({"public": {**REFERENCE, "source_project_id": source}}))
        tx.commit("test: synthetic inaccessible source")
    result = summary(manager, pid)
    assert result["sources"]["public"]["name"] == "公共来源不可用"
    assert result["counts"]["object"] == 1
    assert len(result["activity"]) <= 5
    assert "owner" not in result["project"]


def test_graph_filters_before_counts_and_historical_source_is_fixed(client):
    from app.kernel.writepath import ChangeTx, Origin
    from app.services.dependencies import dump_lock

    api, manager, pid, root, _ = client
    manager._update_meta(pid, owner="local")
    source = manager.create_project("source_demo", owner="local")["id"]
    hidden = manager.create_project("workspace_demo", owner="operator_b")["id"]
    with ChangeTx(manager, pid, Origin("plugin", "operator_a")) as tx:
        tx.write(".onto/deps.lock", dump_lock({"public": {**REFERENCE, "source_project_id": source}}))
        tx.commit("test: synthetic source edge")
    historical = _git(root, "rev-parse", "HEAD").strip()
    prefix = f"/api/v1/projects/{pid}/deps/graph"
    current = api.get(prefix).json()
    assert current["total"] == 1
    assert hidden not in {item["id"] for item in current["nodes"]}
    assert current["edges"][0]["reference"]["release_id"] == "release_a"
    with ChangeTx(manager, pid, Origin("plugin", "operator_a")) as tx:
        tx.write(".onto/deps.lock", dump_lock({"public": {**REFERENCE, "release_id": "release_b", "source_project_id": source}}))
        tx.commit("test: synthetic new release edge")
    saved = api.get(prefix, params={"commit": historical}).json()
    assert saved["edges"][0]["reference"]["release_id"] == "release_a"


def test_declared_plugin_bridge_uses_current_project_and_rejects_missing_request_id(client):
    api, _, pid, _, _ = client
    endpoint = f"/api/v1/projects/{pid}/packs/synthetic-builder/dependency-call"
    result = api.post(endpoint, json={"method": "deps.summary"})
    assert result.status_code == 200
    assert result.json()["project"]["id"] == pid
    assert result.json()["counts"]["object"] == 1
    invalid = api.post(endpoint, json={"method": "settings.set", "params": {"values": {"mode": "custom"}}})
    assert invalid.status_code == 400
