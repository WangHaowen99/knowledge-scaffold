"""Dependency base protection, independent of plugin execution.

Projects without a dependency lock return before loading plugin declarations or
parsing ontology documents. All examples and tests use synthetic content.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..packs import contracts, lockfile, project_settings
from ..packs.repository import RepositoryError
from ..workspace.errors import WorkspaceError
from . import base_files, load_lock
from .references import protected_path

OVERRIDES_REL = ".onto/member-changes.json"
CACHE_REL = ".onto/run/dependency-protection.json"
LIMIT = 50


@dataclass(frozen=True)
class ProtectedBase:
    name: str
    reference: dict
    level: str
    files: dict[str, bytes]


def contexts(manager, project_id: str, root: Path) -> list[ProtectedBase]:
    dependencies = load_lock(root)["deps"]
    if not dependencies:
        return []
    packs = lockfile.read(root)
    result = []
    for name, reference in dependencies.items():
        entry = packs.get(reference["pack"]) if packs else None
        if entry is None or not entry.enabled:
            raise WorkspaceError("本体继承所用插件不可用，无法核对底座保护规则", 409, "base_protection_unavailable")
        try:
            manifest = manager.packs.repository.manifest(entry.name, entry.version)
            declaration = manifest.protection()
            if not declaration or declaration["dependency"] != name:
                raise ValueError("missing protection declaration")
            values = project_settings.get(manager, project_id, manifest)["values"]
            level = declaration["levels"][values[declaration["level_from"]]]
            if level not in ("readonly", "retain"):
                raise ValueError("unknown protection level")
            files = {"ontology/" + rel: content for rel, content in base_files(root, name).items()}
        except (KeyError, ValueError, OSError, RepositoryError) as exc:
            raise WorkspaceError("无法核对依赖的保护规则", 409, "base_protection_unavailable") from exc
        result.append(ProtectedBase(name, reference, level, files))
    write_cache(manager, root, result)
    return result


def write_cache(manager, root: Path, bases: list[ProtectedBase]) -> None:
    cache_path = protected_path(root, CACHE_REL)
    cache = {"format": 1, "levels": {item.name: item.level for item in bases}}
    text = json.dumps(cache, sort_keys=True) + "\n"
    if not cache_path.exists() or cache_path.read_text(encoding="utf-8") != text:
        manager._atomic_write(cache_path, text.encode())


def _view(model, data: bytes, rel: str) -> dict:
    if not hasattr(model, "parse_member_view"):
        raise WorkspaceError("当前基础建模能力不支持继承成员解析，请升级后继续", 409, "base_protection_unavailable")
    return model.parse_member_view(data.decode("utf-8"), object_key=model.decode_filename(Path(rel).stem))


def compare_blob(model, rel: str, base: bytes, candidate: bytes | None, level: str) -> list[dict]:
    """Compare one inherited file; ambiguity fails closed, never guesses identity."""
    def finding(member: str, reason: str) -> dict:
        return {"path": rel, "member": member, "code": "base_protected", "message": reason}

    if candidate is None:
        return [finding("", "不能删除或改名继承条目")]
    if candidate == base:
        return []
    if not rel.startswith("ontology/object/") or not rel.endswith(".md"):
        return [finding("", "继承条目只读")] if level == "readonly" else []
    try:
        before, after = _view(model, base, rel), _view(model, candidate, rel)
    except (ValueError, AttributeError):
        return [finding("", "无法解析继承对象，按整条只读处理")]
    if not before["valid"] or not after["valid"]:
        return [finding("", "无法唯一解析继承对象，按整条只读处理")]
    problems = []
    for kind in ("attributes", "relations"):
        for key, value in before[kind].items():
            if key not in after[kind]:
                problems.append(finding(str(key), "不能删除或更改继承成员的标识"))
            elif level == "readonly" and after[kind][key] != value:
                problems.append(finding(str(key), "继承成员只读"))
    if level == "readonly" and before["body"] != after["body"]:
        problems.append(finding("body", "继承对象的其他正文只读"))
    return problems


def findings(manager, project_id: str, root: Path, *, paths: list[str] | None = None,
             candidate=None, bases: list[ProtectedBase] | None = None) -> list[dict]:
    """None paths checks the complete base, including omitted new members."""
    bases = contexts(manager, project_id, root) if bases is None else bases
    if not bases:
        return []
    model = contracts.module_for(root, "onto_metamodel")
    def read(rel):
        path = root / rel
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            return None
        return path.read_bytes() if path.is_file() else None
    read_candidate = candidate or read
    problems = []
    for base in bases:
        for rel, content in base.files.items():
            if paths is not None and not any(rel == p or rel.startswith(p.rstrip("/") + "/") for p in paths):
                continue
            problems.extend({**item, "dependency": base.name}
                            for item in compare_blob(model, rel, content, read_candidate(rel), base.level))
    return problems


def enforce(manager, project_id: str, root: Path, paths: list[str] | None = None) -> None:
    problems = findings(manager, project_id, root, paths=paths)
    if problems:
        raise WorkspaceError("修改违反底座保护", 409, "base_protected",
                             {"problems": problems[:LIMIT], "total": len(problems)})


def member_values(model, rel: str, data: bytes) -> dict[str, object]:
    if rel.startswith("ontology/object/") and rel.endswith(".md"):
        view = _view(model, data, rel)
        if not view["valid"]:
            raise WorkspaceError("无法解析本地覆盖成员", 409, "base_protected")
        values = {json.dumps([kind, key], ensure_ascii=False): value
                  for kind in ("attributes", "relations") for key, value in view[kind].items()}
        values["body"] = view["body"]
        return values
    return {"file": data}


def read_overrides(root: Path) -> dict:
    """Read the shared override contract consistently at every entry point."""
    path = protected_path(root, OVERRIDES_REL)
    try:
        payload = path.read_bytes()
    except FileNotFoundError:
        payload = None
    except OSError as exc:
        raise WorkspaceError("成员变更记录不可读取", 409, "base_protection_unavailable") from exc
    return parse_overrides(payload)


def parse_overrides(payload: bytes | None) -> dict:
    """Use the same validation for working files and historical Git blobs."""
    if payload is None:
        return {"format": 1, "overrides": {}}
    try:
        state = json.loads(payload)
    except ValueError as exc:
        raise WorkspaceError("成员变更记录不可读取", 409, "base_protection_unavailable") from exc
    invalid_shape = not isinstance(state, dict) or state.get('format') != 1 or not isinstance(state.get('overrides'), dict)
    if (invalid_shape or any(not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key] for key in ('dependency', 'path', 'member')) for item in state['overrides'].values())):
        raise WorkspaceError("成员变更记录格式不兼容", 409, "base_protection_unavailable")
    return state


def reverse_overrides(before: bytes | None, after: bytes | None,
                      current: bytes | None) -> tuple[bytes | None, list[dict]]:
    """Undo only this round's member records, preserving unrelated later edits."""
    old, saved, latest = (parse_overrides(data) for data in (before, after, current))
    old_items, saved_items = old["overrides"], saved["overrides"]
    restored = dict(latest["overrides"])
    conflicts = []
    for key in old_items.keys() | saved_items.keys():
        if old_items.get(key) == saved_items.get(key):
            continue
        if restored.get(key) != saved_items.get(key):
            conflicts.append(saved_items.get(key) or old_items[key])
        elif key in old_items:
            restored[key] = old_items[key]
        else:
            restored.pop(key, None)
    if conflicts:
        return current, conflicts
    # Unknown envelope fields cannot be safely reverted by member identity.
    envelopes = [{key: value for key, value in state.items() if key != "overrides"}
                 for state in (old, saved, latest)]
    if envelopes[0] != envelopes[1] and envelopes[2] != envelopes[1]:
        raise WorkspaceError("成员变更记录的格式信息已变化，不能单独撤回", 409, "merge_conflict",
                             {"entities": [{"kind": "file", "id": OVERRIDES_REL,
                                            "name": "成员变更记录"}]})
    if latest == saved:
        return before, []
    envelope = envelopes[0] if envelopes[0] != envelopes[1] else envelopes[2]
    data = {**envelope, "overrides": restored}
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(), []


def record_overrides(tx, bases: list[ProtectedBase]) -> None:
    """Only effective local edits establish overrides; equal values never clear them."""
    if not bases or tx.origin.source == "revert":
        return
    model = contracts.module_for(tx.root, "onto_metamodel")
    state = read_overrides(tx.root)
    changed = False
    for base in bases:
        if base.level != "retain":
            continue
        for rel, original in base.files.items():
            if rel not in tx.paths:
                continue
            existed, previous = tx._snapshots.get(rel, (True, original))
            current = (tx.root / rel).read_bytes()
            if existed and current == previous:
                continue
            old_values = member_values(model, rel, previous if existed else original)
            new_values = member_values(model, rel, current)
            inherited = member_values(model, rel, original)
            for member in inherited:
                if old_values.get(member) == new_values.get(member):
                    continue
                key = json.dumps([base.name, rel, member], ensure_ascii=False)
                state["overrides"][key] = {"dependency": base.name, "path": rel, "member": member,
                    "release_id": base.reference["release_id"], "source": tx.origin.source}
                changed = True
    if changed:
        tx.write(OVERRIDES_REL, json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def entry_protection(manager, pid, root, rel):
    bases = contexts(manager, pid, root)
    base = next((item for item in bases if rel in item.files), None)
    if base is None:
        return None
    result = {"dependency": base.name, "pack": base.reference["pack"],
              "source_project_id": base.reference.get("source_project_id"),
              "level": base.level, "delete": False, "key": False,
              "readonly": base.level == "readonly", "attributes": [], "relations": [], "restore_members": []}
    if rel.startswith("ontology/object/"):
        model = contracts.module_for(root, "onto_metamodel")
        view = _view(model, base.files[rel], rel)
        local = _view(model, protected_path(root, rel).read_bytes(), rel)
        errors = []
        for source, parsed in (("base", view), ("local", local)):
            for error in parsed["errors"]:
                errors.append({**error, "source": source})
        result.update(attributes=list(view["attributes"]), relations=[list(key) for key in view["relations"]],
                      parse_valid=view["valid"] and local["valid"], base_parse_valid=view["valid"],
                      parse_errors=errors[:20], parse_error_count=len(errors))
        result["restore_members"] = [{"id": "body", "label": "对象正文"}]
        result["restore_members"] += [{"id": json.dumps(["attributes", key], ensure_ascii=False), "label": "属性：" + key}
                                      for key in view["attributes"]]
        result["restore_members"] += [{"id": json.dumps(["relations", key], ensure_ascii=False), "label": "关系：" + " → ".join(key)}
                                      for key in view["relations"]]
    else:
        result["restore_members"] = [{"id": "file", "label": "完整条目"}]
    records = read_overrides(root)
    overridden = {item.get("member") for item in records["overrides"].values()
                  if item.get("dependency") == base.name and item.get("path") == rel}
    result["restore_members"] = [item for item in result["restore_members"] if item["id"] in overridden]
    return result
