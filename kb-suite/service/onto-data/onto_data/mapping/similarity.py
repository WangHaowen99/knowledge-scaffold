"""Text similarity for names and comments: Chinese by character bigrams, identifiers by tokens."""

from __future__ import annotations

import re

_UNIT = re.compile(r"[（(][^()（）]*[)）]")
_PUNCT = re.compile(r"[\s_\-·.,，。:：;；/\\|\"'`]+")
_SPLIT = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z])(?=[A-Z])|(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])")
# identifier tokens that mean the same thing in column names
SYNONYMS = {
    "id": "id", "no": "id", "num": "id", "number": "id", "code": "id", "key": "id", "nbr": "id",
    "qty": "quantity", "quantity": "quantity", "amt": "amount", "amount": "amount",
    "temp": "temperature", "temperature": "temperature", "desc": "description", "description": "description",
    "dt": "time", "ts": "time", "time": "time", "timestamp": "time", "datetime": "time",
}
_TABLE_WORDS = ("表", "信息", "记录", "数据", "明细", "台账", "清单")


def strip_unit(text: str) -> str:
    return _UNIT.sub("", text or "").strip()


def unit_of(text: str) -> str:
    found = _UNIT.search(text or "")
    return found.group(0)[1:-1].strip() if found else ""


def normalize(text: str) -> str:
    return _PUNCT.sub("", strip_unit(text)).lower()


def _bigrams(text: str) -> list[str]:
    if len(text) < 2:
        return [text] if text else []
    return [text[i:i + 2] for i in range(len(text) - 1)]


def text_sim(a: str, b: str) -> float:
    """Similarity of two labels (Chinese or mixed).

    1 when equal, 0.85 when one contains the other, otherwise the Dice coefficient of character bigrams.
    """
    x, y = normalize(a), normalize(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 1.0
    shorter, longer = (x, y) if len(x) <= len(y) else (y, x)
    contained = 0.85 if len(shorter) >= 2 and shorter in longer else 0.0
    gx, gy = _bigrams(x), _bigrams(y)
    common = 0
    pool = list(gy)
    for gram in gx:
        if gram in pool:
            pool.remove(gram)
            common += 1
    dice = 2 * common / (len(gx) + len(gy)) if gx and gy else 0.0
    return max(contained, dice)


def table_label_sim(name: str, comment: str) -> float:
    """An object name against a table comment, ignoring words like 「表」「信息」."""
    trimmed = comment or ""
    for word in _TABLE_WORDS:
        trimmed = trimmed.replace(word, "")
    return max(text_sim(name, comment), text_sim(name, trimmed))


def tokens(identifier: str) -> list[str]:
    parts = [p.lower() for p in _SPLIT.split(identifier or "") if p]
    return [SYNONYMS.get(p, p) for p in parts]


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def ident_sim(a: str, b: str) -> float:
    """Token Jaccard of two identifiers with synonyms folded (``pump_id`` ≈ ``pump_no``)."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    if ta == tb:
        return 1.0
    sa, sb = set(ta), set(tb)
    return len(sa & sb) / len(sa | sb)


def key_name_sim(left_table: str, left_col: str, right_table: str, right_col: str) -> float:
    """Naming evidence that two columns are a join key: same tokens, or ``<table>_id`` ↔ ``<table>.id``."""
    base = ident_sim(left_col, right_col)
    lt, rt = tokens(left_col), tokens(right_col)
    if lt == ["id"] and rt[-1:] == ["id"] and singular("_".join(rt[:-1])) == singular(left_table.lower()):
        base = max(base, 0.9)
    if rt == ["id"] and lt[-1:] == ["id"] and singular("_".join(lt[:-1])) == singular(right_table.lower()):
        base = max(base, 0.9)
    return base


def is_ascii(text: str) -> bool:
    return all(ord(ch) < 128 for ch in text or "")
