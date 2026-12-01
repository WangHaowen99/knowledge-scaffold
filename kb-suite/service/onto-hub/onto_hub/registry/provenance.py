"""Provenance anchors → knowledge base documents (contract ontology-package/v1 §6).

An anchor is ``file:<material path>[#fragment]`` as modeling writes it. The runs part records, for every
material it hands to modeling, which knowledge base document it came from (``remember_material``); here an
anchor's path is looked up in those records, and kb-gateway supplies the current title, folder and
knowledge base name and tells whether the document still exists. Several paths can stand for one document (a
seeded name and the name modeling stored it under): records with the same ``doc_id`` are one document.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from typing import Any

from ..clients.kbgw import MISSING, KbgwClient
from .materials import file_key
from .views import file_kind

PAGE_RE = re.compile(r"(?:^|/)p(?:age)?:?(\d+)$")
LINE_RE = re.compile(r"(?:^|/)L(\d+)(?:-L?\d+)?$")
SHEET_RE = re.compile(r"(?:^|/)sheet:(.+)$")
SOURCE_KINDS = ("kb", "upload", "table")


def split_anchor(anchor: str) -> tuple[str, str] | None:
    """``file:resource/a.pdf#p:12`` → ("resource/a.pdf", "p:12"); None when it is not a file anchor."""
    value = (anchor or "").strip()
    if not value.startswith("file:"):
        return None
    path, _, fragment = value[5:].partition("#")
    path = posixpath.normpath(path.strip()) if path.strip() else ""
    if not path or path.startswith(("/", "..")):
        return None
    return path, fragment.strip()


def locate(fragment: str) -> tuple[int | None, str | None]:
    """(page, locator) of a fragment: ``p:12`` → page 12; ``L12`` → 第 12 行; ``sheet:S!A1`` → S!A1."""
    if not fragment:
        return None, None
    page = PAGE_RE.search(fragment)
    if page:
        return int(page.group(1)), None
    line = LINE_RE.search(fragment)
    if line:
        return None, f"第 {line.group(1)} 行"
    sheet = SHEET_RE.search(fragment)
    if sheet:
        return None, sheet.group(1)
    return None, fragment


def clean_source(source: dict[str, Any]) -> dict[str, Any]:
    """What ``remember_material`` keeps: ``{kind, kb_id?, doc_id?, kb_name?, folder?, title?}``."""
    kind = source.get("kind") if source.get("kind") in SOURCE_KINDS else "upload"
    out: dict[str, Any] = {"kind": kind}
    for field in ("kb_id", "doc_id", "kb_name", "folder", "title"):
        value = source.get(field)
        if isinstance(value, str) and value.strip():
            out[field] = value.strip()
    return out


@dataclass
class Resolved:
    doc: dict[str, Any]
    resolvable: bool
    known: bool


class Resolver:
    """Resolves material paths of one package.

    kb-gateway is asked once per document per minute (the client caches).
    """

    def __init__(self, kbgw: KbgwClient | None, materials: dict[str, dict[str, Any]]) -> None:
        """``materials`` in the order they were recorded: the first path of a document stands for it."""
        self.kbgw = kbgw
        self.materials = materials
        self._first: dict[str, str] = {}
        self._by_name: dict[Any, list[str]] = {}
        firsts: dict[tuple[str, str], str] = {}
        for path, source in materials.items():
            identity = ("doc", source["doc_id"]) if source.get("doc_id") else ("path", path)
            self._first[path] = firsts.setdefault(identity, path)
            base = posixpath.basename(path)
            for key in (base, file_key(base)):
                if key:
                    self._by_name.setdefault(key, []).append(path)

    def documents(self) -> list[str]:
        """One recorded path per document."""
        return [path for path in self.materials if self._first[path] == path]

    def material(self, path: str) -> tuple[str, dict[str, Any]] | None:
        """The record of a path: the same path, else the one document with the same file name, else with the same
        name up to width and spacing (modeling stores 「a b.pdf」 as 「a_b.pdf」)."""
        if path in self.materials:
            return path, self.materials[path]
        base = posixpath.basename(path)
        for key in (base, file_key(base)):
            documents = {self._first[p] for p in self._by_name.get(key) or []} if key else set()
            if len(documents) == 1:
                found = documents.pop()
                return found, self.materials[found]
        return None

    def item_id(self, path: str) -> str:
        """The lineage item of an anchor path: ``doc:<the first recorded path of its document>``."""
        found = self.material(path)
        return f"doc:{self._first[found[0]] if found else path}"

    async def path(self, path: str) -> Resolved:
        found = self.material(path)
        name = posixpath.basename(path)
        if found is None:
            folder = posixpath.dirname(path)
            folder = folder[len("resource/"):] if folder.startswith("resource/") else folder
            doc = {"kind": "upload", "title": name, "folder": folder or None}
            return Resolved(doc, False, False)
        source = found[1]
        doc = {"kind": source.get("kind", "upload"), "kb_id": source.get("kb_id"), "doc_id": source.get("doc_id"),
               "title": source.get("title") or name, "kb_name": source.get("kb_name"),
               "folder": source.get("folder")}
        resolvable = True
        if doc["kind"] == "kb" and doc["doc_id"] and self._can_check():
            resolvable = await self._refresh(doc)
        return Resolved(doc, resolvable, True)

    def _can_check(self) -> bool:
        return self.kbgw is not None and self.kbgw.configured

    async def _refresh(self, doc: dict[str, Any]) -> bool:
        found = await self.kbgw.document(doc["doc_id"])
        if found is MISSING:
            return False
        if isinstance(found, dict):
            doc["title"] = found.get("title") or found.get("file_name") or doc["title"]
            doc["folder"] = found.get("folder_path") or doc["folder"]
            doc["kb_id"] = found.get("kb_id") or doc["kb_id"]
        if doc.get("kb_id"):
            kb = await self.kbgw.kb(doc["kb_id"])
            if isinstance(kb, dict) and kb.get("name"):
                doc["kb_name"] = kb["name"]
        return True

    async def item(self, anchor: str, quote: str = "") -> dict[str, Any]:
        """One §6 provenance item."""
        parts = split_anchor(anchor)
        if parts is None:
            return {"anchor": anchor, "quote": quote, "doc": None, "resolvable": False}
        path, fragment = parts
        resolved = await self.path(path)
        page, locator = locate(fragment)
        doc = {**resolved.doc, "page": page, "locator": locator}
        return {"anchor": anchor, "quote": quote, "doc": doc, "resolvable": resolved.resolvable}


def group_of(doc: dict[str, Any]) -> tuple[str, str, str]:
    """(group id, kind, name) of the source group a document belongs to in the lineage view."""
    if doc.get("kind") == "kb":
        ident = doc.get("kb_id") or doc.get("kb_name") or "kb"
        return f"kb:{ident}", "kb", doc.get("kb_name") or "知识库"
    return "upload", "upload", "上传资料"


def doc_item(path: str, doc: dict[str, Any]) -> dict[str, Any]:
    """A source group's item; a title without an extension (kb-service titles) takes the kind of the path."""
    title = doc.get("title") or posixpath.basename(path)
    kind = file_kind(title)
    return {"id": f"doc:{path}", "title": title, "kind": file_kind(path) if kind == "file" else kind}
