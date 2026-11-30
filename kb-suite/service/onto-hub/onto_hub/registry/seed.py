"""Demo seeding: register packages from a directory when the registry is empty (``ONTOHUB_SEED_DIR``).

The directory holds ``seed.json``::

    {"packages": [{"name": "…", "description": "…", "owner": "local", "owner_name": "我",
                   "root": "heat-station-ops", "versions": ["1.2.0", "1.3.0"],
                   "materials": "materials.json", "access": {"members": [...], "tenant_read": true}}]}

Each version is a source tree ``<dir>/<version>/`` zipped under ``root/`` and registered as a release in
the listed order (so they get the same numbers); ``materials.json`` maps material paths to knowledge base
documents (``{"<path>": {"kind": "kb", "kb_name": "…", "folder": "…", "title": "…"}}``).
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from pathlib import Path
from typing import Any

from .mappings import ZIP_EPOCH
from .port import Registry

logger = logging.getLogger(__name__)
SKIP_NAMES = {".DS_Store", "__pycache__"}


def zip_directory(directory: Path, root: str) -> bytes:
    """Deterministic zip of a source tree, every member under ``root/``."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in directory.rglob("*") if p.is_file()):
            if SKIP_NAMES & set(path.parts):
                continue
            info = zipfile.ZipInfo(f"{root}/{path.relative_to(directory).as_posix()}", date_time=ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    return out.getvalue()


async def seed(registry: Registry, directory: str) -> list[str]:
    """Package ids created; nothing when the registry already has packages or there is no ``seed.json``."""
    base = Path(directory)
    config_file = base / "seed.json"
    if not config_file.is_file() or registry.store.scalar("SELECT COUNT(*) FROM packages"):
        return []
    config = json.loads(config_file.read_text(encoding="utf-8"))
    created = []
    for spec in config.get("packages") or []:
        created.append(await _seed_one(registry, base, spec))
    return created


async def _seed_one(registry: Registry, base: Path, spec: dict[str, Any]) -> str:
    owner = spec.get("owner") or "local"
    package = await registry.create_package(name=spec["name"], description=spec.get("description", ""),
                                            owner=owner, owner_name=spec.get("owner_name", owner))
    package_id = package["id"]
    who = {"id": owner, "name": spec.get("owner_name", owner)}
    for version in spec.get("versions") or []:
        data = zip_directory(base / version, spec.get("root") or "package")
        registered = await registry.import_release(package_id, version=version, zip_bytes=data, created_by=who,
                                                   origin={"kind": "seed"})
        logger.info("seeded %s %s as %s", spec["name"], version, registered["version"])
    if spec.get("materials"):
        materials = json.loads((base / spec["materials"]).read_text(encoding="utf-8"))
        for path, source in materials.items():
            await registry.remember_material(package_id, path=path, source=source)
    if spec.get("access"):
        await registry.put_access(package_id, {**spec["access"], "owner": owner, "owner_name": who["name"]})
    return package_id
