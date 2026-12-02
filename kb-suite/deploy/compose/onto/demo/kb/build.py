"""Build the demo knowledge base 换热站运维知识库: ``python build.py [--font PATH] [--out DIR]``.

Writes ``files/<folder>/<name>`` (PDF, Word, Excel) from the synthetic text of ``kb_content.py``; ``seed_kb.py``
uploads that tree through kb-gateway. Every page of ``kb_content`` is one page of the file, and the build reads
each PDF back (pypdf) to check the page count and each page's last block, so 第四章 stays on page 12.

Deterministic: the same font, libraries and zlib give the same bytes (fixed dates through SOURCE_DATE_EPOCH, fixed
zip member times, fixed document properties; author, creator and producer are ``kb-suite demo``).

Font: the PDFs embed a subset of Noto Sans SC (SIL Open Font License 1.1), the variable TrueType font of
google/fonts (FONT_URL, FONT_SHA256), instantiated at weights 400 and 700. The font file is not in the repository:
pass ``--font``, set ``KB_DEMO_FONT``, or put it in one of FONT_DIRS. Another TrueType-outline font covering every
character also works (bold then looks like regular), but its bytes differ from the committed files.

Needs reportlab, python-docx, openpyxl, pypdf and fonttools (``requirements.txt``).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import logging
import os
import re
import sys
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path
from typing import Iterator, TextIO
from xml.sax.saxutils import escape

from docx import Document as new_docx
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from fontTools import subset as ft_subset
from fontTools.ttLib import TTFont as FontFile
from fontTools.varLib import instancer
from openpyxl import Workbook as new_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

from kb_content import DOCUMENTS, WORKBOOKS, Document, Page, Workbook  # noqa: E402

AUTHOR = "kb-suite demo"
SUBJECT = "演示用合成资料，内容、数字和名称均为虚构"
FONT_ENV = "KB_DEMO_FONT"
FONT_URL = "https://github.com/google/fonts/raw/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf"
FONT_SHA256 = "a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da"
FONT_NAMES = ("NotoSansSC[wght].ttf", "NotoSansSC-VariableFont_wght.ttf", "NotoSansSC-Regular.ttf", "NotoSansSC.ttf")
FONT_DIRS = (
    Path.home() / ".cache" / "kb-suite-demo",
    Path.home() / "Library" / "Fonts",
    Path("/Library/Fonts"),
    Path("/usr/share/fonts/truetype/noto"),
    Path("/usr/local/share/fonts"),
)
FAMILY = "Noto Sans SC"
REGULAR, BOLD = "KbDemoSans", "KbDemoSans-Bold"
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024
TOC_TITLE = "目　录"
GREY = colors.HexColor("#6b7280")
LINE = colors.HexColor("#c8ccd2")
HEAD_FILL = colors.HexColor("#f1f3f5")
_SPACE = re.compile(r"\s+")
_ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_CORE_DATE = re.compile(r"(<dcterms:(created|modified)[^>]*>)[^<]*(</dcterms:\2>)")
_APPLICATION = re.compile(r"<Application>[^<]*</Application>")


class BuildError(RuntimeError):
    pass


@dataclass(frozen=True)
class Fonts:
    regular: bytes
    bold: bytes
    sha256: str


def flat(text: str) -> str:
    """Text without whitespace: how a page is compared whatever line breaks the PDF reader puts in."""
    return _SPACE.sub("", text or "")


def block_text(block: tuple) -> str:
    kind = block[0]
    if kind == "table":
        return " ".join(str(cell) for row in block[1] for cell in row)
    if kind == "cover":
        return " ".join((block[1], block[2], *block[3]))
    if kind == "toc":
        return TOC_TITLE
    return block[1]


def toc_entries(spec: Document) -> list[tuple[str, int]]:
    """The chapters (``h1`` blocks) and the page each starts on."""
    entries = []
    for number, page in enumerate(spec.pages, 1):
        entries.extend((block[1], number) for block in page.blocks if block[0] == "h1")
    return entries


def charset() -> str:
    """Every character the PDFs draw: the body, the running heads, the page footers."""
    parts = ["— 0123456789", TOC_TITLE]
    for spec in DOCUMENTS:
        parts.append(spec.title)
        for page in spec.pages:
            parts.append(page.section)
            parts.extend(block_text(block) for block in page.blocks)
    return "".join(parts) + "".join(chr(code) for code in range(32, 127))


# ---------------------------------------------------------------- fonts


def find_font(explicit: str | None = None) -> Path:
    named = explicit or os.environ.get(FONT_ENV, "")
    if named:
        path = Path(named).expanduser()
        if not path.is_file():
            raise BuildError(f"font {path} not found")
        return path
    for folder in FONT_DIRS:
        for name in FONT_NAMES:
            if (folder / name).is_file():
                return folder / name
    raise BuildError(f"no Noto Sans SC font: download {FONT_URL} (sha256 {FONT_SHA256}) into {FONT_DIRS[0]}, "
                     f"or pass --font / set {FONT_ENV}")


def _font_bytes(font: FontFile, family: str, style: str) -> bytes:
    """Save with the names the PDF shows, keeping the source's head dates (no timestamp of today)."""
    postscript = f"{family.replace(' ', '')}-{style}"
    names = font["name"]
    for name_id, value in ((1, family), (2, style), (4, f"{family} {style}"), (6, postscript)):
        names.setName(value, name_id, 3, 1, 0x409)
    font.recalcTimestamp = False
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def prepare_fonts(path: Path, text: str) -> Fonts:
    raw = path.read_bytes()
    font = FontFile(io.BytesIO(raw), recalcTimestamp=False)
    if "glyf" not in font:
        raise BuildError(f"{path.name} has no TrueType outlines (reportlab cannot embed CFF fonts)")
    cmap = font.getBestCmap()
    missing = sorted({char for char in text if ord(char) not in cmap and not char.isspace()})
    if missing:
        raise BuildError(f"{path.name} lacks {''.join(missing)}")
    options = ft_subset.Options()
    options.layout_features = []
    options.name_IDs = ["*"]
    options.notdef_outline = True
    options.hinting = False
    options.drop_tables += ["GSUB", "GPOS", "GDEF", "BASE", "vhea", "vmtx"]
    subsetter = ft_subset.Subsetter(options)
    subsetter.populate(unicodes=sorted({ord(char) for char in text}))
    subsetter.subset(font)
    sha = hashlib.sha256(raw).hexdigest()
    if "fvar" not in font:
        regular = _font_bytes(font, FAMILY, "Regular")
        return Fonts(regular, regular, sha)
    weights = []
    for weight in (400, 700):
        instance = instancer.instantiateVariableFont(font, {"wght": weight}, inplace=False)
        weights.append(_font_bytes(instance, FAMILY, "Bold" if weight == 700 else "Regular"))
    return Fonts(weights[0], weights[1], sha)


def register(fonts: Fonts) -> None:
    pdfmetrics.registerFont(TTFont(REGULAR, io.BytesIO(fonts.regular)))
    pdfmetrics.registerFont(TTFont(BOLD, io.BytesIO(fonts.bold)))


# ---------------------------------------------------------------- PDF


def _styles() -> dict[str, ParagraphStyle]:
    body = {"fontName": REGULAR, "fontSize": 10.5, "leading": 18, "wordWrap": "CJK"}
    return {
        "h1": ParagraphStyle("h1", fontName=BOLD, fontSize=15, leading=22, spaceBefore=4, spaceAfter=10,
                             wordWrap="CJK"),
        "h2": ParagraphStyle("h2", fontName=BOLD, fontSize=12, leading=18, spaceBefore=8, spaceAfter=5,
                             wordWrap="CJK"),
        "p": ParagraphStyle("p", spaceAfter=6, **body),
        "item": ParagraphStyle("item", leftIndent=12, spaceAfter=2, **body),
        "small": ParagraphStyle("small", fontName=REGULAR, fontSize=9, leading=14, alignment=TA_CENTER,
                                textColor=GREY, spaceBefore=4, spaceAfter=8, wordWrap="CJK"),
        "cell": ParagraphStyle("cell", fontName=REGULAR, fontSize=9.5, leading=14, wordWrap="CJK"),
        "head": ParagraphStyle("head", fontName=BOLD, fontSize=9.5, leading=14, wordWrap="CJK"),
        "title": ParagraphStyle("title", fontName=BOLD, fontSize=24, leading=34, alignment=TA_CENTER,
                                wordWrap="CJK"),
        "subtitle": ParagraphStyle("subtitle", fontName=REGULAR, fontSize=15, leading=24, alignment=TA_CENTER,
                                   spaceBefore=4, wordWrap="CJK"),
        "cover": ParagraphStyle("cover", fontName=REGULAR, fontSize=11, leading=20, alignment=TA_CENTER,
                                textColor=GREY, wordWrap="CJK"),
        "toc": ParagraphStyle("toc", fontName=REGULAR, fontSize=11, leading=20, wordWrap="CJK"),
        "toc_page": ParagraphStyle("toc_page", fontName=REGULAR, fontSize=11, leading=20, alignment=TA_RIGHT),
    }


def _paragraph(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(text), style)


def _table(rows: tuple, styles: dict, width: float) -> Table:
    cells = []
    for index, row in enumerate(rows):
        style = styles["head"] if index == 0 else styles["cell"]
        cells.append([_paragraph(str(cell), style) for cell in row])
    columns = len(rows[0])
    result = Table(cells, colWidths=[width / columns] * columns, repeatRows=1)
    result.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), HEAD_FILL),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return result


def _toc(spec: Document, styles: dict, width: float) -> list:
    rows = [[_paragraph(title, styles["toc"]), _paragraph(str(number), styles["toc_page"])]
            for title, number in toc_entries(spec)]
    listing = Table(rows, colWidths=[width - 20 * mm, 20 * mm])
    listing.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.3, LINE)]))
    return [Spacer(1, 14 * mm), _paragraph(TOC_TITLE, styles["h1"]), listing]


def _cover(block: tuple, styles: dict, standalone: bool) -> list:
    _, title, subtitle, lines = block
    out = [Spacer(1, (48 if standalone else 6) * mm), _paragraph(title, styles["title"])]
    if subtitle:
        out.append(_paragraph(subtitle, styles["subtitle"]))
    out.append(Spacer(1, (14 if standalone else 4) * mm))
    out.extend(_paragraph(line, styles["cover"]) for line in lines)
    out.append(Spacer(1, 10 * mm))
    return out


def _flowables(spec: Document, page: Page, styles: dict, width: float) -> list:
    standalone = all(block[0] in ("cover", "toc") for block in page.blocks)
    out: list = []
    for block in page.blocks:
        kind = block[0]
        if kind == "cover":
            out.extend(_cover(block, styles, standalone))
        elif kind == "toc":
            out.extend(_toc(spec, styles, width))
        elif kind == "table":
            out.append(_table(block[1], styles, width))
        else:
            out.append(_paragraph(block[1], styles[kind]))
    return out


def _decorate(spec: Document, canvas, template) -> None:
    """Running head (title, section) and the page number as the demo's source drawer shows them."""
    number = canvas.getPageNumber()
    section = spec.pages[number - 1].section if number <= len(spec.pages) else ""
    left, right = template.leftMargin, template.pagesize[0] - template.rightMargin
    top = template.pagesize[1] - 14 * mm
    canvas.saveState()
    canvas.setFillColor(GREY)
    canvas.setStrokeColor(LINE)
    if section:
        canvas.setFont(REGULAR, 8.5)
        canvas.drawString(left, top, spec.title)
        canvas.drawRightString(right, top, section)
        canvas.line(left, top - 2.5 * mm, right, top - 2.5 * mm)
    canvas.setFont(REGULAR, 9)
    canvas.drawCentredString(template.pagesize[0] / 2, 12 * mm, f"— {number} —")
    canvas.restoreState()


@contextlib.contextmanager
def source_date(day: date) -> Iterator[None]:
    """reportlab dates the document (and derives its /ID) from SOURCE_DATE_EPOCH when invariant."""
    previous = os.environ.get("SOURCE_DATE_EPOCH")
    os.environ["SOURCE_DATE_EPOCH"] = str(int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()))
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("SOURCE_DATE_EPOCH", None)
        else:
            os.environ["SOURCE_DATE_EPOCH"] = previous


def render_pdf(spec: Document) -> bytes:
    out = io.BytesIO()
    template = SimpleDocTemplate(out, pagesize=A4, leftMargin=22 * mm, rightMargin=22 * mm, topMargin=24 * mm,
                                 bottomMargin=22 * mm, title=spec.title, author=AUTHOR, creator=AUTHOR,
                                 producer=AUTHOR, subject=SUBJECT, keywords="", invariant=1, pageCompression=1)
    styles = _styles()
    story: list = []
    for index, page in enumerate(spec.pages):
        if index:
            story.append(PageBreak())
        story.extend(_flowables(spec, page, styles, template.width))
    decorate = partial(_decorate, spec)
    with source_date(spec.issued):
        template.build(story, onFirstPage=decorate, onLaterPages=decorate)
    return out.getvalue()


def check_pdf(data: bytes, spec: Document) -> None:
    """One PDF page per content page, and each page ends with its own last block (nothing spilled over)."""
    reader = PdfReader(io.BytesIO(data))
    if len(reader.pages) != len(spec.pages):
        raise BuildError(f"{spec.name}: {len(reader.pages)} pages, expected {len(spec.pages)} (a page overflowed)")
    for number, (page, pdf_page) in enumerate(zip(spec.pages, reader.pages), 1):
        marker = flat(block_text(page.blocks[-1]))[:16]
        if marker not in flat(pdf_page.extract_text()):
            raise BuildError(f"{spec.name}: page {number} does not end with {marker!r}")


# ---------------------------------------------------------------- Word and Excel


def _stamp(day: date) -> datetime:
    return datetime(day.year, day.month, day.day)


def normalize_zip(data: bytes, day: date) -> bytes:
    """Same member order and content, fixed member times and document dates, no tool name as the application."""
    stamp = _stamp(day).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            body = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                text = _CORE_DATE.sub(lambda m: f"{m.group(1)}{stamp}{m.group(3)}", body.decode("utf-8"))
                body = text.encode("utf-8")
            if info.filename == "docProps/app.xml":
                body = _APPLICATION.sub(f"<Application>{AUTHOR}</Application>", body.decode("utf-8")).encode("utf-8")
            member = zipfile.ZipInfo(info.filename, date_time=(day.year, day.month, day.day, 0, 0, 0))
            member.compress_type = zipfile.ZIP_DEFLATED
            member.external_attr = 0o644 << 16
            target.writestr(member, body)
    return out.getvalue()


def _east_asian(style, size: float | None = None, bold: bool | None = None) -> None:
    """Set the style's fonts to FAMILY for Latin and East Asian text, dropping theme fonts that would win."""
    style.font.name = FAMILY
    if size:
        style.font.size = Pt(size)
    if bold is not None:
        style.font.bold = bold
    run_props = style.element.get_or_add_rPr()
    fonts = run_props.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        run_props.append(fonts)
    for theme in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        fonts.attrib.pop(qn(theme), None)
    for slot in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        fonts.set(qn(slot), FAMILY)


def render_docx(spec: Document) -> bytes:
    document = new_docx()
    styles = document.styles
    _east_asian(styles["Normal"], 10.5)
    for name, size in (("Heading 1", 16), ("Heading 2", 13)):
        _east_asian(styles[name], size, True)
        styles[name].font.color.rgb = RGBColor(0x1F, 0x1F, 0x1F)
    for index, page in enumerate(spec.pages):
        if index:
            document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        for block in page.blocks:
            _docx_block(document, block)
    props = document.core_properties
    props.author = AUTHOR
    props.last_modified_by = AUTHOR
    props.title = spec.title
    props.subject = SUBJECT
    props.comments = SUBJECT
    props.keywords = ""
    props.category = ""
    props.revision = 1
    props.created = _stamp(spec.issued)
    props.modified = _stamp(spec.issued)
    props.last_printed = _stamp(spec.issued)
    out = io.BytesIO()
    document.save(out)
    return normalize_zip(out.getvalue(), spec.issued)


def _docx_block(document, block: tuple) -> None:
    kind = block[0]
    if kind == "h1":
        document.add_heading(block[1], level=1)
    elif kind == "h2":
        document.add_heading(block[1], level=2)
    elif kind == "table":
        rows = block[1]
        grid = document.add_table(rows=len(rows), cols=len(rows[0]))
        grid.style = "Table Grid"
        for row_cells, values in zip(grid.rows, rows):
            for cell, value in zip(row_cells.cells, values):
                cell.text = str(value)
    elif kind == "item":
        document.add_paragraph(block[1]).paragraph_format.left_indent = Pt(21)
    else:
        document.add_paragraph(block[1])


def _cell_value(value):
    if isinstance(value, str) and _ISO_DAY.fullmatch(value):
        return date.fromisoformat(value)
    return value if value != "" else None


def render_xlsx(spec: Workbook) -> bytes:
    book = new_workbook()
    book.remove(book.active)
    head_font, body_font = Font(name=FAMILY, bold=True), Font(name=FAMILY)
    head_fill = PatternFill("solid", fgColor="F1F3F5")
    for sheet in spec.sheets:
        grid = book.create_sheet(sheet.name)
        for row in sheet.rows:
            grid.append([_cell_value(value) for value in row])
        for row in grid.iter_rows():
            for cell in row:
                cell.font = head_font if cell.row == 1 else body_font
                cell.alignment = Alignment(vertical="center", wrap_text=cell.row == 1)
                if isinstance(cell.value, date):
                    cell.number_format = "yyyy-mm-dd"
        for cell in grid[1]:
            cell.fill = head_fill
        for index, width in enumerate(sheet.widths):
            grid.column_dimensions[chr(ord("A") + index)].width = width
        grid.freeze_panes = "A2"
    props = book.properties
    props.creator = AUTHOR
    props.lastModifiedBy = AUTHOR
    props.title = spec.title
    props.subject = SUBJECT
    props.description = SUBJECT
    props.created = _stamp(spec.issued)
    out = io.BytesIO()
    book.save(out)
    return normalize_zip(out.getvalue(), spec.issued)


# ---------------------------------------------------------------- build


def relative_path(spec: Document | Workbook) -> Path:
    return Path(spec.folder) / spec.name


def render_all(fonts: Fonts) -> dict[Path, bytes]:
    """Every file of the knowledge base by its path under files/, PDFs checked page by page."""
    register(fonts)
    out: dict[Path, bytes] = {}
    for spec in DOCUMENTS:
        if spec.name.endswith(".pdf"):
            data = render_pdf(spec)
            check_pdf(data, spec)
        else:
            data = render_docx(spec)
        out[relative_path(spec)] = data
    for book in WORKBOOKS:
        out[relative_path(book)] = render_xlsx(book)
    for path, data in out.items():
        if len(data) >= MAX_FILE_BYTES:
            raise BuildError(f"{path}: {len(data)} bytes, over 1 MB")
    total = sum(len(data) for data in out.values())
    if total >= MAX_TOTAL_BYTES:
        raise BuildError(f"{total} bytes in total, over 8 MB")
    return out


def write(files: dict[Path, bytes], target: Path) -> list[Path]:
    written = []
    for path, data in sorted(files.items()):
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        written.append(destination)
    return written


def stale(files: dict[Path, bytes], target: Path) -> list[Path]:
    """Files under ``target`` the build did not write (seed_kb.py would upload them too)."""
    if not target.is_dir():
        return []
    return sorted(path for path in target.rglob("*") if path.is_file() and path.relative_to(target) not in files)


def _emit(stream: TextIO, message: str) -> None:
    """Write one line through logging, unformatted, to the given stream."""
    logger = logging.getLogger("demo_kb.build")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        logger.info("%s", message)
    finally:
        logger.removeHandler(handler)
        handler.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the demo knowledge base files.")
    parser.add_argument("--font", help=f"Noto Sans SC TrueType file (default: ${FONT_ENV}, then the font folders)")
    parser.add_argument("--out", default=str(HERE / "files"), help="output folder (default: files/ next to build.py)")
    args = parser.parse_args(argv)
    try:
        font = find_font(args.font)
        fonts = prepare_fonts(font, charset())
        files = render_all(fonts)
    except BuildError as exc:
        _emit(sys.stderr, f"build failed: {exc}")
        return 1
    target = Path(args.out)
    for path in write(files, target):
        _emit(sys.stdout, f"{path.relative_to(target)}  {path.stat().st_size} bytes")
    _emit(sys.stdout, f"{len(files)} files, {sum(len(d) for d in files.values())} bytes; font {font.name}")
    if fonts.sha256 != FONT_SHA256:
        _emit(sys.stdout, "note: not the pinned Noto Sans SC, so the PDF bytes differ from the committed files")
    for path in stale(files, target):
        _emit(sys.stdout, f"stale, not part of the build (delete it): {path.relative_to(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
