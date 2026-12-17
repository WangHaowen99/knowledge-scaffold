"""Prepare the shared Identity, Manager Server and Manager Web build context."""

import argparse
import os
import tempfile
import textwrap
from pathlib import Path

from enterprise_cli import executable, run
from pinned_sources import PATCHES, extract_source


PATCH_SERIES = (
    "identity-center/0001-knowledge-members.patch",
    "manager-web/0001-manager-web-knowledge-authz.patch",
    "manager-web/0002-manager-server-knowledge-entry.patch",
    "manager-web/0003-manager-web-private-skillhub.patch",
)
NGINX_TEMPLATE = "docker/jiuwenswarm-ee/manager-web.nginx.conf.template"


def install_proxy(source: Path) -> None:
    template = source / NGINX_TEMPLATE
    config = template.read_text(encoding="utf-8")
    fragment = (PATCHES / "manager-web/authz-admin.nginx.conf.template").read_text(encoding="utf-8")
    fallback = "    location / {\n"
    lines = config.splitlines(keepends=True)
    if lines.count(fallback) != 1 or "/admin/authz" in config:
        raise ValueError(f"Unexpected Manager Web routing in {template}")
    if "${MANAGER_WEB_AUTHZ_ADMIN_TARGET}" not in fragment:
        raise ValueError("Missing Manager Web authz-admin proxy target")
    lines.insert(lines.index(fallback), textwrap.indent(fragment.strip(), "    ") + "\n\n")
    template.write_text("".join(lines), encoding="utf-8", newline="\n")


def prepare_manager(archives: Path, checkout: Path) -> None:
    if checkout.exists() or checkout.is_symlink():
        raise FileExistsError(f"--checkout must be a new directory: {checkout}")
    checkout.parent.mkdir(parents=True, exist_ok=True)
    git = str(executable("git.exe" if os.name == "nt" else "git"))
    with tempfile.TemporaryDirectory(dir=checkout.parent) as staging:
        root = Path(staging)
        source = root / "agent-runtime"
        extract_source(archives, "control-plane", source)
        # Isolate git apply from any parent worktree and keep .git out of the build context.
        run(git, "init", "--quiet", cwd=root)  # NOSONAR(S4721) Resolved Git, private temporary directory
        for patch in PATCH_SERIES:
            run(  # NOSONAR(S4721) Resolved Git, fixed patch series passed after --
                git, "-c", "core.autocrlf=false", "apply", "--whitespace=error-all",
                f"--directory={source.name}", "--", str(PATCHES / patch), cwd=root,
            )
        install_proxy(source)
        source.rename(checkout)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", required=True, type=Path, help="Output directory of prepare_sources.sh")
    parser.add_argument("--checkout", required=True, type=Path, help="New directory for the build context")
    args = parser.parse_args()
    prepare_manager(args.archives, args.checkout)


if __name__ == "__main__":
    main()
