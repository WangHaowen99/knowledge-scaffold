"""Relational connectors over SQLAlchemy: PostgreSQL (psycopg), MySQL (PyMySQL), SQL Server (pymssql).

Every statement passes the DataSwarm read-only guard first, runs in a transaction that is rolled back,
with the session set read-only where the database supports it, a statement timeout, and a row bound
(``fetchmany(limit + 1)`` tells whether rows were cut off). Statements go to the DB-API cursor without
parameters, so ``%`` and ``:`` in literals are not taken for placeholders; values are already rendered as
literals by sqlglot.
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError

from ..egress import EgressPolicy
from ..vendor.dataswarm.connection_options import pg_search_path_options
from ..vendor.dataswarm.database_scope import declared_database, validate_database_sql
from ..vendor.dataswarm.dialect_registry import is_system_schema, quote_ident, sqlglot_dialect
from ..vendor.dataswarm.errors import QueryValidationError
from ..vendor.dataswarm.sql_guard import validate_read_only_sql
from .base import Check, ConnectorFailure, Limits, Result, Source, plain, safe_message
from .kinds import RELATIONAL, TYPES

DRIVERS = {"postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql", "sqlserver": "mssql+pymssql"}
SYSTEM_TABLE_PREFIXES = ("pg_", "sql_", "sys")
# privileges that make a MySQL account writable (SHOW GRANTS)
MYSQL_WRITE_PRIVILEGES = re.compile(
    r"\b(ALL PRIVILEGES|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|INDEX|TRIGGER|EVENT|FILE|SUPER)\b")

PG_READONLY_SQL = """
SELECT
  (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS superuser,
  has_database_privilege(current_database(), 'CREATE') AS create_schema,
  EXISTS (SELECT 1 FROM pg_namespace n
          WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND left(n.nspname, 3) <> 'pg_'
            AND has_schema_privilege(n.oid, 'CREATE')) AS create_table,
  EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
            AND left(n.nspname, 3) <> 'pg_'
            AND has_table_privilege(c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')) AS write_table
"""
MSSQL_READONLY_SQL = """
SELECT IS_SRVROLEMEMBER('sysadmin') AS sysadmin, IS_ROLEMEMBER('db_owner') AS db_owner,
  IS_ROLEMEMBER('db_datawriter') AS datawriter, IS_ROLEMEMBER('db_ddladmin') AS ddladmin,
  HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'INSERT') AS db_insert,
  HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'UPDATE') AS db_update,
  HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'DELETE') AS db_delete,
  HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'CREATE TABLE') AS db_create,
  (SELECT COUNT(*) FROM sys.tables t
   WHERE HAS_PERMS_BY_NAME(QUOTENAME(SCHEMA_NAME(t.schema_id)) + '.' + QUOTENAME(t.name), 'OBJECT', 'INSERT') = 1
      OR HAS_PERMS_BY_NAME(QUOTENAME(SCHEMA_NAME(t.schema_id)) + '.' + QUOTENAME(t.name), 'OBJECT', 'UPDATE') = 1
      OR HAS_PERMS_BY_NAME(QUOTENAME(SCHEMA_NAME(t.schema_id)) + '.' + QUOTENAME(t.name), 'OBJECT', 'DELETE') = 1
  ) AS writable_tables
"""


def guard_type(source_type: str) -> str:
    """The source type the DataSwarm guard and dialect table know ("sqlite" only in tests)."""
    return source_type


def dialect_of(source_type: str) -> str:
    return sqlglot_dialect(guard_type(source_type))


class SqlConnector:
    kind = RELATIONAL

    def __init__(self, source: Source, *, limits: Limits, policy: EgressPolicy | None = None,
                 engine_factory: Callable[[], Engine] | None = None) -> None:
        self.source = source
        self.limits = limits
        self.policy = policy
        self._engine_factory = engine_factory
        self._engine: Engine | None = None

    # ---- engine ----
    @property
    def dialect(self) -> str:
        return dialect_of(self.source.type)

    @property
    def schema_name(self) -> str | None:
        value = str(self.source.config.get("schema") or "").strip()
        if value:
            return value
        return "dbo" if self.source.type == "sqlserver" else None

    def _build_engine(self) -> Engine:
        cfg, kind = self.source.config, self.source.type
        if kind not in DRIVERS:
            raise ConnectorFailure(f"不支持的关系库类型：{kind}")
        port = int(cfg.get("port") or TYPES[kind]["default_port"])
        if self.policy is None:
            raise ConnectorFailure("没有出口策略，不能连接")
        target = self.policy.resolve(str(cfg.get("host") or ""), port)
        timeout = self.limits.statement_timeout_s
        connect_args: dict[str, Any]
        host = target.address
        if kind == "postgresql":
            options = f"-c statement_timeout={timeout * 1000} -c default_transaction_read_only=on"
            try:
                search_path = pg_search_path_options(cfg.get("schema"))
            except ValueError as exc:
                raise ConnectorFailure(str(exc)) from exc
            if search_path:
                options = f"{options} {search_path}"
            # keep the name for TLS verification, connect to the checked address
            host = target.host
            connect_args = {"connect_timeout": self.limits.connect_timeout_s, "options": options,
                            "application_name": "onto-data", "hostaddr": target.address}
        elif kind == "mysql":
            connect_args = {"connect_timeout": self.limits.connect_timeout_s, "read_timeout": timeout + 5,
                            "write_timeout": timeout + 5, "charset": "utf8mb4"}
        else:
            connect_args = {"login_timeout": self.limits.connect_timeout_s, "timeout": timeout, "charset": "UTF-8"}
        url = URL.create(DRIVERS[kind], username=str(cfg.get("user") or ""),
                         password=self.source.secrets.get("password") or None, host=host, port=port,
                         database=str(cfg.get("database") or "") or None)
        engine = create_engine(url, connect_args=connect_args, pool_size=4, max_overflow=0, pool_timeout=10,
                               pool_pre_ping=True, pool_recycle=1800, hide_parameters=True)
        if kind == "mysql":
            event.listen(engine, "connect", _mysql_session(timeout))
        return engine

    def engine(self) -> Engine:
        if self._engine is None:
            self._engine = self._engine_factory() if self._engine_factory else self._build_engine()
            if self._engine.dialect.name == "sqlite":
                event.listen(self._engine, "connect", _sqlite_session)
        return self._engine

    def close(self) -> None:
        if self._engine is not None and self._engine_factory is None:
            self._engine.dispose()
        self._engine = None

    # ---- statements ----
    def guard(self, sql: str, *, scope: bool = True) -> str:
        try:
            checked = validate_read_only_sql(sql, source_type=guard_type(self.source.type))
            database = declared_database(self.source.type, self.source.config) if scope else None
            if database:
                validate_database_sql(checked, self.source.type, database)
        except QueryValidationError as exc:
            raise ConnectorFailure(f"语句没有通过只读检查：{exc}") from exc
        return checked

    def run(self, sql: str, *, limit: int | None = None, scope: bool = True) -> Result:
        statement = self.guard(sql, scope=scope)
        bound = min(int(limit or self.limits.max_rows), self.limits.max_rows)
        started = time.monotonic()
        try:
            with self.engine().connect() as conn:
                dbapi = conn.connection.dbapi_connection
                cursor = dbapi.cursor()
                try:
                    if conn.dialect.name == "sqlite":
                        cursor.execute("PRAGMA query_only = ON")
                    cursor.execute(statement)
                    columns = [d[0] for d in (cursor.description or [])]
                    raw = cursor.fetchmany(bound + 1) if columns else []
                finally:
                    cursor.close()
                    dbapi.rollback()
        except SQLAlchemyError as exc:
            raise ConnectorFailure(f"数据库不可用：{safe_message(exc, self.source.secrets)}") from exc
        except Exception as exc:  # noqa: BLE001 - DB-API drivers raise their own error classes; report, don't crash
            raise ConnectorFailure(f"查询失败：{safe_message(exc, self.source.secrets)}") from exc
        rows = [{col: plain(val) for col, val in zip(columns, row)} for row in raw[:bound]]
        elapsed = int((time.monotonic() - started) * 1000)
        return Result(columns=columns, rows=rows, truncated=len(raw) > bound, statement=statement,
                      language="sql", elapsed_ms=elapsed)

    def scalar_row(self, sql: str, *, scope: bool = True) -> dict[str, Any]:
        result = self.run(sql, limit=1, scope=scope)
        return result.rows[0] if result.rows else {}

    def quote(self, name: str) -> str:
        return quote_ident(guard_type(self.source.type), name)

    def qualified(self, table: str) -> str:
        if self.schema_name and self.source.type != "sqlite":
            return f"{self.quote(self.schema_name)}.{self.quote(table)}"
        return self.quote(table)

    # ---- checks ----
    def test(self) -> list[Check]:
        checks: list[Check] = []
        started = time.monotonic()
        try:
            with self.engine().connect() as conn:
                conn.connection.dbapi_connection.rollback()
        except SQLAlchemyError as exc:
            message = safe_message(exc, self.source.secrets)
            auth_failed = _looks_like_auth_error(message)
            checks.append(Check("reach", auth_failed, "已连通" if auth_failed else f"连不上：{message}"))
            checks.append(Check("auth", False, f"登录失败：{message}" if auth_failed else "没有执行"))
            return checks
        checks.append(Check("reach", True, f"已连通 · {int((time.monotonic() - started) * 1000)} ms"))
        checks.append(Check("auth", True, "登录成功"))
        checks.append(self._readonly_check())
        try:
            schema = self.schema(max_tables=500)
            columns = sum(len(t["columns"]) for t in schema["tables"])
            checks.append(Check("schema", True, f"{len(schema['tables'])} 张表 · {columns} 个字段"))
        except ConnectorFailure as exc:
            checks.append(Check("schema", False, exc.message))
        return checks

    def _readonly_check(self) -> Check:
        try:
            writable = self.writable_reasons()
        except ConnectorFailure as exc:
            return Check("readonly", False, f"查不了账号权限：{exc.message}")
        if writable:
            return Check("readonly", False, "账号能写：" + "、".join(writable) + "。请换一个只读账号")
        return Check("readonly", True, "只读账号")

    def writable_reasons(self) -> list[str]:
        kind = self.source.type
        if kind == "postgresql":
            row = self.scalar_row(PG_READONLY_SQL, scope=False)
            labels = {"superuser": "超级用户", "create_schema": "能建模式", "create_table": "能建表",
                      "write_table": "能改表数据"}
            return [label for key, label in labels.items() if row.get(key)]
        if kind == "mysql":
            grants = self.run("SHOW GRANTS FOR CURRENT_USER()", limit=100, scope=False)
            found: list[str] = []
            for row in grants.rows:
                for value in row.values():
                    found.extend(_mysql_write_privileges(str(value)))
            return sorted(set(found))
        if kind == "sqlserver":
            row = self.scalar_row(MSSQL_READONLY_SQL, scope=False)
            labels = {"sysadmin": "sysadmin", "db_owner": "db_owner", "datawriter": "db_datawriter",
                      "ddladmin": "db_ddladmin", "db_insert": "INSERT", "db_update": "UPDATE", "db_delete": "DELETE",
                      "db_create": "CREATE TABLE", "writable_tables": "能改表数据"}
            return [label for key, label in labels.items() if row.get(key)]
        return []

    # ---- schema ----
    def schema(self, max_tables: int = 500) -> dict[str, Any]:
        try:
            insp = inspect(self.engine())
            schema = self.schema_name if self.source.type != "sqlite" else None
            names = [n for n in sorted(insp.get_table_names(schema=schema)) if not _system_table(n)]
            names = names[:max_tables]
            estimates = self._row_estimates(names)
            tables = [self._table(insp, name, schema, estimates.get(name)) for name in names]
        except SQLAlchemyError as exc:
            raise ConnectorFailure(f"读不了表结构：{safe_message(exc, self.source.secrets)}") from exc
        if schema and is_system_schema(guard_type(self.source.type), schema):
            tables = []
        return {"kind": RELATIONAL, "tables": tables}

    def _table(self, insp: Any, name: str, schema: str | None, estimate: int | None) -> dict[str, Any]:
        columns = []
        for col in insp.get_columns(name, schema=schema):
            columns.append({"name": col["name"], "type": str(col.get("type")), "comment": col.get("comment") or "",
                            "nullable": bool(col.get("nullable", True))})
        try:
            comment = (insp.get_table_comment(name, schema=schema) or {}).get("text") or ""
        except (NotImplementedError, SQLAlchemyError):
            comment = ""
        pk = (insp.get_pk_constraint(name, schema=schema) or {}).get("constrained_columns") or []
        fks = []
        for fk in insp.get_foreign_keys(name, schema=schema):
            fks.append({"columns": fk.get("constrained_columns") or [], "ref_table": fk.get("referred_table"),
                        "ref_columns": fk.get("referred_columns") or []})
        return {"name": name, "comment": comment, "row_estimate": estimate, "primary_key": list(pk),
                "columns": columns, "foreign_keys": fks}

    def _row_estimates(self, names: list[str]) -> dict[str, int | None]:
        kind = self.source.type
        found: dict[str, int | None] = {}
        try:
            if kind == "postgresql":
                schema = self.schema_name or "public"
                sql = ("SELECT c.relname AS name, c.reltuples AS n FROM pg_class c JOIN pg_namespace s "
                       f"ON s.oid = c.relnamespace WHERE c.relkind IN ('r', 'p') AND s.nspname = '{_literal(schema)}'")
                found = {r["name"]: _int_or_none(r["n"]) for r in self.run(sql, limit=1000, scope=False).rows}
            elif kind == "mysql":
                sql = ("SELECT TABLE_NAME AS name, TABLE_ROWS AS n FROM information_schema.TABLES "
                       "WHERE TABLE_SCHEMA = DATABASE()")
                found = {r["name"]: _int_or_none(r["n"]) for r in self.run(sql, limit=1000, scope=False).rows}
            elif kind == "sqlserver":
                sql = ("SELECT t.name AS name, SUM(p.rows) AS n FROM sys.tables t JOIN sys.partitions p "
                       "ON p.object_id = t.object_id AND p.index_id IN (0, 1) "
                       f"WHERE SCHEMA_NAME(t.schema_id) = '{_literal(self.schema_name or 'dbo')}' GROUP BY t.name")
                found = {r["name"]: _int_or_none(r["n"]) for r in self.run(sql, limit=1000, scope=False).rows}
        except ConnectorFailure:
            found = {}
        for name in names:
            if found.get(name) is None and len(names) <= 50:
                found[name] = self._count(name)
        return found

    def _count(self, table: str) -> int | None:
        try:
            row = self.scalar_row(f"SELECT COUNT(*) AS n FROM {self.qualified(table)}")
        except ConnectorFailure:
            return None
        return _int_or_none(row.get("n"))

    def sample(self, table: str, columns: list[str], limit: int) -> Result:
        cols = ", ".join(self.quote(c) for c in columns) if columns else "*"
        sql = f"SELECT {cols} FROM {self.qualified(table)}"
        return self.run(sql, limit=max(1, min(int(limit), 50)))


def _literal(value: str) -> str:
    return str(value).replace("'", "''")


def _int_or_none(value: Any) -> int | None:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _system_table(name: str) -> bool:
    return name.lower().startswith(("sqlite_",))


def _looks_like_auth_error(message: str) -> bool:
    lowered = message.lower()
    words = ("password authentication failed", "access denied", "login failed", "authentication", "28p01", "1045")
    return any(w in lowered for w in words)


def _mysql_write_privileges(grant: str) -> list[str]:
    head = grant.split(" ON ", 1)[0].upper()
    if not head.startswith("GRANT"):
        return []
    return [m.group(1) for m in MYSQL_WRITE_PRIVILEGES.finditer(head)]


def _mysql_session(timeout_s: int) -> Callable[[Any, Any], None]:
    def setup(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("SET SESSION TRANSACTION READ ONLY")
            try:
                cursor.execute(f"SET SESSION MAX_EXECUTION_TIME = {int(timeout_s) * 1000}")
            except Exception:  # noqa: BLE001 - MariaDB has max_statement_time instead of MAX_EXECUTION_TIME
                cursor.execute(f"SET SESSION max_statement_time = {int(timeout_s)}")
        finally:
            cursor.close()
    return setup


def _sqlite_session(dbapi_connection: Any, _record: Any) -> None:
    dbapi_connection.execute("PRAGMA query_only = ON")
