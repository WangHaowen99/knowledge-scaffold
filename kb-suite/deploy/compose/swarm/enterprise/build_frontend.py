"""Build the patched enterprise Web UI from a disposable checkout of native Swarm."""

import argparse
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def executable(name: str) -> Path:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"Required executable not found: {name}")
    return Path(path).resolve(strict=True)


def npm_command() -> list[str]:
    if os.name != "nt":
        return [str(executable("npm"))]
    # Run npm's JS entry point directly; Windows batch launchers require cmd.exe.
    npm_root = executable("npm.cmd").parent
    cli = npm_root / "node_modules" / "npm" / "bin" / "npm-cli.js"
    if not cli.is_file():
        raise RuntimeError("npm-cli.js not found beside the Windows npm launcher")
    return [str(executable("node.exe")), str(cli)]


def run(program: str, *arguments: str, cwd: Path | None = None) -> None:
    subprocess.run(  # NOSONAR(S4721): resolved executable and explicit argv; no shell or batch launcher.
        [program, *arguments], cwd=cwd, shell=False, check=True,
    )


def main() -> None:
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
    if re.fullmatch(r"[0-9a-f]{40}", baseline) is None:
        raise ValueError("Swarm baseline must be a full Git commit SHA")
    git = str(executable("git.exe" if os.name == "nt" else "git"))
    run(git, "-c", "core.autocrlf=false", "clone", "--no-checkout", "--no-hardlinks", "--",
        str(source), str(checkout))
    run(git, "config", "core.autocrlf", "false", cwd=checkout)
    run(git, "checkout", "--detach", baseline, cwd=checkout)
    for patch in sorted((patches / "swarm").glob("*.patch")):
        # Vite imports the extensions' UI and assets from outside the frontend directory.
        run(git, "apply", "--include=jiuwenswarm/extensions/*", "--", str(patch), cwd=checkout)
    for patch in sorted(patches.glob("*frontend*.patch")):
        run(git, "apply", "--", str(patch), cwd=checkout)

    frontend = checkout / "jiuwenswarm" / "channels" / "web" / "frontend"
    if not args.prepare_only:
        npm = npm_command()
        run(*npm, "ci", cwd=frontend)
        run(*npm, "run", "build", cwd=frontend)
        output = logging.Logger("enterprise_frontend.output", logging.INFO)
        output.addHandler(logging.StreamHandler(sys.stdout))
        output.info("%s", frontend / "dist")


if __name__ == "__main__":
    main()
