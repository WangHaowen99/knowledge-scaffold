"""Build the demo package zips from the source trees: ``python build.py [out_dir]``.

``1.2.0/`` and ``1.3.0/`` are two versions of a fully synthetic "换热站运维本体" in the ontology-package 0.1
layout (manifest, index, objects, operations, rules, metrics, scripts, mappings); every file goes under the
top folder ``heat-station-ops/`` as modeling's renderer writes it. The zips are deterministic (sorted
members, fixed timestamps). ``seed.json`` and ``materials.json`` let onto-hub register both versions and
their provenance documents on an empty deployment (``ONTOHUB_SEED_DIR``).
"""

from __future__ import annotations

import io
import logging
import sys
import zipfile
from pathlib import Path
from typing import TextIO

HERE = Path(__file__).resolve().parent
ROOT = "heat-station-ops"
VERSIONS = ("1.2.0", "1.3.0")
EPOCH = (1980, 1, 1, 0, 0, 0)


def emit(stream: TextIO, text: str) -> None:
    logger = logging.getLogger(__name__)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("%s", text)
    finally:
        logger.removeHandler(handler)
        handler.close()


def build(version: str) -> bytes:
    source = HERE / version
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in source.rglob("*") if p.is_file() and p.name != ".DS_Store"):
            info = zipfile.ZipInfo(f"{ROOT}/{path.relative_to(source).as_posix()}", date_time=EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())
    return out.getvalue()


def main(argv: list[str]) -> int:
    target = Path(argv[1]) if len(argv) > 1 else HERE / "dist"
    target.mkdir(parents=True, exist_ok=True)
    for version in VERSIONS:
        path = target / f"{ROOT}-{version}.zip"
        path.write_bytes(build(version))
        emit(sys.stdout, str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
