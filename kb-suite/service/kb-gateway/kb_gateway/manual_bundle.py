"""Resolve reviewed manual sources without database, network or gateway dependencies."""

import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SOURCE = Path(__file__).with_name("manual")
MANIFEST = Path(__file__).with_name("manual_manifest.json")
MANUAL_TITLE = "Knowledge Swarm使用手册"


@dataclass(frozen=True)
class Chapter:
    name: str
    data: bytes
    probe: str


def bundle(source: Path = SOURCE, manifest: Path = MANIFEST) -> tuple[str, list[Chapter]]:
    if source.is_symlink() or manifest.is_symlink():
        raise ValueError("Linked manual content")
    spec = json.loads(manifest.read_bytes())
    entries = spec["documents"]
    if spec["title"] != MANUAL_TITLE or not spec["version"] or len(entries) != 6:
        raise ValueError("Invalid manual manifest")
    chapters = []
    expected = set()
    for index, entry in enumerate(entries, start=1):
        name, probe = entry["file"], entry["probe"]
        number = f"{index:02}"
        if entry["id"] != number or not probe.strip():
            raise ValueError("Invalid manual entry")
        data = markdown(source, number, name, probe)
        expected.add(name)
        entry["sha256"] = hashlib.sha256(data).hexdigest()
        chapters.append(Chapter(name, data, probe))
    if {p.name for p in source.iterdir()} != expected:
        raise ValueError("Unexpected manual content")
    # Include the actual chapter bytes in the release identity, even when the version is unchanged.
    payload = (json.dumps(spec, ensure_ascii=False, indent=2) + "\n").encode()
    return hashlib.sha256(payload).hexdigest(), chapters


def markdown(source, number, name, probe):
    if not re.fullmatch(f"{number}-[a-zA-Z0-9一-鿿]+[.]md", name):
        raise ValueError("Invalid manual filename")
    path = source / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing manual chapter")
    data = path.read_bytes().replace(b"\r\n", b"\n")
    text = data.decode("utf-8")
    if not text.startswith("# ") or probe not in text:
        raise ValueError("Unverified manual chapter")
    return data


def main() -> None:
    # Offline packaging compares stdout with the digest, without a log prefix.
    output = logging.Logger("kb_gateway.manual_bundle", level=logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info("%s", bundle()[0])


if __name__ == "__main__":
    main()
