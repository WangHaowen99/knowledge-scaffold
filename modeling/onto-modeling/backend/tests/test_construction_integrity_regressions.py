"""Historical construction regressions, using only synthetic isolated resources."""

from tests.studio_client import draft_request
import importlib.util
import json
from pathlib import Path

import pytest

from app.kernel.artifacts import index, registry
from app.services import document_metadata, studio, studio_form
from tests.test_i1_studio_form import api, entry, put_form  # noqa: F401


@pytest.mark.parametrize("header", ["---\nreport_name: [\n---\n", "---\nname: demo\n", "---\n- item\n---\n"])
def test_invalid_frontmatter_is_rejected_by_both_save_paths(api, header):
    from tests.proc import git
    client, pid, root = api
    current = entry(client, pid, "object:门店")
    path = root / current["path"]
    before = path.read_bytes()
    head = git(root, "rev-parse", "HEAD")
    content = header + before.decode()
    checked = studio.deterministic_check(root, current["path"], content)
    assert checked["errors"]
    result = client.put(f"/api/v1/projects/{pid}/files/content", json={
        "path": current["path"], "content": content, "base_revision": current["revision"],
    })
    assert result.status_code == 422, result.text
    assert result.json()["code"] == "check_rejected"
    assert path.read_bytes() == before and git(root, "rev-parse", "HEAD") == head
    draft = draft_request(client, "PUT", f"/api/v1/projects/{pid}/studio/entries/object:门店/draft", json={
        "content": content, "base_revision": current["revision"],
    })
    assert draft.status_code == 200
    rejected = draft_request(client, "POST", f"/api/v1/projects/{pid}/studio/entries/object:门店/submit", json={})
    assert rejected.json()["result"] == "rejected"
    assert path.read_bytes() == before


def test_frontmatter_accepts_existing_markdown_and_yaml_metadata():
    for content in ("# demo\n", "---\nreport_name: \"demo\"\n---\n# demo\n",
                    "---\nname: demo\noptions:\n  - first\n---\n", "---\n---\n"):
        document_metadata.validate_frontmatter(content)


@pytest.mark.parametrize("problem", ["empty_label", "missing_endpoint", "duplicate_id", "invalid_type"])
def test_flow_save_rejects_invalid_structure_without_creating_a_version(api, problem):
    import copy
    from tests.proc import git

    client, pid, root = api
    base = f"/api/v1/projects/{pid}/artifacts/diagram.flowchart"
    content = {"process": {"name": "synthetic_flow"}, "nodes": [
        {"id": "start", "type": "start", "label": "Start", "x": 0, "y": 0},
        {"id": "end", "type": "end", "label": "End", "x": 0, "y": 100},
    ], "edges": [{"id": "edge", "type": "seq", "from": "start", "to": "end"}]}
    created = client.post(base, json={"key": "synthetic_flow", "content": content})
    assert created.status_code == 201, created.text
    artifact = created.json()["artifact"]
    before = (root / artifact["path"]).read_bytes()
    head = git(root, "rev-parse", "HEAD")
    bad = copy.deepcopy(content)
    if problem == "empty_label":
        bad["nodes"][0]["label"] = ""
    elif problem == "missing_endpoint":
        bad["edges"][0]["to"] = "missing"
    elif problem == "duplicate_id":
        bad["nodes"][1]["id"] = "start"
    else:
        bad["nodes"][0]["type"] = "unknown"
    response = client.put(f"{base}/synthetic_flow", json={"base_revision": artifact["revision"], "content": bad})
    assert response.status_code == 422, response.text
    assert (root / artifact["path"]).read_bytes() == before
    assert git(root, "rev-parse", "HEAD") == head
    content["nodes"][1]["label"] = "Synthetic updated end"
    valid = client.put(f"{base}/synthetic_flow", json={"base_revision": artifact["revision"], "content": content})
    assert valid.status_code == 200, valid.text


def test_operation_support_object_survives_native_form_save_and_reopen(api):
    client, pid, root = api
    current = entry(client, pid, "operation:补货下单")
    form = studio_form.form_from_entry(current)
    assert "object:门店" in form["relations"]
    form["relations"].append("object:区域")
    saved = put_form(client, pid, current["id"], form, current["revision"])
    assert saved.status_code == 200, saved.text
    result = draft_request(client, "POST", f"/api/v1/projects/{pid}/studio/entries/{current['id']}/submit", json={})
    assert result.json()["result"] == "committed", result.text
    reopened = studio_form.form_from_entry(entry(client, pid, current["id"]))
    assert {"object:门店", "object:区域"} <= set(reopened["relations"])
    text = (root / current["path"]).read_text(encoding="utf-8")
    assert text.count("[[区域]]") == 1


def test_new_trace_result_refreshes_baseline_even_when_body_is_unchanged(tmp_path):
    atype = registry.parse_registration({
        "type": "trace.scenario", "path": "ontology/testcase/*.md", "format": "md-sections",
        "schema": {"fields": [{"name": "title", "type": "text"}, {"name": "operation", "type": "ref"}]},
        "derive": {"operation": "h1_suffix"}, "refs": [{"field": "operation", "kind": "operation"}],
        "index": "ext/trace/index/scenarios.jsonl",
    }, pack="trace", pack_version="1", official=True)
    operation = tmp_path / "ontology/operation/operation_demo.md"
    operation.parent.mkdir(parents=True)
    operation.write_text("first", encoding="utf-8")
    testcase = tmp_path / "ontology/testcase/operation_demo.md"
    testcase.parent.mkdir(parents=True)
    testcase.write_text("# 测试场景：operation_demo\n\n## 场景 1：合成场景\n\n"
                        "- **输入**：\n  - `value` = `1`\n- **预期路径**：完成\n- **数据来源**：合成\n", encoding="utf-8")
    assert not index.refresh(atype, tmp_path)[0]["stale"]
    operation.write_text("second", encoding="utf-8")
    assert index.refresh(atype, tmp_path)[0]["stale"]
    result = tmp_path / atype.index
    result.parent.mkdir(parents=True)

    def record(stamp, fingerprint=None):
        row = {"key": "operation_demo--1", "source_sha256": index.sha(testcase.read_bytes()),
               "fields": {"result": "pass", "last_run_at": stamp}}
        if fingerprint is not None:
            row["reference_fingerprints"] = {"operation:operation_demo": fingerprint}
        result.write_text(json.dumps(row) + "\n", encoding="utf-8")

    # A legacy plugin's first observed stamp cannot erase an old baseline.
    record("2026-11-27T01:00:00Z")
    assert index.refresh(atype, tmp_path)[0]["stale"]
    record("2026-11-27T02:00:00Z")
    assert not index.refresh(atype, tmp_path)[0]["stale"]
    operation.write_text("third", encoding="utf-8")
    assert index.refresh(atype, tmp_path)[0]["stale"]
    record("2026-11-27T03:00:00Z", index.sha(operation.read_bytes()))
    assert not index.refresh(atype, tmp_path)[0]["stale"]
    # A dependency change before the first page read must still be stale.
    record("2026-11-27T04:00:00Z", index.sha(operation.read_bytes()))
    operation.write_text("fourth", encoding="utf-8")
    assert index.refresh(atype, tmp_path)[0]["stale"]
    # Incomplete metadata cannot erase an already stale reference baseline.
    row = json.loads(result.read_text(encoding="utf-8"))
    row["reference_fingerprints"] = {}
    result.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert index.refresh(atype, tmp_path)[0]["stale"]
    # A reference absent during the recorded run is not covered if created later.
    row["reference_fingerprints"] = {"operation:operation_demo": None}
    result.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert index.refresh(atype, tmp_path)[0]["stale"]


def test_first_read_of_a_legacy_trace_with_run_time_keeps_metadata_out_of_refs(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.kernel.artifacts import service

    atype = registry.parse_registration({
        "type": "trace.scenario", "path": "ontology/testcase/*.md", "format": "md-sections",
        "schema": {"fields": [{"name": "title", "type": "text"}, {"name": "operation", "type": "ref"}]},
        "derive": {"operation": "h1_suffix"}, "refs": [{"field": "operation", "kind": "operation"}],
        "index": "ext/trace/index/scenarios.jsonl",
    }, pack="trace", pack_version="1", official=True)
    operation = tmp_path / "ontology/operation/operation_demo.md"
    operation.parent.mkdir(parents=True)
    operation.write_text("Synthetic operation", encoding="utf-8")
    testcase = tmp_path / "ontology/testcase/operation_demo.md"
    testcase.parent.mkdir(parents=True)
    testcase.write_text("# 测试场景：operation_demo\n\n## 场景 1：合成场景\n\n"
                        "- **输入**：合成输入\n- **预期路径**：完成\n", encoding="utf-8")
    result = tmp_path / atype.index
    result.parent.mkdir(parents=True)
    result.write_text(json.dumps({"key": "operation_demo--1", "fields": {
        "result": "pass", "last_run_at": "2026-01-01T00:00:00Z"}}) + "\n", encoding="utf-8")
    monkeypatch.setattr(service, "_require_type", lambda *_: atype)
    monkeypatch.setattr(service, "_scope_lock", lambda *_: None)
    manager = SimpleNamespace(project_root=lambda *_: tmp_path)
    # Go through detail -> index.refresh, including a cold SQLite baseline.
    view = service.detail(manager, "project_alpha", atype.type, "operation_demo--1", iso=lambda value: value)
    assert view["title"] == "合成场景" and view["stale"] is False
    operation.write_text("Synthetic changed operation", encoding="utf-8")
    changed = service.detail(manager, "project_alpha", atype.type, "operation_demo--1", iso=lambda value: value)
    assert changed["stale"] is True and "operation_demo" in changed["stale_reason"]


def test_trace_writer_records_the_reference_fingerprint(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / "assets/packs/trace/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("synthetic_trace_index", scripts / "trace_index.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)
    operation = Path("ontology/operation/operation_demo.md")
    operation.parent.mkdir(parents=True)
    operation.write_text("Synthetic operation", encoding="utf-8")
    testcase = Path("ontology/testcase/operation_demo.md")
    testcase.parent.mkdir(parents=True)
    testcase.write_text("# 测试场景：operation_demo\n\n## 场景 1：合成\n\n"
                        "- **输入**：\n  - `value` = `1`\n- **预期路径**：完成\n- **数据来源**：合成\n", encoding="utf-8")
    results = Path("results.json")
    results.write_text(json.dumps([{"scenario_id": "1", "reached_end": True}]), encoding="utf-8")
    with pytest.raises(ValueError, match="实际初始输入"):
        module.record(testcase, results)
    assert not module.SCENARIOS_INDEX.exists()
    results.write_text(json.dumps([{"scenario_id": "1", "reached_end": True, "initial_inputs": {"value": 1},
                                    "source_sha256": module.parse_source(testcase)["source_sha256"]}]), encoding="utf-8")
    module.record(testcase, results)
    row = json.loads(module.SCENARIOS_INDEX.read_text(encoding="utf-8"))
    assert row["reference_fingerprints"] == {"operation:operation_demo": index.sha(operation.read_bytes())}
    assert module._operation_fingerprints("../operation_demo") == {"operation:../operation_demo": None}
    outside = tmp_path.parent / "synthetic_outside.md"
    outside.write_text("Synthetic outside document", encoding="utf-8")
    operation.unlink()
    operation.symlink_to(outside)
    assert module._operation_fingerprints("operation_demo") == {"operation:operation_demo": None}
