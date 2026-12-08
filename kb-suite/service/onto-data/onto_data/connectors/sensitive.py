"""Sensitive columns, recognised by column name tokens and comment words.

Their values never leave onto-data unmasked (samples, prompts, trial queries).
"""

from __future__ import annotations

import re
from typing import Any

MASK = "***"

NAME_TOKENS = frozenset({
    "password", "passwd", "pwd", "secret", "token", "apikey", "credential", "salt", "hash",
    "phone", "mobile", "tel", "telephone", "cellphone", "fax", "email", "mail", "idcard", "ssn", "passport",
    "iban", "cardno", "card", "bankcard", "account", "address", "addr", "birthday", "birth", "salary",
})
COMMENT_WORDS = ("密码", "口令", "密钥", "令牌", "手机", "电话", "传真", "邮箱", "身份证", "证件号", "护照",
                 "银行卡", "卡号", "账号", "住址", "地址", "生日", "出生", "工资", "薪")

_SPLIT = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z])(?=[A-Z])")


def _tokens(name: str) -> set[str]:
    parts = [p.lower() for p in _SPLIT.split(name or "") if p]
    joined = {"".join(parts[i:i + 2]) for i in range(len(parts) - 1)}
    return set(parts) | joined


def is_sensitive(name: str, comment: str | None = None) -> bool:
    if _tokens(name) & NAME_TOKENS:
        return True
    text = comment or ""
    return any(word in text for word in COMMENT_WORDS)


def sensitive_columns(columns: list[dict[str, Any]]) -> set[str]:
    return {c["name"] for c in columns if is_sensitive(c.get("name", ""), c.get("comment"))}


def mask_rows(rows: list[dict[str, Any]], masked: set[str]) -> list[dict[str, Any]]:
    if not masked:
        return rows
    return [{k: (MASK if k in masked and v is not None else v) for k, v in row.items()} for row in rows]
