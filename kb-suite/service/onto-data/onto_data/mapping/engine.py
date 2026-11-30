"""The mapping engine: objects → tables, attributes → columns, join keys, relations, graph labels.

Signals: name/alias/comment similarity, how much of an object's attribute set a table's columns cover,
type compatibility, units, value shapes from samples, declared foreign keys, ``x_id`` ↔ ``x.id`` naming,
and measured uniqueness and inclusion of join keys (``joins.py``). Thresholds and weights are in
``rules.py``; what is not clearly decided is ``pending``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..vendor.dataswarm.dialect_registry import BOOL, NUMERIC, OTHER, TEXT, TIME, logical_type
from . import rules
from .joins import Measure, Prober, measure
from .similarity import ident_sim, is_ascii, key_name_sim, strip_unit, table_label_sim, text_sim, tokens, unit_of

ATTR_TYPES = {
    "number": NUMERIC, "integer": NUMERIC, "int": NUMERIC, "float": NUMERIC, "decimal": NUMERIC, "double": NUMERIC,
    "数值": NUMERIC, "数字": NUMERIC, "整数": NUMERIC,
    "string": TEXT, "text": TEXT, "str": TEXT, "文本": TEXT, "字符串": TEXT,
    "date": TIME, "datetime": TIME, "time": TIME, "timestamp": TIME, "日期": TIME, "时间": TIME,
    "boolean": BOOL, "bool": BOOL, "布尔": BOOL,
}
TIME_WORDS = ("ts", "time", "timestamp", "datetime", "date", "dt", "at", "hour", "day")


@dataclass
class Column:
    table: str
    name: str
    type: str
    comment: str
    logical: str


@dataclass
class Table:
    name: str
    comment: str
    columns: list[Column]
    primary_key: list[str]
    foreign_keys: list[dict[str, Any]]
    row_estimate: int | None

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


@dataclass
class Scored:
    table: str
    column: str
    score: float
    reason: str
    compat: float


@dataclass
class JoinCandidate:
    frm: list[str]
    to: list[str]
    naming: float
    declared: bool
    measure: Measure | None = None
    score: float = 0.0
    label: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"from": self.frm, "to": self.to, "confidence": round(self.score, 2), "label": self.label}


@dataclass
class ObjectResult:
    mapping: dict[str, Any] | None
    notes: list[dict[str, str]] = field(default_factory=list)
    score: float = 0.0


def tables_of(schema: dict[str, Any], dialect: str) -> list[Table]:
    out = []
    for t in schema.get("tables") or []:
        cols = [Column(t["name"], c["name"], c.get("type") or "", c.get("comment") or "",
                       _logical(dialect, c.get("type") or "")) for c in t.get("columns") or []]
        out.append(Table(t["name"], t.get("comment") or "", cols, list(t.get("primary_key") or []),
                         list(t.get("foreign_keys") or []), t.get("row_estimate")))
    return out


def _logical(dialect: str, physical: str) -> str:
    try:
        return logical_type(dialect, physical)
    except ValueError:
        return OTHER


def type_compat(attr_type: str, column_logical: str) -> float:
    wanted = ATTR_TYPES.get((attr_type or "").strip().lower())
    if wanted is None or column_logical == OTHER:
        return 0.6
    if wanted == column_logical:
        return 1.0
    if wanted == TEXT and column_logical == NUMERIC:
        return 0.6
    return 0.0


def attribute_score(attr: dict[str, Any], col: Column) -> Scored:
    names = [attr["key"], attr.get("name") or ""]
    by_comment = max(text_sim(n, col.comment) for n in names) if col.comment else 0.0
    by_name = max(ident_sim(n, col.name) for n in names if n and is_ascii(n)) if any(
        n and is_ascii(n) for n in names) else 0.0
    text = max(by_comment, by_name)
    unit = (attr.get("unit") or "").strip()
    if unit and unit_of(col.comment) == unit and text > 0:
        text = min(1.0, text + rules.UNIT_BONUS)
    compat = type_compat(attr.get("type") or "", col.logical)
    score = text * (rules.TYPE_BASE + rules.TYPE_WEIGHT * compat) if compat > 0 else text * 0.4
    reason = f"注释「{col.comment}」" if by_comment >= by_name and col.comment else f"字段名 {col.name}"
    return Scored(col.table, col.name, round(score, 4), reason, compat)


FREE_TEXT = ("remark", "note", "memo", "desc", "comment", "备注", "说明", "描述")


def key_like(table: Table, col: Column) -> bool:
    """Join keys are identifiers: ``*_id``/``*_no``/``*_code`` names, a primary key, or 「编号」 in the comment."""
    if col.logical not in (TEXT, NUMERIC, OTHER):
        return False
    if any(word in col.name.lower() or word in col.comment for word in FREE_TEXT):
        return False
    parts = tokens(col.name)
    return (bool(parts) and parts[-1] == "id") or col.name in table.primary_key or "编号" in col.comment


def _series_primary(table: Table) -> bool:
    """A primary table read as a time series: it has a time column and no natural single-column key."""
    if _time_column(table) is None:
        return False
    if len(table.primary_key) != 1:
        return True
    key = table.column(table.primary_key[0])
    return key is None or key.logical != TEXT


def _unique_columns(table: Table) -> set[str]:
    return set(table.primary_key) if len(table.primary_key) == 1 else set()


def _time_column(table: Table) -> str | None:
    times = [c for c in table.columns if c.logical == TIME]
    if not times:
        times = [c for c in table.columns if c.name.lower() in TIME_WORDS]
    named = [c for c in times if c.name.lower() in TIME_WORDS or "时间" in c.comment]
    chosen = (named or times)[:1]
    return chosen[0].name if chosen else None


def _object_names(defn: dict[str, Any]) -> list[str]:
    return [n for n in [defn["key"], defn.get("title") or "", *(defn.get("aliases") or [])] if n]


def _name_score(defn: dict[str, Any], table: Table) -> float:
    best = 0.0
    for name in _object_names(defn):
        if table.comment:
            best = max(best, table_label_sim(name, table.comment))
        if is_ascii(name):
            best = max(best, ident_sim(name, table.name))
    return best


def _best_per_attribute(defn: dict[str, Any], tables: list[Table]) -> dict[str, list[Scored]]:
    out: dict[str, list[Scored]] = {}
    for attr in defn.get("attributes") or []:
        scored = [attribute_score(attr, col) for t in tables for col in t.columns]
        scored = [s for s in scored if s.score >= rules.ATTR_CANDIDATE_MIN]
        out[attr["key"]] = sorted(scored, key=lambda s: -s.score)
    return out


def primary_score(defn: dict[str, Any], table: Table) -> tuple[float, str | None]:
    attrs = defn.get("attributes") or []
    best = _best_per_attribute(defn, [table])
    cover = sum(b[0].score for b in best.values() if b) / len(attrs) if attrs else 0.0
    unique = _unique_columns(table)
    identity = None
    for key, cands in best.items():
        if cands and cands[0].column in unique:
            identity = key
            break
    score = (rules.OBJECT_NAME_W * _name_score(defn, table) + rules.OBJECT_COVER_W * cover
             + rules.OBJECT_IDENT_W * (1.0 if identity else 0.0))
    return round(score, 4), identity


def _status(top: float, second: float, *, auto_min: float, compat_ok: bool = True) -> str:
    lead_ok = top - second >= rules.LEAD_MIN
    if top >= auto_min and lead_ok and compat_ok:
        return "auto"
    return "pending"


# ---------------------------------------------------------------- joins
def join_candidates(primary: Table, detail: Table) -> list[JoinCandidate]:
    found: list[JoinCandidate] = []
    for fk in detail.foreign_keys:
        if fk.get("ref_table") == primary.name and fk.get("columns"):
            found.append(JoinCandidate([f"{primary.name}.{c}" for c in fk["ref_columns"]],
                                       [f"{detail.name}.{c}" for c in fk["columns"]], 1.0, True))
    for fk in primary.foreign_keys:
        if fk.get("ref_table") == detail.name and fk.get("columns"):
            found.append(JoinCandidate([f"{primary.name}.{c}" for c in fk["columns"]],
                                       [f"{detail.name}.{c}" for c in fk["ref_columns"]], 1.0, True))
    declared = {(tuple(c.frm), tuple(c.to)) for c in found}
    for pc in (c for c in primary.columns if key_like(primary, c)):
        for dc in (c for c in detail.columns if key_like(detail, c)):
            if pc.logical != dc.logical and OTHER not in (pc.logical, dc.logical):
                continue
            naming = key_name_sim(primary.name, pc.name, detail.name, dc.name)
            if pc.comment and dc.comment:
                naming = max(naming, text_sim(pc.comment, dc.comment))
            pair = ([f"{primary.name}.{pc.name}"], [f"{detail.name}.{dc.name}"])
            if naming >= rules.JOIN_NAME_MIN and (tuple(pair[0]), tuple(pair[1])) not in declared:
                label = strip_unit(pc.comment) or pc.name
                found.append(JoinCandidate(pair[0], pair[1], naming, False, label=label))
    for cand in found:
        if not cand.label:
            col = primary.column(cand.frm[0].split(".", 1)[1])
            cand.label = strip_unit(col.comment) if col and col.comment else cand.frm[0].split(".", 1)[1]
    return sorted(found, key=lambda c: -c.naming)[: rules.JOIN_CANDIDATES_MEASURED]


def score_join(cand: JoinCandidate, prober: Prober | None, *, one_side: str) -> None:
    """Measure and score one candidate. ``one_side`` is ``from`` or ``to``: the side that must be unique."""
    frm_table, frm_cols = _split(cand.frm)
    to_table, to_cols = _split(cand.to)
    if prober is not None:
        if one_side == "from":
            cand.measure = measure(prober, one_table=frm_table, one_columns=frm_cols, many_table=to_table,
                                   many_columns=to_cols)
        else:
            cand.measure = measure(prober, one_table=to_table, one_columns=to_cols, many_table=frm_table,
                                   many_columns=frm_cols)
    m = cand.measure
    inclusion = m.inclusion if m and m.inclusion is not None else 0.0
    naming = 1.0 if cand.declared else cand.naming
    factor = rules.FANOUT_FACTOR if m is not None and m.one_side_unique is False else 1.0
    cand.score = round((rules.JOIN_NAME_W * naming + rules.JOIN_INCLUSION_W * inclusion) * factor, 4)


def _split(cols: list[str]) -> tuple[str, list[str]]:
    table = cols[0].split(".", 1)[0]
    return table, [c.split(".", 1)[1] for c in cols]


def join_status(ranked: list[JoinCandidate]) -> str:
    top = ranked[0]
    second = ranked[1].score if len(ranked) > 1 else 0.0
    m = top.measure
    fanout = m is not None and m.one_side_unique is False
    if top.declared and not fanout:
        return "auto"
    measured = m is not None and m.measured
    if not measured or fanout:
        return "pending"
    inclusion_ok = (m.inclusion or 0.0) >= rules.INCLUSION_AUTO_MIN
    if inclusion_ok and top.score - second >= rules.LEAD_MIN:
        return "auto"
    return "pending"


def note(status: str, text: str) -> dict[str, str]:
    return {"status": status, "text": text}


def join_note(table_label: str, ranked: list[JoinCandidate], status: str) -> dict[str, str]:
    """「AI 怎么配的」 for one joined table, in words."""
    top = ranked[0]
    m = top.measure
    key = top.label or top.to[0]
    if status == "auto":
        if m is not None and m.inclusion is not None and m.inclusion < 1:
            return note("ok", f"{table_label}：也有{key}，{round(m.inclusion * 100)}% 的值对得上")
        return note("ok", f"{table_label}：也有{key}，值全部对得上")
    second = ranked[1] if len(ranked) > 1 else None
    if m is not None and m.one_side_unique is False:
        return note("warn", f"{table_label}：按{key}连时主表一行会对出多行，没有把握")
    if second is not None and top.score - second.score < rules.LEAD_MIN:
        column = second.to[0].split(".", 1)[1]
        return note("warn", f"{table_label}：两表都有{key}；{second.label}列名不同（{column}），没有把握")
    if m is not None and m.inclusion is not None:
        return note("warn", f"{table_label}：{key}只有 {round(m.inclusion * 100)}% 的值对得上，没有把握")
    return note("warn", f"{table_label}：{key}只按名称推断，没有实测，没有把握")


def build_join(ranked: list[JoinCandidate], status: str) -> dict[str, Any]:
    top = ranked[0]
    join = {"from": top.frm, "to": top.to, "confidence": round(top.score, 2), "status": status,
            "label": top.label}
    others = [c.as_dict() for c in ranked[1: 1 + rules.CANDIDATES_KEPT] if c.score >= rules.JOIN_MIN]
    if others or status == "pending":
        join["candidates"] = others
    if top.measure is not None:
        join["evidence"] = {"one_side_unique": top.measure.one_side_unique, "inclusion": top.measure.inclusion,
                            "declared": top.declared}
    return join


# ---------------------------------------------------------------- one object
def _table_label(defn: dict[str, Any], table: Table) -> str:
    label = table.comment or table.name
    for name in _object_names(defn):
        if label.startswith(name) and len(label) > len(name):
            return label[len(name):]
    return label


def _period(table: Table) -> str:
    names = " ".join([table.comment, *(c.name.lower() for c in table.columns), *(c.comment for c in table.columns)])
    if "小时" in names or "hour" in names:
        return "按小时一行"
    if "日" in table.comment or "daily" in names:
        return "按天一行"
    return "按时间一行"


def _grain(defn: dict[str, Any], table: Table, role: str, unique_on_key: bool, time_col: str | None) -> str:
    if role == "primary" and unique_on_key:
        return f"一个{defn['key']}一行"
    if time_col and not unique_on_key:
        return _period(table) if role == "primary" else f"一个{defn['key']}多行"
    return f"一个{defn['key']}一行" if unique_on_key else f"一个{defn['key']}多行"


@dataclass
class Planned:
    """One object on its way through the steps: primary table, attribute choices, joins."""

    defn: dict[str, Any]
    tables: list[Table]
    connector_id: str
    primary: Table
    identity: str | None
    score: float
    notes: list[dict[str, str]] = field(default_factory=list)
    best: dict[str, list[Scored]] = field(default_factory=dict)
    assigned: dict[str, Scored | None] = field(default_factory=dict)
    entries: list[dict[str, Any]] = field(default_factory=list)


def choose_primary(defn: dict[str, Any], tables: list[Table], connector_id: str) -> Planned | None:
    """Step map_objects: the table that is most like the object (name, attribute coverage, identity)."""
    ranked = sorted(((primary_score(defn, t), t) for t in tables), key=lambda x: -x[0][0])
    if not ranked or ranked[0][0][0] < rules.OBJECT_MIN:
        return None
    (score, identity), primary = ranked[0]
    return Planned(defn, tables, connector_id, primary, identity, score)


def assign_attributes(plan: Planned) -> None:
    """Step map_attributes: each attribute's best column among the primary and the related tables."""
    others = [t for t in plan.tables if t is not plan.primary]
    candidates = [t for t in others if _name_score(plan.defn, t) >= rules.DETAIL_NAME_MIN]
    plan.best = _best_per_attribute(plan.defn, [plan.primary, *candidates])
    for attr in plan.defn.get("attributes") or []:
        plan.assigned[attr["key"]] = _choose(plan.best.get(attr["key"]) or [], plan.primary.name)


def connect_tables(plan: Planned, prober: Prober | None, *, origin: str, now: str) -> dict[str, Any]:
    """Step find_joins: join each detail table to the primary by a measured key; build the §4.1 object."""
    defn, primary = plan.defn, plan.primary
    identity = plan.identity
    primary_time = _time_column(primary) if identity is None and _series_primary(primary) else None
    entries = [{"name": primary.name, "label": _table_label(defn, primary), "role": "primary",
                "grain": _grain(defn, primary, "primary", bool(identity), primary_time)}]
    if primary_time:
        entries[0]["order_by"] = primary_time
    if primary.primary_key:
        entries[0]["key"] = list(primary.primary_key)
    plan.notes.insert(0, _primary_note(defn, entries[0], identity))
    by_name = {t.name: t for t in plan.tables}
    detail_names = list(dict.fromkeys(s.table for s in plan.assigned.values() if s and s.table != primary.name))
    for name in detail_names:
        entry = _detail_entry(defn, primary, by_name[name], prober, plan.notes)
        if entry is None:
            for key, chosen in list(plan.assigned.items()):
                if chosen and chosen.table == name:
                    fallback = [s for s in plan.best.get(key) or [] if s.table == primary.name]
                    plan.assigned[key] = fallback[0] if fallback else None
            continue
        entries.append(entry)
    plan.entries = entries
    join_keys = _join_columns(entries)
    joined = {e["name"] for e in entries}
    attributes = []
    for attr in defn.get("attributes") or []:
        cands = [c for c in plan.best.get(attr["key"]) or [] if f"{c.table}.{c.column}" not in join_keys]
        attributes.append(_attribute_entry(attr["key"], plan.assigned.get(attr["key"]), cands, joined))
    plan.notes.extend(note("warn", f"{a['key']}：库里没有对应字段") for a in attributes if a["status"] == "missing")
    unique = _unique_columns(primary)
    if identity is None and unique:
        identity = next((a["key"] for a in attributes if a.get("column") in unique and a.get("table") == primary.name),
                        None)
    return {"key": defn["key"], "connector_id": plan.connector_id, "origin": origin, "configured_at": now,
            "identity": identity, "tables": entries, "attributes": attributes}


def _primary_note(defn: dict[str, Any], entry: dict[str, Any], identity: str | None) -> dict[str, str]:
    if identity:
        return note("ok", f"{entry['label']}：{identity}不重复，{entry['grain']}，作主表")
    return note("ok", f"{entry['label']}：{entry['grain']}，作主表")


def map_object(defn: dict[str, Any], tables: list[Table], *, connector_id: str, prober: Prober | None,
               origin: str, now: str) -> ObjectResult:
    plan = choose_primary(defn, tables, connector_id)
    if plan is None:
        return ObjectResult(None, [note("warn", f"{defn['key']}：库里没找到对应的表")])
    assign_attributes(plan)
    mapping = connect_tables(plan, prober, origin=origin, now=now)
    return ObjectResult(mapping, plan.notes, plan.score)


def _join_columns(entries: list[dict[str, Any]]) -> set[str]:
    """The detail side of each join key: same values as the primary's key, so not a competing column."""
    return {col for e in entries for col in (e.get("join") or {}).get("to") or []}


def _choose(cands: list[Scored], primary: str) -> Scored | None:
    if not cands:
        return None
    top = cands[0]
    in_primary = [c for c in cands if c.table == primary]
    if in_primary and top.score - in_primary[0].score < rules.PREFER_PRIMARY_WITHIN:
        return in_primary[0]
    return top


def _detail_entry(defn: dict[str, Any], primary: Table, detail: Table, prober: Prober | None,
                  notes: list[dict[str, str]]) -> dict[str, Any] | None:
    cands = join_candidates(primary, detail)
    label = _table_label(defn, detail)
    if not cands:
        notes.append(note("warn", f"{label}：和主表之间找不到关联键，没有连"))
        return None
    for cand in cands:
        score_join(cand, prober, one_side="from")
    ranked = sorted(cands, key=lambda c: -c.score)
    if ranked[0].score < rules.JOIN_MIN:
        notes.append(note("warn", f"{label}：关联键都不可信，没有连"))
        return None
    status = join_status(ranked)
    notes.append(join_note(label, ranked, status))
    key_cols = [c.split(".", 1)[1] for c in ranked[0].to]
    unique_on_key = set(key_cols) <= _unique_columns(detail) if len(key_cols) == 1 else False
    time_col = _time_column(detail)
    entry: dict[str, Any] = {"name": detail.name, "label": label, "role": "detail",
                             "grain": _grain(defn, detail, "detail", unique_on_key, time_col)}
    if not unique_on_key and time_col:
        entry["pick"] = "series" if _looks_like_series(detail, time_col) else "latest"
        entry["order_by"] = time_col
    elif not unique_on_key:
        entry["pick"] = "latest"
    entry["join"] = build_join(ranked, status)
    if entry.get("pick") == "series":
        entry["grain"] = _period(detail)
    return entry


def _looks_like_series(table: Table, time_col: str) -> bool:
    """Whether a detail table is read as a series rather than as "latest row".

    A table whose other columns are numeric readings is a series (hourly flows); one that carries state words
    (status, mode) is read as its latest row.
    """
    others = [c for c in table.columns if c.name != time_col]
    stateful = [c for c in others if c.logical == TEXT and not c.name.lower().endswith(("_id", "_no", "id", "no"))]
    numeric = [c for c in others if c.logical == NUMERIC]
    return len(numeric) > 0 and len(stateful) == 0


def _attribute_entry(key: str, chosen: Scored | None, cands: list[Scored], tables: set[str]) -> dict[str, Any]:
    usable = [c for c in cands if c.table in tables]
    if chosen is None or chosen.table not in tables:
        chosen = usable[0] if usable else None
    if chosen is None:
        return {"key": key, "table": None, "column": None, "status": "missing", "confidence": None}
    others = [c for c in usable if (c.table, c.column) != (chosen.table, chosen.column)]
    second = others[0].score if others else 0.0
    status = _status(chosen.score, second, auto_min=rules.ATTR_AUTO_MIN, compat_ok=chosen.compat > 0.0)
    entry = {"key": key, "table": chosen.table, "column": chosen.column, "status": status,
             "confidence": round(chosen.score, 2)}
    if status == "pending":
        listed = [chosen, *others][: rules.CANDIDATES_KEPT]
        entry["candidates"] = [{"table": c.table, "column": c.column, "confidence": round(c.score, 2),
                                "reason": c.reason} for c in listed]
    return entry


# ---------------------------------------------------------------- relations between objects
def map_relation(source: dict[str, Any], label: str, target: dict[str, Any], tables: dict[str, Table],
                 prober: Prober | None) -> dict[str, Any] | None:
    """A relation's join: a column of the source object's tables onto the target's identity column."""
    target_primary = next((t for t in target["tables"] if t["role"] == "primary"), None)
    to_table = tables.get(target_primary["name"]) if target_primary else None
    if to_table is None:
        return None
    to_cols = _relation_target_columns(target, to_table)
    cands: list[JoinCandidate] = []
    for entry in sorted(source["tables"], key=lambda e: e["role"] != "primary"):
        table = tables.get(entry["name"])
        if table is None or table.name == to_table.name:
            continue
        if cands:
            break
        for col in (c for c in table.columns if key_like(table, c)):
            cands.extend(_relation_pairs(table, col, to_table, to_cols))
    if not cands:
        return None
    for cand in cands[: rules.JOIN_CANDIDATES_MEASURED]:
        score_join(cand, prober, one_side="to")
    ranked = sorted(cands[: rules.JOIN_CANDIDATES_MEASURED], key=lambda c: -c.score)
    if ranked[0].score < rules.JOIN_MIN:
        return None
    status = join_status(ranked)
    join = build_join(ranked, status)
    return {"source": source["key"], "label": label, "target": target["key"],
            "join": {"from": join["from"], "to": join["to"], "label": join["label"]},
            "confidence": join["confidence"], "status": status,
            **({"candidates": join["candidates"]} if "candidates" in join else {})}


def _relation_target_columns(target: dict[str, Any], table: Table) -> list[Column]:
    ident = next((a for a in target["attributes"] if a["key"] == target.get("identity")), None)
    if ident and ident.get("column") and table.column(ident["column"]):
        return [table.column(ident["column"])]
    return [c for c in table.columns if key_like(table, c)]



def _relation_pairs(table: Table, col: Column, to_table: Table, to_cols: list[Column]) -> list[JoinCandidate]:
    found = []
    for to_col in to_cols:
        naming = key_name_sim(table.name, col.name, to_table.name, to_col.name)
        if col.comment and to_col.comment:
            naming = max(naming, text_sim(col.comment, to_col.comment))
        same_family = col.logical == to_col.logical or OTHER in (col.logical, to_col.logical)
        if naming >= rules.JOIN_NAME_MIN and same_family:
            found.append(JoinCandidate([f"{table.name}.{col.name}"], [f"{to_table.name}.{to_col.name}"], naming,
                                       False, label=strip_unit(col.comment) or col.name))
    return found


# ---------------------------------------------------------------- graph
def map_graph(defs: list[dict[str, Any]], schema: dict[str, Any]) -> list[dict[str, Any]]:
    """Objects onto node labels and relations onto relationship types by name (aliases included)."""
    items: list[dict[str, Any]] = []
    for defn in defs:
        best = _best_label(_object_names(defn), [lab["name"] for lab in schema.get("labels") or []])
        if best:
            label, score = best
            props = next((lab.get("properties") or [] for lab in schema["labels"] if lab["name"] == label), [])
            items.append({"object": defn["key"], "part": None, "target": f"(:{label})", "kind": "node",
                          "confidence": round(score, 2), "status": _graph_status(score), "fields": props})
        for rel in defn.get("relations") or []:
            types = [r["type"] for r in schema.get("relationships") or []]
            best_rel = _best_label([rel.get("label") or ""], types)
            if best_rel:
                rtype, score = best_rel
                items.append({"object": defn["key"], "part": rel.get("label"), "target": f"[:{rtype}]",
                              "kind": "relationship", "confidence": round(score, 2),
                              "status": _graph_status(score), "related": rel.get("target")})
    return items


def _best_label(names: list[str], labels: list[str]) -> tuple[str, float] | None:
    scored = []
    for label in labels:
        score = max((ident_sim(n, label) if is_ascii(n) else text_sim(n, label)) for n in names if n) if names else 0
        scored.append((label, score))
    scored = sorted((s for s in scored if s[1] >= rules.GRAPH_MIN), key=lambda s: -s[1])
    return scored[0] if scored else None


def _graph_status(score: float) -> str:
    return "auto" if score >= rules.GRAPH_AUTO_MIN else "pending"
