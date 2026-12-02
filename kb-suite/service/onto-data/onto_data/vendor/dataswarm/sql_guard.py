# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except
# in compliance with the License. You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software distributed under the License
# is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express
# or implied. See the License for the specific language governing permissions and limitations under
# the License.
#
# Copied from openJiuwen DataSwarm (jiuwenswarm/channels/web/dataagent/connectors/sql_guard.py).
# Modified for kb-suite onto-data: import paths changed to this package; the DuckDB write-statement
# parser (parse_write_sql) removed because onto-data never writes.
"""统一的只读 SQL 校验与写入语句白名单校验。

只读护栏（validate_read_only_sql）按数据源 source_type 查
dialect_registry 选 sqlglot 方言解析——duckdb 文件源 / MySQL 协议族 /
pg / sqlite 各按其语法判定，MySQL 协议族的反引号标识符不再被
duckdb 方言误拒（方言收敛批次 2-G9）。
"""

from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from .dialect_registry import sqlglot_dialect as _sqlglot_dialect

from .errors import QueryValidationError


_LEADING_COMMENT_RE = re.compile(r"^(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/)*", re.S)
_READ_ONLY = {"SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "PRAGMA"}

# DuckDB runs inside the service process, so whatever file, URL or database it
# can open is readable through SQL. Source data is already exposed as the views
# and tables the connector prepares; a query must not open anything else, run
# SQL hidden in a string, or read the process environment and stored secrets.
_DUCKDB_EXTERNAL_TABLE_FUNCTION = re.compile(
    r"^(?:read_\w+|\w+_scan|glob|sniff_csv|parquet_\w+|iceberg_\w+|delta_\w+|query|query_table|duckdb_secrets)$",
    re.IGNORECASE,
)
_DUCKDB_EXTERNAL_SCALAR_FUNCTION = {"getenv"}
# A quoted path or URL in FROM makes DuckDB scan that file directly.
_DUCKDB_FILE_REFERENCE = re.compile(
    r"[/\\]|\.(?:csv|tsv|txt|parquet|json|jsonl|ndjson|xlsx|xls|db|duckdb|sqlite|arrow|avro)(?:\.\w+)?$",
    re.IGNORECASE,
)


def _dialect_read(source_type: str) -> str:
    """source_type → sqlglot read 方言。

    duckdb 引擎固定 duckdb；sqlalchemy 引擎按 source_type 查 registry
    （csv/parquet 等文件源不会走到这——manager.py 已按 engine 分流）。
    """
    if source_type == "duckdb":
        return "duckdb"
    return _sqlglot_dialect(source_type)


def validate_read_only_sql(
    sql: str, max_length: int = 100_000, source_type: str = "duckdb"
) -> str:
    if not isinstance(sql, str) or not sql.strip():
        raise QueryValidationError("sql is required")
    if len(sql) > max_length:
        raise QueryValidationError("sql is too long")
    normalized = _LEADING_COMMENT_RE.sub("", sql).strip()
    try:
        statements = [
            s for s in sqlglot.parse(normalized, read=_dialect_read(source_type))
            if s is not None
        ]
    except ParseError as exc:
        raise QueryValidationError(f"SQL parse error: {exc}") from exc
    if len(statements) != 1:
        raise QueryValidationError("multiple SQL statements are not allowed")
    stmt = statements[0]
    first_word = normalized.split(None, 1)[0].upper() if normalized else ""
    # Parenthesized SELECT/UNION roots are queries too. A lexical first word
    # cannot classify these; retain the metadata allowlist for non-query ASTs.
    if not isinstance(stmt, exp.Query) and first_word not in _READ_ONLY:
        raise QueryValidationError("only read-only SQL is allowed")
    write_nodes = (
        exp.Alter, exp.Copy, exp.Create, exp.Delete, exp.Drop, exp.Insert,
        exp.LoadData, exp.Merge, exp.TruncateTable, exp.Update, exp.Into,
    )
    if any(isinstance(node, write_nodes) for node in stmt.walk()):
        raise QueryValidationError("write operations are not allowed")
    if _dialect_read(source_type) == "duckdb":
        _reject_duckdb_external_access(stmt)
    return normalized[:-1].rstrip() if normalized.endswith(";") else normalized


def _function_name(node: exp.Func) -> str:
    return (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()


def _reject_duckdb_external_access(stmt: exp.Expression) -> None:
    for table in stmt.find_all(exp.Table):
        target = table.this
        if isinstance(target, exp.Func) and _DUCKDB_EXTERNAL_TABLE_FUNCTION.match(_function_name(target)):
            raise QueryValidationError(
                f"{_function_name(target)}() reads outside the data source; query the source's tables instead")
        if (isinstance(target, exp.Identifier) and not table.args.get("db")
                and _DUCKDB_FILE_REFERENCE.search(target.name)):
            raise QueryValidationError("file paths cannot be queried directly; query the source's tables instead")
    for func in stmt.find_all(exp.Func):
        if _function_name(func) in _DUCKDB_EXTERNAL_SCALAR_FUNCTION:
            raise QueryValidationError(f"{_function_name(func)}() is not allowed")
