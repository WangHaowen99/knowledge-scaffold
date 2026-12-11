# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""Transfer selected private knowledge bases between two local gateway identities.

Preview with python -m kb_gateway.migrate_private_acl --db /data/access.db
--from-tenant SOURCE --from-owner OWNER --to-tenant DEST --to-owner USER
--kb-id ID (repeat for each selected knowledge base). Add --apply --backup PATH
to save a new snapshot and apply the entire list in a single transaction.
"""

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path


def plan(db, ids, source, target):
    pending, complete = [], []
    for kb_id in ids:
        row = db.execute(
            "SELECT tenant, owner, tenant_read, members FROM kb_access WHERE kb_id = ?", (kb_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"{kb_id}: no explicit ownership record")
        if row[2] != 0 or json.loads(row[3]) != []:
            raise ValueError(f"{kb_id}: shared or invalid access record")
        if row[:2] == target:
            complete.append(kb_id)
        elif row[:2] == source:
            pending.append(kb_id)
        else:
            raise ValueError(f"{kb_id}: tenant or owner does not match the requested source")
    return pending, complete


def backup_access(uri, destination):
    # Reserve a new private file. Never overwrite a previous snapshot or the live DB.
    os.close(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        # A second connection can read while the migration holds its write reservation.
        with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as reader:
            with closing(sqlite3.connect(destination)) as backup:
                reader.backup(backup)
                if backup.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("backup integrity check failed")
    except BaseException:
        destination.unlink()
        raise


def migrate(path, ids, source, target, *, apply=False, backup=None):
    if not ids or len(ids) != len(set(ids)) or any(not kb_id.strip() for kb_id in ids):
        raise ValueError("supply one or more distinct knowledge base IDs")
    if source == target or not all((*source, *target)):
        raise ValueError("supply distinct source and target identities with non-empty tenants and owners")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", target[1]):
        raise ValueError("invalid target owner ID")
    if apply != (backup is not None):
        raise ValueError("--apply and --backup must be supplied together")

    uri = path.resolve(strict=True).as_uri()
    mode = "rw" if apply else "ro"
    with closing(sqlite3.connect(f"{uri}?mode={mode}", uri=True, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        pending, complete = plan(db, ids, source, target)
        snapshot = None
        if apply and pending:
            backup_access(uri, backup)
            snapshot = str(backup)
            db.executemany(
                "UPDATE kb_access SET tenant=?, owner=?, updated_at=?, updated_by=? WHERE kb_id=?",
                [(*target, int(time.time()), "offline-acl-migration", kb_id) for kb_id in pending],
            )
    return {"action": "apply" if apply else "preview", "transfer": pending, "already_at_target": complete,
            "backup": snapshot}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--kb-id", action="append", dest="ids", required=True)
    for argument in ("--from-tenant", "--from-owner", "--to-tenant", "--to-owner"):
        parser.add_argument(argument, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path, help="new SQLite file for the pre-transfer ACLs")
    args = parser.parse_args()
    try:
        result = migrate(args.db, args.ids, (args.from_tenant, args.from_owner), (args.to_tenant, args.to_owner),
                         apply=args.apply, backup=args.backup)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Migration stopped: {exc}\n")
    output = logging.Logger("migrate_private_acl.output", logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info("%s", json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
