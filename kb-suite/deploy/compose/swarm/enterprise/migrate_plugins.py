"""Replace plugin code in one persistent profile; leave sessions and documents alone."""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import shutil
import tempfile


def migrate(source: Path, profile: Path) -> None:
    source = source.resolve(strict=True)
    plugin = source / "kb-manager"
    if not (plugin / "extension.yaml").is_file():
        raise ValueError("kb-manager manifest is missing from the new image")
    if any(path.is_symlink() for path in plugin.rglob("*")) or plugin.is_symlink():
        raise ValueError("plugin source must not contain symbolic links")
    if profile.is_symlink():
        raise ValueError("profile must not be a symbolic link")
    profile.mkdir(parents=True, exist_ok=True)
    profile = profile.resolve(strict=True)
    for name in ("kb-manager", "da-analyst"):
        target = profile / name
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise ValueError("plugin target must be a regular directory")
    stage = Path(tempfile.mkdtemp(prefix=".plugin-stage-", dir=profile.parent))
    backup = None
    moved = []
    try:
        shutil.copytree(plugin, stage / "kb-manager")
        backup = Path(tempfile.mkdtemp(prefix=".retired-plugin-code-", dir=profile.parent))
        for name in ("kb-manager", "da-analyst"):
            target = profile / name
            if target.exists():
                os.replace(target, backup / name)
                moved.append(name)
        os.replace(stage / "kb-manager", profile / "kb-manager")
    except BaseException:
        for name in reversed(moved):
            os.replace(backup / name, profile / name)
        raise
    finally:
        shutil.rmtree(stage)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("/opt/enterprise-plugins"))
    parser.add_argument("--profile", type=Path,
                        default=Path("/home/app/.jiuwenswarm/profile/application_plugins"))
    args = parser.parse_args()
    migrate(args.source, args.profile)
    # This command owns its output, not the logging policy of the calling process.
    output = logging.Logger("enterprise.plugins.migrate", level=logging.INFO)
    handler = logging.StreamHandler()
    output.addHandler(handler)
    try:
        output.info("Staged kb-manager; retired standalone plugin is absent from this profile.")
    finally:
        output.removeHandler(handler)
        handler.close()


if __name__ == "__main__":
    main()
