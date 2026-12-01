"""``python -m kb_auth.cli hash-password``: read a password without echo and print its scrypt hash."""

from __future__ import annotations

import getpass
import sys

from .users import hash_password


def main(argv: list[str]) -> int:
    if argv[1:] != ["hash-password"]:
        sys.stderr.write("usage: python -m kb_auth.cli hash-password\n")
        return 2
    first = getpass.getpass("password: ")
    if len(first) < 8:
        sys.stderr.write("use at least 8 characters\n")
        return 1
    if getpass.getpass("again: ") != first:
        sys.stderr.write("the two entries differ\n")
        return 1
    sys.stdout.write(hash_password(first) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
