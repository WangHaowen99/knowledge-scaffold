"""Turn the consumer's query text ``q`` into structured conditions (contract ontology-data/v1 §6.2).

Rules first:
- identifying values (this object's identity and name attributes, and those of the objects it relates to
  through a mapped relation) are matched against the column's own distinct values, so 「3 号站」 becomes
  ``换热站.站名 = 3 号站`` and is joined through 「补水泵 归属 换热站」;
- low-cardinality text attributes (运行状态: 运行/停止) are matched the same way, after the field and object
  names are taken out of the text (so 「运行状态」 is not read as the value 「运行」);
- dates by regular expressions (``2026-11-29``, 「11 月 29 日」, 「昨天」, an hour 「10 点」), relative to the
  server's clock and time zone;
- aggregation words: 合计/总计 → sum, 平均/均值 → avg, 最新/当前 → latest; 「每小时/逐时」 groups by time;
  a sum or average totals the attributes ``q`` names (「小时补水量合计」), or every numeric one when it names none;
- a numbered thing (「3 号站」, 「三号站」, 「7 号泵」) is the identifying value of the object named after 「号」
  whose number is that one (换热站 S03, 补水泵 P-07), when exactly one is; one the rules and the model cannot
  place (「9 号站」 with no such station) is reported back (``unresolved``) instead of being dropped, which
  would quietly query every station.

Only when identifiers are left over that the rules could not place (letters or digits outside any known
value, date or field name) is the model asked, once, with typed output; every condition it returns must
name an allowed field and a value that exists in that field's value list, or it is dropped.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel, Field

from ..llm import Llm, data_text, fenced
from ..mapping.model import find_object, is_mapped, primary_table

MAX_VALUES = 1000
LOW_CARDINALITY = 50
NAME_HINTS = ("名", "编号", "号", "代码", "标识")
SUM_WORDS = ("合计", "总计", "总和", "共计", "加总", "汇总")
AVG_WORDS = ("平均", "均值", "日均", "均")
LATEST_WORDS = ("最新", "当前", "现在", "实时", "最近一次")
DETAIL_WORDS = ("明细", "逐条", "每条")
PER_TIME_WORDS = ("每小时", "逐时", "按小时", "每个小时", "分时")
_DATE_FULL = re.compile(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})\s*日?")
_DATE_MD = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_DATE_SHORT = re.compile(r"(?<![\d-])(\d{1,2})-(\d{1,2})(?![\d-])")
_HOUR = re.compile(r"(?<!\d)(\d{1,2})\s*(?:点|时|:00)(?!\d)")
_RELATIVE = {"前天": -2, "昨天": -1, "昨日": -1, "今天": 0, "今日": 0}
_LEFTOVER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_NUMBERED = re.compile(r"([零〇一二两三四五六七八九十]{1,3})(?=\s*号)")
# a thing by its number (3 号站, 12号泵); a date's 「29 号」 is gone once parse_time has taken the date out
# a thing by its number and the first character of what it is (3 号站, 12号泵); 「29 号的」 is a day
_NUMBERED = re.compile(r"(?<![0-9A-Za-z.])(\d{1,3})\s*号\s*([\u4e00-\u9fff])")


@dataclass
class Field_:
    """A field ``q`` can filter on: its filter key (``站号`` or ``换热站.站名``) and where its values live."""

    key: str
    label: str
    connector_id: str
    table: str
    column: str
    identity: bool = False


@dataclass
class Parsed:
    filters: dict[str, Any] = field(default_factory=dict)
    time_from: str | None = None
    time_to: str | None = None
    aggregate: str = "none"
    group_by: str = "none"
    measures: list[str] = field(default_factory=list)
    source: str = "rules"
    leftover: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = []
        for key, value in self.filters.items():
            shown = "、".join(str(v) for v in value) if isinstance(value, list) else str(value)
            parts.append(f"{key} = {shown}")
        if self.time_from or self.time_to:
            parts.append(_time_label(self.time_from, self.time_to))
        words = {"sum": "合计", "avg": "平均", "latest": "最新"}
        if self.aggregate in words:
            named = "、".join(self.measures) if self.aggregate in ("sum", "avg") else ""
            parts.append(named + words[self.aggregate] + ("（按时间）" if self.group_by == "time" else ""))
        return "；".join(parts) or "无条件"

    def as_dict(self) -> dict[str, Any]:
        return {"filters": self.filters, "time_from": self.time_from, "time_to": self.time_to,
                "aggregate": self.aggregate, "group_by": self.group_by, "measures": self.measures,
                "source": self.source}


class Condition(BaseModel):
    field: str
    value: str


class Understanding(BaseModel):
    conditions: list[Condition] = Field(default_factory=list)
    date_from: str | None = Field(default=None, description="YYYY-MM-DD 或 YYYY-MM-DD HH:MM，含")
    date_to: str | None = Field(default=None, description="YYYY-MM-DD 或 YYYY-MM-DD HH:MM，不含")
    aggregate: str = Field(default="none", description="none | sum | avg | latest")


def _time_label(start: str | None, end: str | None) -> str:
    if start and end:
        a, b = dt.datetime.fromisoformat(start), dt.datetime.fromisoformat(end)
        if b - a == dt.timedelta(days=1) and a.hour == 0:
            return a.strftime("%m-%d")
        if b - a == dt.timedelta(hours=1):
            return a.strftime("%m-%d %H:00")
        return f"{a:%m-%d %H:%M} 至 {b:%m-%d %H:%M}"
    return f"{start or ''} 起" if start else f"{end} 前"


def _cn_number(text: str) -> int | None:
    """一 … 九十九 as a number; None for anything else (二三)."""
    if "十" not in text:
        return _CN_DIGITS.get(text) if len(text) == 1 else None
    head, _, tail = text.partition("十")
    tens = _CN_DIGITS.get(head) if head else 1
    ones = _CN_DIGITS.get(tail) if tail else 0
    if None in (tens, ones) or max(len(head), len(tail)) > 1:
        return None
    return tens * 10 + ones


def arabic_numbers(q: str) -> str:
    """Chinese numerals right before 「号」 as digits: 「三号站」 → 「3号站」 (「一次网」 stays)."""
    def one(match: re.Match[str]) -> str:
        number = _cn_number(match.group(1))
        return match.group(1) if number is None else str(number)
    return _CN_NUMBERED.sub(one, q)


def _number_of(value: str) -> int | None:
    """The one number in an identifying value (S03 → 3, P-07 → 7, 「3 号站」 → 3); None with none or several."""
    numbers = re.findall(r"\d+", str(value))
    return int(numbers[0]) if len(numbers) == 1 else None


def match_numbered(text: str, values: dict[str, list[str]], resource: str) -> tuple[dict[str, list[str]], list[str]]:
    """Place 「N 号<thing>」 left in ``text``; returns the matches and the references left unplaced."""
    found: dict[str, list[str]] = {}
    unplaced: list[str] = []
    for number, noun in _NUMBERED.findall(text):
        if noun == "的":
            continue
        hits = []
        for key, known in values.items():
            if not _owner(key, resource).endswith(noun):
                continue
            same = [v for v in known if _number_of(v) == int(number)]
            if len(same) == 1:
                hits.append((key, same[0]))
        if len(hits) == 1:
            key, value = hits[0]
            found.setdefault(key, [])
            if value not in found[key]:
                found[key].append(value)
        else:
            unplaced.append(f"{int(number)} 号{noun}")
    return found, unplaced


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def filter_fields(mapping: dict[str, Any], key: str) -> list[Field_]:
    """The fields whose values can be recognised in ``q`` for object ``key``."""
    obj = find_object(mapping, key)
    if obj is None:
        return []
    out = [_own_field(obj, attr) for attr in obj.get("attributes") or [] if is_mapped(attr)]
    for rel in mapping.get("relations") or []:
        if rel.get("source") != key or not (rel.get("join") or {}).get("to"):
            continue
        target = find_object(mapping, rel["target"])
        to_table = rel["join"]["to"][0].split(".", 1)[0]
        for attr in (target or {}).get("attributes") or []:
            identity = attr["key"] == (target or {}).get("identity")
            usable = is_mapped(attr) and attr["table"] == to_table and (identity or _name_like(attr["key"]))
            if usable:
                out.append(Field_(f"{rel['target']}.{attr['key']}", attr["key"], target["connector_id"],
                                  attr["table"], attr["column"], identity))
    return [f for f in out if f is not None]


def _own_field(obj: dict[str, Any], attr: dict[str, Any]) -> Field_ | None:
    primary = primary_table(obj) or {}
    identity = attr["key"] == obj.get("identity")
    return Field_(attr["key"], attr["key"], obj.get("connector_id") or "", attr["table"], attr["column"],
                  identity or (attr["table"] == primary.get("name") and _name_like(attr["key"])))


def _name_like(key: str) -> bool:
    return any(h in key for h in NAME_HINTS)


BLANK = "\u0001"


def _word(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _bounded(text: str, start: int, end: int) -> bool:
    """A match of an ASCII identifier must not run into neighbouring ASCII letters or digits (S03 ≠ S031)."""
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    glued_before = bool(before) and _word(before) and _word(text[start])
    glued_after = bool(after) and _word(after) and _word(text[end - 1])
    return not glued_before and not glued_after


def match_values(q: str, values: dict[str, list[str]], *, skip: list[str]) -> tuple[dict[str, list[str]], str]:
    """Find known values in ``q`` (spaces ignored, longest first).

    Returns the matches and the text left over, with the matched spans and the ``skip`` words blanked out.
    """
    text = _norm(q)
    for word in sorted(skip, key=len, reverse=True):
        if _norm(word):
            text = text.replace(_norm(word), BLANK * len(_norm(word)))
    found: dict[str, list[str]] = {}
    candidates = sorted(((len(_norm(v)), key, v) for key, vs in values.items() for v in vs), reverse=True)
    for size, key, value in candidates:
        needle = _norm(value)
        if size < 2 and not needle.isdigit():
            continue
        start = text.find(needle)
        while start >= 0:
            end = start + len(needle)
            if _bounded(text, start, end):
                found.setdefault(key, [])
                if value not in found[key]:
                    found[key].append(value)
                text = text[:start] + BLANK * (end - start) + text[end:]
                break
            start = text.find(needle, start + 1)
    return found, text


def parse_time(q: str, now: dt.datetime) -> tuple[str | None, str | None, str]:
    """(from, to, text with the dates blanked)."""
    text = q
    days: list[dt.date] = []
    for match in list(_DATE_FULL.finditer(q)):
        days.append(_safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3))))
        text = text.replace(match.group(0), " ")
    if not days:
        for pattern in (_DATE_MD, _DATE_SHORT):
            for match in list(pattern.finditer(text)):
                days.append(_safe_date(now.year, int(match.group(1)), int(match.group(2))))
                text = text.replace(match.group(0), " ")
    for word, offset in _RELATIVE.items():
        if word in text:
            days.append((now + dt.timedelta(days=offset)).date())
            text = text.replace(word, " ")
    days = [d for d in days if d is not None]
    if not days:
        return None, None, text
    start = dt.datetime.combine(min(days), dt.time())
    end = dt.datetime.combine(max(days), dt.time()) + dt.timedelta(days=1)
    hour = _HOUR.search(text)
    if hour and len(days) == 1 and int(hour.group(1)) < 24:
        start = start.replace(hour=int(hour.group(1)))
        end = start + dt.timedelta(hours=1)
        text = text.replace(hour.group(0), " ")
    return start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S"), text


def _safe_date(year: int, month: int, day: int) -> dt.date | None:
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def parse_aggregate(q: str) -> tuple[str, str]:
    group = "time" if any(w in q for w in PER_TIME_WORDS) else "none"
    if any(w in q for w in DETAIL_WORDS):
        return "none", "none"
    if any(w in q for w in SUM_WORDS):
        return "sum", group
    if any(w in q for w in LATEST_WORDS):
        return "latest", "none"
    if any(w in q for w in AVG_WORDS if w != "均") or re.search(r"(?<![平日])均(?!匀)", q):
        return "avg", group
    return "none", "none"


ValueLoader = Callable[[Field_], Any]


async def understand(q: str, mapping: dict[str, Any], key: str, *, load_values: ValueLoader, llm: Llm | None,
                     now: dt.datetime, defs: dict[str, Any] | None = None,
                     model_timeout_s: float | None = None) -> Parsed:
    q = arabic_numbers(q)
    fields_ = filter_fields(mapping, key)
    identifying: dict[str, list[str]] = {}
    categorical: dict[str, list[str]] = {}
    for f in fields_:
        found = await load_values(f)
        if found is None:
            continue
        if f.identity:
            identifying[f.key] = found
        elif len(found) <= LOW_CARDINALITY:
            categorical[f.key] = found
    time_from, time_to, rest = parse_time(q, now)
    aggregate, group_by = parse_aggregate(q)
    names = [key, *[f.key for f in fields_], *[f.label for f in fields_], *_all_names(mapping)]
    found, rest = match_values(rest, identifying, skip=[])
    more, leftover_text = match_values(rest, categorical, skip=names)
    for k, v in more.items():
        found.setdefault(k, v)
    # what neither pass placed: 「3 号站」 by the station's number when the mapping has no station names
    by_number, numbered = match_numbered(leftover_text, identifying, key)
    for k, v in by_number.items():
        found.setdefault(k, v)
    parsed = Parsed(filters={k: (v[0] if len(v) == 1 else v) for k, v in found.items()}, time_from=time_from,
                    time_to=time_to, aggregate=aggregate, group_by=group_by,
                    measures=_named_attributes(q, mapping, key))
    parsed.leftover = [t for t in _LEFTOVER.findall(leftover_text) if not t.isdigit() or len(t) > 1]
    values = {**categorical, **identifying}
    model_usable = llm is not None and llm.available
    if (parsed.leftover or numbered) and model_usable:
        await _ask_model(parsed, q, key, fields_, values, llm, model_timeout_s)
    parsed.unresolved = [ref for ref in numbered if not any(_owner(k, key).endswith(ref[-1]) for k in parsed.filters)]
    return parsed


def _named_attributes(q: str, mapping: dict[str, Any], key: str) -> list[str]:
    obj = find_object(mapping, key) or {}
    return [a["key"] for a in obj.get("attributes") or [] if is_mapped(a) and a["key"] in q]


def _owner(field_key: str, resource: str) -> str:
    return field_key.split(".", 1)[0] if "." in field_key else resource


def _all_names(mapping: dict[str, Any]) -> list[str]:
    out = []
    for key, defn in (mapping.get("defs") or {}).items():
        out.append(key)
        out.extend(a["key"] for a in defn.get("attributes") or [])
    for obj in mapping.get("objects") or []:
        out.append(obj["key"])
        out.extend(a["key"] for a in obj.get("attributes") or [])
    return [n for n in out if n]


async def _ask_model(parsed: Parsed, q: str, key: str, fields_: list[Field_], values: dict[str, list[str]],
                     llm: Llm, timeout_s: float | None = None) -> None:
    allowed = {f.key: values.get(f.key, [])[:100] for f in fields_ if f.key in values}
    system = (f"你把一句查询要求拆成对「{key}」数据的过滤条件。field 只能用给出的字段名，value 只能用该字段给出的取值；"
              "拿不准就不要输出这个条件。aggregate 取 none、sum、avg、latest。")
    payload = {"query": data_text(q, 2000), "fields": allowed}
    result = await llm.typed(Understanding, system=system, user=fenced(payload), timeout_s=timeout_s)
    if result is None:
        return
    known = {k: {_norm(v): v for v in vs} for k, vs in allowed.items()}
    for cond in result.conditions:
        value = known.get(cond.field, {}).get(_norm(cond.value))
        if value is not None and cond.field not in parsed.filters:
            parsed.filters[cond.field] = value
            parsed.source = "model"
    if result.aggregate in ("none", "sum", "avg", "latest") and parsed.aggregate == "none":
        parsed.aggregate = result.aggregate
    if parsed.time_from is None and result.date_from:
        start, end = _model_times(result.date_from, result.date_to)
        if start:
            parsed.time_from, parsed.time_to, parsed.source = start, end, "model"


def _model_times(start: str, end: str | None) -> tuple[str | None, str | None]:
    try:
        a = dt.datetime.fromisoformat(start.strip())
        b = dt.datetime.fromisoformat(end.strip()) if end else a + dt.timedelta(days=1)
    except ValueError:
        return None, None
    if b <= a:
        return None, None
    return a.strftime("%Y-%m-%d %H:%M:%S"), b.strftime("%Y-%m-%d %H:%M:%S")


def now_local() -> dt.datetime:
    return dt.datetime.now().replace(microsecond=0)
