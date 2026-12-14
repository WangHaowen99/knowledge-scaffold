"""Validate Git archive metadata against the enterprise patch series before extraction."""

import re
import tarfile
from pathlib import Path


SERIES = {"jiuwenswarm": "swarm", "agent-core": "agent-core", "agent-gateway": "agent-gateway"}
ROOT = Path(__file__).resolve().parent
PATCHES = ROOT / "patches"
DEPENDENCIES = ("agent-runtime", "agent-protocol", "agent-memory", "computer-use")


def baseline(name: str) -> str:
    if name in DEPENDENCIES:
        path = ROOT / "dependencies" / name / "BASE"
    else:
        path = PATCHES / SERIES[name] / "BASE"
    sha = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError(f"Expected a full commit SHA in {path}")
    return sha


def extract_source(archives: Path, name: str, destination: Path) -> None:
    expected = baseline(name)
    with tarfile.open(archives / f"{name}.tar", mode="r:") as archive:
        actual = archive.pax_headers.get("comment")
        if actual != expected:
            raise ValueError(f"{name} baseline mismatch: expected {expected}, got {actual}")
        destination.mkdir(parents=True, exist_ok=False)
        archive.extractall(destination, filter="data")
    print(f"{name}: {expected}")


def validate_dependencies(source: Path) -> None:
    """Reject mixing Swarm with commits from independently updated branches."""
    manifest = (source / "pyproject.toml").read_text(encoding="utf-8")
    for name in ("agent-core", "agent-gateway", *DEPENDENCIES):
        revisions = set(re.findall(rf"/{re.escape(name)}\.git@([0-9a-f]{{40}})\b", manifest))
        if revisions != {baseline(name)}:
            raise ValueError(f"{name} baseline does not match the pinned Swarm pyproject.toml")


if __name__ == "__main__":
    for repository in (*SERIES, *DEPENDENCIES):
        extract_source(Path("/archives"), repository, Path("/pinned") / repository)
    validate_dependencies(Path("/pinned/jiuwenswarm"))
