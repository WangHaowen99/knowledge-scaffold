"""Extract exact identifiers from a search query."""

import re
_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]+(?:[._\-/:#][A-Za-z0-9]+)*(?![A-Za-z0-9])")
MAX_IDENTIFIERS = 5


def identifier_terms(query: str) -> list[str]:
    """Identifier-like tokens of a query, which BM25 splits into weak pieces (v3.2.1-rc4 -> v, 3, 2, 1, rc4)."""

    out: list[str] = []
    for match in _IDENTIFIER.finditer(query):
        term = match.group(0)
        if len(term) >= 4 and any(c.isdigit() for c in term) and any(c.isalpha() for c in term):
            if term.lower() not in (t.lower() for t in out):
                out.append(term)
    return out[:MAX_IDENTIFIERS]
