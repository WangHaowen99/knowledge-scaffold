"""Read an ontology package zip (ontology-package 0.1 / 0.2) into entries, relations and files.

Layout (modeling's renderer and the consumer's import rules): ``manifest.yaml``, ``index.md``,
``objects/<key>.md`` (frontmatter ``resource/key/title/aliases``, a ``# 字段`` table, a ``# 关系`` table),
``operations/``, ``rules/``, ``metrics/`` (frontmatter ``uses.objects``), ``scripts/`` (``<key>.md``
descriptors next to the sources) and ``mappings/object-data-mappings.json``; usually under one top folder.

The reader is tolerant: a missing frontmatter, index or table yields fewer facts, never an error. Only an
archive that is not a zip, is unsafe (paths leaving the folder, too large when unpacked) or has no package
content is rejected with ``PackageError``.
"""

from __future__ import annotations

import io
import json
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any

import yaml

from . import markdown as md

TYPES = ("object", "operation", "rule", "metric", "script")
TYPE_DIRS = {
    "object": ("objects", "object"),
    "operation": ("operations", "operation", "logic"),
    "rule": ("rules", "rule"),
    "metric": ("metrics", "metric"),
    "script": ("scripts",),
}
USES_KEYS = {"objects": "object", "operations": "operation", "rules": "rule", "metrics": "metric", "scripts": "script"}
TYPE_LABEL = {"object": "对象", "operation": "操作", "rule": "规则", "metric": "指标", "script": "脚本"}
MANIFEST = "manifest.yaml"
MAPPINGS_FILE = "mappings/object-data-mappings.json"
MAX_MEMBERS = 5000
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
CURRENT_OBJECT = {"当前对象", "当前对象名", "本对象"}

FIELD_SECTIONS = ("字段", "对象属性清单", "属性", "属性清单")
RELATION_SECTIONS = ("关系", "关联对象", "关系表")
ALIAS_SECTIONS = ("对象别名", "别名")
COL_KEY = ("字段 key", "字段key", "英文名称", "field key", "key", "属性 key")
COL_NAME = ("中文名", "中文名称", "字段名称", "属性名", "属性", "名称")
COL_TYPE = ("类型", "type", "数据类型")
COL_UNIT = ("单位", "unit")
COL_REQUIRED = ("必填", "required")
COL_PRIMARY = ("主键", "primary key")
COL_DESC = ("业务说明", "说明", "描述", "description")
COL_ALIAS = ("别名", "属性别名", "aliases")
COL_REL_NAME = ("关系", "关系名", "relation")
COL_REL_TARGET = ("目标", "目标对象", "target")
COL_REL_SOURCE = ("源对象", "source")
COL_REL_NOTE = ("说明", "note")
COL_REL_SRC_FIELD = ("源关联字段",)
COL_REL_DST_FIELD = ("目标关联字段",)
YES = {"是", "true", "yes", "y", "√", "✓"}

ANCHOR_TICK_RE = re.compile(r"`((?:file:)?resource/[^`\n]+)`")
ANCHOR_BARE_RE = re.compile(r"(?<![\w/`])(file:resource/[^\s|`)）]+)")
ARROW_RE = re.compile(r"\s*(?:→|->|⟶)\s*")
QUOTE_TRIM = " \t-–—:：|「」“”\"'"


class PackageError(ValueError):
    """The archive cannot be read as an ontology package."""


@dataclass
class Entry:
    type: str
    key: str
    title: str
    path: str
    aliases: list[str] = field(default_factory=list)
    summary: str = ""
    frontmatter: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    attributes: list[dict[str, Any]] = field(default_factory=list)
    declared_relations: list[dict[str, Any]] = field(default_factory=list)
    uses_raw: dict[str, list[str]] = field(default_factory=dict)
    uses: list[str] = field(default_factory=list)
    anchors: list[dict[str, str]] = field(default_factory=list)
    files: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"{self.type}:{self.key}"

    def brief(self) -> dict[str, str]:
        return {"id": self.id, "type": self.type, "title": self.title}


@dataclass
class ParsedPackage:
    manifest: dict[str, Any]
    root: str
    files: dict[str, bytes]
    entries: list[Entry]
    relations: list[dict[str, Any]]
    original_mappings: dict[str, Any]
    problems: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.by_id = {e.id: e for e in self.entries}
        self.by_path: dict[str, Entry] = {}
        for entry in self.entries:
            for path in [entry.path, *entry.files]:
                self.by_path.setdefault(path, entry)
        referenced: dict[str, list[str]] = {}
        for entry in self.entries:
            for used in entry.uses:
                referenced.setdefault(used, []).append(entry.id)
        self.referenced_by = referenced

    def of_type(self, type_: str) -> list[Entry]:
        return [e for e in self.entries if e.type == type_]

    def counts(self) -> dict[str, int]:
        out = {"objects": 0, "relations": len(self.relations), "operations": 0, "rules": 0, "metrics": 0,
               "scripts": 0}
        for entry in self.entries:
            name = f"{entry.type}s"
            out[name] = out.get(name, 0) + 1
        return out

    def provenance(self) -> dict[str, int]:
        return {"with": sum(1 for e in self.entries if e.anchors), "total": len(self.entries)}

    def text(self, path: str) -> str:
        return self.files[path].decode("utf-8", errors="replace")


# ---------- archive ----------

def _safe_name(name: str) -> str | None:
    if name.endswith("/") or "\\" in name:
        return None
    normalized = posixpath.normpath(name)
    if normalized.startswith(("/", "../")) or normalized == ".." or name.startswith("/"):
        raise PackageError(f"包内路径不安全：{name}")
    if any(part.startswith("__MACOSX") or part == ".DS_Store" for part in normalized.split("/")):
        return None
    return normalized


def read_members(data: bytes) -> dict[str, bytes]:
    """Every file of the archive by its path; refuses unsafe paths and zip bombs."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PackageError("不是 zip 文件") from exc
    infos = archive.infolist()
    if len(infos) > MAX_MEMBERS:
        raise PackageError(f"包内文件超过 {MAX_MEMBERS} 个")
    if sum(i.file_size for i in infos) > MAX_UNPACKED_BYTES:
        raise PackageError("包解压后过大")
    members: dict[str, bytes] = {}
    for info in infos:
        name = _safe_name(info.filename)
        if name is not None:
            members[name] = archive.read(info)
    return members


def _package_root(members: dict[str, bytes]) -> str:
    manifests = sorted((p for p in members if posixpath.basename(p) == MANIFEST), key=lambda p: p.count("/"))
    if manifests and manifests[0].count("/") <= 1:
        return posixpath.dirname(manifests[0])
    tops = {p.split("/", 1)[0] for p in members if "/" in p}
    has_root_files = any("/" not in p for p in members)
    if len(tops) == 1 and not has_root_files:
        only = tops.pop()
        if not any(p.startswith(f"{only}/{d}/") for d in ("objects", "object") for p in members):
            return ""
        return only
    return ""


def _strip_root(members: dict[str, bytes], root: str) -> dict[str, bytes]:
    if not root:
        return dict(members)
    prefix = f"{root}/"
    return {p[len(prefix):]: data for p, data in members.items() if p.startswith(prefix)}


# ---------- documents ----------

def _index_rows(files: dict[str, bytes], directory: str) -> list[dict[str, str]]:
    raw = files.get(f"{directory}/index.md")
    if raw is None:
        return []
    _, body = md.split_frontmatter(raw.decode("utf-8", errors="replace"))
    headers, rows = md.table(body)
    if not headers:
        return []
    title_col = md.column(headers, ("标题", "title", "名称"))
    alias_col = md.column(headers, ("别名", "aliases"))
    desc_col = md.column(headers, ("说明", "描述", "description"))
    out = []
    for row in rows:
        key = md.plain(md.cell(row, 0))
        if key and not md.is_empty(key):
            out.append({"key": key, "title": md.plain(md.cell(row, title_col)),
                        "aliases": md.cell(row, alias_col), "summary": md.plain(md.cell(row, desc_col))})
    return out


def _attributes(body: str) -> list[dict[str, Any]]:
    headers, rows = md.table(md.section(body, FIELD_SECTIONS))
    if not headers:
        return []
    key_col = md.column(headers, COL_KEY)
    name_col = md.column(headers, COL_NAME)
    if key_col < 0:
        key_col = name_col
    if key_col < 0:
        return []
    cols = {"type": md.column(headers, COL_TYPE), "unit": md.column(headers, COL_UNIT),
            "required": md.column(headers, COL_REQUIRED), "primary": md.column(headers, COL_PRIMARY),
            "desc": md.column(headers, COL_DESC), "alias": md.column(headers, COL_ALIAS)}
    out = []
    for row in rows:
        key = md.plain(md.cell(row, key_col))
        if md.is_empty(key):
            continue
        name = md.plain(md.cell(row, name_col)) or key
        unit = md.cell(row, cols["unit"])
        out.append({
            "key": key, "name": name, "type": md.cell(row, cols["type"]),
            "unit": "" if md.is_empty(unit) else unit,
            "required": md.cell(row, cols["required"]).lower() in YES,
            "primary": md.cell(row, cols["primary"]).lower() in YES,
            "description": md.cell(row, cols["desc"]),
            "aliases": md.names_list(md.cell(row, cols["alias"])),
        })
    return out


ARROWS = ("→", "->", "⟶")


def _split_arrows(value: str) -> list[str]:
    """``A → 名（x → y）→ B`` → ["A", "名（x → y）", "B"]: arrows inside brackets stay."""
    parts, current, depth, index = [], "", 0, 0
    while index < len(value):
        char = value[index]
        depth += 1 if char in "（(" else 0
        depth -= 1 if char in "）)" and depth else 0
        arrow = next((a for a in ARROWS if value.startswith(a, index)), "") if depth == 0 else ""
        if arrow:
            parts.append(current.strip())
            current = ""
            index += len(arrow)
            continue
        current += char
        index += 1
    parts.append(current.strip())
    return parts


def _relation_name_and_join(middle: str) -> tuple[str, str, str]:
    match = re.match(r"^(.*?)\s*[（(](.*)[）)]\s*$", middle)
    if not match:
        return md.plain(middle), "", ""
    sides = [s.strip() for s in ARROW_RE.split(match.group(2), maxsplit=1)]
    if len(sides) == 2:
        return md.plain(match.group(1)), md.plain(sides[0]), md.plain(sides[1])
    return md.plain(match.group(1)), "", ""


def _relations_from_table(text: str) -> list[dict[str, Any]]:
    headers, rows = md.table(text)
    name_col, target_col = md.column(headers, COL_REL_NAME), md.column(headers, COL_REL_TARGET)
    if name_col < 0 or target_col < 0:
        return []
    source_col = md.column(headers, COL_REL_SOURCE)
    note_col = md.column(headers, COL_REL_NOTE)
    src_field_col, dst_field_col = md.column(headers, COL_REL_SRC_FIELD), md.column(headers, COL_REL_DST_FIELD)
    out = []
    for row in rows:
        label, target = md.plain(md.cell(row, name_col)), md.plain(md.cell(row, target_col))
        if md.is_empty(label) or md.is_empty(target):
            continue
        out.append({"source": md.plain(md.cell(row, source_col)), "label": label, "target": target,
                    "note": md.cell(row, note_col), "source_field": md.plain(md.cell(row, src_field_col)),
                    "target_field": md.plain(md.cell(row, dst_field_col))})
    return out


def _relations_from_arrows(text: str) -> list[dict[str, Any]]:
    out = []
    for line in text.split("\n"):
        value = md.LIST_MARK_RE.sub("", line).strip()
        if not value or value.startswith(("|", ">")) or not ARROW_RE.search(value):
            continue
        parts = _split_arrows(value)
        if len(parts) != 3 or any(md.is_empty(p) for p in parts):
            continue
        label, src_field, dst_field = _relation_name_and_join(parts[1])
        if label:
            out.append({"source": md.plain(parts[0]), "label": label, "target": md.plain(parts[2]), "note": "",
                        "source_field": src_field, "target_field": dst_field})
    return out


def _declared_relations(body: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    wanted = {md.norm(n) for n in RELATION_SECTIONS}
    for item in md.sections(body):
        if md.norm(item.title) not in wanted:
            continue
        out.extend(_relations_from_table(item.text))
        out.extend(_relations_from_arrows(item.text))
    return out


def _anchor(raw: str) -> str:
    value = raw.strip()
    return value if value.startswith("file:") else f"file:{value}"


def _quote(line: str, found: list[str]) -> str:
    text = line
    for raw in found:
        text = text.replace(f"`{raw}`", " ").replace(raw, " ")
    text = md.LIST_MARK_RE.sub("", text).replace("|", " ")
    text = re.sub(r"\s+", " ", md.plain(text)).strip(QUOTE_TRIM)
    return text[:300]


def _anchors(body: str) -> list[dict[str, str]]:
    out: dict[str, str] = {}
    for line, in_code in md.code_masked_lines(body):
        if in_code:
            continue
        found = ANCHOR_TICK_RE.findall(line) + ANCHOR_BARE_RE.findall(line)
        for raw in found:
            anchor = _anchor(raw)
            if anchor not in out or not out[anchor]:
                out[anchor] = _quote(line, found)
    return [{"anchor": a, "quote": q} for a, q in out.items()]


def _uses(frontmatter: dict[str, Any]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for block_name in ("uses", "applies_to"):
        block = frontmatter.get(block_name)
        if not isinstance(block, dict):
            continue
        for name, type_ in USES_KEYS.items():
            for value in md.names_list(block.get(name)):
                out.setdefault(type_, [])
                if value not in out[type_]:
                    out[type_].append(value)
    bound = frontmatter.get("bound_operation")
    if isinstance(bound, str) and bound.strip():
        out.setdefault("operation", [])
        name = md.plain(bound.split(":", 1)[1] if bound.startswith("operation:") else bound)
        if name not in out["operation"]:
            out["operation"].append(name)
    return out


def _summary(frontmatter: dict[str, Any], index_row: dict[str, str] | None, key: str, body: str) -> str:
    for value in (frontmatter.get("description"), frontmatter.get("summary")):
        if isinstance(value, str) and value.strip():
            return value.strip()
    if index_row and index_row.get("summary") and index_row["summary"] not in (key, index_row.get("title")):
        return index_row["summary"]
    return md.first_paragraph(body)


def _aliases(frontmatter: dict[str, Any], index_row: dict[str, str] | None, body: str) -> list[str]:
    found = md.names_list(frontmatter.get("aliases") or frontmatter.get("alias"))
    if not found and index_row:
        found = md.names_list(index_row.get("aliases"))
    if not found:
        found = md.names_list(md.first_paragraph(md.section(body, ALIAS_SECTIONS)))
    return found


def _entry(type_: str, path: str, text: str, index_row: dict[str, str] | None) -> Entry:
    frontmatter, body = md.split_frontmatter(text)
    stem = posixpath.splitext(posixpath.basename(path))[0]
    key = str(frontmatter.get("key") or "").strip() or stem
    title = str(frontmatter.get("title") or "").strip() or (index_row or {}).get("title") or key
    entry = Entry(type=type_, key=key, title=md.plain(title), path=path, frontmatter=frontmatter, body=body)
    entry.aliases = [a for a in _aliases(frontmatter, index_row, body) if a not in (key, entry.title)]
    entry.summary = _summary(frontmatter, index_row, key, body)
    entry.anchors = _anchors(body)
    entry.uses_raw = _uses(frontmatter)
    if type_ == "object":
        entry.attributes = _attributes(body)
        entry.declared_relations = _declared_relations(body)
    return entry


def _ordered(paths: list[str], index_rows: list[dict[str, str]]) -> list[str]:
    rank = {row["key"]: pos for pos, row in enumerate(index_rows)}
    stems = {p: posixpath.splitext(posixpath.basename(p))[0] for p in paths}
    return sorted(paths, key=lambda p: (rank.get(stems[p], len(rank)), p))


def _is_document(path: str, directory: str) -> bool:
    return posixpath.dirname(path) == directory and path.endswith(".md") and posixpath.basename(path) != "index.md"


def _dir_entries(files: dict[str, bytes], type_: str) -> list[Entry]:
    entries: list[Entry] = []
    seen: set[str] = set()
    for directory in TYPE_DIRS[type_]:
        rows = _index_rows(files, directory)
        by_key = {row["key"]: row for row in rows}
        paths = [p for p in files if _is_document(p, directory)]
        for path in _ordered(paths, rows):
            entry = _entry(type_, path, files[path].decode("utf-8", errors="replace"),
                           by_key.get(posixpath.splitext(posixpath.basename(path))[0]))
            if entry.key not in seen:
                seen.add(entry.key)
                entries.append(entry)
    return entries


def _script_entries(files: dict[str, bytes]) -> list[Entry]:
    """Script entries.

    Descriptors ``scripts/<key>.md`` own their source (``entrypoint`` or the same stem); other top-level
    sources in ``scripts/`` are entries of their own.
    """
    entries = _dir_entries(files, "script")
    claimed: set[str] = set()
    for entry in entries:
        entrypoint = str(entry.frontmatter.get("entrypoint") or "").strip()
        candidates = [f"scripts/{entrypoint}"] if entrypoint else []
        candidates.append(f"scripts/{posixpath.splitext(posixpath.basename(entry.path))[0]}.py")
        for candidate in candidates:
            if candidate in files and candidate not in entry.files:
                entry.files.append(candidate)
                claimed.add(candidate)
    known = {e.key for e in entries}
    for path in sorted(files):
        if posixpath.dirname(path) != "scripts" or not path.endswith(".py") or path in claimed:
            continue
        key = posixpath.splitext(posixpath.basename(path))[0]
        if key in known:
            continue
        source = files[path].decode("utf-8", errors="replace")
        doc = re.match(r'^\s*(?:"""|\'\'\')(.*?)(?:"""|\'\'\')', source, re.S)
        summary = doc.group(1).strip().split("\n", 1)[0] if doc else ""
        entries.append(Entry(type="script", key=key, title=key, path=path, summary=summary, body="",
                             anchors=_anchors(source)))
    return entries


# ---------- cross references ----------

class _Names:
    """Name → key per type, by key, title and aliases.

    A key always wins; a title or alias that two entries claim resolves to nothing.
    """

    def __init__(self, entries: list[Entry]) -> None:
        self.index: dict[str, dict[str, str | None]] = {t: {} for t in TYPES}
        for entry in entries:
            self.index[entry.type][entry.key] = entry.key
        for entry in entries:
            table = self.index[entry.type]
            for name in [entry.title, *entry.aliases]:
                if not name or table.get(name) == name or table.get(name) == entry.key:
                    continue
                table[name] = None if name in table else entry.key

    def resolve(self, type_: str, name: str) -> str | None:
        value = md.plain(name)
        if value.startswith(f"{type_}:"):
            value = value.split(":", 1)[1]
        return self.index[type_].get(value)


def _link(entries: list[Entry]) -> tuple[list[dict[str, Any]], list[str]]:
    names = _Names(entries)
    problems: list[str] = []
    relations: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for entry in entries:
        for type_, raw_names in entry.uses_raw.items():
            for name in raw_names:
                key = names.resolve(type_, name)
                if key is None:
                    problems.append(f"{entry.path}：引用的{TYPE_LABEL[type_]}「{name}」不存在")
                elif f"{type_}:{key}" not in entry.uses and f"{type_}:{key}" != entry.id:
                    entry.uses.append(f"{type_}:{key}")
        if entry.type != "object" and not entry.uses_raw:
            for name in md.wiki_links(entry.body):
                key = names.resolve("object", name)
                if key and f"object:{key}" not in entry.uses:
                    entry.uses.append(f"object:{key}")
        for item in entry.declared_relations:
            source_name = item["source"]
            own = not source_name or source_name in CURRENT_OBJECT
            source = entry.key if own else names.resolve("object", source_name)
            target_name = item["target"]
            target = entry.key if target_name in CURRENT_OBJECT else names.resolve("object", target_name)
            if source is None or target is None:
                problems.append(f"{entry.path}：关系「{item['label']}」的端点对不上对象")
                continue
            ident = (source, item["label"], target)
            if ident in seen:
                continue
            seen.add(ident)
            join = ""
            if item.get("source_field") and item.get("target_field"):
                join = f"{item['source_field']} → {item['target_field']}"
            relations.append({"source": f"object:{source}", "label": item["label"], "target": f"object:{target}",
                              "note": item.get("note") or "", "join": join})
    return relations, problems


def _mappings(files: dict[str, bytes]) -> dict[str, Any]:
    raw = files.get(MAPPINGS_FILE)
    if raw is None:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError and JSONDecodeError are both ValueError
        return {}
    return data if isinstance(data, dict) else {}


def _manifest(files: dict[str, bytes]) -> dict[str, Any]:
    raw = files.get(MANIFEST)
    if raw is None:
        return {}
    try:
        data = yaml.safe_load(raw.decode("utf-8", errors="replace"))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def parse_package(data: bytes) -> ParsedPackage:
    members = read_members(data)
    root = _package_root(members)
    files = _strip_root(members, root)
    entries: list[Entry] = []
    for type_ in TYPES:
        entries.extend(_script_entries(files) if type_ == "script" else _dir_entries(files, type_))
    if not entries and MANIFEST not in files:
        raise PackageError("没有找到本体包内容（manifest.yaml 或 objects/ 目录）")
    relations, problems = _link(entries)
    return ParsedPackage(manifest=_manifest(files), root=root, files=files, entries=entries, relations=relations,
                         original_mappings=_mappings(files), problems=problems)
