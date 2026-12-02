"""Which knowledge base document a material stands for, and its ids when they were not recorded.

A material is a path modeling read (``resource/others/x.pdf``) with the source onto-hub recorded for it
(``remember_material``): ``{kind, kb_id?, doc_id?, kb_name?, folder?, title?}``. A seeded package records names
only (the ids exist once a deployment has its knowledge bases), and modeling-adapter stores a file under a name
the engine can cite (whitespace and 「|，。；、#」 become ``_``), so one document may be recorded twice: under its
own name without ids and under the engine's name with ids.

- Names are compared loosely: width (NFKC), case, whitespace and the characters modeling-adapter replaces do not
  count; the extension must be the same.
- ``borrow_ids``: a record without ids takes them from a record of the same document (same knowledge base, same
  folder, same name) that has them. Local, no calls.
- ``look_up``: the rest are looked up in kb-gateway: the knowledge base by name, the document by name in the
  recorded folder. A name that fits several documents is left alone: no id is better than a wrong one.
"""

from __future__ import annotations

import posixpath
import re
import unicodedata
from typing import Any, Callable, Iterable

from ..clients.kbgw import KbgwClient

# after NFKC 「，」「；」 are 「,」「;」; 「。」「、」 stay as they are
_LOOSE = re.compile(r"[\s_|,;。、#]+")

Ids = dict[str, str]


def _nfc(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text or "")).strip()


def loose(text: Any) -> str:
    return _LOOSE.sub("", unicodedata.normalize("NFKC", str(text or "")).lower())


def file_key(name: Any) -> tuple[str, str] | None:
    """(stem, extension) of a file name, compared loosely; None for an empty name."""
    stem, ext = posixpath.splitext(unicodedata.normalize("NFKC", str(name or "")).strip().lower())
    stem = _LOOSE.sub("", stem)
    return (stem, ext) if stem else None


def folder_key(folder: Any) -> str:
    return "/".join(part for part in (loose(p) for p in str(folder or "").split("/")) if part)


def needs_ids(source: dict[str, Any]) -> bool:
    return source.get("kind") == "kb" and not source.get("doc_id")


def with_ids(source: dict[str, Any], ids: Ids) -> dict[str, Any]:
    """``source`` with the ids it lacks; ids it already has are kept."""
    return {**source, **{k: v for k, v in ids.items() if v and not source.get(k)}}


def _with_ext(title: str, ext: str) -> str:
    """A title as a file name: kb-service titles leave out the extension."""
    return title if not ext or title.lower().endswith(ext.lower()) else title + ext


def material_names(path: str, source: dict[str, Any]) -> list[str]:
    """The stored file name and the recorded title, both with the stored file's extension."""
    base = posixpath.basename(path)
    title = str(source.get("title") or "").strip()
    return [base, _with_ext(title, posixpath.splitext(base)[1])] if title else [base]


def document_names(doc: dict[str, Any]) -> list[str]:
    """A knowledge-provider ``Document``'s file name and title, the title with the document's extension."""
    file_name, title = str(doc.get("file_name") or "").strip(), str(doc.get("title") or "").strip()
    ext = str(doc.get("file_type") or "").strip().lstrip(".")
    return [name for name in (file_name, _with_ext(title, f".{ext}" if ext else "")) if name]


def _keys(names: Iterable[str]) -> set[tuple[str, str]]:
    return {key for key in (file_key(n) for n in names) if key}


def _identities(path: str, source: dict[str, Any], *, known: bool) -> set[tuple]:
    """Keys under which a record is the same document as another one.

    A record with ids is filed under its knowledge base id and name; one without is looked for under its id when it
    has one (another knowledge base of the same name is a different one), else under the name.
    """
    refs = []
    if source.get("kb_id"):
        refs.append(("id", source["kb_id"]))
    if source.get("kb_name") and (known or not source.get("kb_id")):
        refs.append(("name", loose(source["kb_name"])))
    folder = folder_key(source.get("folder"))
    return {(ref, folder, name) for ref in refs for name in _keys(material_names(path, source))}


def borrow_ids(materials: dict[str, dict[str, Any]]) -> dict[str, Ids]:
    """``{path: {kb_id, doc_id}}`` for records without ids whose document another record has the ids of (only when
    exactly one document fits)."""
    known: dict[tuple, set[tuple[str, str]]] = {}
    for path, source in materials.items():
        if source.get("kind") == "kb" and source.get("doc_id"):
            for key in _identities(path, source, known=True):
                known.setdefault(key, set()).add((source.get("kb_id") or "", source["doc_id"]))
    out: dict[str, Ids] = {}
    for path, source in materials.items():
        if not needs_ids(source):
            continue
        found: set[tuple[str, str]] = set()
        for key in _identities(path, source, known=False):
            found |= known.get(key, set())
        if len(found) == 1:
            kb_id, doc_id = found.pop()
            out[path] = {k: v for k, v in (("kb_id", kb_id), ("doc_id", doc_id)) if v}
    return out


def kbs_named(kbs: list[dict[str, Any]], name: Any) -> list[str]:
    """Ids of the knowledge bases with this name: the same name first, else the same up to width and spacing."""
    want = _nfc(name)
    if not want:
        return []
    exact = [str(kb["id"]) for kb in kbs if kb.get("id") and _nfc(kb.get("name")) == want]
    if exact:
        return exact
    return [str(kb["id"]) for kb in kbs if kb.get("id") and loose(kb.get("name")) == loose(want)]


def pick_document(docs: list[dict[str, Any]], names: list[str], folder: Any) -> dict[str, Any] | None:
    """The one document with one of ``names`` in ``folder`` (any folder when None): the same name first, then the
    same up to width and spacing. None when nothing fits or several documents do."""
    want = folder_key(folder) if _nfc(folder) else None
    exact, keys = {_nfc(n) for n in names}, _keys(names)
    tiers: list[Callable[[dict[str, Any]], bool]] = [
        lambda d: bool(exact & {_nfc(n) for n in document_names(d)}),
        lambda d: bool(keys & _keys(document_names(d))),
    ]
    for same in tiers:
        found = {str(d["id"]): d for d in docs
                 if d.get("id") and (want is None or folder_key(d.get("folder_path")) == want) and same(d)}
        if len(found) == 1:
            return next(iter(found.values()))
        if found:
            return None
    return None


async def look_up(kbgw: KbgwClient, materials: dict[str, dict[str, Any]]) -> dict[str, Ids]:
    """``{path: {kb_id, doc_id?}}`` found in kb-gateway for records without ids.

    A record whose document is not found still gets the id of the one knowledge base its ``kb_name`` names. Each
    knowledge base is listed once (at most ``KbgwClient.DOC_LIMIT`` documents); nothing when kb-gateway is not
    there.
    """
    wanted = {path: source for path, source in materials.items() if needs_ids(source)}
    if not wanted or not kbgw.configured:
        return {}
    kbs: list[dict[str, Any]] = []
    if any(not source.get("kb_id") for source in wanted.values()):
        kbs = await kbgw.kbs() or []
    listed: dict[str, list[dict[str, Any]]] = {}
    out: dict[str, Ids] = {}
    for path, source in wanted.items():
        kb_ids = [source["kb_id"]] if source.get("kb_id") else kbs_named(kbs, source.get("kb_name"))
        docs: list[dict[str, Any]] = []
        for kb_id in kb_ids:
            if kb_id not in listed:
                listed[kb_id] = [{**d, "kb_id": d.get("kb_id") or kb_id} for d in await kbgw.documents(kb_id) or []]
            docs += listed[kb_id]
        doc = pick_document(docs, material_names(path, source), source.get("folder"))
        if doc is not None:
            out[path] = {"kb_id": str(doc["kb_id"]), "doc_id": str(doc["id"])}
        elif len(kb_ids) == 1 and not source.get("kb_id"):
            out[path] = {"kb_id": kb_ids[0]}
    return out
