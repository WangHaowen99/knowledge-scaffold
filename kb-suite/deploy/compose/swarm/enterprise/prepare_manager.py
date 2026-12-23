"""Prepare the shared Identity, Manager Server and Manager Web build context."""

import argparse
import os
import shutil
import tempfile
import textwrap
from pathlib import Path

from enterprise_cli import executable, run
from pinned_sources import PATCHES, extract_source


DESKTOP_SERIES = (
    "manager/0001-desktop-identity.patch",
    "manager/0002-desktop-keys-web.patch",
    "manager/0003-static-runtime.patch",
)
FEDERATION_SERIES = (
    "identity-center/0002-userinfo-federation.patch",
    "identity-center/0003-federated-user-id-strategy.patch",
    "identity-center/0004-employee-entry.patch",
)
KNOWLEDGE_SERIES = (
    "identity-center/0001-knowledge-members.patch",
    "manager-web/0001-manager-web-knowledge-authz.patch",
    "manager-web/0002-manager-server-knowledge-entry.patch",
)
SKILLHUB_PATCH = "manager-web/0003-manager-web-private-skillhub.patch"
MCP_SWITCH_PATCH = "manager-web/0004-manager-mcp-user-token.patch"
MCP_IDENTITY_PATCH = "manager-web/0005-manager-mcp-delegated-identity.patch"
PRESET_PATCH = "manager-web/0006-manager-preset-catalog.patch"
SELF_SERVICE_PATCH = "manager-web/0007-manager-self-service-presets.patch"
MARKET_FILTER_PATCH = "manager-web/0008-manager-market-filters.patch"
PUBLISH_STATUS_PATCH = "manager-web/0009-manager-unify-publish-status.patch"
PRESET_ARTIFACT_PATCH = "manager-web/0010-manager-preset-artifact.patch"
EXPERT_AVAILABILITY_PATCH = "manager-web/0011-manager-expert-availability.patch"
EXPERT_LIST_REFRESH_PATCH = "manager-web/0012-manager-expert-list-refresh.patch"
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


def prepare_manager(archives: Path, checkout: Path, *, knowledge=True) -> None:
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
        # One upstream IAM module has CRLF even in a Linux git archive.
        iam = source / "applications/manager/identity_center/src/identity_center/core/iam/services.py"
        if iam.is_file():
            iam.write_bytes(iam.read_bytes().replace(b"\r\n", b"\n"))
        def apply_series(series):
            for patch in series:
                run(  # NOSONAR(S4721) Resolved Git, fixed patch series passed after --
                    git, "-c", "core.autocrlf=false", "apply", "--whitespace=error-all",
                    f"--directory={source.name}", "--", str(PATCHES / patch), cwd=root,
                )

        # Both modes include the optional desktop, federation, gallery and employee MCP support.
        apply_series(DESKTOP_SERIES + FEDERATION_SERIES)
        provider = source / "applications/manager/identity_center/src/identity_center/core/federation/oauth_userinfo.py"
        if provider.exists():
            raise ValueError("Identity Center already provides oauth_userinfo.py")
        shutil.copyfile(PATCHES.parent / "federation/oauth_userinfo.py", provider)
        if knowledge:
            apply_series(KNOWLEDGE_SERIES)
            install_proxy(source)
        apply_series((SKILLHUB_PATCH, MCP_SWITCH_PATCH, MCP_IDENTITY_PATCH, PRESET_PATCH,
                      SELF_SERVICE_PATCH, MARKET_FILTER_PATCH, PUBLISH_STATUS_PATCH, PRESET_ARTIFACT_PATCH,
                      EXPERT_AVAILABILITY_PATCH, EXPERT_LIST_REFRESH_PATCH))
        source.rename(checkout)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", required=True, type=Path, help="Output directory of prepare_sources.sh")
    parser.add_argument("--checkout", required=True, type=Path, help="New directory for the build context")
    parser.add_argument("--desktop-only", action="store_true", help="Omit the optional knowledge authorization UI")
    args = parser.parse_args()
    prepare_manager(args.archives, args.checkout, knowledge=not args.desktop_only)


if __name__ == "__main__":
    main()
