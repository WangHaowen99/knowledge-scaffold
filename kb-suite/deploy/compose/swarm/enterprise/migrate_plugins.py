"""Replace plugin code in one persistent profile; leave sessions and documents alone."""
from __future__ import annotations

import argparse
from html.parser import HTMLParser
import logging
import os
from pathlib import Path
import shutil
import tempfile


class PageAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.scripts = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "script" and attributes.get("src"):
            self.scripts.append(attributes["src"])
        if tag == "link" and attributes.get("rel") in {"stylesheet", "modulepreload"}:
            self.links.append(attributes.get("href") or "")


def validate_plugin(plugin: Path) -> None:
    if not (plugin / "extension.yaml").is_file():
        raise ValueError("kb-manager manifest is missing from the new image")
    if any(path.is_symlink() for path in plugin.rglob("*")) or plugin.is_symlink():
        raise ValueError("plugin source must not contain symbolic links")
    dist = plugin / "frontend/dist"
    entry = dist / "index.html"
    if not entry.is_file():
        raise ValueError("kb-manager is missing frontend/dist/index.html")
    assets = PageAssets()
    assets.feed(entry.read_text(encoding="utf-8"))
    assets.close()
    if not assets.scripts:
        raise ValueError("kb-manager page has no script entry")
    for name in [*assets.scripts, *assets.links]:
        asset = dist / name
        if not asset.resolve().is_relative_to(dist.resolve()) or not asset.is_file() or not asset.stat().st_size:
            raise ValueError(f"kb-manager frontend asset missing or invalid: {name}")


def migrate(source: Path, profile: Path) -> None:
    plugin = source.resolve(strict=True) / "kb-manager"
    validate_plugin(plugin)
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
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--profile", type=Path,
                        default=Path("/home/app/.jiuwenswarm/profile/application_plugins"))
    args = parser.parse_args()
    if args.check_only:
        validate_plugin(args.source / "kb-manager")
        return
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
