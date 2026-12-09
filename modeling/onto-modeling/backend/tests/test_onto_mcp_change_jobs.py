"""Persistent asynchronous MCP Rule changes use the existing deterministic write path."""
import hashlib
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.kernel.writepath import ChangeTx, Origin, recover_rule_change_intent
from app.routers import onto_mcp as routes
from app.services.onto_mcp import change_jobs, tokens
from app.services.onto_mcp.definitions import TOOLS, validate_input
from app.services.onto_mcp.errors import McpError
from app.services.onto_mcp import workspace as mcp_workspace
from app.services.workspace import WorkspaceError, _git
from tests.test_onto_mcp import env  # noqa: F401 - shared synthetic project fixture


def principal_for(env):
    manager, meta, _ = env
    issued = tokens.issue(
        manager, meta, {"name": "synthetic", "scopes": ["ontology.change.apply"]}, {"sub": "operator_a"},
    )
    return tokens.verify(manager, meta["id"], issued["token"], "change")


def wait_for_job(manager, principal, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = change_jobs.status(manager, principal, {"job_id": job_id})
        if result["status"] in ("committed", "failed"):
            return result
        time.sleep(0.01)
    raise AssertionError(result)


def submit(manager, principal, request_id, tool, arguments):
    return change_jobs.start(manager, principal, {
        "request_id": request_id, "change_tool": tool, "change_arguments": arguments,
    })


@pytest.fixture(autouse=True)
def isolated_write_intents(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "service-data")


def test_rule_change_tool_contract_is_narrow_and_read_status_is_marked_read_only():
    submit_tool = TOOLS["submit_ontology_rule_change"]
    status_tool = TOOLS["get_ontology_rule_change_status"]
    assert submit_tool["scope"] == status_tool["scope"] == "ontology.change.apply"
    assert submit_tool["inputSchema"]["properties"]["change_tool"]["enum"] == [
        "create_ontology_rule", "update_ontology_rule", "delete_ontology_rule",
    ]
    assert status_tool["readOnly"] is True
    with pytest.raises(McpError):
        validate_input({
            "request_id": "request_demo", "change_tool": "create_ontology_operation", "change_arguments": {},
        }, submit_tool["inputSchema"])


def test_rule_change_submit_and_status_are_available_through_mcp(env, monkeypatch):
    manager, meta, root = env
    monkeypatch.setattr(routes, "manager", lambda: manager)
    monkeypatch.setattr(change_jobs._executor, "submit", lambda *args: None)
    issued = tokens.issue(
        manager, meta, {"name": "synthetic", "scopes": ["ontology.change.apply"]}, {"sub": "operator_a"},
    )
    app = FastAPI()
    app.include_router(routes.transport_router)
    client = TestClient(app)
    url = f"/api/v1/onto-mcp/{meta['id']}/change/mcp"
    headers = {"Authorization": "Bearer " + issued["token"]}

    def rpc(name, arguments):
        return client.post(url, headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }).json()["result"]

    listed = client.post(url, headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/list",
    }).json()["result"]["tools"]
    by_name = {tool["name"]: tool for tool in listed}
    assert by_name["submit_ontology_rule_change"]["annotations"]["destructiveHint"] is True
    assert by_name["get_ontology_rule_change_status"]["annotations"]["readOnlyHint"] is True
    started = rpc("submit_ontology_rule_change", {
        "request_id": "route_job", "change_tool": "create_ontology_rule",
        "change_arguments": {
            "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
            "title": "synthetic rule", "content": "synthetic condition",
        },
    })
    assert not started["isError"] and started["structuredContent"]["status"] == "queued"
    status = rpc("get_ontology_rule_change_status", {"job_id": started["structuredContent"]["job_id"]})
    assert not status["isError"] and status["structuredContent"]["request_id"] == "route_job"


def test_create_update_delete_rule_asynchronously_and_write_job_trailer(env):
    manager, meta, root = env
    principal = principal_for(env)
    revision = mcp_workspace.revision(root)
    created = submit(manager, principal, "rule_create", "create_ontology_rule", {
        "expected_revision": revision, "key": "synthetic_rule", "title": "synthetic rule",
        "content": "synthetic condition",
    })
    assert created["status"] in ("queued", "running", "committed") and created["progress"]["total"] == 6
    created = wait_for_job(manager, principal, created["job_id"])
    assert created["status"] == "committed" and created["progress"]["current"] == 6
    assert set(created["receipt"]) == {"resource", "previous_revision", "revision", "changed_paths", "commit"}
    assert "MCP-Rule-Change-Job: " + created["job_id"] in _git(root, "log", "-1", "--format=%B")
    assert mcp_workspace.execute(
        manager, meta["id"], "get_ontology_rule", {"rule_id": "rule:synthetic_rule"}, "operator_a",
    )["rule"]["content"] == "synthetic condition"

    updated = submit(manager, principal, "rule_update", "update_ontology_rule", {
        "expected_revision": created["receipt"]["revision"], "rule_id": "rule:synthetic_rule",
        "changes": {"content": "changed condition"},
    })
    updated = wait_for_job(manager, principal, updated["job_id"])
    assert updated["status"] == "committed"

    deleted = submit(manager, principal, "rule_delete", "delete_ontology_rule", {
        "expected_revision": updated["receipt"]["revision"], "rule_id": "rule:synthetic_rule",
    })
    deleted = wait_for_job(manager, principal, deleted["job_id"])
    assert deleted["status"] == "committed"
    assert mcp_workspace.execute(manager, meta["id"], "list_ontology_rules", {}, "operator_a")["total"] == 0


def test_request_id_is_idempotent_and_rejects_a_different_intent(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs._executor, "submit", lambda *args: None)
    arguments = {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    }
    first = submit(manager, principal, "same_request", "create_ontology_rule", arguments)
    second = submit(manager, principal, "same_request", "create_ontology_rule", dict(arguments))
    assert first["job_id"] == second["job_id"]
    with pytest.raises(McpError) as exc:
        submit(manager, principal, "same_request", "create_ontology_rule", {**arguments, "content": "other"})
    assert exc.value.code == "RULE_CHANGE_REQUEST_CONFLICT"


def test_retired_request_id_is_explicitly_rejected_instead_of_claiming_an_old_commit(env):
    manager, _, root = env
    principal = principal_for(env)
    started = submit(manager, principal, "retired_request", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    result = wait_for_job(manager, principal, started["job_id"])
    job = change_jobs._load_job(manager, result["job_id"], principal)
    job["updated_at"] = 0
    change_jobs._save_job(manager, job)
    change_jobs.maintain(manager)
    assert not change_jobs._job_path(manager, job["job_id"]).exists()

    with pytest.raises(McpError) as exc:
        submit(manager, principal, "retired_request", "update_ontology_rule", {
            "expected_revision": mcp_workspace.revision(root), "rule_id": "rule:synthetic_rule",
            "changes": {"content": "new requested value"},
        })

    assert exc.value.code == "RULE_CHANGE_REQUEST_RETIRED" and exc.value.status == 409
    assert "new requested value" not in (root / "ontology/rule/synthetic_rule.md").read_text(encoding="utf-8")


def test_same_request_and_maintenance_redispatch_a_persisted_unscheduled_job(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    arguments = {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    }

    def reject(*args):
        raise RuntimeError("synthetic executor rejection")

    monkeypatch.setattr(change_jobs, "_submit", reject)
    accepted = submit(manager, principal, "unscheduled_job", "create_ontology_rule", arguments)
    assert accepted["status"] == "queued"
    assert change_jobs._job_path(manager, accepted["job_id"]).exists()
    scheduled = []
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: scheduled.append(args))
    replayed = submit(manager, principal, "unscheduled_job", "create_ontology_rule", arguments)
    assert replayed["status"] == "queued" and scheduled == [(manager, replayed["job_id"])]
    scheduled.clear()
    change_jobs.maintain(manager)
    assert scheduled == [(manager, replayed["job_id"])]


def test_concurrent_idempotent_submissions_create_one_job(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs._executor, "submit", lambda *args: None)
    arguments = {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    }
    with ThreadPoolExecutor(max_workers=20) as pool:
        jobs = list(pool.map(
            lambda _: submit(manager, principal, "concurrent_request", "create_ontology_rule", arguments), range(20),
        ))
    assert len({job["job_id"] for job in jobs}) == 1
    assert len(list(change_jobs._jobs(manager).glob("*.json"))) == 1


def test_revision_conflict_preserves_files_and_failed_stage(env):
    manager, _, root = env
    principal = principal_for(env)
    started = submit(manager, principal, "stale_revision", "create_ontology_rule", {
        "expected_revision": "stale", "key": "synthetic_rule", "title": "synthetic rule",
        "content": "synthetic condition",
    })
    result = wait_for_job(manager, principal, started["job_id"])
    assert result["status"] == "failed" and result["failed_stage"] == "validating"
    assert result["error"]["code"] == "REVISION_CONFLICT"
    assert result["progress"] == {"current": 3, "total": 6, "active_step": None}
    assert not (root / "ontology/rule/synthetic_rule.md").exists()


def test_revoked_token_is_rejected_when_the_queued_job_starts(env, monkeypatch):
    manager, meta, root = env
    issued = tokens.issue(
        manager, meta, {"name": "synthetic", "scopes": ["ontology.change.apply"]}, {"sub": "operator_a"},
    )
    principal = tokens.verify(manager, meta["id"], issued["token"], "change")
    monkeypatch.setattr(change_jobs._executor, "submit", lambda *args: None)
    started = submit(manager, principal, "revoked_job", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    tokens.revoke(manager, meta["id"], issued["token_summary"]["id"])
    change_jobs._run(manager, started["job_id"])
    result = change_jobs.status(manager, principal, {"job_id": started["job_id"]})
    assert result["status"] == "failed" and result["failed_stage"] == "authorizing"
    assert result["error"]["code"] == "MCP_AUTH_INVALID"
    assert not (root / "ontology/rule/synthetic_rule.md").exists()


def test_project_lock_timeout_is_reported_at_the_waiting_stage(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    entered = threading.Event()
    release = threading.Event()

    def hold_lock():
        with manager._project_lock(principal["project_id"]):
            entered.set()
            release.wait(10)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert entered.wait(1)
    monkeypatch.setattr(change_jobs, "LOCK_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(change_jobs.tokens, "verify_id", lambda *args, **kwargs: principal)
    try:
        started = submit(manager, principal, "lock_timeout", "create_ontology_rule", {
            "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
            "title": "synthetic rule", "content": "synthetic condition",
        })
        result = wait_for_job(manager, principal, started["job_id"])
    finally:
        release.set()
        holder.join(timeout=2)
    assert result["status"] == "failed" and result["failed_stage"] == "waiting_project_lock"
    assert result["error"]["code"] == "PROJECT_LOCK_TIMEOUT"


def test_mcp_token_verification_does_not_wait_for_the_project_write_lock(env):
    manager, meta, _ = env
    issued = tokens.issue(
        manager, meta, {"name": "synthetic", "scopes": ["ontology.change.apply"]}, {"sub": "operator_a"},
    )
    entered = threading.Event()
    release = threading.Event()

    def hold_lock():
        with manager._project_lock(meta["id"]):
            entered.set()
            release.wait(5)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    assert entered.wait(1)
    started = time.monotonic()
    try:
        principal = tokens.verify(manager, meta["id"], issued["token"], "change")
    finally:
        release.set()
        holder.join(timeout=2)
    assert principal["token_id"] == issued["token_summary"]["id"]
    assert time.monotonic() - started < 0.5


def test_job_is_private_to_the_project_and_token(env):
    manager, meta, root = env
    principal = principal_for(env)
    started = submit(manager, principal, "private_job", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    other = {**principal, "token_id": "f" * 32}
    with pytest.raises(McpError) as exc:
        change_jobs.status(manager, other, {"job_id": started["job_id"]})
    assert exc.value.code == "RULE_CHANGE_JOB_NOT_FOUND"
    other = {**principal, "project_id": meta["id"] + "-other"}
    with pytest.raises(McpError) as exc:
        change_jobs.status(manager, other, {"job_id": started["job_id"]})
    assert exc.value.code == "RULE_CHANGE_JOB_NOT_FOUND"


def test_recovery_reconciles_a_commit_before_resubmitting(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs._executor, "submit", lambda *args: None)
    started = submit(manager, principal, "reconcile_job", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    job = change_jobs._load_job(manager, started["job_id"], principal)
    job.update(status="running", stage="committing", previous_revision=job["change_arguments"]["expected_revision"])
    change_jobs._save_job(manager, job)

    def stage(name, **fields):
        change_jobs._stage(job, name, **fields)
        change_jobs._save_job(manager, job)

    mcp_workspace.execute_rule_change(
        manager, job["project_id"], job["change_tool"], job["change_arguments"], principal["username"],
        job["job_id"], stage, change_jobs.LOCK_TIMEOUT_SECONDS,
    )
    before = _git(root, "rev-parse", "HEAD").strip()
    change_jobs._run(manager, job["job_id"])
    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "committed" and result["receipt"]["commit"] == before
    assert _git(root, "rev-parse", "HEAD").strip() == before


def test_restarted_running_job_keeps_monotonic_progress(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    started = submit(manager, principal, "restart_progress", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    job = change_jobs._load_job(manager, started["job_id"], principal)
    change_jobs._stage(job, "persisting")
    change_jobs._save_job(manager, job)
    saved = change_jobs._save_job
    progress = []

    def record(manager, value):
        progress.append(value["progress"]["current"])
        saved(manager, value)

    monkeypatch.setattr(change_jobs, "_save_job", record)
    change_jobs._run(manager, job["job_id"])
    assert progress and min(progress) >= 4
    assert progress == sorted(progress)


def test_post_commit_exception_is_reconciled_as_committed(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    original = change_jobs.rule_workspace.execute_rule_change

    def commit_then_fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("synthetic post-commit failure")

    monkeypatch.setattr(change_jobs.rule_workspace, "execute_rule_change", commit_then_fail)
    started = submit(manager, principal, "post_commit_failure", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    result = wait_for_job(manager, principal, started["job_id"])
    assert result["status"] == "committed" and "error" not in result
    assert result["receipt"]["commit"] == _git(root, "rev-parse", "HEAD").strip()


def test_maintenance_recovers_this_jobs_intent_before_retrying_the_change(env, monkeypatch):
    manager, meta, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    arguments = {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    }
    started = submit(manager, principal, "worker_lost_after_write", "create_ontology_rule", arguments)
    job = change_jobs._load_job(manager, started["job_id"], principal)
    records = mcp_workspace.doc.snapshot(root)
    current = mcp_workspace.doc.revision(records)
    analysis, proposed, identity = mcp_workspace.analyze(
        meta["id"], records, current, "create_ontology_rule", arguments,
    )
    change_jobs._stage(
        job, "persisting", previous_revision=current, pending_revision=mcp_workspace.doc.revision(proposed),
        resource=analysis["resource"],
    )
    change_jobs._save_job(manager, job)
    tx = ChangeTx(
        manager, meta["id"], Origin("mcp", principal["username"], rule_change_job=job["job_id"]),
        summary="更新 rule:synthetic_rule",
    )
    tx.__enter__()
    tx.write("ontology/rule/synthetic_rule.md", proposed[identity]["text"])
    tx._lock.__exit__(None, None, None)  # Simulate process loss before commit; keep the durable intent.

    monkeypatch.setattr(change_jobs, "_submit", lambda manager, job_id: change_jobs._run(manager, job_id))
    change_jobs.maintain(manager)

    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "committed" and "error" not in result
    assert "MCP-Rule-Change-Job: " + job["job_id"] in _git(root, "log", "-1", "--format=%B")
    assert "synthetic_rule" in (root / "ontology/rule/index.md").read_text(encoding="utf-8")
    assert not list((config.DATA_DIR / "writepath/intents").glob("*.json"))


def test_failed_job_is_reconciled_if_its_commit_appears_later(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    started = submit(manager, principal, "late_commit_receipt", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    job = change_jobs._load_job(manager, started["job_id"], principal)

    def stage(name, **fields):
        change_jobs._stage(job, name, **fields)
        change_jobs._save_job(manager, job)

    mcp_workspace.execute_rule_change(
        manager, job["project_id"], job["change_tool"], job["change_arguments"], principal["username"],
        job["job_id"], stage, change_jobs.LOCK_TIMEOUT_SECONDS,
    )
    job.update(
        status="failed", stage="failed", failed_stage="committing", stage_message="synthetic failure",
        error={"code": "REVISION_CONFLICT", "message": "synthetic failure"}, updated_at=time.time(),
        finished_at=time.time(),
    )
    change_jobs._save_job(manager, job)

    change_jobs.maintain(manager)

    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "committed" and "error" not in result and "failed_stage" not in result
    assert result["receipt"]["commit"] == _git(root, "rev-parse", "HEAD").strip()


def test_job_scoped_intent_recovery_leaves_other_jobs_untouched(env):
    manager, meta, root = env
    first = ChangeTx(
        manager, meta["id"], Origin("mcp", "operator_a", rule_change_job="a" * 32),
        summary="更新 rule:synthetic_rule_a",
    )
    first.__enter__()
    first.write("ontology/rule/synthetic_rule_a.md", "# 规则描述\n\nsynthetic rule a\n")
    first._lock.__exit__(None, None, None)
    second = ChangeTx(
        manager, meta["id"], Origin("mcp", "operator_a", rule_change_job="b" * 32),
        summary="更新 rule:synthetic_rule_b",
    )
    second.__enter__()
    second.write("ontology/rule/synthetic_rule_b.md", "# 规则描述\n\nsynthetic rule b\n")
    second._lock.__exit__(None, None, None)

    result = recover_rule_change_intent(manager, meta["id"], "a" * 32)

    remaining = [path.read_text(encoding="utf-8") for path in (config.DATA_DIR / "writepath/intents").glob("*.json")]
    assert result["status"] == "committed" and len(remaining) == 1
    assert '"rule_change_job": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"' in remaining[0]
    assert f"MCP-Rule-Change-Job: {'a' * 32}" in _git(root, "log", "-1", "--format=%B")


def test_recovery_before_rule_write_does_not_claim_an_index_only_commit(env, monkeypatch):
    manager, meta, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    existing = root / "ontology/rule/synthetic_other.md"
    existing.write_text("# 规则描述\n\nother synthetic condition\n", encoding="utf-8")
    _git(root, "add", "ontology/rule/synthetic_other.md")
    _git(root, "commit", "-m", "test: synthetic existing rule")
    started = submit(manager, principal, "before_rule_write", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    job = change_jobs._load_job(manager, started["job_id"], principal)
    records = mcp_workspace.doc.snapshot(root)
    current = mcp_workspace.doc.revision(records)
    analysis, proposed, identity = mcp_workspace.analyze(
        meta["id"], records, current, "create_ontology_rule", job["change_arguments"],
    )
    expected = {
        "kind": "file", "sha256": hashlib.sha256(proposed[identity]["text"].encode()).hexdigest(),
    }
    change_jobs._stage(
        job, "persisting", previous_revision=current, pending_revision=mcp_workspace.doc.revision(proposed),
        resource=analysis["resource"], expected_target=expected,
    )
    change_jobs._save_job(manager, job)
    tx = ChangeTx(
        manager, meta["id"], Origin("mcp", principal["username"], rule_change_job=job["job_id"]),
    )
    tx.__enter__()
    target, rel = tx.resolve("ontology/rule/synthetic_rule.md")
    tx._remember(rel, target, expected)
    tx._lock.__exit__(None, None, None)

    change_jobs._run(manager, job["job_id"])

    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] != "committed" or (root / "ontology/rule/synthetic_rule.md").exists()
    if result["status"] == "committed":
        assert "ontology/rule/synthetic_rule.md" in result["receipt"]["changed_paths"]


def test_recovery_receipt_revision_comes_from_the_trailer_commit(env, monkeypatch):
    manager, meta, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    arguments = {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    }
    started = submit(manager, principal, "recovery_revision", "create_ontology_rule", arguments)
    job = change_jobs._load_job(manager, started["job_id"], principal)
    records = mcp_workspace.doc.snapshot(root)
    current = mcp_workspace.doc.revision(records)
    analysis, proposed, identity = mcp_workspace.analyze(
        meta["id"], records, current, "create_ontology_rule", arguments,
    )
    expected = {
        "kind": "file", "sha256": hashlib.sha256(proposed[identity]["text"].encode()).hexdigest(),
    }
    change_jobs._stage(
        job, "persisting", previous_revision=current, pending_revision=mcp_workspace.doc.revision(proposed),
        resource=analysis["resource"], expected_target=expected,
    )
    change_jobs._save_job(manager, job)
    tx = ChangeTx(
        manager, meta["id"], Origin("mcp", principal["username"], rule_change_job=job["job_id"]),
    )
    tx.__enter__()
    tx.write("ontology/rule/synthetic_rule.md", proposed[identity]["text"])
    tx._lock.__exit__(None, None, None)
    mcp_workspace.execute(manager, meta["id"], "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_other",
        "title": "other rule", "content": "other condition",
    }, principal["username"])

    change_jobs._run(manager, job["job_id"])

    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "committed"
    assert result["receipt"]["revision"] == mcp_workspace.revision(root)


@pytest.mark.parametrize("change_tool", ["create_ontology_rule", "delete_ontology_rule"])
def test_recovery_rechecks_permission_and_rolls_back_uncommitted_rule(env, monkeypatch, change_tool):
    manager, meta, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    if change_tool == "delete_ontology_rule":
        mcp_workspace.execute(manager, meta["id"], "create_ontology_rule", {
            "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
            "title": "synthetic rule", "content": "synthetic condition",
        }, principal["username"])
        arguments = {"expected_revision": mcp_workspace.revision(root), "rule_id": "rule:synthetic_rule"}
    else:
        arguments = {
            "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
            "title": "synthetic rule", "content": "synthetic condition",
        }
    started = submit(manager, principal, "revoked_recovery_" + change_tool, change_tool, arguments)
    job = change_jobs._load_job(manager, started["job_id"], principal)
    records = mcp_workspace.doc.snapshot(root)
    current = mcp_workspace.doc.revision(records)
    analysis, proposed, identity = mcp_workspace.analyze(
        meta["id"], records, current, change_tool, arguments,
    )
    expected = (
        {"kind": "file", "sha256": hashlib.sha256(proposed[identity]["text"].encode()).hexdigest()}
        if identity in proposed else {"kind": "absent"}
    )
    change_jobs._stage(
        job, "persisting", previous_revision=current, pending_revision=mcp_workspace.doc.revision(proposed),
        resource=analysis["resource"], expected_target=expected,
    )
    change_jobs._save_job(manager, job)
    tx = ChangeTx(
        manager, meta["id"], Origin("mcp", principal["username"], rule_change_job=job["job_id"]),
    )
    tx.__enter__()
    if identity in proposed:
        tx.write("ontology/rule/synthetic_rule.md", proposed[identity]["text"])
    else:
        tx.remove("ontology/rule/synthetic_rule.md")
    tx._derive()
    tx._lock.__exit__(None, None, None)
    before = _git(root, "rev-parse", "HEAD").strip()
    tokens.revoke(manager, meta["id"], principal["token_id"])

    change_jobs._run(manager, job["job_id"])

    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "failed" and result["error"]["code"] == "MCP_AUTH_INVALID"
    assert _git(root, "rev-parse", "HEAD").strip() == before
    assert (root / "ontology/rule/synthetic_rule.md").exists() == (change_tool == "delete_ontology_rule")
    assert manager.refresh_indexes_for(root, ["ontology/rule/synthetic_rule.md"]) == []
    assert not list((config.DATA_DIR / "writepath/intents").glob("*.json"))


@pytest.mark.parametrize("change_tool", ["create_ontology_rule", "delete_ontology_rule"])
def test_revoked_job_rebuilds_shared_index_after_another_rule_commit(env, monkeypatch, change_tool):
    manager, meta, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    if change_tool == "delete_ontology_rule":
        mcp_workspace.execute(manager, meta["id"], "create_ontology_rule", {
            "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
            "title": "synthetic rule", "content": "synthetic condition",
        }, principal["username"])
        arguments = {"expected_revision": mcp_workspace.revision(root), "rule_id": "rule:synthetic_rule"}
    else:
        arguments = {
            "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
            "title": "synthetic rule", "content": "synthetic condition",
        }
    started = submit(manager, principal, "interleaved_" + change_tool, change_tool, arguments)
    job = change_jobs._load_job(manager, started["job_id"], principal)
    records = mcp_workspace.doc.snapshot(root)
    current = mcp_workspace.doc.revision(records)
    analysis, proposed, identity = mcp_workspace.analyze(meta["id"], records, current, change_tool, arguments)
    expected = (
        {"kind": "file", "sha256": hashlib.sha256(proposed[identity]["text"].encode()).hexdigest()}
        if identity in proposed else {"kind": "absent"}
    )
    change_jobs._stage(job, "persisting", resource=analysis["resource"], expected_target=expected)
    change_jobs._save_job(manager, job)
    tx = ChangeTx(manager, meta["id"], Origin("mcp", principal["username"], rule_change_job=job["job_id"]))
    tx.__enter__()
    if identity in proposed:
        tx.write("ontology/rule/synthetic_rule.md", proposed[identity]["text"])
    else:
        tx.remove("ontology/rule/synthetic_rule.md")
    tx._derive()
    tx._lock.__exit__(None, None, None)
    mcp_workspace.execute(manager, meta["id"], "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "independent_rule",
        "title": "independent rule", "content": "independent condition",
    }, principal["username"])
    tokens.revoke(manager, meta["id"], principal["token_id"])

    change_jobs._run(manager, job["job_id"])

    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "failed"
    assert (root / "ontology/rule/synthetic_rule.md").exists() == (change_tool == "delete_ontology_rule")
    assert (root / "ontology/rule/independent_rule.md").exists()
    assert manager.refresh_indexes_for(root, ["ontology/rule/synthetic_rule.md"]) == []


@pytest.mark.parametrize("phase", ["log", "blob", "ls-tree"])
@pytest.mark.parametrize("failure_kind", ["workspace", "timeout", "oserror"])
def test_reconciliation_git_failure_stays_recovering(env, monkeypatch, phase, failure_kind):
    manager, _, root = env
    principal = principal_for(env)
    monkeypatch.setattr(change_jobs._executor, "submit", lambda *args: None)
    started = submit(manager, principal, f"receipt_retry_{phase}_{failure_kind}", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    job = change_jobs._load_job(manager, started["job_id"], principal)

    def stage(name, **fields):
        change_jobs._stage(job, name, **fields)
        change_jobs._save_job(manager, job)

    mcp_workspace.execute_rule_change(
        manager, job["project_id"], job["change_tool"], job["change_arguments"], principal["username"],
        job["job_id"], stage, change_jobs.LOCK_TIMEOUT_SECONDS,
    )
    target_name = "_git_bytes" if phase == "blob" else "_git"
    original = getattr(change_jobs, target_name)

    def flaky(cwd, *args, **kwargs):
        if phase == "blob" or (args and args[0] == phase):
            if failure_kind == "workspace":
                raise WorkspaceError("synthetic Git failure", 503)
            if failure_kind == "timeout":
                raise subprocess.TimeoutExpired(["git", phase], 60)
            raise OSError("synthetic Git launch failure")
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(change_jobs, target_name, flaky)
    change_jobs._run(manager, job["job_id"])
    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "running" and result["stage"] == "recovering"

    monkeypatch.setattr(change_jobs, target_name, original)
    change_jobs._run(manager, job["job_id"])
    assert change_jobs.status(manager, principal, {"job_id": job["job_id"]})["status"] == "committed"


def test_unverifiable_commit_boundary_keeps_job_recovering(env, monkeypatch):
    manager, _, root = env
    principal = principal_for(env)
    original = change_jobs.rule_workspace.execute_rule_change

    def uncertain(*args, **kwargs):
        original(*args, **kwargs)
        raise WorkspaceError(
            "synthetic uncertain commit", 503, "git_commit_uncertain", {"commit": "synthetic"},
        )

    monkeypatch.setattr(change_jobs.rule_workspace, "execute_rule_change", uncertain)
    monkeypatch.setattr(change_jobs, "_commit_for_job", lambda *args: ("absent", None))
    monkeypatch.setattr(change_jobs, "_submit", lambda manager, job_id: change_jobs._run(manager, job_id))
    started = submit(manager, principal, "uncertain_commit_boundary", "create_ontology_rule", {
        "expected_revision": mcp_workspace.revision(root), "key": "synthetic_rule",
        "title": "synthetic rule", "content": "synthetic condition",
    })
    result = change_jobs.status(manager, principal, {"job_id": started["job_id"]})
    assert result["status"] == "running" and result["stage"] == "recovering"
