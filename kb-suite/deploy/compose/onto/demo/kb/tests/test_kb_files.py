"""The committed files of the demo knowledge base.

The pages the demo cites, the nameplate sheet against the demo database, every source the demo package cites, no
duties of the operation team, synthetic metadata, sizes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from docx import Document as open_docx
from openpyxl import load_workbook
from pypdf import PdfReader

import kb_content

KB_DIR = Path(__file__).resolve().parents[1]
FILES = KB_DIR / "files"
DEMO = KB_DIR.parent
DISPATCH = FILES / "运行规程/一次网/一次网运行调度规程（2025 修订）.pdf"
AUTHOR = "kb-suite demo"
_SPACE = re.compile(r"\s+")
# a row of INSERT INTO pump_spec: pump, station, model, maker, rated_flow, max_flow, rated_head, rated_power
_PUMP_ROW = re.compile(r"\('(P-\d+)', '(S\d+)', '([^']+)', '[^']*', ([\d.]+), ([\d.]+), ([\d.]+), ([\d.]+),")
_ANCHOR = re.compile(r"`file:(resource/[^`#]+)#([^`]+)`\s*(\S.*)$")


def flat(text: str) -> str:
    return _SPACE.sub("", text or "")


def mark(quote: str) -> str:
    """What onto-hub highlights a source page with (kbsearch.normalize, then the first 24 characters)."""
    return flat(quote).strip("。．.，,；;：:")[:24]


def pdf_pages(path: Path) -> list[str]:
    return [flat(page.extract_text()) for page in PdfReader(path).pages]


def docx_text(path: Path) -> str:
    document = open_docx(path)
    cells = []
    for grid in document.tables:
        for row in grid.rows:
            cells.extend(cell.text for cell in row.cells)
    return flat("".join(p.text for p in document.paragraphs) + "".join(cells))


def test_the_tree_is_exactly_the_built_files():
    expected = {Path(spec.folder) / spec.name for spec in (*kb_content.DOCUMENTS, *kb_content.WORKBOOKS)}
    found = {path.relative_to(FILES) for path in FILES.rglob("*") if path.is_file()}
    assert found == expected
    assert {path.parts[0] for path in found} == {"运行规程", "设备手册", "检修记录 2025"}
    folders = {path.parent.as_posix() for path in found}
    assert folders == {"运行规程/一次网", "运行规程/应急处置", "运行规程/二次网", "设备手册", "检修记录 2025"}


def test_page_12_of_the_dispatch_rules_is_chapter_four_as_the_demo_drawer_shows_it():
    pages = pdf_pages(DISPATCH)
    assert len(pages) == 15
    twelve = pages[11]
    assert "第四章失水与补水" in twelve
    assert twelve.index("4.1一般规定") < twelve.index("4.2失水量控制")
    for paragraph in (kb_content.LOSS_GENERAL, kb_content.LOSS_REPORT, kb_content.LOSS_SEARCH):
        assert flat(paragraph) in twelve
    assert "失水率=小时补水量÷循环水量×100%" in twelve
    # the drawer's three paragraphs, word for word (task.js drawerHtml)
    assert "一次网小时失水率超过循环水量的1%时，值班员应在15分钟内报告调度中心" in twelve
    assert "小时失水率超过2%，或定压点压力10分钟内下降0.05MPa以上时，按《管网泄漏处置流程》启动查漏" in twelve
    assert "—12—" in twelve
    assert not any("第四章失水与补水" in page for page in pages[:11] if "目录" not in page)


def test_the_dispatch_rules_define_the_primary_network_on_page_3_and_the_makeup_device_on_page_13():
    pages = pdf_pages(DISPATCH)
    assert "一次网指热源厂至各换热站之间的高温供水管网，由调度中心统一调度" in pages[2]
    assert "补水装置启停由定压点压力控制，压力低于设定值0.02MPa时自动启动" in pages[12]
    # the table of contents is worked out from the chapters
    assert "第四章失水与补水12" in pages[0]


def test_the_leak_procedure_holds_off_below_two_percent_on_page_2():
    pages = pdf_pages(FILES / "运行规程/应急处置/管网泄漏处置流程.pdf")
    assert "未超过2%" in pages[1]
    assert "暂不启动查漏" in pages[1]
    assert "分段关阀步骤" in pages[1]
    assert "确认泄漏后由调度中心组织分段关阀隔离，抢修完成后逐段恢复" in pages[1]


def test_the_pump_manual_names_the_alias_and_the_start_stop_rule():
    pages = pdf_pages(FILES / "设备手册/补水泵运行维护手册.pdf")
    assert "主要参数与启停条件" in pages[2]
    assert "「补水装置」" in pages[2]
    assert "定压点压力低于设定值0.02MPa时自动启动补水泵，高于设定值0.03MPa时停泵" in pages[4]


def test_the_loss_rules_article_3():
    text = docx_text(FILES / "运行规程/一次网/失水补水管理规定.docx")
    assert "第3条失水率超过1%的，当班人员应立即报告调度并记录补水量。" in text


def _pump_spec() -> dict[str, tuple]:
    sql = (DEMO / "db/postgres.sql").read_text(encoding="utf-8")
    block = sql[sql.index("INSERT INTO pump_spec"):]
    block = block[: block.index(";")]
    return {m[0]: (m[1], m[2], float(m[3]), float(m[5]), float(m[6])) for m in _PUMP_ROW.findall(block)}


def test_the_nameplate_sheet_matches_pump_spec_of_the_demo_database():
    spec = _pump_spec()
    assert len(spec) == 18
    sheet = load_workbook(FILES / "设备手册/补水泵铭牌参数.xlsx")["Sheet1"]
    # the package cites Sheet1!A2:F9: a header row and eight pumps, nothing else
    assert (sheet.max_row, sheet.max_column) == (9, 6)
    rows = [[cell.value for cell in row] for row in sheet["A2:F9"]]
    for pump, station, model, flow, head, power in rows:
        assert spec[pump] == (station, model, float(flow), float(head), float(power))
    assert {float(row[3]) for row in rows} == {45.0, 60.0}
    # the first rows of pump_spec, S03's pumps first
    assert [row[0] for row in rows] == list(spec)[:8]


def _citations() -> list[tuple[str, str, str, str]]:
    """The sources 1.3.0 cites (1.2.0 predates the 2025 revision: its loss rule still reads 1.5 %)."""
    out = []
    for doc in sorted((DEMO / "package/1.3.0").rglob("*.md")):
        for line in doc.read_text(encoding="utf-8").splitlines():
            found = _ANCHOR.search(line)
            if found:
                out.append((doc.name, found[1], found[2], found[3]))
    return out


def test_every_source_the_demo_package_cites_in_the_knowledge_base_is_there_on_its_page():
    materials = json.loads((DEMO / "package/materials.json").read_text(encoding="utf-8"))
    checked = 0
    for where, path, fragment, quote in _citations():
        source = materials.get(path) or {}
        if source.get("kind") != "kb":
            continue
        file = FILES / source["folder"] / source["title"]
        assert file.is_file(), f"{where}: {file.relative_to(FILES)} missing"
        if file.suffix == ".pdf":
            pages = pdf_pages(file)
            number = int(fragment.removeprefix("p:"))
            assert mark(quote) in pages[number - 1], f"{where}: {quote} not on page {number} of {file.name}"
        else:
            assert mark(quote) in docx_text(file), f"{where}: {quote} not in {file.name}"
        checked += 1
    assert checked >= 40
    kb_titles = {(s["folder"], s["title"]) for s in materials.values() if s.get("kind") == "kb"}
    for folder, title in kb_titles:
        assert (FILES / folder / title).is_file(), f"materials.json: {folder}/{title} missing"


def _all_blocks() -> list[str]:
    blocks = []
    for spec in kb_content.DOCUMENTS:
        for page in spec.pages:
            blocks.extend(page.blocks)
    texts = [block[1] for block in blocks if block[0] != "toc" and isinstance(block[1], str)]
    tables = []
    for block in blocks:
        if block[0] == "table":
            tables.extend(str(cell) for row in block[1] for cell in row)
    sheets = []
    for book in kb_content.WORKBOOKS:
        for sheet in book.sheets:
            sheets.extend(str(cell) for row in sheet.rows for cell in row)
    return texts + tables + sheets


def test_the_operation_team_has_no_duties_anywhere():
    """In the demo 运行班组 is an object without a source: it is only named once, as whom dispatch notifies."""
    mentions = [text for text in _all_blocks() if "运行班组" in text or "班组" in text]
    assert mentions == [kb_content.LOSS_REPORT]
    all_pdf_text = "".join("".join(pdf_pages(path)) for path in FILES.rglob("*.pdf"))
    assert all_pdf_text.count("运行班组") == 1
    assert all("班组" not in docx_text(path) for path in FILES.rglob("*.docx"))


def test_metadata_is_synthetic():
    for path in FILES.rglob("*.pdf"):
        info = PdfReader(path).metadata
        assert (info.get("/Author"), info.get("/Creator"), info.get("/Producer")) == (AUTHOR, AUTHOR, AUTHOR)
    for path in FILES.rglob("*.docx"):
        props = open_docx(path).core_properties
        assert (props.author, props.last_modified_by) == (AUTHOR, AUTHOR)
    for path in FILES.rglob("*.xlsx"):
        props = load_workbook(path).properties
        assert (props.creator, props.lastModifiedBy) == (AUTHOR, AUTHOR)
    for path in FILES.rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            assert b"python-docx" not in raw
            assert b"openpyxl" not in raw


def test_each_file_is_under_1_mb_and_all_under_8_mb():
    sizes = [path.stat().st_size for path in FILES.rglob("*") if path.is_file()]
    assert max(sizes) < 1024 * 1024
    assert sum(sizes) < 8 * 1024 * 1024
