"""Link page titles to their first safe occurrence in Markdown."""

import re
LINK_RE = re.compile(r"\[\[([^\[\]|\n]+?)(?:\|([^\[\]\n]+?))?\]\]")
_PROTECTED_RE = re.compile(
    r"```.*?```|~~~.*?~~~|`[^`\n]*`|\[\[[^\]\n]*\]\]|!?\[[^\]\n]*\]\([^)\n]*\)|<[^>\n]+>|https?://\S+|^#{1,6} [^\n]*$",
    re.DOTALL | re.MULTILINE,
)
_HAN_ONLY = re.compile(r"^[㐀-鿿]$")


def parse_links(content: str) -> list[str]:
    out: list[str] = []
    for match in LINK_RE.finditer(content):
        slug = match.group(1).strip()
        if slug and slug not in out:
            out.append(slug)
    return out


def _protected_spans(content: str) -> list[tuple[int, int]]:
    return [m.span() for m in _PROTECTED_RE.finditer(content)]


def _linkable_title(title: str) -> bool:
    return len(title) >= 2 and not _HAN_ONLY.match(title)


def linkify(content: str, targets: list[tuple[str, str]], self_slug: str = "") -> str:
    """Link the first safe occurrence of each ``(title, slug)`` not yet linked."""

    linked = set(parse_links(content))
    for title, slug in sorted(targets, key=lambda t: len(t[0]), reverse=True):
        title = title.strip()
        if slug == self_slug or slug in linked or not _linkable_title(title):
            continue
        spans = _protected_spans(content)
        start = 0
        while True:
            idx = content.find(title, start)
            if idx == -1:
                break
            end = idx + len(title)
            inside = any(s <= idx < e or s < end <= e for s, e in spans)
            # Do not split a Latin word: "API" inside "APIs" is not a match.
            left_ok = idx == 0 or not (content[idx - 1].isascii() and content[idx - 1].isalnum())
            right_ok = end >= len(content) or not (content[end].isascii() and content[end].isalnum())
            if not inside and left_ok and right_ok:
                content = f"{content[:idx]}[[{slug}|{title}]]{content[end:]}"
                linked.add(slug)
                break
            start = idx + 1
    return content
