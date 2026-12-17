"""Deterministic member merge. Ambiguous changes remain explicit conflicts."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..workspace.errors import WorkspaceError

_MANUAL = object()


def _migrate_local_links(files, source, target, model):
    """Rename only explicit local wiki links; upstream bytes stay untouched."""
    old_key, new_key = model.decode_filename(Path(source).stem), model.decode_filename(Path(target).stem)
    ambiguous = sum(Path(path).stem == Path(source).stem for path in files) > 1
    result, changed = dict(files), []
    for path, payload in files.items():
        if not path.endswith(".md"):
            continue
        text = payload.decode("utf-8")
        replacements = []
        for link in model.parse_links(text):
            if link.name != old_key:
                continue
            if ambiguous and "/" not in link.target:
                raise WorkspaceError("本地引用同名条目有歧义，请先明确链接路径", 409, "merge_conflict")
            if "/" in link.target and not link.target.removeprefix("ontology/").startswith(str(Path(source).parent).replace("\\", "/") + "/"):
                continue
            prefix, separator, leaf = link.target.rpartition("/")
            renamed = (prefix + separator if separator else "") + new_key + (".md" if leaf.lower().endswith(".md") else "")
            raw = "[[" + link.raw.replace(link.target, renamed, 1) + "]]"
            replacements.append((link.span[0], link.span[1], raw))
        for start, end, value in reversed(replacements):
            text = text[:start] + value + text[end:]
        if replacements:
            result[path] = text.encode("utf-8")
            changed.append(path)
    return result, changed


def _row_for(row, identity, template, model):
    """Render into the target table's columns, then verify semantic equality."""
    raw = row["raw"]
    if not raw.lstrip().startswith("|"):
        return raw.rstrip("\r\n") + "\n"
    kind = identity[0]
    allowed = model._MEMBER_FIELD_SECTIONS if kind == "attribute" else model._MEMBER_RELATION_SECTIONS
    lines = template.decode().splitlines()
    section = next(((start, end) for title, start, end in model._member_sections(lines) if title in allowed), None)
    if section is None:
        raise WorkspaceError("目标对象缺少成员章节", 409, "merge_parse_failed")
    headers = next((model._member_cells(line) for line in lines[section[0]:section[1]] if line.strip().startswith("|")), None)
    # Member metadata carries the source columns; older callers can still use
    # raw rows when their column layout is unchanged.
    source = row.get("columns")
    if headers is None or source is None:
        return raw.rstrip("\r\n") + "\n"
    target = [model._member_header(cell) for cell in headers] if kind == "attribute" else headers
    values = dict(zip(source, model._member_cells(raw)))
    if any(value and value not in ("无", "-") and key not in target for key, value in values.items()):
        raise WorkspaceError("合并表格缺少本地成员使用的列，请人工调整候选", 409, "merge_parse_failed")
    return "| " + " | ".join(values.get(key, "").replace("|", "\\|") for key in target) + " |\n"


def replace_members(template: bytes, members: dict, model, object_key: str) -> bytes:
    """Keep template body and replace its structured rows with selected raw rows."""
    text = template.decode("utf-8")
    view = model.parse_member_view(text, object_key=object_key)
    if not view["valid"]:
        raise WorkspaceError("无法解析合并对象", 409, "merge_parse_failed")
    lines = text.splitlines(keepends=True)
    edits = []
    for identity, row in view["members"].items():
        value = members.get(identity)
        edits.append((row["line"] - 1, row["end_line"], _row_for(value, identity, template, model) if value else ""))
    for start, end, raw in sorted(edits, reverse=True):
        lines[start:end] = [raw] if raw else []
    rendered = "".join(lines)
    for identity, row in sorted(members.items()):
        if identity in view["members"]:
            continue
        current = rendered.splitlines(keepends=True)
        sections = model._member_sections([line.rstrip("\r\n") for line in current])
        allowed = model._MEMBER_FIELD_SECTIONS if identity[0] == "attribute" else model._MEMBER_RELATION_SECTIONS
        section = next(((start, end) for title, start, end in sections if title in allowed), None)
        if section is None:
            raise WorkspaceError("目标对象缺少成员章节", 409, "merge_parse_failed")
        start, end = section
        if identity[0] == "relation":
            kept = [line for line in current[start:end] if line.strip() not in ("无", "无。", "None")]
            current[start:end] = kept
            end = start + len(kept)
        insert = end
        while insert > start and not current[insert - 1].strip():
            insert -= 1
        if insert and not current[insert - 1].endswith(("\n", "\r")):
            current[insert - 1] += "\n"
        current.insert(insert, _row_for(row, identity, template, model))
        rendered = "".join(current)
    checked = model.parse_member_view(rendered, object_key=object_key)
    if not checked["valid"] or set(checked["members"]) != set(members):
        raise WorkspaceError("成员合并后的结构无效，请人工调整候选", 409, "merge_parse_failed")
    return rendered.encode("utf-8")


def merge_files(old: dict[str, bytes], new: dict[str, bytes], local: dict[str, bytes], model,
                *, choices: dict | None = None, level: str = "readonly", overrides: dict | None = None,
                edits: dict | None = None) -> dict:
    """Paths are ontology-relative. Every unresolved conflict has a stable handle."""
    choices, overrides, edits = choices or {}, overrides or {}, edits or {}
    output, conflicts, resolutions, review = {}, [], [], []
    reference_changes = {}
    for path, choice in choices.items():
        rename_choice = isinstance(choice, dict) and choice.get('action') == 'rename'
        new_local_entry = rename_choice and path not in old and path in new
        valid_rename = new_local_entry and path in local and isinstance(choice.get('key'), str)
        if (valid_rename and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,119}', choice['key'])):
            target = Path(path).with_name(model.encode_filename(choice["key"]) + Path(path).suffix).as_posix()
            local, reference_changes[path] = _migrate_local_links(local, path, target, model)

    def resolve(handle, kind, path, before, upstream, current, allowed):
        choice = choices.get(handle)
        if kind == "added_key":
            allowed = [*allowed, "rename"]
        if (level == "retain" and kind != "parse_failed") or kind == "added_member":
            allowed = [*allowed, "manual"]
        if choice == "manual" and path not in edits:
            choice = None
        def display(value):
            if isinstance(value, bytes):
                return value.decode("utf-8", errors="replace")[:4000]
            return json.dumps(value, ensure_ascii=False, indent=2)[:4000] if value is not None else None
        item = {"id": handle, "kind": kind, "path": "ontology/" + path, "choices": allowed,
                "before": display(before), "upstream": display(upstream), "local": display(current)}
        review.append(item)
        if isinstance(choice, dict) and choice.get("action") == "rename" and "rename" in allowed:
            key = choice.get("key", "")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,119}", key):
                raise WorkspaceError("本地新 key 须为英文标识", 400, "invalid_argument")
            if kind == "added_key":
                target = str(Path(path).with_name(model.encode_filename(key) + Path(path).suffix)).replace("\\", "/")
                existing_base = target in old or target in new
                if existing_base or target in local or target in output:
                    raise WorkspaceError("本地新 key 已存在", 409, "merge_conflict")
                output[target] = current
            item["reference_changes"] = reference_changes.get(path, [])[:50]
            resolutions.append({"id": handle, "choice": "rename", "kind": kind, "local_path": target,
                                "reference_changes": reference_changes.get(path, [])})
            return upstream
        if choice not in allowed:
            conflicts.append(item)
            return current
        resolutions.append({"id": handle, "choice": choice, "kind": kind})
        if choice == "manual":
            if kind == "parse_failed":
                key = model.decode_filename(Path(path).stem)
                if not model.parse_member_view(edits[path], object_key=key)["valid"]:
                    raise WorkspaceError("合并候选仍有重复或无法识别的成员，请修正后重新检查", 409,
                                         "merge_parse_failed", {"path": "ontology/" + path})
            return edits[path].encode("utf-8") if handle == path else _MANUAL
        return upstream if choice == "upstream" else current

    for path in sorted(set(old) | set(new) | set(local)):
        before, upstream, current = old.get(path), new.get(path), local.get(path)
        covered = any(record.get("path") == "ontology/" + path for record in overrides.values())
        if before is None:
            if upstream is not None and current is not None:
                selected = resolve(path, "added_key", path, before, upstream, current,
                                   ["upstream", "local"] if level == "retain" else ["upstream"])
            else:
                selected = upstream if upstream is not None else current
        elif upstream is None:
            key = model.decode_filename(Path(path).stem)
            referenced = any(("[[" + key).encode() in value for rel, value in local.items() if rel != path)
            if current == before and not covered and not referenced:
                selected = None
            else:
                selected = resolve(path, "deleted_modified_or_referenced", path, before, None, current, ["upstream", "local"])
        elif current == before and not covered:
            selected = upstream
        elif path.startswith("object/") and path.endswith(".md") and current is not None:
            selected = _merge_object(path, before, upstream, current, model, resolve, level, overrides,
                                     edits.get(path))
        elif upstream == before or upstream == current:
            selected = current
        else:
            selected = resolve(path, "modified", path, before, upstream, current,
                               ["upstream", "local"] if level == "retain" else ["upstream"])
        if selected is not None:
            output[path] = selected
    for conflict in review:
        content = output.get(conflict["path"].removeprefix("ontology/"), b"")
        conflict["candidate"] = content.decode("utf-8", errors="replace")[:32000]
        conflict["candidate_truncated"] = len(content.decode("utf-8", errors="replace")) > 32000
    return {"files": output, "conflicts": conflicts, "resolutions": resolutions, "review": review}


def _merge_object(path, old, new, local, model, resolve, level, overrides, draft):
    key = model.decode_filename(Path(path).stem)
    a, b, c = [model.parse_member_view(data.decode("utf-8"), object_key=key) for data in (old, new, local)]
    if not all(view["valid"] for view in (a, b, c)):
        allowed = ["upstream", "manual"] if level == "retain" and b["valid"] else ["upstream"]
        return resolve(path, "parse_failed", path, old, new, local, allowed)
    if new == old or new == local:
        return local
    draft_view = None

    def manual_view():
        nonlocal draft_view
        if draft_view is None:
            draft_view = model.parse_member_view(draft, object_key=key)
            if not draft_view["valid"]:
                raise WorkspaceError("无法解析人工候选中的对象成员", 409, "merge_parse_failed",
                                     {"path": "ontology/" + path})
        return draft_view

    selected = {}
    for identity in sorted(set(a["members"]) | set(b["members"]) | set(c["members"])):
        group = "attributes" if identity[0] == "attribute" else "relations"
        member_key = identity[1] if group == "attributes" else identity[1:]
        av, bv, cv = [view[group].get(member_key) for view in (a, b, c)]
        member = json.dumps([group, member_key], ensure_ascii=False)
        handle = path + "#" + member
        covered = any(record.get("path") == "ontology/" + path and record.get("member") == member
                      for record in overrides.values())
        if av is None and bv is not None and cv is not None:
            pick = resolve(handle, "added_member", path, av, bv, cv,
                           ["upstream", "local"] if level == "retain" else ["upstream"])
        elif bv is None and av is not None:
            pick = resolve(handle, "deleted_member", path, av, None, cv, ["upstream", "local"])
        elif av is None and bv is None:
            pick = cv
        elif (cv == av and not covered) or cv is None:
            pick = bv
        elif bv == av or bv == cv:
            pick = cv
        else:
            pick = resolve(handle, "modified_member", path, av, bv, cv,
                           ["upstream", "local"] if level == "retain" else ["upstream"])
        if pick is _MANUAL:
            row = manual_view()["members"].get(identity)
            if row is not None:
                selected[identity] = row
            elif bv is not None:
                raise WorkspaceError("人工候选须保留选中的继承成员", 409, "merge_parse_failed",
                                     {"path": "ontology/" + path, "member": member})
        elif pick is not None:
            selected[identity] = b["members"][identity] if pick is bv else c["members"][identity]
    body_covered = any(record.get("path") == "ontology/" + path and record.get("member") == "body"
                       for record in overrides.values())
    if c["body"] == a["body"] and not body_covered:
        template = new
    elif b["body"] == a["body"] or b["body"] == c["body"]:
        template = local
    else:
        template = resolve(path + "#body", "modified_body", path, old, new, local,
                           ["upstream", "local"] if level == "retain" else ["upstream"])
        if template is _MANUAL:
            manual_view()
            template = draft.encode("utf-8")
    try:
        return replace_members(template, selected, model, key)
    except WorkspaceError:
        # A layout change must be visible and repairable as a whole-file
        # conflict, never silently move a value into a different table column.
        return resolve(path, "parse_failed", path, old, new, local, ["upstream", "manual"])
