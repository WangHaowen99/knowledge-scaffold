"""SQL 辅助资源：安全打包和按 UTF-8 字节边界分页，不执行 SQL。"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from .workspace.errors import WorkspaceError

SQL_PREVIEW_PAGE_BYTES = 100 * 1024
SQL_PREVIEW_PAGE_LINES = 2000


def _portable_resource_path_key(path: str) -> str:
    """Normalize package resource paths for case-insensitive cross-platform checks."""
    return unicodedata.normalize("NFKC", path).casefold()


def _package_sql_resources(root: Path) -> list[tuple[str, bytes]]:
    """Collect SQL auxiliary resources without decoding or rewriting their contents."""
    directory = root / "ontology" / "scripts"
    current = root
    for part in directory.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            raise WorkspaceError(
                f"SQL 资源目录不允许使用符号链接：{current.relative_to(root).as_posix()}"
            )
    if not directory.resolve(strict=False).is_relative_to(root.resolve()):
        raise WorkspaceError("SQL 资源目录越出项目范围：ontology/scripts")
    if not directory.is_dir():
        return []
    resources = []
    targets: dict[str, str] = {}
    for current, dirs, files in os.walk(directory, followlinks=False):
        current_path = Path(current)
        safe_dirs = []
        for name in dirs:
            child = current_path / name
            if child.is_symlink():
                raise WorkspaceError(
                    f"SQL 资源目录不允许使用符号链接：{child.relative_to(directory).as_posix()}"
                )
            safe_dirs.append(name)
        dirs[:] = safe_dirs
        for name in files:
            path = current_path / name
            if path.suffix.lower() != ".sql":
                continue
            rel = path.relative_to(directory).as_posix()
            parts = rel.split("/")
            if "\\" in rel or any(not part or part in {".", ".."} for part in parts):
                raise WorkspaceError(f"SQL 资源路径不安全：{rel}")
            if parts and ":" in parts[0]:
                raise WorkspaceError(f"SQL 资源路径不安全：{rel}")
            if path.is_symlink():
                raise WorkspaceError(f"SQL 资源不允许使用符号链接：{rel}")
            key = _portable_resource_path_key(rel)
            previous = targets.get(key)
            if previous is not None:
                raise WorkspaceError(f"SQL 资源目标路径冲突：{previous} 与 {rel}")
            targets[key] = rel
            resources.append((rel, path.read_bytes()))
    return sorted(resources, key=lambda item: item[0])


def _is_workspace_sql_resource(rel: Path) -> bool:
    return (
        len(rel.parts) >= 3
        and rel.parts[:2] == ("ontology", "scripts")
        and rel.suffix.lower() == ".sql"
    )


def _sql_total_lines(content: bytes) -> int:
    return len(content.splitlines()) if content else 0


def _sql_line_offset(content: bytes, line: int) -> int:
    if line <= 1:
        return 0
    return sum(len(part) for part in content.splitlines(keepends=True)[: line - 1])


def _sql_segment_payload(content: bytes, offset: int) -> dict:
    end = min(len(content), offset + SQL_PREVIEW_PAGE_BYTES)
    if end < len(content) and end > offset and content[end - 1 : end + 1] == b"\r\n":
        # Do not leave the next page starting with the LF half of CRLF: that
        # renders as a spurious blank line. Move one complete character before
        # CRLF to the next page while preserving exact byte concatenation.
        end -= 2
        while end > offset and content[end] & 0xC0 == 0x80:
            end -= 1
    page = content[offset:end]
    lines = page.splitlines(keepends=True)
    if len(lines) > SQL_PREVIEW_PAGE_LINES:
        page = b"".join(lines[:SQL_PREVIEW_PAGE_LINES])
        end = offset + len(page)
    elif end < len(content):
        # Prefer whole lines so adjacent pages do not show two partial halves of a
        # normal SQL statement. A single line larger than the byte limit is the
        # only case where a page must end in the middle of a line.
        complete_lines = lines if lines and lines[-1].endswith((b"\n", b"\r")) else lines[:-1]
        if complete_lines:
            page = b"".join(complete_lines)
            end = offset + len(page)
    while page:
        try:
            text = page.decode("utf-8")
            break
        except UnicodeDecodeError as exc:
            if exc.end != len(page):
                raise
            page = page[:-1]
            end -= 1
    else:
        text = ""

    start_line = len(re.findall(rb"\r\n|[\r\n]", content[:offset])) + 1
    page_lines = _sql_total_lines(page)
    end_line = min(_sql_total_lines(content), start_line + max(page_lines - 1, 0))
    return {
        "content": text,
        "offset": offset,
        "next_offset": end if end < len(content) else None,
        "has_more": end < len(content),
        "start_line": start_line,
        "end_line": end_line,
    }
