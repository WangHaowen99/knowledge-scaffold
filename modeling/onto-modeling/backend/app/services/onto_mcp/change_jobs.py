"""Persistent asynchronous jobs for MCP Rule create, update and delete operations."""
import hashlib
import json
import logging
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from ...kernel import metamodel
from ...kernel.writepath import clear_rule_change_intents, discard_rule_change_intent, recover_rule_change_intent
from ...kernel.writepath.tx import clear_deleted_job_finalizations, finalize_commit_index
from .. import knowledge_hub
from ..workspace import WorkspaceError, _git, _git_bytes
from . import tokens
from .definitions import TOOLS, validate_input
from .errors import McpError
from . import workspace as rule_workspace

ALLOWED_TOOLS = frozenset(("create_ontology_rule", "update_ontology_rule", "delete_ontology_rule"))
MAX_ACTIVE_JOBS = 32
MAX_ACTIVE_JOBS_PER_TOKEN = 4
MAX_ACTIVE_JOBS_PER_PROJECT = 8
LOCK_TIMEOUT_SECONDS = 120.0
TERMINAL_RETENTION_SECONDS = 30 * 86400
MAX_INTENT_BYTES = 512 * 1024
TOTAL_STEPS = 6
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="onto-mcp-rule-change")
_executor_lock = threading.RLock()
_scheduled = set()
_log = logging.getLogger(__name__)
_RETRYABLE_GIT_ERRORS = (WorkspaceError, OSError, subprocess.TimeoutExpired)

_STAGES = {
    "queued": (0, None, "规则修改任务已入队"),
    "authorizing": (0, 1, "正在复核修改权限"),
    "waiting_project_lock": (1, 2, "正在等待项目的其他修改完成"),
    "loading_snapshot": (2, 3, "正在读取当前本体内容"),
    "validating": (3, 4, "正在检查规则和引用关系"),
    "persisting": (4, 5, "正在写入规则文件"),
    "committing": (5, 6, "正在创建 Git 版本"),
    "recovering": (0, None, "正在恢复中断的规则修改"),
    "committed": (6, None, "规则修改已保存"),
}


def _jobs(manager):
    root = manager.workspaces_dir.parent / "mcp-rule-change-jobs"
    root.mkdir(parents=True, exist_ok=True)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    return root


def _job_path(manager, job_id):
    return _jobs(manager) / (knowledge_hub.identifier(job_id) + ".json")


def _tombstones(manager):
    root = manager.workspaces_dir.parent / "mcp-rule-change-job-tombstones"
    root.mkdir(parents=True, exist_ok=True)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    return root


def _tombstone_path(manager, job_id):
    return _tombstones(manager) / (knowledge_hub.identifier(job_id) + ".json")


def _retire_job(manager, path, job):
    knowledge_hub.save(_tombstone_path(manager, job["job_id"]), {
        "job_id": job["job_id"], "project_id": job["project_id"], "token_id": job["token_id"],
        "request_id": job["request_id"], "intent_hash": job["intent_hash"], "retired_at": time.time(),
    })
    try:
        _tombstone_path(manager, job["job_id"]).chmod(0o600)
    except OSError:
        pass
    path.unlink(missing_ok=True)


def _save_job(manager, job):
    path = _job_path(manager, job["job_id"])
    knowledge_hub.save(path, job)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _load_job(manager, job_id, principal):
    job = knowledge_hub.load(_job_path(manager, job_id))
    if not job or job.get("project_id") != principal["project_id"] or job.get("token_id") != principal["token_id"]:
        raise McpError("RULE_CHANGE_JOB_NOT_FOUND", "规则修改任务不存在", 404)
    return job


def _intent_hash(tool, arguments):
    raw = json.dumps(
        {"change_tool": tool, "change_arguments": arguments},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()
    if len(raw) > MAX_INTENT_BYTES:
        raise McpError("INVALID_INPUT", "规则修改参数过大")
    return hashlib.sha256(raw).hexdigest()


def _job_id(principal, request_id):
    raw = json.dumps(
        [principal["project_id"], principal["token_id"], request_id],
        ensure_ascii=False, separators=(",", ":"),
    ).encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def _stage(job, name, **fields):
    current, active_step, message = _STAGES[name]
    job.update(
        status="running", stage=name, stage_message=message,
        progress={"current": current, "total": TOTAL_STEPS, "active_step": active_step},
        updated_at=time.time(), **fields,
    )


def _error(exc):
    if isinstance(exc, McpError):
        details = _bounded(exc.details)
        code, message, retryable = exc.code, str(exc), exc.status in (409, 429, 503)
    elif isinstance(exc, WorkspaceError):
        details = _bounded(exc.details or {})
        code, message, retryable = exc.code.upper(), str(exc), exc.status in (409, 429, 503)
    else:
        details = {}
        code, message, retryable = "RULE_CHANGE_INTERNAL_ERROR", "规则修改失败", False
    return {"code": code, "message": message, "retryable": retryable, "details": details}


def _bounded(value, depth=0):
    """Bound status payloads and never repeat a proposed Rule body in an error receipt."""
    if depth >= 5:
        return "<truncated>"
    if isinstance(value, str):
        return value[:1000]
    if isinstance(value, list):
        return [_bounded(item, depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        return {
            str(key)[:100]: _bounded(item, depth + 1)
            for key, item in list(value.items())[:100]
            if key not in ("next_rule", "next_operation", "next_object")
        }
    return value if value is None or isinstance(value, (bool, int, float)) else str(value)[:1000]


def _submit(manager, job_id):
    global _executor
    with _executor_lock:
        if getattr(_executor, "_shutdown", False):
            _executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="onto-mcp-rule-change")
        return _executor.submit(_run, manager, job_id)


def _schedule(manager, job_id):
    """Deduplicate local dispatch; the cross-process job lock remains the final execution guard."""
    key = (str(manager.workspaces_dir.resolve()), job_id)
    with _executor_lock:
        if key in _scheduled:
            return False
        _scheduled.add(key)
    try:
        future = _submit(manager, job_id)
    except Exception:
        with _executor_lock:
            _scheduled.discard(key)
        raise
    if future is None:  # Test/dry-run executors may deliberately decline execution.
        with _executor_lock:
            _scheduled.discard(key)
    else:
        def finished(_future):
            with _executor_lock:
                _scheduled.discard(key)

        future.add_done_callback(finished)
    return True


def _try_schedule(manager, job_id):
    try:
        return _schedule(manager, job_id)
    except (RuntimeError, OSError):
        # The durable queued/running record is the source of truth; replay or maintenance will retry dispatch.
        _log.warning("规则修改任务等待补偿调度：%s", job_id, exc_info=True)
        return False


def public(job):
    fields = (
        "job_id", "request_id", "status", "stage", "stage_message", "progress", "created_at", "started_at",
        "updated_at", "finished_at", "failed_stage", "receipt", "error",
    )
    result = {key: job[key] for key in fields if key in job}
    if job.get("status") in ("queued", "running"):
        result["poll_after_ms"] = 1000 if job.get("status") == "queued" else 1500
    result["display"] = {"text": job.get("stage_message") or "规则修改任务状态未知"}
    return result


def start(manager, principal, args):
    tool = args["change_tool"]
    if tool not in ALLOWED_TOOLS:
        raise McpError("RULE_CHANGE_TOOL_NOT_ALLOWED", "异步规则修改不支持该工具")
    validate_input(args["change_arguments"], TOOLS[tool]["inputSchema"], "arguments.change_arguments")
    try:
        intent_hash = _intent_hash(tool, args["change_arguments"])
    except (TypeError, ValueError):
        raise McpError("INVALID_INPUT", "规则修改参数必须是有效的有限 JSON 值") from None
    job_id = _job_id(principal, args["request_id"])
    with knowledge_hub.lock("mcp-rule-change-queue"):
        existing = knowledge_hub.load(_job_path(manager, job_id))
        if not existing and knowledge_hub.load(_tombstone_path(manager, job_id)):
            raise McpError(
                "RULE_CHANGE_REQUEST_RETIRED",
                "该 request_id 已完成并超过状态保留期，请使用新的 request_id", 409,
            )
        if existing:
            if existing.get("intent_hash") != intent_hash:
                raise McpError(
                    "RULE_CHANGE_REQUEST_CONFLICT",
                    "相同 request_id 对应的规则修改内容发生变化，请使用新的 request_id", 409,
                )
            result = public(existing)
            should_schedule = existing.get("status") in ("queued", "running")
        else:
            should_schedule = True
            active = []
            for path in _jobs(manager).glob("*.json"):
                try:
                    item = knowledge_hub.load(path)
                except (OSError, ValueError):
                    continue
                if item and item.get("status") in ("queued", "running"):
                    active.append(item)
            if len(active) >= MAX_ACTIVE_JOBS:
                raise McpError("RULE_CHANGE_QUEUE_LIMIT", "规则修改任务较多，请稍后重试", 429)
            if sum(item.get("token_id") == principal["token_id"] for item in active) >= MAX_ACTIVE_JOBS_PER_TOKEN:
                raise McpError("RULE_CHANGE_QUEUE_LIMIT", "当前 Token 的规则修改任务较多，请稍后重试", 429)
            if sum(item.get("project_id") == principal["project_id"] for item in active) >= MAX_ACTIVE_JOBS_PER_PROJECT:
                raise McpError("RULE_CHANGE_QUEUE_LIMIT", "当前项目的规则修改任务较多，请稍后重试", 429)
            now = time.time()
            job = {
                "job_id": job_id, "project_id": principal["project_id"], "token_id": principal["token_id"],
                "request_id": args["request_id"], "intent_hash": intent_hash, "change_tool": tool,
                "reconciliation_version": 2,
                "change_arguments": args["change_arguments"], "status": "queued", "stage": "queued",
                "stage_message": _STAGES["queued"][2],
                "progress": {"current": 0, "total": TOTAL_STEPS, "active_step": None},
                "created_at": now, "updated_at": now,
            }
            _save_job(manager, job)
            result = public(job)
    if should_schedule:
        # The durable Job record is the acceptance boundary. A transient executor
        # rejection must not turn an already accepted request into an ambiguous
        # client error; replay and the periodic maintainer will retry dispatch.
        _try_schedule(manager, job_id)
    return result


def _commit_for_job(manager, job):
    try:
        root = manager.project_root(job["project_id"])
        marker = "MCP-Rule-Change-Job: " + job["job_id"]
        output = _git(
            root, "log", "--first-parent", "HEAD", "-1", "--fixed-strings", "--grep=" + marker,
            "--format=%H%x1f%P%x1f%B%x1e",
        )
    except KeyError:
        return "absent", None
    except WorkspaceError as exc:
        return ("deleted", None) if exc.code == "project_not_found" else ("retry", None)
    except (OSError, subprocess.TimeoutExpired):
        return "retry", None
    for chunk in output.split("\x1e"):
        commit, separator, rest = chunk.strip("\n").partition("\x1f")
        parents, separator2, body = rest.partition("\x1f")
        if separator and separator2 and marker in (line.strip() for line in body.splitlines()):
            try:
                entries = _git(
                    root, "-c", "core.quotePath=false", "diff-tree", "--root", "--no-commit-id", "--name-status",
                    "-r", commit,
                ).splitlines()
            except _RETRYABLE_GIT_ERRORS:
                return "retry", None
            statuses = {}
            for entry in entries:
                status, separator3, path = entry.partition("\t")
                if separator3:
                    statuses[path] = status
            result = {
                "commit": commit, "parent": parents.split()[0] if parents else "",
                "changed_paths": list(statuses), "path_statuses": statuses,
            }
            try:
                matches = _commit_matches_job(root, job, result)
            except _RETRYABLE_GIT_ERRORS:
                return "retry", None
            return ("committed", result) if matches else ("absent", None)
    return "absent", None


def _commit_matches_job(root, job, commit):
    resource = job.get("resource") or _resource(job)
    path = resource["path"]
    if path not in commit["changed_paths"]:
        return False
    expected = job.get("expected_target") or {}
    if job.get("change_tool") == "delete_ontology_rule":
        return commit["path_statuses"].get(path) == "D" and expected.get("kind", "absent") == "absent"
    content = _git_bytes(root, "show", f"{commit['commit']}:{path}")
    if not expected:
        # Compatibility for Jobs persisted before expected_target was introduced. The target Rule path must
        # still be part of the Trailer commit; an index-only commit is never sufficient proof of success.
        return int(job.get("reconciliation_version") or 1) < 2
    return (
        expected.get("kind") == "file"
        and hashlib.sha256(content).hexdigest() == expected.get("sha256")
    )


def _revision_at(root, commit):
    if not commit:
        return ""
    with metamodel.using(root):
        directories = {
            directory: (".py" if kind == "script" else ".md")
            for kind, values in rule_workspace.doc.kinds().items() for directory in values
        }
        listing = _git(root, "ls-tree", "-r", "--name-only", "-z", commit, "--", *directories)
        records = {}
        for path in filter(None, listing.split("\0")):
            suffix = directories.get(path.rpartition("/")[0])
            if not suffix or not path.endswith(suffix) or path.endswith("/index.md"):
                continue
            records[path] = {"path": path, "text": _git(root, "show", f"{commit}:{path}")}
        return rule_workspace.doc.revision(records)


def _resource(job):
    arguments = job.get("change_arguments") or {}
    identity = arguments.get("rule_id") or ("rule:" + arguments["key"] if arguments.get("key") else "")
    key = identity.removeprefix("rule:")
    return {"id": identity, "kind": "rule", "key": key, "path": f"ontology/rule/{key}.md"}


def _reconciled_receipt(root, job, commit):
    return {
        "resource": job.get("resource") or _resource(job),
        "previous_revision": _revision_at(root, commit["parent"]),
        "revision": _revision_at(root, commit["commit"]), "changed_paths": commit["changed_paths"],
        "commit": commit["commit"],
    }


def _receipt(result):
    """Keep status responses bounded; the Rule body remains available from get_ontology_rule."""
    keys = ('resource', 'previous_revision', 'revision', 'changed_paths', 'commit')
    return {key: result[key] for key in keys if key in result}


def _mark_reconciled(manager, job):
    state, commit = _commit_for_job(manager, job)
    if state != "committed":
        return state
    try:
        root = manager.project_root(job["project_id"])
        with manager._project_lock(job["project_id"], timeout=LOCK_TIMEOUT_SECONDS):
            finalize_commit_index(root, commit["commit"])
            receipt = _reconciled_receipt(root, job, commit)
            clear_rule_change_intents(manager, job["project_id"], job["job_id"])
    except _RETRYABLE_GIT_ERRORS:
        # The commit is already durable. A transient snapshot/intent read failure must not make the worker
        # escape or re-execute the mutation; keep polling until the receipt can be reconstructed completely.
        return "retry"
    now = time.time()
    job.update(
        status="committed", stage="committed", stage_message=_STAGES["committed"][2],
        progress={"current": TOTAL_STEPS, "total": TOTAL_STEPS, "active_step": None},
        receipt=receipt, updated_at=now, finished_at=now,
    )
    job.pop("error", None)
    job.pop("failed_stage", None)
    return "committed"


def _wait_for_reconciliation(manager, job):
    state = _mark_reconciled(manager, job)
    if state == "deleted":
        clear_rule_change_intents(manager, job["project_id"], job["job_id"])
        clear_deleted_job_finalizations(job["job_id"])
        now = time.time()
        job.update(
            status="failed", stage="failed", failed_stage="recovering",
            stage_message="项目已删除，规则修改任务终止",
            error={"code": "PROJECT_NOT_FOUND", "message": "项目已删除"},
            updated_at=now, finished_at=now,
        )
        job["progress"] = {**job.get("progress", {}), "active_step": None}
        _save_job(manager, job)
        return True
    if state == "committed":
        _save_job(manager, job)
        return True
    if state == "retry":
        current = int((job.get("progress") or {}).get("current") or 0)
        job.update(
            status="running", stage="recovering", stage_message="正在核对已提交的规则修改",
            progress={"current": current, "total": TOTAL_STEPS, "active_step": None},
            updated_at=time.time(),
        )
        _save_job(manager, job)
        return True
    return False


def _run(manager, job_id):
    with knowledge_hub.lock("mcp-rule-change-job-" + job_id):
        job = knowledge_hub.load(_job_path(manager, job_id))
        if not job or job.get("status") not in ("queued", "running"):
            return
        if _wait_for_reconciliation(manager, job):
            return
        previous_current = int((job.get("progress") or {}).get("current") or 0)
        resuming = job.get("status") == "running" and previous_current > 0
        failed_stage = "recovering" if resuming else (
            job.get("stage") if job.get("stage") not in (None, "queued") else "authorizing"
        )
        principal = None
        try:
            principal = tokens.verify_id(manager, job["project_id"], job["token_id"], "ontology.change.apply")
        except (McpError, WorkspaceError) as exc:
            try:
                discard_rule_change_intent(
                    manager, job["project_id"], job_id, timeout=LOCK_TIMEOUT_SECONDS,
                )
            except WorkspaceError as cleanup_exc:
                if cleanup_exc.code == "project_lock_timeout":
                    job.update(
                        status="running", stage="recovering", stage_message="正在等待回滚失效任务",
                        progress={"current": previous_current, "total": TOTAL_STEPS, "active_step": None},
                        updated_at=time.time(),
                    )
                    _save_job(manager, job)
                    return
                raise
            now = time.time()
            job.update(
                status="failed", stage="failed", failed_stage="authorizing", stage_message=str(exc),
                error=_error(exc), updated_at=now, finished_at=now,
            )
            job["progress"] = {**job.get("progress", {}), "active_step": None}
            _save_job(manager, job)
            return

        def authorize():
            return tokens.verify_id(manager, job["project_id"], job["token_id"], "ontology.change.apply")

        recovery = recover_rule_change_intent(
            manager, job["project_id"], job_id, timeout=LOCK_TIMEOUT_SECONDS, authorize=authorize,
            validate=lambda intent: rule_workspace.validate_rule_recovery(
                manager, job["project_id"], job["change_tool"], job["change_arguments"], intent,
            ),
        )
        if recovery["status"] == "failed":
            permanent = None
            for error in recovery.get('errors', []):
                if error['code'] in ('RESOURCE_REFERENCED', 'RESOURCE_ALREADY_EXISTS', 'RECOVERY_CONFLICT', 'NO_CHANGES'):
                    permanent = error
                    break
            if permanent:
                try:
                    discard_rule_change_intent(manager, job["project_id"], job_id, timeout=LOCK_TIMEOUT_SECONDS)
                except _RETRYABLE_GIT_ERRORS:
                    pass  # Keep recovering until rollback or conflict preservation is complete.
                else:
                    now = time.time()
                    job.update(status="failed", stage="failed", failed_stage="recovering",
                               stage_message=permanent["message"], error=permanent,
                               updated_at=now, finished_at=now)
                    job["progress"] = {**job.get("progress", {}), "active_step": None}
                    _save_job(manager, job)
                    return
            previous_current = int((job.get("progress") or {}).get("current") or 0)
            job.update(
                status="running", stage="recovering", stage_message="中断的规则修改正在等待恢复",
                progress={"current": previous_current, "total": TOTAL_STEPS, "active_step": None},
                updated_at=time.time(),
            )
            _save_job(manager, job)
            return
        if recovery["committed"] and not job.get("expected_target"):
            job["expected_target"] = recovery["committed"][-1].get("expected", {}).get(_resource(job)["path"])
        if recovery["found"] and _wait_for_reconciliation(manager, job):
            return
        try:
            if "started_at" not in job:
                job["started_at"] = time.time()
            if resuming:
                job.update(
                    status="running", stage="recovering", stage_message=_STAGES["recovering"][2],
                    progress={"current": previous_current, "total": TOTAL_STEPS, "active_step": None},
                    updated_at=time.time(),
                )
            else:
                _stage(job, "authorizing")
            _save_job(manager, job)
            def stage(name, **fields):
                if resuming and _STAGES[name][0] < previous_current:
                    job.update(fields)
                    return
                _stage(job, name, **fields)
                _save_job(manager, job)
                if name == "committing":
                    authorize()

            receipt = rule_workspace.execute_rule_change(
                manager, job["project_id"], job["change_tool"], job["change_arguments"],
                principal["username"], job_id, stage, LOCK_TIMEOUT_SECONDS, authorize=authorize,
            )
            now = time.time()
            job.update(
                status="committed", stage="committed", stage_message=_STAGES["committed"][2],
                progress={"current": TOTAL_STEPS, "total": TOTAL_STEPS, "active_step": None},
                receipt=_receipt(receipt), updated_at=now, finished_at=now,
            )
            job.pop("error", None)
        except (McpError, WorkspaceError) as exc:
            if _wait_for_reconciliation(manager, job):
                return
            if isinstance(exc, WorkspaceError) and exc.code == "git_commit_uncertain":
                current = int((job.get("progress") or {}).get("current") or 0)
                job.update(
                    status="running", stage="recovering", stage_message="正在核对 Git 提交结果",
                    progress={"current": current, "total": TOTAL_STEPS, "active_step": None},
                    updated_at=time.time(),
                )
                _save_job(manager, job)
                return
            failed_stage = job.get("stage") or failed_stage
            now = time.time()
            job.update(
                status="failed", stage="failed", failed_stage=failed_stage,
                stage_message=str(exc), error=_error(exc), updated_at=now, finished_at=now,
            )
            job["progress"] = {**job.get("progress", {}), "active_step": None}
        except Exception as exc:  # noqa: BLE001 - persist an unexpected worker failure for status polling
            _log.exception("异步规则修改任务失败：%s", job_id)
            if _wait_for_reconciliation(manager, job):
                return
            failed_stage = job.get("stage") or failed_stage
            now = time.time()
            job.update(
                status="failed", stage="failed", failed_stage=failed_stage,
                stage_message="规则修改失败", error=_error(exc), updated_at=now, finished_at=now,
            )
            job["progress"] = {**job.get("progress", {}), "active_step": None}
        _save_job(manager, job)


def status(manager, principal, args):
    return public(_load_job(manager, args["job_id"], principal))


def execute(manager, principal, name, args):
    if name == "submit_ontology_rule_change":
        return start(manager, principal, args)
    if name == "get_ontology_rule_change_status":
        return status(manager, principal, args)
    raise McpError("MCP_TOOL_NOT_FOUND", "未知异步规则修改工具", 404)


def recover(manager):
    """Reconcile committed side effects first, then resume queued or interrupted jobs."""
    for path in _jobs(manager).glob("*.json"):
        try:
            job = knowledge_hub.load(path)
            if job.get("status") == "failed":
                with knowledge_hub.lock("mcp-rule-change-job-" + job["job_id"]):
                    job = knowledge_hub.load(path)
                    if job and job.get("status") == "failed":
                        _wait_for_reconciliation(manager, job)
            elif job.get("status") in ("queued", "running"):
                _try_schedule(manager, job["job_id"])
        except (OSError, ValueError, KeyError):
            continue


def maintain(manager):
    cutoff = time.time() - TERMINAL_RETENTION_SECONDS
    for path in _jobs(manager).glob("*.json"):
        try:
            job = knowledge_hub.load(path)
            if job.get("status") == "failed":
                with knowledge_hub.lock("mcp-rule-change-job-" + job["job_id"]):
                    job = knowledge_hub.load(path)
                    if job and job.get("status") == "failed":
                        state = _mark_reconciled(manager, job)
                        if state == "committed":
                            _save_job(manager, job)
                        elif state == "retry":
                            _wait_for_reconciliation(manager, job)
                        elif job.get("updated_at", 0) < cutoff:
                            _retire_job(manager, path, job)
            elif job.get("status") in ("queued", "running"):
                _try_schedule(manager, job["job_id"])
            elif job.get("status") == "committed" and job.get("updated_at", 0) < cutoff:
                _retire_job(manager, path, job)
        except (OSError, ValueError):
            continue


def shutdown():
    _executor.shutdown(wait=False, cancel_futures=False)
