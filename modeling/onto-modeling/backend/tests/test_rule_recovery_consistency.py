"""Synthetic recovery cases verify files, Git history, index and subsequent user commits."""
import hashlib
import subprocess
from contextlib import contextmanager

import pytest

from app import config
from app.kernel.writepath import tx as transactions
from app.services.onto_mcp import change_jobs, tokens, workspace as rules
from app.services.workspace import WorkspaceError, _git
from tests.test_onto_mcp import env  # noqa: F401
from tests.test_onto_mcp_change_jobs import principal_for, submit

TOOLS = ["create_ontology_rule", "update_ontology_rule", "delete_ontology_rule"]
RULE = "ontology/rule/synthetic_rule.md"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "service")


def interrupted(env, monkeypatch, tool, *, write=True):
    manager, meta, root = env
    principal = principal_for(env)
    if tool != "create_ontology_rule":
        rules.execute(manager, meta["id"], "create_ontology_rule", {
            "expected_revision": rules.revision(root), "key": "synthetic_rule",
            "title": "synthetic", "content": "original",
        }, principal["username"])
    monkeypatch.setattr(change_jobs, "_submit", lambda *args: None)
    arguments = {"expected_revision": rules.revision(root)}
    if tool == "create_ontology_rule":
        arguments.update(key="synthetic_rule", title="synthetic", content="desired")
    else:
        arguments["rule_id"] = "rule:synthetic_rule"
        if tool == "update_ontology_rule":
            arguments["changes"] = {"content": "desired"}
    started = submit(manager, principal, "synthetic_recovery", tool, arguments)
    job = change_jobs._load_job(manager, started["job_id"], principal)
    if write:
        records = rules.doc.snapshot(root)
        analysis, proposed, identity = rules.analyze(meta["id"], records, rules.revision(root), tool, arguments)
        expected = ({"kind": "file", "sha256": hashlib.sha256(proposed[identity]["text"].encode()).hexdigest()}
                    if identity in proposed else {"kind": "absent"})
        change_jobs._stage(job, "persisting", resource=analysis["resource"], expected_target=expected)
        change_jobs._save_job(manager, job)
        tx = transactions.ChangeTx(manager, meta["id"], transactions.Origin(
            "mcp", principal["username"], rule_change_job=job["job_id"],
        ))
        tx.__enter__()
        try:
            if identity in proposed:
                tx.write(RULE, proposed[identity]["text"])
            else:
                tx.remove(RULE)
        finally:
            # Simulate process loss without normal transaction exit or intent cleanup.
            tx._lock.__exit__(None, None, None)
    return principal, job


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("fault", ["lost_response", "index_lock"])
def test_index_repair_prevents_later_commit_reversing_rule(env, monkeypatch, tool, fault):
    manager, _meta, root = env
    principal, job = interrupted(env, monkeypatch, tool, write=False)
    (root / "notes.txt").write_text("synthetic staged notes")
    _git(root, "add", "notes.txt")
    original = transactions._run_git
    advanced = False

    def inject(cwd, args, **kwargs):
        nonlocal advanced
        if args[0] == "update-ref":
            result = original(cwd, args, **kwargs)
            if result.returncode == 0:
                advanced = True
                if fault == "lost_response":
                    raise WorkspaceError("synthetic lost response", 503, "git_timeout")
                (root / ".git/index.lock").write_text("synthetic active lock")
            return result
        if advanced and fault == "lost_response" and args[0] == "rev-parse":
            raise WorkspaceError("synthetic verification unavailable", 503, "git_timeout")
        return original(cwd, args, **kwargs)

    monkeypatch.setattr(transactions, "_run_git", inject)
    monkeypatch.setattr(transactions, "_INDEX_LOCK_WAIT_SECONDS", 0)
    change_jobs._run(manager, job["job_id"])
    assert change_jobs.status(manager, principal, {"job_id": job["job_id"]})["stage"] == "recovering"
    monkeypatch.setattr(transactions, "_run_git", original)
    (root / ".git/index.lock").unlink(missing_ok=True)
    change_jobs._run(manager, job["job_id"])
    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "committed"
    assert _git(root, "show", ":notes.txt") == "synthetic staged notes"
    _git(root, "commit", "-m", "test: commit synthetic notes")
    assert not _git(root, "diff", "--name-only", result["receipt"]["commit"], "HEAD", "--", RULE)


@pytest.mark.parametrize("tool", TOOLS)
def test_revocation_cannot_undo_later_independent_commit(env, monkeypatch, tool):
    manager, meta, root = env
    principal, job = interrupted(env, monkeypatch, tool)
    transactions.commit_paths(root, [RULE], "web: accept synthetic content", {"Onto-Source": "web"})
    target = root / RULE
    expected = target.read_bytes() if target.exists() else None
    tokens.revoke(manager, meta["id"], principal["token_id"])
    change_jobs._run(manager, job["job_id"])
    assert (target.read_bytes() if target.exists() else None) == expected
    assert change_jobs.status(manager, principal, {"job_id": job["job_id"]})["status"] == "failed"


@pytest.mark.parametrize("write", [False, True])
def test_deleted_project_releases_queue_slot(env, monkeypatch, write):
    manager, meta, _root = env
    principal, job = interrupted(env, monkeypatch, "create_ontology_rule", write=write)
    manager.stage_delete(meta["id"])
    change_jobs._run(manager, job["job_id"])
    result = change_jobs._load_job(manager, job["job_id"], principal)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "PROJECT_NOT_FOUND"
    assert not list((config.DATA_DIR / "writepath/intents").glob("*.json"))


@pytest.mark.parametrize("tool", TOOLS)
def test_recovery_waits_for_studio_draft_then_continues(env, monkeypatch, tool):
    from app.api import deps
    from app.services import studio

    manager, meta, root = env
    principal, job = interrupted(env, monkeypatch, tool)
    monkeypatch.setattr(deps, "workspaces", manager)
    studio.save_draft(meta["id"], RULE, "synthetic pending draft", "synthetic_revision", principal["username"], expected_draft_update_tag=None)
    head = _git(root, "rev-parse", "HEAD")
    # The shared MCP fixture bypasses editing_issue for ordinary API tests; restore the real function.
    monkeypatch.setattr(rules, "editing_issue", REAL_EDITING_ISSUE)
    change_jobs._run(manager, job["job_id"])
    assert _git(root, "rev-parse", "HEAD") == head
    assert change_jobs.status(manager, principal, {"job_id": job["job_id"]})["stage"] == "recovering"
    monkeypatch.setattr(studio, "get_active_draft", lambda *args: None)
    change_jobs._run(manager, job["job_id"])
    assert change_jobs.status(manager, principal, {"job_id": job["job_id"]})["status"] == "committed"


REAL_EDITING_ISSUE = rules.editing_issue


def test_recovery_rejects_delete_after_new_reference(env, monkeypatch):
    manager, meta, root = env
    principal, job = interrupted(env, monkeypatch, "delete_ontology_rule")
    rules.execute(manager, meta["id"], "create_ontology_operation", {
        "expected_revision": rules.revision(root), "key": "synthetic_ref", "title": "synthetic operation",
        "description": "synthetic", "inputs": [], "outputs": [], "flow": ["synthetic step"],
        "related_objects": ["synthetic_a"], "uses_rules": ["synthetic_rule"],
    }, principal["username"])
    head = _git(root, "rev-parse", "HEAD")
    change_jobs._run(manager, job["job_id"])
    result = change_jobs.status(manager, principal, {"job_id": job["job_id"]})
    assert result["status"] == "failed"
    assert result["error"]["code"] == "RESOURCE_REFERENCED"
    assert _git(root, "rev-parse", "HEAD") == head
    assert (root / RULE).is_file()


@pytest.mark.parametrize("tool", TOOLS)
def test_delayed_finalization_preserves_new_staged_draft(env, monkeypatch, tool):
    manager, _meta, root = env
    principal, job = interrupted(env, monkeypatch, tool, write=False)
    original = transactions.finalize_commit_index

    def unavailable(*args):
        raise OSError("synthetic index unavailable")

    monkeypatch.setattr(transactions, "finalize_commit_index", unavailable)
    monkeypatch.setattr(change_jobs, "finalize_commit_index", unavailable)
    change_jobs._run(manager, job["job_id"])
    target = root / RULE
    target.write_text("synthetic newer staged draft")
    _git(root, "add", RULE)
    monkeypatch.setattr(transactions, "finalize_commit_index", original)
    monkeypatch.setattr(change_jobs, "finalize_commit_index", original)
    change_jobs._run(manager, job["job_id"])
    assert change_jobs.status(manager, principal, {"job_id": job["job_id"]})["status"] == "committed"
    assert _git(root, "show", ":" + RULE) == "synthetic newer staged draft"
    assert target.read_text() == "synthetic newer staged draft"


def test_generic_startup_recovers_pending_index_finalization(env, monkeypatch):
    manager, meta, root = env
    original = transactions.finalize_commit_index

    def unavailable(*args):
        raise OSError("synthetic index unavailable")

    monkeypatch.setattr(transactions, "finalize_commit_index", unavailable)
    with pytest.raises(WorkspaceError, match="暂存区收尾"):
        with transactions.ChangeTx(manager, meta["id"], transactions.Origin("web", "operator_a")) as tx:
            tx.write(RULE, "# 规则描述\n\nsynthetic rule\n")
            tx.commit("web: synthetic interrupted save")
    monkeypatch.setattr(transactions, "finalize_commit_index", original)
    head = _git(root, "rev-parse", "HEAD")
    transactions.recover_intents(manager)
    assert _git(root, "rev-parse", "HEAD") == head
    assert not _git(root, "diff", "--cached", "--name-only", "HEAD", "--", RULE)
    assert not list((config.DATA_DIR / "writepath/index-finalizations").glob("*.json"))


def test_deleted_project_clears_its_pending_index_journal(env, monkeypatch):
    manager, meta, root = env
    principal, job = interrupted(env, monkeypatch, "create_ontology_rule", write=False)

    def unavailable(*args):
        raise OSError("synthetic index unavailable")

    monkeypatch.setattr(transactions, "finalize_commit_index", unavailable)
    monkeypatch.setattr(change_jobs, "finalize_commit_index", unavailable)
    change_jobs._run(manager, job["job_id"])
    directory = config.DATA_DIR / "writepath/index-finalizations"
    assert list(directory.glob("*.json"))
    manager.stage_delete(meta["id"])
    change_jobs._run(manager, job["job_id"])
    assert change_jobs._load_job(manager, job["job_id"], principal)["status"] == "failed"
    assert not list(directory.glob("*.json"))


def pending_compat_commit(env, monkeypatch, entry="reports"):
    """Real legacy callers leave only an index journal after a synthetic finalization failure."""
    from app.services import package_evaluations
    from app.services.flywheel import snapshots

    manager, meta, root = env
    category = "resource" if entry == "uploads" else "reports"
    rel = f"{category}/synthetic_report.md"
    content = "# Synthetic report\n"

    def unavailable(*args):
        raise OSError("synthetic index unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(transactions, "finalize_commit_index", unavailable)
        if entry == "evaluation":
            with pytest.raises(WorkspaceError):
                package_evaluations._store_import(root, "synthetic_run", {}, 1, "synthetic_report", {
                    "report.md": content.encode(), "answers.json": b"{}", "context.json": b"{}",
                })
        else:
            (root / rel).parent.mkdir(exist_ok=True)
            (root / rel).write_text(content)
            if entry == "uploads":
                assert manager.commit_pending_uploads() == []
            elif entry == "snapshot":
                with pytest.raises(WorkspaceError):
                    snapshots.take(manager, meta["id"], "feedback: synthetic snapshot")
            else:
                with pytest.raises(WorkspaceError):
                    transactions.commit_compat(root, [rel], "web: synthetic report")
    assert _git(root, "show", "HEAD:" + rel) == content
    assert not list((config.DATA_DIR / "writepath/intents").glob("*.json"))
    journal = next((config.DATA_DIR / "writepath/index-finalizations").glob("*.json"))
    return rel, content, journal


@pytest.mark.parametrize("entry", ["reports", "evaluation", "uploads", "snapshot"])
@pytest.mark.parametrize("hook", ["startup", "maintenance"])
def test_legacy_commit_finalization_recovered_without_intent(env, monkeypatch, entry, hook):
    from app.services import knowledge_hub

    manager, _, root = env
    rel, content, journal = pending_compat_commit(env, monkeypatch, entry)
    head = _git(root, "rev-parse", "HEAD")
    (root / "unrelated.txt").write_text("synthetic staged draft")
    _git(root, "add", "unrelated.txt")
    if hook == "startup":
        transactions.recover_intents(manager)
        assert manager.commit_pending_uploads() == []
    else:
        knowledge_hub.retry_tasks(manager)
    assert not journal.exists()
    assert _git(root, "rev-parse", "HEAD") == head
    assert _git(root, "diff", "--cached", "--name-only").strip() == "unrelated.txt"
    _git(root, "commit", "-m", "test: synthetic unrelated save")
    assert _git(root, "show", "HEAD:" + rel) == content
    assert (root / rel).read_text() == content


@pytest.mark.parametrize("failure", ["git_exit", "timeout", "io", "missing_metadata", "lock"])
def test_orphan_finalization_retries_uncertain_failure(env, monkeypatch, failure):
    manager, _, root = env
    _, _, journal = pending_compat_commit(env, monkeypatch)
    original = transactions._run_git

    def unavailable(root, args, **kwargs):
        if args[0] == "merge-base":
            if failure == "timeout":
                raise subprocess.TimeoutExpired("git", 1)
            if failure == "io":
                raise OSError("synthetic unavailable")
            return subprocess.CompletedProcess(args, 128, "", "synthetic git failure")
        return original(root, args, **kwargs)

    @contextmanager
    def busy(project_id, timeout=None):
        assert timeout is not None
        yield from ()
        raise WorkspaceError("synthetic busy", 409, "project_lock_timeout")

    def missing(project_id):
        raise WorkspaceError("synthetic metadata unavailable", 404, "project_not_found")

    with monkeypatch.context() as fault:
        if failure == "lock":
            fault.setattr(manager, "_project_lock", busy)
        elif failure == "missing_metadata":
            fault.setattr(manager, "project_root", missing)
        else:
            fault.setattr(transactions, "_run_git", unavailable)
        assert transactions.recover_index_finalizations(manager)["failed"]
        assert journal.exists()
    assert transactions.recover_index_finalizations(manager)["repaired"] == 1
    assert not journal.exists()
    assert not _git(root, "diff", "--cached", "--name-only")


def test_deleted_legacy_project_discards_only_its_journal(env, monkeypatch):
    manager, meta, _ = env
    _, _, journal = pending_compat_commit(env, monkeypatch)
    manager.stage_delete(meta["id"])
    assert transactions.recover_index_finalizations(manager)["dropped"] == 1
    assert not journal.exists()


@pytest.mark.parametrize("committed", [False, True])
def test_orphan_finalization_preserves_later_edit(env, monkeypatch, committed):
    manager, _, root = env
    rel, _, journal = pending_compat_commit(env, monkeypatch)
    (root / rel).write_text("synthetic later content")
    _git(root, "add", rel)
    if committed:
        _git(root, "commit", "-m", "test: synthetic later revision")
    head = _git(root, "rev-parse", "HEAD")
    transactions.recover_index_finalizations(manager)
    assert not journal.exists()
    assert _git(root, "rev-parse", "HEAD") == head
    assert _git(root, "show", ":" + rel) == "synthetic later content"
    assert (root / rel).read_text() == "synthetic later content"
