"""Version numbers (contract ontology-package/v1 §1.1).

- a release from modeling bumps the minor number and resets the patch: 1.2.0 → 1.3.0; the first is 1.0.0;
- a mapping revision bumps the patch of its parent's line: 1.3.0 → 1.3.1 (→ 1.3.2 when 1.3.1 exists).
"""

from __future__ import annotations

import re
from typing import Iterable

RELEASE = "release"
REVISION = "revision"
KINDS = (RELEASE, REVISION)
FIRST_RELEASE = "1.0.0"
VERSION_RE = re.compile(r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})$")


def parse(version: str) -> tuple[int, int, int]:
    match = VERSION_RE.match(version or "")
    if not match:
        raise ValueError(f"版本号格式不对：{version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def is_version(version: str) -> bool:
    return bool(VERSION_RE.match(version or ""))


def latest(versions: Iterable[str]) -> str | None:
    ordered = sorted((v for v in versions if is_version(v)), key=parse)
    return ordered[-1] if ordered else None


def next_release(existing: Iterable[str]) -> str:
    top = latest(existing)
    if top is None:
        return FIRST_RELEASE
    major, minor, _ = parse(top)
    return f"{major}.{minor + 1}.0"


def next_revision(parent: str, existing: Iterable[str]) -> str:
    major, minor, patch = parse(parent)
    patches = [parse(v)[2] for v in existing if is_version(v) and parse(v)[:2] == (major, minor)]
    return f"{major}.{minor}.{max([patch, *patches]) + 1}"


def descending(versions: Iterable[str]) -> list[str]:
    return sorted((v for v in versions if is_version(v)), key=parse, reverse=True)


def previous(version: str, existing: Iterable[str]) -> str | None:
    """The highest version below ``version`` (used when a version has no recorded parent)."""
    target = parse(version)
    lower = [v for v in existing if is_version(v) and parse(v) < target]
    return latest(lower)
