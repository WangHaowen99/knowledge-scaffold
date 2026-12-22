"""Read text resources belonging to an installed tenant extension."""

from pathlib import PurePosixPath
import re

from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.server.runtime.skill.skill_files import (
    is_text_previewable, guess_mime_type, read_text_preview, resolve_skill_relative_file,
)


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def read_extension_skill(extension: str, name: str, file_path: str = "SKILL.md") -> dict:
    if not all(isinstance(part, str) and _NAME.fullmatch(part) for part in (extension, name)):
        raise ValueError("Invalid extension skill")
    if not isinstance(file_path, str) or "\\" in file_path:
        raise ValueError("Invalid extension resource")
    relative = PurePosixPath(file_path)
    if not relative.parts or relative.is_absolute() or any(part.startswith(".") for part in relative.parts):
        raise ValueError("Invalid extension resource")
    if relative.suffix.lower() not in {".md", ".txt", ".rst"}:
        raise ValueError("Only skill documentation can be read through the desktop bridge")
    card = packages.show_plugin_package(extension)
    if not card or not card.get("installed") or not any(item.get("id") == name for item in card.get("skills", [])):
        raise ValueError("Extension skill is unavailable")
    package = packages.resolve_plugin_runtime_dir(extension).resolve()
    root = package / "skills" / name
    if root.resolve() != root or not root.is_dir():
        raise ValueError("Extension skill is unavailable")
    file, _ = resolve_skill_relative_file(root, file_path)
    mime = guess_mime_type(file)
    preview = read_text_preview(file) if is_text_previewable(file, mime) else None
    if preview is None:
        raise ValueError("Extension skill resource is unavailable")
    return {"name": name, "path": file_path, "encoding": "utf-8", "content": preview}
