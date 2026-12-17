"""Bind a fresh local Lite Gateway to a single Manager instance, following official seed_instance.py."""

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def bind(data: Path) -> None:
    manager = (data / "manager.db").resolve(strict=True)
    gateway = (data / "gateway.db").resolve(strict=True)
    with sqlite3.connect(manager.as_uri() + "?mode=ro", uri=True) as source:
        rows = source.execute("SELECT cluster_id, cluster_name, gateway_host FROM instance_info").fetchall()
    if len(rows) != 1 or not rows[0][0] or (rows[0][2] or "").rstrip("/") != "http://127.0.0.1:29000":
        raise ValueError("Expected exactly one local Lite cluster on 127.0.0.1:29000")
    cluster, name, _ = rows[0]
    with sqlite3.connect(gateway.as_uri() + "?mode=rw", uri=True) as target:
        target.execute("BEGIN IMMEDIATE")
        existing = target.execute("SELECT cluster_id FROM cluster_identity").fetchall()
        if existing == [(cluster,)]:
            return
        if existing:
            raise ValueError("Refusing to change the current Gateway binding")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        target.execute(
            "INSERT INTO cluster_identity (cluster_id,cluster_name,namespace,revision,data,created_at,updated_at) "
            "VALUES (?, ?, 'default', 1, NULL, ?, ?)", (cluster, name, now, now)
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    bind(parser.parse_args().checkout / "run/data")
