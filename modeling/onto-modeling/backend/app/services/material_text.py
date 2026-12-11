"""上传资料的原文与出处锚点（契约 R-06 资料原文预览、EV-29 `file:` 锚点、ST-06 证据侧栏）。

抽取复用 core 工具箱的 `source_extract`（经契约库按项目锁定版本加载）：和助手读资料、资料分析验收
用的是同一份抽取器，锚点片段就是它给的位置——文本 `L12`，Word `p:3`、`table:1/row:2/cell:3`，
Excel `sheet:表!B3`。抽取器读不了的格式（pdf、doc 等）没有文字块，出处解析为不可读。

锚点写法：`file:<工作区相对路径>[#<片段>]`（契约 1.10，名字里的特殊字符百分号编码）；资料分析报告和条目里
不带 scheme 的 `resource/…#片段` 同样认。只解析资料区（`resource/`）里的文件，证据快照
（`resource/systems/`）与资料用途清单不算资料。

R-15 选出处（Studio 填证据）列的位置也从这里出：只读文本，和 EV-29 用同一份抽取结果，选中的锚点解析得回同一行。
"""

from __future__ import annotations

import base64
import json
import re
import threading
from collections import OrderedDict
from pathlib import Path
from urllib.parse import unquote

from . import workspace_labels
from .workspace.layout import RESOURCE_DIRECTIVES, is_resource_text, resource_text_path

SCHEME_FILE = "file"
CONTEXT_CHARS = 300          # 前后各带一段上下文，每段最多这么多字
TARGET_CHARS = 1500
BLOCKS_DEFAULT = 200
BLOCKS_MAX = 1000
POSITION_CHARS = 160         # 选出处时每个位置带的一行原文
_CACHE_MAX = 32
_cache: OrderedDict = OrderedDict()
_cache_lock = threading.Lock()

# 正文里的出处：file: 锚点，或资料分析报告、条目里直接写的资料路径（可带 #片段）。
# 片段在收尾的标点、引号、括号、粗体记号前结束（`「…#p:6」`、`**…#p:6**`、`…#p:6？`）；资料名里可以有「」【】
_ANCHOR_END = "\\s|`'\"<>（）()，。；、\\]「」『』【】“”‘’？！：*,;"
ANCHOR_RE = re.compile(rf"(?:file:)?(resource/[^\s|`'\"<>（）()，。；、\]]+?\.[A-Za-z0-9]{{1,6}})(#[^{_ANCHOR_END}]+)?"
                       rf"(?=$|[{_ANCHOR_END}])")
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_MD_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)、])\s+")


def name_positions(text: str, name: str) -> list[int]:
    """只写了文件名的引用：文件名前后都不能连着别的文件名字符（「周报告.md」里没有「报告.md」），前面也不能是路径的一部分。"""
    if not name:
        return []
    pattern = re.compile(r"(?<![\w./\\-])" + re.escape(name) + r"(?![\w])")
    return [match.start() for match in pattern.finditer(text or "")]


def is_material(rel: str) -> bool:
    rel = (rel or "").strip("/")
    if "\x00" in rel:
        return False
    return (rel.startswith("resource/") and rel != RESOURCE_DIRECTIVES and not rel.startswith("resource/systems/")
            and ".." not in rel.split("/"))


def parse_anchor(anchor: str) -> dict | None:
    """`<scheme>:<路径>[#<片段>]` → {scheme, path, fragment}；不带 scheme 的资料路径按 file 认。格式不对时 None。"""
    text = str(anchor or "").strip()
    if not text:
        return None
    match = re.match(r"^([a-z]+):(.*)$", text)
    if match and not text.startswith("resource/"):
        scheme, rest = match.group(1), match.group(2)
    elif text.startswith("resource/"):
        scheme, rest = SCHEME_FILE, text
    else:
        return None
    path, _, fragment = rest.partition("#")
    path = unquote(path).strip().lstrip("/")
    fragment = unquote(fragment).strip()
    if not path or "\x00" in path or "\x00" in fragment:
        return None
    return {"scheme": scheme, "path": path, "fragment": fragment}


def file_anchor(path: str, fragment: str = "") -> str:
    return f"{SCHEME_FILE}:{path}" + (f"#{fragment}" if fragment else "")


def find_anchors(text: str) -> list[tuple[str, str, int]]:
    """正文里的资料出处：[(资料路径, 片段, 位置)]（按出现顺序，不去重）。"""
    return [(match.group(1), (match.group(2) or "").lstrip("#"), match.start())
            for match in ANCHOR_RE.finditer(text or "")]


# ---------------------------------------------------------------------------
# 抽取
# ---------------------------------------------------------------------------


def _extractor(root: Path):
    from .packs import contracts

    return contracts.module_for(Path(root), "source_extract")


def extract(root: Path, rel: str) -> dict:
    """{status: ok|unverifiable, segments: [{anchor, text}], reason?}；按文件修订缓存。"""
    path = Path(root) / rel
    stat = path.stat()
    module = _extractor(root)
    # Conversion updates the derived text without changing the original document.
    # A preview cached before conversion must be invalidated when that text arrives.
    text_path = Path(root) / resource_text_path(rel)
    try:
        text_stat = text_path.stat()
        text_revision = (text_stat.st_mtime_ns, text_stat.st_size)
    except OSError:
        text_revision = None
    key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size, text_revision, id(module))
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
            return cached
    try:
        result = module.extract(path)
    except Exception as exc:  # noqa: BLE001 - 坏文件（解析库各种异常）按不可核验，不让预览、出处、资料地图 500
        result = {"status": "unverifiable", "segments": [], "reason": f"无法核验：{type(exc).__name__}"}
    with _cache_lock:
        _cache[key] = result
        while len(_cache) > _CACHE_MAX:
            _cache.popitem(last=False)
    return result


def location_label(fragment: str) -> str:
    """片段 → 位置的界面写法：L12 → 第 12 行；p:3 → 第 3 段；table:1/row:2/cell:3 → 表 1 · 第 2 行 · 第 3 列；sheet:表!B3 → 表 · B3。"""
    fragment = fragment or ""
    match = re.fullmatch(r"L(\d+)", fragment)
    if match:
        return f"第 {match.group(1)} 行"
    match = re.fullmatch(r"p:(.+)", fragment)
    if match:
        return f"第 {match.group(1)} 段"
    match = re.fullmatch(r"table:(\d+)(?:/row:(\d+))?(?:/cell:(\d+))?", fragment)
    if match:
        parts = [f"表 {match.group(1)}"]
        if match.group(2):
            parts.append(f"第 {match.group(2)} 行")
        if match.group(3):
            parts.append(f"第 {match.group(3)} 列")
        return " · ".join(parts)
    match = re.fullmatch(r"sheet:([^!]+)!([A-Z]+\d+)", fragment)
    if match:
        return f"{match.group(1)} · {match.group(2)}"
    return fragment


# ---------------------------------------------------------------------------
# EV-29：出处解析
# ---------------------------------------------------------------------------


_LINES = re.compile(r"L(\d+)(?:-L?(\d+))?")


def _unresolved(anchor: str, scheme: str, reason: str, source_label: str = "", location: str = "",
                material: dict | None = None) -> dict:
    return {"anchor": anchor, "scheme": scheme, "resolved": False, "reason": reason, "source_label": source_label,
            "location_label": location, "material": material, "text": "", "highlights": [], "confidence": None,
            "snapshot_id": None, "page": "resources" if scheme == SCHEME_FILE else None}


def _heading_before(lines: list[str], line: int) -> str:
    found = ""
    for text in lines[:line]:
        match = _MD_HEADING.match(text.strip())
        if match:
            found = match.group(2).strip().strip("#").strip()
    return found


def line_location(root: Path, rel: str, line: int) -> str:
    """行号锚点在资料里的位置（F4b-paths）：文本版按它前面最近的位置标记（「第 3 页」「工作表 客户」），没有标记、
    或是用户直接上传的 md 时用最近的小节标题；都没有给空串（界面上不显示行号）。"""
    if not is_resource_text(rel) and not rel.lower().endswith((".md", ".markdown")):
        return ""
    try:
        text = (Path(root) / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if is_resource_text(rel):
        from ..evidence import convert

        found = convert.location_at(text, line)
        if found is not None:
            return found.label
    return _heading_before(text.splitlines(), line)


def resolve(root: Path, anchor: str) -> dict:
    """AnchorResolution（契约 7.1）：file 锚点给原文上下文（前后各一段）与高亮；其余 scheme 本期不可用。

    reason：`invalid`（格式不对、不是资料区的文件）、`file_missing`、`not_found`（片段定位不到）、
    `unreadable`（抽取器读不了这种格式）、`not_available`（业务系统证据源本期不开放）。"""
    parsed = parse_anchor(anchor)
    if parsed is None:
        return _unresolved(str(anchor or ""), SCHEME_FILE, "invalid")
    scheme = parsed["scheme"] if parsed["scheme"] in ("file", "db", "code", "bin", "ui", "api", "cli", "log") else "file"
    if parsed["scheme"] != SCHEME_FILE:
        return _unresolved(anchor, scheme, "not_available" if parsed["scheme"] == scheme else "invalid")
    rel, fragment = parsed["path"], parsed["fragment"]
    # 界面上只说资料名和位置（F4b-paths）：文本版映射回原资料；行号不是给人看的位置，换成页、工作表或小节标题
    lines = _LINES.fullmatch(fragment)
    location = "" if lines else location_label(fragment)
    if not is_material(rel):
        return _unresolved(anchor, SCHEME_FILE, "invalid", workspace_labels.path_label(rel), location)
    material = workspace_labels.material(rel)
    name = material["name"]
    root = Path(root)
    target = (root / rel).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        return _unresolved(anchor, SCHEME_FILE, "file_missing", name, location, material)
    if lines:
        location = line_location(root, rel, int(lines.group(1)))
    result = extract(root, rel)
    if result.get("status") != "ok":
        return _unresolved(anchor, SCHEME_FILE, "unreadable", name, location, material)
    segments = result.get("segments") or []
    if not fragment:
        text, highlights = _join([seg["text"] for seg in segments[:3]], None)
    else:
        found = segment_span(segments, fragment)
        if found is None:
            return _unresolved(anchor, SCHEME_FILE, "not_found", name, location, material)
        start, end = found
        before = segments[start - 1]["text"] if start > 0 else None
        after = segments[end + 1]["text"] if end + 1 < len(segments) else None
        hit = "\n".join(seg["text"] for seg in segments[start:end + 1])
        text, highlights = _join([before, hit, after], 1)
    return {"anchor": anchor, "scheme": SCHEME_FILE, "resolved": True, "source_label": name,
            "location_label": location, "material": material, "text": text, "highlights": highlights,
            "confidence": None, "snapshot_id": None, "page": "resources"}


def segment_span(segments: list[dict], fragment: str) -> tuple[int, int] | None:
    """Find the segment span for an exact anchor or an inclusive line range."""
    from .toolkit import source_extract

    return source_extract.segment_span(segments, str(fragment or ""))


def _clip(text: str, limit: int) -> str:
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def _join(parts: list, target: int | None) -> tuple[str, list[dict]]:
    """前一段、命中段、后一段拼成原文上下文；命中段整段高亮。"""
    out, highlights, pos = [], [], 0
    for index, part in enumerate(parts):
        if part is None:
            continue
        piece = _clip(part, TARGET_CHARS if index == target else CONTEXT_CHARS)
        if out:
            pos += 1  # 换行
        if index == target:
            highlights.append({"start": pos, "end": pos + len(piece)})
        out.append(piece)
        pos += len(piece)
    return "\n".join(out), highlights


def resolve_many(root: Path, anchors: list) -> list[dict]:
    out = []
    for anchor in anchors:
        try:
            out.append(resolve(root, str(anchor)))
        except (OSError, ValueError):  # 一个坏锚点不拖垮整批：这一项判为格式不对
            out.append(_unresolved(str(anchor), SCHEME_FILE, "invalid"))
    return out


# ---------------------------------------------------------------------------
# R-06：带锚点的块
# ---------------------------------------------------------------------------


def _block(segment: dict, markdown: bool) -> dict:
    anchor, text = segment["anchor"], str(segment["text"])
    if anchor.startswith(("table:", "sheet:")):
        return {"anchor": anchor, "kind": "table", "text": text}
    match = _MD_HEADING.match(text) if markdown else None
    if match:
        return {"anchor": anchor, "kind": "heading", "level": len(match.group(1)), "text": match.group(2).strip()}
    if markdown and text.lstrip().startswith("|"):
        return {"anchor": anchor, "kind": "table", "text": text}
    if _MD_LIST.match(text):
        return {"anchor": anchor, "kind": "list", "text": text}
    return {"anchor": anchor, "kind": "paragraph", "text": text}


def _encode_cursor(offset: int, rel: str) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset, "p": rel}, ensure_ascii=False).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str, rel: str) -> int | None:
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        offset = int(data["o"])
    except (ValueError, KeyError, TypeError):
        return None
    return offset if offset >= 0 and data.get("p") == rel else None


def blocks(root: Path, rel: str, *, around: str = "", limit: int = 0, cursor: str = "") -> dict:
    """{blocks, next_cursor, readable}；around 定位到那一段前后（那一段放在这一页中间）。cursor 不对时抛 ValueError。"""
    limit = max(1, min(int(limit or BLOCKS_DEFAULT), BLOCKS_MAX))
    result = extract(root, rel)
    if result.get("status") != "ok":
        return {"blocks": [], "next_cursor": None, "readable": False,
                "reason": result.get("reason") or "这份资料暂时无法读取文字，请检查文件或下载原件。"}
    markdown = rel.lower().endswith((".md", ".markdown"))
    segments = result.get("segments") or []
    start = 0
    if cursor:
        offset = _decode_cursor(cursor, rel)
        if offset is None:
            raise ValueError("cursor")
        start = offset
    elif around:
        # 行号范围 L12-L15 按第一行定位
        found = segment_span(segments, around)
        if found is not None:
            start = max(0, found[0] - limit // 2)
    end = start + limit
    window = _text_blocks(segments, start, end) if is_resource_text(rel) \
        else [_block(seg, markdown) for seg in segments[start:end]]
    return {
        "blocks": window,
        "next_cursor": _encode_cursor(end, rel) if end < len(segments) else None,
        "readable": True,
    }


def _text_blocks(segments: list[dict], start: int, end: int) -> list[dict]:
    """文本版的块：文件头不出，页、工作表标记不单独成块，记在它后面每一块的 location 上（「第 3 页」「工作表 客户」）。"""
    from ..evidence import convert

    def marker(segment: dict) -> str | None:
        found = convert.parse_locations(str(segment["text"]))
        return found[0].label if found else None

    location = ""
    for segment in segments[:start]:
        location = marker(segment) or location
    out = []
    for segment in segments[start:end]:
        if convert.parse_header(str(segment["text"])) is not None:
            continue
        label = marker(segment)
        if label:
            location = label
            continue
        block = _block(segment, True)
        if location:
            block["location"] = location
        out.append(block)
    return out


# ---------------------------------------------------------------------------
# R-15：选出处用的位置
# ---------------------------------------------------------------------------

_TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?$")
_COMMENT = re.compile(r"^<!--.*-->$")
_BULLET = re.compile(r"^[-*+]\s+")


def _position_text(line: str) -> str:
    """一行原文的预览：表格行去掉竖线、单元格用 · 隔开，列表去掉圆点。"""
    text = line.strip()
    if text.startswith("|"):
        cells = (cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", text.strip("|")))
        text = " · ".join(cell for cell in cells if cell)
    else:
        text = _BULLET.sub("", text)
    return _clip(text, POSITION_CHARS)


def positions(root: Path, rel: str, *, q: str = "", limit: int = 0, cursor: str = "") -> dict:
    """{name, readable, items: [{anchor, location, text}], next_cursor}：一份资料里能引用的位置，逐行列出。

    只读文本（ADR-0076）：md、txt、csv 读原文件，PDF、Word、Excel 读当前修订的文本版；还没有文本版时 readable=false。
    行和 source_extract 的 `L<n>` 一一对应（EV-29 解析得回同一行），location 和 EV-29 给的位置说法一致：文本版按它前面
    最近的页、工作表标记，没有标记时（以及 md）按最近的小节标题。文件头、位置标记、小节标题本身和表格分隔行不列。
    q 按原文和位置筛（不分大小写）。cursor 不对时抛 ValueError。"""
    from . import material_conversion

    root = Path(root)
    name = workspace_labels.material_name(rel)
    empty = {"name": name, "readable": False, "items": [], "next_cursor": None}
    kind = material_conversion.kind_of(rel)
    markers: dict[int, str] = {}
    text = material_conversion.text_file(root, rel) if kind in material_conversion.CONVERTIBLE else None
    if kind == "native":
        source = rel
    elif text is not None:
        source = resource_text_path(rel)
        from ..evidence import convert

        markers = {item.line: item.label for item in convert.parse_locations(text)}
    else:
        return empty
    result = extract(root, source)
    if result.get("status") != "ok":
        return empty
    headings = is_resource_text(source) or source.lower().endswith((".md", ".markdown"))
    marker, heading, items = "", "", []
    for segment in result.get("segments") or []:
        lines = _LINES.fullmatch(segment["anchor"])
        if not lines:
            continue
        number = int(lines.group(1))
        line = str(segment["text"]).strip()
        if number in markers:
            marker = markers[number]
            continue
        match = _MD_HEADING.match(line) if headings else None
        if match:
            heading = match.group(2).strip().strip("#").strip()
            continue
        if _COMMENT.match(line) or _TABLE_RULE.match(line):
            continue
        text = _position_text(line)
        if text:
            items.append({"anchor": file_anchor(source, segment["anchor"]), "location": marker or heading, "text": text})
    if q:
        needle = q.casefold()
        items = [item for item in items if needle in item["text"].casefold() or needle in item["location"].casefold()]
    limit = max(1, min(int(limit or BLOCKS_DEFAULT), BLOCKS_MAX))
    start = 0
    if cursor:
        start = _decode_cursor(cursor, source)
        if start is None:
            raise ValueError("cursor")
    end = start + limit
    return {"name": name, "readable": True, "items": items[start:end],
            "next_cursor": _encode_cursor(end, source) if end < len(items) else None}
