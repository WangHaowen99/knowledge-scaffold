"""Versioned package references and protected base paths; no network or workspace writes."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from ..workspace.errors import WorkspaceError

LOCK_PATH = ".onto/deps.lock"
BASE_PATH = ".onto/base"
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_DIGEST = re.compile(r"(?:sha256:)?([a-fA-F0-9]{64})\Z")
_REFERENCE_FIELDS = ("ontology_id", "release_id", "version", "digest")


def identifier(value: str, field: str = "identifier") -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value) or value in (".", ".."):
        raise WorkspaceError(f"依赖标识无效：{field}", 422, "invalid_dependency")
    return value


def dependency_name(value: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise WorkspaceError("依赖名无效", 422, "invalid_dependency")
    return value


def validate_reference(value: dict, *, require_pack: bool = False) -> dict:
    """Normalize Hub's bare SHA-256 into the lock's algorithm-qualified digest."""
    if not isinstance(value, dict):
        raise WorkspaceError("依赖引用必须是对象", 422, "invalid_dependency")
    result = {key: identifier(value.get(key), key) for key in _REFERENCE_FIELDS[:3]}
    digest = value.get("digest", value.get("package_digest"))
    match = _DIGEST.fullmatch(digest) if isinstance(digest, str) else None
    if match is None:
        raise WorkspaceError("依赖摘要无效", 422, "invalid_dependency")
    result["digest"] = "sha256:" + match.group(1).lower()
    if require_pack or "pack" in value:
        result["pack"] = dependency_name(value.get("pack"))
    if "source_project_id" in value:
        result["source_project_id"] = identifier(value["source_project_id"], "source_project_id")
    return result


def validate_lock(value: dict) -> dict:
    if not isinstance(value, dict) or value.get("format") != 1 or not isinstance(value.get("deps"), dict):
        raise WorkspaceError("依赖锁格式无效", 409, "dependency_state_invalid")
    if len(value["deps"]) > 1:
        raise WorkspaceError("当前版本只允许一个直接上游", 409, "dependency_state_invalid")
    return {"format": 1, "deps": {
        dependency_name(name): validate_reference(reference, require_pack=True)
        for name, reference in value["deps"].items()
    }}


def protected_path(root: Path, relative: str) -> Path:
    """Reject symlinks at every component, including ancestors of missing paths."""
    root = Path(root).resolve()
    invalid_type = not isinstance(relative, str)
    if invalid_type or any(character in relative for character in ("\\", ":", "\x00")):
        raise WorkspaceError("依赖路径无效", 422, "invalid_dependency_path")
    parts = PurePosixPath(relative).parts
    invalid_root = not parts or PurePosixPath(relative).is_absolute()
    if (invalid_root or str(PurePosixPath(relative)) != relative or any(part in ('.', '..') for part in parts)):
        raise WorkspaceError("依赖路径无效", 422, "invalid_dependency_path")
    current = root
    for part in parts:
        current /= part
        if current.is_symlink():
            raise WorkspaceError("依赖路径不能包含符号链接", 409, "dependency_state_invalid")
    if not current.resolve().is_relative_to(root):
        raise WorkspaceError("依赖路径越界", 422, "invalid_dependency_path")
    return current


def load_lock(root: Path) -> dict:
    path = protected_path(root, LOCK_PATH)
    if not path.exists():
        return {"format": 1, "deps": {}}
    try:
        return validate_lock(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise WorkspaceError("无法读取依赖锁", 409, "dependency_state_invalid") from exc


def dump_lock(deps: dict) -> str:
    """Return text for ChangeTx to save, so lock and ontology share one commit."""
    return json.dumps(validate_lock({"format": 1, "deps": deps}), ensure_ascii=False,
                      indent=2, sort_keys=True) + "\n"


def ontology_path(value: str) -> str:
    invalid_type = not isinstance(value, str)
    if invalid_type or any(character in value for character in ("\\", ":", "\x00")):
        raise WorkspaceError("本体文件路径无效", 422, "invalid_dependency_path")
    path = PurePosixPath(value)
    invalid_root = path.is_absolute() or not path.parts
    if (invalid_root or str(path) != value or any(part in ('.', '..') or part.startswith('.') for part in path.parts)):
        raise WorkspaceError("本体文件路径无效", 422, "invalid_dependency_path")
    return path.as_posix()


def base_writes(name: str, files: dict[str, str | bytes]) -> dict[str, bytes]:
    """Map ontology-relative files to protected paths; callers write through ChangeTx."""
    prefix = f"{BASE_PATH}/{dependency_name(name)}"
    result = {}
    for relative, content in files.items():
        relative = ontology_path(relative)
        if PurePosixPath(relative).name == "index.md":
            continue
        if not isinstance(content, (str, bytes)):
            raise WorkspaceError("底座内容必须是文本或字节", 422, "invalid_dependency")
        result[f"{prefix}/{relative}"] = content.encode("utf-8") if isinstance(content, str) else content
    return result


def base_files(root: Path, name: str) -> dict[str, bytes]:
    directory = protected_path(root, f"{BASE_PATH}/{dependency_name(name)}")
    if not directory.is_dir():
        raise WorkspaceError("依赖底座缺失", 409, "dependency_state_invalid")
    result = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory).as_posix()
        protected_path(directory, relative)
        if path.is_file() and path.name != "index.md":
            result[ontology_path(relative)] = path.read_bytes()
    return result


def verify_package_digest(path: Path, reference: dict) -> None:
    normalized = validate_reference(reference)
    with Path(path).open("rb") as stream:
        actual = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != normalized["digest"]:
        raise WorkspaceError("公共版本内容与固定摘要不符", 409, "dependency_digest_mismatch")
