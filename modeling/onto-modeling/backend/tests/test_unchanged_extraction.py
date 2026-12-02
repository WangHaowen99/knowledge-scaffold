"""Synthetic regressions for extraction refreshes that produce no file changes."""

from contextlib import nullcontext
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import config
from app.api import deps
from app.services.flow import state
from app.services.packs import contracts
from app.services.session_host import completion, exec_records, turns
from tests import proc
from tests.test_artifact_verification import object_doc, operation_doc
from tests.test_changesets import main_write
from tests.test_flow_states import env  # noqa: F401 - real session/changeset fixture
from tests.test_session_host import FakeEngine, lock, result, settle


@pytest.fixture
def extraction(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    root = tmp_path / "data/workspaces/project_alpha"
    root.mkdir(parents=True)
    proc.git(root, "init", "-q")
    flow = {"nodes": [
        {"id": "core.object", "version": "core@synthetic", "done": ["object"], "stale_on": ["research"]},
        {"id": "core.operation", "version": "core@synthetic", "done": ["operation"],
         "stale_on": ["research", "object_set"]},
    ], "probes": {
        "object": {"files": ["ontology/object"], "glob": "*.md"},
        "operation": {"files": ["ontology/operation"], "glob": "*.md"},
    }, "commands": {
        "extract-object": {"node": "core.object"},
        "extract-operation": {"node": "core.operation"},
    }}

    def commit(rel, text):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        proc.git(root, "add", rel)
        proc.git(root, "-c", "user.name=operator_a", "-c", "user.email=user@example.com",
                 "commit", "-qm", "test: synthetic extraction input")

    commit(".gitignore", ".ontology-state/\n.onto/run/\n")
    commit("ontology/object/Entity0.md", object_doc(0))
    commit("ontology/object/Entity1.md", object_doc(1))
    commit("ontology/operation/operation_a.md", operation_doc())
    commit("research/report_a.md", "# 合成资料分析\n原始合成要求。\n")
    state.compute(root, flow, {"core.object": True, "core.operation": True})
    commit("research/report_a.md", "# 合成资料分析\n更新后的合成要求。\n")
    manager = SimpleNamespace(_project_lock=lambda _pid: nullcontext())
    verifier = contracts.module_for(root, "verify_artifacts")
    return root, flow, manager, verifier, commit


def _run(root, flow, command, phase):
    record = exec_records.start(root.name, "default", root=root, flow=flow,
                                command="/ontology-" + command, command_name=command)
    exec_records.update(root.name, record["id"], phases_seen=["source", phase])
    marker = root / ".onto/run/exec.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"exec_id": record["id"], "node": record["node"]["id"]}), encoding="utf-8")
    lock = root / f".ontology-state/lock-{command}.json"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(json.dumps({"command": command, "phase": phase}), encoding="utf-8")
    return record


def _finish(root, flow, record):
    (root / f'.ontology-state/lock-{record["command_name"]}.json').unlink()
    return exec_records.finish_turn(root.name, record["id"], root, flow=flow, wrap_up=True)


@pytest.mark.parametrize("command,kind,phase,node", [
    ("extract-object", "objects", "objects", "core.object"),
    ("extract-operation", "operations", "operation", "core.operation"),
])
def test_verified_unchanged_extraction_confirms_only_its_node(extraction, command, kind, phase, node):
    root, flow, manager, verifier, _commit = extraction
    record = _run(root, flow, command, phase)
    review = verifier.verify(root, kind)
    assert review["status"] == "passed"
    record = _finish(root, flow, record)
    before = proc.git(root, "rev-parse", "HEAD")
    assert completion.confirm_unchanged(manager, root, flow, record)
    after = state.compute(root, flow, {"core.object": True, "core.operation": True})
    assert after[node]["state"] == "confirmed"
    other = "core.operation" if node == "core.object" else "core.object"
    assert after[other]["state"] == "stale"
    assert proc.git(root, "rev-parse", "HEAD") == before
    updated = exec_records.get(root.name, record["id"])
    assert updated["saved"]["files"] == 0 and updated["no_change_confirmation"]["node"] == node
    assert not completion.confirm_unchanged(manager, root, flow, updated)


def test_explicit_cached_verification_confirms_current_run(extraction):
    root, flow, manager, verifier, _commit = extraction
    previous = verifier.verify(root, "objects")
    record = _run(root, flow, "extract-object", "objects")
    current = verifier.verify(root, "objects")
    assert current["cached"]
    assert current["checked_at"] == previous["checked_at"]
    record = _finish(root, flow, record)
    assert completion.confirm_unchanged(manager, root, flow, record)
    assert state.compute(root, flow, {"core.object": True})["core.object"]["state"] == "confirmed"


@pytest.mark.parametrize("blocked", ["no_receipt", "old_receipt", "partial_receipt", "failed_receipt",
                                    "inputs_changed", "dirty", "source_only", "interrupted", "waiting",
                                    "other_execution", "generic_check"])
def test_unchanged_extraction_does_not_confirm_incomplete_or_stale_evidence(extraction, blocked):
    root, flow, manager, verifier, commit = extraction
    if blocked == "old_receipt":
        assert verifier.verify(root, "objects")["status"] == "passed"
    if blocked == "failed_receipt":
        commit("ontology/object/Entity0.md", "# 合成不完整对象\n")
    record = _run(root, flow, "extract-object", "objects")
    if blocked == "source_only":
        (root / ".ontology-state/lock-extract-object.json").write_text(
            json.dumps({"command": "extract-object", "phase": "source"}), encoding="utf-8")
    if blocked in ("other_execution", "generic_check"):
        (root / ".onto/run/exec.json").write_text(
            json.dumps({"exec_id": "ex-other", "node": "core.object"}), encoding="utf-8")
    if blocked not in ("no_receipt", "old_receipt"):
        kind = "ontology" if blocked == "generic_check" else "objects"
        review = verifier.verify(root, kind, ["Entity0"] if blocked == "partial_receipt" else None)
        assert review["status"] == ("failed" if blocked == "failed_receipt" else "passed")
    if blocked == "inputs_changed":
        commit("research/report_a.md", "# 合成资料分析\n执行途中又新增合成要求。\n")
    if blocked == "dirty":
        (root / "ontology/object/Entity0.md").write_text("# 合成未保存改动\n", encoding="utf-8")
    record = _finish(root, flow, record)
    if blocked == "source_only":
        record["phases_seen"] = ["source"]
    if blocked in ("interrupted", "waiting"):
        record["state"] = blocked
    before = state.load(root)
    assert not completion.confirm_unchanged(manager, root, flow, record)
    assert state.load(root) == before


@pytest.mark.parametrize("failed", [False, True])
def test_turn_completion_only_confirms_successful_runs(extraction, monkeypatch, failed):
    root, flow, manager, verifier, _commit = extraction
    record = _run(root, flow, "extract-object", "objects")
    assert verifier.verify(root, "objects")["status"] == "passed"
    monkeypatch.setattr(deps, "workspaces", manager)
    monkeypatch.setattr(turns, "_flow", lambda _root: flow)
    monkeypatch.setattr(turns, "publish_exec", lambda *_args: None)
    monkeypatch.setattr(turns.command_tasks, "on_turn_end", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(turns.project_events, "scope_changed", lambda *_args: None)
    monkeypatch.setattr(turns.project_events, "schedule_flow_refresh", lambda *_args: None)
    monkeypatch.setattr(turns, "suggestions_record", lambda _session: None)
    session = SimpleNamespace(exec_id=record["id"], interrupting=False, cwd=root,
                              project_id=root.name, conversation_id="default")
    (root / ".ontology-state/lock-extract-object.json").unlink()
    turns.end_turn(session, failed=failed)
    item = state.compute(root, flow, {"core.object": True, "core.operation": True})["core.object"]
    assert item["state"] == ("stale" if failed else "confirmed")


def test_verification_and_release_in_one_tool_call_does_not_require_observed_phase(extraction):
    root, flow, manager, verifier, _commit = extraction
    record = _run(root, flow, "extract-object", "objects")
    exec_records.update(root.name, record["id"], phases_seen=["source"])
    review = verifier.verify(root, "objects")
    assert review["extraction_run"]["id"] == record["id"]
    record = _finish(root, flow, record)
    assert record["phases_seen"] == ["source"]
    assert completion.confirm_unchanged(manager, root, flow, record)


def test_status_read_does_not_stamp_an_old_receipt_for_the_current_execution(extraction):
    root, flow, manager, verifier, _commit = extraction
    previous = _run(root, flow, "extract-object", "objects")
    verifier.verify(root, "objects")
    _finish(root, flow, previous)
    current = _run(root, flow, "extract-object", "objects")
    review = verifier.verify(root, "objects", status_only=True)
    assert review["extraction_run"]["id"] == previous["id"]
    current = _finish(root, flow, current)
    assert not completion.confirm_unchanged(manager, root, flow, current)


def test_cached_receipt_is_bound_to_the_second_explicit_execution(extraction):
    root, flow, manager, verifier, _commit = extraction
    first = _run(root, flow, "extract-object", "objects")
    initial = verifier.verify(root, "objects")
    first = _finish(root, flow, first)
    second = _run(root, flow, "extract-object", "objects")
    current = verifier.verify(root, "objects")
    assert current["cached"] and current["checked_at"] == initial["checked_at"]
    assert current["extraction_run"]["id"] == second["id"]
    second = _finish(root, flow, second)
    assert not completion.confirm_unchanged(manager, root, flow, first)
    assert completion.confirm_unchanged(manager, root, flow, second)


def test_repeated_unchanged_refresh_updates_actual_suggestion_without_manual_confirmation(env):  # noqa: F811
    from app.services.flow import model

    client, _workspaces, manager, pid, root = env
    main_write(root, "ontology/object/Entity0.md", object_doc(0))
    main_write(root, "ontology/operation/operation_a.md", operation_doc())
    main_write(root, "research/report_a.md", "# 合成资料分析\n原始合成要求。\n")
    flow = model.load_for(root)
    state.confirm(root, flow, ["core.object", "core.operation"])
    main_write(root, "research/report_a.md", "# 合成资料分析\n更新后的合成要求。\n")
    path = f"/api/v1/projects/{pid}/flow/suggestions"
    assert client.get(path).json()["primary"]["label"] == "提取对象"
    receipts = []

    def verify_and_release(ctx):
        cwd = Path(ctx.cwd)
        lockfile = cwd / ".ontology-state/lock-extract-object.json"
        lockfile.write_text(json.dumps({"command": "extract-object", "phase": "objects"}), encoding="utf-8")
        review = contracts.module_for(cwd, "verify_artifacts").verify(cwd, "objects")
        assert review["status"] == "passed"
        receipts.append(review)
        lockfile.unlink()

    FakeEngine.scripts = [[lock("extract-object", "source"), verify_and_release, result()] for _ in range(2)]

    async def run():
        for _ in range(2):
            await manager.send(pid, root, "/ontology-extract-object", username="employee_0001")
            await settle(manager, pid, until=lambda s: s.state == "idle" and not s.exec_id and not s.finishing)
            latest = exec_records.query(pid)[0]
            assert latest["no_change_confirmation"]["node"] == "core.object"
            assert client.get(path).json()["primary"]["label"] == "提取操作"
        await manager.shutdown()

    asyncio.run(run())
    assert receipts[1]["cached"] and receipts[1]["checked_at"] == receipts[0]["checked_at"]
