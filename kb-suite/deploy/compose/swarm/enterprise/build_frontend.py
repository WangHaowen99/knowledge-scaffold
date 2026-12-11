"""Build the patched enterprise Web UI from a disposable checkout of native Swarm."""

import argparse
import os
from pathlib import Path
import subprocess
import sys


def run(*arguments, cwd=None):
    subprocess.run(arguments, cwd=cwd, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Local native jiuwenswarm Git repository")
    parser.add_argument("--checkout", type=Path, required=True, help="New directory for the patched checkout")
    parser.add_argument("--prepare-only", action="store_true", help="Apply patches without running npm")
    args = parser.parse_args()
    source = args.source.resolve()
    checkout = args.checkout.resolve()
    if checkout.exists():
        parser.error("--checkout must be a new directory")

    patches = Path(__file__).resolve().parent / "patches"
    baseline = (patches / "swarm" / "BASE").read_text(encoding="ascii").strip()
    run("git", "-c", "core.autocrlf=false", "clone", "--no-checkout", "--no-hardlinks", str(source), str(checkout))
    run("git", "config", "core.autocrlf", "false", cwd=checkout)
    run("git", "checkout", "--detach", baseline, cwd=checkout)
    for patch in sorted((patches / "swarm").glob("*.patch")):
        # Vite imports the extensions' UI and assets from outside the frontend directory.
        run("git", "apply", "--include=jiuwenswarm/extensions/*", str(patch), cwd=checkout)
    for patch in sorted(patches.glob("*frontend*.patch")):
        run("git", "apply", str(patch), cwd=checkout)

    frontend = checkout / "jiuwenswarm" / "channels" / "web" / "frontend"
    if not args.prepare_only:
        npm = "npm.cmd" if os.name == "nt" else "npm"
        run(npm, "ci", cwd=frontend)
        run(npm, "run", "build", cwd=frontend)
        sys.stdout.write(f"{frontend / 'dist'}\n")


if __name__ == "__main__":
    main()
