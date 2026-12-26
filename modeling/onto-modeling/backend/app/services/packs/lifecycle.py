"""私有包清理与发布：与项目锁文件写入串行，旧内容归档而不公开。"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

_LOCK = threading.RLock()
_HELD = threading.local()


def serialized(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with transaction(self.repository):
            return method(self, *args, **kwargs)
    return guarded


@contextmanager
def transaction(repository):
    """项目锁在外、包生命周期锁在内；扫描引用时不反向获取项目锁。"""
    key = str(repository.root.resolve())
    with _LOCK:
        held = getattr(_HELD, "keys", set())
        if key in held:
            yield
            return
        repository.root.mkdir(parents=True, exist_ok=True)
        with (repository.root / ".lifecycle.lock").open("a+b") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            _HELD.keys = held | {key}
            try:
                yield
            finally:
                _HELD.keys = held
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def snapshot(repository, name: str) -> dict | None:
    from .manifest import NAME_RE

    if not NAME_RE.fullmatch(name or ""):
        return None
    owner = repository.owner(name)
    if not owner:
        return None
    versions = repository.versions(name)
    content = [repository.channel_entry(name),
               [(version, repository.digest(name, version)) for version in versions]]
    revision = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    return {"name": name, "owner": owner, "versions": versions, "revision": revision}


def _directories(parent: Path) -> Iterator[Path]:
    try:
        entries = os.scandir(parent)
    except FileNotFoundError:
        return
    with entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                yield Path(entry.path)


def _reference_roots(data: Path) -> Iterator[Path]:
    """按工作区布局定位锁文件和版本库，不递归进入项目资料和 Git 对象目录。"""
    yield from _directories(data / "workspaces")
    yield from _directories(data / "trash")
    for project in _directories(data / "changesets"):
        # changesets/<项目>/assistant 及修复副本时保留的 assistant.broken-*。
        yield from _directories(project)


def _references(repository, name: str) -> bool:
    """包括停用、归档、回收站与历史锁；扫描失败时不允许清理。"""
    from .lockfile import LOCK_REL, read
    from .repository import RepositoryError

    try:
        git = shutil.which("git")
        if git is None:
            raise OSError("Git unavailable")
        # 先核对所有当前锁，命中时无需为历史检查启动 Git。
        git_roots = []
        for root in _reference_roots(repository.root.parent):
            path = root / LOCK_REL
            if path.parent.is_symlink() or path.is_symlink():
                raise ValueError("symlink")
            lock = read(root)
            if lock and lock.get(name):
                return True
            gitdir = root / ".git"
            if gitdir.is_symlink():
                raise ValueError("symlink")
            if gitdir.exists():  # 助手 worktree 的 .git 是文件
                git_roots.append(root)
        pattern = '"name"[[:space:]]*:[[:space:]]*"' + re.escape(name) + '"'
        for root in git_roots:
            result = subprocess.run(  # NOSONAR(S4721) 固定只读命令，包名已校验，不经 shell。
                [git, "log", "--all", "--format=%H", "--max-count=1", "-G", pattern, "--", LOCK_REL],
                cwd=root, capture_output=True, text=True, timeout=30, check=True,
            )
            # 历史上出现过也保留，避免回滚项目后找不到旧包。
            if result.stdout.strip():
                return True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise RepositoryError("pack_reference_unavailable", "无法完整核对项目引用，暂不能清理私有包", 409) from exc
    return False


@contextmanager
def archive_private(repository, name: str, expected: str, *, by: str):
    """调用方持 transaction；校验确认版本，归档后失败则恢复，成功才释放包名。"""
    from .repository import RepositoryError, _atomic_write_json

    current = snapshot(repository, name)
    if not current or current["revision"] != expected:
        raise RepositoryError("pack_revision_conflict", "私有包已变化，请刷新后重新确认", 409)
    if _references(repository, name):
        raise RepositoryError("pack_in_use", "项目或项目历史仍引用这个私有包，不能清理或接管", 409)
    source = repository.root / name
    if source.is_symlink() or not source.is_dir():
        raise RepositoryError("pack_unavailable", "私有包目录不可用", 409)
    archive_root = repository.root / ".private-archive"
    archive_root.mkdir(exist_ok=True, mode=0o700)
    archive = archive_root / uuid.uuid4().hex
    archive.mkdir(parents=True, mode=0o700)
    channels = repository.channels()
    _atomic_write_json(archive / "record.json", {**current, "by": by, "channel": channels.get(name)})
    os.rename(source, archive / name)
    repository._manifests.clear()
    try:
        updated = dict(channels)
        # 在发布完成前保留私有标记；进程中断也不能把半成品公开。
        updated[name] = {"owner": by}
        _atomic_write_json(repository._channels_path(), updated)
        yield archive
    except BaseException:
        # 发布失败生成的新版本也保留在归档里，恢复原私有命名空间。
        if source.exists():
            os.rename(source, archive / "failed-publication")
        os.rename(archive / name, source)
        _atomic_write_json(repository._channels_path(), channels)
        repository._manifests.clear()
        raise


def list_private(repository, *, owner: str | None = None) -> list[dict]:
    with transaction(repository):
        items = []
        names = sorted(repository.channels()) if owner is None else repository.private_names(owner)
        for name in names:
            current = snapshot(repository, name)
            if current and current["versions"]:
                items.append(current)
        return items


def cleanup(repository, name: str, revision: str, *, by: str, administrator: bool = False) -> dict:
    """administrator 仅由已完成管理员鉴权的入口设置，不能来自请求参数。"""
    from .repository import RepositoryError, _atomic_write_json

    with transaction(repository):
        owner = repository.owner(name)
        if not owner or (owner != by and not administrator):
            raise RepositoryError("pack_not_found", "私有包不存在", 404)
        with archive_private(repository, name, revision, by=by):
            channels = repository.channels()
            channels.pop(name, None)
            _atomic_write_json(repository._channels_path(), channels)
            return {"name": name, "owner": owner, "state": "removed"}
