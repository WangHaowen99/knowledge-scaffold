"""Neo4j connector (official ``neo4j`` driver).

Every statement runs in a read transaction (``execute_read``; Neo4j rejects writes in read access mode)
with a transaction timeout, after a keyword guard on the Cypher text. The bolt address is resolved and
checked by the egress policy, and the driver's resolver pins the connection to that address.
"""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlsplit

from ..egress import EgressPolicy
from .base import Check, ConnectorFailure, Limits, Result, Source, plain, safe_message
from .kinds import GRAPH

SCHEMES = {"bolt", "bolt+s", "bolt+ssc", "neo4j", "neo4j+s", "neo4j+ssc"}
WRITE_ROLES = {"admin", "architect", "publisher", "editor"}
READ_ROLES = {"reader", "public"}
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`(?:[^`]|``)*`")
_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_WRITE_WORDS = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|FOREACH|LOAD\s+CSV|CALL|ALTER|GRANT|DENY|REVOKE|START|STOP|"
    r"TERMINATE|USE)\b", re.I)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")


class CypherGuardError(ConnectorFailure):
    pass


def guard_cypher(text: str) -> str:
    """Only plain MATCH/RETURN reads: no writes, procedures, subqueries that call out, or database switches."""
    body = _COMMENT.sub(" ", _STRING.sub("''", text or ""))
    if not body.strip():
        raise CypherGuardError("语句为空")
    if ";" in body.strip().rstrip(";"):
        raise CypherGuardError("只允许一条语句")
    found = _WRITE_WORDS.search(body)
    if found:
        raise CypherGuardError(f"语句没有通过只读检查：不允许 {found.group(1).upper()}")
    return text.strip().rstrip(";")


def quote_name(name: str) -> str:
    """A label, relationship type or property name in backticks (backticks inside are doubled)."""
    return "`" + str(name).replace("`", "``") + "`"


def parse_uri(uri: str) -> tuple[str, str, int]:
    parts = urlsplit((uri or "").strip())
    if parts.scheme not in SCHEMES or not parts.hostname:
        raise ConnectorFailure("地址要写成 bolt://主机:端口 或 neo4j://主机:端口")
    if parts.username or parts.password:
        raise ConnectorFailure("地址里不要带账号密码")
    return parts.scheme, parts.hostname, int(parts.port or 7687)


class GraphConnector:
    kind = GRAPH

    def __init__(self, source: Source, *, limits: Limits, policy: EgressPolicy | None = None,
                 driver: Any = None) -> None:
        self.source = source
        self.limits = limits
        self.policy = policy
        self._driver = driver
        self._own_driver = driver is None

    @property
    def database(self) -> str | None:
        return str(self.source.config.get("database") or "").strip() or None

    def driver(self) -> Any:
        if self._driver is None:
            import neo4j

            if self.policy is None:
                raise ConnectorFailure("没有出口策略，不能连接")
            scheme, host, port = parse_uri(str(self.source.config.get("uri") or ""))
            target = self.policy.resolve(host, port)

            def resolver(_address: Any) -> list[tuple[str, int]]:
                return [(target.address, target.port)]

            uri = f"{scheme}://{host}:{port}"
            auth = (str(self.source.config.get("user") or ""), self.source.secrets.get("password") or "")
            self._driver = neo4j.GraphDatabase.driver(
                uri, auth=auth, resolver=resolver, connection_timeout=self.limits.connect_timeout_s,
                max_connection_pool_size=4, connection_acquisition_timeout=10)
        return self._driver

    def close(self) -> None:
        if self._driver is not None and self._own_driver:
            self._driver.close()
        self._driver = None

    def run(self, cypher: str, params: dict[str, Any] | None = None, *, limit: int | None = None,
            guarded: bool = True, database: str | None = None) -> Result:
        import neo4j

        statement = guard_cypher(cypher) if guarded else cypher
        bound = min(int(limit or self.limits.max_rows), self.limits.max_rows)
        @neo4j.unit_of_work(timeout=float(self.limits.statement_timeout_s))
        def work(tx: Any) -> tuple[list[str], list[dict[str, Any]]]:
            result = tx.run(statement, params or {})
            keys = list(result.keys())
            records = []
            for record in result:
                records.append({k: plain(_value(record[k])) for k in keys})
                if len(records) > bound:
                    break
            return keys, records

        started = time.monotonic()
        try:
            with self.driver().session(database=database or self.database,
                                       default_access_mode=neo4j.READ_ACCESS) as session:
                columns, records = session.execute_read(work)
        except neo4j.exceptions.Neo4jError as exc:
            raise ConnectorFailure(f"查询失败：{safe_message(exc, self.source.secrets)}") from exc
        except neo4j.exceptions.DriverError as exc:
            raise ConnectorFailure(f"图数据库不可用：{safe_message(exc, self.source.secrets)}") from exc
        elapsed = int((time.monotonic() - started) * 1000)
        return Result(columns=columns, rows=records[:bound], truncated=len(records) > bound,
                      statement=statement, language="cypher", elapsed_ms=elapsed)

    def test(self) -> list[Check]:
        import neo4j

        started = time.monotonic()
        try:
            self.driver().verify_connectivity()
        except neo4j.exceptions.AuthError as exc:
            return [Check("reach", True, "已连通"),
                    Check("auth", False, f"登录失败：{safe_message(exc, self.source.secrets)}")]
        except (neo4j.exceptions.DriverError, neo4j.exceptions.Neo4jError, OSError) as exc:
            return [Check("reach", False, f"连不上：{safe_message(exc, self.source.secrets)}"),
                    Check("auth", False, "没有执行")]
        checks = [Check("reach", True, f"已连通 · {int((time.monotonic() - started) * 1000)} ms"),
                  Check("auth", True, "登录成功"), self._readonly_check()]
        try:
            schema = self.schema()
            checks.append(Check("schema", True,
                                f"节点 {len(schema['labels'])} 类 · 关系 {len(schema['relationships'])} 类"))
        except ConnectorFailure as exc:
            checks.append(Check("schema", False, exc.message))
        return checks

    def _readonly_check(self) -> Check:
        try:
            rows = self.run("SHOW CURRENT USER YIELD roles", limit=1, guarded=False, database="system").rows
        except ConnectorFailure:
            rows = []
        roles = rows[0].get("roles") if rows else None
        if roles is None:
            # Community edition has no roles; every session here is a read transaction, which Neo4j enforces
            return Check("readonly", True, "没有角色控制（社区版）；onto-data 只用只读事务访问")
        names = {str(r).lower() for r in roles}
        if names & WRITE_ROLES:
            roles = "、".join(sorted(names & WRITE_ROLES))
            return Check("readonly", False, f"账号能写（角色 {roles}）。请换只读账号")
        unknown = names - READ_ROLES
        if unknown:
            return Check("readonly", False, "确认不了自定义角色 " + "、".join(sorted(unknown)) + " 是否只读")
        return Check("readonly", True, "只读账号")

    def schema(self, max_tables: int = 500) -> dict[str, Any]:
        label_rows = self.run("CALL db.labels() YIELD label RETURN label", guarded=False).rows
        labels = [r["label"] for r in label_rows]
        type_rows = self.run("CALL db.relationshipTypes() YIELD relationshipType RETURN relationshipType",
                             guarded=False).rows
        types = [r["relationshipType"] for r in type_rows]
        labels, types = labels[:max_tables], types[:max_tables]
        node_props = self._properties("CALL db.schema.nodeTypeProperties() YIELD nodeLabels, propertyName "
                                      "RETURN nodeLabels AS owner, collect(DISTINCT propertyName) AS props")
        rel_props = self._properties("CALL db.schema.relTypeProperties() YIELD relType, propertyName "
                                     "RETURN relType AS owner, collect(DISTINCT propertyName) AS props")
        out_labels = []
        for label in labels:
            count = self.run(f"MATCH (n:{quote_name(label)}) RETURN count(n) AS n", limit=1).rows
            out_labels.append({"name": label, "count_estimate": count[0]["n"] if count else None,
                               "properties": sorted(node_props.get(label, []))})
        out_rels = []
        for rel in types:
            ends = self.run(f"MATCH (a)-[r:{quote_name(rel)}]->(b) RETURN DISTINCT labels(a) AS f, labels(b) AS t "
                            "LIMIT 5", limit=5).rows
            props = rel_props.get(f":`{rel}`", rel_props.get(rel, []))
            out_rels.append({"type": rel, "from": sorted({x for e in ends for x in e["f"]}),
                             "to": sorted({x for e in ends for x in e["t"]}), "properties": sorted(props)})
        return {"kind": GRAPH, "labels": out_labels, "relationships": out_rels}

    def _properties(self, cypher: str) -> dict[str, list[str]]:
        try:
            rows = self.run(cypher, guarded=False).rows
        except ConnectorFailure:
            return {}
        out: dict[str, list[str]] = {}
        for row in rows:
            owner = row.get("owner")
            props = [p for p in row.get("props") or [] if p]
            for name in owner if isinstance(owner, list) else [owner]:
                out.setdefault(str(name), []).extend(props)
        return out

    def sample(self, label: str, properties: list[str], limit: int) -> Result:
        if not _IDENT.match(label):
            raise ConnectorFailure("标签名不合法")
        bound = max(1, min(int(limit), 50))
        if properties:
            fields = ", ".join(f"n.{quote_name(p)} AS {quote_name(p)}" for p in properties)
            return self.run(f"MATCH (n:{quote_name(label)}) RETURN {fields} LIMIT {bound}", limit=bound)
        return self.run(f"MATCH (n:{quote_name(label)}) RETURN properties(n) AS n LIMIT {bound}", limit=bound)


def _value(value: Any) -> Any:
    """Nodes and relationships as their property maps."""
    items = getattr(value, "items", None)
    if callable(items) and hasattr(value, "element_id"):
        return dict(items())
    return value
