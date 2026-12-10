"""Small, fail-closed platform state files, outside versioned project content."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from ..workspace.errors import WorkspaceError
from .references import protected_path


def state_path(manager, relative: str) -> Path:
    return protected_path(Path(manager.data_dir), f"dependencies/{relative}")


def read_state(path: Path, empty: dict) -> dict:
    if not path.exists():
        return empty
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("format") != 1:
            raise ValueError("invalid state format")
        return value
    except (OSError, ValueError) as exc:
        raise WorkspaceError("依赖运行记录不可读取，请先恢复记录", 503, "dependency_state_invalid") from exc


def write_state(path: Path, value: dict) -> None:
    """Same-directory replacement, fsync before replace; no partially written JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix=f".{path.name}.", suffix=".tmp",
            dir=path.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
