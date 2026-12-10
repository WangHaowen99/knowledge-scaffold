"""统一变更事务 ChangeTx（详设 4.3、方案 C1、C6）：网页保存、Studio、MCP 写入、导入、回退都走这里。

一次事务：

1. 拿项目锁，记下基准提交（HEAD），写一条写入意图（崩溃后启动时补提交，见 recover_intents）；
2. 校验版本号（文件内容 revision，不符 409 revision_conflict）；
3. 原子写入、删除，或登记由脚本改动的路径；出错时恢复写入前的快照；
4. 同步派生文件：被改动目录的 index.md（不再由读接口顺带刷新）；
5. 只提交本次涉及的路径：在临时索引上从 HEAD 构造提交，提交说明末尾带来源 trailer，
   `update-ref` 比对旧值后再移动 HEAD（agent 在中间提交了就基于新 HEAD 重做一次），最后把真实
   索引里这几个路径对齐到新提交；agent 已暂存的其他改动不会被带进来；
6. 发出 `workspace.changed` 事件。

提交目标是扩展点（ChangeTarget）：P1 只有主线（MainlineTarget）；P2 的变更集把同一套事务写进
变更集副本，换一个 target 即可，事务本身不变。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Protocol

from ... import config
from ...governance import context as _context
from ...services.workspace.errors import WorkspaceError
from ...services.workspace.gitops import STALE_GIT_LOCK_SECONDS, _changed_paths, _git, _run_git
from ...services.workspace.layout import _content_revision, _is_workspace_script
from . import events

_log = logging.getLogger(__name__)

# 提交来源（契约 7.17 Onto-Source）
SOURCES = ("agent", "web", "studio", "mcp", "autobuild", "import", "plugin", "revert")
TRAILER_KEYS = (
    "Onto-Source", "Onto-Author", "Onto-Changeset", "Onto-Packs", "Onto-Node", "MCP-Rule-Change-Job",
)
_PROVIDER_TRAILER_KEYS = frozenset(TRAILER_KEYS) - {"MCP-Rule-Change-Job"}
# 旧提交说明前缀 → 来源：兼容入口 _commit_paths 按它补 trailer
_PREFIX_SOURCES = (
    ("revert:", "revert"), ("web:", "web"), ("knowledge:", "web"), ("studio:", "studio"),
    ("mcp:", "mcp"), ("import:", "import"), ("clone:", "import"), ("research:", "plugin"),
    ("init:", "plugin"), ("chore:", "plugin"), ("feedback:", "plugin"), ("recover:", "plugin"),
)
_INDEX_LOCK_RETRIES = 10
_INDEX_LOCK_WAIT_SECONDS = 0.2
_CAS_RETRIES = 3


@dataclass(frozen=True)
class Origin:
    """这次写入从哪来、谁发起：写进提交 trailer，也带进变更事件与审计。"""

    source: str
    author: str = ""
    changeset: str | None = None
    node: str | None = None
    rule_change_job: str | None = None

    def __post_init__(self):
        if self.source not in SOURCES:
            raise ValueError(f"未知的写入来源：{self.source}")


# trailer 补充项提供方：插件运行时（B3a）注册，按项目返回 {"Onto-Packs": "core@1.0.0, ..."} 之类
_trailer_providers: list[Callable[[Path], dict]] = []


def register_trailer_provider(provider: Callable[[Path], dict]) -> None:
    if provider not in _trailer_providers:
        _trailer_providers.append(provider)


# 门禁链里包声明的规则（详设 4.3 第 3 步、㉖）：插件运行时登记，checker(manager, 项目, 根目录, 路径, Origin)
# → Finding[]；level=error 的放进 TxResult.findings 只提示、照常提交（F3b），发布时由发布门禁链拦。检查本身出错只记日志
_gate_checkers: list[Callable] = []


def register_gate_checker(checker: Callable) -> None:
    if checker not in _gate_checkers:
        _gate_checkers.append(checker)


def _gate_errors(manager, project_id: str, root: Path, paths: list[str], origin: Origin) -> list[dict]:
    errors = []
    for checker in list(_gate_checkers):
        try:
            findings = checker(manager, project_id, root, paths, origin) or []
        except Exception:  # noqa: BLE001
            _log.warning("项目 %s 的门禁检查没跑起来", project_id, exc_info=True)
            continue
        errors += [item for item in findings if item.get("level", "error") == "error"]
    return errors


def trailers(origin: Origin, root: Path) -> dict[str, str]:
    values = {"Onto-Source": origin.source, "Onto-Author": origin.author or "system"}
    if origin.changeset:
        values["Onto-Changeset"] = origin.changeset
    for provider in _trailer_providers:
        try:
            values.update({
                key: str(value) for key, value in (provider(root) or {}).items()
                if key in _PROVIDER_TRAILER_KEYS and value
            })
        except Exception:
            _log.exception("提交 trailer 提供方出错")
    if origin.node:
        values["Onto-Node"] = origin.node
    if origin.rule_change_job:
        values["MCP-Rule-Change-Job"] = origin.rule_change_job
    return {key: values[key] for key in TRAILER_KEYS if key in values}


def format_message(message: str, values: dict[str, str]) -> str:
    """提交说明正文 + 空行 + trailer（git interpret-trailers 认得的格式）。"""
    body = (message or "").rstrip() or "change"
    return body + "\n\n" + "".join(f"{key}: {value}\n" for key, value in values.items())


def stamped(message: str, origin: Origin, root: Path) -> str:
    """建项目、导入、克隆这类整仓提交（仓库里没有别人的改动）用：提交说明带上来源 trailer。"""
    return format_message(message, trailers(origin, Path(root)))


def origin_from_message(message: str, author: str = "") -> Origin:
    lowered = (message or "").lower()
    source = next((value for prefix, value in _PREFIX_SOURCES if lowered.startswith(prefix)), "web")
    return Origin(source, author)


# ---------------------------------------------------------------------------
# 只提交指定路径
# ---------------------------------------------------------------------------


def _head(root: Path) -> str:
    result = _run_git(root, ("rev-parse", "--verify", "-q", "HEAD"))
    if result.returncode == 0:
        return result.stdout.strip()
    # `rev-parse --verify -q` uses 1 for an unborn HEAD. Other exit codes mean
    # Git could not answer and must not be treated as an empty repository.
    if result.returncode == 1:
        return ""
    raise WorkspaceError(f"git rev-parse 失败: {result.stderr.strip()}", 500)


def _index_finalization_path(root: Path, commit: str) -> Path:
    project = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
    return _intents_dir().parent / "index-finalizations" / f"{project}-{commit}.json"


def _index_entries(root: Path, paths: list[str]) -> dict[str, list[str]]:
    entries = {path: [] for path in paths}
    output = _git(root, "--literal-pathspecs", "ls-files", "--stage", "-z", "--", *paths)
    for entry in filter(None, output.split("\0")):
        metadata, path = entry.split("\t", 1)
        entries[path].append(metadata)
    return entries


def finalize_commit_index(root: Path, commit: str) -> None:
    """Finish a durable commit without overwriting subsequent staged edits.

    The journal precedes update-ref. Hold Git's real index lock while comparing and replacing the index;
    use a private index for Git commands so unrelated staged entries remain byte-for-byte represented.
    """
    journal = _index_finalization_path(root, commit)
    if not journal.is_file():
        return
    data = json.loads(journal.read_text(encoding="utf-8"))
    if data["root"] != str(root.resolve()):
        raise WorkspaceError("提交收尾记录与项目不匹配", 409, "git_commit_uncertain")
    index = root / ".git" / "index"
    lock = root / ".git" / "index.lock"
    _wait_index_unlocked(root)
    # Never remove a lock owned by another process, including when acquisition fails.
    with lock.open("xb") as locked:
        owns_lock = True
        try:
            head = _head(root)
            changed = _git(root, 'log', '--format=', '--name-only', '-z', f'{commit}..{head}', '--', *data['paths'])
            later = set()
            for rel in changed.split('\x00'):
                rel = rel.strip('\n')
                if rel:
                    later.add(rel)
            current = _index_entries(root, data["paths"])
            repair = [rel for rel in data["paths"]
                      if rel not in later and current[rel] == data["index_before"][rel]]
            if repair:
                with tempfile.TemporaryDirectory(prefix="onto-index-") as scratch:
                    temporary = Path(scratch) / "index"
                    if index.is_file():
                        shutil.copyfile(index, temporary)
                    env = {**os.environ, "GIT_INDEX_FILE": str(temporary)}
                    _git(root, "--literal-pathspecs", "reset", "-q", commit, "--", *repair, env=env)
                    if _head(root) != head:
                        raise WorkspaceError("收尾期间版本发生变化", 409, "git_commit_uncertain")
                    with temporary.open("rb") as source:
                        shutil.copyfileobj(source, locked)
                    locked.flush()
                    os.fsync(locked.fileno())
                    os.replace(lock, index)
                    owns_lock = False
            journal.unlink(missing_ok=True)
        finally:
            if owns_lock:
                lock.unlink(missing_ok=True)


def _sync_real_index(root: Path, paths: list[str], commit: str) -> None:
    finalize_commit_index(root, commit)


def _finalize_pending_indexes(root: Path) -> None:
    """Generic startup recovery also repairs commits whose caller lost the success response."""
    project = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
    directory = _intents_dir().parent / "index-finalizations"
    for path in directory.glob(f"{project}-*.json") if directory.is_dir() else []:
        _finalize_index_journal(root, path)


def _finalize_index_journal(root: Path, path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["root"] != str(root.resolve()) or path != _index_finalization_path(root, data["commit"]):
        raise WorkspaceError("提交收尾记录与项目不匹配", 409, "git_commit_uncertain")
    check = _run_git(root, ("merge-base", "--is-ancestor", data["commit"], "HEAD"))
    if check.returncode == 0:
        finalize_commit_index(root, data["commit"])
    elif check.returncode == 1:
        path.unlink(missing_ok=True)
    else:
        raise WorkspaceError("暂时无法核对提交收尾记录", 503, "git_commit_uncertain")


def recover_index_finalizations(manager, *, timeout: float = 0.1) -> dict:
    """Retry committed index work independently of ChangeTx intents and MCP Jobs.

    Only touch this manager's mainline projects, under their bounded project locks.
    Missing metadata or temporarily unreadable repositories are not proof of deletion.
    """
    directory = _intents_dir().parent / "index-finalizations"
    repaired, dropped, failed = 0, 0, []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            root = Path(data["root"])
            if root.parent != manager.workspaces_dir.resolve() or root.resolve() != root:
                continue
            if path != _index_finalization_path(root, data["commit"]):
                raise ValueError("提交收尾记录路径不匹配")
            with manager._project_lock(root.name, timeout=timeout):
                if not path.is_file():  # Another recovery worker already completed it.
                    continue
                try:
                    root.stat()
                except FileNotFoundError:
                    path.unlink(missing_ok=True)
                    dropped += 1
                    continue
                manager.project_root(root.name)
                _finalize_index_journal(root, path)
                repaired += 1
        except (WorkspaceError, OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
            failed.append(path.name)
            _log.warning("提交暂存区收尾等待重试（%s）：%s", path.name, exc)
    return {"repaired": repaired, "dropped": dropped, "failed": failed}


def clear_deleted_job_finalizations(job_id: str) -> None:
    """Discard only finalization records belonging to a Job whose project has been deleted."""
    directory = _intents_dir().parent / "index-finalizations"
    for path in directory.glob("*.json") if directory.is_dir() else []:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("rule_change_job") == job_id:
            path.unlink(missing_ok=True)


def _wait_index_unlocked(root: Path) -> None:
    """提交前确认真实索引没被别的 git 操作占着：提交后要把索引对齐到新 HEAD，对不齐时 agent 下一次
    提交会把旧内容带回去，所以宁可不提交。锁超龄（没有 git 进程会持锁这么久）当残留删掉。"""
    lock = Path(root) / ".git" / "index.lock"
    for _attempt in range(_INDEX_LOCK_RETRIES):
        try:
            age = time.time() - lock.stat().st_mtime
        except OSError:
            return
        if age > STALE_GIT_LOCK_SECONDS and not lock.is_symlink():
            lock.unlink(missing_ok=True)
            _log.warning("提交前删除残留的 git 索引锁（已存在 %d 秒）：%s", int(age), lock)
            return
        time.sleep(_INDEX_LOCK_WAIT_SECONDS)
    raise WorkspaceError("git 索引正被其他 git 操作占用（index.lock），请稍后重试", 500)


def commit_paths(root: Path, paths: Iterable[str], message: str, values: dict[str, str],
                 expected_head: str | None = None) -> tuple[str, str, list[str]]:
    """只提交 paths 范围内的改动（含新增、删除）；没有改动返回 ("", HEAD, [])。

    返回 (新提交, 原 HEAD, 实际提交的路径)。调用方持项目锁。expected_head 给定且 HEAD 已移动时
    抛 409 head_moved（契约 2.4），不给定时基于新 HEAD 重做。
    """
    root = Path(root)
    paths = list(paths)
    previous = _head(root)
    if not paths:
        # 没有登记路径就是没有改动：空路径交给 git status 等于「全仓」，会把别人没提交的文件扫进来
        return "", previous, []
    changed = _changed_paths(root, paths)
    if not changed:
        return "", previous, []
    if expected_head and previous != expected_head:
        raise WorkspaceError("有新的版本，请刷新后重试", 409, "head_moved", {"head": previous})
    _wait_index_unlocked(root)
    text = format_message(message, values)
    for _attempt in range(_CAS_RETRIES):
        with tempfile.TemporaryDirectory(prefix="onto-tx-") as scratch:
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
            if previous:
                _git(root, "read-tree", previous, env=env)
            pathspec = Path(scratch) / "paths"
            pathspec.write_bytes(b"\0".join(path.encode("utf-8") for path in changed))
            _git(root, "--literal-pathspecs", "add", "-A", "--pathspec-from-file", str(pathspec),
                 "--pathspec-file-nul", env=env)
            tree = _git(root, "write-tree", env=env).strip()
            message_file = Path(scratch) / "message"
            message_file.write_text(text, encoding="utf-8")
            parents = ("-p", previous) if previous else ()
            commit = _git(root, "commit-tree", tree, *parents, "-F", str(message_file)).strip()
        journal = _index_finalization_path(root, commit)
        _write_intent(journal, {
            "root": str(root.resolve()), "paths": changed, "commit": commit,
            "index_before": _index_entries(root, changed),
            "rule_change_job": values.get("MCP-Rule-Change-Job"),
        })
        args = ("update-ref", "-m", text.splitlines()[0][:200], "HEAD", commit)
        if previous:
            args += (previous,)
        try:
            result = _run_git(root, args)
        except (WorkspaceError, OSError, subprocess.TimeoutExpired) as exc:
            try:
                current = _head(root)
                visible = current == commit
                if not visible and current:
                    verification = _run_git(root, ("merge-base", "--is-ancestor", commit, current))
                    if verification.returncode == 0:
                        visible = True
                    elif verification.returncode == 1:
                        visible = False
                    else:
                        raise WorkspaceError(
                            f"git merge-base 失败: {verification.stderr.strip()}", 500
                        )
            except (WorkspaceError, OSError, subprocess.TimeoutExpired) as verify_exc:
                raise WorkspaceError(
                    "Git 提交结果暂时无法确认，请等待恢复任务核对",
                    503, "git_commit_uncertain", {"commit": commit},
                ) from verify_exc
            if not visible:
                journal.unlink(missing_ok=True)
                raise exc
            result = None
        if result is None or result.returncode == 0:
            try:
                _sync_real_index(root, changed, commit)
            except Exception:  # noqa: BLE001 - retry durable finalization, never roll back a published commit
                try:
                    finalize_commit_index(root, commit)
                except Exception as exc:  # noqa: BLE001 - keep journal and intent for recovery
                    raise WorkspaceError(
                        "Git 已提交，正在等待暂存区收尾", 503, "git_commit_uncertain", {"commit": commit},
                    ) from exc
            return commit, previous, changed
        journal.unlink(missing_ok=True)
        # agent 在中间提交了：基于新 HEAD 重做（本次路径的内容取自工作区，不受影响）
        current = _head(root)
        if expected_head or current == previous:
            raise WorkspaceError(f"git update-ref 失败: {result.stderr.strip()}", 500)
        previous = current
    raise WorkspaceError("保存期间版本反复变化，请稍后重试", 409, "head_moved", {"head": _head(root)})


# ---------------------------------------------------------------------------
# 写入意图（崩溃恢复，详设 8.3 措施 2）
# ---------------------------------------------------------------------------


def _intents_dir() -> Path:
    return Path(config.DATA_DIR) / "writepath" / "intents"


def _intent_path(project_id: str, tx_id: str) -> Path:
    return _intents_dir() / f"{project_id}--{tx_id}.json"


def _write_intent(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _expected_state(path: Path) -> dict:
    if not path.is_file() or path.is_symlink():
        return {"kind": "absent"}
    return {"kind": "file", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _snapshot_data(snapshot: tuple[bool, bytes], include_content: bool) -> dict:
    existed, content = snapshot
    if not existed:
        return {"kind": "absent"}
    result = {"kind": "file", "sha256": hashlib.sha256(content).hexdigest()}
    if include_content:
        result["content"] = base64.b64encode(content).decode("ascii")
    return result


def _snapshot_fact(snapshot: dict) -> dict:
    return {key: snapshot[key] for key in ("kind", "sha256") if key in snapshot}


def _restore_persisted_snapshot(manager, root: Path, rel: str, snapshot: dict) -> None:
    target = root / rel
    if snapshot.get("kind") == "absent":
        target.unlink(missing_ok=True)
        return
    content = base64.b64decode(snapshot["content"], validate=True)
    if hashlib.sha256(content).hexdigest() != snapshot.get("sha256"):
        raise ValueError("写入意图的前镜像摘要不匹配")
    manager._atomic_write(target, content)


def _rollback_owned_changes(manager, root: Path, data: dict) -> dict:
    """Undo only content that is still provably this transaction's output.

    Content equal to the before image means the write never happened. A third state is a newer draft and is
    deliberately preserved. Old intents without before images are never allowed to overwrite the worktree.
    """
    expected = data.get("expected") if isinstance(data.get("expected"), dict) else {}
    before = data.get("before") if isinstance(data.get("before"), dict) else {}
    restored, unchanged, conflicts = [], [], []
    base = data.get("base_head")
    head = _head(root)
    # Equal bytes do not confer ownership: a later independent commit may have accepted this write.
    accepted = set(filter(None, _git(
        root, "log", "--format=", "--name-only", "-z", f"{base}..{head}", "--", *expected,
    ).split("\0"))) if base and head != base and expected else set()
    accepted = {rel.strip("\n") for rel in accepted}
    for rel in dict.fromkeys(data.get("paths") or []):
        current = _expected_state(root / rel)
        target = expected.get(rel)
        previous = before.get(rel)
        if not isinstance(target, dict) or not isinstance(previous, dict):
            conflicts.append(rel)
            continue
        if rel in accepted or not base:
            conflicts.append(rel)
        elif current == _snapshot_fact(previous):
            unchanged.append(rel)
        elif current == target:
            _restore_persisted_snapshot(manager, root, rel, previous)
            restored.append(rel)
        else:
            conflicts.append(rel)
    return {"restored": restored, "unchanged": unchanged, "conflicts": conflicts}


def _derived_index_paths(manager, paths: Iterable[str]) -> list[str]:
    touched = {rel.rpartition("/")[0] for rel in paths} | set(paths)
    return [f"{rel}/index.md" for rel, _title in getattr(manager, "INDEX_DIRS", ()) if rel in touched]


def _refresh_rollback_derivatives(manager, root: Path, data: dict, rollback: dict) -> list[str]:
    """Rebuild generated files from the final content left by a Rule Job rollback."""
    refresh = getattr(manager, "refresh_indexes_for", None)
    if refresh is None:
        return []
    # expected contains the source paths written by the Job. Derived index paths are appended later to
    # paths, after refresh_indexes_for has already changed them, so they deliberately are not ownership
    # evidence. Regenerate them from the retained/restored source state instead of restoring stale bytes.
    expected = data.get("expected") if isinstance(data.get("expected"), dict) else {}
    sources = [rel for rel in expected if not rel.endswith("/index.md")]
    candidates = _derived_index_paths(manager, sources)
    # An index restored to this Job's before image is already consistent in the single-Job case. If another
    # Job changed the shared index, ownership rollback reports a conflict; regenerate from the final Rule set
    # so both the other Job's entry and this Job's rollback are represented.
    conflicts = set(rollback.get("conflicts") or [])
    if candidates and not conflicts.intersection([*sources, *candidates]):
        return []
    return list(refresh(root, sources)) if sources else []


def _prepare_recovery_derivatives(manager, root: Path, path: Path, data: dict, paths: list[str]) -> list[str]:
    """Persist before/after ownership facts around generated-index refresh, including exceptional exits."""
    candidates = _derived_index_paths(manager, paths)
    if not candidates:
        return []
    before = data.setdefault("before", {})
    for rel in candidates:
        if rel not in before:
            before[rel] = _snapshot_data(manager._snapshot(root / rel), bool(data.get("rule_change_job")))
        if rel not in paths:
            paths.append(rel)
    data["paths"] = paths
    _write_intent(path, data)
    try:
        refresh = getattr(manager, "refresh_indexes_for", None)
        return list(refresh(root, paths)) if refresh else []
    finally:
        expected = data.setdefault("expected", {})
        for rel in candidates:
            expected[rel] = _expected_state(root / rel)
        _write_intent(path, data)


def _intent_state_matches(root: Path, data: dict) -> bool:
    expected = data.get("expected")
    if not isinstance(expected, dict):
        return not data.get("rule_change_job")
    for rel, fact in expected.items():
        target = root / rel
        if not isinstance(fact, dict) or fact.get("kind") not in ("file", "absent"):
            return False
        if fact["kind"] == "absent":
            if target.exists() or target.is_symlink():
                return False
        elif _expected_state(target) != fact:
            return False
    return bool(expected) or not data.get("rule_change_job")


def _recover_intent(manager, path: Path, data: dict, *, timeout: float | None = None,
                    authorize: Callable[[], object] | None = None,
                    validate: Callable[[dict], object] | None = None) -> dict:
    """Recover one already parsed intent and remove it only after a conclusive outcome."""
    project_id = str(data["project_id"])
    root = manager.project_root(project_id)
    if data.get("rollback"):
        with manager._project_lock(project_id, timeout=timeout):
            _restore_from_head(root, data.get("paths") or [])
        path.unlink(missing_ok=True)
        return {"status": "dropped", "project_id": project_id}
    with manager._project_lock(project_id, timeout=timeout):
        if not data.get("rule_change_job"):
            _finalize_pending_indexes(root)
        if authorize:
            authorize()
        if data.get("rule_change_job") and not _intent_state_matches(root, data):
            rollback = _rollback_owned_changes(manager, root, data)
            _refresh_rollback_derivatives(manager, root, data, rollback)
            path.unlink(missing_ok=True)
            return {
                "status": "dropped", "project_id": project_id, "reason": "incomplete_write",
                "rollback": rollback,
            }
        origin = Origin(
            data.get("source") or "web", data.get("author") or "",
            rule_change_job=data.get("rule_change_job") or None,
        )
        if data.get("rule_change_job"):
            from .scope import ScopeGuard

            sources = [rel for rel in data.get("expected", {}) if not rel.endswith("/index.md")]
            ScopeGuard(manager, project_id, origin).check(sources)
            if validate:
                validate(data)
        paths = list(dict.fromkeys(data.get("paths") or []))
        for rel in _prepare_recovery_derivatives(manager, root, path, data, paths):
            if rel not in paths:
                paths.append(rel)
        # If a previous recovery crashed after refreshing an index but before updating this intent,
        # refresh_indexes_for reports no new change on the next run. Always retain the affected index path.
        touched = {rel.rpartition("/")[0] for rel in paths} | set(paths)
        for rel, _title in getattr(manager, "INDEX_DIRS", ()):
            index = f"{rel}/index.md"
            if rel in touched and (root / index).is_file() and index not in paths:
                paths.append(index)
        # The derived files are part of the same durable intent if recovery itself is interrupted.
        if paths != data.get("paths"):
            data["paths"] = paths
            _write_intent(path, data)
        if authorize:
            authorize()
        values = trailers(origin, root)
        commit, _previous, changed = commit_paths(
            root, paths, f"recover: 补提交中断的写入（{data.get('summary') or origin.source}）", values,
        )
    path.unlink(missing_ok=True)
    if not commit:
        return {"status": "dropped", "project_id": project_id}
    return {
        "status": "committed", "project_id": project_id, "commit": commit, "paths": changed[:10],
        "expected": data.get("expected") or {},
    }


def recover_rule_change_intent(manager, project_id: str, job_id: str, *, timeout: float | None = None,
                               authorize: Callable[[], object] | None = None,
                               validate: Callable[[dict], object] | None = None) -> dict:
    """Recover only durable write intents owned by one asynchronous Rule change Job.

    The caller holds the Job execution lock, so a matching intent cannot belong to a live execution of the
    same Job. Intents for every other Job and project are deliberately left untouched.
    """
    directory = _intents_dir()
    found, committed, dropped, failed, errors = 0, [], 0, [], []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(data.get("project_id") or "") != project_id or data.get("rule_change_job") != job_id:
            continue
        found += 1
        try:
            outcome = _recover_intent(manager, path, data, timeout=timeout, authorize=authorize, validate=validate)
            if outcome["status"] == "committed":
                committed.append(outcome)
            else:
                dropped += 1
        except Exception as exc:  # noqa: BLE001 - leave the intent for the next bounded recovery attempt
            failed.append(str(exc))
            errors.append({"code": getattr(exc, "code", "RECOVERY_UNAVAILABLE"), "message": str(exc)})
            _log.warning("补提交规则修改任务的中断写入失败（%s/%s）：%s", project_id, job_id, exc)
    status = "failed" if failed else "committed" if committed else "dropped" if found else "absent"
    return {"status": status, "found": found, "committed": committed, "dropped": dropped,
            "failed": failed, "errors": errors}


def discard_rule_change_intent(manager, project_id: str, job_id: str, *, timeout: float | None = None) -> bool:
    """Undo only this Job's still-identifiable writes and remove its intents."""
    directory = _intents_dir()
    matched = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(data.get("project_id") or "") == project_id and data.get("rule_change_job") == job_id:
            matched.append((path, data))
    if not matched:
        return False
    with manager._project_lock(project_id, timeout=timeout):
        root = manager.project_root(project_id)
        for path, data in matched:
            rollback = _rollback_owned_changes(manager, root, data)
            _refresh_rollback_derivatives(manager, root, data, rollback)
            path.unlink(missing_ok=True)
    return True


def clear_rule_change_intents(manager, project_id: str, job_id: str) -> int:
    """Forget already committed intents without touching project content."""
    removed = 0
    directory = _intents_dir()
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(data.get("project_id") or "") == project_id and data.get("rule_change_job") == job_id:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def recover_intents(manager) -> dict:
    """启动时（会话开始之前）处理上次停机留下的写入意图：已落盘没提交的补提交，其余丢弃。

    返回启动自检报告的一项（O-35）。
    """
    finalizations = recover_index_finalizations(manager)
    directory = _intents_dir()
    recovered, dropped, failed = [], 0, []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            project_id = str(data["project_id"])
            manager.project_root(project_id)
        except Exception:
            path.unlink(missing_ok=True)
            dropped += 1
            continue
        if data.get("rule_change_job"):
            # Rule Job recovery needs its durable Token identity, bounded lock and Job receipt reconciliation.
            # Leave it for change_jobs.recover instead of committing through this generic startup path.
            continue
        try:
            outcome = _recover_intent(manager, path, data)
            if outcome["status"] == "committed":
                recovered.append({key: outcome[key] for key in ("project_id", "commit", "paths")})
            else:
                dropped += 1
        except Exception as exc:
            failed.append(project_id)
            _log.warning("补提交中断的写入失败（%s）：%s", project_id, exc)
            continue
    if failed or finalizations["failed"]:
        result, tone = "failed", "warn"
    elif recovered:
        result, tone = "committed", "fix"
    else:
        result, tone = "ok", "ok"
    detail = (
        f"补提交 {len(recovered)} 次中断的写入" if recovered else "没有中断的写入"
    ) + (f"；{len(failed)} 个项目处理失败" if failed else "")
    if finalizations["repaired"] or finalizations["failed"]:
        detail += f"；暂存区收尾 {finalizations['repaired']} 条，待重试 {len(finalizations['failed'])} 条"
    return {
        "id": "write_intents", "title": "中断的写入", "detail": detail, "result": result, "tone": tone,
        "projects": recovered, "failed": failed, "index_finalizations": finalizations,
    }


def _restore_from_head(root: Path, paths: list[str]) -> None:
    """这些路径回到 HEAD 的样子：HEAD 里有的取回来，没有的删掉。已经提交了的（崩在提交之后）就是原样。"""
    root = Path(root)
    keep, gone = [], []
    for rel in paths:
        exists = _run_git(root, ("--literal-pathspecs", "cat-file", "-e", f"HEAD:{rel}")).returncode == 0
        (keep if exists else gone).append(rel)
    if keep:
        _git(root, "--literal-pathspecs", "checkout", "HEAD", "--", *keep)
    for rel in gone:
        target = root / rel
        if target.is_file() or target.is_symlink():
            target.unlink()
    if gone:
        _run_git(root, ("--literal-pathspecs", "reset", "-q", "HEAD", "--", *gone))


# ---------------------------------------------------------------------------
# 提交目标（扩展点）
# ---------------------------------------------------------------------------


class ChangeTarget(Protocol):
    """事务写到哪：P1 是主线；P2 的变更集副本实现同一接口（root 指向副本，提交进变更集分支）。"""

    kind: str
    root: Path

    def head(self) -> str: ...

    def commit(self, paths: list[str], message: str, values: dict[str, str],
               expected_head: str | None) -> tuple[str, str, list[str]]: ...


@dataclass
class MainlineTarget:
    root: Path
    kind: str = "mainline"

    def head(self) -> str:
        return _head(self.root)

    def commit(self, paths, message, values, expected_head=None):
        return commit_paths(self.root, paths, message, values, expected_head)


# ---------------------------------------------------------------------------
# 事务
# ---------------------------------------------------------------------------


@dataclass
class TxResult:
    commit: str
    previous: str
    paths: list[str] = field(default_factory=list)
    # 插件声明的提交门禁没过的问题（只提示，F3b）
    findings: list[dict] = field(default_factory=list)


class ChangeTx:
    """with ChangeTx(manager, project_id, Origin("web", "alice")) as tx: tx.write(...); tx.commit("web: 保存 X")

    事务内的文件操作都经 tx，出错（含提交失败）时恢复到写入前；commit 之后的异常不回滚已提交的内容。
    """

    def __init__(self, manager, project_id: str, origin: Origin, *, summary: str = "",
                 target: ChangeTarget | None = None, expected_head: str | None = None,
                 rollback_on_crash: bool = False, dependency_update: str | None = None):
        self.manager = manager
        self.project_id = project_id
        self.origin = origin
        self.summary = summary
        self._target = target
        self.target: ChangeTarget | None = None  # 进入事务时定下：传入的目标或主线
        self.expected_head = expected_head
        # 整批写入（一轮的合入）：崩溃后启动恢复整批回滚，而不是把已落盘的部分补提交
        self.rollback_on_crash = rollback_on_crash
        # Only the platform's final dependency switch passes a committing batch.
        self.dependency_update = dependency_update
        self.root: Path | None = None
        self.base_head = ""
        self.result: TxResult | None = None
        self._paths: list[str] = []
        self._snapshots: dict[str, tuple[bool, bytes]] = {}
        self._before: dict[str, dict] = {}
        self._expected: dict[str, dict] = {}
        self._lock = None
        self._scope = None
        self._intent: Path | None = None
        self._tx_id = f"{int(time.time() * 1000)}-{os.getpid()}-{id(self) & 0xFFFF:x}"

    # ---- 生命周期 ----

    def __enter__(self) -> "ChangeTx":
        self._lock = self.manager._project_lock(self.project_id)
        self._lock.__enter__()
        try:
            self.root = self.manager.project_root(self.project_id)
            self.target = self._target or MainlineTarget(self.root)
            self.base_head = self.target.head()
            from .scope import ScopeGuard

            self._scope = ScopeGuard(self.manager, self.project_id, self.origin)
        except BaseException:
            self._lock.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        uncertain = isinstance(exc, WorkspaceError) and exc.code == "git_commit_uncertain"
        try:
            if exc_type is not None and self.result is None and not uncertain:
                self._rollback()
        finally:
            if self._intent is not None and not uncertain:
                self._intent.unlink(missing_ok=True)
            self._lock.__exit__(exc_type, exc, tb)
        return False

    # ---- 路径与校验 ----

    def resolve(self, rel_path: str) -> tuple[Path, str]:
        target = self.manager._resolve_inside(self.root, rel_path)
        rel = target.relative_to(self.root.resolve()).as_posix()
        # git 自己的目录一律不经写入事务改（审查第 1 条）：.git/config 的 fsmonitor、hooks 会在后端主机上执行命令
        if rel == ".git" or rel.startswith(".git/"):
            raise WorkspaceError("该路径不允许写入", 403, "path_forbidden", {"path": rel_path})
        return target, rel

    def check_revision(self, rel_path: str, base_revision: str, details: Callable[[], dict] | None = None) -> None:
        """base_revision 为空不检查（新建或明确覆盖，契约 1.7）；文件不存在也不检查。"""
        if not base_revision:
            return
        target, rel = self.resolve(rel_path)
        if not target.is_file():
            return
        current = _content_revision(target.read_bytes())
        if current != base_revision:
            raise WorkspaceError(
                "文件已被他人或助手修改，请刷新对比后再保存", 409, "revision_conflict",
                {"target": rel, "expected": base_revision, "actual": current, **(details() if details else {})},
            )

    def _record_intent(self) -> None:
        data = {
            "project_id": self.project_id, "tx": self._tx_id, "source": self.origin.source,
            "author": self.origin.author, "summary": self.summary, "base_head": self.base_head,
            "paths": list(self._paths), "started_at": time.time(),
            **({"before": dict(self._before)} if self._before else {}),
            **({"expected": dict(self._expected)} if self._expected else {}),
            **({"rule_change_job": self.origin.rule_change_job} if self.origin.rule_change_job else {}),
            **({"rollback": True, "changeset": self.origin.changeset} if self.rollback_on_crash else {}),
        }
        if self._intent is None:
            self._intent = _intent_path(self.project_id, self._tx_id)
        _write_intent(self._intent, data)

    def _check_scope(self, rel: str) -> None:
        """写入范围只读（方案 C10）：落在助手的写入范围里就 423，什么都还没写。"""
        if self._scope is not None and rel not in self._paths:
            self._scope.check([rel])
        from ...services.dependencies.integration import require_unpaused

        require_unpaused(self.manager, self.project_id, completing=self.dependency_update)

    def _remember(self, rel: str, path: Path, expected: dict | None = None) -> None:
        self._check_scope(rel)
        if rel not in self._snapshots:
            self._snapshots[rel] = self.manager._snapshot(path) if not path.is_symlink() else (False, b"")
            self._before[rel] = _snapshot_data(self._snapshots[rel], bool(self.origin.rule_change_job))
        if rel not in self._paths:
            self._paths.append(rel)
        if expected is not None:
            self._expected[rel] = expected
        self._record_intent()

    # ---- 文件操作 ----

    def write(self, rel_path: str, data: bytes | str) -> str:
        """原子写入；返回仓库相对路径。"""
        target, rel = self.resolve(rel_path)
        payload = data.encode("utf-8") if isinstance(data, str) else data
        self._remember(rel, target, {"kind": "file", "sha256": hashlib.sha256(payload).hexdigest()})
        self.manager._atomic_write(target, payload)
        return rel

    def remove(self, rel_path: str) -> str:
        target, rel = self.resolve(rel_path)
        self._remember(rel, target, {"kind": "absent"})
        if target.is_file() or target.is_symlink():
            target.unlink()
        return rel

    def touch(self, *rel_paths: str, snapshot: bool = True) -> None:
        """登记将由脚本或助手函数改动的路径（目录也可以）：先记快照（目录不记），提交时一并带上。"""
        for rel_path in rel_paths:
            target, rel = self.resolve(rel_path)
            if snapshot and (target.is_file() or not target.exists()):
                self._remember(rel, target)
            elif rel not in self._paths:
                self._check_scope(rel)
                self._paths.append(rel)
                self._record_intent()

    def touch_tracked(self, *rel_paths: str) -> None:
        """登记 git 里的路径本身（版本回退）：不跟随符号链接，只校验所在目录不越界；普通文件记快照。

        touch 会解析链接：之后才有的、指向项目外的链接会被当成越界，删不掉。"""
        base = self.root.resolve()
        for rel in rel_paths:
            path = self.root / rel
            if rel == ".git" or rel.startswith(".git/") or not path.parent.resolve().is_relative_to(base):
                raise WorkspaceError("该路径不允许写入", 403, "path_forbidden", {"path": rel})
            if path.is_symlink() or path.is_dir():
                if rel not in self._paths:
                    self._check_scope(rel)
                    self._paths.append(rel)
                    self._record_intent()
            else:
                self._remember(rel, path)

    def keep(self) -> None:
        """不提交、也不回滚：文件留在盘上，由调用方随后在另一个事务里合成一个提交。"""
        self.result = TxResult("", self.base_head, [])

    @property
    def paths(self) -> list[str]:
        return list(self._paths)

    # ---- 派生文件与提交 ----

    def _derive(self) -> None:
        """派生文件跟着改动刷新并进同一个提交（C6）：脚本描述符、被改动目录的 index.md。"""
        self._sync_script_descriptors()
        refresh = getattr(self.manager, "refresh_indexes_for", None)
        if refresh is None:
            return
        candidates = _derived_index_paths(self.manager, self._paths)
        for rel in candidates:
            target, normalized = self.resolve(rel)
            self._remember(normalized, target)
        for rel in refresh(self.root, self._paths):
            if rel not in self._paths:
                self._paths.append(rel)
        for rel in candidates:
            self._expected[rel] = _expected_state(self.root / rel)
        if self._intent is not None:
            self._record_intent()  # 派生文件也记进意图：崩溃回滚时一起回到主线

    def _sync_script_descriptors(self) -> None:
        """改了 ontology/scripts/*.py 时同名描述符跟着刷新、进同一个提交。

        描述符实现取本项目锁定版本的契约库（方案 A16）：和 agent 在工作区里跑的是同一份。
        """
        scripts = [Path(rel) for rel in self._paths if _is_workspace_script(Path(rel))]
        if not scripts:
            return
        from ...services.packs import contracts

        script_descriptor = contracts.module_for(self.root, "script_descriptor")
        for script in scripts:
            self.touch(script.with_suffix(".md").as_posix())
        script_descriptor.sync_workspace_descriptors(self.root / "ontology")

    def commit(self, message: str) -> TxResult:
        if self.result is not None:
            return self.result
        from ...governance import telemetry

        from ...services.dependencies.integration import before_commit

        before_commit(self)
        self._derive()
        if (self.root / ".onto/deps.lock").exists():
            before_commit(self, record=False)
        # 包声明的提交门禁只提示（F3b：建模过程中检查不拦，发布时由发布门禁链拦），问题随结果交给调用方
        errors = _gate_errors(self.manager, self.project_id, self.root, list(self._paths), self.origin)
        values = trailers(self.origin, self.root)
        with telemetry.span("commit", "commit", source=self.origin.source, target=self.target.kind,
                            paths=len(self._paths)):
            commit, previous, changed = self.target.commit(self._paths, message, values, self.expected_head)
        self.result = TxResult(commit, previous, changed, errors[:50])
        if commit:
            telemetry.count("onto_commits_total", source=self.origin.source, target=self.target.kind)
            events.publish(events.WorkspaceChanged(
                project_id=self.project_id, commit=commit, previous=previous, source=self.origin.source,
                author=self.origin.author, paths=tuple(changed), target=self.target.kind,
                changeset=self.origin.changeset, trace_id=_context.get("trace_id") or None,
            ))
        return self.result

    def _rollback(self) -> None:
        for rel, snapshot in reversed(list(self._snapshots.items())):
            try:
                self.manager._restore_snapshot(self.root / rel, snapshot)
            except OSError:
                _log.warning("写入失败后恢复 %s 失败", rel)


def commit_compat(root: Path, paths: list[str], message: str) -> str:
    """旧入口 `_commit_paths` 的实现：调用方已持锁、已写好文件，只按说明前缀补来源 trailer 再提交。"""
    origin = origin_from_message(message, _author_from_message(message))
    commit, _previous, _changed = commit_paths(root, paths, message, trailers(origin, Path(root)))
    if commit:
        events.publish(events.WorkspaceChanged(
            project_id=Path(root).name, commit=commit, previous=_previous, source=origin.source,
            author=origin.author, paths=tuple(_changed), trace_id=_context.get("trace_id") or None,
        ))
    return commit


def _author_from_message(message: str) -> str:
    head = (message or "").splitlines()[0] if message else ""
    marker = " by "
    return head.rsplit(marker, 1)[1].strip() if marker in head else ""
