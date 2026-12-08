"""Read referenced upstream materials from authorized, immutable release commits.

Only paths cited by both the current entry and its inherited base are exposed.
Originals stay outside packages; every request checks ownership and the release
receipt again. Text responses are bounded to 50 segments of 1000 characters.
"""

from __future__ import annotations

import json
import os
import shutil
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from .. import material_text
from ..toolkit import source_extract
from ..workspace.errors import WorkspaceError
from ..workspace.layout import RESOURCE_SUBDIRS, resource_text_path
from .materialize import verified_source
from .references import load_lock, ontology_path, protected_path, validate_lock

MAX_BYTES = 20 * 1024 * 1024
MAX_ITEMS = 200
MAX_DEPTH = 8
MAX_ENTRY_BYTES = 4 * 1024 * 1024
_REPORT_REF = re.compile(r"(?:research|reports)/[^\s`'\"<>|#，。；、\[\]（）()]+\.md(?:#[^\s`'\"<>|，。；、\[\]]+)?")


def _error(message, code="upstream_material_unavailable", status=409):
    return WorkspaceError(message, status, code)


def _entry(value):
    rel = ontology_path(value)
    if not rel.startswith("ontology/") or not rel.endswith(".md") or Path(rel).name == "index.md":
        raise _error("只能定位本体条目的资料", "invalid_dependency_path", 422)
    return rel


def _material(value):
    rel = ontology_path(value)
    parts = rel.split("/")
    report = parts[0] in {"research", "reports"} and len(parts) >= 2 and rel.endswith(".md")
    resource = len(parts) >= 3 and parts[0] == "resource" and parts[1] in RESOURCE_SUBDIRS | {"text"}
    if not (report or resource):
        raise _error("只能读取引用的资料或 Markdown 报告", "invalid_dependency_path", 422)
    return rel


def _git(root, *args):
    # Only read the exact verified release tree or an already resolved blob.
    if len(args) == 8 and args[:5] == ("--literal-pathspecs", "ls-tree", "-r", "-l", "-z"):
        commit, separator, relative = args[5:]
        valid = separator == "--" and re.fullmatch(r"[a-f0-9]{40,64}", commit)
        path = PurePosixPath(relative)
        valid_path = not path.is_absolute() and ".." not in path.parts and str(path) == relative
        valid = valid and valid_path and not any(character in relative for character in ("\\", "\0", ":"))
    elif len(args) == 3 and args[:2] == ("cat-file", "blob"):
        valid = re.fullmatch(r"[a-f0-9]{40,64}", args[2])
    else:
        valid = False
    if not valid:
        raise _error("来源读取命令无效")
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise _error("Git executable is unavailable")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") and key not in ("LD_PRELOAD", "LD_LIBRARY_PATH")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    result = subprocess.run([executable, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                             *args], cwd=root, env=env, capture_output=True, timeout=60, shell=False)
    if result.returncode:
        raise _error("对应的来源提交不可读取，请恢复来源版本后重试")
    return result.stdout


def _blob(root, commit, rel, *, optional=False, limit=MAX_BYTES, content=True):
    records = _git(root, "--literal-pathspecs", "ls-tree", "-r", "-l", "-z", commit, "--", rel)
    for record in records.split(b"\0"):
        if not record:
            continue
        info, name = record.split(b"\t", 1)
        if name.decode("utf-8") != rel:
            continue
        mode, kind, oid, size = info.split()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise _error("来源文件不是普通文件，不能读取")
        if int(size) > limit:
            raise _error("来源文件超过读取大小上限")
        return _git(root, "cat-file", "blob", oid.decode("ascii")) if content else int(size)
    if optional:
        return None
    raise _error("该发布版本中没有对应的原始资料", "upstream_material_not_found", 404)


def _anchors(data):
    result = {}
    text = data.decode("utf-8")
    citations = material_text.find_anchors(text)
    citations.extend((match.group().partition("#")[0], match.group().partition("#")[2], match.start())
                     for match in _REPORT_REF.finditer(text))
    for rel, fragment, _ in citations:
        try:
            _material(rel)
        except WorkspaceError:
            continue
        result.setdefault(rel, [])
        if fragment not in result[rel]:
            result[rel].append(fragment)
    return result


def _origin(manager, reference, entry, rel, actor, visited=(), verified=None):
    verified = {} if verified is None else verified
    key = json.dumps(reference, sort_keys=True)
    if key not in verified:
        verified[key] = verified_source(manager, reference, actor=actor)
    root, commit = verified[key]
    identity = (reference["source_project_id"], commit)
    if identity in visited or len(visited) >= MAX_DEPTH:
        raise _error("资料来源的继承链循环或过深")
    source_entry = _blob(root, commit, entry, limit=MAX_ENTRY_BYTES)
    if rel not in _anchors(source_entry):
        raise _error("来源版本的条目未引用这份资料")
    locked = _blob(root, commit, ".onto/deps.lock", optional=True, limit=MAX_ENTRY_BYTES)
    if locked is not None:
        try:
            inherited = validate_lock(json.loads(locked))
        except (ValueError, TypeError) as exc:
            raise _error("来源版本的依赖记录无法读取") from exc
        for name, parent in inherited["deps"].items():
            base = _blob(root, commit, f".onto/base/{name}/{entry.removeprefix('ontology/')}",
                         optional=True, limit=MAX_ENTRY_BYTES)
            if base is not None and rel in _anchors(base):
                return _origin(manager, parent, entry, rel, actor, (*visited, identity), verified)
    _blob(root, commit, rel, content=False)
    source = {"project_id": reference["source_project_id"], "release_id": reference["release_id"],
              "version": reference["version"], "commit": commit}
    return root, commit, source


def _references(manager, project_id, entry, actor):
    if manager.get_project(project_id).get("owner") != actor:
        raise _error("当前项目不可访问", "forbidden", 403)
    root = manager.project_root(project_id)
    entry = _entry(entry)
    current = protected_path(root, entry)
    if not current.is_file():
        raise _error("条目不存在", "not_found", 404)
    if current.stat().st_size > MAX_ENTRY_BYTES:
        raise _error("条目超过读取大小上限")
    present = _anchors(current.read_bytes())
    for dependency, reference in load_lock(root)["deps"].items():
        base_path = protected_path(root, f".onto/base/{dependency}/{entry.removeprefix('ontology/')}")
        if not base_path.is_file():
            continue
        if base_path.stat().st_size > MAX_ENTRY_BYTES:
            raise _error("继承条目超过读取大小上限")
        base = base_path.read_bytes()
        for rel, fragments in _anchors(base).items():
            if rel in present:
                yield dependency, reference, rel, present[rel]


def list_materials(manager, project_id, entry, *, actor):
    items = []
    truncated = False
    verified = {}
    for dependency, reference, rel, fragments in _references(manager, project_id, entry, actor):
        if len(items) >= MAX_ITEMS:
            truncated = True
            break
        item = {"dependency": dependency, "path": rel, "fragments": fragments[:50], "available": False}
        try:
            _, _, source = _origin(manager, reference, entry, rel, actor, verified=verified)
            item.update(source=source, available=True)
        except (WorkspaceError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            item.update(reason=str(exc) if isinstance(exc, WorkspaceError) else "来源记录不可读取")
        items.append(item)
    return {"items": items, "truncated": truncated}


@contextmanager
def material_snapshot(manager, project_id, entry, rel, *, dependency, actor):
    entry, rel = _entry(entry), _material(rel)
    match = next((reference for name, reference, path, _ in _references(manager, project_id, entry, actor)
                  if name == dependency and path == rel), None)
    if match is None:
        raise _error("继承条目没有引用这份上游资料", "upstream_material_not_found", 404)
    root, commit, source = _origin(manager, match, entry, rel, actor)
    with tempfile.TemporaryDirectory(prefix="onto-upstream-material-") as scratch:
        target = Path(scratch)
        paths = [rel, resource_text_path(rel)] if rel.startswith("resource/") else [rel]
        for path in dict.fromkeys(paths):
            data = _blob(root, commit, path, optional=path != rel)
            if data is not None:
                dest = target / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        yield {"root": target, "path": rel, "source": source}


def read_material(manager, project_id, entry, rel, *, dependency, actor, anchor="", offset=0, limit=20, text_offset=0):
    with material_snapshot(manager, project_id, entry, rel, dependency=dependency, actor=actor) as snapshot:
        result = source_extract.segment_page(source_extract.extract(snapshot["root"] / rel),
            anchor=anchor, report=rel.startswith(("research/", "reports/")),
            offset=offset, limit=limit, text_offset=text_offset)
        return {**result, "source": snapshot["source"], "path": rel}


def raw_material(manager, project_id, entry, rel, *, dependency, actor):
    with material_snapshot(manager, project_id, entry, rel, dependency=dependency, actor=actor) as snapshot:
        return {"data": (snapshot["root"] / rel).read_bytes(), "filename": Path(rel).name,
                "source": snapshot["source"]}
