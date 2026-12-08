"""Pinned dependency table contracts, without source documents or row values."""

from __future__ import annotations

import json
import re
from pathlib import Path

REFERENCE_KEYS = ("ontology_id", "release_id", "version", "digest")
BINDINGS_DIR = ".onto/bindings"


def snapshot(reference: dict, tables: dict) -> str:
    return json.dumps({"format": 1, "reference": {key: reference[key] for key in REFERENCE_KEYS},
                       "tables": tables}, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def read(root: Path) -> dict[str, list[str]]:
    lock_path = root / ".onto/deps.lock"
    if not lock_path.exists():
        return {}
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        if lock.get("format") != 1 or not isinstance(lock.get("deps"), dict) or len(lock["deps"]) > 1:
            raise ValueError("invalid dependency lock")
        tables = {}
        for name, reference in lock["deps"].items():
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
                raise ValueError("invalid dependency name")
            path = root / BINDINGS_DIR / (name + ".json")
            if any(parent.is_symlink() for parent in (root / ".onto", path.parent, path)):
                raise ValueError("unsafe dependency contract")
            if not path.exists():
                continue  # Earlier projects retain their existing binding checks.
            record = json.loads(path.read_text(encoding="utf-8"))
            if (record.get("format") != 1
                    or record.get("reference") != {key: reference[key] for key in REFERENCE_KEYS}
                    or not isinstance(record.get("tables"), dict)):
                raise ValueError("dependency contract does not match the pinned release")
            for table, columns in record["tables"].items():
                invalid_table = not isinstance(table, str) or not table.strip()
                invalid_columns = invalid_table or not isinstance(columns, list) or not columns
                if (invalid_columns or any(not isinstance(c, str) or not c.strip() for c in columns) or len(set(columns)) != len(columns)):
                    raise ValueError("invalid inherited table columns")
                tables[table] = columns
        return tables
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("继承数据映射与固定公共版本不一致，请恢复依赖快照") from exc


def merge(root: Path, local: dict[str, list[str]]) -> dict[str, list[str]]:
    """A local replacement owns the entire header; removed columns stay removed."""
    names = {name.casefold() for name in local}
    return {**{name: columns for name, columns in read(root).items() if name.casefold() not in names}, **local}
