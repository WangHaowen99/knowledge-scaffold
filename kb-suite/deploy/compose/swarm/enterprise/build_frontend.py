"""Build the patched enterprise Web UI from a disposable checkout of native Swarm."""

import argparse
import logging
import os
import shutil
import sys
from pathlib import Path

from enterprise_cli import executable, run
from knowledge_ui.install import install as install_knowledge_ui
from pinned_sources import PATCHES, baseline, extract_source


def stage_login_assets(frontend: Path) -> None:
    """Share the login theme and artwork with the standalone demo identity provider."""
    shutil.copytree(PATCHES.parent / "federation/login", frontend / "src/auth/manager/login")


def npm_command() -> list[str]:
    if os.name != "nt":
        return [str(executable("npm"))]
    # Run npm's JS entry point directly; Windows batch launchers require cmd.exe.
    npm_root = executable("npm.cmd").parent
    cli = npm_root / "node_modules" / "npm" / "bin" / "npm-cli.js"
    if not cli.is_file():
        raise RuntimeError("npm-cli.js not found beside the Windows npm launcher")
    return [str(executable("node.exe")), str(cli)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path, help="Local native jiuwenswarm Git repository")
    inputs.add_argument("--archives", type=Path, help="Output directory of prepare_sources.sh")
    parser.add_argument("--checkout", type=Path, required=True, help="New directory for the patched checkout")
    parser.add_argument("--prepare-only", action="store_true", help="Apply patches without running npm")
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    if checkout.exists():
        parser.error("--checkout must be a new directory")

    patches = PATCHES
    git = str(executable("git.exe" if os.name == "nt" else "git"))
    if args.archives:
        extract_source(args.archives, "jiuwenswarm", checkout)
        # Isolate git apply even if the output directory is inside another worktree.
        run(git, "init", "--quiet", cwd=checkout)
    else:
        sha = baseline("jiuwenswarm")
        run(git, "init", "--quiet", str(checkout))
        run(git, "fetch", "--no-tags", "--depth=1", "--", str(args.source.resolve()), sha, cwd=checkout)
        run(git, "-c", "core.autocrlf=false", "-c", "filter.lfs.process=", "-c",
            "filter.lfs.smudge=", "-c", "filter.lfs.required=false", "checkout", "--detach", sha, cwd=checkout)
    run(git, "config", "core.autocrlf", "false", cwd=checkout)
    for patch in sorted((patches / "swarm").glob("*.patch")):
        # Vite imports the extensions' UI and assets from outside the frontend directory.
        run(  # NOSONAR(S4721) Resolved Git; fixed include filters and repository patches after --.
            git, "apply", "--include=jiuwenswarm/extensions/*",
            "--include=docker/jiuwenswarm-ee/web*", "--", str(patch), cwd=checkout)
    for patch in sorted(patches.glob("*frontend*.patch")):
        run(git, "apply", "--", str(patch), cwd=checkout)

    frontend = checkout / "jiuwenswarm" / "channels" / "web" / "frontend"
    stage_login_assets(frontend)
    install_knowledge_ui(frontend, source=True)
    if not args.prepare_only:
        npm = npm_command()
        run(*npm, "ci", cwd=frontend)
        run(*npm, "run", "build", cwd=frontend)
        output = logging.Logger("enterprise_frontend.output", logging.INFO)
        output.addHandler(logging.StreamHandler(sys.stdout))
        output.info("%s", frontend / "dist")


if __name__ == "__main__":
    main()
