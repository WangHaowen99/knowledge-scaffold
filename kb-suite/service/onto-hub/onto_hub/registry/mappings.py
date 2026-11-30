"""The package file onto-hub serves for a version (contract ontology-package/v1 §3, §3.2).

The stored zip is the zip the version was registered with, except:
- ``mappings/object-data-mappings.json`` is replaced by onto-hub's: every object with attributes maps to the
  data gateway resource named after the object (``{"provider_alias": "data", "resource": <object key>}``),
  each attribute to itself. Tables, columns and join keys live only in onto-data, so filling in a missing
  mapping later changes the gateway's catalog, never this file, and the package need not be imported again.
- ``manifest.yaml`` gets the registry's version number (``version: 1.3.0``), so a revision differs from its
  parent only there; every entry file stays byte for byte.

The zip is written deterministically (sorted members, fixed timestamps), so the same input gives the same
digest.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from typing import Any

from .package import MANIFEST, MAPPINGS_FILE, ParsedPackage

PROVIDER_ALIAS = "data"
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
_TYPE_WORDS = {
    "string": ("string", "str", "text", "文本", "字符串", "字符", "枚举", "enum", "编码"),
    "number": ("number", "float", "double", "decimal", "数值", "数字", "小数", "浮点"),
    "integer": ("integer", "int", "整数", "整型"),
    "boolean": ("boolean", "bool", "布尔", "是否"),
    "date": ("date", "日期"),
    "datetime": ("datetime", "timestamp", "time", "时间", "日期时间", "时刻"),
}
_VERSION_LINE_RE = re.compile(r"(?m)^version\s*:.*$")


def field_type(declared: str, unit: str = "") -> str:
    """Contract field type for a declared attribute type; an attribute with a unit is a number."""
    value = (declared or "").strip().lower()
    for name, words in _TYPE_WORDS.items():
        if value in words:
            return name
    return "number" if unit else "string"


def _primary_key(object_key: str, attributes: list[dict[str, Any]], original: dict[str, Any]) -> list[str]:
    keys = [a["key"] for a in attributes]
    from_original = [k for k in (original.get(object_key) or {}).get("primary_key") or [] if k in keys]
    if from_original:
        return from_original
    for flag in ("primary", "required"):
        marked = [a["key"] for a in attributes if a.get(flag)]
        if marked:
            return marked[:1] if flag == "required" else marked
    return keys[:1]


def object_data_mappings(package: ParsedPackage) -> dict[str, Any]:
    original = package.original_mappings.get("objects") or {}
    original = original if isinstance(original, dict) else {}
    objects: dict[str, Any] = {}
    for entry in package.of_type("object"):
        if not entry.attributes:
            continue
        old_fields = (original.get(entry.key) or {}).get("fields") or {}
        fields = {}
        for attribute in entry.attributes:
            old_type = (old_fields.get(attribute["key"]) or {}).get("type") if isinstance(old_fields, dict) else None
            fields[attribute["key"]] = {"source": attribute["key"],
                                        "type": old_type or field_type(attribute["type"], attribute["unit"]),
                                        "required": False}
        objects[entry.key] = {"provider_alias": PROVIDER_ALIAS, "resource": entry.key,
                              "primary_key": _primary_key(entry.key, entry.attributes, original),
                              "fields": fields}
    return {"schema_version": "0.1", "default_provider_alias": PROVIDER_ALIAS, "objects": objects}


def _manifest_with_version(raw: bytes, version: str) -> bytes:
    text = raw.decode("utf-8", errors="replace")
    line = f"version: {version}"
    if _VERSION_LINE_RE.search(text):
        text = _VERSION_LINE_RE.sub(line, text, count=1)
    else:
        text = text.rstrip("\n") + f"\n{line}\n"
    return text.encode("utf-8")


def render_zip(package: ParsedPackage, version: str) -> bytes:
    """The zip onto-hub stores and serves for ``version``."""
    files = dict(package.files)
    files[MAPPINGS_FILE] = (json.dumps(object_data_mappings(package), ensure_ascii=False, indent=2) + "\n").encode()
    if MANIFEST in files:
        files[MANIFEST] = _manifest_with_version(files[MANIFEST], version)
    prefix = f"{package.root}/" if package.root else ""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(prefix + path, date_time=ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[path])
    return out.getvalue()


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()
