"""Initialize gateway service keys without a knowledge backend or database."""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import tempfile
from pathlib import Path

KEY_NAMES = ("KBS_PLUGIN_KEY", "KBS_MCP_KEY", "KBS_DA_KEY")


def bootstrap(out: Path, *, rotate: bool = False) -> int:
    """Preserve existing deployment keys unless rotation is explicitly requested."""
    if out.is_symlink() or (out.exists() and not out.is_file()):
        raise ValueError("key output must be a regular file")
    lines = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
    values: dict[str, str] = {}
    for line in lines:
        name, separator, value = line.partition("=")
        if separator and name.strip() in KEY_NAMES:
            name = name.strip()
            if name in values:
                raise ValueError("duplicate service key assignment")
            values[name] = value.strip()
    missing = [name for name in KEY_NAMES if rotate or not values.get(name)]
    if not missing:
        os.chmod(out, 0o600)
        return 0
    for name in missing:
        values[name] = secrets.token_urlsafe(32)
    retained = [line for line in lines if line.partition("=")[0].strip() not in KEY_NAMES]
    content = retained + [f"{name}={values[name]}" for name in KEY_NAMES]
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=out.parent,
                                         prefix=".gateway-keys-", delete=False) as handle:
            temporary = handle.name
            os.chmod(temporary, 0o600)
            handle.write("\n".join(content) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, out)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
    return len(missing)


def main() -> None:
    parser = argparse.ArgumentParser(prog="kb-gateway")
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser("bootstrap")
    boot.add_argument("--out", type=Path, required=True)
    boot.add_argument("--rotate", action="store_true")
    args = parser.parse_args()
    count = bootstrap(args.out, rotate=args.rotate)
    # A private CLI logger keeps the result visible without changing host logging.
    output = logging.Logger("kb_gateway.bootstrap", level=logging.INFO)
    handler = logging.StreamHandler()
    output.addHandler(handler)
    try:
        output.info("Gateway service key initialization complete; %d keys created or rotated.", count)
    finally:
        output.removeHandler(handler)
        handler.close()


if __name__ == "__main__":
    main()
