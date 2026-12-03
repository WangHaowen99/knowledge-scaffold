"""Apply the knowledge-service patch series to an exported platform source tree."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path


def apply_patches(source: Path, patches: Path) -> None:
    baseline = (patches / "BASE").read_text(encoding="utf-8").strip()
    for patch in sorted(patches.glob("*.patch")):
        for options in (("--check",), ()):
            result = subprocess.run(
                ["git", "apply", *options, str(patch.resolve())],
                cwd=source, capture_output=True, text=True, encoding="utf-8",
            )
            if result.returncode:
                raise RuntimeError(
                    f"{patch.name} does not apply; verified agent-solution baseline: {baseline}\n{result.stderr}"
                )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--patches", type=Path, default=Path(__file__).with_name("patches"))
    args = parser.parse_args()
    apply_patches(args.source, args.patches)


if __name__ == "__main__":
    main()
