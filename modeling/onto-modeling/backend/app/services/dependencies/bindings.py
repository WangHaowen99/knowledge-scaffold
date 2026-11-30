"""Capture only the mapping contract from an already verified, materialized release."""

import json
from pathlib import Path

from ..packs import contracts
from ..workspace.errors import WorkspaceError
from .references import dependency_name


def relative_path(dependency: str) -> str:
    return f".onto/bindings/{dependency_name(dependency)}.json"


def capture(root: Path, reference: dict) -> str:
    path = root / ".imported-package/mappings/object-data-mappings.json"
    tables = {}
    try:
        if path.exists():
            mappings = json.loads(path.read_text(encoding="utf-8"))
            if mappings.get("schema_version") != "0.1" or not isinstance(mappings.get("objects"), dict):
                raise ValueError("unsupported mapping contract")
            for item in mappings["objects"].values():
                for source in item["sources"]:
                    name = source["resource"]
                    if not isinstance(name, str) or not name.strip():
                        raise ValueError("invalid table name")
                    columns = tables.setdefault(name, [])
                    for field in source["fields"].values():
                        column = field["source_column"]
                        if not isinstance(column, str) or not column.strip():
                            raise ValueError("invalid source column")
                        if column not in columns:
                            columns.append(column)
                    if not columns:
                        raise ValueError("empty table contract")
        return contracts.default().load("inherited_tables").snapshot(reference, tables)
    except (OSError, KeyError, TypeError, AttributeError, UnicodeError, ValueError) as exc:
        raise WorkspaceError("公共版本的数据映射无法读取", 409, "dependency_metadata_unavailable") from exc
