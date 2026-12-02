"""``python -m kb_auth.cli hash-password``: read a password without echo and print its scrypt hash."""

from __future__ import annotations

import getpass
import logging
import sys
from typing import TextIO

from .users import hash_password


def _emit(stream: TextIO, message: str) -> None:
    """Write one line through logging, unformatted: the hash goes to stdout, messages to stderr."""
    logger = logging.getLogger("kb_auth.cli")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("%s", message)
    finally:
        logger.removeHandler(handler)
        handler.close()


def main(argv: list[str]) -> int:
    if argv[1:] != ["hash-password"]:
        _emit(sys.stderr, "usage: python -m kb_auth.cli hash-password")
        return 2
    first = getpass.getpass("password: ")
    if len(first) < 8:
        _emit(sys.stderr, "use at least 8 characters")
        return 1
    if getpass.getpass("again: ") != first:
        _emit(sys.stderr, "the two entries differ")
        return 1
    _emit(sys.stdout, hash_password(first))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
