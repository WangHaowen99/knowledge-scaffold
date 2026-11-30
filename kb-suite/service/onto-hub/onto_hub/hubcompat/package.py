"""Versions as knowledge-hub releases (contract ontology-package/v1 §9.1).

- ``ontology_id`` is the package ID. The evaluation service checks that the zip has one top folder named like
  the manifest's ``id`` and that both equal ``ontology_id``, so the zip served here is the version's own zip
  with the top folder and the manifest ``id`` set to the package ID; every other member is byte for byte the
  same and the writer is the registry's (sorted members, fixed timestamps), so a version whose zip already
  uses the package ID is served unchanged and its digest is the version digest.
- ``release_id`` is the version number with its dots written as hyphens (``1.3.0`` → ``1-3-0``): the
  evaluation service only accepts ``[A-Za-z0-9_-]`` in release IDs. The receipt's ``version`` is ``1.3.0``.
- ``package_digest`` is the SHA-256 (hex, no prefix) of the zip served, as the Hub writes it.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import zipfile
from collections import OrderedDict
from typing import Any

from onto_kit.errors import ApiError

from ..registry.mappings import ZIP_EPOCH
from ..registry.package import MANIFEST
from ..registry.versioning import is_version

SOURCE_SERVICE = "onto-hub"
RELEASE_ID = re.compile(r"^(\d{1,6})-(\d{1,6})-(\d{1,6})$")
_ID_LINE = re.compile(r"(?m)^id\s*:.*$")
CACHED = 64


def release_id(version: str) -> str:
    return version.replace(".", "-")


def version_of(release: str) -> str | None:
    match = RELEASE_ID.match(release or "")
    if not match:
        return None
    version = ".".join(match.groups())
    return version if is_version(version) else None


def _manifest_with_id(raw: bytes, package_id: str) -> bytes:
    text = raw.decode("utf-8", errors="replace")
    line = f"id: {package_id}"
    if _ID_LINE.search(text):
        return _ID_LINE.sub(line, text, count=1).encode("utf-8")
    return (f"{line}\n" + text).encode("utf-8")


def served_zip(files: dict[str, bytes], package_id: str) -> bytes:
    """The version's members under ``<package_id>/``, the manifest naming the package ID."""
    members = dict(files)
    if MANIFEST in members:
        members[MANIFEST] = _manifest_with_id(members[MANIFEST], package_id)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(members):
            info = zipfile.ZipInfo(f"{package_id}/{path}", date_time=ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, members[path])
    return out.getvalue()


class Releases:
    """Receipts and package files of a registry's versions, as the Hub serves them."""

    def __init__(self, registry: Any) -> None:
        self.registry = registry
        # (package, version, version digest) -> (served digest, size)
        self._served: OrderedDict[tuple[str, str, str], tuple[str, int]] = OrderedDict()

    def version_row(self, package_id: str, release: str) -> dict[str, Any]:
        version = version_of(release)
        row = self.registry.version_row(package_id, version) if version else None
        if row is None:
            raise ApiError("not_found", "版本不存在")
        return row

    async def package(self, package_id: str, version: str) -> tuple[bytes, str]:
        """The served zip and its digest."""
        parsed = await self.registry.parsed(package_id, version)
        data = await asyncio.to_thread(served_zip, parsed.files, package_id)
        digest = hashlib.sha256(data).hexdigest()
        row = self.registry.need_version(package_id, version)
        self._remember((package_id, version, row["digest"]), (digest, len(data)))
        return data, digest

    def _remember(self, key: tuple[str, str, str], value: tuple[str, int]) -> None:
        self._served[key] = value
        self._served.move_to_end(key)
        while len(self._served) > CACHED:
            self._served.popitem(last=False)

    async def served(self, package_id: str, row: dict[str, Any]) -> tuple[str, int]:
        found = self._served.get((package_id, row["version"], row["digest"]))
        if found is None:
            data, digest = await self.package(package_id, row["version"])
            found = (digest, len(data))
        return found

    async def receipt(self, package: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
        digest, size = await self.served(package["id"], row)
        return {"ontology_id": package["id"], "release_id": release_id(row["version"]), "name": package["name"],
                "filename": f"{package['id']}-{row['version']}.zip", "version": row["version"], "kind": "release",
                "source_service": SOURCE_SERVICE, "status": "committed", "package_digest": digest, "size": size,
                "created_at": row["created_at"], "committed_at": row["created_at"]}

    async def package_ref(self, package_id: str, version: str) -> dict[str, str]:
        """What the evaluation service is asked to fetch for a version of a package."""
        row = self.registry.version_row(package_id, version)
        if row is None:
            raise ApiError("not_found", "版本不存在")
        digest, _ = await self.served(package_id, row)
        return {"ontology_id": package_id, "release_id": release_id(version), "package_digest": digest}
