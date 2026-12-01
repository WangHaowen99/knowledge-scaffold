"""Page text of a knowledge-base document: its pages, headings, and the paragraph a citation rests on.

Pure functions over the text kb-gateway gives (chunks in reading order with ``source_locators``,
knowledge-provider/v1 §5). The parsers write a PDF page as one blank-line block that starts with the running
header (「<document title> 第四章 失水与补水」) and carries a page-number line (「— 12 —」); a chunk spans several
pages and overlaps the next one. A page is found by its page-number line, or by order when a chunk has as many
blocks as pages; anything else stays on the chunk's first page (one block per chunk, as before).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace

PAGE_TEXT_MAX = 6000
# the first characters of a quote that must appear in a paragraph for it to count as the quoted one
MARK_CORE = 24
# a paragraph shorter than this (after normalizing) is not taken as what a citation rests on
CITE_MIN_CHARS = 8
# least bigram overlap (cosine) between the citing text and a paragraph to pin the citation on it
CITE_MIN_SCORE = 0.2
# a paragraph a citing text copies a run of this many characters from (punctuation and spaces aside) is cited too
QUOTED_RUN = 16
# a paragraph this long or longer, quoted in full by a longer mark, is the one the mark rests on
QUOTED_PARAGRAPH = 12

_BLANK = re.compile(r"\n\s*\n")
_SPACE = re.compile(r"\s+")
_PUNCT = re.compile(r"[\s，,。．.；;：:！!？?、（）()《》<>“”\"'‘’【】\[\]「」—–\-－·]+")
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_PAGE_NUMBER = re.compile(r"^[—–\-－]{1,2}\s*(\d{1,4})\s*[—–\-－]{1,2}$")
_CHAPTER = re.compile(r"^第\s*[一二三四五六七八九十百零〇两\d]+\s*[章篇编部](?:[\s　]|$)")
_CLAUSE = re.compile(r"^(\d+(?:\.\d+)+)[\s　]*[一-鿿][^\s。；！？，,：:]{0,29}$")
_ARTICLE = re.compile(r"^(第\s*[一二三四五六七八九十百零〇两\d]+\s*条)")
_ENDS = ("。", "！", "？", "；", "!", "?", ";")
_CJK = re.compile(r"[　-〿一-鿿＀-￯]")


def normalize(text: str) -> str:
    return _SPACE.sub("", text or "").strip("。．.，,；;：:")


def _plain(text: str) -> str:
    return _PUNCT.sub("", text or "")


def title_stem(title: str) -> str:
    """「一次网运行调度规程（2025 修订）.pdf」→「一次网运行调度规程（2025 修订）」."""
    stem, ext = os.path.splitext(title or "")
    return stem if ext and len(ext) <= 6 else (title or "")


def chunk_pages(chunk: dict) -> list[int]:
    pages: list[int] = []
    for loc in chunk.get("source_locators") or chunk.get("locators") or []:
        page = loc.get("page") if isinstance(loc, dict) else None
        if isinstance(page, int) and page not in pages:
            pages.append(page)
    return sorted(pages)


def _page_number(block: str, pages: list[int]) -> int | None:
    for line in block.splitlines():
        found = _PAGE_NUMBER.match(line.strip())
        if found and int(found.group(1)) in pages:
            return int(found.group(1))
    return None


def split_pages(content: str, pages: list[int]) -> list[tuple[int | None, str]]:
    """A chunk's text cut into (page, text) at its blank-line blocks; one block when it is on one page."""
    pages = sorted(set(pages))
    if len(pages) <= 1:
        return [(pages[0] if pages else None, content)]
    blocks = [block for block in _BLANK.split(content or "") if block.strip()]
    marked = [_page_number(block, pages) for block in blocks]
    if blocks and all(number is not None for number in marked):
        return list(zip(marked, blocks))
    if len(blocks) == len(pages):
        return list(zip(pages, blocks))
    out: list[tuple[int | None, str]] = []
    current = pages[0]
    for number, block in zip(marked, blocks):
        current = number if number is not None else current
        out.append((current, block))
    return out


def _after_title(line: str, title: str) -> str | None:
    """What follows the document title at the start of ``line`` (a running header), or None."""
    wanted = normalize(title)
    if len(wanted) < 4:
        return None
    index = 0
    for position, char in enumerate(line):
        if char.isspace():
            continue
        if char != wanted[index]:
            return None
        index += 1
        if index == len(wanted):
            return line[position + 1:].strip()
    return None


def _join(head: str, tail: str) -> str:
    if not head:
        return tail
    if _CJK.match(head[-1]) or _CJK.match(tail[:1]):
        return head + tail
    return f"{head} {tail}"


def is_chapter(text: str) -> bool:
    return bool(_CHAPTER.match((text or "").strip()))


@dataclass
class Blocks:
    """A text as (heading level or 0 for a paragraph, text), without running headers and page-number lines."""

    items: list[tuple[int, str]] = field(default_factory=list)
    # what follows the title in the running header of the first page in the text (its chapter)
    running: str = ""


def blocks_of(content: str, title: str = "") -> Blocks:
    out = Blocks()
    paragraph = ""

    def flush() -> None:
        nonlocal paragraph
        if paragraph:
            out.items.append((0, paragraph))
        paragraph = ""

    for block in _BLANK.split(content or ""):
        flush()
        first = True
        for raw in block.splitlines():
            line = raw.strip()
            if not line:
                continue
            if first:
                first = False
                rest = _after_title(line, title_stem(title)) if title else None
                if rest is not None:
                    out.running = out.running or rest
                    continue
            if _PAGE_NUMBER.match(line):
                flush()
                continue
            heading = _MD_HEADING.match(line)
            if heading:
                flush()
                text = heading.group(2).strip()
                out.items.append((2 if is_chapter(text) else len(heading.group(1)), text))
                continue
            if is_chapter(line) and len(line) <= 30:
                flush()
                out.items.append((2, line))
                continue
            if _CLAUSE.match(line):
                flush()
                out.items.append((3, line))
                continue
            paragraph = _join(paragraph, line)
            if line.endswith(_ENDS):
                flush()
        flush()
    return out


def rests_on(paragraphs: list[str], mark: str) -> int | None:
    """The one paragraph a mark (a quote, normalized) rests on: among those holding its start (or opening it whole),
    else those it quotes in full (a mark longer than a paragraph), the one sharing most with it; None when there is
    none. One per mark: a quote lights the paragraph it was taken from, not every paragraph it touches."""
    core = mark[:MARK_CORE]
    if not core:
        return None
    flats = [normalize(text) for text in paragraphs]
    found = [index for index, flat in enumerate(flats)
             if core in flat or (len(flat) >= CITE_MIN_CHARS and mark.startswith(flat))]
    if not found:
        found = [index for index, flat in enumerate(flats) if len(flat) >= QUOTED_PARAGRAPH and flat in mark]
    if not found:
        return None
    wanted = _bigrams(mark)
    return max(found, key=lambda index: _score(_bigrams(paragraphs[index]), wanted))


def _score(have: set[str], wanted: set[str]) -> float:
    return len(have & wanted) / (len(have) * len(wanted)) ** 0.5 if have and wanted else 0.0


@dataclass(frozen=True)
class PageText:
    items: list[dict]
    # the chapter (from a chapter heading or the running header), "" when the text names none
    section: str
    # the page shown, when it is known
    page: int | None = None
    # the first top-level heading (a document without chapters shows it as its section)
    heading: str = ""


def page_items(chunks: list[dict], marks: list[str], *, title: str = "", page: int | None = None) -> PageText:
    """``page_text`` items of the given chunks: the shallowest heading level is h3, deeper h4; each mark highlights
    the one paragraph it rests on (``rests_on``). ``section`` is the chapter the first highlighted paragraph is in:
    the last chapter heading before it, else the running header's (without a mark: the running header's, else the
    last chapter heading on the page)."""
    parsed = [blocks_of(str(chunk.get("content") or ""), title) for chunk in chunks]
    blocks = [item for part in parsed for item in part.items]
    running = next((part.running for part in parsed if part.running), "")
    levels = [level for level, _ in blocks if level]
    top = min(levels) if levels else 0
    items: list[dict] = []
    used = 0
    first_heading = ""
    for level, block_text in blocks:
        if used >= PAGE_TEXT_MAX:
            break
        text = block_text[: PAGE_TEXT_MAX - used]
        used += len(text)
        kind = ("h3" if level == top else "h4") if level else "p"
        first_heading = first_heading or (text if kind == "h3" else "")
        items.append({"kind": kind, "text": text, "highlight": False})
    paragraphs = [index for index, item in enumerate(items) if item["kind"] == "p"]
    for mark in (normalize(m) for m in marks if m):
        found = rests_on([items[index]["text"] for index in paragraphs], mark)
        if found is not None:
            items[paragraphs[found]]["highlight"] = True
    chapter_before = ""
    marked = False
    for item in items:
        if item["highlight"]:
            marked = True
            break
        if item["kind"] != "p" and is_chapter(item["text"]):
            chapter_before = item["text"]
    section = (chapter_before or running) if marked else (running or chapter_before)
    return PageText(items, section, page, first_heading)


def _has_mark(block: str, cores: list[str]) -> bool:
    flat = normalize(block)
    return any(core in flat for core in cores)


def _distinct(blocks: list[str]) -> list[str]:
    """Blocks in order, without one whose text another block already holds (chunks overlap)."""
    flats = [normalize(block) for block in blocks]
    out = []
    for index, block in enumerate(blocks):
        flat = flats[index]
        if any(other != index and flat in flats[other] and (len(flats[other]) > len(flat) or other < index)
               for other in range(len(blocks))):
            continue
        out.append(block)
    return out


def page_blocks(chunks: list[dict], page: int, marks: list[str]) -> tuple[int, list[str]] | None:
    """(page, its text blocks) from the chunks: the asked page, or the page a mark is on when it is not on that one."""
    segments = [(number, block) for chunk in chunks
                for number, block in split_pages(str(chunk.get("content") or ""), chunk_pages(chunk))]
    cores = [normalize(m)[:MARK_CORE] for m in marks if normalize(m)]
    target = page
    if cores and not any(number == page and _has_mark(block, cores) for number, block in segments):
        target = next((number for number, block in segments if number is not None and _has_mark(block, cores)),
                      page)
    blocks = _distinct([block for number, block in segments if number == target])
    return (target, blocks) if blocks else None


def _bigrams(text: str) -> set[str]:
    plain = _plain(text)
    return {plain[i:i + 2] for i in range(len(plain) - 1)}


@dataclass(frozen=True)
class Citation:
    """The paragraph of a passage a citation rests on, and where it is."""

    quote: str
    page: int | None
    section: str
    locator: str
    score: float
    # what the citing text rests on: ``quote``, and another paragraph on that page only when the text copies from it too
    quotes: tuple[str, ...] = ()


def _copies_from(citing: str, paragraph: str) -> bool:
    """The citing text holds a run of ``QUOTED_RUN`` characters of the paragraph (punctuation and spaces aside)."""
    have, wanted = _plain(paragraph), _plain(citing)
    return any(have[start:start + QUOTED_RUN] in wanted for start in range(len(have) - QUOTED_RUN + 1))


def cite(passage: str, pages: list[int], citing: list[str], title: str = "") -> Citation | None:
    """The paragraph of ``passage`` (a hit's text, on ``pages``) closest to the ``citing`` text (the answer's words
    that cite it), with its page, chapter and clause; None when no paragraph is close enough."""
    joined = " ".join(citing)
    wanted = _bigrams(joined)
    if not wanted:
        return None
    best: Citation | None = None
    section = ""
    paragraphs: list[tuple[int | None, str]] = []
    for number, block in split_pages(passage or "", pages):
        parsed = blocks_of(block, title)
        chapter = parsed.running or section
        clause = ""
        for level, text in parsed.items:
            if level:
                if is_chapter(text):
                    chapter, clause = text, ""
                elif _CLAUSE.match(text):
                    clause = f"{_CLAUSE.match(text).group(1)} 节"
                continue
            if len(normalize(text)) < CITE_MIN_CHARS:
                continue
            have = _bigrams(text)
            if not have:
                continue
            paragraphs.append((number, text))
            score = _score(have, wanted)
            article = _ARTICLE.match(text)
            locator = clause or (_SPACE.sub(" ", article.group(1)) if article else "")
            if best is None or score > best.score:
                best = Citation(text, number, chapter, locator, score)
        section = chapter
    if best is None or best.score < CITE_MIN_SCORE:
        return None
    also = [text for number, text in paragraphs
            if number == best.page and text != best.quote and _copies_from(joined, text)]
    return replace(best, quotes=tuple(dict.fromkeys([best.quote, *also])))
