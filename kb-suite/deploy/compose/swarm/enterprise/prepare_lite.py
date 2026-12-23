"""Stage the official Lite launcher with the same service sources as the enterprise images."""

import argparse
import shutil
import tarfile
import tempfile
from pathlib import Path

from build_frontend import stage_login_assets
from enterprise_cli import executable, run
from normalize_sources import normalize
from pinned_sources import (
    DEPENDENCIES, PATCHES, SERIES, checked_members, extract_source, validate_dependencies, validate_gateway,
)
from prepare_manager import prepare_manager


LITE_REVISION = "702efc3f1b6ce141fc00359d8a111ea411bf23ca"  # NOSONAR(SEC_HEX_KEY) Pinned upstream Git commit
LITE_DIR = Path("deploy/jiuwenswarm-ee-lite")
# Only the service functions and their imports. Skip .env.custom and lifecycle scripts.
LITE_FILES = {"config/env.sh", "lib/services.sh", "lib/process.sh"}
MAX_LITE_BYTES = 4 * 1024 * 1024
MAX_SCRIPT_BYTES = 256 * 1024


def apply_series(source: Path, patches) -> None:
    git = str(executable("git"))
    # Never let git apply find a parent worktree.
    with tempfile.TemporaryDirectory(dir=source.parent) as git_dir:
        run(git, "init", "--bare", "--quiet", git_dir)  # NOSONAR(S4721) Resolved Git, private temporary directory
        for patch in sorted(patches):
            run(  # NOSONAR(S4721) Resolved Git, repository patch passed after --
                git, "--git-dir", git_dir, "--work-tree", str(source), "apply", "--", str(patch), cwd=source,
            )


def launcher_scripts(bundle: tarfile.TarFile) -> dict[Path, bytes]:
    if bundle.pax_headers.get("comment") != LITE_REVISION:
        raise ValueError(f"Expected official Lite tools at {LITE_REVISION}")
    paths = {(LITE_DIR / name).as_posix(): LITE_DIR / name for name in LITE_FILES}
    scripts = {}
    for item in checked_members(bundle):
        path = paths.get(item.name)
        if path is None:
            continue
        if path in scripts or not item.isfile() or item.size > MAX_SCRIPT_BYTES:
            raise ValueError("Invalid Lite service library entry")
        with bundle.extractfile(item) as stream:
            scripts[path] = stream.read(MAX_SCRIPT_BYTES)
    if len(scripts) != len(paths):
        raise ValueError("Invalid Lite service library")
    return scripts


def stage_launcher(archive: Path, dest: Path) -> None:
    # Accept plain git archive output only. Check the same file descriptor we parse.
    with archive.open("rb") as source:
        if source.seek(0, 2) > MAX_LITE_BYTES:
            raise ValueError("Lite archive is too large")
        source.seek(0)
        with tarfile.TarFile(fileobj=source, mode="r") as bundle:
            scripts = launcher_scripts(bundle)
    for path, content in scripts.items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as output:
            output.write(content)
    apply_series(dest / LITE_DIR, (PATCHES / "lite").glob("*.patch"))


def stage_services(archives: Path, repos: Path) -> None:
    kb_plugin = PATCHES.parents[4] / "swarm-kb-plugin/plugin/kb-manager"
    if not (kb_plugin / "frontend/dist/index.html").is_file():
        raise FileNotFoundError("Build swarm-kb-plugin/frontend before preparing Lite")
    for name in (*SERIES, *DEPENDENCIES):
        extract_source(archives, name, repos / name)
    prepare_manager(archives, repos / "control-plane")
    validate_gateway(repos / "agent-gateway")
    validate_dependencies(repos / "jiuwenswarm")
    plugins = repos / "plugins"
    shutil.copytree(kb_plugin, plugins / "kb-manager", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name, series in {**SERIES, "plugins": "plugins"}.items():
        source = repos / name
        normalize(source)
        apply_series(source, (PATCHES / series).glob("*.patch"))
    swarm = repos / "jiuwenswarm/jiuwenswarm"
    web = swarm / "channels/web"
    adapter = PATCHES.parents[4] / "desktop-enterprise/server"
    shutil.copyfile(PATCHES.parent / "desktop_api.py", web / "desktop_api.py")
    for module in ("desktop_mcp.py", "desktop_model.py", "enterprise_model_ticket.py"):
        shutil.copyfile(adapter / module, web / module)
    shutil.copyfile(adapter / "desktop_extension_skill.py", swarm / "server/runtime/desktop_extension_skill.py")
    apply_series(repos / "jiuwenswarm", PATCHES.glob("*frontend*.patch"))
    stage_login_assets(web / "frontend")
    apply_series(plugins, (PATCHES / "lite-plugins").glob("*.patch"))


def prepare(archives: Path, launcher: Path, checkout: Path) -> None:
    if checkout.exists() or checkout.is_symlink():
        raise FileExistsError(f"Choose a new Lite directory: {checkout}")
    checkout.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=checkout.parent) as staging:
        dest = Path(staging)
        stage_launcher(launcher, dest)
        stage_services(archives, dest / "run/repos")
        dest.rename(checkout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.archives, args.launcher, args.checkout)
