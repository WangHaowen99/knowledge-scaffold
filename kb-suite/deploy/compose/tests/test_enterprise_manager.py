"""Exercise the Manager build context with synthetic Git archives and ordered patches."""

from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

import pytest


ENTERPRISE = Path(__file__).resolve().parents[1] / "swarm/enterprise"
BASE = Path("dependencies/control-plane/BASE")
TEMPLATE = Path("docker/jiuwenswarm-ee/manager-web.nginx.conf.template")
PROXY = Path("patches/manager-web/authz-admin.nginx.conf.template")
SERIES = (
    "manager/0001-desktop-identity.patch",
    "manager/0002-desktop-keys-web.patch",
    "manager/0003-static-runtime.patch",
    "identity-center/0002-userinfo-federation.patch",
    "identity-center/0003-federated-user-id-strategy.patch",
    "identity-center/0004-employee-entry.patch",
    "identity-center/0001-knowledge-members.patch",
    "manager-web/0001-manager-web-knowledge-authz.patch",
    "manager-web/0002-manager-server-knowledge-entry.patch",
    "manager-web/0003-manager-web-private-skillhub.patch",
    "manager-web/0004-manager-mcp-user-token.patch",
    "manager-web/0005-manager-mcp-delegated-identity.patch",
    "manager-web/0006-manager-preset-catalog.patch",
    "manager-web/0007-manager-self-service-presets.patch",
    "manager-web/0008-manager-market-filters.patch",
    "manager-web/0009-manager-unify-publish-status.patch",
    "manager-web/0010-manager-preset-artifact.patch",
    "manager-web/0011-manager-expert-availability.patch",
    "manager-web/0012-manager-expert-list-refresh.patch",
)
PROVIDER = Path("applications/manager/identity_center/src/identity_center/core/federation/oauth_userinfo.py")
FALLBACK = "    location / {\n        try_files $uri $uri/ /index.html;\n    }\n"


def write_archive(root, *, revision=None, fallback=FALLBACK):
    sha = revision or (ENTERPRISE / BASE).read_text(encoding="ascii").strip()
    template = (
        "server {\n"
        "    location ^~ /api/ {}\n"
        "    location ^~ /idp/ {}\n"
        f"{fallback}"
        "}\n"
    )
    with tarfile.TarFile(root / "control-plane.tar", "w", pax_headers={"comment": sha}) as archive:
        for path, content in (("step", "0\n"), (TEMPLATE.as_posix(), template),
                              ((PROVIDER.parent / "__init__.py").as_posix(), "")):
            item = tarfile.TarInfo(path)
            data = content.encode()
            item.size = len(data)
            archive.addfile(item, BytesIO(data))


@pytest.fixture
def integration(tmp_path):
    # Run the actual CLI and Git. Each synthetic patch requires the previous one's output.
    root = tmp_path / "integration"
    files = ("prepare_manager.py", "enterprise_cli.py", "pinned_sources.py",
             "federation/oauth_userinfo.py", BASE, PROXY)
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ENTERPRISE / name, root / name)
    for index, name in enumerate(SERIES):
        path = root / "patches" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        content = f"--- a/step\n+++ b/step\n@@ -1 +1 @@\n-{index}\n+{index + 1}\n"
        path.write_text(content, encoding="ascii", newline="\n")
    write_archive(root)
    return root


def prepare(root, *options):
    return subprocess.run(  # NOSONAR(S4721) Current interpreter, copied repository script and test paths
        [sys.executable, "-B", str(root / "prepare_manager.py"), "--archives", str(root),
         "--checkout", str(root / "build context"), *options],
        capture_output=True, text=True, check=False,
    )


def test_manager_series_covers_all_patches_and_uses_control_plane_baseline():
    patches = ENTERPRISE / "patches"
    series = []
    for component in ("manager", "identity-center", "manager-web"):
        directory = patches / component
        assert not (directory / "BASE").exists()
        series.extend(path.relative_to(patches).as_posix() for path in sorted(directory.glob("*.patch")))
    assert set(series) == set(SERIES)
    assert len(series) == len(SERIES)


def test_standard_build_includes_federation_market_and_mcp_without_knowledge_proxy(integration):
    # Knowledge steps 7..9 are omitted; the gallery follows desktop + federation.
    gallery = integration / "patches/manager-web/0003-manager-web-private-skillhub.patch"
    gallery.write_text("--- a/step\n+++ b/step\n@@ -1 +1 @@\n-6\n+10\n", encoding="ascii", newline="\n")
    result = prepare(integration, "--desktop-only")
    assert result.returncode == 0, result.stderr
    output = integration / "build context"
    assert (output / "step").read_text() == f"{len(SERIES)}\n"
    assert (output / PROVIDER).read_bytes() == (ENTERPRISE / "federation/oauth_userinfo.py").read_bytes()
    assert "/admin/authz" not in (output / TEMPLATE).read_text(encoding="utf-8")


def test_prepares_clean_context_with_ordered_patches_and_same_origin_proxy(integration):
    result = prepare(integration)
    assert result.returncode == 0, result.stderr
    output = integration / "build context"
    assert (output / "step").read_text() == f"{len(SERIES)}\n"
    assert not (output / ".git").exists()
    assert (output / PROVIDER).read_bytes() == (ENTERPRISE / "federation/oauth_userinfo.py").read_bytes()
    config = (output / TEMPLATE).read_text(encoding="utf-8")
    assert config.count("location = /admin/authz {") == 1
    assert config.count("location ^~ /admin/authz/ {") == 1
    assert config.index("location ^~ /admin/authz/") < config.index(FALLBACK)
    for directive in (
        "location ^~ /api/ {}", "location ^~ /idp/ {}", "proxy_pass $authz_admin_target;",
        'set $authz_admin_target "${MANAGER_WEB_AUTHZ_ADMIN_TARGET}";',
        'if ($authz_admin_target = "") { return 404; }',
        "resolver 127.0.0.11 valid=10s ipv6=off;",  # NOSONAR(S1313) Docker embedded DNS.
        "proxy_set_header Authorization $http_authorization;",
        "proxy_set_header X-Admin-Request $http_x_admin_request;",
        'proxy_set_header Cookie "";', 'proxy_set_header X-Identity-Assertion "";', "proxy_hide_header Set-Cookie;",
        "proxy_intercept_errors off;",
    ):
        assert directive in config


def test_rejects_mismatched_source(integration):
    write_archive(integration, revision="0" * 40)
    result = prepare(integration)
    assert result.returncode != 0
    assert "control-plane baseline mismatch" in result.stderr
    assert not (integration / "build context").exists()


def test_preserves_existing_checkout(integration):
    output = integration / "build context"
    output.mkdir()
    (output / "step").write_text("existing")
    result = prepare(integration)
    assert result.returncode != 0
    assert "--checkout must be a new directory" in result.stderr
    assert (output / "step").read_text() == "existing"


def test_failed_patch_does_not_publish_partial_context(integration):
    (integration / "patches" / SERIES[-1]).write_text("invalid patch\n")
    assert prepare(integration).returncode != 0
    assert not (integration / "build context").exists()


def test_missing_proxy_target_is_rejected(integration):
    (integration / PROXY).write_text("location ^~ /admin/authz/ {}")
    result = prepare(integration)
    assert result.returncode != 0
    assert "Missing Manager Web authz-admin proxy target" in result.stderr
    assert not (integration / "build context").exists()


@pytest.mark.parametrize("fallback", ["", FALLBACK * 2, f"    location = /admin/authz {{}}\n{FALLBACK}"])
def test_refuses_ambiguous_proxy_placement(integration, fallback):
    write_archive(integration, fallback=fallback)
    result = prepare(integration)
    assert result.returncode != 0
    assert "Unexpected Manager Web routing" in result.stderr
    assert not (integration / "build context").exists()


@pytest.mark.parametrize("options", [(), ("--desktop-only",)])
def test_missing_oauth_provider_does_not_publish_partial_context(integration, options):
    (integration / "federation/oauth_userinfo.py").unlink()
    assert prepare(integration, *options).returncode != 0
    assert not (integration / "build context").exists()
