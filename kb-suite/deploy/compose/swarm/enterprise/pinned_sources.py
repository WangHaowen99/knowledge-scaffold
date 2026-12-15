"""Validate Git archive metadata against the enterprise patch series before extraction."""

import logging
import re
import tarfile
from pathlib import Path, PureWindowsPath


LOG = logging.Logger("enterprise.sources", level=logging.INFO)
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 50_000
SERIES = {"jiuwenswarm": "swarm", "agent-core": "agent-core", "agent-gateway": "agent-gateway"}
ROOT = Path(__file__).resolve().parent
PATCHES = ROOT / "patches"
DEPENDENCIES = ("agent-runtime", "agent-protocol", "agent-memory", "computer-use")


def read_revision(path: Path) -> str:
    sha = path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError(f"Expected a full commit SHA in {path}")
    return sha


def baseline(name: str) -> str:
    if name in DEPENDENCIES or name == "control-plane":
        return read_revision(ROOT / "dependencies" / name / "BASE")
    return read_revision(PATCHES / SERIES[name] / "BASE")


def swarm_revision(name: str) -> str:
    if name == "agent-gateway":
        return read_revision(PATCHES / name / "SWARM_BASE")
    return baseline(name)


def checked_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """The pinned Git archives only need ordinary files and directories."""
    members = []
    total = 0
    for member in archive:
        if len(members) >= MAX_ENTRIES:
            raise ValueError("Too many source archive entries")
        if member.type not in {tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE} or member.issparse():
            raise ValueError("Unsupported source archive entry")
        path = PureWindowsPath(member.name)  # Also recognizes POSIX roots and parent components.
        if not path.parts or path.anchor:
            raise ValueError("Expected a relative source archive path")
        if ".." in path.parts or "\\" in member.name:
            raise ValueError("Invalid source archive path")
        total += member.size
        if not 0 <= member.size <= MAX_FILE_BYTES or total > MAX_ARCHIVE_BYTES:
            raise ValueError("Source archive exceeds extraction limits")
        members.append(member)
    return members


def extract_source(archives: Path, name: str, destination: Path) -> None:
    expected = baseline(name)
    # Git exports plain tar. Check the open file before parsing any PAX headers.
    with (archives / f"{name}.tar").open("rb") as source:
        if source.seek(0, 2) > MAX_ARCHIVE_BYTES:
            raise ValueError("Source archive is too large")
        source.seek(0)
        with tarfile.TarFile(fileobj=source, mode="r") as archive:
            if archive.pax_headers.get("comment") != expected:
                raise ValueError(f"{name} baseline mismatch: expected {expected}")
            members = checked_members(archive)
            destination.mkdir(parents=True, exist_ok=False)
            archive.extractall(destination, members=members, filter="data")
    LOG.info("%s: %s", name, expected)


def validate_dependencies(source: Path) -> None:
    """Reject mixing Swarm with commits from independently updated branches."""
    manifest = (source / "pyproject.toml").read_text(encoding="utf-8")
    for name in ("agent-core", "agent-gateway", *DEPENDENCIES):
        revisions = set(re.findall(rf"/{re.escape(name)}\.git@([0-9a-f]{{40}})\b", manifest))
        if revisions != {swarm_revision(name)}:
            raise ValueError(f"{name} baseline does not match the pinned Swarm pyproject.toml")


def validate_gateway(source: Path) -> None:
    manifest = (source / "pyproject.toml").read_text(encoding="utf-8")
    for name in ("agent-protocol", "agent-runtime"):
        revisions = set(re.findall(rf"/{name}\.git@([0-9a-f]{{40}})\b", manifest))
        if revisions != {baseline(name)}:
            raise ValueError(f"Enterprise Gateway must share {name} with Swarm")


if __name__ == "__main__":
    LOG.addHandler(logging.StreamHandler())
    for repository in (*SERIES, *DEPENDENCIES, "control-plane"):
        extract_source(Path("/archives"), repository, Path("/pinned") / repository)
    validate_dependencies(Path("/pinned/jiuwenswarm"))
    validate_gateway(Path("/pinned/agent-gateway"))
