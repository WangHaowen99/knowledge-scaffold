"""Project metadata compatibility and isolation; all records and identities are synthetic."""

import json

import pytest

from app.api import deps
from app.routers import publish
from app.services import auth, mainline
from app.services.workspace import META_FILE, WorkspaceError
from tests.test_ownership import OWNER, OTHER, TOKENS, _h, client, manager  # noqa: F401


LEGACY_RELEASE = {
    "at": 1_700_000_000,
    "by": "operator_a",
    "degraded": False,
    "unbound_count": 0,
    "unbound_objects": [],
}


@pytest.mark.parametrize("role", ["user", "ops", "admin"])
@pytest.mark.parametrize("record", [LEGACY_RELEASE, {**LEGACY_RELEASE, "version": "0.2.0"}])
def test_list_and_detail_accept_legacy_release_audit(client, manager, monkeypatch, role, record):
    monkeypatch.setattr(
        auth, "verify_access_token",
        lambda token: {"sub": OWNER, "role": role} if token == "synthetic-owner" else TOKENS.get(token),
    )
    own = manager.create_project("project_alpha", owner=OWNER, goal="Synthetic goal")
    manager.create_project("project_beta", owner=OTHER, goal="Other synthetic goal")
    manager._update_meta(own["id"], last_package_publish=record)
    path = manager.project_root(own["id"]) / META_FILE
    before = path.read_bytes()
    expected = {"version": "0.2.0", "at": deps.iso(record["at"])} if "version" in record else None

    response = client.get("/api/v1/projects", headers=_h("synthetic-owner"))
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [own["id"]]
    assert response.json()["items"][0]["last_release"] == expected
    detail = client.get(f"/api/v1/projects/{own['id']}", headers=_h("synthetic-owner"))
    assert detail.status_code == 200 and detail.json()["last_release"] == expected
    assert path.read_bytes() == before


@pytest.mark.parametrize("record", [None, {}, [], ["synthetic"], "synthetic", {"version": None}, {"version": 2}, {"version": " "}])
def test_invalid_release_summary_does_not_break_project(client, manager, record):
    own = manager.create_project("project_alpha", owner=OWNER)
    manager._update_meta(own["id"], last_package_publish=record)
    response = client.get("/api/v1/projects", headers=_h("owner-token"))
    assert response.status_code == 200
    assert response.json()["items"][0]["last_release"] is None


@pytest.mark.parametrize("record", [LEGACY_RELEASE, None, ["synthetic"], {"version": ""}])
def test_publish_check_accepts_audit_without_release_version(monkeypatch, record):
    def unexpected_lookup(*args):
        pytest.fail("Audit without a version must not be used to look up a release")

    monkeypatch.setattr(publish, "find_release", unexpected_lookup)
    assert publish._last_release("project-alpha", None, record) is None


@pytest.mark.parametrize("embedded_id", ["missing", None, "project-missing", "other_project", "../project-other"])
def test_directory_identity_is_consistent_without_rewriting_metadata(client, manager, embedded_id):
    own = manager.create_project("project_alpha", owner=OWNER, goal="Synthetic goal")
    other = manager.create_project("project_beta", owner=OTHER, goal="Other synthetic goal")
    root = manager.project_root(own["id"])
    path = root / META_FILE
    meta = json.loads(path.read_bytes())
    if embedded_id == "missing":
        meta.pop("id")
    else:
        meta["id"] = other["id"] if embedded_id == "other_project" else embedded_id
    path.write_text(json.dumps(meta), encoding="utf-8")
    before = path.read_bytes()

    assert manager.get_project(own["id"])["id"] == own["id"]
    assert {item["id"] for item in manager._project_metas()} == {own["id"], other["id"]}
    assert {item["id"] for item in manager.list_projects()} == {own["id"], other["id"]}
    listed = client.get("/api/v1/projects", headers=_h("owner-token"))
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [own["id"]]
    card = listed.json()["items"][0]
    assert card["head"] == mainline.state(root)["head"]
    assert card["goal"] == "Synthetic goal"
    detail = client.get(f"/api/v1/projects/{own['id']}", headers=_h("owner-token"))
    assert detail.status_code == 200 and detail.json()["id"] == own["id"]
    denied = client.get(f"/api/v1/projects/{other['id']}", headers=_h("owner-token"))
    assert denied.status_code == 403
    assert path.read_bytes() == before


@pytest.mark.parametrize("raw", ["[]", "null", '"synthetic"', "{", ""])
def test_invalid_metadata_is_skipped_in_list_and_has_explicit_detail_error(client, manager, raw):
    good = manager.create_project("project_alpha", owner=OWNER)
    bad = manager.create_project("project_beta", owner=OWNER)
    (manager.project_root(bad["id"]) / META_FILE).write_text(raw, encoding="utf-8")
    assert {item["id"] for item in manager._project_metas()} == {good["id"]}
    response = client.get("/api/v1/projects", headers=_h("owner-token"))
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [good["id"]]
    with pytest.raises(WorkspaceError) as exc:
        manager.get_project(bad["id"])
    assert exc.value.status == 503 and exc.value.code == "project_metadata_unavailable"


def test_create_cannot_override_generated_workspace_id(manager):
    meta = manager.create_project("project_alpha", owner=OWNER, id="project-replaced")
    assert meta["id"] != "project-replaced"
    assert manager.project_root(meta["id"]).name == meta["id"]
    assert manager.get_project(meta["id"])["id"] == meta["id"]
