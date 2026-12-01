"""Statements from a mapping, built as sqlglot syntax trees (or Cypher with parameters), never by a model.

An object's query starts at its primary table and brings in each detail table by its join key:
- ``pick: latest`` — the newest row per key (``ROW_NUMBER() OVER (PARTITION BY key ORDER BY order_by DESC)``),
  as of the end of the time range;
- ``pick: series`` — every row in the time range, so one object gives one row per point in time;
- a related object's identifying attribute (``换热站.站号``) filters through the relation's join key.

Output columns are the attribute keys (the names the consumer's mapping file uses), the series time as
``时间``, and hidden key columns (``__k0``…) the trial query uses to see fan-out. A sum or average keeps every
attribute column: the numeric ones asked for (``Args.measures``; none named → every numeric one) carry the
total, the rest are null — the consumer refuses an answer whose schema lacks a field it asked for.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from sqlglot import exp

from onto_kit.errors import ApiError

from ..mapping.model import is_mapped, primary_table
from ..vendor.dataswarm.dialect_registry import BOOL, NUMERIC, TIME, logical_type

TIME_FIELD = "时间"
HIDDEN_PREFIX = "__k"
AGGREGATES = ("none", "sum", "avg", "latest")
MAX_FILTER_TEXT = 200
TYPE_NAMES = {NUMERIC: "number", TIME: "datetime", BOOL: "boolean"}
DEF_TYPES = {"number": "number", "integer": "number", "int": "number", "float": "number", "decimal": "number",
             "double": "number", "数值": "number", "数字": "number", "整数": "number", "date": "datetime",
             "datetime": "datetime", "time": "datetime", "timestamp": "datetime", "日期": "datetime",
             "时间": "datetime", "boolean": "boolean", "bool": "boolean", "布尔": "boolean"}


@dataclass
class Args:
    filters: dict[str, Any] = field(default_factory=dict)
    time_from: str | None = None
    time_to: str | None = None
    aggregate: str = "none"
    group_by: str = "none"
    limit: int = 100
    offset: int = 0
    # the attributes a sum or average totals; empty → every numeric attribute
    measures: tuple[str, ...] = ()


@dataclass
class OutField:
    name: str
    type: str
    unit: str = ""
    table: str = ""
    hidden: bool = False

    def schema(self) -> dict[str, Any]:
        out = {"name": self.name, "type": self.type}
        if self.unit:
            out["unit"] = self.unit
        return out


@dataclass
class Plan:
    object: str
    connector_id: str
    language: str
    statement: str
    fields: list[OutField]
    params: dict[str, Any] = field(default_factory=dict)
    series_tables: list[str] = field(default_factory=list)
    joins: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def visible(self) -> list[OutField]:
        return [f for f in self.fields if not f.hidden]

    @property
    def keys(self) -> list[str]:
        return [f.name for f in self.fields if f.hidden]

    @property
    def time_field(self) -> str | None:
        return TIME_FIELD if any(f.name == TIME_FIELD for f in self.fields) else None


def parse_args(raw: dict[str, Any] | None, *, limit: int, offset: int = 0) -> Args:
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ApiError("bad_request", "arguments 要是对象")
    filters = raw.get("filters") or {}
    if not isinstance(filters, dict):
        raise ApiError("bad_request", "filters 要是对象")
    time_range = raw.get("time_range") or {}
    if not isinstance(time_range, dict):
        raise ApiError("bad_request", "time_range 要是对象")
    aggregate = str(raw.get("aggregate") or "none")
    if aggregate not in AGGREGATES:
        raise ApiError("bad_request", f"aggregate 只能是 {'、'.join(AGGREGATES)}")
    group_by = str(raw.get("group_by") or "none")
    if group_by not in ("none", "time"):
        raise ApiError("bad_request", "group_by 只能是 none 或 time")
    return Args(filters={str(k): _filter_value(v) for k, v in filters.items()},
                time_from=_time_text(time_range.get("from")), time_to=_time_text(time_range.get("to")),
                aggregate=aggregate, group_by=group_by, limit=max(1, int(limit)), offset=max(0, int(offset)))


def _filter_value(value: Any) -> Any:
    if isinstance(value, list):
        if not value or len(value) > 100:
            raise ApiError("bad_request", "过滤值列表要有 1 到 100 项")
        return [_filter_value(v) for v in value]
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    text = str(value)
    if len(text) > MAX_FILTER_TEXT or any(ord(ch) < 32 for ch in text):
        raise ApiError("bad_request", "过滤值不合法")
    return text


def _time_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ApiError("bad_request", f"时间写成 ISO 8601：{value}") from exc
    if moment.tzinfo is not None:
        moment = moment.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def output_type(attr_def: dict[str, Any] | None, column_type: str, dialect: str) -> str:
    declared = DEF_TYPES.get(str((attr_def or {}).get("type") or "").strip().lower())
    if declared:
        return declared
    try:
        logical = logical_type(dialect, column_type)
    except ValueError:
        logical = ""
    return TYPE_NAMES.get(logical, "string")


# ---------------------------------------------------------------- SQL
def _ident(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


def _col(alias: str, name: str) -> exp.Column:
    return exp.Column(this=_ident(name), table=exp.to_identifier(alias))


def _table(name: str, schema: str | None, alias: str) -> exp.Table:
    return exp.Table(this=_ident(name), db=_ident(schema) if schema else None,
                     alias=exp.TableAlias(this=exp.to_identifier(alias)))


def _literal(value: Any) -> exp.Expression:
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    return exp.Literal.string(str(value))


def _eq(left: exp.Expression, value: Any) -> exp.Expression:
    if isinstance(value, list):
        return exp.In(this=left, expressions=[_literal(v) for v in value])
    return exp.EQ(this=left, expression=_literal(value))


def _and(conds: list[exp.Expression]) -> exp.Expression | None:
    if not conds:
        return None
    out = conds[0]
    for cond in conds[1:]:
        out = exp.And(this=out, expression=cond)
    return out


class SqlBuilder:
    """Builds one object's query for one dialect (``postgres``, ``mysql``, ``tsql``, ``sqlite``)."""

    def __init__(self, mapping: dict[str, Any], obj: dict[str, Any], *, dialect: str, schema: str | None,
                 column_types: dict[tuple[str, str], str]) -> None:
        self.mapping = mapping
        self.obj = obj
        self.dialect = dialect
        self.schema = schema
        self.column_types = column_types
        self.defs = {a["key"]: a for a in ((mapping.get("defs") or {}).get(obj["key"]) or {}).get("attributes") or []}
        self.alias: dict[str, str] = {}

    def _alias_of(self, qualified: str) -> exp.Column:
        table, column = qualified.split(".", 1)
        if table not in self.alias:
            raise ApiError("bad_request", f"关联键用到的表 {table} 没有连进来")
        return _col(self.alias[table], column)

    def build(self, args: Args) -> Plan:
        primary = primary_table(self.obj)
        if primary is None:
            raise ApiError("bad_request", f"对象「{self.obj['key']}」没有主表")
        self.alias = {primary["name"]: "t0"}
        query = exp.select().from_(_table(primary["name"], self.schema, "t0"))
        where: list[exp.Expression] = []
        series: list[str] = []
        time_expr: exp.Expression | None = None
        if primary.get("order_by"):
            time_expr = _col("t0", primary["order_by"])
            series.append(primary["name"])
            where.extend(_time_conds(time_expr, args))
        joins: dict[str, dict[str, Any]] = {}
        details = [t for t in self.obj["tables"] if t.get("role") != "primary"]
        for index, table in enumerate(details, start=1):
            joins[table["name"]] = table.get("join") or {}
            query, time_expr = self._join_detail(query, table, f"t{index}", args, where, series, time_expr)
        fields = self._fields(time_expr)
        query, filter_conds = self._filter_conds(query, args)
        where.extend(filter_conds)
        cond = _and(where)
        if cond is not None:
            query = query.where(cond)
        if args.aggregate in ("sum", "avg"):
            return self._aggregate(query, fields, time_expr, args, series, joins)
        key_exprs = [expr for f, expr in fields if f.hidden]
        query = query.select(*[exp.alias_(expr, f.name, quoted=True) for f, expr in fields])
        out_fields = [f for f, _ in fields]
        if args.aggregate == "latest" and time_expr is not None:
            return self._latest(query, out_fields, key_exprs, time_expr, args, series, joins)
        order = [*key_exprs, *([time_expr] if time_expr is not None else [])]
        if order:
            query = query.order_by(*[o.copy() for o in order])
        query = query.limit(args.limit + 1)
        if args.offset:
            query = query.offset(args.offset)
        return Plan(self.obj["key"], self.obj.get("connector_id", ""), "sql", query.sql(dialect=self.dialect),
                    out_fields, series_tables=series, joins=joins)

    def _join_detail(self, query: exp.Select, table: dict[str, Any], alias: str, args: Args,
                     where: list[exp.Expression], series: list[str],
                     time_expr: exp.Expression | None) -> tuple[exp.Select, exp.Expression | None]:
        join = table.get("join") or {}
        frm, to = list(join.get("from") or []), list(join.get("to") or [])
        if not frm or len(frm) != len(to):
            raise ApiError("bad_request", f"表 {table['name']} 没有关联键")
        left = [self._alias_of(c) for c in frm]
        right_cols = [c.split(".", 1)[1] for c in to]
        self.alias[table["name"]] = alias
        on = [exp.EQ(this=lc, expression=_col(alias, rc)) for lc, rc in zip(left, right_cols)]
        order_by = table.get("order_by")
        pick = table.get("pick") or "latest"
        if pick == "latest" and order_by:
            source = self._latest_subquery(table, alias, right_cols, order_by, args)
            on.append(exp.EQ(this=_col(alias, "__rn"), expression=exp.Literal.number(1)))
            return query.join(source, on=_and(on), join_type="left"), time_expr
        target = _table(table["name"], self.schema, alias)
        if pick == "series" and order_by:
            series.append(table["name"])
            own_time = _col(alias, order_by)
            if time_expr is not None:
                on.append(exp.EQ(this=own_time, expression=time_expr.copy()))
            else:
                time_expr = own_time
                where.extend(_time_conds(own_time, args))
        return query.join(target, on=_and(on), join_type="left"), time_expr

    def _latest_subquery(self, table: dict[str, Any], alias: str, keys: list[str], order_by: str,
                         args: Args) -> exp.Subquery:
        inner_alias = "d"
        needed = list(dict.fromkeys([*keys, order_by, *self._columns_of(table["name"])]))
        window = exp.Window(this=exp.RowNumber(), partition_by=[_col(inner_alias, k) for k in keys],
                            order=exp.Order(expressions=[exp.Ordered(this=_col(inner_alias, order_by), desc=True)]))
        inner = exp.select(*[_col(inner_alias, c) for c in needed], exp.alias_(window, "__rn", quoted=True))
        inner = inner.from_(_table(table["name"], self.schema, inner_alias))
        cond = _and(_time_conds(_col(inner_alias, order_by), args))
        if cond is not None:
            inner = inner.where(cond)
        return inner.subquery(alias)

    def _columns_of(self, table: str) -> list[str]:
        return [a["column"] for a in self.obj.get("attributes") or [] if is_mapped(a) and a.get("table") == table]

    def _fields(self, time_expr: exp.Expression | None) -> list[tuple[OutField, exp.Expression]]:
        out: list[tuple[OutField, exp.Expression]] = []
        names: set[str] = set()
        for attr in self.obj.get("attributes") or []:
            if not is_mapped(attr) or attr["table"] not in self.alias:
                continue
            ctype = self.column_types.get((attr["table"], attr["column"]), "")
            attr_def = self.defs.get(attr["key"])
            field_ = OutField(attr["key"], output_type(attr_def, ctype, self.dialect),
                              unit=str((attr_def or {}).get("unit") or ""), table=attr["table"])
            out.append((field_, _col(self.alias[attr["table"]], attr["column"])))
            names.add(attr["key"])
        if time_expr is not None and TIME_FIELD not in names:
            out.append((OutField(TIME_FIELD, "datetime"), time_expr.copy()))
        for index, column in enumerate(self._key_columns()):
            out.append((OutField(f"{HIDDEN_PREFIX}{index}", "string", hidden=True), _col("t0", column)))
        return out

    def _key_columns(self) -> list[str]:
        primary = primary_table(self.obj) or {}
        ident = next((a for a in self.obj.get("attributes") or [] if a["key"] == self.obj.get("identity")), None)
        if ident and is_mapped(ident) and ident["table"] == primary.get("name"):
            return [ident["column"]]
        keys = primary.get("key") or []
        if keys:
            return list(keys)
        return [a["column"] for a in self.obj.get("attributes") or []
                if is_mapped(a) and a["table"] == primary.get("name")][:3]

    def _filter_conds(self, query: exp.Select, args: Args) -> tuple[exp.Select, list[exp.Expression]]:
        conds: list[exp.Expression] = []
        attrs = {a["key"]: a for a in self.obj.get("attributes") or [] if is_mapped(a)}
        extra = 0
        for name, value in args.filters.items():
            if name in attrs and attrs[name]["table"] in self.alias:
                attr = attrs[name]
                conds.append(_eq(_col(self.alias[attr["table"]], attr["column"]), value))
                continue
            target, _, attr_key = name.partition(".")
            if not attr_key:
                raise ApiError("bad_request", f"不能按「{name}」过滤")
            query, cond, extra = self._related_filter(query, target, attr_key, value, extra)
            conds.append(cond)
        return query, conds

    def _related_filter(self, query: exp.Select, target_key: str, attr_key: str, value: Any,
                        extra: int) -> tuple[exp.Select, exp.Expression, int]:
        relations = self.mapping.get("relations") or []
        relation = next((r for r in relations if self._joins_to(r, target_key)), None)
        if relation is None:
            raise ApiError("bad_request", f"「{self.obj['key']}」和「{target_key}」之间没有配关联键")
        target = next((o for o in self.mapping.get("objects") or [] if o.get("key") == target_key), None)
        attr = next((a for a in (target or {}).get("attributes") or [] if a["key"] == attr_key and is_mapped(a)), None)
        if attr is None:
            raise ApiError("bad_request", f"「{target_key}」的「{attr_key}」没有映射")
        frm, to = relation["join"]["from"], relation["join"]["to"]
        target_col = f"{attr['table']}.{attr['column']}"
        if len(frm) == 1 and to[0] == target_col:
            return query, _eq(self._alias_of(frm[0]), value), extra
        alias = f"r{extra}"
        to_table = to[0].split(".", 1)[0]
        on = _and([exp.EQ(this=self._alias_of(f), expression=_col(alias, t.split(".", 1)[1])) for f, t in zip(frm, to)])
        query = query.join(_table(to_table, self.schema, alias), on=on, join_type="inner")
        if attr["table"] != to_table:
            raise ApiError("bad_request", f"「{target_key}.{attr_key}」不在关联到的表里")
        return query, _eq(_col(alias, attr["column"]), value), extra + 1

    def _joins_to(self, relation: dict[str, Any], target_key: str) -> bool:
        ends = (relation.get("source"), relation.get("target")) == (self.obj["key"], target_key)
        return ends and bool((relation.get("join") or {}).get("from"))

    def _aggregate(self, query: exp.Select, fields: list[tuple[OutField, exp.Expression]],
                   time_expr: exp.Expression | None, args: Args, series: list[str],
                   joins: dict[str, dict[str, Any]]) -> Plan:
        fn = exp.Sum if args.aggregate == "sum" else exp.Avg
        out_fields: list[OutField] = []
        select: list[exp.Expression] = []
        grouped = args.group_by == "time" and time_expr is not None
        if grouped:
            out_fields.append(OutField(TIME_FIELD, "datetime"))
            select.append(exp.alias_(time_expr.copy(), TIME_FIELD, quoted=True))
        numeric = [f.name for f, _ in fields if f.type == "number" and not f.hidden and f.name != TIME_FIELD]
        totals = [name for name in numeric if name in args.measures] or numeric
        if not totals:
            raise ApiError("bad_request", "这个对象没有可以汇总的数值属性")
        for field_, expr in fields:
            if field_.hidden or field_.name == TIME_FIELD:
                continue
            out_fields.append(field_)
            value = fn(this=expr) if field_.name in totals else exp.Null()
            select.append(exp.alias_(value, field_.name, quoted=True))
        query = query.select(*select)
        if grouped:
            query = query.group_by(time_expr.copy()).order_by(time_expr.copy())
            query = query.limit(args.limit + 1)
            if args.offset:
                query = query.offset(args.offset)
        return Plan(self.obj["key"], self.obj.get("connector_id", ""), "sql", query.sql(dialect=self.dialect),
                    out_fields, series_tables=series, joins=joins)

    def _latest(self, query: exp.Select, fields: list[OutField], key_exprs: list[exp.Expression],
                time_expr: exp.Expression, args: Args, series: list[str], joins: dict[str, dict[str, Any]]) -> Plan:
        window = exp.Window(this=exp.RowNumber(), partition_by=[k.copy() for k in key_exprs],
                            order=exp.Order(expressions=[exp.Ordered(this=time_expr.copy(), desc=True)]))
        inner = query.select(exp.alias_(window, "__rn", quoted=True))
        outer = exp.select(*[exp.Column(this=_ident(f.name), table=exp.to_identifier("q")) for f in fields])
        first_row = exp.EQ(this=exp.Column(this=_ident("__rn"), table=exp.to_identifier("q")),
                           expression=exp.Literal.number(1))
        outer = outer.from_(inner.subquery("q")).where(first_row)
        hidden = [exp.Column(this=_ident(f.name), table=exp.to_identifier("q")) for f in fields if f.hidden]
        if hidden:
            outer = outer.order_by(*hidden)
        outer = outer.limit(args.limit + 1)
        if args.offset:
            outer = outer.offset(args.offset)
        return Plan(self.obj["key"], self.obj.get("connector_id", ""), "sql", outer.sql(dialect=self.dialect),
                    fields, series_tables=series, joins=joins)


def _time_conds(column: exp.Expression, args: Args) -> list[exp.Expression]:
    conds: list[exp.Expression] = []
    if args.time_from:
        conds.append(exp.GTE(this=column.copy(), expression=exp.Literal.string(args.time_from)))
    if args.time_to:
        conds.append(exp.LT(this=column.copy(), expression=exp.Literal.string(args.time_to)))
    return conds


# ---------------------------------------------------------------- Cypher
def quote_name(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


def build_cypher(obj_key: str, item: dict[str, Any], args: Args, connector_id: str) -> Plan:
    """A node label's rows: ``MATCH (n:Label) WHERE n.prop = $f0 RETURN n.p AS name … SKIP $offset LIMIT $limit``."""
    label = str(item.get("target") or "").strip("():")
    if not label:
        raise ApiError("bad_request", "图映射没有节点标签")
    props: dict[str, str] = dict(item.get("properties") or {})
    if not props:
        props = {name: name for name in item.get("fields") or []}
    if not props:
        raise ApiError("bad_request", f"节点 {label} 没有可返回的属性")
    params: dict[str, Any] = {}
    conds = []
    for index, (name, value) in enumerate(args.filters.items()):
        prop = props.get(name)
        if prop is None:
            raise ApiError("bad_request", f"不能按「{name}」过滤")
        params[f"f{index}"] = value
        op = "IN" if isinstance(value, list) else "="
        conds.append(f"n.{quote_name(prop)} {op} $f{index}")
    where = f" WHERE {' AND '.join(conds)}" if conds else ""
    returns = ", ".join(f"n.{quote_name(prop)} AS {quote_name(name)}" for name, prop in props.items())
    first = quote_name(next(iter(props.values())))
    params.update({"offset": args.offset, "limit": args.limit + 1})
    statement = (f"MATCH (n:{quote_name(label)}){where} RETURN {returns}, elementId(n) AS `{HIDDEN_PREFIX}0` "
                 f"ORDER BY n.{first} SKIP $offset LIMIT $limit")
    fields = [OutField(name, "string") for name in props]
    fields.append(OutField(f"{HIDDEN_PREFIX}0", "string", hidden=True))
    return Plan(obj_key, connector_id, "cypher", statement, fields, params=params)


def render_cypher_for_log(plan: Plan) -> str:
    """The statement with its parameters written out, for the query log only (never executed)."""
    text = plan.statement
    for name, value in sorted(plan.params.items(), key=lambda kv: -len(kv[0])):
        literal = repr(value) if not isinstance(value, str) else "'" + value.replace("'", "\\'") + "'"
        text = text.replace(f"${name}", literal)
    return text


def sql_for(mapping: dict[str, Any], obj: dict[str, Any], args: Args, *, dialect: str, schema: str | None,
            column_types: dict[tuple[str, str], str]) -> Plan:
    return SqlBuilder(mapping, obj, dialect=dialect, schema=schema, column_types=column_types).build(args)
