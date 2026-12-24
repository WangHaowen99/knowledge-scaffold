"""项目文件边界。独立执行包装器也加载本模块，只依赖标准库。"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

SCOPE_ENV = "ONTO_AGENT_WORKSPACE"
SCOPE_NOTE = "仅使用当前项目资料和已装配的通用规范；禁止枚举、读取或引用其他项目。缺少资料时说明缺口，子任务必须继承本限制。"
DENIED = "项目文件范围限制：只能访问当前项目与已装配的通用规范。"


@dataclass(frozen=True)
class ProjectScope:
    root: Path
    data: Path
    project: str

    @classmethod
    def for_root(cls, cwd: Path) -> ProjectScope | None:
        root = Path(cwd).absolute()
        if root.parent.name == "workspaces":
            return cls(root, root.parent.parent, root.name)
        if root.name == "assistant" and root.parent.parent.name == "changesets":
            return cls(root, root.parent.parent.parent, root.parent.name)
        return None

    def roots(self) -> tuple[list[Path], list[Path]]:
        main = self.data / "workspaces" / self.project
        writable = [self.root, self.data / "jiuwen" / self.project]
        readable = [self.data / "githooks"]
        if main != self.root:
            writable.append(main / ".git")
            readable.append(main / "resource")
        for path in writable + readable:
            if path.resolve() != self.data.resolve() / path.relative_to(self.data):
                raise PermissionError(DENIED)
        assembly = (self.root / ".claude").resolve()
        if assembly.parent in (self.data.resolve() / "assembled", self.data.resolve() / "plugin-dev"):
            readable.append(assembly)
        return writable, readable

    def runtime(self, env: dict[str, str], writable: list[Path], readable: list[Path]) -> None:
        private = self.data / "changesets" / self.project / ".runtime"
        if private.resolve() != self.data.resolve() / private.relative_to(self.data):
            raise PermissionError(DENIED)
        private.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = private / "tmp"
        config = private / ".claude"
        for folder in (config, temp, config / "projects"):
            if folder.is_symlink():
                raise PermissionError(DENIED)
            folder.mkdir(mode=0o700, exist_ok=True)
        trust = private / ".claude.json"
        try:
            with trust.open("x", encoding="utf-8") as handle:
                json.dump({"projects": {str(self.root): {"hasTrustDialogAccepted": True}}}, handle)
        except FileExistsError:
            pass
        shared = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        slug = re.sub(r"[^a-zA-Z0-9]", "-", str(self.root))
        for rel in (Path("settings.json"), Path("projects") / slug):
            source, dest = shared / rel, config / rel
            if source.exists() and source.resolve() == source.absolute():
                try:
                    dest.symlink_to(source)
                except FileExistsError:
                    pass
                (readable if rel.name == "settings.json" else writable).append(source)
        env.update(HOME=str(private), CLAUDE_CONFIG_DIR=str(config), TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp))
        writable.append(private)

    def allows(self, raw: str) -> bool:
        try:
            path = (self.root / Path(raw).expanduser()).resolve()
            writable, readable = self.roots()
            return any(path.is_relative_to(root.resolve()) for root in writable + readable)
        except (OSError, RuntimeError, ValueError):
            return False


_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_PATH_BENEATH, _VERSION, _NO_NEW_PRIVS = 1, 1, 38
_READ = (1 << 0) | (1 << 2) | (1 << 3)
_RIGHTS_V1 = (1 << 13) - 1
_REFER = 1 << 13
_TRUNCATE = 1 << 14
_FILE_BASE = (1 << 0) | (1 << 1) | (1 << 2)


def landlock_abi() -> int:
    """只查询当前进程可用的 Landlock ABI；不支持或查询失败时返回非正数。"""
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "aarch64", "riscv64"}:
        return 0
    return ctypes.CDLL(None).syscall(_CREATE_RULESET, None, 0, _VERSION)


def supports_landlock() -> bool:
    return landlock_abi() >= 1


def restrict(root: str, env: dict[str, str]) -> None:
    """在 exec 前安装 Landlock；命令、解释器及其所有后代继承同一边界。"""
    scope = ProjectScope.for_root(Path(root))
    if scope is None:
        raise PermissionError(DENIED)
    abi = landlock_abi()
    if abi < 1:
        raise PermissionError("项目文件隔离需要 Landlock ABI 1 或更高版本")
    libc = ctypes.CDLL(None, use_errno=True)

    def check(result: int) -> int:
        if result < 0:
            raise OSError(ctypes.get_errno(), "项目文件隔离不可用")
        return result

    rights = _RIGHTS_V1
    if abi >= 2:
        rights |= _REFER
    if abi >= 3:
        rights |= _TRUNCATE
    file_mask = _FILE_BASE | (rights & _TRUNCATE)
    ruleset = check(libc.syscall(_CREATE_RULESET, struct.pack("=Q", rights), 8, 0))

    def grant(path: Path, access: int) -> None:
        if not path.exists():
            return
        handle = os.open(path, os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW, mode=0o600)
        try:
            rule = struct.pack("=Qi", access if path.is_dir() else access & file_mask, handle)
            check(libc.syscall(_ADD_RULE, ruleset, _PATH_BENEATH, rule, 0))
        finally:
            os.close(handle)

    try:
        writable, readable = scope.roots()
        scope.runtime(env, writable, readable)
        for path in writable:
            grant(path, rights)
        for path in readable:
            grant(path, _READ)
        data = scope.data.resolve()
        runtime = [Path(item) for item in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/opt", "/app", "/etc", "/proc", "/sys")]
        runtime.extend([Path(__file__).resolve().parent, Path(sys.prefix)])
        for path in runtime + [Path("/dev")]:
            target = path.resolve()
            if target == Path("/") or data.is_relative_to(target) or target.is_relative_to(data):
                continue
            grant(target, _READ if path in runtime else rights)
        check(libc.prctl(_NO_NEW_PRIVS, 1, 0, 0, 0))
        check(libc.syscall(_RESTRICT_SELF, ruleset, 0))
    finally:
        os.close(ruleset)
