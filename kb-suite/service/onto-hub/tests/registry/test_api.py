import io
import json
import zipfile

from onto_kit.caller import Caller


def test_healthz(hub):
    body = hub.client.get("/healthz").json()
    assert body["status"] == "ok" and body["data"] is True and body["kbgw"] is True


def test_create_list_and_get_package(hub):
    created = hub.client.post("/v1/packages", headers=hub.headers(),
                              json={"name": "换热站运维本体", "description": "d"})
    assert created.status_code == 201
    body = created.json()
    assert body["id"].startswith("pkg_") and len(body["id"]) == 16
    assert body["status"] == "building" and body["current_version"] is None
    assert body["building"] == {"run_id": None, "progress": None}
    assert body["access"] == {"role": "owner"}
    listed = hub.client.get("/v1/packages", headers=hub.headers()).json()
    assert listed["total"] == 1 and listed["items"][0]["name"] == "换热站运维本体"
    detail = hub.client.get(f"/v1/packages/{body['id']}", headers=hub.headers())
    assert detail.headers["etag"] == '"1"'
    assert detail.json()["settings"] == {"default_version": None,
                                         "eval": {"set_id": None, "cases": 0, "auto_before_publish": False}}


def test_bad_requests(hub):
    assert hub.client.post("/v1/packages", headers=hub.headers(), json={"name": ""}).status_code == 400
    assert hub.client.get("/v1/packages/pkg_000000000000", headers=hub.headers()).status_code == 404
    assert hub.client.get("/v1/packages/../../etc", headers=hub.headers()).status_code == 404
    assert hub.client.get("/v1/packages?limit=500", headers=hub.headers()).status_code == 400
    assert hub.client.get("/v1/packages").status_code == 401


def test_versions_numbers_digest_and_download(hub, demo_package, demo_zip):
    versions = hub.client.get(f"/v1/packages/{demo_package}/versions", headers=hub.headers()).json()
    assert [v["version"] for v in versions["items"]] == ["1.1.0", "1.0.0"]
    latest = versions["items"][0]
    assert latest["kind"] == "release" and latest["parent"] == "1.0.0" and latest["is_current"]
    assert latest["counts"] == {"objects": 18, "relations": 24, "operations": 11, "rules": 13, "metrics": 6,
                                "scripts": 7}
    assert latest["health"]["provenance"] == {"with": 50, "total": 55}
    assert latest["health"]["mapping"] == {"mapped": 12, "total": 54, "pending": 2, "skipped": 0}
    assert latest["health"]["eval"] is None
    assert latest["origin"] == {"kind": "modeling", "release_ref": "r1"}
    assert latest["created_by"]["id"] == "local"
    response = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.0/package.zip", headers=hub.headers())
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-package-digest"] == latest["digest"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        mapping = json.loads(archive.read("heat-station-ops/mappings/object-data-mappings.json"))
        assert "version: 1.1.0" in archive.read("heat-station-ops/manifest.yaml").decode()
    assert mapping["objects"]["补水泵"]["resource"] == "补水泵"
    package = hub.client.get(f"/v1/packages/{demo_package}", headers=hub.headers()).json()
    assert package["status"] == "published" and package["current_version"] == "1.1.0"
    assert package["latest_version"] == "1.1.0" and package["versions_count"] == 2 and package["building"] is None


def test_revision_keeps_entries_and_bumps_patch(hub, demo_package, demo_zip, upload):
    revision = hub.client.post(f"/v1/packages/{demo_package}/versions", headers=hub.headers(),
                               json={"kind": "revision", "parent": "1.1.0", "origin": {"kind": "mapping", "rev": 7}})
    assert revision.status_code == 201, revision.text
    assert revision.json()["version"] == "1.1.1" and revision.json()["parent"] == "1.1.0"
    again = hub.client.post(f"/v1/packages/{demo_package}/versions", headers=hub.headers(),
                            json={"kind": "revision", "parent": "1.1.0"})
    assert again.json()["version"] == "1.1.2"
    base = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.0/files/objects/补水泵.md", headers=hub.headers())
    child = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.1/files/objects/补水泵.md", headers=hub.headers())
    assert base.content == child.content
    other_entries = upload(hub, demo_package, demo_zip("1.2.0"), kind="revision", parent="1.1.0")
    assert other_entries.status_code == 400
    assert upload(hub, demo_package, b"junk").status_code == 400
    release = upload(hub, demo_package, demo_zip("1.3.0"))
    assert release.json()["version"] == "1.2.0"


def test_files_entries_search_graph(hub, demo_package):
    base = f"/v1/packages/{demo_package}/versions/1.1.0"
    files = hub.client.get(f"{base}/files", headers=hub.headers()).json()
    assert files["items"][0]["path"] == "manifest.yaml"
    raw = hub.client.get(f"{base}/files/objects/补水泵.md", headers=hub.headers())
    assert raw.headers["content-type"].startswith("text/plain")
    assert raw.headers["x-entry-id"] == "object:%E8%A1%A5%E6%B0%B4%E6%B3%B5"
    assert "补水装置" in raw.text
    assert "x-entry-id" not in hub.client.get(f"{base}/files/manifest.yaml", headers=hub.headers()).headers
    assert hub.client.get(f"{base}/files/nope.md", headers=hub.headers()).status_code == 404
    entry = hub.client.get(f"{base}/entries/object:补水泵", headers=hub.headers()).json()
    assert entry["title"] == "补水泵" and entry["aliases"] == ["补水装置", "定压补水泵"]
    mapped = {a["key"]: a["mapping"] for a in entry["attributes"]}
    assert mapped["泵编号"] == {"connector_id": "con_pg", "connector_name": "运行数据库", "table": "pump_spec",
                              "column": "pump_id", "status": "auto"}
    assert mapped["额定流量"]["status"] == "pending" and mapped["型号"] is None
    belongs = next(r for r in entry["relations"] if r["label"] == "归属")
    assert belongs["join"] == "pump_spec.station_no → station_info.station_no"
    assert entry["sources"][0]["doc"]["title"] == "补水泵运行维护手册.pdf"
    hits = hub.client.get(f"{base}/search", params={"q": "补水装置"}, headers=hub.headers()).json()
    assert hits["items"][0]["id"] == "object:补水泵"
    two_hop = hub.client.get(f"{base}/graph", params={"center": "object:一次网", "types": "object,rule"},
                             headers=hub.headers()).json()
    assert two_hop["center"] == "object:一次网" and {n["type"] for n in two_hop["nodes"]} <= {"object", "rule"}
    assert hub.client.get(f"{base}/graph", params={"mode": "x"}, headers=hub.headers()).status_code == 400
    assert hub.client.get(f"{base}/graph", params={"types": "x"}, headers=hub.headers()).status_code == 400
    assert hub.client.get(f"/v1/packages/{demo_package}/versions/9.9.9/files", headers=hub.headers()).status_code == 404


def test_overview(hub, demo_package):
    hub.client.post(f"/v1/packages/{demo_package}/versions", headers=hub.headers(),
                    json={"kind": "revision", "parent": "1.1.0"})
    registry = hub.registry
    hub.run(registry.note_session, demo_package, "1.1.1", session_id="s1", agent="consumer")
    hub.run(registry.note_session, demo_package, "1.1.1", session_id="s2", agent="deepanalyze")
    for _ in range(3):
        hub.run(registry.note_question, demo_package, "1.1.1", session_id="s1")
    body = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.1/overview", headers=hub.headers()).json()
    assert body["counts"]["objects"] == 18
    assert body["todos"] == [{"kind": "no_provenance", "count": 5, "goto": "lineage"},
                             {"kind": "unmapped_objects", "count": 3, "goto": "datasource"},
                             {"kind": "pending_mappings", "count": 2, "goto": "datasource"}]
    usage = body["usage"]
    assert usage["locked_sessions"] == 2 and usage["questions_7d"][-1] == 3 and usage["questions_7d_total"] == 3
    assert usage["agents"] == [{"id": "kb-consumer", "name": "消费"}, {"id": "deepanalyze", "name": "DeepAnalyze"}]
    assert body["diff"] == {"against": "1.1.0", "changes": [], "total": 0}
    assert body["eval"] is None
    sources = body["sources"]
    assert sources[0] == {"kind": "kb", "kb_id": None, "name": "换热站运维知识库", "documents": 18}
    assert sources[1] == {"kind": "upload", "name": "上传资料", "documents": 2}
    assert sources[2] == {"kind": "connector", "connector_id": "con_pg", "name": "运行数据库", "tables": 5}
    first = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.0/overview", headers=hub.headers()).json()
    assert first["diff"]["against"] == "1.0.0" and first["diff"]["total"] == 5


def test_overview_without_onto_data(make_hub, demo_zip, upload):
    hub = make_hub(with_data=False)
    package_id = hub.client.post("/v1/packages", headers=hub.headers(), json={"name": "p"}).json()["id"]
    upload(hub, package_id, demo_zip("1.3.0"))
    body = hub.client.get(f"/v1/packages/{package_id}/versions/1.0.0/overview", headers=hub.headers()).json()
    assert body["health"]["mapping"] is None
    assert body["todos"] == [{"kind": "no_provenance", "count": 5, "goto": "lineage"}]
    assert body["diff"] == {"against": None, "changes": [], "total": 0}
    assert all(s["kind"] != "connector" for s in body["sources"])
    entry = hub.client.get(f"/v1/packages/{package_id}/versions/1.0.0/entries/object:补水泵", headers=hub.headers())
    assert all(a["mapping"] is None for a in entry.json()["attributes"])


def test_overview_when_onto_data_is_down(hub, demo_package):
    hub.data.up = False
    hub.registry.data.forget()
    body = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.0/overview", headers=hub.headers())
    assert body.status_code == 200 and body.json()["health"]["mapping"] is None


def test_diff_endpoint(hub, demo_package):
    body = hub.client.get(f"/v1/packages/{demo_package}/versions/1.1.0/diff", headers=hub.headers()).json()
    assert body["against"] == "1.0.0" and body["total"] == 5
    back = hub.client.get(f"/v1/packages/{demo_package}/versions/1.0.0/diff", params={"against": "1.1.0"},
                          headers=hub.headers()).json()
    assert {c["op"] for c in back["changes"]} == {"remove", "modify"}


def test_patch_settings_and_access(hub, demo_package):
    url = f"/v1/packages/{demo_package}"
    stale = hub.client.patch(url, headers={**hub.headers(), "If-Match": '"0"'}, json={"name": "x"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "conflict"
    revision = hub.client.get(url, headers=hub.headers()).headers["etag"]
    patched = hub.client.patch(url, headers={**hub.headers(), "If-Match": revision}, json={"description": "新说明"})
    assert patched.status_code == 200 and patched.json()["description"] == "新说明"
    settings = hub.client.put(f"{url}/settings", headers=hub.headers(),
                              json={"default_version": "1.0.0", "eval": {"set_id": "set-1", "cases": 36,
                                                                         "auto_before_publish": True}})
    assert settings.json() == {"default_version": "1.0.0",
                               "eval": {"set_id": "set-1", "cases": 36, "auto_before_publish": True}}
    assert hub.client.get(url, headers=hub.headers()).json()["current_version"] == "1.0.0"
    unknown = hub.client.put(f"{url}/settings", headers=hub.headers(), json={"default_version": "7.0.0"})
    assert unknown.status_code == 400
    access = hub.client.put(f"{url}/access", headers=hub.headers(), json={
        "members": [{"type": "group", "id": "ops", "name": "运行班组", "role": "asker", "size": 24},
                    {"type": "user", "id": "local", "role": "owner"}], "tenant_read": True})
    assert access.status_code == 200
    assert access.json()["members"] == [{"type": "user", "id": "local", "name": "local", "role": "owner"},
                                        {"type": "group", "id": "ops", "name": "运行班组", "role": "asker", "size": 24}]
    assert hub.client.put(f"{url}/access", headers=hub.headers(),
                          json={"members": [{"type": "robot", "id": "x", "role": "asker"}]}).status_code == 400


def test_delete_refused_while_sessions_lock_a_version(hub, demo_package):
    hub.run(hub.registry.note_session, demo_package, "1.1.0", session_id="s1", agent="consumer")
    refused = hub.client.delete(f"/v1/packages/{demo_package}", headers=hub.headers())
    assert refused.status_code == 409
    assert refused.json()["error"]["detail"] == {"locked_sessions": 1}
    hub.run(hub.registry.forget_session, "s1")
    assert hub.client.delete(f"/v1/packages/{demo_package}", headers=hub.headers()).status_code == 204
    assert hub.client.get(f"/v1/packages/{demo_package}", headers=hub.headers()).status_code == 404
    assert not (hub.registry.store.packages_dir / demo_package).exists()


def test_requests_are_queued(hub, demo_package):
    url = f"/v1/packages/{demo_package}/requests"
    created = hub.client.post(url, headers=hub.headers(),
                              json={"kind": "add_provenance", "entry_id": "object:运行班组", "version": "1.1.0"})
    assert created.status_code == 201 and created.json()["state"] == "queued"
    pending = hub.run(hub.registry.pending_requests, demo_package)
    assert pending[0]["entry_id"] == "object:运行班组" and pending[0]["id"] == created.json()["request_id"]
    assert hub.client.post(url, headers=hub.headers(),
                           json={"kind": "x", "entry_id": "object:运行班组", "version": "1.1.0"}).status_code == 400
    no_entry = {"kind": "add_provenance", "entry_id": "object:无", "version": "1.1.0"}
    assert hub.client.post(url, headers=hub.headers(), json=no_entry).status_code == 400


def test_evaluations_without_and_with_a_port(hub, make_hub, demo_package, demo_zip, upload, fake_evaluation):
    url = f"/v1/packages/{demo_package}/versions/1.1.0/evaluations"
    unavailable = hub.client.post(url, headers=hub.headers(), json={})
    assert unavailable.status_code == 503 and unavailable.json()["error"]["code"] == "unavailable"
    assert hub.client.get(url, headers=hub.headers()).json() == {"items": [], "total": 0}

    evaluation = fake_evaluation
    other = make_hub(evaluation=evaluation)
    package_id = other.client.post("/v1/packages", headers=other.headers(), json={"name": "p"}).json()["id"]
    upload(other, package_id, demo_zip("1.2.0"))
    upload(other, package_id, demo_zip("1.3.0"))
    url = f"/v1/packages/{package_id}/versions/1.1.0/evaluations"
    started = other.client.post(url, headers=other.headers(), json={"set_id": "set-1"}).json()
    assert started["state"] == "queued" and evaluation.started[0]["zip_path"].endswith(f"{package_id}/1.1.0.zip")

    async def finish():
        old = await other.registry.start_evaluation(package_id, "1.0.0", None, _service_caller())
        await other.registry.update_evaluation(old["id"], state="completed", score=86, cases=36, passed=30,
                                               partial=2, failed=4)
        await other.registry.update_evaluation(started["id"], state="completed", score=88, cases=36, passed=31,
                                               partial=1, failed=4, failures=[
                                                   {"case_id": "c1", "question": "q", "category": "data"},
                                                   {"case_id": "c2", "question": "q", "category": "odd"}])

    other.run(finish)
    listed = other.client.get(url, headers=other.headers()).json()["items"]
    assert listed[0]["score"] == 88 and listed[0]["state"] == "completed"
    version = other.client.get(f"/v1/packages/{package_id}/versions/1.1.0", headers=other.headers()).json()
    assert version["health"]["eval"]["score"] == 88 and version["health"]["eval"]["previous"] == 86
    failures = other.client.get(f"/v1/evaluations/{started['id']}/failures", headers=other.headers()).json()
    assert [f["category"] for f in failures["items"]] == ["data", "knowledge"]
    optimized = other.client.post(f"/v1/packages/{package_id}/optimizations", headers=other.headers(),
                                  json={"version": "1.1.0", "evaluation_id": started["id"]})
    assert optimized.status_code == 201 and optimized.json()["target"]["cases"] == 2


def _service_caller():
    return Caller(key="plugin", capabilities=frozenset({"read", "write", "manage"}), user="local", tenant="default")
