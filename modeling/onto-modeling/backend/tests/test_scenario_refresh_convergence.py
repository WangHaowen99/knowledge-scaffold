"""Synthetic regressions for dependency refresh, command isolation and scenario outcomes."""

from contextlib import nullcontext
import hashlib
import json
from types import SimpleNamespace

import pytest

from app import config
from app.kernel.changesets import service, worktree
from app.services.flow import model, state, scenario_results, inbox, view
from app.services.packs import contracts
from app.services.session_host import completion, exec_records, injection
from app.services.workspace.errors import WorkspaceError
from tests import proc
from tests.test_changesets import project, agent_write, main_write  # noqa: F401
from tests.test_guard_bypass import ws, run_guard, mark_active, write, denied  # noqa: F401
from tests.test_node_pack_lifecycle import env  # noqa: F401


@pytest.fixture()
def scripts(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    root = tmp_path / "data/workspaces/project_alpha"
    root.mkdir(parents=True)
    proc.git(root, "init", "-q")
    proc.git(root, "config", "user.name", "operator_a")
    proc.git(root, "config", "user.email", "user@example.com")

    def commit(rel, body):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        proc.git(root, "add", "--", rel)
        proc.git(root, "commit", "-qm", "test: synthetic inputs")

    commit(".gitignore", ".onto/run/\n.ontology-state/\n")
    for name in ("entity_a", "entity_b"):
        commit(f"ontology/object/{name}.md", f"# Synthetic {name}\n")
    for name in ("operation_a", "operation_b"):
        entity = "entity_a" if name.endswith("a") else "entity_b"
        commit(f"ontology/operation/{name}.md", f"# Synthetic {name}\n\n[[{entity}]]\n")
        commit(f"ontology/scripts/{name}.py", f'"""关联operation：{name}\n"""\nif __name__ == "__main__":\n    pass\n')
        commit(f"ontology/scripts/{name}.md", "# Synthetic descriptor\n")
    node = {"id": "codegen.codegen", "pack": "codegen", "version": "codegen@synthetic",
            "title": "生成脚本", "need": "optional", "done": ["scripts"], "stale_on": ["operation"],
            "actions": [{"command": "/ontology-codegen", "label": "生成脚本"}]}
    flow = {"nodes": [node], "probes": {"scripts": {"files": ["ontology/scripts"]}},
            "commands": {"codegen": {"node": node["id"]}}}
    state.confirm(root, flow, [node["id"]])
    return root, node, flow, commit


def current(root, flow):
    return state.compute(root, flow, {"codegen.codegen": True})["codegen.codegen"]["state"]


def test_unrelated_operation_does_not_expire_existing_scripts(scripts):
    root, _node, flow, commit = scripts
    commit("ontology/operation/operation_c.md", "# Synthetic unrelated operation\n")
    assert current(root, flow) == "confirmed"


@pytest.mark.parametrize("kind", ["operation", "object", "rule", "child"])
def test_refresh_targets_only_actual_dependencies(scripts, kind):
    root, node, flow, commit = scripts
    if kind in ("rule", "child"):
        target = "rule_a" if kind == "rule" else "operation_child"
        folder = "rule" if kind == "rule" else "operation"
        commit(f"ontology/{folder}/{target}.md", "# Synthetic dependency\n")
        commit("ontology/operation/operation_a.md", f"# Synthetic\n[[entity_a]] [[{target}]]\n")
        state.confirm(root, flow, [node["id"]])
    else:
        target = "operation_a" if kind == "operation" else "entity_a"
        folder = kind
    commit(f"ontology/{folder}/{target}.md", "# Synthetic changed input\n")
    assert current(root, flow) == "stale"
    assert kind == "child" or kind in state.compute(root, flow, {"codegen.codegen": True})["codegen.codegen"]["changed"]
    assert state.refresh_scope(root, node)["command"] == "/ontology-codegen operation_a"
    for index in range(3):
        commit("reports/synthetic-rule.md", f"# Synthetic check {index}\n")
        assert current(root, flow) == "stale"


def test_partial_script_refresh_does_not_clear_other_stale_scripts(scripts):
    root, node, flow, commit = scripts
    for name in ("operation_a", "operation_b"):
        commit(f"ontology/operation/{name}.md", "# Synthetic updated operation\n")
    commit("ontology/scripts/operation_a.py", '"""关联operation：operation_a\n"""\nprint("synthetic")\n')
    state.confirm(root, flow, [node["id"]], paths=["ontology/scripts/operation_a.py"])
    assert current(root, flow) == "stale"
    assert state.refresh_scope(root, node)["command"] == "/ontology-codegen operation_b"
    commit("ontology/scripts/operation_b.md", "# Synthetic refreshed descriptor\n")
    state.confirm(root, flow, [node["id"]], paths=["ontology/scripts/operation_b.md"])
    assert current(root, flow) == "confirmed"


def test_scan_report_does_not_confirm_stale_script_inputs(scripts):
    root, node, flow, commit = scripts
    commit("ontology/object/entity_a.md", "# Synthetic changed object\n")
    commit("reports/synthetic-codegen-candidates.md", "# Synthetic candidates\n")
    state.confirm(root, flow, [node["id"]], paths=["reports/synthetic-codegen-candidates.md"])
    assert current(root, flow) == "stale"


def test_legacy_baseline_migration_uses_original_commit(scripts):
    root, node, flow, commit = scripts
    saved = state.load(root)
    saved["nodes"][node["id"]].pop("script_inputs")
    saved["nodes"][node["id"]].pop("script_inputs_version")
    state.save(root, saved)
    commit("ontology/object/entity_a.md", "# Synthetic changed object\n")
    assert current(root, flow) == "stale"
    assert state.refresh_scope(root, node)["names"] == ["operation_a"]


def test_current_execution_beats_leftover_validation_lock(ws):
    mark_active(ws, {"validate": {"node": "core.validate", "allow": ["ontology/*"]}})
    marker = ws / ".onto/run/exec.json"
    marker.write_text(json.dumps({"exec_id": "ex-synthetic", "node": "trace.trace",
                                 "command_name": "trace", "allow": ["ontology/testcase/*", "ontology/data-mock/*"]}))
    assert denied(run_guard(ws, "scope", write("ontology/operation/operation_a.md")))
    assert denied(run_guard(ws, "scope", {"tool_name": "Bash", "tool_input": {
        "command": "python3 -c \"from pathlib import Path; Path('ontology/object/entity_a.md').write_text('synthetic')\""}}))
    assert not denied(run_guard(ws, "scope", write("ontology/testcase/scenario_a.md")))


def test_trace_merge_rejects_out_of_scope_changes_before_mainline_write(project):
    manager, pid, root = project
    before = worktree.rev(root)
    copy = service.copy_for_turn(manager, pid, root)
    agent_write(copy, "ontology/operation/operation_a.md", "# Synthetic accidental edit\n", commit="test: synthetic edit")
    flow = model.load_for(root)
    record = exec_records.start(pid, "default", root=root, flow=flow, command="/ontology-trace", command_name="trace")
    candidate = service.observe(manager, pid, running=False, checks=False, exec_record=record)
    with pytest.raises(WorkspaceError) as err:
        service.merge(manager, pid, candidate["id"], actor="operator_a")
    assert err.value.code == "check_rejected"
    assert worktree.rev(root) == before
    assert not (root / "ontology/operation/operation_a.md").exists()


def _scenario(root, result="fail", stamp="2026-01-01T00:00:00Z"):
    operation = root / "ontology/operation/operation_a.md"
    operation.parent.mkdir(parents=True, exist_ok=True)
    operation.write_text("# operation_a\n\nSynthetic operation.\n")
    testcase = root / "ontology/testcase/operation_a.md"
    testcase.parent.mkdir(parents=True, exist_ok=True)
    testcase.write_text("# 测试场景：operation_a\n\n## 场景 1：Synthetic case\n"
                        "- **输入**：\n  - `value` = 1\n- **预期路径**：Synthetic expected rejection.\n"
                        "- **数据来源**：自定义\n")
    record = {"key": "operation_a--1", "fields": {"result": result, "last_run_at": stamp,
              "actual": "Synthetic result", "fail_reason": "Synthetic ambiguous branch" if result == "fail" else ""},
              "source": testcase.relative_to(root).as_posix(),
              "source_sha256": hashlib.sha256(testcase.read_bytes()).hexdigest()[:16],
              "reference_fingerprints": {"operation:operation_a": hashlib.sha256(operation.read_bytes()).hexdigest()[:16]}}
    index = root / "ext/trace/index/scenarios.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(json.dumps(record) + "\n")


def test_current_failed_scenario_is_pending_without_markdown_checkboxes(env):
    client, manager, pid, _tmp = env
    root = manager.project_root(pid)
    _scenario(root)
    items = inbox._scenario_failures(manager, root)
    assert len(items) == 1 and items[0]["kind"] == "scenario_failure"
    assert items[0]["_extra"]["key"] == "operation_a--1"
    notices = view._scenario_notices(root)
    assert notices[0]["count"] == 1 and "1 个未通过" in notices[0]["text"]
    from app.services.publish.service import _attach_scenario_results
    gates = []
    _attach_scenario_results(manager, root, worktree.rev(root), gates)
    assert gates[0]["id"] == "scenario_results" and not gates[0]["blocking"]
    assert "1 个未通过" in gates[0]["summary"]
    detail = client.get(f"/api/v1/projects/{pid}/inbox/{items[0]['id']}")
    assert detail.status_code == 200 and detail.json()["detail"]["reason"] == "Synthetic ambiguous branch"
    inbox.dismiss(root, items[0]["id"], fingerprint=items[0]["_fp"])
    _scenario(root, stamp="2026-01-02T00:00:00Z")
    renewed = inbox.collect(manager, pid)
    assert any(x["kind"] == "scenario_failure" and not x["_dismissed"] for x in renewed)
    _scenario(root, result="pass")
    assert inbox._scenario_failures(manager, root) == []
    assert view._scenario_notices(root) == []


def test_stale_result_requires_replay_and_does_not_remain_current_failure(env):
    _client, manager, pid, _tmp = env
    root = manager.project_root(pid)
    _scenario(root)
    (root / "ontology/operation/operation_a.md").write_text("# Synthetic revised operation\n")
    rows = scenario_results.rows(manager, root)
    assert scenario_results.summary(rows)["stale"] == 1
    assert inbox._scenario_failures(manager, root) == []


def test_scope_hint_follows_current_command_after_switch(tmp_path, monkeypatch):
    marker = tmp_path / ".onto/run/exec.json"
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({"node": "trace.trace", "exec_id": "ex-synthetic"}))
    assert "上一轮校验与修复任务不在本轮继续" in injection.command_scope_hint(tmp_path)
    marker.write_text(json.dumps({"node": "core.validate", "exec_id": "ex-next"}))
    assert injection.command_scope_hint(tmp_path) == ""


@pytest.mark.parametrize("invalid", [None, "old_run", "old_time", "changed_source", "failed", "dirty", "input_changed", "report_only"])
def test_unchanged_script_refresh_requires_current_execution_evidence(scripts, monkeypatch, invalid):
    root, node, flow, commit = scripts
    commit("ontology/object/entity_a.md", "# Synthetic updated input\n")
    record = exec_records.start(root.name, "default", root=root, flow=flow,
                                command="/ontology-codegen", command_name="codegen")
    verifier = contracts.module_for(root, "script_verify")
    script = root / "ontology/scripts/operation_a.py"
    at = record["started_at"] + 0.01
    receipt = {"source_hash": verifier.sandbox.source_hash(script),
               "output_contract_version": verifier.VERIFICATION_VERSION,
               "execution": {"id": record["id"], "verified_at": at}}
    if invalid == "old_run":
        receipt["execution"]["id"] = "ex-other"
    if invalid == "old_time":
        receipt["execution"]["verified_at"] = record["started_at"] - 1
    if invalid == "changed_source":
        receipt["source_hash"] = "synthetic-invalid"
    verifier.save_record(root, script.relative_to(root).as_posix(), receipt)
    if invalid == "dirty":
        script.write_text(script.read_text() + "# Synthetic pending change\n")
    if invalid == "input_changed":
        commit("ontology/object/entity_a.md", "# Synthetic changed during execution\n")
    if invalid == "report_only":
        commit("reports/synthetic-codegen.md", "# Synthetic unchanged verification\n")
    record = exec_records.update(root.name, record["id"], state="interrupted" if invalid == "failed" else "done",
                                 ended_at=at + 1, saved={"files": 1 if invalid == "report_only" else 0})
    manager = SimpleNamespace(_project_lock=lambda _pid: nullcontext())
    valid = invalid in (None, "report_only")
    assert completion.confirm_unchanged(manager, root, flow, record) is valid
    assert current(root, flow) == ("confirmed" if valid else "stale")
    if valid:
        assert not completion.confirm_unchanged(manager, root, flow, exec_records.get(root.name, record["id"]))
