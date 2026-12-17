"""Restore modeling objects only for dependency creation and updates.

The downloaded release remains unchanged. Missing modeling metadata comes from
the exact locally recorded source commit, never from HEAD or required fields.
"""

from __future__ import annotations

import re
from pathlib import Path

from ...kernel import metamodel
from .. import package_mapping, release_store
from ..packs import contracts
from ..publish.ontology_package import business_definition, sanitize_placeholder_aliases
from ..publish.tree import release_tree
from ..workspace.errors import WorkspaceError
from ..workspace.layout import _strip_frontmatter


def _problem(reference, message, path=""):
    location = f"（{path}）" if path else ""
    return WorkspaceError(f"公共版本 {reference['version']} 无法恢复建模定义{location}：{message}", 409,
                          "dependency_metadata_unavailable", {"path": path})


def _published(text):
    return bool(re.search(r"^# 字段\s*$", text, re.M))


def _body(text):
    return _strip_frontmatter(text).replace("\r\n", "\n").strip()


def verified_source(manager, reference, *, actor):
    """Resolve the exact authorized release commit without consulting HEAD."""
    source_id = reference.get("source_project_id")
    if not source_id or manager.get_project(source_id).get("owner") != actor:
        raise _problem(reference, "来源项目不可访问")
    stored = release_store.get(manager.data_dir, source_id, reference["version"])
    if stored is None:
        raise _problem(reference, "缺少对应的本地发布记录，请恢复来源版本后重试")
    archive, record = stored
    digest = reference["digest"].removeprefix("sha256:")
    wrong_reference = (record.get('ontology_id') != reference['ontology_id']
        or record.get('release_id') != reference['release_id'] or record.get('package_digest') != digest)
    if (wrong_reference or record.get('sha256') != digest or release_store.digest(archive) != digest):
        raise _problem(reference, "发布记录与固定包摘要不一致")
    manifest = release_store.read_manifest(archive) or {}
    commit = record.get("commit", "")
    wrong_commit = not re.fullmatch('[a-f0-9]{40,64}', commit) or manifest.get('source_commit') != commit
    if (wrong_commit or manifest.get('id') != reference['ontology_id'] or manifest.get('version') != reference['version']):
        raise _problem(reference, "发布包没有可核对的来源提交")
    root = manager.project_root(source_id)
    return root, commit


def restore_objects(manager, reference, files, *, actor):
    """Verify the release/source pair before restoring any published object."""
    pending = {rel: data for rel, data in files.items()
               if rel.startswith("object/") and rel.endswith(".md") and _published(data.decode("utf-8"))}
    if not pending:
        return dict(files)
    root, commit = verified_source(manager, reference, actor=actor)
    try:
        with release_tree(root, commit) as tree:
            sources = package_mapping.read_object_texts(tree, strict=True)
    except (WorkspaceError, OSError, ValueError) as exc:
        raise _problem(reference, "对应的来源提交不可读取，请恢复来源版本后重试") from exc
    model = contracts.module_for(root, "onto_metamodel")
    with metamodel.using(model):
        relations, problems = package_mapping.package_relations(sources, strict_fields=True)
    if problems:
        raise _problem(reference, "来源版本的关系定义不完整")
    result = dict(files)
    for rel, data in pending.items():
        original = sources.get(Path(rel).stem)
        if original is None:
            raise _problem(reference, "对应的来源对象不存在", rel)
        fields = package_mapping.parse_object_doc(original)["fields"]
        if not any(field["primary"] for field in fields):
            raise _problem(reference, "来源对象未明确声明主键，不能从必填或首列推断", rel)
        published = _body(data.decode('utf-8'))
        independent = re.search(r'^\| 字段 key \| .*\| 主键 \|$', published, re.M)
        if independent:
            _, body = business_definition(_strip_frontmatter(original))
        else:
            body = package_mapping.rewrite_object_body(_strip_frontmatter(original), fields)
        projected = sanitize_placeholder_aliases(package_mapping.rewrite_relations_section(
            body, relations.get(Path(rel).stem, [])))
        if independent and package_mapping.parse_object_doc(_strip_frontmatter(original))['declared_none']:
            projected += '\n\n# 数据来源\n无\n'
        if _body(projected) != published:
            raise _problem(reference, "来源对象与该发布版本内容不一致", rel)
        result[rel] = original.encode("utf-8")
    return result


def restore_materialized(manager, reference, root, *, actor):
    files = {path.relative_to(root / "ontology").as_posix(): path.read_bytes()
             for path in (root / "ontology").rglob("*.md") if path.name != "index.md" and not path.is_symlink()}
    restored = restore_objects(manager, reference, files, actor=actor)
    for rel, data in restored.items():
        if data != files[rel]:
            manager._atomic_write(root / "ontology" / rel, data)


def restore_local_objects(before, restored, local, model):
    """Adapt pre-fix dependency workspaces in the isolated update candidate.

    Source-only columns are recovered for inherited rows. Local values and new
    members remain local; a required marker never creates a primary key.
    """
    result = dict(local)
    for rel, original in before.items():
        if original == restored[rel] or rel not in local or not _published(local[rel].decode("utf-8")):
            continue
        key = model.decode_filename(Path(rel).stem)
        old, base, current = [model.parse_member_view(value.decode("utf-8"), object_key=key)
                              for value in (original, restored[rel], local[rel])]
        if not all(view["valid"] for view in (old, base, current)):
            raise WorkspaceError("旧继承对象无法唯一解析，请先处理对象结构", 409,
                                 "dependency_metadata_unavailable", {"path": rel})
        if current["body"] != old["body"] or current["relations"] != old["relations"]:
            raise WorkspaceError("旧继承对象的正文或关系已有定制，请先核对格式转换", 409,
                                 "dependency_metadata_unavailable", {"path": rel})
        from .merge import replace_members

        members = {identity: row for identity, row in base["members"].items() if identity[0] != "attribute"}
        headers = ["中文名称", "英文名称", "描述", "主键", "类型", "属性别名", "属性规则"]
        columns = [model._member_header(name) for name in headers]
        for identity, row in current["members"].items():
            if identity[0] != "attribute":
                continue
            values = dict(zip(row["columns"], model._member_cells(row["raw"])))
            source = base["attributes"].get(identity[1], {})
            previous = old["attributes"].get(identity[1], {})
            required = values.get("必填", "")
            changed_required = previous and required != previous.get('必填', '')
            if (changed_required or (not previous and required not in ('', '否', '无', '-'))):
                raise WorkspaceError("旧继承对象的必填定义无法无损转换，请先人工核对", 409,
                                     "dependency_metadata_unavailable", {"path": rel})
            for column in columns:
                if column not in values or values.get(column) == previous.get(column):
                    values[column] = source.get(column, values.get(column, ""))
            extras = set(values) - set(columns) - {"必填"}
            if any(values[name] and values[name] not in ("无", "-") for name in extras):
                raise WorkspaceError("旧继承对象包含无法转换的自定义列", 409,
                                     "dependency_metadata_unavailable", {"path": rel})
            raw = "| " + " | ".join(values.get(name, "").replace("|", "\\|") for name in columns) + " |\n"
            members[identity] = {**row, "raw": raw, "columns": columns}
        result[rel] = replace_members(restored[rel], members, model, key)
    return result
