"""``python -m kb_auth.cli hash-password``: read a password without echo and print its scrypt hash."""

from __future__ import annotations

import getpass
import sys

from .users import hash_password


def main(argv: list[str]) -> int:
    if argv[1:] != ["hash-password"]:
        print("usage: python -m kb_auth.cli hash-password", file=sys.stderr)
        return 2
    first = getpass.getpass("password: ")
    if len(first) < 8:
        print("use at least 8 characters", file=sys.stderr)
        return 1
    if getpass.getpass("again: ") != first:
        print("the two entries differ", file=sys.stderr)
        return 1
    print(hash_password(first))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
