"""Contract routes against the fake engine: capabilities, workspaces, materials, publish, keys, idempotency."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from onto_kit.testing import TokenMinter

from modeling_adapter.app import create_app

from .conftest import Adapter, of_type, settings_for

SOURCE = {"kind": "kb", "kb_id": "kb1", "doc_id": "d1", "folder": "运行规程/巡检", "title": "巡检规程"}


async def _workspace(adapter: Adapter, package_id: str = "pkg_demo", **body) -> str:
    resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": package_id, "name": "设备运维本体", **body})
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["workspace_id"]


async def _upload(adapter: Adapter, wid: str, filename: str, source: dict, **kwargs):
    return await adapter.call("POST", f"/v1/workspaces/{wid}/materials",
                              files={"file": (filename, b"synthetic text", "text/plain")},
                              data={"meta": json.dumps({"source": source}, ensure_ascii=False)}, **kwargs)


async def test_capabilities_and_health(adapter):
    caps = (await adapter.client.get("/v1/capabilities")).json()
    assert caps["contract"] == "modeling-agent/v1"
    assert caps["provider"] == {"type": "onto-modeling", "version": "0.0.fake", "label": "建模"}
    assert "evaluation" not in caps["features"] and "auto_build" in caps["features"]
    assert caps["limits"] == {"max_material_mb": 20, "max_materials": 500}
    assert (await adapter.client.get("/v1/health")).json() == {"ok": True, "engine": {"reachable": True,
                                                                                       "version": "0.0.fake"}}


async def test_health_when_the_engine_is_down(service_key, tmp_path):
    adapter = Adapter(create_app(settings_for("http://127.0.0.1:9", tmp_path)), service_key)
    try:
        assert (await adapter.client.get("/v1/health")).json()["ok"] is False
    finally:
        await adapter.close()


async def test_service_key_is_required(adapter):
    resp = await adapter.client.post("/v1/workspaces", json={"package_id": "p", "name": "n"})
    assert resp.status_code == 401 and resp.json()["error"]["code"] == "auth_required"
    resp = await adapter.client.post("/v1/workspaces", json={"package_id": "p", "name": "n"},
                                     headers={"Authorization": "Bearer not-the-key"})
    assert resp.status_code == 401


async def test_required_trust_mode_needs_a_delegation(engine, service_key, tmp_path):
    minter = TokenMinter()
    settings = settings_for(engine.url, tmp_path, trust_mode="required")
    adapter = Adapter(create_app(settings, verifier=minter.verifier("onto-hub")), service_key)
    try:
        resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "p", "name": "n"})
        assert resp.status_code == 401
        wrong_audience = minter.mint(audience="kb-gateway", scope="onto:write")
        resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "p", "name": "n"},
                                  headers={"X-Delegation-Token": wrong_audience})
        assert resp.status_code == 401
        read_only = minter.mint(audience="onto-hub", scope="onto:read")
        resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "p", "name": "n"},
                                  headers={"X-Delegation-Token": read_only})
        assert resp.status_code == 403 and resp.json()["error"]["code"] == "forbidden"
        good = minter.mint(audience="onto-hub", scope="onto:read onto:write")
        resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "p", "name": "n"},
                                  headers={"X-Delegation-Token": good})
        assert resp.status_code == 201
    finally:
        await adapter.close()


async def test_workspace_is_reused_per_package_and_scoped_to_the_tenant(adapter, engine):
    wid = await _workspace(adapter, goal="整理设备巡检的对象与规则")
    project = next(iter(engine.projects.values()))
    assert project.goal == "整理设备巡检的对象与规则"
    resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "pkg_demo", "name": "设备运维本体"})
    assert resp.status_code == 200 and resp.json() == {"workspace_id": wid, "created": False}
    assert len(engine.projects) == 1
    view = (await adapter.call("GET", f"/v1/workspaces/{wid}")).json()
    assert view == {"workspace_id": wid, "package_id": "pkg_demo", "name": "设备运维本体", "state": "idle",
                    "current_run": None, "counts": {"objects": 0, "operations": 0, "rules": 0, "metrics": 0,
                                                    "scripts": 0}, "base_version": None}
    # a second package with the same name gets the engine's suggested name
    await _workspace(adapter, package_id="pkg_other")
    assert sorted(p.name for p in engine.projects.values()) == ["设备运维本体", "设备运维本体 (2)"]
    assert (await adapter.call("GET", "/v1/workspaces/mw_unknown")).status_code == 404


async def test_workspace_recreated_when_the_engine_project_is_gone(adapter, engine):
    wid = await _workspace(adapter)
    engine.projects.clear()
    resp = await adapter.call("POST", "/v1/workspaces", json={"package_id": "pkg_demo", "name": "设备运维本体"})
    assert resp.status_code == 201 and resp.json()["workspace_id"] == wid
    assert len(engine.projects) == 1


async def test_base_zip_url_must_point_to_onto_hub(adapter):
    resp = await adapter.call("POST", "/v1/workspaces", json={
        "package_id": "p", "name": "n", "base": {"version": "1.0.0", "zip_url": "https://elsewhere.example.com/x.zip"}})
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "bad_request"


async def test_materials_upload_list_and_sources(adapter, engine):
    wid = await _workspace(adapter)
    first = await _upload(adapter, wid, "巡检规程.md", SOURCE)
    assert first.status_code == 201, first.text
    assert first.json()["path"] == "resource/others/巡检规程.md"
    # same file name from another document does not replace the first one
    other = {**SOURCE, "doc_id": "d9", "folder": "运行规程/应急处置"}
    second = await _upload(adapter, wid, "巡检规程.md", other)
    assert second.json()["path"] != first.json()["path"]
    assert second.json()["path"].startswith("resource/others/巡检规程-")
    # re-uploading the same document replaces it in place
    again = await _upload(adapter, wid, "巡检规程.md", SOURCE)
    assert again.json() == first.json()
    rows = (await adapter.call("GET", f"/v1/workspaces/{wid}/materials")).json()
    assert len(rows) == 2
    by_path = {row["path"]: row for row in rows}
    row = by_path[first.json()["path"]]
    assert row == {"material_id": first.json()["material_id"], "path": "resource/others/巡检规程.md",
                   "source": SOURCE, "state": "converted", "read": "none", "used": False}


async def test_material_names_the_engine_cannot_cite_are_rewritten(adapter, engine):
    wid = await _workspace(adapter)
    resp = await _upload(adapter, wid, "巡检规程（2024 修订）、附录#2.md", {**SOURCE, "title": "巡检规程（2024 修订）"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["path"] == "resource/others/巡检规程（2024_修订）_附录_2.md"
    rows = (await adapter.call("GET", f"/v1/workspaces/{wid}/materials")).json()
    assert rows[0]["source"]["title"] == "巡检规程（2024 修订）"


async def test_material_meta_and_size_are_checked(adapter):
    wid = await _workspace(adapter)
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/materials", files={"file": ("a.md", b"x", "text/plain")},
                              data={"meta": json.dumps({"source": {"kind": "web"}})})
    assert resp.status_code == 400
    big = b"x" * (20 * 1024 * 1024 + 1)
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/materials", files={"file": ("a.md", big, "text/plain")},
                              data={"meta": json.dumps({"source": SOURCE})})
    assert resp.status_code == 413


async def test_idempotency_key_returns_the_first_result(adapter, engine):
    wid = await _workspace(adapter)
    headers = {"Idempotency-Key": "k-1"}
    one = await _upload(adapter, wid, "规程.md", SOURCE, headers=headers)
    two = await _upload(adapter, wid, "规程.md", {**SOURCE, "doc_id": "d7"}, headers=headers)
    assert one.json() == two.json()
    first = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "guided"}, headers=headers)
    again = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "guided"}, headers=headers)
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json()
    await adapter.wait_finished(first.json()["run_id"])


async def test_bad_run_mode(adapter):
    wid = await _workspace(adapter)
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "fast"})
    assert resp.status_code == 400


async def test_publish_check_release_and_download(adapter, engine):
    wid = await _workspace(adapter)
    check = (await adapter.call("GET", f"/v1/workspaces/{wid}/publish/check")).json()
    assert check["passed"] is False
    assert check["items"][0] == {"id": "stages", "label": "建模阶段", "status": "fail", "value": "还没有完成质量检查",
                                 "blocking": True}
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/releases", json={"request_id": "req-1"})
    assert resp.status_code == 409 and resp.json()["error"]["engine_code"] == "modeling_stages_incomplete"

    await _upload(adapter, wid, "巡检规程.md", SOURCE)
    run = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "guided"})
    events = await adapter.wait_finished(run.json()["run_id"])
    assert of_type(events, "finished")[-1]["state"] == "completed"

    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/releases", json={"request_id": "req-1"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["release_ref"] == "0.1.1" and body["digest"].startswith("sha256:")
    assert body["hub_ref"] == {"ontology_id": "onto-proj-1", "release_id": "rel-0.1.1",
                               "package_digest": body["digest"]}
    project = next(iter(engine.projects.values()))
    engine_request = project.releases[0]["request_id"]
    assert engine_request.startswith("kbs-")  # the engine only takes [\w-]{1,128}
    # retrying the same request id gives the same release
    retry = await adapter.call("POST", f"/v1/workspaces/{wid}/releases", json={"request_id": "req-1"})
    assert retry.json() == body
    assert len(project.releases) == 1

    resp = await adapter.call("GET", f"/v1/workspaces/{wid}/releases/0.1.1/package.zip")
    assert resp.status_code == 200 and resp.headers["content-type"] == "application/zip"
    assert resp.headers["x-package-digest"] == body["digest"]
    assert "sha256:" + hashlib.sha256(resp.content).hexdigest() == body["digest"]
    with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
        assert any(name.endswith("manifest.yaml") for name in archive.namelist())
    assert (await adapter.call("GET", f"/v1/workspaces/{wid}/releases/9.9.9/package.zip")).status_code == 404
    # the next run's delta is against what was released
    workspace = adapter.app.state.store.workspace(wid)
    assert workspace["baseline"]["objects"] == 3 and workspace["base_version"] is None


async def test_structure_failure_blocks_and_the_run_waits(adapter, engine):
    engine.structure_fail = True
    wid = await _workspace(adapter)
    run = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "guided"})
    events = await adapter.wait_finished(run.json()["run_id"])
    assert of_type(events, "finished")[-1] == {
        "state": "failed", "error": {"code": "check_failed", "message": "发布检查有 1 项没通过"}}
    assert not of_type(events, "ready_to_publish")
    steps = {item["id"]: item for item in of_type(events, "steps")[-1]["items"]}
    assert steps["validate"] == {"id": "validate", "title": "校验", "state": "failed", "result": "1 项没通过"}
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/releases", json={"request_id": "r"})
    assert resp.status_code == 409 and resp.json()["error"]["engine_code"] == "gate_blocked"
    assert (await adapter.call("GET", f"/v1/workspaces/{wid}")).json()["state"] == "error"


async def test_answer_checks(adapter, engine):
    engine.node_questions["core.research"] = {"title": "还有别的资料吗？", "options": ["没有了（推荐）", "还有"]}
    wid = await _workspace(adapter)
    run = await adapter.call("POST", f"/v1/workspaces/{wid}/runs", json={"mode": "guided"})
    rid = run.json()["run_id"]
    events = await adapter.wait_for(rid, lambda evs: bool(of_type(evs, "question")))
    qid = of_type(events, "question")[0]["question_id"]
    for body in ({}, {"option_id": "9.9"}, {"option_ids": ["0.0", "0.1"]}):
        resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer", json=body)
        assert resp.status_code == 400, body
    assert (await adapter.call("POST", f"/v1/workspaces/{wid}/questions/q_nope/answer",
                               json={"option_id": "0.0"})).status_code == 404
    resp = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer",
                              json={"custom_text": "还有一份表"})
    assert resp.status_code == 200
    again = await adapter.call("POST", f"/v1/workspaces/{wid}/questions/{qid}/answer", json={"option_id": "0.0"})
    assert again.status_code == 409
    events = await adapter.wait_finished(rid)
    assert of_type(events, "question.resolved") == [{"question_id": qid, "by": "user", "custom_text": "还有一份表"}]


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_evaluation_is_not_offered(adapter, method):
    resp = await adapter.call(method, "/v1/evaluations")
    assert resp.status_code == 501 and resp.json()["error"]["code"] == "unsupported"


def test_settings_from_env():
    from modeling_adapter.config import Settings

    env = {"MODELING_ADAPTER_ENGINE_URL": "https://modeling.example.org/", "MODELING_ADAPTER_IDENTITY": "static",
           "MODELING_ADAPTER_SWARM_SCOPE": "ks:act ks:read", "ONTOHUB_MODELING_KEY": "value-from-shared-name",
           "MODELING_ADAPTER_POLL_S": "2"}
    settings = Settings.from_env(env)
    assert settings.engine_url == "https://modeling.example.org"
    assert settings.swarm_scopes == ("ks:act", "ks:read") and settings.poll_s == 2.0
    assert settings.ontohub_key == "value-from-shared-name"
    with pytest.raises(ValueError):
        Settings.from_env({})
    with pytest.raises(ValueError):
        Settings.from_env({**env, "MODELING_ADAPTER_IDENTITY": "guest"})
